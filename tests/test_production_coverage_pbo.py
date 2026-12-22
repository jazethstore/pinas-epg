from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts import validate_production_coverage as production


def _pbo_root(first_start):
    root = ET.Element("tv")
    # Three hours of consecutive, real programme intervals from the source's
    # first listing. XMLTV timestamps are Pacific local time.
    starts = [first_start, "20261217103000 -0800", "20261217113000 -0800"]
    stops = ["20261217103000 -0800", "20261217113000 -0800", "20261217123000 -0800"]
    for start, stop in zip(starts, stops):
        ET.SubElement(root, "programme", {"channel": "pbo", "start": start, "stop": stop})
    return root


class PboProductionCoverageTests(unittest.TestCase):
    def test_production_policy_enables_verified_pbo_daily_signon(self):
        self.assertEqual(
            production.POLICY["pbo"],
            {"allow_pbo_daily_signon": True},
        )

    def test_final_gate_accepts_exact_0130_manila_pbo_signon(self):
        # 09:00 Los Angeles on Dec 17 is 01:00 Manila on Dec 18.
        now = datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc)
        with patch.dict(production.__dict__, {"POLICY": {"pbo": production.POLICY["pbo"]}}):
            production.validate(_pbo_root("20261217093000 -0800"), now=now)

    def test_final_gate_rejects_non_0130_pbo_first_listing(self):
        now = datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc)
        with patch.dict(production.__dict__, {"POLICY": {"pbo": production.POLICY["pbo"]}}):
            with self.assertRaisesRegex(RuntimeError, "7-minute gap"):
                production.validate(_pbo_root("20261217093700 -0800"), now=now)

    def test_recent_incomplete_fetch_cannot_defer_lkg_with_only_one_hour_future(self):
        now = datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc)
        root = ET.Element("tv")
        ET.SubElement(root, "programme", {
            "channel": "pbo",
            "start": "20261217090000 -0800",
            "stop": "20261217100000 -0800",
        })
        state = {"channels": {"pbo": {
            "source_kind": "clickthecity",
            "source_id": "142",
            "last_successful_fetch_utc": (now - timedelta(hours=1)).isoformat(),
            "last_refresh_failure_utc": (now - timedelta(minutes=5)).isoformat(),
            "last_refresh_status": "incomplete",
        }}}
        with patch.dict(production.__dict__, {"POLICY": {"pbo": production.POLICY["pbo"]}}):
            with self.assertRaisesRegex(RuntimeError, "Future coverage validation failed"):
                production.validate(root, now=now, freshness_state=state)

    def test_recent_incomplete_fetch_may_defer_only_when_lkg_covers_three_hours(self):
        now = datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc)
        state = {"channels": {"pbo": {
            "source_kind": "clickthecity",
            "source_id": "142",
            "last_successful_fetch_utc": (now - timedelta(hours=1)).isoformat(),
            "last_refresh_failure_utc": (now - timedelta(minutes=5)).isoformat(),
            "last_refresh_status": "incomplete",
        }}}
        with patch.dict(production.__dict__, {"POLICY": {"pbo": production.POLICY["pbo"]}}):
            production.validate(
                _pbo_root("20261217093000 -0800"),
                now=now,
                freshness_state=state,
            )


if __name__ == "__main__":
    unittest.main()
