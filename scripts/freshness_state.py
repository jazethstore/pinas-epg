"""Defensive loader for per-channel source freshness metadata."""
from __future__ import annotations

import json
from pathlib import Path


def load_freshness_state(path):
    """Return (state, warning); malformed metadata becomes unknown, not a crash.

    Valid per-channel records are retained when only individual records are
    malformed. An invalid top-level document or channels container is reset
    because its previous contents cannot be trusted.
    """
    path = Path(path)
    empty = {"version": 1, "channels": {}}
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
