#!/usr/bin/env python3
"""Final future-coverage gate for continuously scheduled ClickTheCity channels."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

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


def validate(root, now=None):
    now = now or datetime.now(timezone.utc)
    failures = []
    for channel_id, signon in POLICY.items():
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
    validate(ET.parse(path).getroot())


if __name__ == "__main__":
    main()
