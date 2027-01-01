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

    def test_required_retention_is_explicit_and_never_overrides_failed_gates(self):
        args = dict(REFRESH_WINDOW_ACTIVE="true", REFRESH_OUTCOME="success",
                    COVERAGE_OUTCOME="success", WORKER_OUTCOME="success",
                    GMA_PINOY_RETAINED="true", REQUIRED_SOURCES_RETAINED="true")
        result = self.run_outcome(**args)
        self.assertEqual(result["outcome"], "refresh_succeeded_with_retained_required_sources")
        self.assertTrue(result["required_sources_retained"])
        self.assertTrue(result["gma_pinoy_retained"])
        self.assertEqual(self.run_outcome(**{**args, "WORKER_OUTCOME": "failure"})["outcome"],
                         "worker_verification_failed")

    def test_failed_window_check_is_not_a_normal_skip(self):
        self.assertEqual(self.run_outcome(WINDOW_OUTCOME="failure")["outcome"],
                         "refresh_window_failed")

    def test_failed_install_is_not_a_successful_refresh(self):
        result = self.run_outcome(REFRESH_WINDOW_ACTIVE="true")
        self.assertEqual(result["outcome"], "refresh_failed")
        self.assertFalse(result["refresh_attempted"])


    def test_freshness_only_publication_is_not_xml_change(self):
        result = self.run_outcome(REFRESH_WINDOW_ACTIVE="true",
                                  REFRESH_OUTCOME="success", COVERAGE_OUTCOME="success",
                                  WORKER_OUTCOME="success", REFRESH_XML_CHANGED="false",
                                  SOURCE_FRESHNESS_CHANGED="true", GMA_PINOY_RETAINED="true")
        self.assertFalse(result["xml_changed"])
        self.assertTrue(result["source_freshness_changed"])
        self.assertTrue(result["gma_pinoy_retained"])

    def test_publication_flags_follow_actual_git_diff(self):
        workflow = (ROOT / ".github/workflows/daily-epg.yml").read_text()
        start = workflow.index('          # Track the two independently;')
        end = workflow.index('          if [ "$updater_status" -ne 0 ]; then', start)
        code = textwrap.dedent(workflow[start:end])
        for xml, freshness in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(xml=xml, freshness=freshness), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                remote = root / "remote.git"
                repo = root / "repo"
                repo.mkdir()
                def git(*args):
                    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
                git("init", "-q", "-b", "main")
                git("init", "-q", "--bare", str(remote))
                git("config", "user.name", "Regression test")
                git("config", "user.email", "test@example.invalid")
                git("remote", "add", "origin", str(remote))
                for name in ("pinas_epg001.xml", "source_freshness.json"):
                    (repo / name).write_text("original")
                git("add", ".")
                git("commit", "-qm", "baseline")
                git("push", "-q", "origin", "HEAD:main")
                if xml:
                    (repo / "pinas_epg001.xml").write_text("changed")
                if freshness:
                    (repo / "source_freshness.json").write_text("changed")
                out = root / "outputs"
                out.write_text("xml_changed=false\nsource_freshness_changed=false\n")
                subprocess.run(["bash", "-euo", "pipefail", "-c", code], cwd=repo,
                               env={**os.environ, "GITHUB_OUTPUT": str(out),
                                    "GITHUB_REF_NAME": "main"}, check=True, capture_output=True)
                outputs = dict(line.split("=", 1) for line in out.read_text().splitlines())
                self.assertEqual(outputs["xml_changed"], str(xml).lower())
                self.assertEqual(outputs["source_freshness_changed"], str(freshness).lower())


    def test_optional_gma_ledger_warning_does_not_fail_the_refresh(self):
        workflow = (ROOT / ".github/workflows/daily-epg.yml").read_text()
        start = workflow.index("          # The committed freshness record is authoritative")
        end = workflow.index("      - name: Enforce final future coverage", start)
        code = textwrap.dedent(workflow[start:end])
        for status, expected in (("optional_source_unavailable", "true"), ("", "false")):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "diagnostics").mkdir()
                (root / "diagnostics/updater.log").write_text("No legacy retention marker")
                (root / "source_freshness.json").write_text(json.dumps({"channels": {
                    "gmapinoytv_asia": {"last_refresh_status": status}}}))
                out = root / "outputs"
                out.write_text("gma_pinoy_retained=false\n")
                subprocess.run(["bash", "-euo", "pipefail", "-c", code], cwd=root,
                               env={**os.environ, "GITHUB_OUTPUT": str(out),
                                    "PYTHONPATH": str(ROOT)}, check=True, capture_output=True)
                outputs = dict(line.split("=", 1) for line in out.read_text().splitlines())
                self.assertEqual(outputs["gma_pinoy_retained"], expected)


    def test_independent_main_ci_covers_xml_and_freshness_only_changes(self):
        workflow = (ROOT / ".github/workflows/epg-tests.yml").read_text()
        push = workflow.split("  push:", 1)[1].split("  pull_request:", 1)[0]
        self.assertIn('- "pinas_epg001.xml"', push)
        self.assertIn('- "source_freshness.json"', push)
        self.assertIn("load_freshness_state", workflow)

if __name__ == "__main__":
    unittest.main()
