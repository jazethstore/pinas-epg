import unittest
from scripts.deps import DEFAULT_REGISTRY, ChannelOwner, validate_registry

class SourceRegistryTests(unittest.TestCase):
    def test_critical_source_ids_are_centralized(self):
        self.assertIs(validate_registry(DEFAULT_REGISTRY), DEFAULT_REGISTRY)
        self.assertEqual(DEFAULT_REGISTRY["cinemaone"].source_id, "492842")
        self.assertEqual(DEFAULT_REGISTRY["kapatid_tv5"].source_id, "464818")
        self.assertEqual(DEFAULT_REGISTRY["tfc"].source_id, "474984")

    def test_clickthecity_owners_have_urls(self):
        owners = [o for o in DEFAULT_REGISTRY.values() if o.kind == "clickthecity"]
        self.assertGreaterEqual(len(owners), 6)
        self.assertTrue(all(o.url.startswith("https://www.clickthecity.com/") for o in owners))
        self.assertEqual(
            DEFAULT_REGISTRY["viva_cinema"].url,
            "https://www.clickthecity.com/tv/channels/viva-cinema",
        )

    def test_invalid_registry_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_registry({"alias": ChannelOwner("different", "epgpw", "1")})
        with self.assertRaises(ValueError):
            validate_registry({"x": ChannelOwner("x", "unknown", "1")})

if __name__ == "__main__":
    unittest.main()
