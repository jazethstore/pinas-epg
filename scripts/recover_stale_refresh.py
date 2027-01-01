#!/usr/bin/env python3
"""Recover a missed scheduled EPG refresh without weakening production gates."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo
from time import sleep
import json
import xml.etree.ElementTree as ET

try:
    from schedule_window import is_active_refresh_window
except ImportError:
    from scripts.schedule_window import is_active_refresh_window
import os

try:
    from deps import DEFAULT_REGISTRY, source_identity_matches
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY, source_identity_matches

try:
    from source_schedule_policy import has_recent_verified_gma_gtv_off_air
    from source_coverage import has_current_programme, latest_verified_stop
    from validate_production_coverage import validate as validate_production_coverage
except ImportError:
    from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air
    from scripts.source_coverage import has_current_programme, latest_verified_stop
    from scripts.validate_production_coverage import validate as validate_production_coverage

ROOT = Path(__file__).resolve().parents[1]
FRESHNESS_PATH = ROOT / "source_freshness.json"
XML_PATH = ROOT / "pinas_epg001.xml"
LA = ZoneInfo("America/Los_Angeles")
STALE_AFTER = timedelta(minutes=35)
RECENT_RUN_WINDOW = timedelta(minutes=45)
RECOVERY_COOLDOWN = timedelta(minutes=15)
REFRESH_WORKFLOW = "daily-epg.yml"
REFRESH_CRON_MINUTES = (4, 34)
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


def freshness_is_stale(state, now, registry=DEFAULT_REGISTRY):
    """Check each required source independently; the aggregate timestamp is diagnostic only."""
    if not isinstance(state, dict) or not isinstance(state.get("channels"), dict):
        return True

    channels = state["channels"]
    now_utc = now.astimezone(timezone.utc)
    for channel_id, owner in registry.items():
        if not owner.required or not owner.enabled:
            continue
        record = channels.get(channel_id)
        if not isinstance(record, dict):
            return True
        if not source_identity_matches(channel_id, owner, record):
            return True

        checked_at = parse_time(record.get("last_successful_fetch_utc"))
        # Count an off-air observation only when the shared policy confirms
        # the Manila blackout window, recency, and registered source identity.
        if has_recent_verified_gma_gtv_off_air(channel_id, record, now_utc):
            off_air_at = parse_time(record.get("last_verified_off_air_utc"))
            if off_air_at is not None and (checked_at is None or off_air_at > checked_at):
                checked_at = off_air_at

        if checked_at is None:
            return True
        age = now_utc - checked_at
        if age < timedelta(0) or age > STALE_AFTER:
            return True
    return False


def coverage_is_stale(root, state, now):
    """Return True when the published XML fails the mandatory 3-hour CTC gate."""
    try:
        validate_production_coverage(root, now=now, freshness_state=state)
    except (RuntimeError, SystemExit, ValueError):
        return True
    return False


def required_programme_coverage_gaps(root, state, now, registry=DEFAULT_REGISTRY):
    """Match watchdog horizon checks, including current coverage for GMA Pinoy."""
    channels = state.get("channels", {}) if isinstance(state, dict) else {}
    if not isinstance(channels, dict):
        channels = {}
    gaps = []
    for channel_id, owner in registry.items():
        if not owner.required or not owner.enabled:
            continue
        if has_recent_verified_gma_gtv_off_air(channel_id, channels.get(channel_id), now):
            continue
        rows = root.findall(f"programme[@channel='{channel_id}']")
        latest = latest_verified_stop(rows)
        if latest is None or latest <= now or (
            channel_id == "gmapinoytv_asia" and not has_current_programme(rows, now)
        ):
            gaps.append(channel_id)
    return gaps


def next_refresh_is_imminent(local_now, grace_minutes=5):
    # Match the actual staggered production cron and respect its closing boundary.
    hour = local_now.replace(minute=0, second=0, microsecond=0)
    next_tick = next(
        tick for tick in (
            *(hour + timedelta(minutes=m) for m in REFRESH_CRON_MINUTES),
            hour + timedelta(hours=1, minutes=REFRESH_CRON_MINUTES[0]),
        ) if tick > local_now
    )
    return is_active_refresh_window(next_tick) and next_tick - local_now <= timedelta(minutes=grace_minutes)


def find_active_recent_refresh(runs, now):
    """Return the newest recent run that is still capable of completing.

    Completed failures/cancellations must never suppress recovery dispatch.
    A completed success is not treated as active either: if freshness remains
    stale, the next recovery check must be allowed to repair it.
    """
    active_statuses = {"queued", "in_progress", "requested", "waiting", "pending"}
    recent_active = []
    for run in runs:
        created = parse_time(run.get("created_at"))
        status = str(run.get("status") or "").casefold()
        if (
            created is not None
            and timedelta(0) <= now - created <= RECENT_RUN_WINDOW
            and status in active_statuses
        ):
            recent_active.append(run)
    return max(recent_active, key=lambda run: run.get("created_at", "")) if recent_active else None


def find_recent_failed_dispatch(runs, now):
    """Avoid a failed watchdog-triggered dispatch immediately triggering another."""
    for run in runs:
        if run.get("event") != "workflow_dispatch" or run.get("status") != "completed":
            continue
        if run.get("conclusion") not in {"failure", "cancelled", "timed_out"}:
            continue
        completed = parse_time(run.get("updated_at")) or parse_time(run.get("created_at"))
        if completed is not None and timedelta(0) <= now - completed < RECOVERY_COOLDOWN:
            return run
    return None


def request_json(url, token, pause=sleep):
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "pinas-epg-stale-refresh-recovery",
    })
    # Retrying a read is safe; never blindly repeat an ambiguous dispatch POST.
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError, OSError):
            if attempt == 2:
                raise
        pause(3 * (attempt + 1))


def load_freshness_state(path=FRESHNESS_PATH):
    """Load freshness metadata; missing/corrupt files become unknown/stale state."""
    try:
        from freshness_state import load_freshness_state as load
    except ImportError:
        from scripts.freshness_state import load_freshness_state as load
    return load(path)


def recover(now=None, failed_refresh=False, await_target=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    local_now = now.astimezone(LA)
    if not is_active_refresh_window(local_now):
        return "outside_window", "Automatic refresh is outside the configured 08:30-21:00 LA window."

    freshness_state_error = None
    state, freshness_state_error = load_freshness_state()
    source_stale = freshness_is_stale(state, now)
    try:
        xml_root = ET.parse(XML_PATH).getroot()
        ctc_coverage_stale = coverage_is_stale(xml_root, state, now)
        channel_gaps = required_programme_coverage_gaps(xml_root, state, now)
        guide_coverage_stale = ctc_coverage_stale or bool(channel_gaps)
    except (OSError, ET.ParseError) as exc:
        guide_coverage_stale = True
        coverage_error = f"Published XML could not be checked ({exc})"
    else:
        coverage_reasons = []
        if ctc_coverage_stale:
            coverage_reasons.append("the published XML fails the mandatory three-hour ClickTheCity coverage gate")
        if channel_gaps:
            coverage_reasons.append("required channels have missing/expired programme coverage: " + ", ".join(channel_gaps))
        coverage_error = " and ".join(coverage_reasons)

    if not source_stale and not guide_coverage_stale and not failed_refresh:
        return "not_needed", "Every required source is fresh and the published guide passes required channel horizon and mandatory three-hour ClickTheCity coverage checks."

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repository:
        return "error", "Missing GitHub token or repository identity; cannot dispatch a recovery refresh."

    try:
        runs_url = f"{API}/repos/{repository}/actions/workflows/{REFRESH_WORKFLOW}/runs?branch=main&per_page=10"
        payload = request_json(runs_url, token)
        if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list) or any(not isinstance(run, dict) for run in payload["workflow_runs"]):
            raise RuntimeError("GitHub returned an invalid workflow-run list")
        runs = payload["workflow_runs"]
        latest = find_active_recent_refresh(runs, now)
        if latest is not None:
            if await_target is not None:
                await_target.update(run_id=latest.get("id"), after=latest["created_at"])
            return "deferred", (
                "A production refresh is still active within the last 45 minutes "
                f"(run {latest.get('run_number')}, status={latest.get('status')}); "
                "avoiding a duplicate dispatch while it finishes."
            )

        if find_recent_failed_dispatch(runs, now) is not None:
            return "cooldown", (
                "A dispatched refresh recently failed; waiting at least 15 minutes "
                "before dispatching another. Source freshness remains unverified."
            )

        if not (failed_refresh or guide_coverage_stale) and next_refresh_is_imminent(local_now):
            if await_target is not None:
                await_target.update(after=now.replace(microsecond=0).isoformat())
            return "deferred", (
                "The next normal 30-minute production trigger is due within five minutes; "
                "avoiding a duplicate dispatch and waiting for that scheduled run."
            )

        dispatch_url = f"{API}/repos/{repository}/actions/workflows/{REFRESH_WORKFLOW}/dispatches"
        request = Request(
            dispatch_url,
            data=json.dumps({"ref": "main", "inputs": {"recovery": "true"}}).encode("utf-8"),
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
        if await_target is not None:
            await_target.update(after=now.replace(microsecond=0).isoformat(), event="workflow_dispatch")
        reasons = []
        if failed_refresh:
            reasons.append("the preceding production workflow failed, even if the published source timestamps and coverage are fresh")
        if freshness_state_error:
            reasons.append(f"source freshness metadata is unavailable or corrupt ({freshness_state_error})")
        elif source_stale:
            reasons.append(
                "at least one required authoritative source check is missing, invalid, or older than 35 minutes"
            )
        if guide_coverage_stale:
            reasons.append(coverage_error)
        return "dispatched", (
            "Recovery refresh dispatched because " + " and ".join(reasons) +
            ". The normal production coverage and Worker verification gates remain mandatory."
        )
    except (HTTPError, URLError, OSError, RuntimeError, ValueError) as exc:
        return "error", f"Could not safely dispatch recovery refresh: {exc}"


def main():
    target = {}
    action, message = recover(failed_refresh=os.environ.get("FAILED_PRODUCTION_REFRESH", "").lower() == "true", await_target=target)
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
            stream.write(f"target={json.dumps(target, separators=(',', ':'))}\n")
    if action == "error":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
