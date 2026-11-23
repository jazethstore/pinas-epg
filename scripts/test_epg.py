#!/usr/bin/env python3
"""Regression tests for authoritative XMLTV schedule replacement."""
import unittest
import xml.etree.ElementTree as ET

from update_epg import replace_channel_schedule, normalize_all_channel_timelines


def programme(channel, start, stop, title):
    row = ET.Element("programme", {
        "channel": channel,
        "start": start,
        "stop": stop,
    })
    ET.SubElement(row, "title").text = title
    return row


class ScheduleReplacementTests(unittest.TestCase):
    def setUp(self):
        self.root = ET.Element("tv")
        ET.SubElement(self.root, "channel", {"id": "test"})

    def test_replaces_old_rows_only_inside_fresh_window(self):
        before = programme("test", "20261122080000 -0800", "20261122090000 -0800", "Before")
        stale = programme("test", "20261122100000 -0800", "20261122110000 -0800", "Stale")
        after = programme("test", "20261122140000 -0800", "20261122150000 -0800", "After")
        self.root.extend([before, stale, after])
        fresh = [programme("test", "20261122100000 -0800", "20261122110000 -0800", "Fresh")]
        replace_channel_schedule(self.root, "test", fresh)
        titles = [p.findtext("title") for p in self.root.findall("programme")]
        self.assertEqual(titles, ["Before", "After", "Fresh"])

    def test_duplicate_start_keeps_shorter_valid_slot(self):
        rows = [
            programme("test", "20261122100000 -0800", "20261123100000 -0800", "Bad 24h"),
            programme("test", "20261122100000 -0800", "20261122120000 -0800", "Correct 2h"),
            programme("test", "20261122120000 -0800", "20261122140000 -0800", "Next"),
        ]
        replace_channel_schedule(self.root, "test", rows)
        actual = sorted(self.root.findall("programme"), key=lambda p: p.get("start"))
        self.assertEqual([p.findtext("title") for p in actual], ["Correct 2h", "Next"])
        self.assertEqual(actual[0].get("stop"), "20261122120000 -0800")

    def test_overlapping_rows_are_clipped_at_next_start(self):
        rows = [
            programme("test", "20261122100000 -0800", "20261122130000 -0800", "First"),
            programme("test", "20261122120000 -0800", "20261122140000 -0800", "Second"),
        ]
        replace_channel_schedule(self.root, "test", rows)
        actual = sorted(self.root.findall("programme"), key=lambda p: p.get("start"))
        self.assertEqual(actual[0].get("stop"), "20261122120000 -0800")
        self.assertEqual(actual[1].get("start"), "20261122120000 -0800")

    def test_normalizer_removes_duplicate_starts_and_overlaps(self):
        self.root.extend([
            programme("test", "20261122100000 -0800", "20261122130000 -0800", "Long"),
            programme("test", "20261122100000 -0800", "20261122120000 -0800", "Short"),
            programme("test", "20261122113000 -0800", "20261122140000 -0800", "Next"),
        ])
        normalize_all_channel_timelines(self.root)
        actual = sorted(self.root.findall("programme"), key=lambda p: p.get("start"))
        self.assertEqual(len(actual), 2)
        self.assertEqual(actual[0].findtext("title"), "Short")
        self.assertEqual(actual[0].get("stop"), "20261122113000 -0800")


if __name__ == "__main__":
    unittest.main()
