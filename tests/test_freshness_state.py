import tempfile
import unittest
from pathlib import Path

from scripts.freshness_state import load_freshness_state


class FreshnessStateLoaderTests(unittest.TestCase):
    def test_missing_file_returns_unknown_empty_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state, warning = load_freshness_state(Path(directory) / "missing.json")
        self.assertEqual(state, {"version": 1, "channels": {}})
        self.assertIn("missing", warning)

    def test_invalid_json_returns_unknown_empty_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "freshness.json"
            path.write_text("{broken", encoding="utf-8")
            state, warning = load_freshness_state(path)
        self.assertEqual(state, {"version": 1, "channels": {}})
        self.assertIn("invalid", warning)

    def test_non_object_top_level_returns_unknown_empty_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "freshness.json"
            path.write_text("[]", encoding="utf-8")
            state, warning = load_freshness_state(path)
        self.assertEqual(state, {"version": 1, "channels": {}})
        self.assertIn("not a JSON object", warning)

    def test_non_object_channels_returns_unknown_empty_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "freshness.json"
            path.write_text('{"channels": []}', encoding="utf-8")
            state, warning = load_freshness_state(path)
        self.assertEqual(state, {"version": 1, "channels": {}})
        self.assertIn("channels value", warning)

    def test_bad_channel_record_is_reset_without_discarding_good_records(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "freshness.json"
            path.write_text(
                '{"version":1,"channels":{"pbo":{"source_id":"142"},"gma":[]}}',
                encoding="utf-8",
            )
            state, warning = load_freshness_state(path)
        self.assertEqual(state["channels"]["pbo"], {"source_id": "142"})
        self.assertEqual(state["channels"]["gma"], {})
        self.assertIn("gma", warning)


if __name__ == "__main__":
    unittest.main()
