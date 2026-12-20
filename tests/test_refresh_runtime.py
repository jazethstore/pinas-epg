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
    def test_production_clickthecity_refresh_rejects_short_final_coverage_and_rolls_back(self):
        channel = "pbo"
        root = ET.Element("tv")
        only_row = programme(
            channel, NOW, NOW + update_epg.timedelta(hours=1),
            "Already present source programme",
        )
        root.append(only_row)
        original = ET.tostring(only_row)
        with patch(
            "scripts.update_epg.clickthecity_schedule",
            return_value=[(NOW, "Already present source programme", NOW + update_epg.timedelta(hours=1))],
        ):
            with self.assertRaisesRegex(RuntimeError, "source covers only until"):
                update_epg.refresh_clickthecity_channel_with_coverage(
                    root, channel, "https://example.test/pbo",
                    source=object(), clock=lambda: NOW,
                )
        rows = root.findall(f"programme[@channel='{channel}']")
        self.assertEqual(len(rows), 1)
        self.assertEqual(ET.tostring(rows[0]), original)

    def test_gma_gtv_daily_signon_allows_only_blank_pre_0530_manila_window(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 11, 23, 3, 0, tzinfo=manila)
        starts = [
            datetime(2026, 11, 23, 5, 30, tzinfo=manila),
            datetime(2026, 11, 23, 6, 30, tzinfo=manila),
            datetime(2026, 11, 23, 7, 30, tzinfo=manila),
        ]
        rows = [
            programme("gma", starts[0], starts[1], "Verified first listing"),
            programme("gma", starts[1], starts[2], "Verified second listing"),
            programme(
                "gma", starts[2],
                datetime(2026, 11, 23, 8, 30, tzinfo=manila),
                "Verified third listing",
            ),
        ]
        with patch("builtins.print") as output:
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_gma_daily_signon=True,
            )
        self.assertTrue(any(
            "05:30 Asia/Manila" in str(call.args[0])
            for call in output.call_args_list
        ))

    def test_gtv_daily_signon_allows_only_exact_0600_manila_start(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 12, 19, 5, 39, tzinfo=manila)
        starts = [
            datetime(2026, 12, 19, 6, 0, tzinfo=manila),
            datetime(2026, 12, 19, 7, 0, tzinfo=manila),
            datetime(2026, 12, 19, 8, 0, tzinfo=manila),
        ]
        rows = [
            programme("gtv", starts[0], starts[1], "Verified first listing"),
            programme("gtv", starts[1], starts[2], "Verified second listing"),
            programme(
                "gtv", starts[2],
                datetime(2026, 12, 19, 9, 0, tzinfo=manila),
                "Verified third listing",
            ),
        ]
        with patch("builtins.print") as output:
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_gtv_0600_daily_signon=True,
            )
        self.assertTrue(any(
            "06:00 Asia/Manila" in str(call.args[0])
            for call in output.call_args_list
        ))

    def test_gtv_0600_signon_rejects_non_exact_start(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 12, 19, 5, 39, tzinfo=manila)
        start = datetime(2026, 12, 19, 6, 1, tzinfo=manila)
        rows = [programme(
            "gtv", start, start + update_epg.timedelta(hours=3),
            "Unverified later listing",
        )]
        with self.assertRaisesRegex(RuntimeError, "gap before the next listing"):
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_gtv_0600_daily_signon=True,
            )

    def test_kapamilya_daily_signon_allows_only_exact_0200_manila_start(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 11, 23, 0, 24, tzinfo=manila)
        starts = [
            datetime(2026, 11, 23, 2, 0, tzinfo=manila),
            datetime(2026, 11, 23, 3, 0, tzinfo=manila),
            datetime(2026, 11, 23, 4, 0, tzinfo=manila),
        ]
        rows = [
            programme("kapamilya_channel", starts[0], starts[1], "Verified first listing"),
            programme("kapamilya_channel", starts[1], starts[2], "Verified second listing"),
            programme(
                "kapamilya_channel", starts[2],
                datetime(2026, 11, 23, 5, 0, tzinfo=manila),
                "Verified third listing",
            ),
        ]
        with patch("builtins.print") as output:
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_kapamilya_daily_signon=True,
            )
        self.assertTrue(any(
            "02:00 Asia/Manila" in str(call.args[0])
            for call in output.call_args_list
        ))

    def test_pbo_daily_signon_allows_only_blank_pre_0130_manila_window(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 12, 18, 1, 4, tzinfo=manila)
        starts = [
            datetime(2026, 12, 18, 1, 30, tzinfo=manila),
            datetime(2026, 12, 18, 2, 30, tzinfo=manila),
            datetime(2026, 12, 18, 3, 30, tzinfo=manila),
        ]
        rows = [
            programme("pbo", starts[0], starts[1], "Verified first listing"),
            programme("pbo", starts[1], starts[2], "Verified second listing"),
            programme(
                "pbo", starts[2],
                datetime(2026, 12, 18, 4, 30, tzinfo=manila),
                "Verified third listing",
            ),
        ]
        with patch("builtins.print") as output:
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_pbo_daily_signon=True,
            )
        self.assertTrue(any(
            "01:30 Asia/Manila" in str(call.args[0])
            for call in output.call_args_list
        ))

    def test_pbo_signon_exception_rejects_non_0130_first_listing(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 12, 18, 1, 4, tzinfo=manila)
        start = datetime(2026, 12, 18, 1, 31, tzinfo=manila)
        stop = start + update_epg.timedelta(hours=3)
        rows = [programme("pbo", start, stop, "Verified listing")]
        with self.assertRaisesRegex(RuntimeError, "gap before the next listing"):
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_pbo_daily_signon=True,
            )

    def test_tv5_daily_signon_allows_only_blank_pre_0430_manila_window(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 12, 16, 1, 18, tzinfo=manila)
        starts = [
            datetime(2026, 12, 16, 4, 30, tzinfo=manila),
            datetime(2026, 12, 16, 5, 30, tzinfo=manila),
            datetime(2026, 12, 16, 6, 30, tzinfo=manila),
        ]
        rows = [
            programme("tv5", starts[0], starts[1], "Verified first listing"),
            programme("tv5", starts[1], starts[2], "Verified second listing"),
            programme(
                "tv5", starts[2],
                datetime(2026, 12, 16, 7, 30, tzinfo=manila),
                "Verified third listing",
            ),
        ]
        with patch("builtins.print") as output:
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_tv5_daily_signon=True,
            )
        self.assertTrue(any(
            "04:30 Asia/Manila" in str(call.args[0])
            for call in output.call_args_list
        ))

    def test_tv5_signon_exception_rejects_non_0430_first_listing(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 12, 16, 1, 18, tzinfo=manila)
        start = datetime(2026, 12, 16, 4, 31, tzinfo=manila)
        stop = start + update_epg.timedelta(hours=3)
        rows = [programme("tv5", start, stop, "Verified listing")]
        with self.assertRaisesRegex(RuntimeError, "gap before the next listing"):
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_tv5_daily_signon=True,
            )

    def test_kapamilya_signon_exception_rejects_non_0200_first_listing(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 11, 23, 0, 24, tzinfo=manila)
        start = datetime(2026, 11, 23, 2, 1, tzinfo=manila)
        stop = start + update_epg.timedelta(hours=3)
        rows = [programme("kapamilya_channel", start, stop, "Verified listing")]
        with self.assertRaisesRegex(RuntimeError, "gap before the next listing"):
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_kapamilya_daily_signon=True,
            )

    def test_gma_daily_signon_exception_does_not_accept_other_initial_gaps(self):
        manila = update_epg.ZoneInfo("Asia/Manila")
        now = datetime(2026, 11, 23, 3, 0, tzinfo=manila)
        start = datetime(2026, 11, 23, 5, 31, tzinfo=manila)
        stop = start + update_epg.timedelta(hours=3)
        rows = [programme("gma", start, stop, "Verified listing")]
        with self.assertRaisesRegex(RuntimeError, "gap before the next listing"):
            update_epg.require_future_coverage(
                rows, now, hours=3, gap_minutes=5,
                allow_gma_daily_signon=True,
            )

    def test_clickthecity_reconciliation_allows_partial_source_window_outside_production_gate(self):
        channel = "pbo"
        root = ET.Element("tv")
        with patch("scripts.update_epg.clickthecity_schedule", return_value=[
            (NOW, "Partial source listing", NOW + update_epg.timedelta(hours=1))
        ]):
            added = update_epg.replace_clickthecity_channel(
                root, channel, "https://example.test/pbo",
                source=object(), clock=lambda: NOW,
            )
        self.assertEqual(added, 1)
        self.assertEqual(len(root.findall(f"programme[@channel='{channel}']")), 1)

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

    def test_verified_active_programme_replaces_current_title_despite_clock_read_skew(self):
        channel = "tfc"
        root = ET.Element("tv")
        old_start = NOW - update_epg.timedelta(minutes=30)
        old_stop = NOW + update_epg.timedelta(minutes=40)
        root.append(programme(channel, old_start, old_stop, "Incorrect stale title"))
        incoming = programme(
            channel, NOW, old_stop, "The Iron Heart"
        )
        # The refresh captures NOW when constructing the active source row;
        # the merge's independent clock read advances by one second.
        ticks = iter((NOW + update_epg.timedelta(seconds=1),))
        with patch("builtins.print"):
            added, skipped, markers, replaced = update_epg.merge_verified_future_programmes(
                root, channel, [incoming], clock=lambda: next(ticks)
            )

        self.assertEqual((added, skipped, markers, replaced), (1, 0, 0, 1))
        rows = sorted(
            root.findall(f"programme[@channel='{channel}']"),
            key=lambda row: row.get("start"),
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].findtext("title"), "Incorrect stale title")
        self.assertEqual(update_epg.parse_dt(rows[0].get("stop")), NOW)
        self.assertEqual(rows[1].findtext("title"), "The Iron Heart")
        self.assertEqual(update_epg.parse_dt(rows[1].get("start")), NOW)
        self.assertEqual(update_epg.parse_dt(rows[1].get("stop")), old_stop)


    def test_thin_payload_with_three_hour_source_coverage_is_accepted(self):
        channel = "pbo"
        root = ET.Element("tv")
        entries = [
            (NOW, "Verified source programme 1", NOW + update_epg.timedelta(hours=1)),
            (NOW + update_epg.timedelta(hours=1), "Verified source programme 2",
             NOW + update_epg.timedelta(hours=2)),
            (NOW + update_epg.timedelta(hours=2), "Verified source programme 3",
             NOW + update_epg.timedelta(hours=3)),
        ]
        with patch("scripts.update_epg.clickthecity_schedule", return_value=entries) as fetch:
            with patch("builtins.print"):
                added = update_epg.refresh_clickthecity_channel_with_coverage(
                    root, channel, "https://example.test/pbo",
                    minimum_rows=8, source=object(), clock=lambda: NOW,
                )
        self.assertEqual(added, 3)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(
            len(root.findall(f"programme[@channel='{channel}']")), 3
        )

    def test_thin_payload_without_source_coverage_rolls_back_old_four_hour_xml(self):
        channel = "pbo"
        root = ET.Element("tv")
        old = programme(
            channel, NOW, NOW + update_epg.timedelta(hours=4),
            "Old last-known-good programme",
        )
        root.append(old)
        original = ET.tostring(old)
        entries = [
            (NOW, "Only one hour of new source", NOW + update_epg.timedelta(hours=1))
        ]
        with patch("scripts.update_epg.clickthecity_schedule", return_value=entries):
            with self.assertRaisesRegex(RuntimeError, "source covers only until"):
                update_epg.refresh_clickthecity_channel_with_coverage(
                    root, channel, "https://example.test/pbo",
                    minimum_rows=8, source=object(), clock=lambda: NOW,
                )
        rows = root.findall(f"programme[@channel='{channel}']")
        self.assertEqual(len(rows), 1)
        self.assertEqual(ET.tostring(rows[0]), original)

    def test_old_xml_coverage_cannot_mask_empty_clickthecity_source(self):
        channel = "pbo"
        root = ET.Element("tv")
        old = programme(
            channel, NOW, NOW + update_epg.timedelta(hours=4),
            "Old last-known-good programme",
        )
        root.append(old)
        original = ET.tostring(old)
        with patch("scripts.update_epg.clickthecity_schedule", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "returned no bounded source rows"):
                update_epg.refresh_clickthecity_channel_with_coverage(
                    root, channel, "https://example.test/pbo",
                    source=object(), clock=lambda: NOW,
                )
        rows = root.findall(f"programme[@channel='{channel}']")
        self.assertEqual(len(rows), 1)
        self.assertEqual(ET.tostring(rows[0]), original)


if __name__ == "__main__":
    unittest.main()
