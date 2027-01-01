"""Defensive loader for per-channel source freshness metadata."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from source_schedule_policy import has_recent_verified_gma_gtv_off_air
except ImportError:
    from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air

MAX_SOURCE_AGE_MINUTES = 35
MAX_SOURCE_AGE = timedelta(minutes=MAX_SOURCE_AGE_MINUTES)


def parse_aware_timestamp(value):
    """Only real offset-aware timestamps are eligible for source verification."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def latest_source_check(channel_id, record, now):
    """Use the same actual source observation in both watchdog and recovery.

    The separate three-hour off-air *coverage* exception never extends the
    35-minute source freshness deadline. An off-air observation is not a
    successful programme fetch and cannot overwrite the last successful fetch.
    """
    if not isinstance(record, dict):
        return None
    checked = parse_aware_timestamp(record.get("last_successful_fetch_utc"))
    if has_recent_verified_gma_gtv_off_air(channel_id, record, now):
        observed = parse_aware_timestamp(record.get("last_verified_off_air_utc"))
        if observed is not None and (checked is None or observed > checked):
            checked = observed
    return checked


def load_freshness_state(path):
    """Return (state, warning); malformed metadata becomes unknown, not a crash.

    Valid per-channel records are retained when only individual records are
    malformed. An invalid top-level document or channels container is reset
    because its previous contents cannot be trusted.
    """
    path = Path(path)
    empty = {"channels": {}}
    try:
        with path.open("r", encoding="utf-8") as stream:
            state = json.load(stream)
    except FileNotFoundError:
        return empty, "freshness file is missing"
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return empty, f"freshness file is unreadable or invalid ({exc})"

    if not isinstance(state, dict):
        return empty, "freshness document is not a JSON object"
    channels = state.get("channels")
    if not isinstance(channels, dict):
        return empty, "freshness channels value is not a JSON object"

    warnings = []
    for channel_id, record in list(channels.items()):
        if not isinstance(record, dict):
            channels[channel_id] = {}
            warnings.append(f"channel {channel_id!r} record is not a JSON object")
    if warnings:
        return state, "; ".join(warnings)
    return state, None
