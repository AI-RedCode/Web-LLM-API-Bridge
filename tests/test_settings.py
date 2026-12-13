from __future__ import annotations

import unittest

from pydantic import ValidationError

from app.settings import (
    COMMON_TIMEZONES,
    DEFAULT_USER_AGENT,
    USER_AGENT_PLATFORM_MAP,
    USER_AGENT_PRESETS,
    BrowserFingerprintSettings,
    sec_chua_headers,
)


class BrowserFingerprintSettingsTests(unittest.TestCase):
    def test_accepts_browser_fingerprint_dropdown_values(self) -> None:
        settings = BrowserFingerprintSettings(
            user_agent=USER_AGENT_PRESETS["Safari 26 macOS"],
            timezone="Asia/Tokyo",
        )

        self.assertEqual(settings.user_agent, USER_AGENT_PRESETS["Safari 26 macOS"])
        self.assertEqual(settings.timezone, "Asia/Tokyo")
        self.assertIn("Europe/London", COMMON_TIMEZONES)
        self.assertGreaterEqual(len(COMMON_TIMEZONES), 20)
        self.assertEqual(USER_AGENT_PRESETS["Custom"], DEFAULT_USER_AGENT)
        self.assertEqual(USER_AGENT_PRESETS["Chrome 159 Windows"], DEFAULT_USER_AGENT)
        self.assertEqual(len(USER_AGENT_PRESETS), 11)
        self.assertEqual(USER_AGENT_PLATFORM_MAP["Chrome 159 Windows"], "Win32")
        self.assertEqual(USER_AGENT_PLATFORM_MAP["Chrome 159 macOS"], "MacIntel")
        self.assertEqual(USER_AGENT_PLATFORM_MAP["Chrome Mobile Android"], "Linux armv8l")
        self.assertIsNone(USER_AGENT_PLATFORM_MAP["Custom"])

    def test_accepts_custom_browser_fingerprint_user_agent(self) -> None:
        settings = BrowserFingerprintSettings(user_agent="Custom Agent")

        self.assertEqual(settings.user_agent, "Custom Agent")

    def test_rejects_non_dropdown_browser_fingerprint_timezone(self) -> None:
        with self.assertRaises(ValidationError):
            BrowserFingerprintSettings(timezone="Mars/Olympus_Mons")


class SecChuaHeadersTests(unittest.TestCase):
    def test_chrome_windows_headers(self) -> None:
        headers = sec_chua_headers(USER_AGENT_PRESETS["Chrome 159 Windows"])

        self.assertEqual(
            headers["Sec-CH-UA"],
            '"Chromium";v="159", "Google Chrome";v="159", "Not?A_Brand";v="24"',
        )
        self.assertEqual(headers["Sec-CH-UA-Mobile"], "?0")
        self.assertEqual(headers["Sec-CH-UA-Platform"], '"Windows"')

    def test_edge_headers_use_edge_brand(self) -> None:
        headers = sec_chua_headers(USER_AGENT_PRESETS["Edge 159 Windows"])

        self.assertIn('"Microsoft Edge";v="159"', headers["Sec-CH-UA"])
        self.assertNotIn("Google Chrome", headers["Sec-CH-UA"])

    def test_opera_headers_use_opera_brand_and_chromium_core(self) -> None:
        headers = sec_chua_headers(USER_AGENT_PRESETS["Opera Windows"])

        self.assertIn('"Opera";v="142"', headers["Sec-CH-UA"])
        self.assertIn('"Chromium";v="158"', headers["Sec-CH-UA"])

    def test_mobile_android_headers(self) -> None:
        headers = sec_chua_headers(USER_AGENT_PRESETS["Chrome Mobile Android"])

        self.assertEqual(headers["Sec-CH-UA-Mobile"], "?1")
        self.assertEqual(headers["Sec-CH-UA-Platform"], '"Android"')

    def test_firefox_and_safari_send_no_client_hints(self) -> None:
        self.assertEqual(sec_chua_headers(USER_AGENT_PRESETS["Firefox 162 Windows"]), {})
        self.assertEqual(sec_chua_headers(USER_AGENT_PRESETS["Safari 26 macOS"]), {})


class BrowserFingerprintHeaderDerivationTests(unittest.TestCase):
    def test_derives_client_hints_from_user_agent(self) -> None:
        settings = BrowserFingerprintSettings(
            user_agent=USER_AGENT_PRESETS["Chrome 159 Linux"],
            extra_headers={"Accept-Language": "fr-FR,fr;q=0.9"},
        )

        self.assertEqual(settings.extra_headers["Accept-Language"], "fr-FR,fr;q=0.9")
        self.assertIn('"Chromium";v="159"', settings.extra_headers["Sec-CH-UA"])
        self.assertEqual(settings.extra_headers["Sec-CH-UA-Platform"], '"Linux"')

    def test_replaces_stale_client_hints(self) -> None:
        settings = BrowserFingerprintSettings(
            user_agent=USER_AGENT_PRESETS["Firefox 162 Windows"],
            extra_headers={
                "Accept-Language": "en-US,en;q=0.9",
                "Sec-CH-UA": '"Chromium";v="124", "Google Chrome";v="124"',
                "Sec-CH-UA-Mobile": "?0",
                "Sec-CH-UA-Platform": '"Windows"',
            },
        )

        self.assertNotIn("Sec-CH-UA", settings.extra_headers)
        self.assertNotIn("Sec-CH-UA-Mobile", settings.extra_headers)
        self.assertNotIn("Sec-CH-UA-Platform", settings.extra_headers)


if __name__ == "__main__":
    unittest.main()
