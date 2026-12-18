import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from scripts.update_epg import should_refresh_clickthecity


LA = ZoneInfo("America/Los_Angeles")


def la_time(hour, minute=0):
    return datetime(2026, 12, 16, hour, minute, tzinfo=LA).astimezone(timezone.utc)


class ClickTheCityManualRefreshTests(unittest.TestCase):
    def test_manual_and_push_refreshes_are_not_time_throttled(self):
        for hour, minute in ((0, 30), (6, 45), (8, 59), (9, 0),
                             (20, 59), (21, 0), (23, 30)):
            with self.subTest(hour=hour, minute=minute):
                self.assertTrue(should_refresh_clickthecity(la_time(hour, minute)))


if __name__ == "__main__":
    unittest.main()
