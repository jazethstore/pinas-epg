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
    def test_streamfix_parser_converts_manila_times_and_uses_next_day_rollover(self):
        raw = """Schedule for the whole day
12:00 AM
The 700 Club Asia
5:30 AM
Unang Hirit
8:00 AM
Slam Dunk
9:00 AM
My Sassy Girl
11:30 PM
The Baker King
12:00 AM
The 700 Club Asia
5:30 AM
Unang Hirit
8:00 AM
Slam Dunk
Shows on GMA
"""
        rows = update_epg.parse_streamfix_text(raw, NOW.date() + update_epg.timedelta(days=1))
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0][1], "The 700 Club Asia")
        self.assertEqual(rows[1][1], "Unang Hirit")
        self.assertEqual(rows[0][0].date(), NOW.date())
        self.assertEqual(rows[-1][0].date(), NOW.date() + update_epg.timedelta(days=1))
        self.assertEqual(rows[0][0].hour, 8)
        self.assertIsNone(rows[0][2])

    def test_gma_pinoy_tv_applies_minus_30_minute_offset_only_when_requested(self):
        channel = "gmapinoytv_asia"
        root = ET.Element("tv")
        starts = [NOW.replace(hour=12), NOW.replace(hour=13), NOW.replace(hour=14),
                  NOW.replace(hour=15), NOW.replace(hour=16), NOW.replace(hour=17),
                  NOW.replace(hour=18), NOW.replace(hour=19), NOW.replace(hour=20)]
        feed = ET.Element("tv")
        for index, start in enumerate(starts):
            stop = starts[index + 1] if index + 1 < len(starts) else start + update_epg.timedelta(hours=1)
            feed.append(programme("source", start, stop, f"GMA listing {index + 1}"))
        source = SimpleNamespace(
            config=SimpleNamespace(channel_id=channel, source_id="410426"),
            fetch_channel=lambda: feed,
        )
        with patch("builtins.print"):
            count = update_epg.refresh_epgpw_replace_channel(
                root, channel, source=source, clock=lambda: NOW, days=14,
                replace_today=True, replace_entire_channel=True,
                time_offset_minutes=-30,
            )
        self.assertEqual(count, 9)
        rows = sorted(root.findall(f"programme[@channel='{channel}']"),
                      key=lambda row: row.get("start"))
        self.assertEqual(
            update_epg.parse_dt(rows[0].get("start")),
            starts[0] - update_epg.timedelta(minutes=30),
        )
        self.assertEqual(
            update_epg.parse_dt(rows[0].get("stop")),
            update_epg.parse_dt(rows[1].get("start")),
        )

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

    def test_kapatid_source_gap_does_not_rollback_verified_rows(self):
        channel = "kapatid_tv5"
        root = ET.Element("tv")
        feed = ET.Element("tv")
        feed.append(programme(
            "source", NOW.replace(hour=12), NOW.replace(hour=13),
            "Verified Kapatid programme before source gap",
        ))
        feed.append(programme(
            "source", NOW.replace(hour=14), NOW.replace(hour=15),
            "Verified Kapatid programme after source gap",
        ))
        source = SimpleNamespace(
            config=SimpleNamespace(channel_id=channel, source_id="464818"),
            fetch_channel=lambda: feed,
        )
        with patch("builtins.print"):
            added_count = update_epg.refresh_kapatid_channel(
                root, source=source, clock=lambda: NOW
            )
        self.assertEqual(added_count, 2)
        titles = [p.findtext("title") for p in root.findall(f"programme[@channel='{channel}']")]
        self.assertIn("Verified Kapatid programme before source gap", titles)
        self.assertIn("Verified Kapatid programme after source gap", titles)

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

    def test_cinema_one_uses_next_day_dated_listing_to_bound_last_show(self):
        channel = "cinemaone"
        root = ET.Element("tv")
        root.append(programme(
            channel, NOW.replace(day=25, hour=8), NOW.replace(day=25, hour=10),
            "Existing programme beyond fetched source window",
        ))
        starts = [
            NOW.replace(hour=12),
            NOW.replace(hour=14),
            NOW.replace(hour=16),
            NOW.replace(hour=18),
            NOW.replace(hour=20),
            NOW.replace(hour=22),
            NOW.replace(day=24, hour=0),
            NOW.replace(day=24, hour=2),
            NOW.replace(day=24, hour=4),
        ]
        titles = [
            "He's Into Her The Moviecut Part 1",
            "He's Into Her The Moviecut Part 2",
            "The Achy Breaky Hearts",
            "Pulis Patola",
            "Nobody, Nobody But Juan",
            "Malupit Ang Mundo",
            "Bagong Buwan",
            "Oras Na Para Lumaban",
            "Home Along Da Riles 2",
        ]
        today_feed = ET.Element("tv")
        tomorrow_feed = ET.Element("tv")
        for index, (start, title) in enumerate(zip(starts, titles)):
            row = ET.Element("programme", {
                "channel": "source",
                "start": update_epg.fmt_dt(start),
            })
            ET.SubElement(row, "title").text = title
            (today_feed if index < 6 else tomorrow_feed).append(row)
        source = SimpleNamespace(
            config=SimpleNamespace(channel_id=channel, source_id="492842"),
            fetch_channel_for_date=lambda day: today_feed if day == NOW.date() else tomorrow_feed,
        )

        with patch("builtins.print"):
            count = update_epg.refresh_epgpw_replace_channel(
                root, channel, source=source, clock=lambda: NOW, days=14
            )

        self.assertEqual(count, 8)
        rows = root.findall(f"programme[@channel='{channel}']")
        part_one = next(row for row in rows if row.findtext("title") == titles[0])
        part_two = next(row for row in rows if row.findtext("title") == titles[1])
        self.assertEqual(
            update_epg.parse_dt(part_one.get("stop")),
            update_epg.parse_dt(part_two.get("start")),
        )
        self.assertIn(
            "Existing programme beyond fetched source window",
            [row.findtext("title") for row in root.findall(f"programme[@channel='{channel}']")],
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


    def test_combined_ph_empty_channel_is_not_counted_as_refreshed(self):
        channel = "gma_news_tv_410428"
        root = baseline(channel)
        feed = ET.Element("tv")
        source = SimpleNamespace(fetch_feed=lambda: feed)
        owner = SimpleNamespace(
            kind="combined_ph", source_id="491164", channel_id=channel
        )

        with patch.object(update_epg, "DEFAULT_REGISTRY", {channel: owner}), patch("builtins.print") as output:
            counts = update_epg.refresh_allepgneedko_gma_channels(
                root, source=source, clock=lambda: NOW
            )

        self.assertNotIn(channel, counts)
        self.assertTrue(any(
            f"UPDATER ERROR [{channel}]" in str(call.args[0])
            and "NOT counting this channel as refreshed" in str(call.args[0])
            for call in output.call_args_list
        ))
        self.assertEqual(
            [p.findtext("title") for p in root.findall(f"programme[@channel='{channel}']")],
            ["Existing verified programme"],
        )

    def test_combined_gma_source_gap_does_not_rollback_verified_gap_fills(self):
        channel = "gma_news_tv_410428"
        root = baseline(channel)
        feed = ET.Element("tv")
        feed.append(programme(
            "491164", NOW.replace(hour=12), NOW.replace(hour=13),
            "Verified GMA programme before source gap",
        ))
        feed.append(programme(
            "491164", NOW.replace(hour=17), NOW.replace(hour=18),
            "Verified GMA programme after source gap",
        ))
        source = SimpleNamespace(fetch_feed=lambda: feed)
        owner = SimpleNamespace(
            kind="combined_ph", source_id="491164", channel_id=channel
        )

        with patch.object(update_epg, "DEFAULT_REGISTRY", {channel: owner}), patch("builtins.print"):
            counts = update_epg.refresh_allepgneedko_gma_channels(
                root, source=source, clock=lambda: NOW
            )

        self.assertEqual(counts[channel], 2)
        titles = [p.findtext("title") for p in root.findall(f"programme[@channel='{channel}']")]
        self.assertIn("Existing verified programme", titles)
        self.assertIn("Verified GMA programme before source gap", titles)
        self.assertIn("Verified GMA programme after source gap", titles)

    def test_legacy_gap_marker_cleanup_requires_successful_channel_and_exact_title(self):
        root = baseline("pbo")
        marker = programme(
            "pbo", NOW.replace(hour=12), NOW.replace(hour=13),
            "Schedule information not published by ClickTheCity",
        )
        failed_channel_marker = programme(
            "gtv", NOW.replace(hour=12), NOW.replace(hour=13),
            "Schedule information not published by ClickTheCity",
        )
        near_match = programme(
            "pbo", NOW.replace(hour=13), NOW.replace(hour=14),
            "Schedule information not published by ClickTheCity - temporary",
        )
        description_only = programme(
            "pbo", NOW.replace(hour=14), NOW.replace(hour=15),
            "Real programme title",
        )
        ET.SubElement(description_only, "desc").text = "explicit gap marker"
        for row in (marker, failed_channel_marker, near_match, description_only):
            root.append(row)

        with patch("builtins.print") as output:
            removed = update_epg.remove_unverified_gap_markers(root, {"pbo"})

        self.assertEqual(removed, 1)
        remaining = [
            (row.get("channel"), row.findtext("title"))
            for row in root.findall("programme")
        ]
        self.assertIn(("gtv", "Schedule information not published by ClickTheCity"), remaining)
        self.assertIn(("pbo", "Schedule information not published by ClickTheCity - temporary"), remaining)
        self.assertIn(("pbo", "Real programme title"), remaining)
        self.assertTrue(any("PURGE LEGACY MARKER [pbo]" in str(call.args[0]) for call in output.call_args_list))

    def test_legacy_gap_marker_cleanup_does_nothing_without_successful_sources(self):
        root = baseline("pbo")
        root.append(programme(
            "pbo", NOW.replace(hour=12), NOW.replace(hour=13),
            "Schedule information not published by ClickTheCity",
        ))
        with patch("builtins.print"):
            removed = update_epg.remove_unverified_gap_markers(root, set())
        self.assertEqual(removed, 0)
        self.assertEqual(len(root.findall("programme[@channel='pbo']")), 2)

    def test_near_term_gap_markers_are_disabled_and_preserve_unknown_gaps(self):
        root = baseline("pbo")
        with patch("builtins.print"):
            count = update_epg.mark_near_term_gaps(root, lambda: NOW, hours=3)
        self.assertEqual(count, 0)
        self.assertEqual(
            [row.findtext("title") for row in root.findall("programme[@channel='pbo']")],
            ["Existing verified programme"],
        )

    def test_filmtheque_gap_fills_without_replacing_existing_rows_or_rejecting_start_gap(self):
        channel = "gmapinoytv_asia"
        root = ET.Element("tv")
        root.append(programme(
            channel, NOW, NOW + update_epg.timedelta(minutes=10),
            "Existing verified programme",
        ))
        original = ET.tostring(root.findall(f"programme[@channel='{channel}']")[0])
        feeds = {}
        starts = [
            NOW + update_epg.timedelta(minutes=10 + 30*i) for i in range(4)
        ] + [
            (NOW + update_epg.timedelta(days=1)).replace(hour=0, minute=10)
            + update_epg.timedelta(minutes=30*i) for i in range(4)
        ]
        singapore_today = NOW.astimezone(update_epg.ZoneInfo("Asia/Singapore")).date()
        for index, start in enumerate(starts):
            day = singapore_today + update_epg.timedelta(days=index // 4)
            feeds.setdefault(day, ET.Element("tv")).append(
                programme(channel, start, start + update_epg.timedelta(minutes=30),
                          f"Filmtheque confirmed listing {index + 1}")
            )
        source = SimpleNamespace(
            fetch_channel_for_date=lambda day: feeds.get(day, ET.Element("tv"))
        )
        with patch("builtins.print"):
            count = update_epg.refresh_filmtheque_gma_channel(
                root, source=source, clock=lambda: NOW
            )
        rows = root.findall(f"programme[@channel='{channel}']")
        self.assertEqual(count, 8)
        self.assertEqual(len(rows), 9)
        self.assertEqual(ET.tostring(rows[0]), original)
        titles = [row.findtext("title") for row in rows]
        self.assertIn("Existing verified programme", titles)
        self.assertIn("Filmtheque confirmed listing 1", titles)

if __name__ == "__main__":
    unittest.main()
