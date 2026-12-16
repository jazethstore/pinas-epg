#!/usr/bin/env python3
"""Final future-coverage gate for continuously scheduled ClickTheCity channels."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
import json
try:
    from source_schedule_policy import has_recent_verified_gma_gtv_off_air
except ImportError:
    from scripts.source_schedule_policy import has_recent_verified_gma_gtv_off_air

try:
    from update_epg import is_explicit_gap_marker, require_future_coverage
except ImportError:
    from scripts.update_epg import is_explicit_gap_marker, require_future_coverage

XML_PATH = Path(__file__).resolve().parents[1] / "pinas_epg001.xml"
# Eight active ClickTheCity owners. Other source families retain their own
# source-specific validation and are deliberately not assigned this generic gate.
POLICY = {
    "pbo": {},
    "kapamilya_channel": {"allow_kapamilya_daily_signon": True},
    "solar_flix": {},
    "viva_cinema": {},
    "gma": {"allow_gma_daily_signon": True},
    "gtv": {"allow_gma_daily_signon": True},
    "tv5": {"allow_tv5_daily_signon": True},
    "jeepney_tv": {},
}


def validate(root, now=None, freshness_state=None):
    now = now or datetime.now(timezone.utc)
    freshness_state = freshness_state or {"channels": {}}
    channels_state = freshness_state.get("channels", {})
    failures = []
    for channel_id, signon in POLICY.items():
        record = channels_state.get(channel_id, {}) if isinstance(channels_state, dict) else {}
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
        with freshness_path.open("r", encoding="utf-8") as stream:
            freshness_state = json.load(stream)
    except FileNotFoundError:
        freshness_state = {"version": 1, "channels": {}}
    validate(ET.parse(path).getroot(), freshness_state=freshness_state)


if __name__ == "__main__":
    main()
