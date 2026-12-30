"""Regression checks for valid source schedules at date/duplicate boundaries."""
from datetime import datetime, date, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET
import json

from scripts.deps import enabled_clickthecity_owners
from scripts.update_epg import (
    LA, fmt_dt, parse_tvpassport_text, refresh_clickthecity_channel_with_coverage,
    refresh_streamingtvguides_channel, parse_clickthecity_json,
)


def ctc_payload(owner, days):
    return {"status": True, "data": {"details": {"network_id": owner.source_id},
        "sched": [{"date": day.strftime("%A, %B") + f" {day.day}", "sched": [
            {"time": time, "title": title} for time, title in rows]} for day, rows in days]}}


class SourceRolloverRegressionTests(TestCase):
    def test_eight_clickthecity_owners_accept_previous_day_and_new_year(self):
        manila = ZoneInfo("Asia/Manila")
        for today in (date(2027, 1, 1), date(2026, 12, 31), date(2027, 3, 15)):
            now = datetime.combine(today, datetime.min.time(), manila) + timedelta(minutes=10)
            days = [(today - timedelta(days=1), [("11:00 PM", "Late movie")]),
                    (today, [("1:00 AM", "First show"), ("3:00 AM", "Second show"),
                             ("5:00 AM", "Third show"), ("7:00 AM", "Final boundary")])]
            for owner in enabled_clickthecity_owners():
                with self.subTest(today=today, channel=owner.channel_id):
                    source = Mock(config=owner)
                    source.get.return_value = json.dumps(ctc_payload(owner, days)).encode()
                    root = ET.Element("tv")
                    count = refresh_clickthecity_channel_with_coverage(
                        root, owner.channel_id, owner.url, owner.min_rows,
                        source=source, clock=lambda: now)
                    self.assertEqual(count, 4)
                    current = root.findall("programme")[0]
                    self.assertEqual(current.findtext("title"), "Late movie")
                    self.assertEqual(current.get("start"), fmt_dt((now-timedelta(hours=1,minutes=10)).astimezone(LA)))
                    self.assertEqual(source.get.call_count, 1)

    def test_yesterday_alone_cannot_pass_fresh_coverage(self):
        owner = enabled_clickthecity_owners()[0]
        today = date(2027, 1, 1)
        now = datetime(2027, 1, 1, 9, tzinfo=ZoneInfo("Asia/Manila"))
        source = Mock(config=owner)
        source.get.return_value = json.dumps(ctc_payload(owner, [
            (today-timedelta(days=1), [("10:00 AM", "Old movie"), ("12:00 PM", "Old tail")])
        ])).encode()
        root = ET.Element("tv")
        with self.assertRaises(RuntimeError):
            refresh_clickthecity_channel_with_coverage(root, owner.channel_id, owner.url,
                source=source, clock=lambda: now)
        self.assertEqual(len(root), 0)

    def test_wrong_identity_still_rejected_on_rollover(self):
        owner = enabled_clickthecity_owners()[0]
        with self.assertRaisesRegex(ValueError, "network_id mismatch"):
            parse_clickthecity_json(ctc_payload(owner, []), expected_netid="wrong", today=date(2027,1,1))

    def test_kapatid_duplicate_same_start_does_not_move_schedule_to_tomorrow(self):
        rows = parse_tvpassport_text("11:00 PM\nLate show\n11:00 PM\nLate show\n1:00 AM\nEarly show\n3:00 AM\nNext show", date(2026,12,31))
        self.assertEqual([(start.isoformat(), title) for start,title in rows], [
            ("2026-12-31T23:00:00-08:00","Late show"),
            ("2027-01-01T01:00:00-08:00","Early show"),
            ("2027-01-01T03:00:00-08:00","Next show")])

    def test_kapatid_conflicting_duplicate_is_not_a_new_day(self):
        with self.assertRaisesRegex(ValueError, "conflicting titles"):
            parse_tvpassport_text("9:00 AM\nNews\n9:00 AM\nDifferent show\n11:00 AM\nMovie", date(2026,12,31))

    def test_both_streamingtvguides_channels_rollback_legacy_coalescing_when_coverage_fails(self):
        now = datetime(2026,12,10,20,25,tzinfo=timezone.utc)
        sample = "Current listings in UTC.\nThu, Dec 10 8:00 PM\nMovie One\nThu, Dec 10 9:00 PM\nFinal boundary"
        for channel in ("cinemaone","tfc"):
            with self.subTest(channel=channel):
                root = ET.Element("tv")
                for start,stop in [("20261210120000 -0800","20261210122504 -0800"),
                                   ("20261210122504 -0800","20261210140000 -0800")]:
                    row = ET.SubElement(root,"programme",{"channel":channel,"start":start,"stop":stop})
                    ET.SubElement(row,"title").text = "Existing movie"
                    ET.SubElement(row,"desc").text = f"Schedule source: StreamingTVGuides {channel}"
                before = ET.tostring(root)
                source = Mock(config=SimpleNamespace(min_rows=1))
                source.fetch_schedule_text.return_value=sample
                with self.assertRaisesRegex(RuntimeError, "not the next 3 hours"):
                    refresh_streamingtvguides_channel(root,channel_id=channel,source=source,clock=lambda:now)
                self.assertEqual(ET.tostring(root), before)
