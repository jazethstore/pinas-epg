import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from scripts.recover_stale_refresh import freshness_is_stale, next_refresh_is_imminent, parse_time


class StaleRefreshRecoveryTests(unittest.TestCase):
    def test_freshness_threshold_is_45_minutes(self):
        now = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)
        fresh = {"updated_at_utc": (now - timedelta(minutes=44)).isoformat()}
        stale = {"updated_at_utc": (now - timedelta(minutes=46)).isoformat()}
        self.assertFalse(freshness_is_stale(fresh, now))
        self.assertTrue(freshness_is_stale(stale, now))

    def test_missing_or_invalid_timestamp_is_stale(self):
        now = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)
        self.assertTrue(freshness_is_stale({}, now))
        self.assertTrue(freshness_is_stale({"updated_at_utc": "not-a-time"}, now))

    def test_next_normal_trigger_within_five_minutes_is_deferred(self):
        la = ZoneInfo("America/Los_Angeles")
        self.assertTrue(next_refresh_is_imminent(datetime(2026, 12, 22, 9, 35, tzinfo=la)))
        self.assertFalse(next_refresh_is_imminent(datetime(2026, 12, 22, 9, 44, tzinfo=la)))

    def test_next_refresh_tick_after_minute_37_is_next_hour_minute_07(self):
        la = ZoneInfo("America/Los_Angeles")
        self.assertFalse(next_refresh_is_imminent(datetime(2026, 12, 22, 9, 59, tzinfo=la)))


if __name__ == "__main__":
    unittest.main()
