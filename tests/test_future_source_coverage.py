import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from scripts.deps import DEFAULT_REGISTRY
from scripts.update_epg import refresh_gma_pinoy_with_backup
from scripts.source_watchdog import build_report
from scripts.recover_stale_refresh import required_programme_coverage_gaps
from scripts.source_coverage import has_current_programme, latest_verified_stop

NOW = datetime(2026, 12, 29, 16, 30, tzinfo=timezone.utc)
GMA = "gmapinoytv_asia"


def programme(root, channel, start, stop, title="Real programme"):
    row = ET.SubElement(root, "programme", {
        "channel": channel, "start": start.strftime("%Y%m%d%H%M%S %z"),
        "stop": stop.strftime("%Y%m%d%H%M%S %z"),
    })
    ET.SubElement(row, "title").text = title
    return row


def source_batch(start):
    feed = ET.Element("tv")
    for i in range(8):
        programme(feed, GMA, start+timedelta(minutes=30*i), start+timedelta(minutes=30*(i+1)))
    return feed


def fixture():
    root = ET.Element("tv")
    state = {"channels": {}}
    for key, owner in DEFAULT_REGISTRY.items():
        programme(root, key, NOW-timedelta(minutes=10), NOW+timedelta(hours=4))
        state["channels"][key] = {"source_kind": owner.kind, "source_id": owner.source_id,
                                  "last_successful_fetch_utc": NOW.isoformat()}
    return root, state


class FutureCoverageTests(unittest.TestCase):
    def test_future_only_primary_uses_backup_instead_of_reporting_false_success(self):
        root = ET.Element("tv")
        primary = Mock()
        primary.fetch_channel_for_date.side_effect = [source_batch(NOW+timedelta(hours=1))] + [ET.Element("tv")]*3
        backup = Mock()
        backup.fetch_feed.return_value = source_batch(NOW-timedelta(minutes=15))
        count, identity = refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
        self.assertEqual(count, 8)
        self.assertEqual(identity, ("epg_pw", "491168"))
        self.assertTrue(has_current_programme(root.findall("programme"), NOW))

    def test_primary_retained_current_programme_still_valid(self):
        root = ET.Element("tv")
        existing = programme(root, GMA, NOW-timedelta(minutes=10), NOW+timedelta(minutes=10))
        before = ET.tostring(existing)
        primary, backup = Mock(), Mock()
        primary.fetch_channel_for_date.side_effect = [source_batch(NOW+timedelta(minutes=10))] + [ET.Element("tv")]*3
        _, identity = refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
        self.assertEqual(identity, ("filmtheque", "gma-pinoy-tv-sg"))
        backup.fetch_feed.assert_not_called()
        self.assertEqual(ET.tostring(existing), before)

    def test_backup_marker_cannot_be_reported_as_success(self):
        root = ET.Element("tv")
        primary, backup = Mock(), Mock()
        primary.fetch_channel_for_date.side_effect = RuntimeError("no schedule")
        feed = source_batch(NOW - timedelta(minutes=15))
        feed[0].find("title").text = "Schedule information not published"
        backup.fetch_feed.return_value = feed
        with self.assertRaisesRegex(RuntimeError, "approved backup lacks"):
            refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
        self.assertEqual(len(root), 0)

    def test_fresh_future_only_gma_is_warning_and_does_not_trigger_recovery(self):
        root, state = fixture()
        root.find(f"programme[@channel='{GMA}']").set("start", (NOW+timedelta(minutes=1)).strftime("%Y%m%d%H%M%S %z"))
        report, failed = build_report(root, state, now=NOW)
        self.assertFalse(failed, report)
        self.assertIn("OPTIONAL WARNING", report)
        self.assertIn("current programme gap", report)
        self.assertEqual(required_programme_coverage_gaps(root, state, NOW), [])

    def test_fresh_non_ctc_expired_horizon_triggers_recovery_check(self):
        root, state = fixture()
        root.find("programme[@channel='tfc']").set("stop", NOW.strftime("%Y%m%d%H%M%S %z"))
        self.assertEqual(required_programme_coverage_gaps(root, state, NOW), ["tfc"])

    def test_gap_marker_cannot_supply_current_or_future_coverage(self):
        root = ET.Element("tv")
        programme(root, GMA, NOW-timedelta(minutes=1), NOW+timedelta(hours=4), "Schedule information not published by ClickTheCity")
        self.assertFalse(has_current_programme(root.findall("programme"), NOW))
        self.assertIsNone(latest_verified_stop(root.findall("programme")))

    def test_healthy_required_channels_not_dispatched(self):
        root, state = fixture()
        self.assertEqual(required_programme_coverage_gaps(root, state, NOW), [])
