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

    def test_overnight_accepts_the_delayed_half_hour_cron_invocation(self):
        # Workflow cron is */30. The :00 invocation is intentionally skipped;
        # the :30 invocation is accepted even when the runner starts late.
        for hour, minute in ((22, 30), (22, 42), (22, 50), (0, 31), (0, 59),
                             (2, 42), (4, 45), (6, 50), (8, 59)):
            with self.subTest(hour=hour, minute=minute):
                self.assertTrue(should_refresh_clickthecity(la_time(hour, minute)))

    def test_overnight_skips_the_top_of_hour_invocation_and_odd_hours(self):
        for hour, minute in ((21, 30), (22, 0), (22, 12), (22, 29), (23, 42),
                             (0, 0), (0, 12), (1, 42), (3, 42), (5, 42),
                             (7, 42), (8, 0), (8, 12), (8, 29)):
            with self.subTest(hour=hour, minute=minute):
                self.assertFalse(should_refresh_clickthecity(la_time(hour, minute)))


if __name__ == "__main__":
    unittest.main()
