"""Exercise the actual embedded run-outcome writer without GitHub or network."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]

class WorkflowOutcomeTests(unittest.TestCase):
    def run_outcome(self, **updates):
        workflow = (ROOT / ".github/workflows/daily-epg.yml").read_text()
        step = workflow.split("      - name: Write durable EPG run outcome", 1)[1]
        code = textwrap.dedent(step.split("python - <<'PY'\n", 1)[1].split("\n          PY", 1)[0])
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "EVENT_NAME": "schedule", "RECOVERY_DISPATCH": "false",
                   "WINDOW_OUTCOME": "success", "REFRESH_WINDOW_ACTIVE": "false",
                   "REFRESH_OUTCOME": "skipped", "COVERAGE_OUTCOME": "skipped",
                   "WORKER_OUTCOME": "skipped", "REFRESH_XML_CHANGED": "false",
                   "RUN_ID": "1", "RUN_ATTEMPT": "1", "HEAD_SHA": "test",
                   "SOURCE_REVISION": "test", "REF_NAME": "main", "IS_MAIN": "true",
                   "GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary.md"), **updates}
            subprocess.run([sys.executable, "-c", code], cwd=tmp, env=env,
                           check=True, capture_output=True, text=True)
            return json.loads((Path(tmp) / "diagnostics/run_outcome.json").read_text())

    def test_overnight_schedule_skips(self):
        result = self.run_outcome()
        self.assertEqual(result["outcome"], "skipped_outside_window")
        self.assertFalse(result["refresh_attempted"])

    def test_delayed_watchdog_dispatch_respects_overnight_window(self):
        result = self.run_outcome(EVENT_NAME="workflow_dispatch", RECOVERY_DISPATCH="true")
        self.assertEqual(result["outcome"], "skipped_outside_window")
        self.assertFalse(result["refresh_attempted"])

    def test_manual_refresh_remains_available_outside_window(self):
        result = self.run_outcome(EVENT_NAME="workflow_dispatch",
                                  REFRESH_OUTCOME="success", COVERAGE_OUTCOME="success",
                                  WORKER_OUTCOME="success")
        self.assertEqual(result["outcome"], "refresh_succeeded")
        self.assertTrue(result["refresh_attempted"])

    def test_retained_gma_is_explicit_and_never_overrides_failed_gates(self):
        args = dict(REFRESH_WINDOW_ACTIVE="true", REFRESH_OUTCOME="success",
                    COVERAGE_OUTCOME="success", WORKER_OUTCOME="success",
                    GMA_PINOY_RETAINED="true")
        self.assertEqual(self.run_outcome(**args)["outcome"], "refresh_succeeded_with_retained_gma_pinoy")
        for gate, expected in (("REFRESH_OUTCOME", "refresh_failed"),
                               ("COVERAGE_OUTCOME", "coverage_failed"),
                               ("WORKER_OUTCOME", "worker_verification_failed")):
            self.assertEqual(self.run_outcome(**{**args, gate: "failure"})["outcome"], expected)

    def test_failed_window_check_is_not_a_normal_skip(self):
        self.assertEqual(self.run_outcome(WINDOW_OUTCOME="failure")["outcome"],
                         "refresh_window_failed")

    def test_failed_install_is_not_a_successful_refresh(self):
        result = self.run_outcome(REFRESH_WINDOW_ACTIVE="true")
        self.assertEqual(result["outcome"], "refresh_failed")
        self.assertFalse(result["refresh_attempted"])

if __name__ == "__main__":
    unittest.main()
