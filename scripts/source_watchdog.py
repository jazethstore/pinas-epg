#!/usr/bin/env python3
"""Check both XML programme horizon and authoritative source-fetch freshness."""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import xml.etree.ElementTree as ET
try:
    from source_schedule_policy import has_recent_verified_gma_gtv_off_air
except ImportError:
    from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air

try:
    from deps import DEFAULT_REGISTRY
    from validate_epg import validate_structure
    from validate_production_coverage import validate as validate_production_coverage
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY
    from scripts.validate_epg import validate_structure
    from scripts.validate_production_coverage import validate as validate_production_coverage

ROOT = Path(__file__).resolve().parents[1]
XML_PATH = ROOT / "pinas_epg001.xml"
FRESHNESS_PATH = ROOT / "source_freshness.json"
MAX_FRESHNESS_AGE_MINUTES = 35


def parse_xmltv(value):
    value = (value or "").strip()
    if len(value) != 20 or value[14] != " ":
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S %z").astimezone(timezone.utc)
    except ValueError:
        return None


def parse_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return None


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
        rows = root.findall(f"programme[@channel='{channel_id}']")
        record = channels_state.get(channel_id, {}) if isinstance(channels_state, dict) else {}
        verified_off_air = has_recent_verified_gma_gtv_off_air(channel_id, record, now)
        stops = [stop for row in rows if (stop := parse_xmltv(row.get("stop"))) is not None]
        latest = max(stops) if stops else None
        if verified_off_air:
            horizon_status, horizon = "VERIFIED DAILY OFF-AIR", "not scheduled before 05:30 Manila"
        elif latest is None:
            horizon_status, horizon = "NO VALID PROGRAMME DATA", "none"
            failed = True
        else:
            remaining = (latest - now).total_seconds()
            horizon_status = "EXPIRED" if remaining <= 0 else "FUTURE COVERAGE"
            horizon = f"{max(0, remaining) / 3600:.2f}h"
            failed = failed or remaining <= 0

        fetched = parse_timestamp(record.get("last_successful_fetch_utc")) if isinstance(record, dict) else None
        if verified_off_air:
            freshness_status, age_text = "VERIFIED OFF-AIR", "explicit ClickTheCity No schedule response within 3h"
        elif fetched is None:
            bootstrap_started = parse_timestamp(freshness_state.get("bootstrap_started_at_utc")) if isinstance(freshness_state, dict) else None
            bootstrap_age = (now - bootstrap_started).total_seconds() / 3600 if bootstrap_started else None
            if not record and bootstrap_age is not None and 0 <= bootstrap_age <= MAX_FRESHNESS_AGE_HOURS:
                freshness_status, age_text = "BOOTSTRAP PENDING", f"{bootstrap_age:.2f}h since monitoring enabled"
            else:
                freshness_status, age_text = "NEVER VERIFIED", "unknown"
                failed = True
        else:
            age_hours = (now - fetched).total_seconds() / 3600
            if age_hours < -0.05:
                freshness_status, age_text = "INVALID FUTURE TIMESTAMP", f"{age_hours:.2f}h"
                failed = True
            elif age_hours * 60 > MAX_FRESHNESS_AGE_MINUTES:
                freshness_status, age_text = "STALE SOURCE", f"{age_hours:.2f}h"
                failed = True
            else:
                freshness_status, age_text = "FRESH SOURCE", f"{max(0, age_hours):.2f}h old"

        if isinstance(record, dict) and record:
            if record.get("source_kind") != owner.kind or str(record.get("source_id")) != str(owner.source_id):
                freshness_status = "SOURCE IDENTITY MISMATCH"
                failed = True

        lines.append(
            f"{freshness_status} [{channel_id}]: last_success={fetched.isoformat() if fetched else 'none'}; "
            f"age={age_text}; {horizon_status.lower()} horizon={horizon}; rows={len(rows)}; "
            f"source={owner.kind}/{owner.source_id}; latest_stop={latest.isoformat() if latest else 'none'}."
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

    # The independent watchdog must enforce the same hard production gates as
    # the publisher, not merely check that each channel has some future row.
    now = datetime.now(timezone.utc)
    validate_structure(root)
    validate_production_coverage(root, now=now, freshness_state=freshness_state)

    report, failed = build_report(root, freshness_state, now=now)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write(report + "\n")
    if failed:
        raise SystemExit("One or more channels have stale/unverified source fetches or no future programme coverage.")


if __name__ == "__main__":
    main()
