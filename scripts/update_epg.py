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
    "gma": ["GMA 7", "GMA", "GMA-7"],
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


def parse_clickthecity_text(raw):
    """Extract the date and programme starts from ClickTheCity text/HTML/Markdown."""
    text = unescape(raw or "")
    text = re.sub(r"(?i)<br\s*/?>|</(?:li|p|h[1-6]|tr|section|article|div)>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text).replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    date_match = re.search(
        r"Complete TV schedule and programming guide for\s+"
        r"([A-Za-z]+\s+\d{1,2}),?\s*(\d{4})", text, re.I
    ) or re.search(r"\b([A-Za-z]+\s+\d{1,2}),\s*(\d{4})\b", text, re.I)
    schedule_date = None
    if date_match:
        schedule_date = datetime.strptime(
            f"{date_match.group(1)} {date_match.group(2)}", "%B %d %Y"
        ).date()
    entries = []
    row_re = re.compile(
        r"^\s*(?:[-*]\s*|\d+[.)]\s*)?"
        r"(\d{1,2}:\d{2}\s*[AP]M)\s*[–—-]\s*(.*?)\s*$", re.I
    )
    for line in text.splitlines():
        match = row_re.match(line.strip())
        if match:
            title = re.sub(r"\s+", " ", match.group(2)).strip(" .")
            title = re.sub(r"\s*\[[^\]]+\]\s*$", "", title).strip()
            if title and not title.lower().startswith("view full"):
                entries.append((match.group(1), title))
    time_line_re = re.compile(
        r"^\s*(\d{1,2}:\d{2}\s*[AP]M)\s*[•|]\s*"
        r"(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s*)?"
        r"[A-Za-z]+\s+\d{1,2}(?:,?\s*\d{4})?\s*$", re.I
    )
    lines = [line.strip() for line in text.splitlines()]
    heading_re = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$")
    for index, line in enumerate(lines):
        heading = heading_re.match(line)
        if heading:
            title = re.sub(r"\s+", " ", heading.group(1)).strip()
            for following in lines[index + 1:index + 4]:
                time_match = time_line_re.match(following)
                if time_match:
                    if title and title.lower() not in {"today's programs", "today’s programs"}:
                        entries.append((time_match.group(1), title))
                    break
        elif index + 1 < len(lines) and time_line_re.match(lines[index + 1]):
            title = re.sub(r"\s+", " ", line).strip(" #")
            if title and title.lower() not in {
                "today's programs", "today’s programs", "home", "tv", "tv schedule"
            } and len(title) < 140:
                entries.append((time_line_re.match(lines[index + 1]).group(1), title))
    # ClickTheCity sometimes repeats a time slot with different DOM representations.
    # Keep one best title per start time instead of rejecting the entire channel.
    by_time = {}
    for time_text, title in entries:
        key = time_text.upper().replace(" ", "")
        previous = by_time.get(key)
        if previous is None or len(title.strip()) > len(previous[1].strip()):
            by_time[key] = (time_text, title)
    return schedule_date, list(by_time.values()), text


def _fetch_clickthecity_browser_text(url):
    """Render ClickTheCity with Chromium when static HTML/reader output is incomplete."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is not installed; JS-render fallback unavailable") from exc
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(
                locale="en-US", timezone_id="Asia/Manila",
                user_agent=(
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                ),
            )
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
            page.wait_for_timeout(2500)
            return page.locator("body").inner_text(timeout=15000)
        finally:
            browser.close()


def clickthecity_schedule(url, minimum_rows=8):
    """Fetch a dated, complete ClickTheCity schedule; use Chromium for JS-loaded rows."""
    manila_today = datetime.now(ZoneInfo("Asia/Manila")).date()
    candidates = [
        "https://r.jina.ai/http://" + url.removeprefix("https://").removeprefix("http://"),
        url,
    ]
    if "www.clickthecity.com" in url:
        candidates.append(url.replace("www.clickthecity.com", "beta.clickthecity.com"))
    best = (None, [], "")
    fetch_errors = []
    for candidate in candidates:
        try:
            req = Request(candidate, headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                ),
                "Accept": "text/plain,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://www.google.com/",
            })
            with urlopen(req, timeout=45) as response:
                raw = response.read().decode("utf-8", errors="replace")
            day, entries, text = parse_clickthecity_text(raw)
            if len(entries) > len(best[1]) or (len(entries) == len(best[1]) and day == manila_today):
                best = (day, entries, text)
            if len(entries) >= minimum_rows and day == manila_today:
                break
        except Exception as exc:
            fetch_errors.append(f"{candidate}: {exc}")
    if len(best[1]) < minimum_rows or best[0] != manila_today:
        try:
            rendered = _fetch_clickthecity_browser_text(url)
            day, entries, text = parse_clickthecity_text(rendered)
            if len(entries) > len(best[1]) or (len(entries) == len(best[1]) and day == manila_today):
                best = (day, entries, text)
        except Exception as exc:
            fetch_errors.append(f"browser render: {exc}")
    schedule_date, entries, page_text = best
    if not entries or schedule_date is None:
        preview = re.sub(r"\s+", " ", page_text)[:240]
        raise RuntimeError(
            f"ClickTheCity did not return a dated programme schedule "
            f"(parsed {len(entries)} rows). {preview}. " + "; ".join(fetch_errors[-3:])
        )
    if schedule_date != manila_today:
        raise RuntimeError(
            f"ClickTheCity schedule is dated {schedule_date}; current Manila date "
            f"is {manila_today}; refusing stale/future data."
        )
    if len(entries) < minimum_rows:
        preview = re.sub(r"\s+", " ", page_text)[:240]
        raise RuntimeError(
            f"ClickTheCity returned only {len(entries)} rows (need {minimum_rows}); "
            f"refusing partial schedule. {preview}. " + "; ".join(fetch_errors[-3:])
        )
    la_entries = []
    for time_text, title in entries:
        local_time = datetime.strptime(time_text.upper().replace(" ", ""), "%I:%M%p").time()
        manila = datetime.combine(schedule_date, local_time).replace(tzinfo=ZoneInfo("Asia/Manila"))
        la_entries.append((manila.astimezone(LA), title))
    la_entries.sort(key=lambda item: item[0])
    if any(b[0] <= a[0] for a, b in zip(la_entries, la_entries[1:])):
        raise RuntimeError("ClickTheCity returned duplicate or non-increasing programme times.")
    # Long intervals between listed starts may be movies or special events.
    # Their stop is assigned from the next verified programme start.
    return la_entries


def replace_authoritative_window(root, channel_id, new_rows, window_start, window_stop):
    """Replace only the interval covered by a complete authoritative source."""
    removed = trimmed = 0
    for old in list(root.findall(f"programme[@channel='{channel_id}']")):
        old_start, old_stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
        if not old_start or not old_stop or old_stop <= window_start or old_start >= window_stop:
            continue
        root.remove(old)
        removed += 1
        if old_start < window_start:
            left = ET.fromstring(ET.tostring(old, encoding="utf-8"))
            left.set("stop", fmt_dt(window_start))
            root.append(left)
            trimmed += 1
        if old_stop > window_stop:
            right = ET.fromstring(ET.tostring(old, encoding="utf-8"))
            right.set("start", fmt_dt(window_stop))
            root.append(right)
            trimmed += 1
    root.extend(new_rows)
    return removed, trimmed, len(new_rows)


def replace_clickthecity_channel(root, channel_id, url, minimum_rows=8):
    """Replace stale overlapping listings only after a complete dated source is parsed."""
    entries = clickthecity_schedule(url, minimum_rows=minimum_rows)
    new_rows = []
    for index, (start, title) in enumerate(entries):
        stop = entries[index + 1][0] if index + 1 < len(entries) else start + timedelta(hours=2)
        if stop <= start:
            raise RuntimeError(f"{channel_id}: invalid inferred stop for {title!r}")
        program = ET.Element("programme", {
            "channel": channel_id, "start": fmt_dt(start), "stop": fmt_dt(stop)
        })
        ET.SubElement(program, "title", {"lang": "en"}).text = title
        ET.SubElement(program, "desc").text = (
            "ClickTheCity schedule; Philippine time converted to America/Los_Angeles; "
            "stop time inferred from the next listed programme start."
        )
        new_rows.append(program)
    window_start = parse_dt(new_rows[0].get("start"))
    window_stop = parse_dt(new_rows[-1].get("stop"))
    removed, trimmed, added = replace_authoritative_window(
        root, channel_id, new_rows, window_start, window_stop
    )
    print(
        f"{channel_id}: ClickTheCity replaced {added} programmes in its verified window; "
        f"removed {removed} stale overlaps and preserved {trimmed} out-of-window fragments."
    )
    return len(entries)


def refresh_epgpw_date_channel(
    root, target_channel_id, source_channel_id,
    source_timezone="Asia/Manila", days=2,
):
    """Refresh a channel from EPG.PW's normal rolling XML feed.

    The date-filtered API request returned empty XML for valid channels in live
    runs. The channel endpoint already returns a rolling schedule and carries
    explicit XMLTV timezone offsets, so parse those timestamps directly.
    """
    url = f"https://www.epg.pw/api/epg.xml?channel_id={source_channel_id}"
    req = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
    with urlopen(req, timeout=90) as response:
        feed = ET.fromstring(response.read())

    rows = []
    now_local = datetime.now(timezone.utc).astimezone(LA)
    horizon_local = now_local + timedelta(days=max(days, 2))
    for program in feed.findall("programme"):
        start = parse_dt(program.get("start"))
        stop = parse_dt(program.get("stop"))
        title = " ".join((program.findtext("title") or "").split())
        if not title or not start or not stop or stop <= start:
            continue
        if stop <= now_local or start >= horizon_local:
            continue
        program.set("channel", target_channel_id)
        program.set("start", fmt_dt(start))
        program.set("stop", fmt_dt(stop))
        rows.append(program)

    unique = {}
    for program in rows:
        title = " ".join((program.findtext("title") or "").split())
        unique[(program.get("start"), program.get("stop"), title.casefold())] = program
    rows = sorted(unique.values(), key=lambda p: p.get("start", ""))
    if len(rows) < 8:
        raise RuntimeError(
            f"EPG.PW channel {source_channel_id} returned only {len(rows)} future programmes"
        )

    added, replaced, skipped = merge_new_programmes(root, target_channel_id, rows)
    print(
        f"{target_channel_id}: rolling EPG.PW feed {source_channel_id} merged "
        f"{len(rows)} programmes (added {added}, corrected {replaced}, skipped {skipped})."
    )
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
            ("gma", "https://www.clickthecity.com/tv/channels/gma"),
        ):
            try:
                count = replace_clickthecity_channel(current, channel_id, url, minimum_rows=4)
                applied_targets.add(channel_id)
                print(f"{channel_id}: refreshed {count} ClickTheCity programmes.")
            except Exception as click_exc:
                print(f"{channel_id}: ClickTheCity page unavailable/stale/incomplete; keeping existing schedule: {click_exc}")

    # EPG.PW now exposes dated schedules for several channels that were
    # previously empty. Query each channel's date-specific endpoint directly.
    # EPG.PW's date parameter is interpreted in the channel page's configured
    # schedule timezone, not the viewer's Los Angeles timezone. Querying every
    # source as Asia/Manila shifted several channels onto the wrong calendar day.
    epgpw_missing_channels = {
        "gma": ("575517", "America/Chicago"),
        "gma_life_tv_410427": ("410427", "Asia/Manila"),
        "gma_news_tv_410428": ("410428", "Asia/Manila"),
        "kapamilya_channel": ("575514", "Asia/Taipei"),
        "solar_flix": ("575515", "America/Chicago"),
        "pbo": ("575516", "America/Chicago"),
        "gtv": ("575520", "America/Chicago"),
        "viva_cinema": ("575519", "America/Chicago"),
    }
    for target_id, (source_id, source_timezone) in epgpw_missing_channels.items():
        try:
            count = refresh_epgpw_date_channel(
                current, target_id, source_id, source_timezone=source_timezone
            )
            applied_targets.add(target_id)
            print(f"{target_id}: refreshed {count} entries from dated EPG.PW channel {source_id}.")
        except Exception as epgpw_exc:
            print(f"{target_id}: dated EPG.PW channel {source_id} unavailable/incomplete; keeping current schedule: {epgpw_exc}")

    # FreeEPG is a secondary source for channels missing from the old EPG.PW
    # all-channel feed. Match by its documented XMLTV channel identifiers.
    freeepg_targets = {
        "GMATV.ph": "gma",
        "GMALifeTV.ph": "gma_life_tv_410427",
        "GMANewsTV.ph": "gma_news_tv_410428",
        "KapamilyaChannel.ph": "kapamilya_channel",
        "SolarFlix.ph": "solar_flix",
        "PBO.ph": "pbo",
        "GTV.ph": "gtv",
        "VivaCinema.ph": "viva_cinema",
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
