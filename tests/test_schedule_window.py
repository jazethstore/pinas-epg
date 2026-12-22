import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from scripts.schedule_window import is_active_refresh_window


LA = ZoneInfo("America/Los_Angeles")


class ScheduleWindowTests(unittest.TestCase):
    def test_refresh_window_includes_eight_thirty_and_excludes_nine_pm(self):
        cases = (
            (8, 29, False),
            (8, 30, True),
            (8, 59, True),
            (9, 0, True),
            (12, 30, True),
            (20, 59, True),
            (21, 0, False),
            (23, 59, False),
            (0, 0, False),
        )
        for hour, minute, expected in cases:
            with self.subTest(hour=hour, minute=minute):
                now = datetime(2026, 12, 16, hour, minute, tzinfo=LA)
                self.assertEqual(is_active_refresh_window(now), expected)

    def test_utc_instants_are_converted_to_los_angeles_time(self):
        before_eight_thirty = datetime(2026, 12, 16, 16, 29, tzinfo=ZoneInfo("UTC"))
        at_eight_thirty = datetime(2026, 12, 16, 16, 30, tzinfo=ZoneInfo("UTC"))
        self.assertFalse(is_active_refresh_window(before_eight_thirty))
        self.assertTrue(is_active_refresh_window(at_eight_thirty))


if __name__ == "__main__":
    unittest.main()
