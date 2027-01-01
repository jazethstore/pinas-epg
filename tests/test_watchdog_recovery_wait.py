"""Regression tests for the 2027-01-01 watchdog/recovery race."""
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError
from scripts import watchdog_snapshot as snapshot
from scripts import recover_stale_refresh as recovery

NOW = datetime(2027, 1, 1, 20, 12, 0, tzinfo=timezone.utc)
TARGET = {"after": NOW.isoformat(), "event": "workflow_dispatch"}
RUN = {"id": 1101, "event": "workflow_dispatch", "created_at": NOW.isoformat(),
       "status": "in_progress", "conclusion": None}
COMPLETE = {**RUN, "status": "completed", "conclusion": "success"}
JOBS = {"jobs": [{"conclusion": "success", "steps": [
    {"name": step, "conclusion": "success"} for step in snapshot.PRODUCTION_STEPS]}]}

class RecoveryWaitTests(unittest.TestCase):
    def run_wait(self, responses, target=TARGET, limit=720):
        fake_now = [0]
        def pause(seconds):
            fake_now[0] += seconds
        read = Mock(side_effect=responses)
        result = snapshot.wait_for_recovery(target, repository="owner/repo", token="mock",
            read=read, clock=lambda: fake_now[0], pause=pause, limit=limit)
        return result, fake_now[0], read

    def test_waits_past_original_one_minute_false_failure(self):
        result, elapsed, read = self.run_wait([
            {"workflow_runs": []}, {"workflow_runs": [RUN]}, *([RUN]*7), COMPLETE, JOBS])
        self.assertTrue(result)
        self.assertGreater(elapsed, 60)
        self.assertIn("/runs/1101/jobs", read.call_args.args[0])

    def test_waits_for_exact_active_run(self):
        result, elapsed, read = self.run_wait([RUN, COMPLETE, JOBS], {"run_id": 1101})
        self.assertTrue(result)
        self.assertEqual(elapsed, 30)
        self.assertIn("/runs/1101", read.call_args_list[0].args[0])

    def test_old_green_run_cannot_substitute(self):
        old = {**COMPLETE, "created_at": "2027-01-01T20:11:59Z"}
        self.assertIsNone(snapshot.recovery_run(TARGET, [old]))
        self.assertEqual(snapshot.recovery_run(TARGET, [old, RUN]), RUN)

    def test_wrong_event_not_used_after_dispatch(self):
        scheduled = {**RUN, "event": "schedule"}
        self.assertIsNone(snapshot.recovery_run(TARGET, [scheduled]))

    def test_wrong_active_run_id_cannot_be_substituted(self):
        self.assertIsNone(snapshot.recovery_run({"run_id": 9999}, [RUN]))

    def test_newest_other_run_does_not_replace_matched_recovery(self):
        other = {**RUN, "id": 1102, "created_at": "2027-01-01T20:12:30Z"}
        self.assertEqual(snapshot.recovery_run(TARGET, [other, RUN]), RUN)

    def test_completed_failure_cancellation_and_timeout_are_not_success(self):
        for conclusion in ("failure", "cancelled", "timed_out", "skipped", "neutral"):
            with self.subTest(conclusion=conclusion):
                result, _, _ = self.run_wait([{"workflow_runs": [{**COMPLETE, "conclusion": conclusion}]}])
                self.assertFalse(result)

    def test_green_overnight_skip_cannot_be_success(self):
        skipped = {"jobs": [{"conclusion": "success", "steps": [
            {"name": name, "conclusion": "skipped"} for name in snapshot.PRODUCTION_STEPS]}]}
        self.assertFalse(self.run_wait([{"workflow_runs": [COMPLETE]}, skipped])[0])

    def test_green_run_without_worker_verification_cannot_be_success(self):
        broken = {"jobs": [{"conclusion": "success", "steps": [
            {"name": name, "conclusion": "success"} for name in snapshot.PRODUCTION_STEPS if not name.startswith("Verify Cloudflare")]}]}
        self.assertFalse(self.run_wait([{"workflow_runs": [COMPLETE]}, broken])[0])

    def test_transient_api_error_is_retried(self):
        result, _, _ = self.run_wait([URLError("temporary"), {"workflow_runs": [COMPLETE]}, JOBS])
        self.assertTrue(result)

    def test_missing_run_deadline_fails(self):
        result, elapsed, _ = self.run_wait([{"workflow_runs": []}]*3, limit=60)
        self.assertFalse(result)
        self.assertEqual(elapsed, 60)

    def test_missing_recovery_token_fails_closed(self):
        self.assertFalse(snapshot.wait_for_recovery(TARGET, repository="owner/repo", token=""))

    def test_fresh_old_snapshot_does_not_hide_failed_recovery(self):
        with patch.dict("os.environ", {"RECOVERY_ACTION": "dispatched", "RECOVERY_TARGET": "{}"}), \
             patch.object(snapshot, "wait_for_recovery", return_value=False), \
             patch.object(snapshot, "check_latest", return_value=0):
            self.assertEqual(snapshot.main(), 1)

    def test_verified_run_cannot_hide_invalid_final_snapshot(self):
        with patch.dict("os.environ", {"RECOVERY_ACTION": "deferred", "RECOVERY_TARGET": "{}"}), \
             patch.object(snapshot, "wait_for_recovery", return_value=True), \
             patch.object(snapshot, "check_latest", return_value=1):
            self.assertEqual(snapshot.main(), 1)

    def test_failed_production_cooldown_does_not_greenwash_fresh_xml(self):
        with patch.dict("os.environ", {"RECOVERY_ACTION": "cooldown", "FAILED_PRODUCTION_REFRESH": "true"}), \
             patch.object(snapshot, "check_latest", return_value=0):
            self.assertEqual(snapshot.main(), 1)

    def test_step_names_match_real_production_workflow(self):
        root = Path(__file__).resolve().parents[1]
        production = (root / ".github/workflows/daily-epg.yml").read_text()
        for step in snapshot.PRODUCTION_STEPS:
            self.assertIn("- name: " + step, production)
        watchdog = (root / ".github/workflows/source-watchdog.yml").read_text()
        self.assertIn("RECOVERY_TARGET:", watchdog)
        self.assertIn("timeout-minutes: 22", watchdog)

    def test_dispatch_returns_capture_time_to_wait_for_new_run(self):
        response = Mock(); response.status = 204
        context = Mock(); context.__enter__ = Mock(return_value=response); context.__exit__ = Mock(return_value=False)
        with patch.dict("os.environ", {"GITHUB_TOKEN": "mock", "GITHUB_REPOSITORY": "owner/repo"}), \
             patch.object(recovery, "load_freshness_state", return_value=({}, None)), \
             patch.object(recovery, "freshness_is_stale", return_value=True), \
             patch.object(recovery.ET, "parse"), \
             patch.object(recovery, "coverage_is_stale", return_value=False), \
             patch.object(recovery, "required_programme_coverage_gaps", return_value=[]), \
             patch.object(recovery, "request_json", return_value={"workflow_runs": []}), \
             patch.object(recovery, "urlopen", return_value=context):
            target = {}
            self.assertEqual(recovery.recover(NOW, await_target=target)[0], "dispatched")
            self.assertEqual(target, TARGET)

if __name__ == "__main__":
    unittest.main()
