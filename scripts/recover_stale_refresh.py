#!/usr/bin/env python3
"""Recover a missed scheduled EPG refresh without weakening production gates."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo
import json
import os
import sys

ROOT = Path(__file__).resolve().parents[1]
FRESHNESS_PATH = ROOT / "source_freshness.json"
LA = ZoneInfo("America/Los_Angeles")
STALE_AFTER = timedelta(minutes=45)
RECENT_RUN_WINDOW = timedelta(minutes=45)
REFRESH_WORKFLOW = "daily-epg.yml"
API = "https://api.github.com"


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def freshness_is_stale(state, now):
    updated = parse_time(state.get("updated_at_utc")) if isinstance(state, dict) else None
    if updated is None:
        return True
    age = now.astimezone(timezone.utc) - updated
    return age < timedelta(0) or age > STALE_AFTER


def next_refresh_is_imminent(local_now, grace_minutes=5):
    minute_of_hour = local_now.minute
    next_minute = 7 if minute_of_hour < 7 else 37 if minute_of_hour < 37 else 67
    minutes = next_minute - minute_of_hour - local_now.second / 60
    return 0 <= minutes <= grace_minutes


def request_json(url, token):
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "pinas-epg-stale-refresh-recovery",
    })
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def recover(now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    local_now = now.astimezone(LA)
    if not (9 <= local_now.hour < 21):
        return "outside_window", "Automatic refresh is outside the existing 09:00-21:00 LA window."

    try:
        with FRESHNESS_PATH.open("r", encoding="utf-8") as stream:
            state = json.load(stream)
    except (OSError, json.JSONDecodeError) as exc:
        return "error", f"Cannot safely inspect source freshness: {exc}"

    if not freshness_is_stale(state, now):
        return "not_needed", "Source freshness metadata is within the 45-minute recovery threshold."

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repository:
        return "error", "Missing GitHub token or repository identity; cannot dispatch a recovery refresh."

    try:
        runs_url = f"{API}/repos/{repository}/actions/workflows/{REFRESH_WORKFLOW}/runs?branch=main&per_page=10"
        runs = request_json(runs_url, token).get("workflow_runs", [])
        recent = []
        for run in runs:
            created = parse_time(run.get("created_at"))
            if created and timedelta(0) <= now - created <= RECENT_RUN_WINDOW:
                recent.append(run)
        if recent:
            latest = max(recent, key=lambda run: run.get("created_at", ""))
            return "deferred", (
                "A production refresh was already created within the last 45 minutes "
                f"(run {latest.get('run_number')}, status={latest.get('status')}, "
                f"conclusion={latest.get('conclusion')}); waiting for its workflow_run watchdog."
            )

        if next_refresh_is_imminent(local_now):
            return "deferred", (
                "The next normal 30-minute production trigger is due within five minutes; "
                "avoiding a duplicate dispatch and waiting for that scheduled run."
            )

        dispatch_url = f"{API}/repos/{repository}/actions/workflows/{REFRESH_WORKFLOW}/dispatches"
        request = Request(
            dispatch_url,
            data=json.dumps({"ref": "main"}).encode("utf-8"),
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "pinas-epg-stale-refresh-recovery",
            },
            method="POST",
        )
        with urlopen(request, timeout=20) as response:
            if response.status not in (201, 204):
                raise RuntimeError(f"GitHub dispatch returned HTTP {response.status}")
        return "dispatched", (
            "Source freshness exceeded 45 minutes and no recent production run existed; "
            "dispatched a recovery refresh. Coverage validation is deferred to its workflow_run watchdog."
        )
    except (HTTPError, URLError, OSError, RuntimeError, ValueError) as exc:
        return "error", f"Could not safely dispatch recovery refresh: {exc}"


def main():
    action, message = recover()
    print(f"RECOVERY_ACTION={action}")
    print(message)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("## Scheduled refresh recovery\n\n")
            stream.write(f"- **Action:** `{action}`\n")
            stream.write(f"- {message}\n")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"action={action}\n")
    if action == "error":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
