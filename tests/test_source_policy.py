import unittest
from pathlib import Path

from scripts.deps import DEFAULT_REGISTRY
from scripts.source_watchdog import build_report
from scripts.update_epg import parse_tvpassport_text
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta


class PermanentSourcePolicyTests(unittest.TestCase):
    def test_cinema_one_is_an_active_clickthecity_source(self):
        owner = DEFAULT_REGISTRY["cinemaone"]
        self.assertEqual(owner.kind, "clickthecity")
        self.assertTrue(owner.enabled)
        self.assertTrue(owner.required)
        self.assertEqual(owner.url, "https://www.clickthecity.com/tv/channels/cinema-one")

    def test_watchdog_does_not_report_active_cinema_one_as_disabled(self):
        root = ET.Element("tv")
        ET.SubElement(root, "programme", {
            "channel": "cinemaone",
            "start": "20261208090000 -0800",
            "stop": "20261208100000 -0800",
        })
        report = build_report(root, datetime(2026, 12, 8, 17, tzinfo=timezone.utc))
        self.assertNotIn("NO ACTIVE SOURCE [cinemaone]", report)

    def test_updater_only_classifies_disabled_retained_sources_as_inactive(self):
        updater = (Path(__file__).resolve().parents[1] / "scripts" / "update_epg.py").read_text(encoding="utf-8")
        self.assertIn('owner.kind == "retained" and not owner.enabled', updater)
        self.assertNotIn('no_active_source_channels = {"cinemaone"}', updater)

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

    def test_tvpassport_source_accepts_tfc_station_heading(self):
        from scripts.refresh_core import TVPassportSource, SourceConfig
        source = TVPassportSource(
            SourceConfig(channel_id="tfc", kind="tvpassport", source_id="10097",
                         url="https://www.tvpassport.com/tv-listings/stations/tfc-the-filipino-channel-hd/10097"),
            lambda *args, **kwargs: None,
            lambda: datetime(2026, 12, 9, tzinfo=timezone.utc),
        )
        self.assertEqual(source.config.channel_id, "tfc")

    def test_tfc_uses_pacific_tvpassport_refresh_and_no_epgpw_code(self):
        owner = DEFAULT_REGISTRY["tfc"]
        self.assertEqual((owner.kind, owner.source_id), ("tvpassport", "10097"))
        self.assertTrue(owner.enabled)
        updater = (Path(__file__).resolve().parents[1] / "scripts" / "update_epg.py").read_text(encoding="utf-8").casefold()
        refresh_core = (Path(__file__).resolve().parents[1] / "scripts" / "refresh_core.py").read_text(encoding="utf-8").casefold()
        self.assertIn("refresh_tvpassport_tfc", updater)
        self.assertNotIn("epg.pw", updater)
        self.assertNotIn("epgpw", refresh_core)
        self.assertNotIn("epg.pw", updater)
        self.assertNotIn("no active source [tfc]", updater)


if __name__ == "__main__":
    unittest.main()
