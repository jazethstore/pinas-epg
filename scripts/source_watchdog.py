#!/usr/bin/env python3
"""Check both XML programme horizon and authoritative source-fetch freshness."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
import xml.etree.ElementTree as ET
try:
    from source_schedule_policy import has_recent_verified_gma_gtv_off_air
except ImportError:
    from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air

try:
    from deps import DEFAULT_REGISTRY, source_identity_matches
    from validate_epg import validate_structure
    from source_coverage import has_current_programme, latest_verified_stop, gma_pinoy_retention_allowed, GMA_PINOY_RETAINED_STATUS
    from validate_production_coverage import validate as validate_production_coverage
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY, source_identity_matches
    from scripts.validate_epg import validate_structure
    from scripts.source_coverage import has_current_programme, latest_verified_stop, gma_pinoy_retention_allowed, GMA_PINOY_RETAINED_STATUS
    from scripts.validate_production_coverage import validate as validate_production_coverage

try:
    from freshness_state import MAX_SOURCE_AGE, MAX_SOURCE_AGE_MINUTES, latest_source_check, parse_aware_timestamp
except ImportError:
    from scripts.freshness_state import MAX_SOURCE_AGE, MAX_SOURCE_AGE_MINUTES, latest_source_check, parse_aware_timestamp

ROOT = Path(__file__).resolve().parents[1]
XML_PATH = ROOT / "pinas_epg001.xml"
FRESHNESS_PATH = ROOT / "source_freshness.json"
MAX_FRESHNESS_AGE_MINUTES = MAX_SOURCE_AGE_MINUTES


def parse_xmltv(value):
    value = (value or "").strip()
    if len(value) != 20 or value[14] != " ":
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S %z").astimezone(timezone.utc)
    except ValueError:
        return None


def parse_timestamp(value):
    return parse_aware_timestamp(value)


def build_report(root, freshness_state, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    channels_state = freshness_state.get("channels", {}) if isinstance(freshness_state, dict) else {}
    lines = [
        "EPG CHANNEL COVERAGE AND SOURCE FRESHNESS WATCHDOG",
        f"Maximum allowed age since successful authoritative fetch: {MAX_FRESHNESS_AGE_MINUTES} minutes.",
        "A future XML schedule does not count as proof that its source is still updating.",
    ]
    failed = False
    for channel_id, owner in DEFAULT_REGISTRY.items():
        channel_failed = False
        rows = root.findall(f"programme[@channel='{channel_id}']")
        record = channels_state.get(channel_id, {}) if isinstance(channels_state, dict) else {}
        if not isinstance(record, dict):
            record = {}
        verified_off_air = has_recent_verified_gma_gtv_off_air(channel_id, record, now)
        latest = latest_verified_stop(rows)
        if verified_off_air:
            horizon_status, horizon = "VERIFIED DAILY OFF-AIR", "not scheduled before 05:30 Manila"
        elif latest is None:
            horizon_status, horizon = "NO VALID PROGRAMME DATA", "none"
            channel_failed = True
        else:
            remaining = (latest - now).total_seconds()
            horizon_status = "EXPIRED" if remaining <= 0 else "FUTURE COVERAGE"
            horizon = f"{max(0, remaining) / 3600:.2f}h"
            channel_failed = remaining <= 0
            if channel_id == "gmapinoytv_asia" and remaining > 0 and not has_current_programme(rows, now):
                horizon_status = "CURRENT PROGRAMME GAP"
                channel_failed = True

        fetched = parse_timestamp(record.get("last_successful_fetch_utc"))
        checked = latest_source_check(channel_id, record, now)
        if checked is None:
            # Unknown metadata must fail closed, including newly added channels.
            freshness_status, age_text = "NEVER VERIFIED", "unknown"
            channel_failed = True
        else:
            age = now - checked
            age_hours = age.total_seconds() / 3600
            if age < timedelta(0):
                freshness_status, age_text = "INVALID FUTURE TIMESTAMP", f"{age_hours:.2f}h"
                channel_failed = True
            elif verified_off_air:
                if age > MAX_SOURCE_AGE:
                    freshness_status, age_text = "STALE OFF-AIR SOURCE", f"{age.total_seconds()/60:.2f}min since verification"
                    channel_failed = True
                else:
                    freshness_status, age_text = "VERIFIED OFF-AIR", f"{age.total_seconds()/60:.2f}min since authoritative source verification"
            elif (channel_id == "gmapinoytv_asia"
                  and record.get("last_refresh_status") == GMA_PINOY_RETAINED_STATUS
                  and gma_pinoy_retention_allowed(rows, record, now)):
                freshness_status, age_text = "RETAINED VERIFIED COVERAGE (not refreshed)", f"{age_hours:.2f}h since last success"
            elif record.get("last_refresh_status") == GMA_PINOY_RETAINED_STATUS and channel_id == "gmapinoytv_asia":
                freshness_status, age_text = "RETAINED COVERAGE GRACE EXPIRED", f"{age_hours:.2f}h"
                channel_failed = True
            elif age > MAX_SOURCE_AGE:
                freshness_status, age_text = "STALE SOURCE", f"{age_hours:.2f}h"
                channel_failed = True
            elif owner.required and record.get("last_refresh_status") == "incomplete":
                freshness_status, age_text = "RETAINED SOURCE (last attempt incomplete)", f"{max(0, age_hours):.2f}h since last success"
            else:
                freshness_status, age_text = "FRESH SOURCE", f"{max(0, age_hours):.2f}h old"

        if isinstance(record, dict) and record:
            if not source_identity_matches(channel_id, owner, record):
                freshness_status = "SOURCE IDENTITY MISMATCH"
                channel_failed = True

        if not owner.required and record.get("last_refresh_status") == "optional_source_unavailable":
            freshness_status = "OPTIONAL SOURCE UNAVAILABLE (last successful fetch unchanged)"
            channel_failed = True
        if channel_failed:
            if owner.required:
                failed = True
            else:
                freshness_status = "OPTIONAL WARNING: " + freshness_status
        lines.append(
            f"{freshness_status} [{channel_id}]: last_success={fetched.isoformat() if fetched else 'none'}; "
            f"age={age_text}; {horizon_status.lower()} horizon={horizon}; rows={len(rows)}; "
            f"source={record.get('source_kind', owner.kind) if isinstance(record, dict) else owner.kind}/"
            f"{record.get('source_id', owner.source_id) if isinstance(record, dict) else owner.source_id}; latest_stop={latest.isoformat() if latest else 'none'}."
        )
    return "\n".join(lines), failed


def main():
    root = ET.parse(XML_PATH).getroot()
    try:
        from freshness_state import load_freshness_state
    except ImportError:
        from scripts.freshness_state import load_freshness_state
    freshness_state, freshness_warning = load_freshness_state(FRESHNESS_PATH)
    if freshness_warning:
        print("WARNING: freshness metadata is incomplete; treating unknown records as stale: " + freshness_warning)

    # Always capture the per-channel report before running the hard gates.
    # A coverage or structure exception is still fatal, but no longer hides
    # the freshness and horizon evidence needed to diagnose the failure.
    now = datetime.now(timezone.utc)
    report, failed = build_report(root, freshness_state, now=now)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write(report + "\n")

    # The independent watchdog must still enforce both production gates.
    validate_structure(root)
    validate_production_coverage(root, now=now, freshness_state=freshness_state)
    if failed:
        raise SystemExit("One or more channels have stale/unverified source fetches or no future programme coverage.")


if __name__ == "__main__":
    main()
