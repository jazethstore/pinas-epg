#!/usr/bin/env python3
"""Final future-coverage gate for continuously scheduled ClickTheCity channels."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
import json

try:
    from deps import DEFAULT_REGISTRY
    from update_epg import is_explicit_gap_marker, require_future_coverage, parse_dt
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY
    from scripts.update_epg import is_explicit_gap_marker, require_future_coverage, parse_dt
try:
    from source_schedule_policy import has_recent_verified_gma_gtv_off_air
except ImportError:
    from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air

XML_PATH = Path(__file__).resolve().parents[1] / "pinas_epg001.xml"
# Eight active ClickTheCity owners. Other source families retain their own
# source-specific validation and are deliberately not assigned this generic gate.
POLICY = {
    "pbo": {"allow_pbo_daily_signon": True},
    "kapamilya_channel": {"allow_kapamilya_daily_signon": True},
    "solar_flix": {},
    "viva_cinema": {},
    "gma": {"allow_gma_daily_signon": True},
    "gtv": {
        "allow_gma_daily_signon": True,
        "allow_gtv_0600_daily_signon": True,
    },
    "tv5": {"allow_tv5_daily_signon": True},
    "jeepney_tv": {},
}


def validate(root, now=None, freshness_state=None):
    now = now or datetime.now(timezone.utc)
    # Treat malformed but valid JSON state as missing state. Recovery must fail
    # closed on coverage, not crash before it can request a safe refresh.
    if not isinstance(freshness_state, dict):
        freshness_state = {"channels": {}}
    channels_state = freshness_state.get("channels", {})
    if not isinstance(channels_state, dict):
        channels_state = {}
    failures = []
    for channel_id, signon in POLICY.items():
        record = channels_state.get(channel_id, {}) if isinstance(channels_state, dict) else {}
        if not isinstance(record, dict):
            record = {}
        if has_recent_verified_gma_gtv_off_air(channel_id, record, now):
            print(
                f"EXPECTED OFF-AIR {channel_id}: ClickTheCity explicitly reported no schedule "
                "during 23:30–05:30 Manila; no programme is fabricated or counted as coverage."
            )
            continue
        rows = []
        for row in root.findall(f"programme[@channel='{channel_id}']"):
            if is_explicit_gap_marker(row):
                continue
            rows.append({"start": row.get("start"), "stop": row.get("stop")})

        # Narrow overnight recovery path: only a recorded incomplete ClickTheCity
        # attempt may use LKG, and only while its last successful fetch is <3h old
        # and the retained XML still has at least some future programme data.
        owner = DEFAULT_REGISTRY[channel_id]
        fetched = record.get("last_successful_fetch_utc") if isinstance(record, dict) else None
        failed_at = record.get("last_refresh_failure_utc") if isinstance(record, dict) else None
        fetched_dt = failed_dt = None
        try:
            fetched_dt = datetime.fromisoformat(fetched.replace("Z", "+00:00")) if isinstance(fetched, str) else None
            failed_dt = datetime.fromisoformat(failed_at.replace("Z", "+00:00")) if isinstance(failed_at, str) else None
            if fetched_dt is not None and fetched_dt.tzinfo is None:
                fetched_dt = None
            if failed_dt is not None and failed_dt.tzinfo is None:
                failed_dt = None
        except ValueError:
            fetched_dt = failed_dt = None
        if fetched_dt is not None:
            fetched_dt = fetched_dt.astimezone(timezone.utc)
        if failed_dt is not None:
            failed_dt = failed_dt.astimezone(timezone.utc)
        now_utc = now.astimezone(timezone.utc)
        fetch_age = (now_utc - fetched_dt).total_seconds() / 3600 if fetched_dt else None
        failure_age = (now_utc - failed_dt).total_seconds() / 3600 if failed_dt else None
        # A recent failed poll may use last-known-good data only if that
        # retained data independently satisfies the complete three-hour
        # production coverage rule (including only the channel's explicit
        # daily sign-on exception). Merely having any future stop is unsafe.
        lkg_covers_required_horizon = False
        if (
            owner.kind == "clickthecity"
            and record.get("last_refresh_status") == "incomplete"
            and record.get("source_kind") == owner.kind
            and str(record.get("source_id")) == str(owner.source_id)
            and fetch_age is not None and 0 <= fetch_age <= 3
            and failure_age is not None and 0 <= failure_age <= 3
        ):
            try:
                require_future_coverage(rows, now, hours=3, gap_minutes=5, **signon)
                lkg_covers_required_horizon = True
            except Exception:
                # Fall through to the normal gate below, which reports the
                # precise uncovered interval and fails closed.
                pass
        if lkg_covers_required_horizon:
            print(
                f"DEFERRED {channel_id}: recent ClickTheCity refresh was incomplete; "
                f"retaining last-known-good rows with verified three-hour coverage "
                f"({fetch_age:.2f}h since last successful fetch)."
            )
            continue
        try:
            require_future_coverage(rows, now, hours=3, gap_minutes=5, **signon)
            print(f"COVERED {channel_id}: 3 hours of real programme data")
        except Exception as exc:
            failures.append(f"{channel_id}: {exc}")
    if failures:
        raise RuntimeError("Future coverage validation failed:\n" + "\n".join(failures))


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else XML_PATH
    freshness_path = Path(__file__).resolve().parents[1] / "source_freshness.json"
    try:
        from freshness_state import load_freshness_state
    except ImportError:
        from scripts.freshness_state import load_freshness_state
    freshness_state, freshness_warning = load_freshness_state(freshness_path)
    if freshness_warning:
        print("WARNING: freshness metadata is incomplete; unknown records will not qualify for LKG deferral: " + freshness_warning)
    validate(ET.parse(path).getroot(), freshness_state=freshness_state)


if __name__ == "__main__":
    main()
