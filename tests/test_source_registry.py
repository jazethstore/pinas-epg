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
    def test_critical_source_ids_are_centralized(self):
        self.assertIs(validate_registry(DEFAULT_REGISTRY), DEFAULT_REGISTRY)
        self.assertEqual(DEFAULT_REGISTRY["cinemaone"].source_id, "492842")
        self.assertEqual(DEFAULT_REGISTRY["kapatid_tv5"].source_id, "464818")
        self.assertEqual(DEFAULT_REGISTRY["tfc"].source_id, "474984")

    def test_authoritative_source_mappings_are_explicit(self):
        expected = {
            "cinemaone": ("epgpw", "492842"),
            "tfc": ("epgpw", "474984"),
            "kapatid_tv5": ("epgpw", "464818"),
            "gmapinoytv_asia": ("filmtheque", "gma-pinoy-tv-sg"),
            "gma_news_tv_410428": ("combined_ph", "491164"),
            "gma_life_tv_410427": ("combined_ph", "491154"),
            "pbo": ("clickthecity", "142"),
            "kapamilya_channel": ("clickthecity", "184"),
            "solar_flix": ("clickthecity", "137"),
            "viva_cinema": ("clickthecity", "155"),
            "gma": ("clickthecity", "2"),
            "gtv": ("clickthecity", "143"),
        }
        for channel_id, expected_owner in expected.items():
            with self.subTest(channel=channel_id):
                owner = DEFAULT_REGISTRY[channel_id]
                self.assertEqual((owner.kind, owner.source_id), expected_owner)

        self.assertEqual(
            DEFAULT_REGISTRY["gmapinoytv_asia"].url,
            "https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg",
        )
        self.assertEqual(
            DEFAULT_REGISTRY["viva_cinema"].url,
            "https://www.clickthecity.com/tv/channels/viva-cinema",
        )
        # ClickTheCity explicitly has no currently published GTV schedule;
        # keep its last-known XML and let scheduled retries continue.
        self.assertFalse(DEFAULT_REGISTRY["gtv"].required)
        self.assertNotIn("gtv", required_channel_ids())

    def test_former_placeholder_channels_have_verified_clickthecity_owners(self):
        required = required_channel_ids()
        expected = {
            "jeepney_tv": "179",
            "tv5": "5",
        }
        for channel_id, source_id in expected.items():
            with self.subTest(channel=channel_id):
                owner = DEFAULT_REGISTRY[channel_id]
                self.assertEqual((owner.kind, owner.source_id), ("clickthecity", source_id))
                self.assertTrue(owner.required)
                self.assertFalse(is_placeholder_owner(owner))
                self.assertIn(channel_id, required)

    def test_anc_singapore_is_disabled_until_regional_source_is_verified(self):
        owner = DEFAULT_REGISTRY["anc_singapore"]
        self.assertEqual((owner.kind, owner.source_id), ("clickthecity", "13"))
        self.assertFalse(owner.enabled)
        self.assertFalse(owner.required)
        self.assertNotIn(owner, enabled_clickthecity_owners())
        self.assertNotIn("anc_singapore", required_channel_ids())

    def test_clickthecity_owners_have_urls(self):
        owners = [o for o in DEFAULT_REGISTRY.values() if o.kind == "clickthecity"]
        self.assertGreaterEqual(len(owners), 6)
        self.assertTrue(all(o.url.startswith("https://www.clickthecity.com/") for o in owners))

    def test_invalid_registry_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_registry({"alias": ChannelOwner("different", "epgpw", "1")})
        with self.assertRaises(ValueError):
            validate_registry({"x": ChannelOwner("x", "unknown", "1")})


if __name__ == "__main__":
    unittest.main()
