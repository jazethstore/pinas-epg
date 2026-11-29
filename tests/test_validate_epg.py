import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from scripts.validate_epg import validate_future_coverage, validate_structure


class CoveragePrecisionTests(unittest.TestCase):
    def test_cinema_one_programme_over_8_hours_is_rejected(self):
        root = ET.Element("tv")
        ET.SubElement(root, "channel", {"id": "cinemaone"})
        row = ET.SubElement(root, "programme", {
            "channel": "cinemaone",
            "start": "20261130160000 -0800",
            "stop": "20261201160000 -0800",
        })
        ET.SubElement(row, "title").text = "He's Into Her The Moviecut Part 1"
        with self.assertRaises(SystemExit):
            validate_structure(root)

    def test_real_programme_whole_second_stop_covers_rounded_three_hour_horizon(self):
        now = datetime(2026, 11, 23, 17, 59, 49, 463505, tzinfo=timezone.utc)
        rounded_now = now.replace(microsecond=0)
        root = ET.Element("tv")
        row = ET.SubElement(root, "programme", {
            "channel": "viva_cinema",
            "start": rounded_now.strftime("%Y%m%d%H%M%S +0000"),
            "stop": (rounded_now + timedelta(hours=3)).strftime("%Y%m%d%H%M%S +0000"),
        })
        ET.SubElement(row, "title").text = "Confirmed programme"
        validate_future_coverage(root, ["viva_cinema"], hours=3, now=now)

    def test_gap_placeholder_cannot_satisfy_three_hour_coverage(self):
        now = datetime(2026, 11, 23, 17, 59, 49, 463505, tzinfo=timezone.utc)
        rounded_now = now.replace(microsecond=0)
        root = ET.Element("tv")
        row = ET.SubElement(root, "programme", {
            "channel": "viva_cinema",
            "start": rounded_now.strftime("%Y%m%d%H%M%S +0000"),
            "stop": (rounded_now + timedelta(hours=3)).strftime("%Y%m%d%H%M%S +0000"),
        })
        ET.SubElement(row, "title").text = "Kapatid schedule information not published by EPG.PW"
        ET.SubElement(row, "desc").text = (
            "EPG.PW channel 464818 did not provide a verified programme. "
            "This marker is not a claimed programme title."
        )
        with self.assertRaises(SystemExit):
            validate_future_coverage(root, ["viva_cinema"], hours=3, now=now)

    def test_genuinely_short_coverage_still_fails(self):
        now = datetime(2026, 11, 23, 17, 59, 49, 463505, tzinfo=timezone.utc)
        rounded_now = now.replace(microsecond=0)
        root = ET.Element("tv")
        row = ET.SubElement(root, "programme", {
            "channel": "viva_cinema",
            "start": rounded_now.strftime("%Y%m%d%H%M%S +0000"),
            "stop": (rounded_now + timedelta(hours=2, minutes=59)).strftime("%Y%m%d%H%M%S +0000"),
        })
        ET.SubElement(row, "title").text = "Confirmed programme"
        with self.assertRaises(SystemExit):
            validate_future_coverage(root, ["viva_cinema"], hours=3, now=now)


if __name__ == "__main__":
    unittest.main()
