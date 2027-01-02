import unittest
from datetime import datetime, timezone
from scripts.update_epg import parse_streamingtvguides_text

class StreamingTVGuidesDSTTests(unittest.TestCase):
    def assert_rows(self, text, now, expected):
        rows = parse_streamingtvguides_text(text, now=now)
        actual = [(a.astimezone(timezone.utc).strftime("%H:%M"),
                   b.astimezone(timezone.utc).strftime("%H:%M"), title)
                  for a,b,title,_ in rows]
        self.assertEqual(actual, expected)

    def test_spring_forward_does_not_publish_nonexistent_programme(self):
        self.assert_rows("Listings in America/Los_Angeles\nSun, Mar 14 1:30 AM Before\n"
            "Sun, Mar 14 2:30 AM Nonexistent\nSun, Mar 14 3:30 AM After\nSun, Mar 14 4:30 AM Next",
            datetime(2027,3,14,9,tzinfo=timezone.utc),
            [("09:30","10:30","Before"),("10:30","11:30","After")])

    def test_fall_back_preserves_repeated_hour_source_order(self):
        self.assert_rows("Listings in America/Los_Angeles\nSun, Nov 7 12:30 AM Before\n"
            "Sun, Nov 7 1:30 AM First\nSun, Nov 7 1:00 AM Repeated\nSun, Nov 7 1:15 AM Later\n"
            "Sun, Nov 7 2:30 AM After\nSun, Nov 7 3:30 AM Next",
            datetime(2027,11,7,8,tzinfo=timezone.utc),
            [("07:30","08:30","Before"),("08:30","09:00","First"),("09:00","09:15","Repeated"),
             ("09:15","10:30","Later"),("10:30","11:30","After")])

    def test_same_wall_time_conflicting_titles_are_not_guessed(self):
        with self.assertRaisesRegex(ValueError, "conflicting titles"):
            parse_streamingtvguides_text("Listings in America/Los_Angeles\nSun, Nov 7 1:00 AM One\n"
                "Sun, Nov 7 1:00 AM Two\nSun, Nov 7 2:00 AM Tail", now=datetime(2027,11,7,8,tzinfo=timezone.utc))
