import unittest

from scripts.clickthecity_probe import classify_response
from scripts.deps import DEFAULT_REGISTRY


class ClickTheCityProbeTests(unittest.TestCase):
    def test_spa_shell_is_not_mistaken_for_schedule(self):
        body = b'<html><body>Could not load channel data</body></html>'
        self.assertEqual(classify_response(body), ("spa_shell_no_legacy_rows", 0))

    def test_html_without_legacy_table_is_not_schedule(self):
        body = b'<html><body><div id="app">Loading</div></body></html>'
        self.assertEqual(classify_response(body), ("spa_shell_no_legacy_rows", 0))

    def test_legacy_table_rows_are_detected(self):
        body = b'<table id="tvlistings"><tr><td class="cPrg">Show</td></tr></table>'
        self.assertEqual(classify_response(body), ("legacy_table_present", 1))

    def test_known_legacy_netids_are_configured(self):
        actual = {
            key: owner.source_id for key, owner in DEFAULT_REGISTRY.items()
            if owner.kind == "clickthecity" and owner.source_id != "0"
        }
        self.assertEqual(actual, {
            "pbo": "142",
            "kapamilya_channel": "184",
            "solar_flix": "137",
            "viva_cinema": "155",
            "gma": "2",
            "gtv": "143",
        })

    def test_new_channel_pages_are_registered_without_fake_legacy_ids(self):
        for key, slug in (("tv5", "tv5"), ("jeepney_tv", "jeepney-tv"), ("anc_singapore", "anc")):
            owner = DEFAULT_REGISTRY[key]
            self.assertEqual(owner.url, f"https://www.clickthecity.com/tv/channels/{slug}")
            # These channels use the modern page scraper; "0" is a sentinel,
            # not a real network ID and must never be used for legacy POST data.
            self.assertEqual(owner.source_id, "0")


if __name__ == "__main__":
    unittest.main()
