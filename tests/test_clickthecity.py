import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from scripts.update_epg import LA, fmt_dt, parse_clickthecity_text, replace_authoritative_window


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


if __name__ == "__main__":
    unittest.main()
