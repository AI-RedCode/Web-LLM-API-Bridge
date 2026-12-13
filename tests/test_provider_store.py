from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.models import ProviderCreateRequest
from app.provider_store import ProviderStore


def provider_request(name: str = "test") -> ProviderCreateRequest:
    return ProviderCreateRequest(
        name=name,
        display_name="Test",
        url="https://example.com/",
        input_selector="textarea",
        response_selector=".response",
    )


class ProviderStoreTests(unittest.TestCase):
    def test_toggle_flips_enabled_and_saves(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = ProviderStore(Path(temp_dir))
            store.upsert(provider_request())

            disabled = store.toggle("test")
            reloaded = store.load("test")

            self.assertFalse(disabled.enabled)
            self.assertFalse(reloaded.enabled)

            enabled = store.toggle("test")

            self.assertTrue(enabled.enabled)
            self.assertTrue(store.load("test").enabled)

    def test_delete_removes_provider_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = ProviderStore(Path(temp_dir))
            store.upsert(provider_request())

            store.delete("test")

            self.assertFalse(store.exists("test"))

    def test_loads_provider_json_with_legacy_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            providers_dir = Path(temp_dir)
            (providers_dir / "legacy.json").write_text(
                json.dumps(
                    {
                        "name": "legacy",
                        "display_name": "Legacy",
                        "url": "https://example.com/",
                        "mode": "dom",
                        "stream_url_pattern": "/api/chat",
                        "input_selector": "textarea",
                        "response_selector": ".response",
                    }
                ),
                encoding="utf-8",
            )
            store = ProviderStore(providers_dir)

            provider = store.load("legacy")

            self.assertEqual(provider.name, "legacy")
            self.assertEqual(
                [name.name for name in store.list()],
                ["legacy"],
            )


if __name__ == "__main__":
    unittest.main()
