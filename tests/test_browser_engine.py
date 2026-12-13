from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from playwright.async_api import Error

from app.browser_engine import (
    STEALTH_INIT_SCRIPT,
    BrowserEngine,
    ProviderHandle,
    _build_prompt,
    _common_prefix_length,
    _content_to_text,
    _plan_conversation,
    _stream_delta,
)
from app.models import ChatMessage, ProviderConfig, ProviderStatus
from app.settings import (
    DEFAULT_USER_AGENT,
    USER_AGENT_PRESETS,
    BrowserFingerprintSettings,
    default_extra_headers,
)


class FakePage:
    def __init__(
        self,
        *,
        closed: bool = False,
        goto_error: Error | None = None,
        context: FakeContext | None = None,
    ) -> None:
        self.closed = closed
        self.goto_error = goto_error
        self.context = context
        self.goto_calls = 0
        self.bring_to_front_calls = 0
        self.viewport_sizes: list[dict[str, int]] = []
        self.evaluate_calls: list[str] = []
        self.goto_init_script_counts: list[int] = []
        self.url = "about:blank"

    def is_closed(self) -> bool:
        return self.closed

    async def goto(self, url: str, *, wait_until: str) -> None:
        self.goto_calls += 1
        if self.context is not None:
            self.goto_init_script_counts.append(len(self.context.init_scripts))
        if self.goto_error is not None:
            exc = self.goto_error
            self.goto_error = None
            raise exc
        self.url = url

    async def bring_to_front(self) -> None:
        self.bring_to_front_calls += 1

    async def set_viewport_size(self, size: dict[str, int]) -> None:
        self.viewport_sizes.append(size)

    async def evaluate(self, script: str) -> None:
        self.evaluate_calls.append(script)


class FakeContext:
    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.page.context = self
        self.closed = False
        self.close_calls = 0
        self.init_scripts: list[str] = []

    @property
    def pages(self) -> list[FakePage]:
        return [] if self.closed else [self.page]

    async def new_page(self) -> FakePage:
        self.page = FakePage(context=self)
        return self.page

    async def close(self) -> None:
        self.close_calls += 1
        self.closed = True
        self.page.closed = True

    async def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)


class FakeChromium:
    def __init__(self, contexts: list[FakeContext]) -> None:
        self.contexts = contexts
        self.launch_calls = 0
        self.launch_kwargs: list[dict[str, object]] = []

    async def launch_persistent_context(self, **kwargs: object) -> FakeContext:
        self.launch_calls += 1
        self.launch_kwargs.append(kwargs)
        return self.contexts.pop(0)


class FakePlaywright:
    def __init__(self, contexts: list[FakeContext]) -> None:
        self.chromium = FakeChromium(contexts)


class FakeStore:
    def __init__(self, config: ProviderConfig) -> None:
        self.config = config

    def load(self, provider_name: str) -> ProviderConfig:
        if provider_name != self.config.name:
            raise KeyError(provider_name)
        return self.config


def provider_config() -> ProviderConfig:
    return ProviderConfig(
        name="test",
        display_name="Test",
        url="https://example.com/",
        input_selector="textarea",
        response_selector=".response",
    )


class BrowserEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_or_create_replaces_closed_cached_page(self) -> None:
        config = provider_config()
        old_page = FakePage(closed=True)
        old_context = FakeContext(old_page)
        new_page = FakePage()
        new_context = FakeContext(new_page)
        engine = BrowserEngine(FakeStore(config))
        engine._playwright = FakePlaywright([new_context])
        old_handle = ProviderHandle(
            config=config,
            context=old_context,
            page=old_page,
            lock=asyncio.Lock(),
        )
        engine._handles[config.name] = old_handle

        handle = await engine._get_or_create(config.name)

        self.assertIsNot(handle, old_handle)
        self.assertIs(handle.context, new_context)
        self.assertEqual(old_context.close_calls, 1)
        self.assertIs(engine._handles[config.name], handle)

    async def test_create_handle_maximizes_chromium_window(self) -> None:
        config = provider_config()
        context = FakeContext(FakePage())
        engine = BrowserEngine(FakeStore(config))
        fake_playwright = FakePlaywright([context])
        engine._playwright = fake_playwright

        with (
            patch("app.browser_engine.load_browser_fingerprint_settings", return_value=BrowserFingerprintSettings()),
            patch.object(engine, "_maximize_window", new=AsyncMock()) as maximize_window,
        ):
            await engine._create_handle(config.name)

        launch_kwargs = fake_playwright.chromium.launch_kwargs[0]
        self.assertNotIn("executable_path", launch_kwargs)
        self.assertNotIn("viewport", launch_kwargs)
        self.assertNotIn("no_sandbox", launch_kwargs)
        self.assertEqual(launch_kwargs["user_agent"], DEFAULT_USER_AGENT)
        self.assertEqual(launch_kwargs["extra_http_headers"], default_extra_headers())
        self.assertEqual(launch_kwargs["locale"], "en-US")
        self.assertEqual(launch_kwargs["timezone_id"], "America/New_York")
        self.assertEqual(launch_kwargs["args"][0], "--window-size=1920,1080")
        self.assertIn("--no-sandbox", launch_kwargs["args"])
        self.assertIn("--disable-component-update", launch_kwargs["args"])
        self.assertIn("--disable-sync", launch_kwargs["args"])
        self.assertIn("--no-default-browser-check", launch_kwargs["args"])
        self.assertIn("--disable-features=ChromeWhatsNewUI", launch_kwargs["args"])
        self.assertIn("--start-maximized", launch_kwargs["args"])
        self.assertIn("--window-position=0,0", launch_kwargs["args"])
        self.assertIn("--window-size=1920,1080", launch_kwargs["args"])
        self.assertIn(f"--user-agent={DEFAULT_USER_AGENT}", launch_kwargs["args"])
        maximize_window.assert_awaited_once_with()
        self.assertEqual(len(context.init_scripts), 1)
        self.assertIn("Navigator.prototype, \"webdriver\"", context.init_scripts[0])
        self.assertIn("window.chrome, \"runtime\"", context.init_scripts[0])
        self.assertIn("window.navigator.permissions.query", context.init_scripts[0])
        self.assertIn("Navigator.prototype, \"plugins\"", context.init_scripts[0])
        self.assertIn('"en-US"', context.init_scripts[0])
        self.assertIn(
            'Object.defineProperty(navigator, \'platform\', { get: () => "Win32" });',
            context.init_scripts[0],
        )
        self.assertEqual(context.page.viewport_sizes, [{"width": 1920, "height": 1080}])
        self.assertEqual(
            context.page.evaluate_calls,
            ["window.moveTo(0,0); window.resizeTo(1920, 1080)"],
        )

    async def test_create_handle_uses_browser_fingerprint_overrides(self) -> None:
        config = provider_config()
        context = FakeContext(FakePage())
        engine = BrowserEngine(FakeStore(config))
        fake_playwright = FakePlaywright([context])
        engine._playwright = fake_playwright
        user_agent = USER_AGENT_PRESETS["Chrome 159 Linux"]
        browser_settings = BrowserFingerprintSettings(
            user_agent=user_agent,
            extra_headers={"Accept-Language": "fr-FR,fr;q=0.9"},
            disable_webdriver=False,
            locale="fr-FR",
            timezone="Europe/Paris",
            platform="Linux x86_64",
        )

        with (
            patch("app.browser_engine.load_browser_fingerprint_settings", return_value=browser_settings),
            patch.object(engine, "_maximize_window", new=AsyncMock()),
        ):
            await engine._create_handle(config.name)

        launch_kwargs = fake_playwright.chromium.launch_kwargs[0]
        self.assertEqual(launch_kwargs["user_agent"], user_agent)
        self.assertEqual(
            launch_kwargs["extra_http_headers"],
            {
                "Accept-Language": "fr-FR,fr;q=0.9",
                "Sec-CH-UA": '"Chromium";v="159", "Google Chrome";v="159", "Not?A_Brand";v="24"',
                "Sec-CH-UA-Mobile": "?0",
                "Sec-CH-UA-Platform": '"Linux"',
            },
        )
        self.assertEqual(launch_kwargs["locale"], "fr-FR")
        self.assertEqual(launch_kwargs["timezone_id"], "Europe/Paris")
        self.assertIn(f"--user-agent={user_agent}", launch_kwargs["args"])
        self.assertEqual(len(context.init_scripts), 1)
        self.assertIn("Navigator.prototype, \"webdriver\"", context.init_scripts[0])
        self.assertIn('"fr-FR"', context.init_scripts[0])
        self.assertIn(
            'Object.defineProperty(navigator, \'platform\', { get: () => "Linux x86_64" });',
            context.init_scripts[0],
        )

    async def test_login_starts_fresh_context_when_session_is_already_open(self) -> None:
        config = provider_config()
        old_page = FakePage()
        old_context = FakeContext(old_page)
        new_page = FakePage()
        new_context = FakeContext(new_page)
        engine = BrowserEngine(FakeStore(config))
        engine._playwright = FakePlaywright([new_context])
        old_handle = ProviderHandle(
            config=config,
            context=old_context,
            page=old_page,
            lock=asyncio.Lock(),
        )
        engine._handles[config.name] = old_handle

        runtime = await engine.login(config.name)
        handle = engine._handles[config.name]

        self.assertIs(handle.context, new_context)
        self.assertEqual(runtime.status, ProviderStatus.connected)
        self.assertEqual(old_context.close_calls, 1)
        self.assertEqual(old_page.goto_calls, 0)
        self.assertEqual(new_page.goto_calls, 1)
        self.assertEqual(new_page.goto_init_script_counts, [1])
        self.assertEqual(new_page.bring_to_front_calls, 1)

    async def test_context_stealth_script_is_added_before_provider_navigation(self) -> None:
        config = provider_config()
        page = FakePage()
        context = FakeContext(page)
        engine = BrowserEngine(FakeStore(config))
        engine._playwright = FakePlaywright([context])

        with patch.object(engine, "_maximize_window", new=AsyncMock()):
            handle = await engine._create_handle(config.name)
            await engine._goto_provider(handle)

        self.assertEqual(len(context.init_scripts), 1)
        self.assertEqual(page.goto_init_script_counts, [1])
        self.assertIn(STEALTH_INIT_SCRIPT.splitlines()[0], context.init_scripts[0])


class StreamDeltaTests(unittest.TestCase):
    def test_returns_full_text_when_nothing_emitted(self) -> None:
        self.assertEqual(_stream_delta("", "Hello"), "Hello")

    def test_returns_appended_suffix(self) -> None:
        self.assertEqual(_stream_delta("Hello", "Hello world"), " world")

    def test_returns_empty_when_text_unchanged(self) -> None:
        self.assertEqual(_stream_delta("Hello", "Hello"), "")

    def test_returns_empty_when_text_shrinks(self) -> None:
        self.assertEqual(_stream_delta("Hello world", "Hello"), "")

    def test_regrowth_after_shrink_does_not_duplicate(self) -> None:
        self.assertEqual(_stream_delta("Hello world", "Hello"), "")
        self.assertEqual(_stream_delta("Hello world", "Hello world"), "")

    def test_rerender_growth_emits_only_new_tail(self) -> None:
        self.assertEqual(_stream_delta("Hello wor", "Hello world"), "ld")

    def test_full_replacement_emits_new_text(self) -> None:
        self.assertEqual(_stream_delta("Hello", "Goodbye"), "Goodbye")

    def test_empty_current_returns_empty(self) -> None:
        self.assertEqual(_stream_delta("Hello", ""), "")


class ConversationPlanTests(unittest.TestCase):
    def test_empty_history_sends_everything_without_reset(self) -> None:
        messages = [ChatMessage(role="user", content="Hi")]

        new_messages, reset = _plan_conversation([], messages)

        self.assertEqual(new_messages, messages)
        self.assertFalse(reset)

    def test_extended_history_sends_only_new_tail(self) -> None:
        history = [
            ChatMessage(role="user", content="Hi"),
            ChatMessage(role="assistant", content="Hello"),
        ]
        messages = [
            *history,
            ChatMessage(role="user", content="How are you?"),
        ]

        new_messages, reset = _plan_conversation(history, messages)

        self.assertFalse(reset)
        self.assertEqual(new_messages, [ChatMessage(role="user", content="How are you?")])

    def test_diverged_history_resets_and_sends_everything(self) -> None:
        history = [ChatMessage(role="user", content="Hi")]
        messages = [ChatMessage(role="user", content="Different")]

        new_messages, reset = _plan_conversation(history, messages)

        self.assertTrue(reset)
        self.assertEqual(new_messages, messages)

    def test_identical_history_resets(self) -> None:
        history = [ChatMessage(role="user", content="Hi")]

        new_messages, reset = _plan_conversation(history, history)

        self.assertTrue(reset)
        self.assertEqual(new_messages, history)

    def test_content_shape_differences_still_match(self) -> None:
        history = [ChatMessage(role="user", content=[{"type": "text", "text": "Hi"}])]
        messages = [
            *history,
            ChatMessage(role="user", content="Next"),
        ]

        new_messages, reset = _plan_conversation(history, messages)

        self.assertFalse(reset)
        self.assertEqual(len(new_messages), 1)


class PromptBuildingTests(unittest.TestCase):
    def test_folds_system_messages_into_prompt(self) -> None:
        prompt = _build_prompt([
            ChatMessage(role="system", content="Be terse."),
            ChatMessage(role="user", content="Hi"),
        ])

        self.assertEqual(prompt, "system: Be terse.\n\nHi")

    def test_skips_empty_content(self) -> None:
        prompt = _build_prompt([
            ChatMessage(role="user", content=""),
            ChatMessage(role="user", content=None),
            ChatMessage(role="user", content="Hi"),
        ])

        self.assertEqual(prompt, "Hi")

    def test_content_to_text_handles_list_content(self) -> None:
        self.assertEqual(
            _content_to_text([{"type": "text", "text": "a"}, {"type": "image"}]),
            "a",
        )
        self.assertEqual(_content_to_text(None), "")
        self.assertEqual(_content_to_text("plain"), "plain")


class CommonPrefixTests(unittest.TestCase):
    def test_counts_matching_prefix(self) -> None:
        history = [
            ChatMessage(role="user", content="a"),
            ChatMessage(role="assistant", content="b"),
        ]
        messages = [
            ChatMessage(role="user", content="a"),
            ChatMessage(role="assistant", content="b"),
            ChatMessage(role="user", content="c"),
        ]

        self.assertEqual(_common_prefix_length(history, messages), 2)

    def test_stops_at_first_difference(self) -> None:
        history = [ChatMessage(role="user", content="a")]
        messages = [ChatMessage(role="user", content="z")]

        self.assertEqual(_common_prefix_length(history, messages), 0)


class StreamHistoryTests(unittest.IsolatedAsyncioTestCase):
    def make_engine(self) -> tuple[BrowserEngine, ProviderHandle]:
        config = provider_config()
        page = FakePage()
        context = FakeContext(page)
        engine = BrowserEngine(FakeStore(config))
        handle = ProviderHandle(
            config=config,
            context=context,
            page=page,
            lock=asyncio.Lock(),
        )
        engine._handles[config.name] = handle
        return engine, handle

    async def test_records_history_on_success(self) -> None:
        engine, handle = self.make_engine()

        async def fake_dom_stream(handle_arg, prompt):
            yield "Hello"
            yield " world"

        messages = [ChatMessage(role="user", content="Hi")]
        with (
            patch.object(engine, "_dom_stream", fake_dom_stream),
            patch.object(engine, "_save_session", new=AsyncMock()),
        ):
            chunks = [chunk async for chunk in engine.stream(handle.config.name, messages)]

        self.assertEqual(chunks, ["Hello", " world"])
        self.assertEqual(
            handle.history,
            [*messages, ChatMessage(role="assistant", content="Hello world")],
        )
        self.assertEqual(handle.status, ProviderStatus.connected)

    async def test_records_partial_history_on_client_abort(self) -> None:
        engine, handle = self.make_engine()

        async def fake_dom_stream(handle_arg, prompt):
            yield "Hello"
            yield " world"
            yield " never reached"

        messages = [ChatMessage(role="user", content="Hi")]
        with patch.object(engine, "_dom_stream", fake_dom_stream):
            stream = engine.stream(handle.config.name, messages)
            first = await stream.__anext__()
            second = await stream.__anext__()
            await stream.aclose()

        self.assertEqual([first, second], ["Hello", " world"])
        self.assertEqual(
            handle.history,
            [*messages, ChatMessage(role="assistant", content="Hello world")],
        )
        self.assertEqual(handle.status, ProviderStatus.connected)

    async def test_records_partial_history_on_cancellation(self) -> None:
        engine, handle = self.make_engine()

        async def fake_dom_stream(handle_arg, prompt):
            yield "Hello"
            yield " world"

        messages = [ChatMessage(role="user", content="Hi")]
        with patch.object(engine, "_dom_stream", fake_dom_stream):
            stream = engine.stream(handle.config.name, messages)
            await stream.__anext__()
            with self.assertRaises(asyncio.CancelledError):
                await stream.athrow(asyncio.CancelledError())

        self.assertEqual(
            handle.history,
            [*messages, ChatMessage(role="assistant", content="Hello")],
        )
        self.assertEqual(handle.status, ProviderStatus.connected)


if __name__ == "__main__":
    unittest.main()
