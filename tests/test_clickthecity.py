import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from unittest.mock import patch
from scripts.update_epg import (
    LA, fmt_dt, parse_clickthecity_text, parse_clickthecity_json, clickthecity_schedule, replace_authoritative_window, audit_clickthecity_2_8am,
    normalize_channel_rows, normalize_all_channel_timelines,
    require_future_coverage, replace_clickthecity_channel, merge_missing_programmes,
    scrub_excessive_durations, scrub_truncated_titles, sanitize_language_attributes,
    refresh_allepgneedko_gma_channels,
)


class ClickTheCityParserTests(unittest.TestCase):
    def test_parses_numbered_rows_and_date(self):
        raw = """# GMA TV Schedule Today
Complete TV schedule and programming guide for November 23, 2026.
## Today's Programs
1. 5:30 AM – Unang Hirit
2. 8:00 AM – Slam Dunk
3. 8:25 AM – Mako Mermaids S3
4. 9:00 AM – Innocent Lies
5. 9:30 AM – Kapuso Movie Festival
6. 11:00 AM – Tiktoclock
7. 12:00 PM – It's Showtime
"""
        day, entries, _ = parse_clickthecity_text(raw)
        self.assertEqual(str(day), "2026-11-23")
        self.assertEqual(len(entries), 7)
        self.assertEqual(entries[5][1], "Tiktoclock")

    def test_parses_html_list_rows(self):
        raw = """<h1>PBO TV Schedule Today</h1>
<p>Complete TV schedule and programming guide for November 23, 2026.</p>
<li>1. 1:30 AM – First Time</li>
<li>2. 3:30 AM – Hanggang Kailan?</li>
<li>3. 5:30 AM – Pilak</li>"""
        day, entries, _ = parse_clickthecity_text(raw)
        self.assertEqual(str(day), "2026-11-23")
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[1][1], "Hanggang Kailan?")

    def test_parses_browser_title_followed_by_time_line(self):
        raw = """Complete TV schedule and programming guide for November 23, 2026.
Today's Programs
Unang Hirit
5:30 AM • Monday, November 23
Slam Dunk
8:00 AM • Monday, November 23
"""
        day, entries, _ = parse_clickthecity_text(raw)
        self.assertEqual(str(day), "2026-11-23")
        self.assertEqual(entries, [("5:30 AM", "Unang Hirit"), ("8:00 AM", "Slam Dunk")])

    def test_authoritative_window_replaces_stale_overlapping_rows(self):
        root = ET.Element("tv")
        old = ET.SubElement(root, "programme", {
            "channel": "solar_flix", "start": "20261123100000 -0800",
            "stop": "20261123130000 -0800",
        })
        ET.SubElement(old, "title").text = "Stale programme"
        outside = ET.SubElement(root, "programme", {
            "channel": "solar_flix", "start": "20261123060000 -0800",
            "stop": "20261123080000 -0800",
        })
        ET.SubElement(outside, "title").text = "Keep this"
        start = datetime(2026, 11, 23, 10, 0, tzinfo=LA)
        stop = datetime(2026, 11, 23, 13, 0, tzinfo=LA)
        incoming = ET.Element("programme", {
            "channel": "solar_flix", "start": fmt_dt(start), "stop": fmt_dt(stop)
        })
        ET.SubElement(incoming, "title").text = "Correct programme"
        result = replace_authoritative_window(root, "solar_flix", [incoming], start, stop)
        titles = [p.findtext("title") for p in root.findall("programme[@channel='solar_flix']")]
        self.assertEqual(result, (1, 0, 1))
        self.assertIn("Keep this", titles)
        self.assertIn("Correct programme", titles)
        self.assertNotIn("Stale programme", titles)

    def test_preserves_old_programme_fragments_outside_replaced_window(self):
        root = ET.Element("tv")
        old = ET.SubElement(root, "programme", {
            "channel": "pbo", "start": "20261123080000 -0800",
            "stop": "20261123160000 -0800",
        })
        ET.SubElement(old, "title").text = "Old long movie"
        start = datetime(2026, 11, 23, 10, 0, tzinfo=LA)
        stop = datetime(2026, 11, 23, 12, 0, tzinfo=LA)
        incoming = ET.Element("programme", {
            "channel": "pbo", "start": fmt_dt(start), "stop": fmt_dt(stop)
        })
        ET.SubElement(incoming, "title").text = "New programme"
        result = replace_authoritative_window(root, "pbo", [incoming], start, stop)
        self.assertEqual(result, (1, 2, 1))
        self.assertEqual(len(root.findall("programme[@channel='pbo']")), 3)


    def test_normalizes_duplicate_starts_and_overlapping_source_rows(self):
        root = ET.Element("tv")
        rows = []
        for start, stop, title in (
            ("20261123100000 -0800", "20261124100000 -0800", "Bad 24h duplicate"),
            ("20261123100000 -0800", "20261123120000 -0800", "Correct 2h slot"),
            ("20261123113000 -0800", "20261123140000 -0800", "Next slot"),
        ):
            row = ET.Element("programme", {"channel": "cinemaone", "start": start, "stop": stop})
            ET.SubElement(row, "title").text = title
            rows.append(row)
        normalized = normalize_channel_rows(rows)
        self.assertEqual([row.findtext("title") for row in normalized], ["Correct 2h slot", "Next slot"])
        self.assertEqual(normalized[0].get("stop"), "20261123113000 -0800")

    def test_normalizes_existing_channel_timelines_before_publish(self):
        root = ET.Element("tv")
        ET.SubElement(root, "channel", {"id": "cinemaone"})
        for start, stop, title in (
            ("20261123100000 -0800", "20261123130000 -0800", "Old long slot"),
            ("20261123100000 -0800", "20261123120000 -0800", "Correct slot"),
            ("20261123113000 -0800", "20261123140000 -0800", "Next slot"),
        ):
            row = ET.SubElement(root, "programme", {"channel": "cinemaone", "start": start, "stop": stop})
            ET.SubElement(row, "title").text = title
        normalize_all_channel_timelines(root)
        actual = sorted(root.findall("programme"), key=lambda row: row.get("start"))
        self.assertEqual([row.findtext("title") for row in actual], ["Correct slot", "Next slot"])
        self.assertEqual(actual[0].get("stop"), "20261123113000 -0800")

    def test_future_coverage_rejects_sparse_source_even_with_many_rows(self):
        from datetime import timedelta, timezone
        now = datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)
        rows = []
        for index in range(10):
            start = now + timedelta(minutes=index * 20)
            stop = start + timedelta(minutes=10)
            row = ET.Element("programme", {
                "start": fmt_dt(start.astimezone(LA)),
                "stop": fmt_dt(stop.astimezone(LA)),
            })
            ET.SubElement(row, "title").text = f"Show {index}"
            rows.append(row)
        with self.assertRaisesRegex(RuntimeError, "gap"):
            require_future_coverage(rows, now, hours=3)

    def test_future_coverage_accepts_continuous_three_hour_window(self):
        from datetime import timedelta, timezone
        now = datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)
        rows = []
        for index in range(8):
            start = now + timedelta(hours=index)
            stop = start + timedelta(hours=1)
            row = ET.Element("programme", {
                "start": fmt_dt(start.astimezone(LA)),
                "stop": fmt_dt(stop.astimezone(LA)),
            })
            ET.SubElement(row, "title").text = f"Show {index}"
            rows.append(row)
        require_future_coverage(rows, now, hours=3)


    def test_incomplete_clickthecity_coverage_preserves_last_known_good(self):
        now = datetime(2026, 11, 23, 10, 0, tzinfo=LA)
        root = ET.Element("tv")
        old = ET.SubElement(root, "programme", {
            "channel": "pbo",
            "start": fmt_dt(now - timedelta(hours=1)),
            "stop": fmt_dt(now + timedelta(hours=3)),
        })
        ET.SubElement(old, "title").text = "Last Known Good"

        # The source returns many rows, but its first listing begins three
        # hours after now. Row count alone must not permit replacement.
        entries = [
            (now + timedelta(hours=3 + index), f"New Show {index}")
            for index in range(9)
        ]
        with patch("scripts.update_epg.clickthecity_schedule", return_value=entries):
            added = replace_clickthecity_channel(
                root, "pbo", "https://example.test/pbo", minimum_rows=8,
                source=object(), clock=lambda: now,
            )
        self.assertEqual(added, 8)
        self.assertEqual(len(root.findall("programme[@channel='pbo']")), 9)
        self.assertEqual(root.find("programme[@channel='pbo']/title").text, "Last Known Good")

    def test_clickthecity_gap_fill_never_replaces_existing_rows(self):
        now = datetime(2026, 11, 23, 10, 0, tzinfo=LA)
        root = ET.Element("tv")
        originals = []
        for start_hour, stop_hour, title in (
            (8, 9, "Completed show"),
            (9, 11, "Show already airing"),
            (11, 15, "Existing future listing"),
        ):
            row = ET.SubElement(root, "programme", {
                "channel": "pbo",
                "start": fmt_dt(now.replace(hour=start_hour)),
                "stop": fmt_dt(now.replace(hour=stop_hour)),
            })
            ET.SubElement(row, "title").text = title
            originals.append(row)

        entries = [
            (now + timedelta(hours=index), f"ClickTheCity show {index}")
            for index in range(4)
        ]
        with patch("scripts.update_epg.clickthecity_schedule", return_value=entries):
            added = replace_clickthecity_channel(
                root, "pbo", "https://example.test/pbo", minimum_rows=3,
                source=object(), clock=lambda: now,
            )

        self.assertEqual(added, 0)
        rows = root.findall("programme[@channel='pbo']")
        self.assertEqual(rows, originals)
        self.assertEqual(
            [row.findtext("title") for row in rows],
            ["Completed show", "Show already airing", "Existing future listing"],
        )

    def test_clickthecity_final_entry_is_quarantined_without_fake_stop(self):
        root = ET.Element("tv")
        entries = [
            (datetime(2026, 11, 23, 8, 0, tzinfo=LA), "Morning Show"),
            (datetime(2026, 11, 23, 9, 0, tzinfo=LA), "Unbounded final Movie"),
        ]
        with patch("scripts.update_epg.clickthecity_schedule", return_value=entries):
            added = replace_clickthecity_channel(
                root, "pbo", "https://example.test", minimum_rows=2,
                source=object(),
                clock=lambda: datetime(2026, 11, 23, 7, 0, tzinfo=LA),
            )
        self.assertEqual(added, 1)
        rows = root.findall("programme")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].findtext("title"), "Morning Show")
        self.assertEqual(rows[0].get("stop"), fmt_dt(datetime(2026, 11, 23, 9, 0, tzinfo=LA)))

    def test_scrubbers_remove_long_and_single_character_rows_and_fix_lang(self):
        root = ET.Element("tv")
        long_row = ET.SubElement(root, "programme", {
            "channel": "test_channel", "start": "20261123000000 -0800",
            "stop": "20261123100000 -0800",
        })
        ET.SubElement(long_row, "title").text = "G Diaries"
        short_row = ET.SubElement(root, "programme", {
            "channel": "gma_life_tv_410427", "start": "20261123000000 -0800",
            "stop": "20261123010000 -0800",
        })
        ET.SubElement(short_row, "title").text = "I"
        good = ET.SubElement(root, "programme", {
            "channel": "cinemaone", "start": "20261123000000 -0800",
            "stop": "20261123010000 -0800",
        })
        ET.SubElement(good, "title", {"lang": "zh"}).text = "Movie"
        ET.SubElement(good, "desc", {"lang": "zh"}).text = "Description"
        self.assertEqual(scrub_excessive_durations(root), 1)
        self.assertEqual(scrub_truncated_titles(root), 1)
        self.assertEqual(sanitize_language_attributes(root), 2)
        self.assertEqual(len(root.findall("programme")), 1)
        self.assertEqual(good.find("title").get("lang"), "en")


    def test_json_parser_uses_manila_dates_and_next_start_stops(self):
        payload = {
            "status": True,
            "data": {
                "details": {"network_id": "2", "name": "GMA 7"},
                "cables": [],
                "sched": [
                    {"date": "Tuesday, November 24", "sched": [
                        {"time": "5:30 AM", "show_id": "231", "title": "Unang Hirit"},
                        {"time": "8:00 AM", "show_id": "45281", "title": "Slam Dunk"},
                    ]},
                    {"date": "Wednesday, November 25", "sched": [
                        {"time": "12:30 AM", "show_id": "9", "title": "Late Movie"},
                    ]},
                ],
            },
            "message": "Ok",
        }
        rows = parse_clickthecity_json(payload, expected_netid="2", today=datetime(2026, 11, 24).date())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0].isoformat(), "2026-11-24T05:30:00+08:00")
        self.assertEqual(rows[0][1].isoformat(), "2026-11-24T08:00:00+08:00")
        self.assertEqual(rows[1][1].isoformat(), "2026-11-25T00:30:00+08:00")
        self.assertEqual(rows[1][2], "Slam Dunk")

    def test_json_parser_rejects_unsuccessful_payload(self):
        with self.assertRaisesRegex(ValueError, "status"):
            parse_clickthecity_json({"status": False, "data": {}})


    def test_json_parser_accepts_empty_schedule_without_programmes(self):
        payload = {
            "status": True,
            "data": {"details": {"network_id": "2"}, "sched": []},
        }
        self.assertEqual(
            parse_clickthecity_json(payload, expected_netid="2", today=datetime(2026, 11, 23).date()),
            [],
        )

    def test_json_parser_accepts_schedules_four_days_ahead(self):
        payload = {
            "status": True,
            "data": {
                "details": {"network_id": "2"},
                "sched": [{"date": "Friday, November 27", "sched": [
                    {"time": "5:30 AM", "title": "Unang Hirit"},
                    {"time": "8:00 AM", "title": "Slam Dunk"},
                ]}],
            },
        }
        rows = parse_clickthecity_json(
            payload, expected_netid="2", today=datetime(2026, 11, 23).date()
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0].date().isoformat(), "2026-11-27")
        self.assertEqual(rows[0][2], "Unang Hirit")

    def test_json_parser_keeps_first_duplicate_start_and_quarantines_tail(self):
        payload = {
            "status": True,
            "data": {
                "details": {"network_id": "2"},
                "sched": [{"date": "Tuesday, November 24", "sched": [
                    {"time": "5:30 AM", "title": "First Listing"},
                    {"time": "5:30 AM", "title": "Duplicate Listing"},
                ]}],
            },
        }
        rows = parse_clickthecity_json(payload, expected_netid="2", today=datetime(2026, 11, 23).date())
        self.assertEqual(rows, [])

    def test_unbounded_json_tail_cannot_be_gap_filled(self):
        root = ET.Element("tv")
        incoming = ET.Element("programme", {
            "channel": "gma", "start": "20261124053000 +0800",
        })
        ET.SubElement(incoming, "title").text = "Unbounded tail"
        added, skipped, markers = merge_missing_programmes(root, "gma", [incoming])
        self.assertEqual((added, skipped, markers), (0, 1, 0))
        self.assertEqual(root.findall("programme"), [])

    def test_json_parser_rejects_wrong_network_id(self):
        payload = {
            "status": True,
            "data": {
                "details": {"network_id": "155", "name": "VIVA Cinema"},
                "sched": [{"date": "Tuesday, November 24", "sched": [
                    {"time": "5:30 AM", "title": "Verified Movie"},
                    {"time": "7:00 AM", "title": "Next Movie"},
                ]}],
            },
        }
        with self.assertRaisesRegex(ValueError, "network_id mismatch"):
            parse_clickthecity_json(payload, expected_netid="2", today=datetime(2026, 11, 23).date())




    def test_clickthecity_schedule_prefers_verified_structured_json(self):
        import json
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo
        payload = {
            "status": True,
            "data": {
                "details": {"network_id": "2", "name": "GMA 7"},
                "sched": [{"date": "Tuesday, November 24", "sched": [
                    {"time": "5:30 AM", "title": "Unang Hirit"},
                    {"time": "8:00 AM", "title": "Slam Dunk"},
                    {"time": "8:25 AM", "title": "Next Show"},
                ]}],
            },
        }
        class Source:
            config = SimpleNamespace(source_id="2")
            def __init__(self):
                self.urls = []
            def get(self, url, timeout=45):
                self.urls.append(url)
                return json.dumps(payload).encode("utf-8")
        source = Source()
        rows = clickthecity_schedule(
            "https://www.clickthecity.com/tv/channels/gma",
            minimum_rows=1,
            source=source,
            clock=lambda: datetime(2026, 11, 24, 0, 0, tzinfo=ZoneInfo("Asia/Manila")),
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], "Unang Hirit")
        self.assertEqual(rows[0][2], rows[1][0])
        self.assertIn("/api/tv/channels/2/schedule", source.urls[0])
        self.assertEqual(rows[0][0].astimezone(LA).strftime("%Y%m%d%H%M"), "202611231330")

    def test_valid_empty_clickthecity_json_is_no_new_data_not_error(self):
        import json
        from types import SimpleNamespace
        payload = {"status": True, "data": {"details": {"network_id": "142"}, "sched": []}}

        class Source:
            config = SimpleNamespace(source_id="142")
            def get(self, url, timeout=45):
                return json.dumps(payload).encode("utf-8")

        # 10:00 LA on Nov 28 is still Nov 29 in Manila.
        now = datetime(2026, 11, 28, 10, 0, tzinfo=LA)
        # Keep this unit test hermetic: the real browser fallback is tested
        # separately and must not make network requests from this empty-response case.
        with patch("scripts.update_epg._fetch_clickthecity_browser_text", return_value=""):
            rows = clickthecity_schedule(
                "https://www.clickthecity.com/tv/channels/pbo",
                minimum_rows=1, source=Source(), clock=lambda: now,
            )
        self.assertEqual(rows, [])
        root = ET.Element("tv")
        with patch("scripts.update_epg.clickthecity_schedule", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "no bounded dated listings"):
                replace_clickthecity_channel(
                    root, "pbo", "https://www.clickthecity.com/tv/channels/pbo",
                    source=Source(), clock=lambda: now,
                )
        self.assertEqual(root.findall("programme"), [])

    def test_combined_ph_fills_verified_rows_after_source_gap_and_isolates_siblings(self):
        now = datetime(2026, 11, 29, 10, 0, tzinfo=LA)
        feed = ET.Element("tv")
        bad = ET.SubElement(feed, "programme", {
            "channel": "491164", "start": fmt_dt(now + timedelta(hours=4)),
            "stop": fmt_dt(now + timedelta(hours=5)),
        })
        ET.SubElement(bad, "title").text = "Late listing"
        for index in range(3):
            row = ET.SubElement(feed, "programme", {
                "channel": "491154", "start": fmt_dt(now + timedelta(hours=index)),
                "stop": fmt_dt(now + timedelta(hours=index + 1)),
            })
            ET.SubElement(row, "title").text = f"Good show {index}"

        class Source:
            def fetch_feed(self):
                return feed

        root = ET.Element("tv")
        counts = refresh_allepgneedko_gma_channels(root, source=Source(), clock=lambda: now)
        self.assertEqual(counts.get("gma_news_tv_410428"), 1)
        self.assertEqual(counts.get("gma_life_tv_410427"), 3)
        news_rows = root.findall("programme[@channel='gma_news_tv_410428']")
        self.assertEqual(len(news_rows), 1)
        self.assertEqual(news_rows[0].findtext("title"), "Late listing")
        self.assertEqual(len(root.findall("programme[@channel='gma_life_tv_410427']")), 3)

    def test_nonempty_incomplete_structured_api_still_tries_dated_page_fallback(self):
        import json
        from types import SimpleNamespace
        payload = {
            "status": True,
            "data": {
                "details": {"network_id": "142", "name": "PBO"},
                "sched": [{
                    "date": "November 29",
                    "sched": [
                        {"time": "6:00 PM", "title": "API fragment one"},
                        {"time": "7:00 PM", "title": "API fragment two"},
                    ],
                }],
            },
        }
        page = """Complete TV schedule and programming guide for November 29, 2026.
Today's Programs
1. 6:00 PM – First verified page show
2. 7:00 PM – Second verified page show
3. 8:00 PM – Third verified page show
"""
        class Source:
            config = SimpleNamespace(source_id="142")
            def __init__(self):
                self.page_requested = False
            def get(self, url, timeout=45):
                if "/api/tv/channels/142/schedule" in url:
                    return json.dumps(payload).encode("utf-8")
                self.page_requested = True
                return page.encode("utf-8")

        source = Source()
        now = datetime(2026, 11, 29, 0, 0, tzinfo=LA)
        rows = clickthecity_schedule(
            "https://www.clickthecity.com/tv/channels/pbo",
            minimum_rows=1, source=source, clock=lambda: now,
        )
        self.assertTrue(source.page_requested)
        self.assertEqual([row[1] for row in rows], [
            "First verified page show",
            "Second verified page show",
            "Third verified page show",
        ])
        self.assertIsNone(rows[-1][2])

    def test_dated_page_fallback_does_not_reject_verified_rows_below_diagnostic_minimum(self):
        from types import SimpleNamespace
        page = """Complete TV schedule and programming guide for November 29, 2026.
Today's Programs
1. 6:00 PM – Verified show one
2. 7:00 PM – Verified show two
3. 8:00 PM – Verified show three
"""
        class Source:
            config = SimpleNamespace(source_id="142")
            def get(self, url, timeout=45):
                return page.encode("utf-8")

        now = datetime(2026, 11, 29, 0, 0, tzinfo=LA)
        rows = clickthecity_schedule(
            "https://www.clickthecity.com/tv/channels/pbo",
            minimum_rows=8, source=Source(), clock=lambda: now,
        )
        self.assertEqual([row[1] for row in rows], [
            "Verified show one", "Verified show two", "Verified show three",
        ])
        self.assertIsNone(rows[-1][2])

    def test_empty_structured_api_falls_back_to_current_dated_channel_page(self):
        import json
        from types import SimpleNamespace
        payload = {"status": True, "data": {"details": {"network_id": "142"}, "sched": []}}
        page = """Complete TV schedule and programming guide for November 29, 2026.
Today's Programs
1. 8:00 AM – First verified show
2. 9:00 AM – Second verified show
3. 10:00 AM – Third verified show
"""
        class Source:
            config = SimpleNamespace(source_id="142")
            def get(self, url, timeout=45):
                if "/api/tv/channels/142/schedule" in url:
                    return json.dumps(payload).encode("utf-8")
                return page.encode("utf-8")
        now = datetime(2026, 11, 29, 0, 0, tzinfo=LA)
        rows = clickthecity_schedule(
            "https://www.clickthecity.com/tv/channels/pbo",
            minimum_rows=1, source=Source(), clock=lambda: now,
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][1], "First verified show")
        self.assertEqual(rows[1][1], "Second verified show")
        self.assertIsNone(rows[2][2])


    def test_clickthecity_api_payload_shape_and_timezone_for_all_six_netids(self):
        # The production API shape observed by the live updater is:
        # status -> data.details.network_id and data.sched[].date/sched[].time/title.
        # 18:00 Manila maps to 02:00 LA (PST); 00:00 next day maps to 08:00 LA.
        netids = {
            "pbo": "142",
            "kapamilya_channel": "184",
            "solar_flix": "137",
            "viva_cinema": "155",
            "gma": "2",
            "gtv": "143",
        }
        for channel, netid in netids.items():
            with self.subTest(channel=channel, netid=netid):
                payload = {
                    "status": True,
                    "data": {
                        "details": {"network_id": netid},
                        "sched": [
                            {"date": "Monday, November 30", "sched": [
                                {"time": "6:00 PM", "title": "Observed-shape listing one"},
                                {"time": "8:00 PM", "title": "Observed-shape listing two"},
                            ]},
                            {"date": "Tuesday, December 1", "sched": [
                                {"time": "12:00 AM", "title": "Unbounded final listing"},
                            ]},
                        ],
                    },
                }
                rows = parse_clickthecity_json(
                    payload,
                    expected_netid=netid,
                    today=datetime(2026, 11, 30).date(),
                )
                self.assertEqual(len(rows), 2)
                self.assertEqual(
                    rows[0][0].astimezone(LA).strftime("%Y%m%d%H%M"),
                    "202611300200",
                )
                self.assertEqual(
                    rows[0][1].astimezone(LA).strftime("%Y%m%d%H%M"),
                    "202611300400",
                )
                self.assertEqual(
                    rows[1][1].astimezone(LA).strftime("%Y%m%d%H%M"),
                    "202611300800",
                )

    def test_clickthecity_partial_overlap_fills_uncovered_slice(self):
        channel = "pbo"
        root = ET.Element("tv")
        start = datetime(2026, 11, 29, 12, 0, tzinfo=LA)
        existing_stop = start + timedelta(minutes=30)
        old = ET.SubElement(root, "programme", {
            "channel": channel, "start": fmt_dt(start),
            "stop": fmt_dt(existing_stop),
        })
        ET.SubElement(old, "title").text = "Existing programme"
        source_stop = start + timedelta(hours=1)
        source_rows = [(start, "Source programme", source_stop)]
        clock = lambda: datetime(2026, 11, 29, 10, 0, tzinfo=LA)
        with patch("scripts.update_epg.clickthecity_schedule", return_value=source_rows):
            replace_clickthecity_channel(
                root, channel, "https://www.clickthecity.com/tv/channels/pbo",
                source=object(), clock=clock,
            )
        after = root.findall("programme[@channel='pbo']")
        self.assertEqual(len(after), 2)
        titles = [row.findtext("title") for row in after]
        self.assertIn("Existing programme", titles)
        inserted = next(row for row in after if row.findtext("title") == "Source programme")
        self.assertEqual(inserted.get("start"), fmt_dt(existing_stop))
        self.assertEqual(inserted.get("stop"), fmt_dt(source_stop))

    def test_clickthecity_empty_source_is_not_counted_as_success(self):
        clock = lambda: datetime(2026, 11, 29, 10, 0, tzinfo=LA)
        root = ET.Element("tv")
        with patch("scripts.update_epg.clickthecity_schedule", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "no bounded dated listings"):
                replace_clickthecity_channel(
                    root, "pbo", "https://www.clickthecity.com/tv/channels/pbo",
                    source=object(), clock=clock,
                )

    def test_clickthecity_reconciliation_is_idempotent_when_source_interval_already_present(self):
        channel = "pbo"
        root = ET.Element("tv")
        start = datetime(2026, 11, 29, 12, 0, tzinfo=LA)
        stop = start + timedelta(hours=1)
        existing = ET.SubElement(root, "programme", {
            "channel": channel, "start": fmt_dt(start), "stop": fmt_dt(stop),
        })
        ET.SubElement(existing, "title").text = "Source programme"
        clock = lambda: datetime(2026, 11, 29, 10, 0, tzinfo=LA)
        with patch(
            "scripts.update_epg.clickthecity_schedule",
            return_value=[(start, "Source programme", stop)],
        ), patch("builtins.print"):
            added = replace_clickthecity_channel(
                root, channel, "https://www.clickthecity.com/tv/channels/pbo",
                source=object(), clock=clock,
            )
        self.assertEqual(added, 0)
        self.assertEqual(len(root.findall(f"programme[@channel='{channel}']")), 1)


    def test_clickthecity_2_8am_audit_checks_source_xml_gaps_and_timezone(self):
        channel = "pbo"
        start = datetime(2026, 11, 30, 2, 0, tzinfo=LA)
        stop = datetime(2026, 11, 30, 4, 0, tzinfo=LA)
        source = ET.Element("programme", {
            "channel": channel, "start": fmt_dt(start), "stop": fmt_dt(stop),
        })
        ET.SubElement(source, "title").text = "Verified source show"

        exact_root = ET.Element("tv")
        exact_root.append(source)
        with patch("builtins.print") as output:
            audit_clickthecity_2_8am(exact_root, channel, [source])
        exact_log = " ".join(str(call.args[0]) for call in output.call_args_list)
        self.assertIn("exact_xml=1 missing=0 wrong_gaps=0", exact_log)
        self.assertIn("Manila↔LA_timezone=verified", exact_log)
        self.assertIn("LA_offset=-0800", exact_log)

        empty_root = ET.Element("tv")
        with patch("builtins.print") as output:
            audit_clickthecity_2_8am(empty_root, channel, [source])
        missing_log = " ".join(str(call.args[0]) for call in output.call_args_list)
        self.assertIn("exact_xml=0 missing=1 wrong_gaps=1", missing_log)

    def test_clickthecity_2_8am_audit_flags_title_discrepancies(self):
        channel = "pbo"
        start = datetime(2026, 11, 30, 2, 0, tzinfo=LA)
        stop = datetime(2026, 11, 30, 4, 0, tzinfo=LA)
        source = ET.Element("programme", {
            "channel": channel, "start": fmt_dt(start), "stop": fmt_dt(stop),
        })
        ET.SubElement(source, "title").text = "Source title"
        root = ET.Element("tv")
        existing = ET.SubElement(root, "programme", {
            "channel": channel, "start": fmt_dt(start), "stop": fmt_dt(stop),
        })
        ET.SubElement(existing, "title").text = "Different existing title"
        with patch("builtins.print") as output:
            audit_clickthecity_2_8am(root, channel, [source])
        log = " ".join(str(call.args[0]) for call in output.call_args_list)
        self.assertIn("missing=1 wrong_gaps=0", log)
        self.assertIn("title_or_boundary_discrepancies=1", log)

    def test_clickthecity_merge_exception_restores_last_known_good_channel(self):
        channel = "pbo"
        root = ET.Element("tv")
        old_start = datetime(2026, 11, 29, 11, 0, tzinfo=LA)
        old = ET.SubElement(root, "programme", {
            "channel": channel, "start": fmt_dt(old_start),
            "stop": fmt_dt(old_start + timedelta(hours=1)),
        })
        ET.SubElement(old, "title").text = "Keep this programme"
        before = [(row.attrib.copy(), row.findtext("title")) for row in root.findall("programme")]
        start = datetime(2026, 11, 29, 12, 0, tzinfo=LA)
        source_rows = [(start, "Incoming source show", start + timedelta(hours=1))]
        def mutate_then_fail(target_root, target_id, rows):
            incoming = ET.SubElement(target_root, "programme", {
                "channel": target_id, "start": fmt_dt(start),
                "stop": fmt_dt(start + timedelta(hours=1)),
            })
            ET.SubElement(incoming, "title").text = "Partially applied"
            raise RuntimeError("simulated merge failure")
        with patch("scripts.update_epg.clickthecity_schedule", return_value=source_rows), \
             patch("scripts.update_epg.merge_missing_programmes", side_effect=mutate_then_fail):
            with self.assertRaisesRegex(RuntimeError, "last-known-good channel XML restored"):
                replace_clickthecity_channel(
                    root, channel, "https://www.clickthecity.com/tv/channels/pbo",
                    source=object(),
                    clock=lambda: datetime(2026, 11, 29, 10, 0, tzinfo=LA),
                )
        after = [(row.attrib.copy(), row.findtext("title")) for row in root.findall("programme")]
        self.assertEqual(after, before)



    def test_page_only_clickthecity_fetches_following_day_for_contiguous_boundary(self):
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo

        today = """Complete TV schedule and programming guide for November 24, 2026.
Today's Programs
1. 9:00 PM – Evening Movie
2. 11:00 PM – Final Movie
"""
        tomorrow = """Complete TV schedule and programming guide for November 25, 2026.
Today's Programs
1. 1:00 AM – First Next-Day Movie
2. 3:00 AM – Second Next-Day Movie
"""
        class Source:
            config = SimpleNamespace(source_id="0")
            def __init__(self):
                self.requested = []
            def get(self, url, timeout=45):
                self.requested.append(url)
                if "date=2026-11-25" in url:
                    return tomorrow.encode()
                return today.encode()

        source = Source()
        rows = clickthecity_schedule(
            "https://www.clickthecity.com/tv/channels/cinema-one",
            minimum_rows=2,
            source=source,
            clock=lambda: datetime(2026, 11, 24, 0, 0, tzinfo=ZoneInfo("Asia/Manila")),
        )
        self.assertEqual([row[1] for row in rows], [
            "Evening Movie", "Final Movie",
            "First Next-Day Movie", "Second Next-Day Movie",
        ])
        self.assertIsNotNone(rows[1][2])
        self.assertEqual(rows[1][2], rows[2][0])
        self.assertIsNone(rows[-1][2])
        self.assertTrue(any("date=2026-11-25" in url for url in source.requested))

    def test_page_only_clickthecity_does_not_bridge_an_overnight_source_gap(self):
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo

        today = """Complete TV schedule and programming guide for November 24, 2026.
Today's Programs
1. 7:00 PM – Evening Movie
2. 11:00 PM – Final Movie
"""
        tomorrow = """Complete TV schedule and programming guide for November 25, 2026.
Today's Programs
1. 5:00 AM – First Next-Day Movie
2. 7:00 AM – Second Next-Day Movie
"""
        class Source:
            config = SimpleNamespace(source_id="0")
            def get(self, url, timeout=45):
                if "date=2026-11-25" in url:
                    return tomorrow.encode()
                return today.encode()

        rows = clickthecity_schedule(
            "https://www.clickthecity.com/tv/channels/cinema-one",
            minimum_rows=2,
            source=Source(),
            clock=lambda: datetime(2026, 11, 24, 0, 0, tzinfo=ZoneInfo("Asia/Manila")),
        )
        self.assertIsNone(rows[1][2])

    def test_explicitly_unbounded_clickthecity_row_is_not_bridged(self):
        from scripts.update_epg import reconcile_source_channel
        now = datetime(2026, 11, 23, 7, 0, tzinfo=LA)
        root = ET.Element("tv")
        entries = [
            (now, "Unbounded final movie", None),
            (now + timedelta(hours=2), "Next day's first movie", now + timedelta(hours=4)),
        ]
        added = reconcile_source_channel(
            root, "cinemaone", entries, source_name="ClickTheCity",
            clock=lambda: now - timedelta(hours=1),
        )
        self.assertEqual(added, 1)
        titles = [row.findtext("title") for row in root.findall("programme")]
        self.assertEqual(titles, ["Next day's first movie"])


    def test_page_only_clickthecity_keeps_today_when_next_day_is_not_published(self):
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo

        today = """Complete TV schedule and programming guide for November 24, 2026.
Today's Programs
1. 9:00 PM – Evening Movie
2. 11:00 PM – Unbounded Final Movie
"""

        class Source:
            config = SimpleNamespace(source_id="0")

            def get(self, url, timeout=45):
                # The page ignores requested future dates and continues to
                # identify itself as today's schedule.
                return today.encode()

        with patch(
            "scripts.update_epg._fetch_clickthecity_browser_text",
            return_value=today,
        ), patch("builtins.print"):
            rows = clickthecity_schedule(
                "https://www.clickthecity.com/tv/channels/cinema-one",
                minimum_rows=2,
                source=Source(),
                clock=lambda: datetime(
                    2026, 11, 24, 0, 0, tzinfo=ZoneInfo("Asia/Manila")
                ),
            )

        self.assertEqual([row[1] for row in rows], [
            "Evening Movie", "Unbounded Final Movie"
        ])
        self.assertIsNotNone(rows[0][2])
        self.assertIsNone(rows[1][2])



    def test_clickthecity_json_checks_expected_channel_display_name(self):
        payload = {
            "status": True,
            "data": {
                "details": {"network_id": "82", "name": "Not Cinema One"},
                "sched": [],
            },
        }
        with self.assertRaisesRegex(ValueError, "channel identity mismatch"):
            parse_clickthecity_json(
                payload, expected_netid="82", expected_name="Cinema One",
                today=datetime(2026, 11, 24).date(),
            )

    def test_cinemaone_clickthecity_schedule_is_prohibited(self):
        from types import SimpleNamespace

        class Source:
            config = SimpleNamespace(source_id="82", channel_id="cinemaone")
            def get(self, url, timeout=45):
                raise AssertionError("ClickTheCity must not be contacted for Cinema One")

        with self.assertRaisesRegex(RuntimeError, "exclusively owned by StreamingTVGuides"):
            clickthecity_schedule(
                "https://www.clickthecity.com/tv/channels/cinema-one",
                minimum_rows=8,
                source=Source(),
                clock=lambda: datetime(2026, 11, 24, 0, 0, tzinfo=LA),
            )

    def test_cinemaone_clickthecity_refresh_is_prohibited(self):
        from types import SimpleNamespace

        root = ET.Element("tv")
        source = SimpleNamespace(config=SimpleNamespace(source_id="82", channel_id="cinemaone"))
        clock = lambda: datetime(2026, 11, 24, 10, 0, tzinfo=LA)
        with patch("scripts.update_epg.clickthecity_schedule") as fetch:
            with self.assertRaisesRegex(RuntimeError, "exclusively owned by StreamingTVGuides"):
                replace_clickthecity_channel(
                    root, "cinemaone",
                    "https://www.clickthecity.com/tv/channels/cinema-one",
                    minimum_rows=8, source=source, clock=clock,
                )
        fetch.assert_not_called()
        self.assertEqual(root.findall("programme"), [])

    def test_clickthecity_short_reader_fragment_uses_full_browser_page_and_next_day(self):
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo

        today_short = """Complete TV schedule and programming guide for November 24, 2026.
Today's Programs
1. 11:00 PM – Fragment Only
"""
        today_full = """Complete TV schedule and programming guide for November 24, 2026.
Today's Programs
1. 9:00 PM – Evening Movie
2. 11:00 PM – Final Movie
"""
        tomorrow = """Complete TV schedule and programming guide for November 25, 2026.
Today's Programs
1. 1:00 AM – First Next-Day Movie
2. 3:00 AM – Second Next-Day Movie
"""

        class Source:
            config = SimpleNamespace(source_id="2")
            def get(self, url, timeout=45):
                if "/api/tv/channels/2/schedule" in url:
                    return b"not-json"
                if "date=2026-11-25" in url:
                    return tomorrow.encode()
                return today_short.encode()

        with patch(
            "scripts.update_epg._fetch_clickthecity_browser_text",
            side_effect=lambda url: today_full,
        ) as browser_fetch:
            rows = clickthecity_schedule(
                "https://www.clickthecity.com/tv/channels/gma",
                minimum_rows=2,
                source=Source(),
                clock=lambda: datetime(2026, 11, 24, 0, 0, tzinfo=ZoneInfo("Asia/Manila")),
            )

        self.assertGreaterEqual(browser_fetch.call_count, 1)
        self.assertEqual([row[1] for row in rows], [
            "Evening Movie", "Final Movie",
            "First Next-Day Movie", "Second Next-Day Movie",
        ])
        self.assertEqual(rows[1][2], rows[2][0])

    def test_clickthecity_channel_keeps_today_when_next_day_is_not_published(self):
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo

        today = """Complete TV schedule and programming guide for November 24, 2026.
Today's Programs
1. 9:00 PM – Evening Movie
2. 11:00 PM – Final Movie
"""

        class Source:
            config = SimpleNamespace(source_id="2")
            def get(self, url, timeout=45):
                if "/api/tv/channels/2/schedule" in url:
                    return b"not-json"
                return today.encode()

        with patch(
            "scripts.update_epg._fetch_clickthecity_browser_text",
            return_value=today,
        ):
            rows = clickthecity_schedule(
                "https://www.clickthecity.com/tv/channels/gma",
                minimum_rows=2,
                source=Source(),
                clock=lambda: datetime(2026, 11, 24, 0, 0, tzinfo=ZoneInfo("Asia/Manila")),
            )

        self.assertEqual([row[1] for row in rows], ["Evening Movie", "Final Movie"])
        self.assertIsNotNone(rows[0][2])
        self.assertIsNone(rows[-1][2])

if __name__ == "__main__":
    unittest.main()