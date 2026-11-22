#!/usr/bin/env python3
"""Refresh the US-based Kapatid TV5 International feed from EPG.PW."""
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

from update_epg import parse_dt, fmt_dt, replace_clickthecity_channel, merge_new_programmes, report_channel_gaps

TARGET = "pinas_epg001.xml"
SOURCE_URL = "https://epg.pw/api/epg.xml?channel_id=464818"
CHANNEL_ID = "kapatid_tv5"
LA = ZoneInfo("America/Los_Angeles")


def main():
    tree = ET.parse(TARGET)
    root = tree.getroot()
    if root.find(f"channel[@id='{CHANNEL_ID}']") is None:
        raise RuntimeError(f"XMLTV channel {CHANNEL_ID} is missing; refusing to add orphan programmes.")

    request = Request(SOURCE_URL, headers={"User-Agent": "pinas-epg-updater/1.0"})
    with urlopen(request, timeout=90) as response:
        source = ET.fromstring(response.read())

    now = datetime.now(timezone.utc).astimezone(LA)
    horizon = now + timedelta(days=14)
    rows = []
    for source_program in source.findall("programme"):
        start = parse_dt(source_program.get("start"))
        stop = parse_dt(source_program.get("stop"))
        title = " ".join((source_program.findtext("title") or "").split())
        if not title or not start or not stop or stop <= now or start >= horizon or stop <= start:
            continue
        program = ET.fromstring(ET.tostring(source_program, encoding="utf-8"))
        program.set("channel", CHANNEL_ID)
        program.set("start", fmt_dt(start))
        program.set("stop", fmt_dt(stop))
        rows.append(program)

    # Deduplicate and keep the source's actual programme names.
    unique = {}
    for program in rows:
        title = " ".join((program.findtext("title") or "").split())
        key = (program.get("start"), program.get("stop"), title.casefold())
        unique[key] = program
    rows = sorted(unique.values(), key=lambda p: p.get("start", ""))

    # Do not erase a working schedule if EPG.PW temporarily returns sparse data.
    kapatid_count = 0
    if len(rows) < 8:
        print(
            f"EPG.PW channel 464818 returned only {len(rows)} titled future programmes; "
            "existing Kapatid TV5 listings were left untouched."
        )
    else:
        added, replaced, skipped = merge_new_programmes(root, CHANNEL_ID, rows)
        kapatid_count = len(rows)
        print(f"Kapatid TV5 incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped}.")

    # Refresh the ClickTheCity channels on the same 8-hour cycle.
    clickthecity_channels = (
        ("pbo", "https://www.clickthecity.com/tv/channels/pbo"),
        ("kapamilya_channel", "https://www.clickthecity.com/tv/channels/kapamilya-channel"),
        ("solar_flix", "https://www.clickthecity.com/tv/channels/solar-flix"),
        ("viva_cinema", "https://www.clickthecity.com/tv/channels/viva-cinema"),
        ("gtv", "https://www.clickthecity.com/tv/channels/gtv"),
        ("gma", "https://www.clickthecity.com/tv/channels/gma"),
    )
    for channel_id, page_url in clickthecity_channels:
        try:
            count = replace_clickthecity_channel(
                root, channel_id, page_url,
                minimum_rows=4 if channel_id == "gtv" else 8,
            )
            print(f"{channel_id}: refreshed {count} ClickTheCity programmes.")
        except Exception as exc:
            print(f"{channel_id}: ClickTheCity refresh failed; existing schedule retained: {exc}")

    programmes = list(root.findall("programme"))
    for program in programmes:
        root.remove(program)
    programmes.sort(key=lambda p: p.get("start", ""))
    root.extend(programmes)

    root.set("generator-info-name", "Pinas EPG - Kapatid TV5 US feed refreshed every 8 hours; incremental merge; America/Los_Angeles")
    ET.indent(root, space="  ")
    tree.write(TARGET, encoding="utf-8", xml_declaration=True)
    report_channel_gaps(root, CHANNEL_ID)
    report_channel_gaps(root, "gtv")
    report_channel_gaps(root, "gma")
    if kapatid_count:
        print(f"Kapatid TV5: refreshed {kapatid_count} programmes from {SOURCE_URL}; times converted to Los Angeles.")
    else:
        print(f"Kapatid TV5: retained existing listings; source was incomplete ({len(rows)} rows).")


if __name__ == "__main__":
    main()

# Review-run trigger: refresh ClickTheCity schedules on the isolated review branch.
