import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from scripts import update_epg


NOW = datetime(2026, 11, 23, 8, 0, tzinfo=update_epg.LA)


def programme(channel, start, stop, title):
    row = ET.Element("programme", {
        "channel": channel,
        "start": update_epg.fmt_dt(start),
        "stop": update_epg.fmt_dt(stop),
    })
    ET.SubElement(row, "title").text = title
    return row


def baseline(channel):
    root = ET.Element("tv")
    root.append(programme(
        channel, NOW, NOW.replace(hour=12), "Existing verified programme"
    ))
    return root


class RefreshRuntimeRegressionTests(unittest.TestCase):
    def test_kapatid_refresh_logs_gap_fill_counts_without_name_error(self):
        channel = "kapatid_tv5"
        root = baseline(channel)
        feed = ET.Element("tv")
        feed.append(programme(
            "source", NOW.replace(hour=12), NOW.replace(hour=13),
            "Verified Kapatid programme",
        ))
        source = SimpleNamespace(
            config=SimpleNamespace(channel_id=channel, source_id="464818"),
            fetch_channel=lambda: feed,
        )

        with patch("builtins.print"):
            added = update_epg.refresh_kapatid_channel(
                root, source=source, clock=lambda: NOW
            )

        self.assertEqual(added, 1)
        titles = [p.findtext("title") for p in root.findall(f"programme[@channel='{channel}']")]
        self.assertIn("Existing verified programme", titles)
        self.assertIn("Verified Kapatid programme", titles)

    def test_cinema_one_clamps_stale_stop_to_next_confirmed_listing(self):
        channel = "cinemaone"
        root = ET.Element("tv")
        feed = ET.Element("tv")
        first_start = NOW.replace(hour=12)
        second_start = first_start.replace(hour=14)
        third_start = first_start.replace(hour=16)
        feed.append(programme(
            "source", first_start, first_start + update_epg.timedelta(hours=24),
            "He's Into Her The Moviecut Part 1",
        ))
        feed.append(programme(
            "source", second_start, third_start,
            "He's Into Her The Moviecut Part 2",
        ))
        starts = [
            third_start,
            first_start.replace(hour=18),
            first_start.replace(hour=20),
            first_start.replace(hour=22),
            first_start + update_epg.timedelta(hours=12),
            first_start + update_epg.timedelta(hours=14),
        ]
        for index, start in enumerate(starts):
            feed.append(programme(
                "source", start, start + update_epg.timedelta(hours=2),
                f"Verified Cinema One listing {index + 3}",
            ))
        source = SimpleNamespace(
            config=SimpleNamespace(channel_id=channel, source_id="492842"),
            fetch_channel=lambda: feed,
        )

        with patch("builtins.print"):
            count = update_epg.refresh_epgpw_replace_channel(
                root, channel, source=source, clock=lambda: NOW, days=14
            )

        self.assertEqual(count, 8)
        rows = root.findall(f"programme[@channel='{channel}']")
        self.assertEqual(rows[0].findtext("title"), "He's Into Her The Moviecut Part 1")
        self.assertEqual(
            update_epg.parse_dt(rows[0].get("stop")),
            update_epg.parse_dt(rows[1].get("start")),
        )

    def test_combined_gma_refresh_logs_gap_fill_counts_without_name_error(self):
        channel = "gma_news_tv_410428"
        root = baseline(channel)
        feed = ET.Element("tv")
        feed.append(programme(
            "491164", NOW.replace(hour=12), NOW.replace(hour=13),
            "Verified GMA programme",
        ))
        source = SimpleNamespace(fetch_feed=lambda: feed)
        owner = SimpleNamespace(
            kind="combined_ph", source_id="491164", channel_id=channel
        )

        with patch.object(update_epg, "DEFAULT_REGISTRY", {channel: owner}), patch("builtins.print"):
            counts = update_epg.refresh_allepgneedko_gma_channels(
                root, source=source, clock=lambda: NOW
            )

        self.assertEqual(counts[channel], 1)
        titles = [p.findtext("title") for p in root.findall(f"programme[@channel='{channel}']")]
        self.assertIn("Existing verified programme", titles)
        self.assertIn("Verified GMA programme", titles)


if __name__ == "__main__":
    unittest.main()
