"""Watch the currently published XML and freshness together, even during a refresh.

The watchdog may have checked out main just before a production run published.
A bounded recheck prevents that stale snapshot from generating a false alert.
No age/coverage threshold changes; only a fully passing fresh snapshot succeeds.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import sleep

ROOT = Path(__file__).resolve().parents[1]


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


if __name__ == "__main__":
    raise SystemExit(check_latest())
