import unittest
from datetime import date
from scripts.refresh_core import FilmthequeSource, SourceConfig


class FakeHttp:
    def __init__(self, payload):
        self.payload = payload
        self.requested = []
        self.requests = []
    def __call__(self, request, timeout):
        self.requested.append(request.full_url)
        self.requests.append(request)
        return self.payload.encode("utf-8")


class FilmthequeSourceTests(unittest.TestCase):
    def test_singapore_times_convert_to_la_with_live_alignment(self):
        html = """
        <h1>GMA Pinoy TV TV schedule</h1>
        <h2>Schedule for Thu 3 Dec (Singapore time)</h2>
        <ol>
          <li>00:00–00:35 Maria Clara at Ibarra</li>
          <li>00:35–01:10 Delivery Boi</li>
          <li>01:10–01:50 The Master Cutter</li>
          <li>01:50–02:30 Task Force Firewall</li>
          <li>02:30–04:30 It's Showtime</li>
          <li>04:30–05:00 Usap-usapan</li>
          <li>05:00–05:45 Saksi</li>
          <li>05:45–06:15 The 700 Club Asia</li>
        </ol>
        <h2>Movies and series coming up on GMA Pinoy TV</h2>
        """
        http = FakeHttp(html)
        config = SourceConfig(
            channel_id="gmapinoytv_asia",
            kind="filmtheque",
            source_id="gma-pinoy-tv-sg",
            url="https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg",
            min_rows=8,
        )
        source = FilmthequeSource(config, http, lambda: None)
        root = source.fetch_channel_for_date(date(2026, 12, 3))
        rows = root.findall("programme")
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0].findtext("title"), "Maria Clara at Ibarra")
        self.assertEqual(rows[0].get("start"), "20261202073000 -0800")
        self.assertEqual(rows[0].get("stop"), "20261202080500 -0800")
        self.assertEqual(rows[1].findtext("title"), "Delivery Boi")
        self.assertEqual(rows[1].get("start"), "20261202080500 -0800")
        self.assertEqual(rows[1].get("stop"), "20261202084000 -0800")
        self.assertIn("?day=2026-12-03", http.requested[0])
        request = http.requests[0]
        self.assertIn("Chrome/", request.get_header("User-agent"))
        self.assertEqual(
            request.get_header("Referer"),
            "https://www.filmtheque.com/en/guide/",
        )


    def source(self, html):
        config = SourceConfig(
            channel_id="gmapinoytv_asia", kind="filmtheque",
            source_id="gma-pinoy-tv-sg",
            url="https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg",
            min_rows=1,
        )
        return FilmthequeSource(config, FakeHttp(html), lambda: None)

    def test_explicit_unavailable_guide_does_not_parse_other_channel_rows(self):
        html = """
        <h1>GMA Pinoy TV TV schedule</h1>
        <h2>Schedule for Mon 28 Dec (Singapore time)</h2>
        <p>There is no current schedule for this channel right now.</p>
        <h2>More channels in Singapore</h2><p>10:00–11:00 Other channel</p>
        """
        with self.assertRaisesRegex(RuntimeError, "explicitly reports no current schedule"):
            self.source(html).fetch_channel_for_date(date(2026, 12, 28))

    def test_wrong_date_is_rejected_instead_of_relabeling_old_listings(self):
        html = """
        <h1>GMA Pinoy TV TV schedule</h1>
        <h2>Schedule for Mon 28 Dec (Singapore time)</h2>
        <p>10:00–11:00 A real but wrong-day listing</p>
        """
        with self.assertRaisesRegex(RuntimeError, "wrong schedule date"):
            self.source(html).fetch_channel_for_date(date(2026, 12, 29))

    def test_wrong_channel_is_rejected(self):
        html = """
        <h1>Different TV schedule</h1>
        <h2>Schedule for Mon 28 Dec (Singapore time)</h2>
        <p>10:00–11:00 Not GMA Pinoy TV</p>
        """
        with self.assertRaisesRegex(RuntimeError, "does not identify"):
            self.source(html).fetch_channel_for_date(date(2026, 12, 28))

    def test_ignores_scripts_recommendations_and_equal_start_stop(self):
        html = """
        <h1>GMA Pinoy TV TV schedule</h1>
        <h2>Schedule for Mon 28 Dec (Singapore time)</h2>
        <script>const example = '08:00–09:00 Example';</script>
        <li>10:00–11:00 Confirmed listing</li>
        <li>11:00–11:00 Unbounded listing</li>
        <h2>More channels in Singapore</h2><p>11:00–12:00 Other channel</p>
        """
        rows = self.source(html).fetch_channel_for_date(date(2026, 12, 28)).findall("programme")
        self.assertEqual([row.findtext("title") for row in rows], ["Confirmed listing"])


if __name__ == "__main__":
    unittest.main()
