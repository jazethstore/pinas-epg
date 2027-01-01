import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from scripts.deps import DEFAULT_REGISTRY
from scripts.source_watchdog import build_report


NOW = datetime(2026, 12, 22, 22, 0, tzinfo=timezone.utc)


def fixture_state(age):
    return {
        "channels": {
            channel_id: {
                "source_kind": owner.kind,
                "source_id": owner.source_id,
                "last_successful_fetch_utc": (NOW - age).isoformat(),
            }
            for channel_id, owner in DEFAULT_REGISTRY.items()
        }
    }


def fixture_xml():
    root = ET.Element("tv")
    for channel_id in DEFAULT_REGISTRY:
        row = ET.SubElement(root, "programme", {
            "channel": channel_id,
            "start": (NOW - timedelta(minutes=1)).strftime("%Y%m%d%H%M%S %z"),
            "stop": (NOW + timedelta(hours=4)).strftime("%Y%m%d%H%M%S %z"),
        })
        ET.SubElement(row, "title").text = "Verified test programme"
    return root


class SourceWatchdogFreshnessTests(unittest.TestCase):
    def test_all_sources_at_35_minutes_are_still_fresh(self):
        report, failed = build_report(fixture_xml(), fixture_state(timedelta(minutes=35)), now=NOW)
        self.assertFalse(failed, report)

    def test_source_older_than_35_minutes_fails_watchdog(self):
        state = fixture_state(timedelta(minutes=35, seconds=1))
        report, failed = build_report(fixture_xml(), state, now=NOW)
        self.assertTrue(failed)
        self.assertIn("STALE SOURCE [pbo]", report)

    def test_optional_pinoy_missing_or_expired_never_blocks_required_channels(self):
        root, state = fixture_xml(), fixture_state(timedelta(minutes=1))
        root.remove(root.find("programme[@channel='gmapinoytv_asia']"))
        state["channels"].pop("gmapinoytv_asia")
        report, failed = build_report(root, state, now=NOW)
        self.assertFalse(failed, report)
        self.assertIn("OPTIONAL WARNING: NEVER VERIFIED [gmapinoytv_asia]", report)
        state["channels"]["pbo"]["last_successful_fetch_utc"] = (NOW-timedelta(hours=1)).isoformat()
        report, failed = build_report(root, state, now=NOW)
        self.assertTrue(failed, report)
        self.assertIn("STALE SOURCE [pbo]", report)

    def test_source_at_34_minutes_remains_fresh(self):
        report, failed = build_report(fixture_xml(), fixture_state(timedelta(minutes=34)), now=NOW)
        self.assertFalse(failed, report)


    def test_missing_channel_with_bootstrap_metadata_fails_without_crashing(self):
        state = fixture_state(timedelta(minutes=5))
        state["bootstrap_started_at_utc"] = NOW.isoformat()
        del state["channels"]["pbo"]
        report, failed = build_report(fixture_xml(), state, now=NOW)
        self.assertTrue(failed)
        self.assertIn("NEVER VERIFIED [pbo]", report)


    def test_report_is_saved_even_if_mandatory_validation_fails(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from scripts import source_watchdog
        with TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            with patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary)}), \
                 patch.object(source_watchdog.ET, "parse") as parse, \
                 patch("scripts.freshness_state.load_freshness_state", return_value=(fixture_state(timedelta(minutes=1)), None)), \
                 patch.object(source_watchdog, "validate_structure"), \
                 patch.object(source_watchdog, "validate_production_coverage", side_effect=RuntimeError("mandatory coverage failed")):
                parse.return_value.getroot.return_value = fixture_xml()
                with self.assertRaisesRegex(RuntimeError, "mandatory coverage failed"):
                    source_watchdog.main()
                self.assertIn("EPG CHANNEL COVERAGE AND SOURCE FRESHNESS WATCHDOG", summary.read_text())


if __name__ == "__main__":
    unittest.main()
