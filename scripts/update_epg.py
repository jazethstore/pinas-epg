#!/usr/bin/env python3
"""Refresh matching channels in the family XMLTV file from the EPG.PW public feed.

Only channels that can be positively matched by display name are replaced.
Unmatched channels retain their existing entries; the job reports match coverage.
"""
from datetime import datetime, timedelta, timezone
from html import unescape
from zoneinfo import ZoneInfo
from urllib.request import Request, urlopen
import base64
import gzip
import os
import re
import xml.etree.ElementTree as ET

TARGET = "pinas_epg001.xml"
LA = ZoneInfo("America/Los_Angeles")
ALIASES = {
    "gmapinoytv_asia": ["GMA Pinoy TV", "GMA Pinoy"],
    "tfc": ["TFC", "The Filipino Channel"],
    "cinemaone": ["Cinema One", "Cinema 1"],
    "pbo": ["PBO", "Pinoy Box Office"],
    "anc_singapore": ["ANC", "ABS-CBN News Channel"],
    "gma_news_tv_410428": ["GMA News TV"],
    "gma_life_tv_410427": ["GMA Life TV", "GMA Life"],
    "viva_cinema": ["VIVA Cinema", "Viva Cinemas"],
    "solar_flix": ["Solar Flix", "SolarFlix"],
    "gma7": ["GMA 7", "GMA", "GMA-7"],
    "kapamilya_channel": ["Kapamilya Channel"],
    "one_ph": ["One PH", "OnePH"],
}

def norm(value):
    return re.sub(r"[^a-z0-9]+", "", value.lower())

def parse_dt(value):
    # XMLTV date: YYYYMMDDHHMMSS +HHMM (or -HHMM).
    m = re.fullmatch(r"(\d{14})\s*([+-]\d{4})?", value or "")
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    zone = m.group(2)
    if zone:
        sign = 1 if zone[0] == "+" else -1
        offset = timezone(sign * timedelta(hours=int(zone[1:3]), minutes=int(zone[3:5])))
        dt = dt.replace(tzinfo=offset)
    else:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(LA)

def fmt_dt(dt):
    return dt.strftime("%Y%m%d%H%M%S %z")


def merge_new_programmes(root, channel_id, rows):
    """Add only genuinely new time slots; preserve existing listings across source gaps.

    A fresh row with the same start time corrects that existing slot. A row that
    overlaps a different existing slot is skipped rather than creating a
    duplicate/overlap or deleting known schedule data.
    """
    existing = list(root.findall(f"programme[@channel='{channel_id}']"))
    added = replaced = skipped = 0
    for incoming in sorted(rows, key=lambda p: p.get("start", "")):
        start = parse_dt(incoming.get("start"))
        stop = parse_dt(incoming.get("stop"))
        title = " ".join((incoming.findtext("title") or "").split())
        if not start or not stop or stop <= start or not title:
            skipped += 1
            continue
        same_start = None
        overlap = False
        for old in existing:
            old_start, old_stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
            if not old_start or not old_stop:
                continue
            if old_start == start:
                same_start = old
                break
            if old_start < stop and old_stop > start:
                overlap = True
        if same_start is not None:
            root.remove(same_start)
            existing.remove(same_start)
            root.append(incoming)
            existing.append(incoming)
            replaced += 1
        elif overlap:
            skipped += 1
        else:
            root.append(incoming)
            existing.append(incoming)
            added += 1
    return added, replaced, skipped



def replace_channel_schedule(root, channel_id, rows):
    """Replace only the time window covered by one authoritative source.

    Old rows that overlap the fresh source window are removed. Incoming rows
    are validated, duplicate starts are resolved deterministically (shortest
    valid duration wins), and overlaps are clipped at the next start time.
    If a source is empty or sparse, callers must not invoke this function.
    """
    candidates = []
    for row in rows:
        start = parse_dt(row.get("start"))
        stop = parse_dt(row.get("stop"))
        title = " ".join((row.findtext("title") or "").split())
        if not start or not stop or stop <= start or not title:
            continue
        candidates.append((start, stop, row))

    if not candidates:
        raise RuntimeError(f"{channel_id}: source returned no valid titled programmes")

    # Keep one record per start time; a malformed 24-hour duplicate must not
    # hide the correctly timed programme beginning at the same instant.
    by_start = {}
    for start, stop, row in candidates:
        current = by_start.get(start)
        if current is None or stop < current[1]:
            by_start[start] = (start, stop, row)

    ordered = [by_start[key] for key in sorted(by_start)]
    normalized = []
    for index, (start, stop, row) in enumerate(ordered):
        if index + 1 < len(ordered) and stop > ordered[index + 1][0]:
            stop = ordered[index + 1][0]
        if stop <= start:
            continue
        row.set("channel", channel_id)
        row.set("start", fmt_dt(start))
        row.set("stop", fmt_dt(stop))
        normalized.append(row)

    if not normalized:
        raise RuntimeError(f"{channel_id}: source rows became invalid after overlap cleanup")

    window_start = min(parse_dt(row.get("start")) for row in normalized)
    window_end = max(parse_dt(row.get("stop")) for row in normalized)
    removed = 0
    for old in list(root.findall(f"programme[@channel='{channel_id}']")):
        old_start, old_stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
        if old_start and old_stop and old_start < window_end and old_stop > window_start:
            root.remove(old)
            removed += 1

    root.extend(normalized)
    print(
        f"{channel_id}: authoritative refresh replaced {removed} old row(s) "
        f"with {len(normalized)} validated row(s) "
        f"({fmt_dt(window_start)} to {fmt_dt(window_end)})."
    )
    return len(normalized)


def normalize_all_channel_timelines(root):
    """Remove duplicate starts and overlaps left by earlier multi-source runs."""
    channel_ids = [channel.get("id") for channel in root.findall("channel") if channel.get("id")]
    for channel_id in channel_ids:
        rows = list(root.findall(f"programme[@channel='{channel_id}']"))
        by_start = {}
        for row in rows:
            start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
            title = " ".join((row.findtext("title") or "").split())
            if not start or not stop or stop <= start or not title:
                continue
            current = by_start.get(start)
            if current is None or stop < current[0]:
                by_start[start] = (stop, row)
        ordered = sorted(((start, stop, row) for start, (stop, row) in by_start.items()), key=lambda item: item[0])
        for index, (start, stop, row) in enumerate(ordered):
            if index + 1 < len(ordered) and stop > ordered[index + 1][0]:
                row.set("stop", fmt_dt(ordered[index + 1][0]))
        keep = {id(row) for _, _, row in ordered}
        for row in rows:
            if id(row) not in keep:
                root.remove(row)

def report_channel_gaps(root, channel_id, threshold_minutes=5):
    """Report uncovered intervals; never fabricate programme titles to hide them."""
    intervals = []
    for program in root.findall(f"programme[@channel='{channel_id}']"):
        start, stop = parse_dt(program.get("start")), parse_dt(program.get("stop"))
        if start and stop and stop > start:
            intervals.append((start, stop))
    intervals.sort()
    gaps = []
    for (_, previous_stop), (next_start, _) in zip(intervals, intervals[1:]):
        if next_start > previous_stop:
            minutes = int((next_start - previous_stop).total_seconds() // 60)
            if minutes >= threshold_minutes:
                gaps.append((previous_stop, next_start, minutes))
    if gaps:
        preview = "; ".join(
            f"{fmt_dt(start)}–{fmt_dt(stop)} ({minutes} min)"
            for start, stop, minutes in gaps[:8]
        )
        print(f"WARNING: {channel_id}: {len(gaps)} uncovered interval(s) >= {threshold_minutes} min: {preview}")
    return gaps


def clickthecity_schedule(url, minimum_rows=8):
    raw = ""
    fetch_errors = []
    # Prefer Jina's readable rendering, then try the publisher's HTML endpoints.
    candidate_urls = [
        "https://r.jina.ai/http://" + url.removeprefix("https://").removeprefix("http://"),
        url,
    ]
    if "www.clickthecity.com" in url:
        candidate_urls.append(url.replace("www.clickthecity.com", "beta.clickthecity.com"))

    best_raw = ""
    best_score = -1
    for candidate in candidate_urls:
        try:
            req = Request(candidate, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Accept": "text/plain,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://www.google.com/",
            })
            with urlopen(req, timeout=45) as response:
                candidate_raw = response.read().decode("utf-8", errors="replace")
            if not candidate_raw:
                continue

            # Do not stop merely because Jina returned Markdown or a stray
            # time string. Score actual schedule rows and try the other
            # publisher endpoints when a page layout is not parseable.
            candidate_text = unescape(re.sub(r"<[^>]+>", " ", candidate_raw))
            candidate_lines = [line.strip() for line in candidate_text.splitlines()]
            row_re = re.compile(
                r"^\s*(?:[-*]\s*|\d+[.)]\s*)?"
                r"(\d{1,2}:\d{2}\s*[AP]M)\s*[–—-]\s*(.*?)\s*$", re.I
            )
            row_score = sum(bool(row_re.match(line)) for line in candidate_lines)
            heading_re = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$")
            time_line_re = re.compile(
                r"^\s*(\d{1,2}:\d{2}\s*[AP]M)\s*[•|]\s*"
                r"(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s*)?"
                r"[A-Za-z]+ \d{1,2}(?:,?\s*\d{4})?\s*$", re.I
            )
            for index, line in enumerate(candidate_lines):
                if heading_re.match(line) and any(
                    time_line_re.match(following)
                    for following in candidate_lines[index + 1:index + 4]
                ):
                    row_score += 1
            fallback_rows = re.findall(
                r"\d{1,2}:\d{2}\s*[AP]M\s*[–—-]\s*[^\n]+", candidate_text, re.I
            )
            row_score = max(row_score, len(fallback_rows))
            if row_score > best_score:
                best_raw, best_score = candidate_raw, row_score
            if row_score >= minimum_rows:
                raw = candidate_raw
                break
        except Exception as exc:
            fetch_errors.append(f"{candidate}: {exc}")

    if not raw:
        raw = best_raw

    if not raw or not re.search(r"\d{1,2}:\d{2}\s*[AP]M", raw, re.I):
        raise RuntimeError(
            "No readable programme times found on ClickTheCity page"
            + (": " + "; ".join(fetch_errors) if fetch_errors else "")
        )

    # Jina Reader returns Markdown, while the publisher may return HTML.
    page_text = unescape(re.sub(r"<[^>]+>", " ", raw))
    page_text = re.sub(r"[ \t]+", " ", page_text)

    # Prefer ClickTheCity's explicit page heading date. A broad date scan
    # can accidentally match decorative alt text such as "Image 1 2026".
    date_match = re.search(
        r"Complete TV schedule and programming guide for\s+"
        r"([A-Za-z]+\s+\d{1,2}),?\s*(\d{4})",
        page_text,
        re.I,
    )
    if not date_match:
        date_match = re.search(
            r"(?m)^\s*(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)?[,]?\s*"
            r"([A-Za-z]+ \d{1,2})(?:,?\s*(\d{4}))?\s*$",
            page_text,
            re.I,
        )
    manila_today = datetime.now(ZoneInfo("Asia/Manila")).date()
    if date_match:
        month_day = date_match.group(1)
        year = int(date_match.group(2)) if date_match.group(2) else manila_today.year
        schedule_date = datetime.strptime(f"{month_day} {year}", "%B %d %Y").date()
        if not date_match.group(2):
            # When the reader omits the year, choose the occurrence nearest
            # the current Manila date (handles New Year rollover safely).
            candidates = [
                schedule_date.replace(year=year + offset)
                for offset in (-1, 0, 1)
                if year + offset > 0
            ]
            schedule_date = min(candidates, key=lambda d: abs((d - manila_today).days))
    else:
        schedule_date = manila_today

    entries = []
    row_re = re.compile(
        r"^\s*(?:[-*]\s*|\d+[.)]\s*)?"
        r"(\d{1,2}:\d{2}\s*[AP]M)\s*[–—-]\s*(.*?)\s*$",
        re.I,
    )
    for line in page_text.splitlines():
        line = unescape(line).strip()
        match = row_re.match(line)
        if match:
            title = re.sub(r"\s+", " ", match.group(2)).strip(" .")
            title = re.sub(r"\s*\[[^\]]+\]\s*$", "", title).strip()
            if title and not title.lower().startswith("view full"):
                entries.append((match.group(1), title))

    # Current ClickTheCity pages rendered by Jina use a heading for the
    # programme title and a following line like "4:00 AM • Sunday, Nov 22".
    lines = [unescape(line).strip() for line in page_text.splitlines()]
    heading_re = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$")
    time_line_re = re.compile(
        r"^\s*(\d{1,2}:\d{2}\s*[AP]M)\s*[•|]\s*"
        r"(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s*)?"
        r"[A-Za-z]+ \d{1,2}(?:,?\s*\d{4})?\s*$",
        re.I,
    )
    for index, line in enumerate(lines):
        heading = heading_re.match(line)
        if not heading:
            continue
        title = re.sub(r"\s+", " ", heading.group(1)).strip()
        for following in lines[index + 1:index + 4]:
            time_match = time_line_re.match(following)
            if time_match:
                if title and title.lower() not in {"today's programs", "today’s programs"}:
                    entries.append((time_match.group(1), title))
                break

    # Some HTML responses place several rows on one line or omit list markers.
    if len(entries) < minimum_rows:
        pattern = re.compile(
            r"(\d{1,2}:\d{2}\s*[AP]M)\s*[–—-]\s*(.*?)"
            r"(?=(?:\s+\d+[.)]\s*)?\s+\d{1,2}:\d{2}\s*[AP]M\s*[–—-]|$)",
            re.I | re.S,
        )
        for match in pattern.finditer(page_text):
            title = re.sub(r"\s+", " ", match.group(2)).strip(" .")
            title = re.split(r"View Full Philippine TV Schedule", title, flags=re.I)[0].strip()
            if title and not title.lower().startswith("view full"):
                entries.append((match.group(1), title))

    # Deduplicate rows collected by the multiple parsers.
    unique_entries = []
    seen_rows = set()
    for time_text, title in entries:
        key = (time_text.upper().replace(" ", ""), title.casefold())
        if key not in seen_rows:
            unique_entries.append((time_text, title))
            seen_rows.add(key)
    entries = unique_entries

    if len(entries) < minimum_rows:
        preview = re.sub(r"\s+", " ", page_text)[:300]
        raise RuntimeError(
            f"ClickTheCity returned only {len(entries)} programme rows (need {minimum_rows}); "
            f"page preview: {preview}"
        )

    if schedule_date < manila_today - timedelta(days=1):
        raise RuntimeError(f"ClickTheCity page is stale ({schedule_date}); Manila date is {manila_today}")

    la_entries = []
    seen = set()
    for time_text, title in entries:
        local_time = datetime.strptime(time_text.upper().replace(" ", ""), "%I:%M%p").time()
        manila = datetime.combine(schedule_date, local_time).replace(
            tzinfo=ZoneInfo("Asia/Manila")
        )
        start = manila.astimezone(LA)
        key = (start, title)
        if key not in seen:
            la_entries.append((start, title))
            seen.add(key)
    la_entries.sort(key=lambda item: item[0])
    return la_entries

def replace_clickthecity_channel(root, channel_id, url, minimum_rows=8):
    entries = clickthecity_schedule(url, minimum_rows=minimum_rows)
    if len(entries) < minimum_rows:
        raise RuntimeError(f"Not enough schedule data for {channel_id}")

    programmes = root.findall(f"programme[@channel='{channel_id}']")
    first_start = entries[0][0]
    last_start = entries[-1][0]
    last_stop = last_start + timedelta(hours=2)

    new_rows = []
    for index, (start, title) in enumerate(entries):
        stop = entries[index + 1][0] if index + 1 < len(entries) else last_stop
        if stop <= start:
            continue
        program = ET.Element("programme", {
            "channel": channel_id,
            "start": fmt_dt(start),
            "stop": fmt_dt(stop),
        })
        ET.SubElement(program, "title", {"lang": "en"}).text = title
        ET.SubElement(program, "desc").text = (
            "ClickTheCity schedule; Philippine time converted to America/Los_Angeles."
        )
        new_rows.append(program)
    return replace_channel_schedule(root, channel_id, new_rows)



def refresh_epgpw_date_channel(
    root, target_channel_id, source_channel_id,
    source_timezone="Asia/Manila", days=2,
):
    """Refresh an EPG.PW channel over consecutive dates in its own schedule timezone."""
    source_today = datetime.now(ZoneInfo(source_timezone)).date()
    rows = []
    for day_offset in range(days):
        schedule_date = source_today + timedelta(days=day_offset)
        url = (
            "https://www.epg.pw/api/epg.xml"
            f"?lang=en&date={schedule_date:%Y%m%d}&channel_id={source_channel_id}"
        )
        req = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
        with urlopen(req, timeout=60) as response:
            day_feed = ET.fromstring(response.read())
        for program in day_feed.findall("programme"):
            start = parse_dt(program.get("start"))
            stop = parse_dt(program.get("stop"))
            if not start or not stop or stop <= start:
                continue
            program.set("channel", target_channel_id)
            program.set("start", fmt_dt(start))
            program.set("stop", fmt_dt(stop))
            rows.append(program)

    # Deduplicate by exact interval and title; retain the source programme text.
    unique = {}
    for program in rows:
        title = " ".join((program.findtext("title") or "").split())
        unique[(program.get("start"), program.get("stop"), title)] = program
    rows = sorted(unique.values(), key=lambda p: p.get("start", ""))
    if len(rows) < 8:
        raise RuntimeError(
            f"EPG.PW channel {source_channel_id} returned only {len(rows)} programmes"
        )

    return replace_channel_schedule(root, target_channel_id, rows)



def refresh_freeepg_channels(root, target_map):
    """Refresh selected Philippine channels from FreeEPG's public XMLTV feed."""
    url = "https://free-epg.de/api/epg/ph.xml.gz"
    req = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
    with urlopen(req, timeout=90) as response:
        payload = response.read()
    try:
        payload = gzip.decompress(payload)
    except OSError:
        # Accept an uncompressed XML response if the server changes encoding.
        pass
    feed = ET.fromstring(payload)

    counts = {}
    now_local = datetime.now(timezone.utc).astimezone(LA)
    horizon_local = now_local + timedelta(days=14)
    for source_id, target_id in target_map.items():
        rows = []
        for program in feed.findall(f"programme[@channel='{source_id}']"):
            start = parse_dt(program.get("start"))
            stop = parse_dt(program.get("stop"))
            title = " ".join((program.findtext("title") or "").split())
            if (not start or not stop or stop <= now_local or start >= horizon_local
                    or stop <= start or not title):
                continue
            program.set("channel", target_id)
            program.set("start", fmt_dt(start))
            program.set("stop", fmt_dt(stop))
            rows.append(program)

        # Require a meaningful schedule before replacing existing listings.
        if len(rows) < 8:
            print(f"{target_id}: FreeEPG {source_id} supplied only {len(rows)} future programmes; keeping existing schedule.")
            counts[target_id] = 0
            continue

        added, replaced, skipped = merge_new_programmes(root, target_id, rows)
        counts[target_id] = len(rows)
        print(f"{target_id}: FreeEPG incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped} ({source_id}).")
    return counts


def refresh_allepgneedko_gma_channels(root, target_ids=None):
    """Use the combined PH EPG as a secondary source for the three GMA feeds."""
    url = "https://raw.githubusercontent.com/kupsbabaero-ux/allepgneedko-mo/main/epg/epg.xml"
    req = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
    with urlopen(req, timeout=120) as response:
        feed = ET.fromstring(response.read())

    source_map = {
        "491168": "gmapinoytv_asia",
        "491164": "gma_news_tv_410428",
        "491154": "gma_life_tv_410427",
    }
    if target_ids is not None:
        source_map = {
            source_id: target_id for source_id, target_id in source_map.items()
            if target_id in target_ids
        }
    now_local = datetime.now(timezone.utc).astimezone(LA)
    horizon_local = now_local + timedelta(days=14)
    counts = {}

    for source_id, target_id in source_map.items():
        rows = []
        for source_program in feed.findall(f"programme[@channel='{source_id}']"):
            start = parse_dt(source_program.get("start"))
            stop = parse_dt(source_program.get("stop"))
            title = " ".join((source_program.findtext("title") or "").split())
            if not start or not stop or stop <= now_local or start >= horizon_local or stop <= start or not title:
                continue

            program = ET.fromstring(ET.tostring(source_program, encoding="utf-8"))
            program.set("channel", target_id)
            program.set("start", fmt_dt(start))
            program.set("stop", fmt_dt(stop))
            rows.append(program)

        # Never replace a working schedule with a sparse or empty source.
        if len(rows) < 8:
            print(f"{target_id}: combined PH EPG supplied only {len(rows)} future programmes; keeping current schedule.")
            counts[target_id] = 0
            continue

        counts[target_id] = replace_channel_schedule(root, target_id, rows)
        print(f"{target_id}: refreshed from its sole combined-feed owner; Manila timestamps converted to Los Angeles.")

    return counts


def main():
    with open(TARGET, "rb") as f:
        current = ET.fromstring(f.read())

    now = datetime.now(timezone.utc).astimezone(LA)
    horizon = now + timedelta(days=14)
    applied_targets = set()

    # ONE owner per channel. A successful refresh replaces the source-covered
    # time window; a failed/incomplete refresh leaves the last good guide intact.
    # Cinema One is intentionally EPG.PW 492842 only.
    epgpw_sources = (
        ("cinemaone", "492842", "America/Chicago", 8),
        ("gma_life_tv_410427", "410427", "Asia/Manila", 2),
        ("gma_news_tv_410428", "410428", "Asia/Manila", 2),
    )
    for target_id, source_id, source_timezone, days in epgpw_sources:
        try:
            count = refresh_epgpw_date_channel(
                current, target_id, source_id,
                source_timezone=source_timezone, days=days,
            )
            applied_targets.add(target_id)
            print(f"{target_id}: refreshed {count} programmes from its sole EPG.PW owner {source_id}.")
        except Exception as exc:
            print(f"{target_id}: source {source_id} unavailable/incomplete; preserved previous guide: {exc}")

    # ClickTheCity is the sole owner for these channels. Do not also merge
    # EPG.PW, FreeEPG, or the combined feed into the same channel IDs.
    clickthecity_sources = (
        ("pbo", "https://www.clickthecity.com/tv/channels/pbo", 8),
        ("kapamilya_channel", "https://www.clickthecity.com/tv/channels/kapamilya-channel", 8),
        ("solar_flix", "https://www.clickthecity.com/tv/channels/solar-flix", 8),
        ("viva_cinema", "https://www.clickthecity.com/tv/channels/viva-cinema", 8),
        ("gma", "https://www.clickthecity.com/tv/channels/gma", 8),
        ("gtv", "https://www.clickthecity.com/tv/channels/gtv", 4),
    )
    if os.environ.get("EPG_SKIP_CLICKTHECITY") != "1":
        for channel_id, url, minimum_rows in clickthecity_sources:
            try:
                count = replace_clickthecity_channel(
                    current, channel_id, url, minimum_rows=minimum_rows
                )
                applied_targets.add(channel_id)
                print(f"{channel_id}: refreshed {count} programmes from its sole ClickTheCity owner.")
            except Exception as exc:
                print(f"{channel_id}: ClickTheCity unavailable/stale/incomplete; preserved previous guide: {exc}")

    # GMA Pinoy TV has one explicitly mapped combined-feed owner. GMA News and
    # GMA Life are not also refreshed from that feed; their owner is EPG.PW above.
    try:
        refresh_allepgneedko_gma_channels(current, target_ids={"gmapinoytv_asia"})
        if current.findall("programme[@channel='gmapinoytv_asia']"):
            applied_targets.add("gmapinoytv_asia")
    except Exception as exc:
        print(f"GMA Pinoy TV combined source unavailable; preserved previous guide: {exc}")

    # TFC has its own channel-specific EPG.PW source.
    try:
        url = "https://epg.pw/api/epg.xml?channel_id=474984"
        req = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
        with urlopen(req, timeout=60) as response:
            feed = ET.fromstring(response.read())
        rows = []
        for source_program in feed.findall("programme"):
            start = parse_dt(source_program.get("start"))
            stop = parse_dt(source_program.get("stop"))
            title = " ".join((source_program.findtext("title") or "").split())
            if not start or not stop or stop <= now or start >= horizon or stop <= start or not title:
                continue
            row = ET.fromstring(ET.tostring(source_program, encoding="utf-8"))
            row.set("channel", "tfc")
            row.set("start", fmt_dt(start))
            row.set("stop", fmt_dt(stop))
            rows.append(row)
        if len(rows) < 10:
            raise RuntimeError(f"only {len(rows)} future programmes")
        replace_channel_schedule(current, "tfc", rows)
        applied_targets.add("tfc")
    except Exception as exc:
        print(f"TFC source unavailable/incomplete; preserved previous guide: {exc}")

    # Retire overlaps and duplicate start-times left by previous updater
    # versions, including the old Cinema One 24-hour/2-hour duplicate records.
    normalize_all_channel_timelines(current)

    programme_rows = list(current.findall("programme"))
    for program in programme_rows:
        current.remove(program)
    programme_rows.sort(key=lambda program: program.get("start", ""))
    current.extend(programme_rows)

    current.set(
        "generator-info-name",
        "Pinas EPG - single-source-per-channel; validated refresh every 8 hours; America/Los_Angeles",
    )
    ET.indent(current, space="  ")
    output = ET.tostring(current, encoding="utf-8", xml_declaration=True)
    with open(TARGET, "wb") as f:
        f.write(output)

    print(f"Successfully refreshed {len(applied_targets)} channel(s): {', '.join(sorted(applied_targets))}")
    for channel in current.findall("channel"):
        channel_id = channel.get("id")
        report_channel_gaps(current, channel_id)
    print("Run scripts/validate_epg.py before publishing the guide.")


if __name__ == "__main__":
    main()

# Review-run trigger: execute the existing refresh on this isolated review branch.
