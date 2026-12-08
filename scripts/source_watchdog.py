#!/usr/bin/env python3
"""Report channels that intentionally have no active source; never edits XMLTV."""
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import os
import xml.etree.ElementTree as ET

try:
    from deps import DEFAULT_REGISTRY
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY

XML_PATH = Path(__file__).resolve().parents[1] / "pinas_epg001.xml"
WATCHED = tuple(
    channel_id for channel_id, owner in DEFAULT_REGISTRY.items()
    if owner.kind == "retained" and not owner.enabled
)
LA = ZoneInfo("America/Los_Angeles")


def parse_xmltv(value):
    value = (value or "").strip()
    if len(value) != 20 or value[14] != " ":
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S %z")
    except ValueError:
        return None


def build_report(root, now=None):
    now = now or datetime.now(timezone.utc)
    lines = [
        "EPG SOURCE WATCHDOG — America/Los_Angeles",
        "Only channels with intentionally disabled sources are listed. Retained rows are not refreshed.",
    ]
    for channel_id in WATCHED:
        owner = DEFAULT_REGISTRY[channel_id]
        rows = root.findall(f"programme[@channel='{channel_id}']")
        stops = [parse_xmltv(row.get("stop")) for row in rows]
        stops = [stop for stop in stops if stop is not None]
        latest = max(stops).astimezone(LA) if stops else None
        stale = latest is None or latest.astimezone(timezone.utc) <= now.astimezone(timezone.utc)
        latest_text = latest.strftime("%Y-%m-%d %I:%M %p %Z") if latest else "none"
        lines.append(
            f"NO ACTIVE SOURCE [{channel_id}]: enabled={owner.enabled}; "
            f"retained_rows={len(rows)}; latest_retained_stop={latest_text}; "
            f"retained_data_expired={'YES' if stale else 'NO'}."
        )
    return "\n".join(lines)


def main():
    root = ET.parse(XML_PATH).getroot()
    report = build_report(root)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write(report + "\n")


if __name__ == "__main__":
    main()
