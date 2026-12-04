import unittest
from pathlib import Path

from scripts.deps import DEFAULT_REGISTRY
from scripts.source_watchdog import build_report
from scripts.update_epg import parse_tvpassport_text
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta


class PermanentSourcePolicyTests(unittest.TestCase):
    def test_no_active_source_channels_are_disabled_and_optional(self):
        for channel_id in ("cinemaone", "tfc"):
            owner = DEFAULT_REGISTRY[channel_id]
            with self.subTest(channel=channel_id):
                self.assertEqual(owner.kind, "retained")
                self.assertFalse(owner.enabled)
                self.assertFalse(owner.required)

    def test_watchdog_reports_retained_rows_and_expiry_without_fabricating_data(self):
        root = ET.Element("tv")
        ET.SubElement(root, "programme", {
            "channel": "cinemaone",
            "start": "20261201090000 -0800",
            "stop": "20261201100000 -0800",
        })
        report = build_report(root, datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertIn("NO ACTIVE SOURCE [cinemaone]", report)
        self.assertIn("retained_rows=1", report)
        self.assertIn("retained_data_expired=YES", report)
        self.assertIn("NO ACTIVE SOURCE [tfc]", report)
        self.assertNotIn("NO ACTIVE SOURCE [kapatid_tv5]", report)

    def test_updater_emits_no_active_source_status_for_retained_channels(self):
        updater = (Path(__file__).resolve().parents[1] / "scripts" / "update_epg.py").read_text(encoding="utf-8")
        self.assertIn("NO ACTIVE SOURCE", updater)
        for channel_id in ("cinemaone", "tfc"):
            self.assertIn(channel_id, updater)

    def test_kapatid_tv5_uses_tvpassport_and_not_retained_owner(self):
        owner = DEFAULT_REGISTRY["kapatid_tv5"]
        self.assertEqual(owner.kind, "tvpassport")
        self.assertEqual(owner.source_id, "11379")
        self.assertTrue(owner.enabled)
        self.assertTrue(owner.required)

    def test_tvpassport_parser_keeps_pacific_local_starts_and_titles(self):
        sample = """TV Schedule for Kapatid TV5
Friday, December 4th TV listings for Kapatid TV5
Your Time Zone:
Select
9:00 AM
Frontline Pilipinas
Newscast anchored by journalists.
10:00 AM
Kusina ni Mamang
Pokwang showcases popular dishes.
11:00 AM
Wanted
Host helps ordinary citizens.
"""
        from datetime import date
        rows = parse_tvpassport_text(sample, date(2026, 12, 4))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0].strftime("%Y%m%d%H%M%S %z"), "20261204090000 -0800")
        self.assertEqual(rows[0][1], "Frontline Pilipinas")
        self.assertEqual(rows[1][1], "Kusina ni Mamang")

    def test_retired_provider_is_forbidden_in_registry_and_updater_implementation(self):
        root = Path(__file__).resolve().parents[1]
        paths = (
            root / "scripts" / "deps.py",
            root / "scripts" / "update_epg.py",
            root / "scripts" / "refresh_core.py",
        )
        forbidden = ("epgpw", "epg.pw", "epg-pw", "epg_pw")
        for path in paths:
            source = path.read_text(encoding="utf-8").casefold()
            with self.subTest(path=path.name):
                for token in forbidden:
                    self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
