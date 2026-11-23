#!/usr/bin/env python3
"""Refresh Kapatid TV5 International from its single EPG.PW source."""
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from update_epg import (
    parse_dt, fmt_dt, replace_channel_schedule,
    normalize_all_channel_timelines, report_channel_gaps,
)

TARGET = "pinas_epg001.xml"
SOURCE_URL = "https://epg.pw/api/epg.xml?channel_id=464818"
CHANNEL_ID = "kapatid_tv5"


def main():
    tree = ET.parse(TARGET)
    root = tree.getroot()
    if root.find(f"channel[@id='{CHANNEL_ID}']") is None:
        raise RuntimeError(
            f"XMLTV channel {CHANNEL_ID} is missing; refusing to add orphan programmes."
        )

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
        if not title or not start or not stop or stop <= now.astimezone(start.tzinfo) or start >= horizon.astimezone(start.tzinfo) or stop <= start:
            continue
        program = ET.fromstring(ET.tostring(source_program, encoding="utf-8"))
        program.set("channel", CHANNEL_ID)
        program.set("start", fmt_dt(start))
        program.set("stop", fmt_dt(stop))
        rows.append(program)

    if len(rows) < 8:
        raise RuntimeError(
            f"EPG.PW channel 464818 returned only {len(rows)} valid future programmes; "
            "the previous Kapatid guide was preserved."
        )

    count = replace_channel_schedule(root, CHANNEL_ID, rows)
    normalize_all_channel_timelines(root)

    programmes = list(root.findall("programme"))
    for program in programmes:
        root.remove(program)
    programmes.sort(key=lambda p: p.get("start", ""))
    root.extend(programmes)

    root.set(
        "generator-info-name",
        "Pinas EPG - Kapatid TV5 International from EPG.PW 464818; every 8 hours; America/Los_Angeles",
    )
    ET.indent(root, space="  ")
    tree.write(TARGET, encoding="utf-8", xml_declaration=True)
    report_channel_gaps(root, CHANNEL_ID)
    print(f"Kapatid TV5 International: refreshed {count} programmes from {SOURCE_URL}.")


if __name__ == "__main__":
    main()
