import unittest
from scripts.deps import (
    DEFAULT_REGISTRY,
    ChannelOwner,
    is_placeholder_owner,
    required_channel_ids,
    enabled_clickthecity_owners,
    validate_registry,
)


class SourceRegistryTests(unittest.TestCase):
    def test_tfc_uses_streamingtvguides_filpehd_and_never_epgpw(self):
        self.assertIs(validate_registry(DEFAULT_REGISTRY), DEFAULT_REGISTRY)
        self.assertFalse(any(owner.kind == "epgpw" for owner in DEFAULT_REGISTRY.values()))
        owner = DEFAULT_REGISTRY["tfc"]
        self.assertEqual(owner.kind, "streamingtvguides")
        self.assertEqual(owner.source_id, "FILPEHD")
        self.assertEqual(owner.url, "https://streamingtvguides.com/Channel/FILPEHD")
        self.assertTrue(owner.enabled)
        self.assertTrue(owner.required)

    def test_cinema_one_uses_streamingtvguides_as_sole_source(self):
        owner = DEFAULT_REGISTRY["cinemaone"]
        self.assertEqual(owner.kind, "streamingtvguides")
        self.assertEqual(owner.source_id, "CINEONE")
        self.assertEqual(owner.min_rows, 8)
        self.assertEqual(owner.url, "https://streamingtvguides.com/Channel/CINEONE")
        self.assertTrue(owner.enabled)
        self.assertTrue(owner.required)
        self.assertNotIn(owner, enabled_clickthecity_owners())
        self.assertIn("cinemaone", required_channel_ids())
        self.assertFalse(is_placeholder_owner(owner))

    def test_verified_source_mappings_are_explicit(self):
        expected = {
            "gmapinoytv_asia": ("epg_pw", "491168"),
            "gma_news_tv_410428": ("combined_ph", "491164"),
            "gma_life_tv_410427": ("combined_ph", "491154"),
            "cinemaone": ("streamingtvguides", "CINEONE"),
            "pbo": ("clickthecity", "142"),
            "kapamilya_channel": ("clickthecity", "184"),
            "solar_flix": ("clickthecity", "137"),
            "viva_cinema": ("clickthecity", "155"),
            "gma": ("clickthecity", "2"),
            "gtv": ("clickthecity", "143"),
            "tv5": ("clickthecity", "5"),
            "jeepney_tv": ("clickthecity", "179"),
            "kapatid_tv5": ("tvpassport", "11379"),
            "tfc": ("streamingtvguides", "FILPEHD"),
        }
        for channel_id, expected_owner in expected.items():
            with self.subTest(channel=channel_id):
                owner = DEFAULT_REGISTRY[channel_id]
                self.assertEqual((owner.kind, owner.source_id), expected_owner)
                self.assertTrue(owner.enabled)

        self.assertEqual(
            DEFAULT_REGISTRY["gmapinoytv_asia"].url,
            "https://epg.pw/api/epg.xml?channel_id=491168",
        )
        self.assertFalse(DEFAULT_REGISTRY["gmapinoytv_asia"].required)
        self.assertEqual(set(DEFAULT_REGISTRY)-required_channel_ids(), {"gmapinoytv_asia"})
        with self.assertRaises(ValueError):
            validate_registry({"tfc": ChannelOwner("tfc", "epg_pw", "491168", "https://epg.pw/api/epg.xml?channel_id=491168")})
        for channel_id, netid, slug in (("gma", "2", "gma"), ("gtv", "143", "gtv")):
            owner = DEFAULT_REGISTRY[channel_id]
            self.assertTrue(owner.required)
            self.assertEqual(owner.kind, "clickthecity")
            self.assertEqual(owner.source_id, netid)
            self.assertEqual(
                owner.url,
                f"https://www.clickthecity.com/tv/channels/{slug}",
            )
            self.assertIn(owner, enabled_clickthecity_owners())

    def test_clickthecity_owners_have_urls(self):
        owners = [o for o in DEFAULT_REGISTRY.values() if o.kind == "clickthecity" and o.enabled]
        self.assertGreaterEqual(len(owners), 7)
        self.assertTrue(all(o.url.startswith("https://www.clickthecity.com/") for o in owners))

    def test_invalid_registry_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_registry({"alias": ChannelOwner("different", "retained", "none")})
        with self.assertRaises(ValueError):
            validate_registry({"x": ChannelOwner("x", "unknown", "1")})


if __name__ == "__main__":
    unittest.main()
