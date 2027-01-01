"""Actual per-provider verification times, and off-air metadata fail-closed."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET
from scripts import update_epg
from scripts.deps import DEFAULT_REGISTRY
from scripts.freshness_state import parse_aware_timestamp
from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air
from scripts.source_watchdog import build_report
from scripts.recover_stale_refresh import freshness_is_stale

class VerificationTimeTests(unittest.TestCase):
    def test_each_verified_provider_keeps_its_own_time_not_batch_end(self):
        start = datetime(2027, 1, 1, 20, 0, tzinfo=timezone.utc)
        now = [start]
        def clock():
            return now[0]
        def tick(value, seconds=60):
            now[0] += timedelta(seconds=seconds)
            return value
        root = ET.Element("tv")
        initial = {"channels": {}}
        expected = {}
        for channel, owner in DEFAULT_REGISTRY.items():
            ET.SubElement(root, "channel", {"id": channel})
            row = ET.SubElement(root, "programme", {
                "channel": channel, "start": update_epg.fmt_dt(start-timedelta(hours=1)),
                "stop": update_epg.fmt_dt(start+timedelta(days=1)),
            })
            ET.SubElement(row, "title").text = "Verified existing programme"
            initial["channels"][channel] = {
                "source_kind": owner.kind, "source_id": owner.source_id,
                "last_successful_fetch_utc": (start-timedelta(hours=1)).isoformat(),
            }
        def ctc(_root, channel_id, *_args, **_kwargs):
            tick(1, 30)
            expected[channel_id] = clock().isoformat()
            return 1
        def single(channel_id, seconds):
            def refresh(*args, **kwargs):
                tick(1, seconds)
                expected[channel_id] = clock().isoformat()
                return 1
            return refresh
        def combined(*args, **kwargs):
            tick(1, 60)
            for channel in ("gma_news_tv_410428", "gma_life_tv_410427"):
                expected[channel] = clock().isoformat()
            return {"gma_news_tv_410428": 1, "gma_life_tv_410427": 1}
        sources = {channel: Mock() for channel in DEFAULT_REGISTRY}
        sources["gmapinoytv_asia"].fetch_feed.side_effect = RuntimeError("no listings")
        cwd = os.getcwd()
        with TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                ET.ElementTree(root).write("pinas_epg001.xml")
                Path("source_freshness.json").write_text(json.dumps(initial))
                with patch.multiple(update_epg, utc_clock=clock, sleep=lambda _: None,
                                    build_source_registry=Mock(return_value=sources),
                                    refresh_clickthecity_channel_with_coverage=ctc,
                                    refresh_streamingtvguides_cinemaone=single("cinemaone", 60),
                                    refresh_streamingtvguides_channel=single("tfc", 60),
                                    refresh_tvpassport_kapatid=single("kapatid_tv5", 1200),
                                    refresh_allepgneedko_gma_channels=combined):
                    update_epg.main()
                state = json.loads(Path("source_freshness.json").read_text())
                self.assertEqual(len(expected), 13)
                for channel, expected_at in expected.items():
                    with self.subTest(channel=channel):
                        self.assertEqual(state["channels"][channel]["last_successful_fetch_utc"], expected_at)
                self.assertGreater(state["updated_at_utc"], state["channels"]["pbo"]["last_successful_fetch_utc"])
                self.assertEqual(state["channels"]["gmapinoytv_asia"]["last_successful_fetch_utc"], initial["channels"]["gmapinoytv_asia"]["last_successful_fetch_utc"])
                # At 12:39 PM, early source verification is stale while the
                # later providers and global publish timestamp are much newer.
                check_at = start + timedelta(minutes=39)
                self.assertTrue(freshness_is_stale(state, check_at))
                report, failed = build_report(ET.parse("pinas_epg001.xml").getroot(), state, check_at)
                self.assertTrue(failed)
                self.assertIn("STALE SOURCE [pbo]", report)
            finally:
                os.chdir(cwd)

    def test_off_air_observation_must_have_occurred_during_off_air_window(self):
        now = datetime(2027, 1, 1, 15, 35, tzinfo=timezone.utc) # 23:35 Manila
        record = {"source_kind": "clickthecity", "source_id": "2",
                  "last_verified_off_air_utc": (now-timedelta(minutes=10)).isoformat()}
        self.assertFalse(has_recent_verified_gma_gtv_off_air("gma", record, now))
        record["last_verified_off_air_utc"] = (now-timedelta(minutes=5)).isoformat()
        self.assertTrue(has_recent_verified_gma_gtv_off_air("gma", record, now))

    def test_out_of_range_offset_is_not_valid_freshness(self):
        self.assertIsNone(parse_aware_timestamp("0001-01-01T00:00:00+23:00"))
        self.assertIsNone(parse_aware_timestamp("9999-12-31T23:59:59-23:00"))
        record = {"source_kind":"clickthecity", "source_id":"2",
                  "last_verified_off_air_utc":"9999-12-31T23:59:59-23:00"}
        self.assertFalse(has_recent_verified_gma_gtv_off_air("gma", record, datetime(2027,1,1,17,0,tzinfo=timezone.utc)))
