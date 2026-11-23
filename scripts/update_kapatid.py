#!/usr/bin/env python3
"""Refresh Kapatid TV5 International from its single EPG.PW source."""
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from update_epg import (
    parse_dt, fmt_dt, normalize_channel_rows,
    replace_authoritative_window, normalize_all_channel_timelines,
    report_channel_gaps, require_future_coverage,
)
try:
    from deps import DEFAULT_REGISTRY
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY

TARGET = "pinas_epg001.xml"
OWNER = DEFAULT_REGISTRY["kapatid_tv5"]
SOURCE_URL = f"https://epg.pw/api/epg.xml?channel_id={OWNER.source_id}"
CHANNEL_ID = OWNER.channel_id


def main():
    tree = ET.parse(TARGET)
    root = tree.getroot()
    if root.find(f"channel[@id='{CHANNEL_ID}']") is None:
        raise RuntimeError(
            f"XMLTV channel {CHANNEL_ID} is missing; refusing to add orphan programmes."
        )

    # Source failures must not abort the coordinated refresh for every other
    # channel. Keep the last-known-good Kapatid listings and let the following
    # gap-marker/validator steps handle any missing near-term interval honestly.
    try:
        request = Request(SOURCE_URL, headers={"User-Agent": "pinas-epg-updater/1.0"})
        with urlopen(request, timeout=90) as response:
            source = ET.fromstring(response.read())

        now = datetime.now(timezone.utc)
        horizon = now + timedelta(days=14)
        rows = []
        for source_program in source.findall("programme"):
            start = parse_dt(source_program.get("start"))
            stop = parse_dt(source_program.get("stop"))
            title = " ".join((source_program.findtext("title") or "").split())
            if len(title) < 2 or not start or not stop or stop <= now.astimezone(start.tzinfo):
                continue
            if start >= horizon.astimezone(start.tzinfo) or stop <= start:
                continue
            if stop - start > timedelta(hours=8):
                continue
            program = ET.fromstring(ET.tostring(source_program, encoding="utf-8"))
            program.set("channel", CHANNEL_ID)
            program.set("start", fmt_dt(start))
            program.set("stop", fmt_dt(stop))
            for tag in ("title", "desc"):
                element = program.find(tag)
                if element is not None and element.get("lang") == "zh":
                    element.set("lang", "en")
            rows.append(program)

        rows = normalize_channel_rows(rows)
        if len(rows) < 8:
            raise RuntimeError(
                f"EPG.PW channel 464818 returned only {len(rows)} valid future programmes"
            )

        # Eight rows alone are not enough: require a continuous near-term
        # schedule before replacing any known-good Kapatid data.
        require_future_coverage(rows, now, hours=8, gap_minutes=5)

        window_start = parse_dt(rows[0].get("start"))
        window_stop = max(parse_dt(row.get("stop")) for row in rows)
        removed, trimmed, count = replace_authoritative_window(
            root, CHANNEL_ID, rows, window_start, window_stop
        )
        normalize_all_channel_timelines(root)

        programmes = list(root.findall("programme"))
        for program in programmes:
            root.remove(program)
        programmes.sort(key=lambda p: (p.get("start", ""), p.get("channel", "")))
        root.extend(programmes)

        root.set(
            "generator-info-name",
            "Pinas EPG - Kapatid TV5 International from EPG.PW 464818 only; every 8 hours; America/Los_Angeles",
        )
        ET.indent(root, space="  ")
        tree.write(TARGET, encoding="utf-8", xml_declaration=True)
        report_channel_gaps(root, CHANNEL_ID)
        print(
            f"Kapatid TV5 International: refreshed {count} programmes from EPG.PW 464818; "
            f"removed {removed} stale overlaps and preserved {trimmed} outside fragments."
        )
    except Exception as exc:
        print(
            "WARNING: Kapatid TV5 International refresh skipped; "
            f"preserved last-known-good schedule: {exc}"
        )


if __name__ == "__main__":
    main()
