#!/usr/bin/env python3
"""Validate XMLTV structure and optionally require continuous future channel coverage."""
from argparse import ArgumentParser
from collections import Counter
from datetime import datetime, timedelta, timezone
import re
import xml.etree.ElementTree as ET

STAMP = re.compile(r"^(\d{14}) ([+-])(\d{2})(\d{2})$")


def parse_stamp(value):
    match = STAMP.fullmatch(value or "")
    if not match:
        return None
    raw, sign, hours, minutes = match.groups()
    hours, minutes = int(hours), int(minutes)
    if hours > 14 or minutes >= 60 or (hours == 14 and minutes):
        return None
    offset = hours * 60 + minutes
    tz = timezone(timedelta(minutes=offset if sign == "+" else -offset))
    try:
        return datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=tz)
    except ValueError:
        return None


def validate_structure(root):
    if root.tag != "tv":
        raise SystemExit("ERROR: root element is not <tv>")
    channel_ids = [c.get("id") for c in root.findall("channel")]
    if not channel_ids or any(not value for value in channel_ids):
        raise SystemExit("ERROR: missing channel definitions or channel IDs")
    if len(channel_ids) != len(set(channel_ids)):
        raise SystemExit("ERROR: duplicate channel IDs")
    defined = set(channel_ids)
    counts, seen, errors = Counter(), set(), []
    timelines = {}
    for index, program in enumerate(root.findall("programme"), 1):
        channel, title = program.get("channel"), (program.findtext("title") or "").strip()
        start_raw, stop_raw = program.get("start"), program.get("stop")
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
            timelines.setdefault(channel, []).append((start, stop, title, index))
        if stop - start > timedelta(hours=8):
            duration_hours = (stop - start).total_seconds() / 3600
            if channel == "cinemaone":
                errors.append(
                    f"programme {index} (cinemaone): {title!r} lasts {duration_hours:.1f}h; "
                    "Cinema One source schedules must not contain programmes longer than 8 hours"
                )
            else:
                print(
                    f"WARNING: programme {index} ({channel}) is longer than 8 hours "
                    f"({duration_hours:.1f}h); verify against its source."
                )
        key = (channel, start_raw, stop_raw, title.casefold())
        if key in seen:
            errors.append(f"programme {index} ({channel}): duplicate listing")
        seen.add(key)
    # Detect conflicting slots on every channel, not just channels with
    # strict near-term coverage requirements.
    for channel, rows in timelines.items():
        rows.sort(key=lambda item: item[0])
        for previous, current in zip(rows, rows[1:]):
            if current[0] < previous[1]:
                errors.append(
                    f"{channel}: overlapping programmes {previous[3]} and {current[3]} "
                    f"({previous[2]!r} / {current[2]!r})"
                )
            elif current[0] - previous[1] >= timedelta(minutes=5):
                gap = int((current[0] - previous[1]).total_seconds() // 60)
                print(
                    f"WARNING: {channel}: {gap}-minute blank interval between "
                    f"{previous[2]!r} and {current[2]!r}"
                )
    if errors:
        print("\n".join("ERROR: " + error for error in errors))
        raise SystemExit(1)
    print(f"VALID XMLTV: {len(channel_ids)} channels, {sum(counts.values())} programmes, 0 structural errors or overlaps.")


def validate_future_coverage(root, channel_ids, hours=3, gap_minutes=5, *, now=None):
    # XMLTV timestamps have whole-second precision. Use the same precision for
    # the coverage window, otherwise a correctly rounded stop time can appear
    # a fraction of a second short and fail the publish gate.
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    horizon = now + timedelta(hours=hours)
    tolerance = timedelta(minutes=gap_minutes)
    errors = []
    for channel_id in channel_ids:
        intervals = []
        for program in root.findall(f"programme[@channel='{channel_id}']"):
            title = " ".join((program.findtext("title") or "").split()).casefold()
            description = " ".join((program.findtext("desc") or "").split()).casefold()
            # Explicit gap placeholders are display annotations, never programme
            # data and must never satisfy the 3-hour source-coverage gate.
            if (
                title.startswith("schedule information not published")
                or "explicit gap marker" in description
                or "this marker is not a claimed programme title" in description
            ):
                continue
            start, stop = parse_stamp(program.get("start")), parse_stamp(program.get("stop"))
            if start and stop and stop > start:
                intervals.append((start.astimezone(timezone.utc), stop.astimezone(timezone.utc)))
        intervals.sort()
        cursor, first_gap = now, None
        for start, stop in intervals:
            if stop <= cursor:
                continue
            if start > cursor + tolerance:
                first_gap = (cursor, start)
                break
            if start <= cursor + tolerance and stop > cursor:
                cursor = max(cursor, stop)
            if cursor >= horizon:
                break
        if first_gap:
            left, right = first_gap
            errors.append(
                f"{channel_id}: uncovered future interval {left.isoformat()} to "
                f"{right.isoformat()} ({(right-left).total_seconds()/60:.0f} minutes)"
            )
        elif cursor < horizon:
            errors.append(
                f"{channel_id}: guide coverage ends at {cursor.isoformat()}, "
                f"before required horizon {horizon.isoformat()}"
            )
        else:
            print(f"  COVERED {channel_id}: next {hours} hours")
    if errors:
        print("\n".join("ERROR: " + error for error in errors))
        raise SystemExit(1)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("xml", nargs="?", default="pinas_epg001.xml")
    parser.add_argument("--require-coverage", default="")
    parser.add_argument("--coverage-hours", type=int, default=3)
    parser.add_argument("--gap-minutes", type=int, default=5)
    args = parser.parse_args()
    root = ET.parse(args.xml).getroot()
    validate_structure(root)
    if args.require_coverage:
        channels = [item.strip() for item in args.require_coverage.split(",") if item.strip()]
        validate_future_coverage(root, channels, args.coverage_hours, args.gap_minutes)


if __name__ == "__main__":
    main()
