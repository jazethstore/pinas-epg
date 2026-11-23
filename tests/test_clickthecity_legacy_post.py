import os
import unittest
from datetime import date
from unittest.mock import patch

from scripts.refresh_core import ClickTheCitySource, SourceConfig
from scripts.update_epg import parse_clickthecity_legacy_html


class FakeHttp:
    def __init__(self, payload):
        self.payload = payload
        self.request = None

    def __call__(self, request, timeout):
        self.request = request
        return self.payload


class ClickTheCityLegacyPostTests(unittest.TestCase):
    def test_source_posts_expected_form_fields_and_netid(self):
        http = FakeHttp(b"<html></html>")
        source = ClickTheCitySource(
            SourceConfig("pbo", "clickthecity", "142", "https://www.clickthecity.com/tv/channels/pbo"),
            http, lambda: None,
        )
        source.fetch_schedule(date(2026, 11, 23))
        request = http.request
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://www.clickthecity.com/tv/channels/?netid=142")
        self.assertEqual(request.data, b"optDate=2026-11-23&optTime=00%3A00%3A00")
        self.assertEqual(request.headers["Content-type"], "application/x-www-form-urlencoded")


    def test_legacy_post_is_not_used_as_schedule_source_by_default(self):
        class SourceWithLegacyPost(FakeHttp):
            def __init__(self):
                super().__init__(b"Could not load channel data")
                self.post_calls = 0

            def fetch_schedule(self, schedule_date):
                self.post_calls += 1
                return b'<html><body>Could not load channel data</body></html>'

            def get(self, url, timeout=45):
                return (
                    b"Complete TV schedule and programming guide for November 23, 2026.\n"
                    + b"\n".join(
                        f"{hour}:00 AM - Confirmed Show {hour}".encode()
                        for hour in range(1, 10)
                    )
                )

        source = SourceWithLegacyPost()
        from scripts.update_epg import clickthecity_schedule, LA
        from datetime import datetime

        with patch.dict(os.environ, {"EPG_ENABLE_CLICKTHECITY_LEGACY_POST": "0"}):
            with patch("scripts.update_epg._fetch_clickthecity_browser_text", return_value=""):
                rows = clickthecity_schedule(
                    "https://www.clickthecity.com/tv/channels/gma",
                    minimum_rows=8,
                    source=source,
                    clock=lambda: datetime(2026, 11, 22, 10, 0, tzinfo=LA),
                )
        self.assertGreaterEqual(len(rows), 8)
        self.assertEqual(source.post_calls, 0)

    def test_parser_uses_explicit_source_start_and_stop_times(self):
        html = '''
        <table id="tvlistings"><tbody>
          <tr><td class="cPrg"><a href="/tv/channels/?starttime=8%3A00+AM&amp;endtime=9%3A00+AM">Morning News</a></td></tr>
          <tr><td class="cPrg"><a href="/tv/channels/?starttime=9%3A00+AM&amp;endtime=10%3A30+AM">Breakfast Show</a></td></tr>
        </tbody></table>
        '''
        rows = parse_clickthecity_legacy_html(html, date(2026, 11, 23))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], "Morning News")
        self.assertEqual(rows[0][2].hour, 17)
        self.assertEqual(rows[1][2].hour, 18)


if __name__ == "__main__":
    unittest.main()
