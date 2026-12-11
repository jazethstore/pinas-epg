import unittest
from datetime import datetime
from unittest.mock import patch

from scripts.update_epg import LA, clickthecity_schedule


class StaticSource:
    def get(self, url, timeout=45):
        return b"Could not load channel data"


class ClickTheCityBrowserFallbackTests(unittest.TestCase):
    def test_browser_fallback_tries_beta_host_after_primary_shell_fails(self):
        page = ["Complete TV schedule and programming guide for November 23, 2026.\n"]
        for index in range(9):
            hour = index + 1
            page.append(f"{hour}:00 AM – Verified Show {index}\n")
        valid_page = "".join(page)

        def render(url):
            if "beta.clickthecity.com" in url:
                return valid_page
            return "Could not load channel data"

        with patch("scripts.update_epg._fetch_clickthecity_browser_text", side_effect=render) as browser:
            rows = clickthecity_schedule(
                "https://www.clickthecity.com/tv/channels/viva",
                minimum_rows=8,
                source=StaticSource(),
                clock=lambda: datetime(2026, 11, 22, 10, 0, tzinfo=LA),
            )

        self.assertGreaterEqual(len(rows), 8)
        self.assertEqual(rows[0][1], "Verified Show 0")
        self.assertEqual(browser.call_count, 2, "only canonical and beta pages should be rendered")
        self.assertIn("https://www.clickthecity.com/tv/channels/viva", browser.call_args_list[0].args[0])
        self.assertIn("beta.clickthecity.com", browser.call_args_list[1].args[0])


if __name__ == "__main__":
    unittest.main()
