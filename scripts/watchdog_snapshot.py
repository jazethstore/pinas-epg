"""Watch the currently published XML and freshness together, even during a refresh.

The watchdog may have checked out main just before a production run published.
A bounded recheck prevents that stale snapshot from generating a false alert.
No age/coverage threshold changes; only a fully passing fresh snapshot succeeds.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from urllib.error import URLError

try:
    from recover_stale_refresh import API, REFRESH_WORKFLOW, parse_time, request_json
except ImportError:
    from scripts.recover_stale_refresh import API, REFRESH_WORKFLOW, parse_time, request_json

ROOT = Path(__file__).resolve().parents[1]
# A green GitHub run can still be an overnight skip. Only a run that actually
# completed the refresh, coverage and public Worker verification can recover us.
PRODUCTION_STEPS = {
    "Test, refresh and publish successful channel updates",
    "Enforce final future coverage for continuous ClickTheCity channels",
    "Verify Cloudflare EPG feed exactly matches published GMA, GTV, Kapatid TV5, Cinema One and TFC XML",
}


def recovery_run(target, runs):
    """Match the active run or a newly created run, never an old green run."""
    run_id = target.get("run_id")
    after = parse_time(target.get("after"))
    if run_id is not None:
        return next((run for run in runs if run.get("id") == run_id), None)
    if after is None:
        raise ValueError("Recovery target lacks a valid start time")
    candidates = []
    for run in runs:
        created = parse_time(run.get("created_at"))
        if created is not None and created >= after and (
            not target.get("event") or run.get("event") == target["event"]
        ):
            candidates.append((created, run))
    return min(candidates, key=lambda match: match[0])[1] if candidates else None


def wait_for_recovery(target, *, repository, token, read=request_json,
                      clock=monotonic, pause=sleep, limit=12*60):
    """Wait for a specific recovery's real production gate, with a firm deadline.

    Dispatch acceptance is not successful publication. An old passing XML or
    skipped production run cannot substitute for the recovery being evaluated.
    """
    if not repository or not token or not isinstance(target, dict) or not target:
        print("Recovery cannot be verified: missing repository, token or target.", flush=True)
        return False
    endpoint = f"{API}/repos/{repository}/actions"
    deadline = clock() + limit
    run_id = target.get("run_id")
    while True:
        try:
            if run_id is None:
                payload = read(f"{endpoint}/workflows/{REFRESH_WORKFLOW}/runs?branch=main&per_page=20", token)
                run = recovery_run(target, payload["workflow_runs"])
            else:
                run = read(f"{endpoint}/runs/{run_id}", token)
            if run is not None:
                run_id = run["id"]
                if run.get("status") == "completed":
                    if run.get("conclusion") != "success":
                        print(f"Recovery run {run_id} finished with {run.get('conclusion')}; not recovered.", flush=True)
                        return False
                    jobs = read(f"{endpoint}/runs/{run_id}/jobs?per_page=100", token)
                    passed = {step.get("name") for job in jobs["jobs"] if job.get("conclusion") == "success"
                              for step in (job.get("steps") or []) if step.get("conclusion") == "success"}
                    if PRODUCTION_STEPS <= passed:
                        print(f"Recovery run {run_id} completed refresh, coverage and public Worker verification.", flush=True)
                        return True
                    print(f"Recovery run {run_id} did not complete all required production steps; not recovered.", flush=True)
                    return False
            print(f"Waiting for actual recovery publication (run={run_id}, status={run.get('status') if run else 'not queued yet'}).", flush=True)
        except (OSError, URLError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            print(f"Recovery verification read failed; will retry within deadline: {exc}", flush=True)
        remaining = deadline - clock()
        if remaining <= 0:
            print("Recovery did not complete all production gates before the verification deadline.", flush=True)
            return False
        pause(min(30, remaining))



def check_latest(*, git=None, run_check=None, pause=sleep, attempts=3):
    if git is None:
        def git(args):
            subprocess.run(["git", *args], cwd=ROOT, check=True, timeout=45)
    if run_check is None:
        def run_check(summary):
            env = {**os.environ, "GITHUB_STEP_SUMMARY": str(summary)}
            return subprocess.run(
                [sys.executable, "scripts/source_watchdog.py"], cwd=ROOT, env=env,
                timeout=60, check=False,
            ).returncode

    # Fetch and check out just the two published data files at one revision,
    # not new executable code. Never use the old checkout if Git transport fails.
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "watchdog-report.md"
        for attempt in range(1, attempts + 1):
            report.write_text("", encoding="utf-8")
            try:
                git(["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30",
                     "fetch", "--no-tags", "origin", "refs/heads/main"])
                git(["checkout", "FETCH_HEAD", "--", "pinas_epg001.xml", "source_freshness.json"])
                status = run_check(report)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"Watchdog published snapshot check {attempt}/{attempts} failed: {exc}", flush=True)
                status = 1
            if status == 0:
                break
            if attempt < attempts:
                print(f"Watchdog snapshot {attempt}/{attempts} did not pass; rechecking published main in 30 seconds.", flush=True)
                pause(30)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write(report.read_text(encoding="utf-8"))
                stream.write(f"\nWatchdog published snapshot verification: {'passed' if status == 0 else 'failed'} after {attempt} attempt(s).\n")
        return status


def main():
    action = os.environ.get("RECOVERY_ACTION", "")
    prior_failed = os.environ.get("FAILED_PRODUCTION_REFRESH", "").lower() == "true"
    recovered = True
    if action in {"dispatched", "deferred"}:
        try:
            target = json.loads(os.environ.get("RECOVERY_TARGET", "{}"))
        except ValueError:
            target = {}
        recovered = wait_for_recovery(target, repository=os.environ.get("GITHUB_REPOSITORY", ""),
                                      token=os.environ.get("GITHUB_TOKEN", ""))
    elif action == "error" or (prior_failed and action not in {"outside_window"}):
        recovered = False
    # Always report the latest atomic snapshot, even after unsuccessful recovery.
    status = check_latest()
    if not recovered:
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write("\nRecovery verification failed: no confirmed successful production refresh.\n")
    return 0 if recovered and status == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
