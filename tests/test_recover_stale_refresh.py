import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from scripts.recover_stale_refresh import coverage_is_stale, freshness_is_stale, next_refresh_is_imminent, parse_time


NOW = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)
REGISTRY = {
    "gma": SimpleNamespace(required=True, enabled=True, kind="clickthecity", source_id="2"),
    "pbo": SimpleNamespace(required=True, enabled=True, kind="clickthecity", source_id="142"),
}


def record(owner, checked_at):
    return {
        "source_kind": owner.kind,
        "source_id": owner.source_id,
        "last_successful_fetch_utc": checked_at.isoformat(),
    }


class StaleRefreshRecoveryTests(unittest.TestCase):
    def test_each_required_channel_must_be_fresh(self):
        fresh = {
            "updated_at_utc": NOW.isoformat(),
            "channels": {
                "gma": record(REGISTRY["gma"], NOW - timedelta(minutes=10)),
                "pbo": record(REGISTRY["pbo"], NOW - timedelta(minutes=34)),
            },
        }
        stale_channel_but_recent_global_timestamp = {
            "updated_at_utc": NOW.isoformat(),
            "channels": {
                "gma": record(REGISTRY["gma"], NOW - timedelta(minutes=10)),
                "pbo": record(REGISTRY["pbo"], NOW - timedelta(minutes=36)),
            },
        }
        self.assertFalse(freshness_is_stale(fresh, NOW, REGISTRY))
        self.assertTrue(freshness_is_stale(stale_channel_but_recent_global_timestamp, NOW, REGISTRY))

    def test_missing_channel_record_or_invalid_timestamp_is_stale(self):
        self.assertTrue(freshness_is_stale({}, NOW, REGISTRY))
        missing = {"channels": {"gma": record(REGISTRY["gma"], NOW)}}
        self.assertTrue(freshness_is_stale(missing, NOW, REGISTRY))
        invalid = {
            "channels": {
                "gma": record(REGISTRY["gma"], NOW),
                "pbo": {**record(REGISTRY["pbo"], NOW), "last_successful_fetch_utc": "not-a-time"},
            }
        }
        self.assertTrue(freshness_is_stale(invalid, NOW, REGISTRY))

    def test_source_identity_mismatch_is_stale(self):
        state = {
            "channels": {
                "gma": record(REGISTRY["gma"], NOW),
                "pbo": {**record(REGISTRY["pbo"], NOW), "source_id": "wrong-id"},
            }
        }
        self.assertTrue(freshness_is_stale(state, NOW, REGISTRY))

    def test_recent_verified_gma_off_air_check_counts_as_source_check(self):
        state = {
            "channels": {
                "gma": {
                    "source_kind": "clickthecity",
                    "source_id": "2",
                    "last_verified_off_air_utc": (NOW - timedelta(minutes=5)).isoformat(),
                },
                "pbo": record(REGISTRY["pbo"], NOW - timedelta(minutes=10)),
            }
        }
        self.assertFalse(freshness_is_stale(state, NOW, REGISTRY))

    def test_recent_gma_off_air_observation_is_not_fresh_after_blackout_window(self):
        # 06:00 Manila: the 23:30-05:30 Manila off-air window has ended.
        now = datetime(2026, 12, 22, 22, 0, tzinfo=timezone.utc)
        state = {
            "channels": {
                "gma": {
                    "source_kind": "clickthecity",
                    "source_id": "2",
                    "last_verified_off_air_utc": (now - timedelta(minutes=5)).isoformat(),
                },
                "pbo": record(REGISTRY["pbo"], now - timedelta(minutes=10)),
            }
        }
        self.assertTrue(freshness_is_stale(state, now, REGISTRY))

    def test_gma_off_air_observation_with_wrong_source_identity_is_not_fresh(self):
        state = {
            "channels": {
                "gma": {
                    "source_kind": "clickthecity",
                    "source_id": "wrong-id",
                    "last_verified_off_air_utc": (NOW - timedelta(minutes=5)).isoformat(),
                },
                "pbo": record(REGISTRY["pbo"], NOW - timedelta(minutes=10)),
            }
        }
        self.assertTrue(freshness_is_stale(state, NOW, REGISTRY))

    def test_recent_in_progress_refresh_blocks_duplicate_recovery(self):
        from scripts.recover_stale_refresh import find_active_recent_refresh
        runs = [{
            "run_number": 123,
            "created_at": (NOW - timedelta(minutes=10)).isoformat(),
            "status": "in_progress",
            "conclusion": None,
        }]
        self.assertEqual(find_active_recent_refresh(runs, NOW), runs[0])

    def test_recent_completed_failure_does_not_block_recovery(self):
        from scripts.recover_stale_refresh import find_active_recent_refresh
        runs = [{
            "run_number": 124,
            "created_at": (NOW - timedelta(minutes=10)).isoformat(),
            "status": "completed",
            "conclusion": "failure",
        }]
        self.assertIsNone(find_active_recent_refresh(runs, NOW))

    def test_recent_completed_success_does_not_block_recovery_when_state_is_stale(self):
        from scripts.recover_stale_refresh import find_active_recent_refresh
        runs = [{
            "run_number": 125,
            "created_at": (NOW - timedelta(minutes=10)).isoformat(),
            "status": "completed",
            "conclusion": "success",
        }]
        self.assertIsNone(find_active_recent_refresh(runs, NOW))

    def test_old_in_progress_refresh_does_not_block_recovery(self):
        from scripts.recover_stale_refresh import find_active_recent_refresh
        runs = [{
            "run_number": 126,
            "created_at": (NOW - timedelta(hours=1)).isoformat(),
            "status": "in_progress",
            "conclusion": None,
        }]
        self.assertIsNone(find_active_recent_refresh(runs, NOW))

    def test_next_normal_trigger_within_five_minutes_is_deferred(self):
        la = ZoneInfo("America/Los_Angeles")
        self.assertTrue(next_refresh_is_imminent(datetime(2026, 12, 22, 9, 31, tzinfo=la)))
        self.assertFalse(next_refresh_is_imminent(datetime(2026, 12, 22, 9, 28, tzinfo=la)))

    def test_next_refresh_tick_after_minute_34_is_next_hour_minute_04(self):
        la = ZoneInfo("America/Los_Angeles")
        self.assertTrue(next_refresh_is_imminent(datetime(2026, 12, 22, 9, 59, tzinfo=la)))
        self.assertFalse(next_refresh_is_imminent(datetime(2026, 12, 22, 9, 58, tzinfo=la)))

    def test_does_not_defer_to_nine_pm_tick_outside_refresh_window(self):
        la = ZoneInfo("America/Los_Angeles")
        self.assertFalse(next_refresh_is_imminent(datetime(2026, 12, 22, 20, 55, tzinfo=la)))
        self.assertFalse(next_refresh_is_imminent(datetime(2026, 12, 22, 20, 59, tzinfo=la)))



    def test_fresh_source_timestamps_do_not_hide_short_three_hour_guide_coverage(self):
        from scripts.deps import DEFAULT_REGISTRY
        from scripts.validate_production_coverage import POLICY

        root = ET.Element("tv")
        start = NOW - timedelta(minutes=5)
        stop = NOW + timedelta(hours=3, minutes=5)
        for channel_id in POLICY:
            row = ET.SubElement(root, "programme", {
                "channel": channel_id,
                "start": start.strftime("%Y%m%d%H%M%S %z"),
                "stop": stop.strftime("%Y%m%d%H%M%S %z"),
            })
            ET.SubElement(row, "title").text = "Verified test programme"
        state = {"channels": {
            channel_id: {
                "source_kind": DEFAULT_REGISTRY[channel_id].kind,
                "source_id": DEFAULT_REGISTRY[channel_id].source_id,
                "last_successful_fetch_utc": NOW.isoformat(),
            }
            for channel_id in POLICY
        }}
        self.assertFalse(coverage_is_stale(root, state, NOW))

        pbo = root.find("programme[@channel='pbo']")
        pbo.set("stop", (NOW + timedelta(hours=1)).strftime("%Y%m%d%H%M%S %z"))
        self.assertTrue(coverage_is_stale(root, state, NOW))

    def test_empty_or_missing_programme_coverage_triggers_recovery(self):
        root = ET.Element("tv")
        self.assertTrue(coverage_is_stale(root, {"channels": {}}, NOW))

    def test_missing_or_corrupt_freshness_file_is_treated_as_unknown_state(self):
        import json
        import tempfile
        from pathlib import Path
        from scripts.recover_stale_refresh import load_freshness_state
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source_freshness.json"
            state, error = load_freshness_state(path)
            self.assertEqual(state, {"channels": {}})
            self.assertIsNotNone(error)
            path.write_text("{not-json", encoding="utf-8")
            state, error = load_freshness_state(path)
            self.assertEqual(state, {"channels": {}})
            self.assertIsNotNone(error)

    def test_malformed_freshness_state_triggers_recovery_instead_of_crashing(self):
        root = ET.Element("tv")
        for state in ([], ["bad"], {"channels": []}, {"channels": "bad"}):
            with self.subTest(state=state):
                self.assertTrue(coverage_is_stale(root, state, NOW))


    def test_recovery_freshness_boundary_is_35_minutes(self):
        fresh = {"channels": {
            "gma": record(REGISTRY["gma"], NOW - timedelta(minutes=35)),
            "pbo": record(REGISTRY["pbo"], NOW - timedelta(minutes=35)),
        }}
        stale = {"channels": {
            "gma": record(REGISTRY["gma"], NOW - timedelta(minutes=35, seconds=1)),
            "pbo": record(REGISTRY["pbo"], NOW - timedelta(minutes=10)),
        }}
        self.assertFalse(freshness_is_stale(fresh, NOW, REGISTRY))
        self.assertTrue(freshness_is_stale(stale, NOW, REGISTRY))


    def test_recent_failed_dispatch_cools_down_but_scheduled_failures_do_not(self):
        from scripts.recover_stale_refresh import find_recent_failed_dispatch
        recent = {
            "created_at": (NOW - timedelta(minutes=7)).isoformat(),
            "updated_at": (NOW - timedelta(minutes=3)).isoformat(),
            "event": "workflow_dispatch", "status": "completed", "conclusion": "failure",
        }
        self.assertEqual(find_recent_failed_dispatch([recent], NOW), recent)
        self.assertIsNone(find_recent_failed_dispatch([{**recent, "event": "schedule"}], NOW))
        self.assertIsNone(find_recent_failed_dispatch([recent], NOW + timedelta(minutes=12)))
        self.assertIsNone(find_recent_failed_dispatch([{**recent, "conclusion": "success"}], NOW))


    def test_production_cron_matches_recovery_schedule(self):
        from pathlib import Path
        from scripts.recover_stale_refresh import REFRESH_CRON_MINUTES
        cron = ",".join(map(str, REFRESH_CRON_MINUTES))
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/daily-epg.yml").read_text()
        self.assertIn(f'- cron: "{cron} * * * *"', workflow)

    def test_fresh_ledger_cannot_hide_failed_production_workflow(self):
        from unittest.mock import patch, MagicMock
        from scripts import recover_stale_refresh as recovery
        response = MagicMock()
        response.__enter__.return_value.status = 204
        with patch.dict("os.environ", {"GITHUB_TOKEN": "test", "GITHUB_REPOSITORY": "owner/repo"}), \
             patch.object(recovery, "load_freshness_state", return_value=({}, None)), \
             patch.object(recovery, "freshness_is_stale", return_value=False), \
             patch.object(recovery.ET, "parse"), \
             patch.object(recovery, "coverage_is_stale", return_value=False), \
             patch.object(recovery, "required_programme_coverage_gaps", return_value=[]), \
             patch.object(recovery, "request_json", return_value={"workflow_runs": []}), \
             patch.object(recovery, "urlopen", return_value=response) as send:
            self.assertEqual(recovery.recover(NOW)[0], "not_needed")
            send.assert_not_called()
            self.assertEqual(recovery.recover(NOW, failed_refresh=True)[0], "dispatched")
            self.assertEqual(send.call_count, 1)
            self.assertEqual(recovery.recover(NOW.replace(hour=6), failed_refresh=True)[0], "outside_window")
            self.assertEqual(send.call_count, 1)

    def test_invalid_runs_api_response_does_not_dispatch_blindly(self):
        from unittest.mock import patch
        from scripts import recover_stale_refresh as recovery
        with patch.dict("os.environ", {"GITHUB_TOKEN": "test", "GITHUB_REPOSITORY": "owner/repo"}), \
             patch.object(recovery, "load_freshness_state", return_value=({}, None)), \
             patch.object(recovery, "freshness_is_stale", return_value=True), \
             patch.object(recovery.ET, "parse"), \
             patch.object(recovery, "coverage_is_stale", return_value=False), \
             patch.object(recovery, "required_programme_coverage_gaps", return_value=[]), \
             patch.object(recovery, "request_json", return_value={"unexpected": []}), \
             patch.object(recovery, "urlopen") as send:
            self.assertEqual(recovery.recover(NOW)[0], "error")
            send.assert_not_called()


    def test_github_read_retries_transient_errors_but_not_auth_failure(self):
        from unittest.mock import patch, MagicMock
        from urllib.error import HTTPError, URLError
        from scripts import recover_stale_refresh as recovery
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"workflow_runs": []}'
        pause = MagicMock()
        with patch.object(recovery, "urlopen", side_effect=[URLError("temporary"), response]) as read:
            self.assertEqual(recovery.request_json("https://api.github.com/test", "test", pause), {"workflow_runs": []})
            self.assertEqual(read.call_count, 2)
            pause.assert_called_once_with(3)
        with patch.object(recovery, "urlopen", side_effect=HTTPError("https://api.github.com/test", 401, "Unauthorized", {}, None)) as read:
            with self.assertRaises(HTTPError):
                recovery.request_json("https://api.github.com/test", "test", pause)
            self.assertEqual(read.call_count, 1)


if __name__ == "__main__":
    unittest.main()
