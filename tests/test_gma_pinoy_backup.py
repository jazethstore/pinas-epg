import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from scripts.deps import (DEFAULT_REGISTRY, GMA_PINOY_BACKUP_KIND,
                          GMA_PINOY_BACKUP_ID, GMA_PINOY_BACKUP_URL)
from scripts.refresh_core import GmaPinoyBackupSource, SourceConfig
from scripts.update_epg import refresh_gma_pinoy_with_backup
from scripts.source_watchdog import build_report
from scripts.recover_stale_refresh import freshness_is_stale

NOW = datetime(2026, 12, 29, 16, 30, tzinfo=timezone.utc)
CHANNEL = "gmapinoytv_asia"
OWNER = DEFAULT_REGISTRY[CHANNEL]


def payload(*, count=10):
    root = ET.Element("tv", {"generator-info-name": "epg.pw"})
    channel = ET.SubElement(root, "channel", {"id": "491168"})
    ET.SubElement(channel, "display-name", {"lang": "Singapore"}).text = "GMA Pinoy TV"
    for i in range(count):
        start = NOW + timedelta(minutes=30*i+15)
        row = ET.SubElement(root, "programme", {
            "channel": "491168", "start": start.strftime("%Y%m%d%H%M%S %z"),
            "stop": (start + timedelta(minutes=30)).strftime("%Y%m%d%H%M%S %z"),
        })
        ET.SubElement(row, "title").text = f"Verified {i}"
    return root


def adapter(root):
    return GmaPinoyBackupSource(
        SourceConfig(CHANNEL, GMA_PINOY_BACKUP_KIND, GMA_PINOY_BACKUP_ID, GMA_PINOY_BACKUP_URL, 8),
        lambda request, timeout: ET.tostring(root), lambda: NOW,
    )


class BackupTests(unittest.TestCase):
    def test_timezone_alignment_and_exact_channel(self):
        rows = adapter(payload()).fetch_feed().findall("programme")
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0].get("start"), "20261229081500 -0800")
        self.assertEqual(rows[0].get("stop"), "20261229084500 -0800")
        self.assertEqual(rows[0].get("channel"), CHANNEL)

    def test_wrong_channel_country_timestamp_gap_overlap_and_short_feed_rejected(self):
        for mutate in (
            lambda root: root.find("channel").set("id", "other"),
            lambda root: root.find("channel/display-name").set("lang", "Philippines"),
            lambda root: root.find("programme").set("channel", "other"),
            lambda root: root.find("programme").set("start", "20261229164500"),
            lambda root: root.remove(root.findall("programme")[1]),
            lambda root: root.findall("programme")[1].set("start", "20261229170000 +0000"),
            lambda root: root.remove(root.findall("programme")[0]),
        ):
            root = payload()
            mutate(root)
            with self.subTest(mutate=mutate), self.assertRaises(RuntimeError):
                adapter(root).fetch_feed()
        with self.assertRaisesRegex(RuntimeError, "fewer"):
            adapter(payload(count=7)).fetch_feed()

    def test_unbounded_terminal_row_is_not_published(self):
        root = payload()
        terminal = root.findall("programme")[-1]
        start = datetime.strptime(terminal.get("start"), "%Y%m%d%H%M%S %z")
        terminal.set("stop", (start + timedelta(days=1)).strftime("%Y%m%d%H%M%S %z"))
        self.assertEqual(len(adapter(root).fetch_feed().findall("programme")), 9)

    def test_primary_first_then_backup_and_original_immutable(self):
        root = ET.Element("tv")
        good = adapter(payload()).fetch_feed()
        existing = good.findall("programme")[0]
        root.append(existing)
        original = ET.tostring(existing)
        primary = Mock()
        primary.fetch_channel_for_date.side_effect = RuntimeError("no current schedule")
        backup = Mock(wraps=adapter(payload()))
        count, source = refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
        self.assertEqual(primary.fetch_channel_for_date.call_count, 4)
        backup.fetch_feed.assert_called_once()
        self.assertEqual((count, source), (10, (GMA_PINOY_BACKUP_KIND, GMA_PINOY_BACKUP_ID)))
        self.assertEqual(ET.tostring(root[0]), original)
        self.assertEqual(len(root.findall("programme")), 10)

    def test_primary_recovery_never_calls_backup(self):
        primary = Mock()
        primary.fetch_channel_for_date.return_value = adapter(payload()).fetch_feed()
        backup = Mock()
        count, source = refresh_gma_pinoy_with_backup(ET.Element("tv"), source=primary, backup=backup, clock=lambda: NOW)
        self.assertEqual(count, 10)
        self.assertEqual(source, ("filmtheque", "gma-pinoy-tv-sg"))
        backup.fetch_feed.assert_not_called()

    def test_both_failed_preserves_xml_and_raises(self):
        root = ET.Element("tv")
        before = ET.tostring(root)
        primary, backup = Mock(), Mock()
        primary.fetch_channel_for_date.side_effect = RuntimeError("empty")
        backup.fetch_feed.side_effect = RuntimeError("wrong channel")
        with self.assertRaisesRegex(RuntimeError, "approved backup failed"):
            refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
        self.assertEqual(ET.tostring(root), before)

    def test_actual_backup_source_accepted_only_for_gma_and_expiry_unchanged(self):
        root = ET.Element("tv")
        state = {"channels": {}}
        for channel_id, owner in DEFAULT_REGISTRY.items():
            row = ET.SubElement(root, "programme", {"channel": channel_id,
                "start": "20261229160000 +0000", "stop": "20261229200000 +0000"})
            ET.SubElement(row, "title").text = "Programme"
            state["channels"][channel_id] = {"source_kind": owner.kind, "source_id": owner.source_id,
                "last_successful_fetch_utc": NOW.isoformat()}
        rec = state["channels"][CHANNEL]
        rec.update(source_kind=GMA_PINOY_BACKUP_KIND, source_id=GMA_PINOY_BACKUP_ID)
        report, failed = build_report(root, state, now=NOW)
        self.assertFalse(failed, report)
        self.assertIn("source=epg_pw/491168", report)
        self.assertFalse(freshness_is_stale(state, NOW))
        self.assertTrue(freshness_is_stale(state, NOW+timedelta(minutes=36)))
        rec["source_id"] = "wrong"
        self.assertTrue(build_report(root, state, now=NOW)[1])
        self.assertTrue(freshness_is_stale(state, NOW))
