import unittest
from pathlib import Path

from scripts.deps import DEFAULT_REGISTRY
from scripts.source_watchdog import build_report
from scripts.validate_production_coverage import validate as validate_production_coverage
from scripts.update_epg import (
    parse_tvpassport_text, parse_streamingtvguides_text,
    refresh_streamingtvguides_channel, coalesce_streamingtvguides_poll_fragments,
)
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace


class PermanentSourcePolicyTests(unittest.TestCase):
    def test_gma_gtv_verified_offair_is_accepted_only_in_manila_blackout_window(self):
        from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air
        now = datetime(2026, 12, 16, 16, 15, tzinfo=timezone.utc)  # 00:15 Manila
        record = {
            "source_kind": "clickthecity",
            "source_id": "2",
            "last_verified_off_air_utc": "2026-12-16T16:10:00+00:00",
        }
        self.assertTrue(has_recent_verified_gma_gtv_off_air("gma", record, now))
        self.assertFalse(has_recent_verified_gma_gtv_off_air("gtv", record, now))
        self.assertFalse(has_recent_verified_gma_gtv_off_air(
            "gma", record, datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc)
        ))
        stale = dict(record, last_verified_off_air_utc="2026-12-16T12:00:00+00:00")
        self.assertFalse(has_recent_verified_gma_gtv_off_air("gma", stale, now))

    def test_watchdog_accepts_verified_gma_gtv_offair_without_faking_programme_horizon(self):
        now = datetime(2026, 12, 16, 16, 15, tzinfo=timezone.utc)
        root = ET.Element("tv")
        channels = {}
        for channel_id, owner in DEFAULT_REGISTRY.items():
            channels[channel_id] = {
                "last_successful_fetch_utc": now.isoformat(),
                "source_kind": owner.kind,
                "source_id": owner.source_id,
            }
            if channel_id not in {"gma", "gtv"}:
                row = ET.SubElement(root, "programme", {
                    "channel": channel_id,
                    "start": "20261216080000 -0800" if channel_id == "gmapinoytv_asia" else "20261216100000 -0800",
                    "stop": "20261216150000 -0800",
                })
                ET.SubElement(row, "title").text = "Verified test listing"
        for channel_id, source_id in (("gma", "2"), ("gtv", "143")):
            channels[channel_id] = {
                "last_successful_fetch_utc": "2026-12-16T11:00:00+00:00",
                "last_verified_off_air_utc": "2026-12-16T16:10:00+00:00",
                "source_kind": "clickthecity",
                "source_id": source_id,
            }
        report, failed = build_report(root, {"channels": channels}, now=now)
        self.assertFalse(failed, report)
        self.assertIn("VERIFIED OFF-AIR [gma]", report)
        self.assertIn("VERIFIED OFF-AIR [gtv]", report)
        self.assertIn("verified daily off-air horizon", report)

    def test_production_gate_allows_only_recently_verified_gma_gtv_offair(self):
        now = datetime(2026, 12, 16, 16, 15, tzinfo=timezone.utc)
        root = ET.Element("tv")
        for channel_id in ("pbo", "kapamilya_channel", "solar_flix", "viva_cinema", "tv5", "jeepney_tv"):
            row = ET.SubElement(root, "programme", {
                "channel": channel_id,
                "start": "20261216080000 -0800",
                "stop": "20261216150000 -0800",
            })
            ET.SubElement(row, "title").text = "Verified test listing"
        freshness = {"channels": {
            "gma": {
                "source_kind": "clickthecity", "source_id": "2",
                "last_verified_off_air_utc": "2026-12-16T16:10:00+00:00",
            },
            "gtv": {
                "source_kind": "clickthecity", "source_id": "143",
                "last_verified_off_air_utc": "2026-12-16T16:10:00+00:00",
            },
        }}
        validate_production_coverage(root, now=now, freshness_state=freshness)


    def test_cinema_one_is_owned_only_by_streamingtvguides(self):
        owner = DEFAULT_REGISTRY["cinemaone"]
        self.assertEqual(owner.kind, "streamingtvguides")
        self.assertTrue(owner.enabled)
        self.assertTrue(owner.required)
        self.assertEqual(owner.url, "https://streamingtvguides.com/Channel/CINEONE")
        self.assertNotIn(owner, [item for item in DEFAULT_REGISTRY.values() if item.kind == "clickthecity"])

    def test_streamingtvguides_parser_converts_utc_and_quarantines_placeholders(self):
        sample = """Cinema One TV Schedule
Current and upcoming Cinema One listings in UTC.
Playing Right Now
Wed, Dec 9 6:00 PM Now
Everyday I Love You (2015)
A young woman falls in love.
Details
Upcoming Schedule
Wed, Dec 9 8:00 PM
My Kuya's Wedding (2007)
Details
Wed, Dec 9 10:00 PM
Sigaw (2004)
Details
Thu, Dec 10 12:00 AM
Movie
Movie to be announced.
Details
Thu, Dec 10 2:00 AM
Extra Service (2017)
Details
Thu, Dec 10 4:00 AM
The Unmarried Wife (2016)
Details
Thu, Dec 10 6:00 AM
Pagpag: Siyam na Buhay (2013)
Details
Thu, Dec 10 8:00 AM
Anak ni Janice (1991)
Details
Thu, Dec 10 10:00 AM
Emong Salvacion (1996)
Details
"""
        now = datetime(2026, 12, 9, 18, 20, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0][0].strftime("%Y%m%d%H%M%S %z"), "20261209100000 -0800")
        self.assertEqual(rows[0][1].strftime("%Y%m%d%H%M%S %z"), "20261209120000 -0800")
        self.assertEqual(rows[0][2], "Everyday I Love You (2015)")
        self.assertTrue(rows[0][3])
        self.assertEqual(rows[3][2], "Movie to be announced")
        self.assertEqual(rows[3][0].strftime("%Y%m%d%H%M%S %z"), "20261209160000 -0800")

    def test_streamingtvguides_parser_accepts_production_separate_date_time_title_lines(self):
        sample = """Cinema One TV Schedule
Current and upcoming Cinema One listings in UTC.
Playing Right Now
Wed, Dec 9
8:00 PM
Now
My Kuya's Wedding (2007)
Kat, a possessive sister, does everything she can to stop her beloved brother Jeff from marrying the wrong woman.
Details
Upcoming Schedule
Wed, Dec 9
10:00 PM
Sigaw (2004)
Details
Thu, Dec 10
12:00 AM
Extra Service (2017)
Details
Thu, Dec 10
2:00 AM
The Unmarried Wife (2016)
Details
Thu, Dec 10
4:00 AM
Everyday I Love You (2015)
Details
Thu, Dec 10
6:00 AM
Pagpag: Siyam na Buhay (2013)
Details
Thu, Dec 10
8:00 AM
Anak ni Janice (1991)
Details
Thu, Dec 10
10:00 AM
Emong Salvacion (1996)
Details
"""
        now = datetime(2026, 12, 9, 20, 10, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        # Eight source starts produce seven bounded intervals; the final
        # listing has no verified stop and must not be fabricated.
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[0][0].strftime("%Y%m%d%H%M%S %z"), "20261209120000 -0800")
        self.assertEqual(rows[0][1].strftime("%Y%m%d%H%M%S %z"), "20261209140000 -0800")
        self.assertEqual(rows[0][2], "My Kuya's Wedding (2007)")
        self.assertTrue(rows[0][3])
        self.assertEqual(rows[1][2], "Sigaw (2004)")
        self.assertEqual(rows[2][2], "Extra Service (2017)")

    def test_streamingtvguides_now_marker_on_following_line_is_detected(self):
        sample = """Cinema One TV Schedule
Current and upcoming Cinema One listings in UTC.
Wed, Dec 9
8:00 PM
Now
My Kuya's Wedding (2007)
Wed, Dec 9
10:00 PM
Sigaw (2004)
"""
        now = datetime(2026, 12, 9, 20, 10, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][3])
        self.assertEqual(rows[0][2], "My Kuya's Wedding (2007)")

    def test_streamingtvguides_placeholder_remains_a_stop_boundary(self):
        sample = """Cinema One TV Schedule
Current and upcoming Cinema One listings in UTC.
Wed, Dec 9
8:00 PM
Now
My Kuya's Wedding (2007)
Wed, Dec 9
10:00 PM
Sigaw (2004)
Thu, Dec 10
12:00 AM
Movie to be announced
Thu, Dec 10
2:00 AM
Extra Service (2017)
"""
        now = datetime(2026, 12, 9, 20, 10, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertEqual([row[2] for row in rows], [
            "My Kuya's Wedding (2007)", "Sigaw (2004)",
            "Movie to be announced",
        ])
        # The placeholder is not emitted as a real movie by the refresh layer,
        # but it still ends Sigaw at its actual 12:00 AM UTC start (4:00 PM LA).
        self.assertEqual(rows[1][1].strftime("%Y%m%d%H%M%S %z"), "20261209160000 -0800")
        self.assertEqual(rows[2][0].strftime("%Y%m%d%H%M%S %z"), "20261209160000 -0800")

    def test_streamingtvguides_handles_legitimate_title_without_year_or_description(self):
        sample = """Cinema One TV Schedule
Current and upcoming Cinema One listings in UTC.
Wed, Dec 9 8:00 PM Now The B Side
Wed, Dec 9 10:00 PM Sige Subukan Mo
Thu, Dec 10 12:00 AM Ooops, Teka Lang... Diskarte Ko 'To!
"""
        now = datetime(2026, 12, 9, 20, 10, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertEqual([row[2] for row in rows], ["The B Side", "Sige Subukan Mo"])

    def test_streamingtvguides_parser_handles_markdown_and_page_timezone(self):
        sample = """Current and upcoming Cinema One listings in America/New_York.
Wed, Dec 9 **3:00 PM** *Now*
### My Kuya's Wedding (2007)
Wed, Dec 9 **5:00 PM**
### Sigaw (2004)
Wed, Dec 9 **7:00 PM**
### Extra Service (2017)
"""
        now = datetime(2026, 12, 9, 20, 10, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0].strftime("%Y%m%d%H%M%S %z"), "20261209120000 -0800")
        self.assertEqual(rows[0][1].strftime("%Y%m%d%H%M%S %z"), "20261209140000 -0800")
        self.assertEqual(rows[0][2], "My Kuya's Wedding (2007)")
        self.assertTrue(rows[0][3])

    def test_streamingtvguides_parser_handles_sao_paulo_markdown_now_and_movie_boundary(self):
        sample = """Current and upcoming The Filipino Channel HD listings in America/Sao_Paulo.
Wed, Dec 9 **5:00 PM** *Now*
### Got to Believe
Wed, Dec 9 **7:00 PM**
### TFC Kids' Zone
Wed, Dec 9 **9:00 PM**
### Movie
Movie to be announced.
Wed, Dec 9 **11:00 PM**
### Sigabo
"""
        now = datetime(2026, 12, 9, 20, 10, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0].strftime("%Y%m%d%H%M%S %z"), "20261209120000 -0800")
        self.assertEqual(rows[0][1].strftime("%Y%m%d%H%M%S %z"), "20261209140000 -0800")
        self.assertEqual(rows[0][2], "Got to Believe")
        self.assertTrue(rows[0][3])
        self.assertEqual(rows[1][2], "TFC Kids' Zone")
        self.assertEqual(rows[1][1].strftime("%Y%m%d%H%M%S %z"), "20261209160000 -0800")
        self.assertEqual(rows[2][2], "Movie to be announced")
        self.assertEqual(rows[2][0].strftime("%Y%m%d%H%M%S %z"), "20261209160000 -0800")

    def test_streamingtvguides_parser_accepts_compact_live_cards(self):
        sample = """Cinema One TV Schedule
Current and upcoming Cinema One listings in UTC.
Wed, Dec 9 6:00 PM Now Everyday I Love You (2015)
Wed, Dec 9 8:00 PM My Kuya's Wedding (2007)
Wed, Dec 9 10:00 PM Sigaw (2004)
Thu, Dec 10 12:00 AM Extra Service (2017)
Thu, Dec 10 2:00 AM The Unmarried Wife (2016)
Thu, Dec 10 4:00 AM Everyday I Love You (2015)
Thu, Dec 10 6:00 AM Pagpag: Siyam na Buhay (2013)
Thu, Dec 10 8:00 AM Anak ni Janice (1991)
Thu, Dec 10 10:00 AM Emong Salvacion (1996)
"""
        now = datetime(2026, 12, 9, 18, 20, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0][2], "Everyday I Love You (2015)")
        self.assertTrue(rows[0][3])

    def test_watchdog_does_not_report_active_cinema_one_as_disabled(self):
        root = ET.Element("tv")
        ET.SubElement(root, "programme", {
            "channel": "cinemaone",
            "start": "20261208090000 -0800",
            "stop": "20261208100000 -0800",
        })
        report = build_report(root, datetime(2026, 12, 8, 17, tzinfo=timezone.utc))
        self.assertNotIn("NO ACTIVE SOURCE [cinemaone]", report)

    def test_updater_only_classifies_disabled_retained_sources_as_inactive(self):
        updater = (Path(__file__).resolve().parents[1] / "scripts" / "update_epg.py").read_text(encoding="utf-8")
        self.assertIn('owner.kind == "retained" and not owner.enabled', updater)
        self.assertNotIn('no_active_source_channels = {"cinemaone"}', updater)

    def test_kapatid_tv5_uses_tvpassport_and_not_retained_owner(self):
        owner = DEFAULT_REGISTRY["kapatid_tv5"]
        self.assertEqual(owner.kind, "tvpassport")
        self.assertEqual(owner.source_id, "11379")
        self.assertTrue(owner.enabled)
        self.assertTrue(owner.required)

    def test_tvpassport_parser_keeps_pacific_local_starts_and_titles(self):
        sample = """TV Schedule for Kapatid TV5
Friday, December 4th TV listings for Kapatid TV5
Your Time Zone:
Select
9:00 AM
Frontline Pilipinas
Newscast anchored by journalists.
10:00 AM
Kusina ni Mamang
Pokwang showcases popular dishes.
11:00 AM
Wanted
Host helps ordinary citizens.
"""
        from datetime import date
        rows = parse_tvpassport_text(sample, date(2026, 12, 4))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0].strftime("%Y%m%d%H%M%S %z"), "20261204090000 -0800")
        self.assertEqual(rows[0][1], "Frontline Pilipinas")
        self.assertEqual(rows[1][1], "Kusina ni Mamang")

    def test_tfc_uses_streamingtvguides_filpehd_and_no_legacy_fallback(self):
        owner = DEFAULT_REGISTRY["tfc"]
        self.assertEqual((owner.kind, owner.source_id), ("streamingtvguides", "FILPEHD"))
        self.assertEqual(owner.url, "https://streamingtvguides.com/Channel/FILPEHD")
        self.assertTrue(owner.enabled)
        self.assertTrue(owner.required)
        updater = (Path(__file__).resolve().parents[1] / "scripts" / "update_epg.py").read_text(encoding="utf-8").casefold()
        refresh_core = (Path(__file__).resolve().parents[1] / "scripts" / "refresh_core.py").read_text(encoding="utf-8").casefold()
        self.assertIn('channel_id="tfc"', updater)
        self.assertIn("refresh_streamingtvguides_channel", updater)
        self.assertNotIn("refresh_tvpassport_tfc(current", updater)
        self.assertNotIn("https://epg.pw", updater)  # URL belongs only in the registry
        self.assertNotIn("epgpw", refresh_core)
        self.assertNotIn("no active source [tfc]", updater)

    def test_coalesces_legacy_streamingtvguides_poll_time_fragments(self):
        root = ET.Element("tv")
        intervals = [
            ("20261210120000 -0800", "20261210122504 -0800"),
            ("20261210122504 -0800", "20261210122726 -0800"),
            ("20261210122726 -0800", "20261210131658 -0800"),
            ("20261210131658 -0800", "20261210131915 -0800"),
            ("20261210131915 -0800", "20261210134952 -0800"),
            ("20261210134952 -0800", "20261210140000 -0800"),
        ]
        for index, (start, stop) in enumerate(intervals):
            row = ET.SubElement(root, "programme", {
                "channel": "cinemaone", "start": start, "stop": stop,
            })
            ET.SubElement(row, "title", {"lang": "en"}).text = "'Di Puwedeng Hindi Puwede! (1999)"
            source_name = "Cinema One" if index == 0 else "cinemaone"
            ET.SubElement(row, "desc", {"lang": "en"}).text = (
                f"Schedule source: StreamingTVGuides {source_name}; source times are UTC "
                "and converted to America/Los_Angeles. Stop time is the next listed start."
            )

        merged = coalesce_streamingtvguides_poll_fragments(root, "cinemaone")
        rows = root.findall("programme[@channel='cinemaone']")
        self.assertEqual(merged, 5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get("start"), "20261210120000 -0800")
        self.assertEqual(rows[0].get("stop"), "20261210140000 -0800")

    def test_does_not_merge_minute_aligned_same_title_stvg_airings(self):
        root = ET.Element("tv")
        for start, stop in [
            ("20261210120000 -0800", "20261210130000 -0800"),
            ("20261210130000 -0800", "20261210140000 -0800"),
        ]:
            row = ET.SubElement(root, "programme", {
                "channel": "cinemaone", "start": start, "stop": stop,
            })
            ET.SubElement(row, "title", {"lang": "en"}).text = "Same Movie"
            ET.SubElement(row, "desc", {"lang": "en"}).text = (
                "Schedule source: StreamingTVGuides Cinema One"
            )
        merged = coalesce_streamingtvguides_poll_fragments(root, "cinemaone")
        self.assertEqual(merged, 0)
        self.assertEqual(len(root.findall("programme[@channel='cinemaone']")), 2)

    def test_streamingtvguides_refresh_accepts_current_interval_without_now_badge(self):
        sample = """Current and upcoming Cinema One listings in UTC.
Thu, Dec 10 8:00 PM
Di Puwedeng Hindi Puwede! (1999)
Upcoming Schedule
Thu, Dec 10 10:00 PM
Pagpag: Siyam na Buhay (2013)
Thu, Dec 11 12:00 AM
Next Movie
"""
        now = datetime(2026, 12, 10, 20, 25, tzinfo=timezone.utc)

        class FakeSource:
            config = SimpleNamespace(min_rows=2)

            def fetch_schedule_text(self):
                return sample

        root = ET.Element("tv")
        count = refresh_streamingtvguides_channel(
            root, channel_id="cinemaone", source=FakeSource(),
            clock=lambda: now,
        )
        rows = root.findall("programme[@channel='cinemaone']")
        self.assertEqual(count, 2)
        self.assertEqual(rows[0].findtext("title"), "Di Puwedeng Hindi Puwede! (1999)")
        self.assertEqual(rows[0].get("start"), "20261210120000 -0800")
        self.assertEqual(rows[0].get("stop"), "20261210140000 -0800")

    def test_streamingtvguides_refresh_preserves_full_active_interval_and_clears_fragments(self):
        sample = """Current and upcoming Cinema One listings in UTC.
Playing Right Now
Thu, Dec 10 8:00 PM Now
Di Puwedeng Hindi Puwede! (1999)
Upcoming Schedule
Thu, Dec 10 10:00 PM
Pagpag: Siyam na Buhay (2013)
Thu, Dec 11 12:00 AM
Next Movie
"""
        now = datetime(2026, 12, 10, 20, 25, 4, tzinfo=timezone.utc)

        class FakeSource:
            config = SimpleNamespace(min_rows=2)

            def fetch_schedule_text(self):
                return sample

        root = ET.Element("tv")
        # Simulate the poll-time fragments produced by the old implementation.
        boundaries = [
            datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 10, 20, 25, 4, tzinfo=timezone.utc),
            datetime(2026, 12, 10, 20, 27, 26, tzinfo=timezone.utc),
            datetime(2026, 12, 10, 21, 16, 58, tzinfo=timezone.utc),
            datetime(2026, 12, 10, 21, 19, 15, tzinfo=timezone.utc),
            datetime(2026, 12, 10, 21, 49, 52, tzinfo=timezone.utc),
            datetime(2026, 12, 10, 22, 0, tzinfo=timezone.utc),
        ]
        for start, stop in zip(boundaries, boundaries[1:]):
            row = ET.SubElement(root, "programme", {
                "channel": "cinemaone",
                "start": start.astimezone(__import__("zoneinfo").ZoneInfo("America/Los_Angeles")).strftime("%Y%m%d%H%M%S %z"),
                "stop": stop.astimezone(__import__("zoneinfo").ZoneInfo("America/Los_Angeles")).strftime("%Y%m%d%H%M%S %z"),
            })
            ET.SubElement(row, "title", {"lang": "en"}).text = "Di Puwedeng Hindi Puwede! (1999)"

        refresh_streamingtvguides_channel(
            root, channel_id="cinemaone", source=FakeSource(),
            clock=lambda: now,
        )
        movie_rows = [
            row for row in root.findall("programme[@channel='cinemaone']")
            if row.findtext("title") == "Di Puwedeng Hindi Puwede! (1999)"
        ]
        self.assertEqual(len(movie_rows), 1)
        self.assertEqual(movie_rows[0].get("start"), "20261210120000 -0800")
        self.assertEqual(movie_rows[0].get("stop"), "20261210140000 -0800")

    def test_tfc_publishes_bounded_tba_but_cinema_one_still_quarantines(self):
        sample = """Current and upcoming The Filipino Channel HD listings in UTC.
Playing Right Now
Thu, Dec 10 6:00 PM Now
Current Show
Upcoming Schedule
Thu, Dec 10 7:00 PM
Next Show
Thu, Dec 10 8:00 PM
Movie
Movie to be announced.
Details
Thu, Dec 10 10:00 PM
Next Movie
Thu, Dec 10 11:00 PM
Later Show
"""
        now = datetime(2026, 12, 10, 18, 30, tzinfo=timezone.utc)

        class FakeSource:
            config = SimpleNamespace(min_rows=2)

            def fetch_schedule_text(self):
                return sample

        def clock():
            return now

        tfc_root = ET.Element("tv")
        refresh_streamingtvguides_channel(
            tfc_root, channel_id="tfc", source=FakeSource(), clock=clock
        )
        tfc_rows = tfc_root.findall("programme[@channel='tfc']")
        tba_rows = [
            row for row in tfc_rows
            if row.findtext("title") == "Movie to be announced"
        ]
        self.assertEqual(len(tba_rows), 1)
        self.assertEqual(tba_rows[0].get("start"), "20261210120000 -0800")
        self.assertEqual(tba_rows[0].get("stop"), "20261210140000 -0800")
        self.assertIn("no movie title has been supplied", tba_rows[0].findtext("desc"))

        cinema_root = ET.Element("tv")
        refresh_streamingtvguides_channel(
            cinema_root, channel_id="cinemaone", source=FakeSource(), clock=clock
        )
        cinema_rows = cinema_root.findall("programme[@channel='cinemaone']")
        self.assertEqual(len(cinema_rows), 3)
        self.assertFalse(any(
            row.findtext("title") == "Movie to be announced"
            for row in cinema_rows
        ))

    def test_streamingtvguides_accepts_bounded_five_hour_showtime_listing(self):
        sample = """Current and upcoming The Filipino Channel HD listings in UTC.
Playing Right Now
Thu, Dec 10 6:00 PM Now
It's Showtime
Upcoming Schedule
Thu, Dec 10 11:00 PM
Late Night Show
Fri, Dec 11 12:00 AM
News
"""
        now = datetime(2026, 12, 10, 18, 30, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        showtime = next(row for row in rows if row[2] == "It's Showtime")
        self.assertEqual(showtime[0].strftime("%Y%m%d%H%M%S %z"), "20261210100000 -0800")
        self.assertEqual(showtime[1].strftime("%Y%m%d%H%M%S %z"), "20261210150000 -0800")
        self.assertEqual(showtime[1] - showtime[0], timedelta(hours=5))

    def test_tfc_streamingtvguides_parser_uses_utc_and_bounded_stops(self):
        sample = """Current and upcoming The Filipino Channel HD listings in UTC.
Playing Right Now
Thu, Dec 10 6:20 PM Now
Got to Believe
Upcoming Schedule
Thu, Dec 10 7:00 PM
TFC Kids' Zone
Thu, Dec 10 7:30 PM
Oh MY Gan!
Thu, Dec 10 8:00 PM
It's Showtime
Thu, Dec 10 10:00 PM
Goin' Bulilit
Thu, Dec 10 10:40 PM
La Vida Lena
Thu, Dec 10 11:15 PM
Got to Believe
Thu, Dec 10 11:50 PM
Sigabo
Fri, Dec 11 12:25 AM
The Loyalty Game
Fri, Dec 11 1:00 AM
Love at First Spike
Fri, Dec 11 1:35 AM
TV Patrol Express
Fri, Dec 11 1:55 AM
Pamilya Talk With Tita Jing
"""
        now = datetime(2026, 12, 10, 18, 30, tzinfo=timezone.utc)
        rows = parse_streamingtvguides_text(sample, now=now)
        self.assertGreaterEqual(len(rows), 8)
        self.assertEqual(rows[0][0].strftime("%Y%m%d%H%M%S %z"), "20261210102000 -0800")
        self.assertEqual(rows[0][1].strftime("%Y%m%d%H%M%S %z"), "20261210110000 -0800")
        self.assertEqual(rows[0][2], "Got to Believe")
        self.assertTrue(rows[0][3])
        self.assertEqual(rows[1][2], "TFC Kids' Zone")
        # Last source listing has no next-start boundary, so it is not emitted.
        self.assertNotEqual(rows[-1][2], "Pamilya Talk With Tita Jing")



    def test_production_gate_defers_recent_incomplete_clickthecity_to_future_lkg(self):
        now = datetime(2026, 12, 16, 16, 15, tzinfo=timezone.utc)
        root = ET.Element("tv")
        for channel_id in ("pbo", "kapamilya_channel", "solar_flix", "viva_cinema", "tv5", "jeepney_tv"):
            row = ET.SubElement(root, "programme", {
                "channel": channel_id,
                "start": "20261216100000 +0000",
                # Retained LKG must independently cover >=3h beyond now.
                "stop": "20261216200000 +0000",
            })
            ET.SubElement(row, "title").text = "Verified retained listing"
        channels = {}
        for channel_id in ("pbo", "kapamilya_channel", "solar_flix", "viva_cinema", "tv5", "jeepney_tv"):
            owner = DEFAULT_REGISTRY[channel_id]
            channels[channel_id] = {
                "source_kind": owner.kind,
                "source_id": owner.source_id,
                "last_successful_fetch_utc": "2026-12-16T15:00:00+00:00",
                "last_refresh_failure_utc": "2026-12-16T16:10:00+00:00",
                "last_refresh_status": "incomplete",
            }
        channels["gma"] = {
            "source_kind": "clickthecity", "source_id": "2",
            "last_verified_off_air_utc": "2026-12-16T16:10:00+00:00",
        }
        channels["gtv"] = {
            "source_kind": "clickthecity", "source_id": "143",
            "last_verified_off_air_utc": "2026-12-16T16:10:00+00:00",
        }
        freshness = {"channels": channels}
        validate_production_coverage(root, now=now, freshness_state=freshness)

    def test_production_gate_does_not_defer_expired_or_stale_clickthecity_lkg(self):
        now = datetime(2026, 12, 16, 16, 15, tzinfo=timezone.utc)
        root = ET.Element("tv")
        for channel_id in ("pbo", "kapamilya_channel", "solar_flix", "viva_cinema", "tv5", "jeepney_tv"):
            row = ET.SubElement(root, "programme", {
                "channel": channel_id,
                "start": "20261216100000 +0000",
                "stop": "20261216150000 +0000",
            })
            ET.SubElement(row, "title").text = "Expired retained listing"
        channels = {}
        for channel_id in ("pbo", "kapamilya_channel", "solar_flix", "viva_cinema", "tv5", "jeepney_tv"):
            owner = DEFAULT_REGISTRY[channel_id]
            channels[channel_id] = {
                "source_kind": owner.kind,
                "source_id": owner.source_id,
                "last_successful_fetch_utc": "2026-12-16T12:00:00+00:00",
                "last_refresh_failure_utc": "2026-12-16T16:10:00+00:00",
                "last_refresh_status": "incomplete",
            }
        with self.assertRaisesRegex(RuntimeError, "Future coverage validation failed"):
            validate_production_coverage(root, now=now, freshness_state={"channels": channels})

if __name__ == "__main__":
    unittest.main()
