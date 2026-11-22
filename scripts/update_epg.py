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
    added, replaced, skipped = merge_new_programmes(root, channel_id, new_rows)
    print(f"{channel_id}: incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped}.")
    return len(entries)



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

    added, replaced, skipped = merge_new_programmes(root, target_channel_id, rows)
    print(f"{target_channel_id}: incremental EPG.PW merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped}.")
    return len(rows)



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


def refresh_allepgneedko_gma_channels(root):
    """Use the combined PH EPG as a secondary source for the three GMA feeds."""
    url = "https://raw.githubusercontent.com/kupsbabaero-ux/allepgneedko-mo/main/epg/epg.xml"
    req = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
    with urlopen(req, timeout=120) as response:
        feed = ET.fromstring(response.read())

    source_map = {
        "491164": "gma_news_tv_410428",
        "491168": "gmapinoytv_asia",
        "491154": "gma_life_tv_410427",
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

        added, replaced, skipped = merge_new_programmes(root, target_id, rows)
        counts[target_id] = len(rows)
        print(f"{target_id}: allepgneedko incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped}; Manila timestamps converted to Los Angeles.")

    return counts


def main():
    with open(TARGET, "rb") as f:
        current = ET.fromstring(f.read())

    # Normalize malformed XMLTV timestamps left by earlier manual imports.
    for program in current.findall("programme"):
        for attr in ("start", "stop"):
            value = program.get(attr, "")
            if re.fullmatch(r"\\d{16}\\s*[+-]\\d{4}", value):
                program.set(attr, value[:14] + " " + value[-5:])

    tz_b64 = base64.b64encode(b"America/Los_Angeles").decode("ascii")
    now = datetime.now(timezone.utc).astimezone(LA)
    horizon = now + timedelta(days=14)

    # The old all-channels EPG.PW endpoint now returns 404. Try it as an
    # optional source, but do not let that take down the daily refresh.
    matched = {}
    applied_targets = set()
    total_new = 0
    feed = None
    feed_url = "https://epg.pw/xmltv/epg_PH.xml"
    try:
        req = Request(feed_url, headers={"User-Agent": "pinas-epg-updater/1.0"})
        with urlopen(req, timeout=90) as response:
            feed = ET.fromstring(response.read())
    except Exception as exc:
        print(f"All-channel EPG.PW feed unavailable; keeping existing general-channel data: {exc}")

    if feed is not None:
        source_names = {}
        for channel in feed.findall("channel"):
            names = [x.text.strip() for x in channel.findall("display-name") if x.text and x.text.strip()]
            source_names[channel.get("id")] = names

        source_by_name = {}
        for source_id, names in source_names.items():
            for name in names:
                source_by_name.setdefault(norm(name), []).append(source_id)

        source_to_target = {}
        for target_id, aliases in ALIASES.items():
            candidates = []
            for alias in aliases:
                candidates.extend(source_by_name.get(norm(alias), []))
            candidates = list(dict.fromkeys(candidates))
            if len(candidates) == 1:
                source_to_target[candidates[0]] = target_id
                matched[target_id] = candidates[0]

        replacement = {target_id: [] for target_id in matched}
        for program in feed.findall("programme"):
            target_id = source_to_target.get(program.get("channel"))
            if not target_id:
                continue
            start = parse_dt(program.get("start"))
            stop = parse_dt(program.get("stop"))
            if not start or not stop or stop <= now or start >= horizon or stop <= start:
                continue
            program.set("channel", target_id)
            program.set("start", fmt_dt(start))
            program.set("stop", fmt_dt(stop))
            replacement[target_id].append(program)

        total_new = sum(len(items) for items in replacement.values())
        if len(matched) >= 5 and total_new >= 50:
            for target_id, items in replacement.items():
                if target_id in {"pbo", "cinemaone"} or len(items) < 4:
                    continue  # ClickTheCity is preferred; do not erase sparse channels.
                added, replaced, skipped = merge_new_programmes(current, target_id, items)
                print(f"{target_id}: combined feed incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped}.")
                applied_targets.add(target_id)
        else:
            print(f"General feed validation failed ({len(matched)} matches, {total_new} programmes); keeping existing schedules.")

    # TFC has a stable channel-specific EPG.PW endpoint. Its times are converted
    # from the feed's timezone to Los Angeles. MyTFC's Pacific guide remains the
    # preferred reference when checking the programme titles.
    try:
        tfc_url = "https://epg.pw/api/epg.xml?channel_id=474984"
        req = Request(tfc_url, headers={"User-Agent": "pinas-epg-updater/1.0"})
        with urlopen(req, timeout=60) as response:
            tfc_feed = ET.fromstring(response.read())
        tfc_rows = []
        for program in tfc_feed.findall("programme"):
            start = parse_dt(program.get("start"))
            stop = parse_dt(program.get("stop"))
            if not start or not stop or stop <= now or start >= horizon or stop <= start:
                continue
            program.set("channel", "tfc")
            program.set("start", fmt_dt(start))
            program.set("stop", fmt_dt(stop))
            tfc_rows.append(program)
        if len(tfc_rows) >= 10:
            added, replaced, skipped = merge_new_programmes(current, "tfc", tfc_rows)
            applied_targets.add("tfc")
            print(f"TFC: incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped} from channel 474984.")
        else:
            print(f"TFC channel feed returned only {len(tfc_rows)} entries; retained existing TFC schedule.")
    except Exception as exc:
        print(f"TFC channel feed unavailable; retained existing TFC schedule: {exc}")

    # Cinema One Global is confirmed against the user's IPTV stream. Use only
    # EPG.PW channel 492842, whose schedule dates are in America/Chicago.
    # Fetch the full eight-day window shown by the source page, then convert
    # each XML timestamp (including its UTC offset) to America/Los_Angeles.
    try:
        count = refresh_epgpw_date_channel(
            current, "cinemaone", "492842",
            source_timezone="America/Chicago", days=8,
        )
        applied_targets.add("cinemaone")
        print(f"Cinema One: refreshed {count} entries from EPG.PW channel 492842.")
    except Exception as cinema_exc:
        print(f"Cinema One EPG.PW channel 492842 unavailable/incomplete; kept existing schedule: {cinema_exc}")

    if os.environ.get("EPG_SKIP_CLICKTHECITY") != "1":
        # PBO is refreshed from ClickTheCity (with its EPG.PW fallback below).
        for channel_id, url in (
            ("pbo", "https://www.clickthecity.com/tv/channels/pbo"),
        ):
            try:
                count = replace_clickthecity_channel(current, channel_id, url)
                applied_targets.add(channel_id)
                print(f"{channel_id}: refreshed {count} ClickTheCity programmes")
            except Exception as exc:
                fallback = replacement.get(channel_id, []) if feed is not None else []

                # PBO also has a dedicated EPG.PW endpoint. Use it only when it
                # supplies a substantial schedule; never replace a good schedule
                # with a handful of incomplete rows.
                if channel_id == "pbo":
                    try:
                        req = Request(
                            "https://epg.pw/api/epg.xml?channel_id=575516",
                            headers={"User-Agent": "pinas-epg-updater/1.0"},
                        )
                        with urlopen(req, timeout=60) as response:
                            pbo_feed = ET.fromstring(response.read())
                        pbo_rows = []
                        for program in pbo_feed.findall("programme"):
                            start = parse_dt(program.get("start"))
                            stop = parse_dt(program.get("stop"))
                            if not start or not stop or stop <= now or start >= horizon or stop <= start:
                                continue
                            program.set("channel", "pbo")
                            program.set("start", fmt_dt(start))
                            program.set("stop", fmt_dt(stop))
                            pbo_rows.append(program)
                        if len(pbo_rows) >= 8:
                            fallback = pbo_rows
                            print(f"PBO: dedicated EPG.PW feed supplied {len(pbo_rows)} programmes.")
                        else:
                            print(f"PBO: dedicated EPG.PW feed supplied only {len(pbo_rows)} programmes; not replacing the current schedule.")
                    except Exception as pbo_exc:
                        print(f"PBO: dedicated EPG.PW feed unavailable: {pbo_exc}")

                if len(fallback) >= 8:
                    added, replaced, skipped = merge_new_programmes(current, channel_id, fallback)
                    applied_targets.add(channel_id)
                    print(f"{channel_id}: ClickTheCity unavailable; fallback incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped}.")
                else:
                    print(f"{channel_id}: kept previous schedule; ClickTheCity refresh failed: {exc}")

    if os.environ.get("EPG_SKIP_CLICKTHECITY") != "1":
        # ClickTheCity channel pages for channels whose EPG.PW/FreeEPG feeds
        # currently return no future listings. Accept four or more rows, while
        # rejecting stale pages and preserving old data on parse failures.
        for channel_id, url in (
            ("kapamilya_channel", "https://www.clickthecity.com/tv/channels/kapamilya-channel"),
            ("solar_flix", "https://www.clickthecity.com/tv/channels/solar-flix"),
            ("viva_cinema", "https://www.clickthecity.com/tv/channels/viva-cinema"),
            ("gma7", "https://www.clickthecity.com/tv/channels/gma"),
        ):
            try:
                count = replace_clickthecity_channel(current, channel_id, url, minimum_rows=4)
                applied_targets.add(channel_id)
                print(f"{channel_id}: refreshed {count} ClickTheCity programmes.")
            except Exception as click_exc:
                print(f"{channel_id}: ClickTheCity page unavailable/stale/incomplete; keeping existing schedule: {click_exc}")

    # EPG.PW now exposes dated schedules for several channels that were
    # previously empty. Query each channel's date-specific endpoint directly.
    epgpw_missing_channels = {
        "gma7": "575517",
        "gma_life_tv_410427": "410427",
        "gma_news_tv_410428": "410428",
        "kapamilya_channel": "575514",
        "solar_flix": "575515",
        "pbo": "575516",
    }
    for target_id, source_id in epgpw_missing_channels.items():
        try:
            count = refresh_epgpw_date_channel(current, target_id, source_id)
            applied_targets.add(target_id)
            print(f"{target_id}: refreshed {count} entries from dated EPG.PW channel {source_id}.")
        except Exception as epgpw_exc:
            print(f"{target_id}: dated EPG.PW channel {source_id} unavailable/incomplete; keeping current schedule: {epgpw_exc}")

    # FreeEPG is a secondary source for channels missing from the old EPG.PW
    # all-channel feed. Match by its documented XMLTV channel identifiers.
    freeepg_targets = {
        "GMATV.ph": "gma7",
        "GMALifeTV.ph": "gma_life_tv_410427",
        "GMANewsTV.ph": "gma_news_tv_410428",
        "KapamilyaChannel.ph": "kapamilya_channel",
        "SolarFlix.ph": "solar_flix",
        "PBO.ph": "pbo",
    }
    try:
        freeepg_counts = refresh_freeepg_channels(current, freeepg_targets)
        applied_targets.update(target for target, count in freeepg_counts.items() if count >= 8)
    except Exception as freeepg_exc:
        print(f"FreeEPG Philippines feed unavailable; retained existing schedules for the six missing channels: {freeepg_exc}")

    # Secondary combined-EPG source for GMA News, GMA Pinoy TV and GMA Life TV.
    try:
        alternate_counts = refresh_allepgneedko_gma_channels(current)
        applied_targets.update(target for target, count in alternate_counts.items() if count >= 8)
    except Exception as alternate_exc:
        print(f"Combined PH EPG source unavailable; retained current GMA schedules: {alternate_exc}")

    # Keep XMLTV programme rows chronological for IPTV clients.
    programme_rows = list(current.findall("programme"))
    for program in programme_rows:
        current.remove(program)
    programme_rows.sort(key=lambda program: program.get("start", ""))
    current.extend(programme_rows)

    current.set("generator-info-name", "Pinas EPG - refreshed every 8 hours; incremental merge; America/Los_Angeles")
    ET.indent(current, space="  ")
    output = ET.tostring(current, encoding="utf-8", xml_declaration=True)
    with open(TARGET, "wb") as f:
        f.write(output)

    print(f"General channels matched: {len(matched)}; future programmes loaded: {total_new}.")
    for target_id in ALIASES:
        report_channel_gaps(current, target_id)
    for target_id in ALIASES:
        print(f"{target_id}: {'updated' if target_id in applied_targets else 'kept existing schedule'}")

if __name__ == "__main__":
    main()

# Review-run trigger: execute the existing refresh on this isolated review branch.
