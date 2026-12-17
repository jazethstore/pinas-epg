import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from scripts.update_epg import should_refresh_clickthecity


LA = ZoneInfo("America/Los_Angeles")


def la_time(hour, minute=0):
    return datetime(2026, 12, 16, hour, minute, tzinfo=LA).astimezone(timezone.utc)


class OvernightClickTheCityScheduleTests(unittest.TestCase):
    def test_daytime_uses_normal_thirty_minute_cadence(self):
        for hour, minute in ((9, 0), (12, 30), (20, 30), (21, 0)):
            with self.subTest(hour=hour, minute=minute):
                self.assertTrue(should_refresh_clickthecity(la_time(hour, minute)))

    def test_overnight_runs_only_on_even_hours(self):
        for hour in (22, 0, 2, 4, 6, 8):
            with self.subTest(hour=hour):
                self.assertTrue(should_refresh_clickthecity(la_time(hour, 0)))

    def test_overnight_accepts_github_actions_startup_jitter(self):
        for hour, minute in ((22, 1), (22, 7), (0, 12), (2, 20), (4, 5), (6, 18), (8, 20)):
            with self.subTest(hour=hour, minute=minute):
                self.assertTrue(should_refresh_clickthecity(la_time(hour, minute)))

    def test_overnight_skips_late_half_hour_and_odd_hours(self):
        for hour, minute in ((21, 30), (22, 21), (22, 30), (23, 0), (0, 21), (0, 30), (1, 0),
                              (3, 0), (5, 0), (7, 0), (8, 21), (8, 30)):
            with self.subTest(hour=hour, minute=minute):
                self.assertFalse(should_refresh_clickthecity(la_time(hour, minute)))


if __name__ == "__main__":
    unittest.main()
