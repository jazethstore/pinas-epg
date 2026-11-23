#!/usr/bin/env python3
"""Fill missing near-term ClickTheCity slots with explicit, honest placeholders.

This never invents programme titles. It adds an explicit, clearly labeled
"schedule not published" interval for the selected channels when a source
omits data, so IPTV clients do not show a misleading blank slot.
"""
from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET

from update_epg import LA, fmt_dt, parse_dt

TARGET = "pinas_epg001.xml"
CHANNELS = ("gma", "gtv", "kapamilya_channel", "pbo", "solar_flix", "viva_cinema", "kapatid_tv5")
HOURS = 8
MIN_GAP = timedelta(minutes=1)
GAP_LABELS = {
    "kapatid_tv5": (
        "Kapatid schedule information not published by EPG.PW",
        "EPG.PW channel 464818 did not provide a verified programme for this interval. "
        "This marker is not a claimed programme title.",
    ),
}
DEFAULT_GAP_TITLE = "Schedule information not published by ClickTheCity"
DEFAULT_GAP_DESC = (
    "Explicit gap marker: ClickTheCity did not publish a programme "
    "for this interval. This is not a claimed programme title."
)


def fill_channel(root, channel_id, now, horizon):
    intervals = []
    for program in root.findall(f"programme[@channel='{channel_id}']"):
        start = parse_dt(program.get("start"))
        stop = parse_dt(program.get("stop"))
        title = (program.findtext("title") or "").strip()
        if not start or not stop or stop <= start or not title:
            continue
        start = start.astimezone(timezone.utc)
        stop = stop.astimezone(timezone.utc)
        if stop <= now or start >= horizon:
            continue
        intervals.append((max(start, now), min(stop, horizon)))

    intervals.sort()
    merged = []
    for start, stop in intervals:
        if not merged or start > merged[-1][1]:
            merged.append([start, stop])
        elif stop > merged[-1][1]:
            merged[-1][1] = stop

    gaps = []
    cursor = now
    for start, stop in merged:
        if start - cursor >= MIN_GAP:
            gaps.append((cursor, start))
        cursor = max(cursor, stop)
    if horizon - cursor >= MIN_GAP:
        gaps.append((cursor, horizon))

    for start, stop in gaps:
        local_start = start.astimezone(LA)
        local_stop = stop.astimezone(LA)
        row = ET.Element("programme", {
            "channel": channel_id,
            "start": fmt_dt(local_start),
            "stop": fmt_dt(local_stop),
        })
        title, description = GAP_LABELS.get(
            channel_id, (DEFAULT_GAP_TITLE, DEFAULT_GAP_DESC)
        )
        ET.SubElement(row, "title", {"lang": "en"}).text = title
        ET.SubElement(row, "desc", {"lang": "en"}).text = description
        root.append(row)
        print(
            f"{channel_id}: marked unpublished interval "
            f"{local_start.isoformat()} – {local_stop.isoformat()}."
        )
    if not gaps:
        print(f"{channel_id}: no empty intervals in the next {HOURS} hours.")
    return len(gaps)


def main():
    tree = ET.parse(TARGET)
    root = tree.getroot()
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=HOURS)
    missing = [channel for channel in CHANNELS
               if root.find(f"channel[@id='{channel}']") is None]
    if missing:
        raise SystemExit("Missing XMLTV channel definitions: " + ", ".join(missing))

    total = sum(fill_channel(root, channel, now, horizon) for channel in CHANNELS)
    programmes = list(root.findall("programme"))
    for program in programmes:
        root.remove(program)
    programmes.sort(key=lambda p: (p.get("start", ""), p.get("channel", "")))
    root.extend(programmes)
    ET.indent(root, space="  ")
    tree.write(TARGET, encoding="utf-8", xml_declaration=True)
    print(f"Added {total} explicit gap marker(s); no programme names were fabricated.")


if __name__ == "__main__":
    main()
