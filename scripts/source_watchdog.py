#!/usr/bin/env python3
"""Report current programme horizons for every configured EPG channel.

This measures schedule horizon, not source-fetch freshness: XML currently
contains no per-channel successful-fetch timestamps.
"""
from datetime import datetime, timezone
from pathlib import Path
import os
import xml.etree.ElementTree as ET

try:
    from deps import DEFAULT_REGISTRY
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY

XML_PATH = Path(__file__).resolve().parents[1] / "pinas_epg001.xml"


def parse_xmltv(value):
    value = (value or "").strip()
    if len(value) != 20 or value[14] != " ":
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S %z").astimezone(timezone.utc)
    except ValueError:
        return None


def build_report(root, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    lines = [
        "EPG CHANNEL COVERAGE WATCHDOG",
        "Latest valid programme stop for every configured channel (UTC).",
        "This is a schedule-horizon check, not a source-fetch freshness measurement.",
    ]
    failed = False
    for channel_id in DEFAULT_REGISTRY:
        rows = root.findall(f"programme[@channel='{channel_id}']")
        stops = [stop for row in rows if (stop := parse_xmltv(row.get("stop"))) is not None]
        latest = max(stops) if stops else None
        if latest is None:
            status, horizon = "NO VALID PROGRAMME DATA", "none"
            failed = True
        else:
            remaining = (latest - now).total_seconds()
            status = "EXPIRED" if remaining <= 0 else "FUTURE COVERAGE"
            horizon = f"{max(0, remaining) / 3600:.2f}h"
            failed = failed or remaining <= 0
        latest_text = latest.isoformat() if latest else "none"
        lines.append(
            f"{status} [{channel_id}]: rows={len(rows)}; "
            f"latest_stop={latest_text}; future_horizon={horizon}."
        )
    return "\n".join(lines), failed


def main():
    root = ET.parse(XML_PATH).getroot()
    report, failed = build_report(root)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write(report + "\n")
    if failed:
        raise SystemExit("One or more configured channels have no future programme coverage.")


if __name__ == "__main__":
    main()
