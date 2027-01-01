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
    refresh_tvpassport_kapatid, parse_streamingtvguides_text,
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

    def test_ctc_stale_undated_year_is_not_advanced_to_next_year(self):
        owner = enabled_clickthecity_owners()[0]
        today = date(2026, 12, 31)
        payload = ctc_payload(owner, [(today-timedelta(days=3),
                                       [("8:00 AM", "Old show"), ("9:00 AM", "Old tail")])])
        payload["data"]["sched"][0]["date"] = "December 28"
        self.assertEqual(parse_clickthecity_json(payload, today=today), [])

    def test_ctc_every_owner_sorts_repeated_and_reversed_date_groups(self):
        today = date(2027, 1, 1)
        prior = today-timedelta(days=1)
        for owner in enabled_clickthecity_owners():
            with self.subTest(owner=owner.channel_id):
                payload = ctc_payload(owner, [
                    (today, [("3:00 AM", "Third show"), ("5:00 AM", "Tail")]),
                    (prior, [("11:00 PM", "Late show")]),
                    (today, [("1:00 AM", "First show"), ("3:00 AM", "THIRD SHOW")])])
                rows = parse_clickthecity_json(payload, today=today, expected_netid=owner.source_id)
                self.assertEqual([title for _, _, title in rows], ["Late show", "First show", "Third show"])
                self.assertTrue(all(a[1] == b[0] for a,b in zip(rows, rows[1:])))

    def test_ctc_unknown_or_conflicting_title_still_bounds_previous_show(self):
        owner = enabled_clickthecity_owners()[0]
        today = date(2027, 1, 1)
        for unknown in ([("9:00 AM", "")], [("9:00 AM", "One show"), ("9:00 AM", "Different show")]):
            with self.subTest(unknown=unknown):
                payload = ctc_payload(owner, [(today,
                    [("8:00 AM", "Real show")] + unknown + [("10:00 AM", "Next show"), ("11:00 AM", "Tail")])])
                rows = parse_clickthecity_json(payload, today=today)
                self.assertEqual([title for _,_,title in rows], ["Real show", "Next show"])
                self.assertEqual(rows[0][1].hour, 9)
                self.assertEqual(rows[1][0].hour, 10)

    def test_ctc_does_not_infer_stop_across_missing_calendar_day(self):
        owner = enabled_clickthecity_owners()[0]
        today = date(2027, 1, 1)
        payload = ctc_payload(owner, [
            (today, [("8:00 AM", "Morning show"), ("11:00 PM", "Unbounded tail")]),
            (today+timedelta(days=2), [("1:00 AM", "Third day show"), ("3:00 AM", "Tail")])])
        rows = parse_clickthecity_json(payload, today=today)
        self.assertEqual([title for _,_,title in rows], ["Morning show", "Third day show"])

    def test_tvpassport_missing_title_is_boundary_not_next_programme(self):
        rows = parse_tvpassport_text("8:00 AM\n9:00 AM\nActual show\n10:00 AM\nNext show", date(2027,1,1))
        self.assertEqual([title for _,title in rows], ["", "Actual show", "Next show"])

    def test_stvg_missing_title_is_boundary_not_next_programme(self):
        now = datetime(2027,1,1,8,tzinfo=timezone.utc)
        text = ("Listings in UTC\nFri, Jan 1 7:00 AM Real show\n"
                "Fri, Jan 1 8:00 AM\nFri, Jan 1 9:00 AM Actual show\n"
                "Fri, Jan 1 10:00 AM Tail")
        rows = parse_streamingtvguides_text(text, now=now)
        self.assertEqual([title for _,_,title,_ in rows], ["Real show", "Actual show"])
        self.assertEqual(rows[0][1].astimezone(timezone.utc).hour, 8)
        self.assertEqual(rows[1][0].astimezone(timezone.utc).hour, 9)

    def test_tvpassport_spring_forward_nonexistent_wall_time_is_not_published(self):
        rows = parse_tvpassport_text(
            "1:30 AM\nBefore DST\n2:30 AM\nNonexistent local time\n3:30 AM\nAfter DST\n4:30 AM\nLater",
            date(2027,3,14), generic_title="Kapatid TV5")
        self.assertEqual([title for _,title in rows], ["Before DST", "After DST", "Later"])
        self.assertEqual([dt.astimezone(timezone.utc).hour for dt,_ in rows], [9,10,11])

    def test_tvpassport_fall_back_clock_decrease_is_not_next_day(self):
        rows = parse_tvpassport_text(
            "12:30 AM\nBefore fold\n1:30 AM\nFirst hour\n1:00 AM\nRepeated hour\n2:30 AM\nAfter fold",
            date(2027,11,7), generic_title="Kapatid TV5")
        self.assertEqual([dt.date() for dt,_ in rows], [date(2027,11,7)]*4)
        times = [dt.astimezone(timezone.utc) for dt,_ in rows]
        self.assertEqual([dt.hour for dt in times], [7,8,9,10])
        self.assertEqual([dt.utcoffset().total_seconds() for dt,_ in rows], [-25200,-25200,-28800,-28800])

    def test_tvpassport_dst_same_clock_conflict_is_not_guessed(self):
        with self.assertRaisesRegex(ValueError,"conflicting titles"):
            parse_tvpassport_text(
                "12:00 AM\nIntro\n1:00 AM\nFirst show\n1:00 AM\nSecond show\n2:00 AM\nFinal",
                date(2027,11,7), generic_title="Kapatid TV5")

    def test_tvpassport_unexplained_same_day_decrease_does_not_invent_tomorrow(self):
        with self.assertRaisesRegex(ValueError,"non-increasing"):
            parse_tvpassport_text(
                "3:00 PM\nAfternoon show\n2:00 PM\nOut of order",
                date(2027,1,1), generic_title="Kapatid TV5")

    def test_kapatid_duplicate_same_start_does_not_move_schedule_to_tomorrow(self):
        rows = parse_tvpassport_text("11:00 PM\nLate show\n11:00 PM\nLate show\n1:00 AM\nEarly show\n3:00 AM\nNext show", date(2026,12,31))
        self.assertEqual([(start.isoformat(), title) for start,title in rows], [
            ("2026-12-31T23:00:00-08:00","Late show"),
            ("2027-01-01T01:00:00-08:00","Early show"),
            ("2027-01-01T03:00:00-08:00","Next show")])

    def test_kapatid_conflicting_duplicate_is_not_a_new_day(self):
        with self.assertRaisesRegex(ValueError, "conflicting titles"):
            parse_tvpassport_text("9:00 AM\nNews\n9:00 AM\nDifferent show\n11:00 AM\nMovie", date(2026,12,31))

    def test_kapatid_station_label_duplicate_prefers_specific_title_in_either_order(self):
        for first, second in (("PBA GAMES", "Kapatid TV5"),
                              ("Kapatid TV5", "PBA GAMES")):
            rows = parse_tvpassport_text(
                f"3:00 AM\n{first}\n3:00 AM\n{second}\n7:00 AM\nNext show",
                date(2027, 1, 3), generic_title="Kapatid TV5")
            self.assertEqual([title for _, title in rows], ["PBA GAMES", "Next show"])
            self.assertEqual(rows[0][0], datetime(2027, 1, 3, 3, tzinfo=LA))

    def test_kapatid_rollover_generic_next_day_does_not_abort_refresh(self):
        now = datetime(2027, 1, 2, 5, tzinfo=LA)
        def page(starts):
            return "\n".join(f"{time}\n{title}" for time, title in starts)
        schedule = [(f"{hour % 12 or 12}:00 {'AM' if hour < 12 else 'PM'}",
                     f"Programme {hour}") for hour in range(3, 24, 2)]
        for detailed, generic in (("PBA GAMES", "Kapatid TV5"),
                                  ("Kapatid TV5", "PBA GAMES")):
            with self.subTest(rollover=detailed):
                source = Mock()
                source.fetch_day_text.side_effect = [
                    page(schedule + [("3:00 AM", detailed)]),
                    page([("3:00 AM", generic)] + schedule[1:]),
                    page(schedule), page(schedule)]
                root = ET.Element("tv")
                count = refresh_tvpassport_kapatid(root, source=source, clock=lambda: now)
                self.assertGreater(count, 8)
                actual = root.find("programme[@start='20270103030000 -0800']")
                self.assertIsNotNone(actual)
                self.assertEqual(actual.findtext("title"), "PBA GAMES")
                self.assertEqual(actual.get("stop"), "20270103050000 -0800")

    def test_kapatid_previous_broadcast_day_covers_early_morning(self):
        now = datetime(2027, 1, 1, 1, 20, tzinfo=LA)
        today = now.date()
        schedule = "3:00 AM\nKapatid TV5\n7:00 AM\nMorning\n11:00 AM\nNoon\n3:00 PM\nAfternoon\n7:00 PM\nEvening\n11:00 PM\nLate\n3:00 AM\nKapatid TV5"
        source = Mock()
        def fetch(day):
            if day == today - timedelta(days=1):
                return "9:00 PM\nLate\n1:00 AM\nKapatid TV5\n3:00 AM\nKapatid TV5"
            return schedule
        source.fetch_day_text.side_effect = fetch
        root = ET.Element("tv")
        self.assertGreater(refresh_tvpassport_kapatid(root, source=source, clock=lambda: now), 0)
        row = root.find("programme[@start='20270101010000 -0800']")
        self.assertIsNotNone(row)
        self.assertEqual(row.get("stop"), "20270101030000 -0800")
        source.fetch_day_text.assert_any_call(today - timedelta(days=1))

    def test_kapatid_previous_broadcast_day_without_shared_boundary_fails(self):
        now = datetime(2027, 1, 1, 1, 20, tzinfo=LA)
        today = now.date()
        source = Mock()
        source.fetch_day_text.side_effect = lambda day: (
            "9:00 PM\nLate\n1:00 AM\nPrevious show"
            if day < today else
            "3:00 AM\nKapatid TV5\n7:00 AM\nMorning\n11:00 AM\nNoon\n3:00 PM\nAfternoon\n7:00 PM\nEvening\n11:00 PM\nLate\n3:00 AM\nKapatid TV5")
        root = ET.Element("tv")
        with self.assertRaisesRegex(RuntimeError, "gap before"):
            refresh_tvpassport_kapatid(root, source=source, clock=lambda: now)
        self.assertEqual(len(root), 0)

    def test_kapatid_cross_page_two_specific_titles_still_fail_closed(self):
        now = datetime(2027, 1, 2, 5, tzinfo=LA)
        source = Mock()
        source.fetch_day_text.side_effect = [
            "11:00 PM\nNews\n3:00 AM\nPBA GAMES",
            "3:00 AM\nDifferent game\n7:00 AM\nNext show",
            "3:00 AM\nOther show", "3:00 AM\nOther show"]
        root = ET.Element("tv")
        original = ET.tostring(root)
        with self.assertRaisesRegex(RuntimeError, "conflicting titles"):
            refresh_tvpassport_kapatid(root, source=source, clock=lambda: now)
        self.assertEqual(ET.tostring(root), original)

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


class ExplicitOffsetAndMergeRegressionTests(TestCase):
    def row(self, channel, start, stop, title):
        row = ET.Element("programme", {"channel": channel, "start": start, "stop": stop})
        ET.SubElement(row, "title").text = title
        return row

    def test_invalid_dates_and_offsets_are_quarantined_without_crashing(self):
        from scripts.update_epg import parse_dt
        for value in ("20270230010000 -0800", "20270101010000 +1260",
                      "20270101010000 +1401", "20270101010000 +2500", None, 123):
            with self.subTest(value=value):
                self.assertIsNone(parse_dt(value))

    def test_fall_back_both_one_am_hours_are_distinct_and_contiguous(self):
        from scripts.update_epg import parse_dt, normalize_channel_rows, require_future_coverage
        start = parse_dt("20271107010000 -0700")
        repeated = parse_dt("20271107010000 -0800")
        self.assertEqual(repeated - start, timedelta(hours=1))
        first = self.row("pbo", "20271107010000 -0700", "20271107010000 -0800", "First 1 AM")
        second = self.row("pbo", "20271107010000 -0800", "20271107030000 -0800", "Second 1 AM")
        rows = normalize_channel_rows([second, first])
        self.assertEqual([row.findtext("title") for row in rows], ["First 1 AM", "Second 1 AM"])
        require_future_coverage(rows, start, hours=3)

    def test_fall_back_reconciliation_keeps_cross_fold_programme(self):
        from scripts.update_epg import reconcile_source_channel
        first = datetime(2027, 11, 7, 1, 0, tzinfo=LA, fold=0)
        second = datetime(2027, 11, 7, 1, 0, tzinfo=LA, fold=1)
        root = ET.Element("tv")
        count = reconcile_source_channel(root, "pbo", [(first, "Cross-fold programme", second)],
                                         source_name="Verified test", clock=lambda: first)
        self.assertEqual(count, 1)
        row = root.find("programme")
        self.assertEqual(row.get("start"), "20271107010000 -0700")
        self.assertEqual(row.get("stop"), "20271107010000 -0800")

    def test_production_coverage_matches_whole_second_xml_precision(self):
        from scripts.update_epg import require_future_coverage
        now = datetime(2027, 1, 1, 8, 0, 0, 987654, tzinfo=timezone.utc)
        row = self.row("pbo", "20270101000000 -0800", "20270101030000 -0800", "Exact three hours")
        require_future_coverage([row], now)

    def test_gap_fill_rolls_back_partial_channel_mutation(self):
        from unittest.mock import patch
        from scripts import update_epg as updater
        root = ET.Element("tv")
        sibling = self.row("gtv", "20270101000000 -0800", "20270101010000 -0800", "Sibling")
        root.append(sibling)
        before = ET.tostring(root)
        incoming = [
            self.row("pbo", "20270101000000 -0800", "20270101010000 -0800", "First"),
            self.row("pbo", "20270101010000 -0800", "20270101020000 -0800", "Second"),
        ]
        clone = updater.clone_element
        with patch.object(updater, "clone_element", side_effect=[clone(incoming[0]), RuntimeError("mid-merge failure")]):
            with self.assertRaisesRegex(RuntimeError, "mid-merge failure"):
                updater.merge_missing_programmes(root, "pbo", incoming)
        self.assertEqual(ET.tostring(root), before)
        self.assertIs(root[0], sibling)

    def test_wrong_channel_rows_cannot_mutate_other_channel(self):
        from scripts import update_epg as updater
        root = ET.Element("tv")
        wrong = self.row("gtv", "20270101000000 -0800", "20270101010000 -0800", "Wrong channel")
        with self.assertRaisesRegex(ValueError, "different channel"):
            updater.merge_missing_programmes(root, "pbo", [wrong])
        with self.assertRaisesRegex(ValueError, "different channel"):
            updater.merge_verified_future_programmes(root, "pbo", [wrong], clock=lambda: datetime.now(timezone.utc))
        self.assertEqual(len(root), 0)

    def test_combined_feed_gap_marker_cannot_count_as_success(self):
        from scripts.update_epg import refresh_allepgneedko_gma_channels
        now = datetime(2027, 1, 1, 8, tzinfo=timezone.utc)
        feed = ET.Element("tv")
        feed.append(self.row("491164", "20270101000000 -0800", "20270101010000 -0800",
                             "Schedule information not published by ClickTheCity"))
        feed.append(self.row("491154", "20270101000000 -0800", "20270101010000 -0800", "Verified Life TV programme"))
        source = Mock()
        source.fetch_feed.return_value = feed
        root = ET.Element("tv")
        result = refresh_allepgneedko_gma_channels(root, source=source, clock=lambda: now)
        self.assertNotIn("gma_news_tv_410428", result)
        self.assertIn("gma_life_tv_410427", result)
