#!/usr/bin/env python3
"""Validate the assembled XMLTV guide without inventing schedule data."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import re
import sys
import xml.etree.ElementTree as ET

PATH = sys.argv[1] if len(sys.argv) > 1 else "pinas_epg001.xml"
STAMP = re.compile(r"^(\d{14}) ([+-])(\d{2})(\d{2})$")

def parse_stamp(value):
    match = STAMP.fullmatch(value or "")
    if not match:
        return None
    raw, sign, hours, minutes = match.groups()
    offset = int(hours) * 60 + int(minutes)
    if offset > 14 * 60 or int(minutes) >= 60:
        return None
    tz = timezone(timedelta(minutes=offset if sign == "+" else -offset))
    try:
        return datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=tz)
    except ValueError:
        return None

def main():
    root = ET.parse(PATH).getroot()
    if root.tag != "tv":
        raise SystemExit("ERROR: root element is not <tv>")
    channel_ids = [c.get("id") for c in root.findall("channel")]
    if not channel_ids or any(not x for x in channel_ids):
        raise SystemExit("ERROR: missing channel definitions or channel IDs")
    if len(channel_ids) != len(set(channel_ids)):
        raise SystemExit("ERROR: duplicate channel IDs")
    defined = set(channel_ids)
    counts = Counter()
    seen = set()
    timelines = defaultdict(list)
    errors = []
    warnings = []
    for index, p in enumerate(root.findall("programme"), 1):
        channel = p.get("channel")
        title = (p.findtext("title") or "").strip()
        start_raw, stop_raw = p.get("start"), p.get("stop")
        counts[channel] += 1
        if channel not in defined:
            errors.append(f"programme {index}: undefined channel {channel!r}")
        if not title:
            errors.append(f"programme {index}: empty title")
        start, stop = parse_stamp(start_raw), parse_stamp(stop_raw)
        if not start or not stop:
            errors.append(f"programme {index} ({channel}): missing or invalid start/stop")
            continue
        if stop <= start:
            errors.append(f"programme {index} ({channel}): stop is not after start")
        else:
            timelines[channel].append((start, stop, title, index))
        if stop - start > timedelta(hours=24):
            errors.append(f"programme {index} ({channel}): duration exceeds 24 hours")
        key = (channel, start_raw, stop_raw, title.casefold())
        if key in seen:
            errors.append(f"programme {index} ({channel}): duplicate listing")
        seen.add(key)
        desc = (p.findtext("desc") or "").lower()
        if "stop inferred from the next listed programme start" in desc:
            warnings.append(f"{channel}: stop inferred from next listed programme start ({title})")
    # A channel must never contain overlapping programme slots. A blank
    # interval is reported separately because the validator cannot invent a
    # real programme title to fill it.
    for channel, rows in timelines.items():
        rows.sort(key=lambda item: item[0])
        for previous, current in zip(rows, rows[1:]):
            if current[0] < previous[1]:
                errors.append(
                    f"{channel}: overlapping programmes at {previous[3]} and {current[3]} "
                    f"({previous[2]!r} / {current[2]!r})"
                )
            elif current[0] > previous[1]:
                minutes = int((current[0] - previous[1]).total_seconds() // 60)
                if minutes >= 5:
                    warnings.append(
                        f"{channel}: blank interval of {minutes} minute(s) "
                        f"between {previous[2]!r} and {current[2]!r}"
                    )

    if errors:
        print("\n".join("ERROR: " + e for e in errors))
        raise SystemExit(1)
    print(f"VALID: {len(channel_ids)} channels, {sum(counts.values())} programmes, 0 structural errors.")
    for channel in channel_ids:
        print(f"  {channel}: {counts[channel]} programmes")
    for warning in warnings:
        print("WARNING: " + warning)

if __name__ == "__main__":
    main()
