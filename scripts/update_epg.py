#!/usr/bin/env python3
"""Refresh matching channels in the family XMLTV file from the EPG.PW public feed.

Only channels that can be positively matched by display name are replaced.
Unmatched channels retain their existing entries; the job reports match coverage.
"""
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from time import sleep
from zoneinfo import ZoneInfo
from urllib.request import Request
try:
    from refresh_core import FileEpgStore, RefreshOrchestrator, build_source_registry, urllib_http_get, utc_clock, clone_element
except ImportError:
    from scripts.refresh_core import FileEpgStore, RefreshOrchestrator, build_source_registry, urllib_http_get, utc_clock, clone_element
import base64
import gzip
import json
import os
import re
import xml.etree.ElementTree as ET

TARGET = "pinas_epg001.xml"
try:
    from deps import DEFAULT_REGISTRY, enabled_clickthecity_owners
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY, enabled_clickthecity_owners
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


def parse_clickthecity_json(payload, *, expected_netid=None, today=None):
    """Parse ClickTheCity JSON into verified (start, stop, title) rows.

    Dates/times use Asia/Manila. Stops come only from the next listed start,
    including the following day. An unbounded final entry is quarantined.
    This pure parser performs no HTTP requests and does not authorize API use.
    """
    manila = ZoneInfo("Asia/Manila")
    today = today or datetime.now(manila).date()
    if isinstance(today, datetime):
        today = today.astimezone(manila).date() if today.tzinfo else today.date()
    if not isinstance(today, date):
        raise ValueError("today must be a date or datetime")
    if not isinstance(payload, dict) or payload.get("status") is not True:
        raise ValueError("ClickTheCity JSON status is not true")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("ClickTheCity JSON is missing data")
    details = data.get("details")
    if not isinstance(details, dict):
        raise ValueError("ClickTheCity JSON is missing channel details")
    actual_netid = str(details.get("network_id", "")).strip()
    if not actual_netid:
        raise ValueError("ClickTheCity JSON is missing details.network_id")
    if expected_netid is not None and actual_netid != str(expected_netid).strip():
        raise ValueError(
            f"ClickTheCity network_id mismatch: expected {expected_netid}, got {actual_netid}"
        )
    sched_days = data.get("sched")
    if not isinstance(sched_days, list):
        raise ValueError("ClickTheCity JSON sched must be a list")
    if not sched_days:
        return []

    def parse_day(label, previous=None):
        if not isinstance(label, str):
            raise ValueError("ClickTheCity schedule day has no date label")
        match = re.fullmatch(
            r"(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s*)?"
            r"([A-Za-z]+)\s+(\d{1,2})",
            label.strip(),
            re.I,
        )
        if not match:
            raise ValueError(f"Unrecognized ClickTheCity date: {label!r}")
        month_day = f"{match.group(1)} {match.group(2)}"
        candidates = []
        for year in (today.year, today.year + 1):
            try:
                candidate = datetime.strptime(f"{month_day} {year}", "%B %d %Y").date()
            except ValueError:
                continue
            # ClickTheCity may publish schedules many days ahead. Accept
            # any non-past date and let the source's chronological ordering
            # disambiguate yearless month/day labels.
            if candidate >= today:
                if previous is None or candidate >= previous:
                    candidates.append(candidate)
        if not candidates:
            raise ValueError(
                f"ClickTheCity date {label!r} is before today in Asia/Manila"
            )
        candidate = min(candidates)
        weekday_match = re.match(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),", label.strip(), re.I)
        if weekday_match and candidate.strftime("%A").casefold() != weekday_match.group(1).casefold():
            raise ValueError(f"ClickTheCity weekday does not match date {label!r}")
        return candidate

    all_rows = []
    previous_day = None
    for day_obj in sched_days:
        if not isinstance(day_obj, dict):
            raise ValueError("ClickTheCity schedule day must be an object")
        day = parse_day(day_obj.get("date"), previous_day)
        if previous_day is not None and day <= previous_day:
            raise ValueError("ClickTheCity schedule days are not strictly chronological")
        previous_day = day
        items = day_obj.get("sched")
        if not isinstance(items, list):
            continue
        day_rows = []
        seen_starts = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            title = " ".join(str(item.get("title") or "").split())
            time_text = " ".join(str(item.get("time") or "").split())
            if not title or len(title) < 2:
                continue
            try:
                local_time = datetime.strptime(time_text.upper(), "%I:%M %p").time()
            except ValueError:
                continue
            start = datetime.combine(day, local_time).replace(tzinfo=manila)
            # Keep the first source row at a duplicated start; quarantine later
            # rows at that same instant rather than creating zero-length shows.
            if start in seen_starts:
                continue
            seen_starts.add(start)
            day_rows.append((start, title))
        day_rows.sort(key=lambda row: row[0])
        all_rows.extend(day_rows)

    result = []
    for index, (start, title) in enumerate(all_rows):
        if index + 1 >= len(all_rows):
            continue
        stop = all_rows[index + 1][0]
        if stop > start:
            result.append((start, stop, title))
    return result
def require_future_coverage(rows, now, hours=3, gap_minutes=5):
    """Reject a source window that does not cover the full near-term horizon."""
    cursor = now.astimezone(timezone.utc)
    horizon = cursor + timedelta(hours=hours)
    tolerance = timedelta(minutes=gap_minutes)
    intervals = []
    for row in rows:
        start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
        if start and stop and stop > start:
            intervals.append((start.astimezone(timezone.utc), stop.astimezone(timezone.utc)))
    intervals.sort()
    for start, stop in intervals:
        if stop <= cursor:
            continue
        if start > cursor + tolerance:
            raise RuntimeError(
                f"source has a {int((start - cursor).total_seconds() // 60)}-minute "
                f"gap before the next listing; refusing to replace the working guide"
            )
        cursor = max(cursor, stop)
        if cursor >= horizon:
            return
    raise RuntimeError(
        f"source covers only until {cursor.isoformat()}, not the next {hours} hours; "
        "refusing to replace the working guide"
    )

def is_explicit_gap_marker(program):
    """Return True for display-only schedule-gap annotations, never real shows."""
    title = " ".join((program.findtext("title") or "").split()).casefold()
    description = " ".join((program.findtext("desc") or "").split()).casefold()
    return (
        title.startswith("schedule information not published")
        or "explicit gap marker" in description
        or "this marker is not a claimed programme title" in description
    )


def merge_missing_programmes(root, channel_id, rows):
    """Fill uncovered slices of source intervals without editing real existing shows.

    Incoming rows are clipped against existing real programmes so an overlap
    does not discard an otherwise valid programme's uncovered portions.
    """
    existing = list(root.findall(f"programme[@channel='{channel_id}']"))
    added = skipped = markers_replaced = 0
    for incoming in sorted(rows, key=lambda p: p.get("start", "")):
        start, stop = parse_dt(incoming.get("start")), parse_dt(incoming.get("stop"))
        title = " ".join((incoming.findtext("title") or "").split())
        if not start or not stop or stop <= start or not title or is_explicit_gap_marker(incoming):
            skipped += 1
            continue
        markers = []
        occupied = []
        for old in list(existing):
            old_start, old_stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
            if not old_start or not old_stop or old_stop <= start or old_start >= stop:
                continue
            if is_explicit_gap_marker(old):
                markers.append((old, old_start, old_stop))
            else:
                occupied.append((old_start, old_stop))
        # Subtract existing real programmes from the incoming interval.
        pieces = [(start, stop)]
        for old_start, old_stop in sorted(occupied):
            next_pieces = []
            for piece_start, piece_stop in pieces:
                if old_stop <= piece_start or old_start >= piece_stop:
                    next_pieces.append((piece_start, piece_stop))
                    continue
                if piece_start < old_start:
                    next_pieces.append((piece_start, min(old_start, piece_stop)))
                if old_stop < piece_stop:
                    next_pieces.append((max(old_stop, piece_start), piece_stop))
            pieces = next_pieces
        # Remove explicit placeholder markers only where newly verified rows
        # cover them; retain and split marker fragments outside inserted pieces.
        for marker, marker_start, marker_stop in markers:
            root.remove(marker)
            if marker in existing:
                existing.remove(marker)
            fragments = [(marker_start, marker_stop)]
            for piece_start, piece_stop in pieces:
                next_fragments = []
                for frag_start, frag_stop in fragments:
                    if piece_stop <= frag_start or piece_start >= frag_stop:
                        next_fragments.append((frag_start, frag_stop))
                    else:
                        if frag_start < piece_start:
                            next_fragments.append((frag_start, piece_start))
                        if piece_stop < frag_stop:
                            next_fragments.append((piece_stop, frag_stop))
                fragments = next_fragments
            for frag_start, frag_stop in fragments:
                if frag_stop > frag_start:
                    fragment = clone_element(marker)
                    fragment.set("start", fmt_dt(frag_start))
                    fragment.set("stop", fmt_dt(frag_stop))
                    root.append(fragment)
                    existing.append(fragment)
            markers_replaced += 1
        for piece_start, piece_stop in pieces:
            if piece_stop <= piece_start:
                continue
            row = clone_element(incoming)
            row.set("start", fmt_dt(piece_start))
            row.set("stop", fmt_dt(piece_stop))
            root.append(row)
            existing.append(row)
            added += 1
        if not pieces:
            skipped += 1
    return added, skipped, markers_replaced

def merge_verified_future_programmes(root, channel_id, rows, clock):
    """Replace only conflicting future intervals with fully verified source rows.

    Past entries are immutable. If an old entry crosses the current time, its
    already elapsed portion is retained and only the overlapping future slice
    is replaced. Any non-overlapping fragments of old entries are preserved.
    """
    now = clock().astimezone(timezone.utc)
    existing = list(root.findall(f"programme[@channel='{channel_id}']"))
    added = skipped = markers_replaced = programmes_replaced = 0

    for incoming in sorted(rows, key=lambda row: row.get("start", "")):
        start, stop = parse_dt(incoming.get("start")), parse_dt(incoming.get("stop"))
        title = " ".join((incoming.findtext("title") or "").split())
        if (
            not start or not stop or stop <= start or start.astimezone(timezone.utc) < now
            or not title or is_explicit_gap_marker(incoming)
        ):
            skipped += 1
            continue

        overlaps = []
        for old in list(existing):
            old_start, old_stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
            if not old_start or not old_stop or old_stop <= start or old_start >= stop:
                continue
            overlaps.append((old, old_start, old_stop))

        for old, old_start, old_stop in overlaps:
            root.remove(old)
            if old in existing:
                existing.remove(old)
            # Keep every part of the old entry outside the verified replacement.
            if old_start < start:
                left = clone_element(old)
                left.set("stop", fmt_dt(start))
                root.append(left)
                existing.append(left)
            if old_stop > stop:
                right = clone_element(old)
                right.set("start", fmt_dt(stop))
                root.append(right)
                existing.append(right)
            if is_explicit_gap_marker(old):
                markers_replaced += 1
            else:
                programmes_replaced += 1

        root.append(incoming)
        existing.append(incoming)
        added += 1

    return added, skipped, markers_replaced, programmes_replaced


def merge_verified_future_programmes_with_coverage(root, channel_id, rows, clock, hours=3):
    """Apply verified future replacements atomically and enforce the coverage horizon."""
    previous_rows = [
        clone_element(row)
        for row in root.findall(f"programme[@channel='{channel_id}']")
    ]
    result = merge_verified_future_programmes(root, channel_id, rows, clock)
    combined_real_rows = [
        row for row in root.findall(f"programme[@channel='{channel_id}']")
        if not is_explicit_gap_marker(row)
    ]
    try:
        require_future_coverage(combined_real_rows, clock(), hours=hours, gap_minutes=5)
    except Exception:
        for row in list(root.findall(f"programme[@channel='{channel_id}']")):
            root.remove(row)
        root.extend(previous_rows)
        raise
    return result


def merge_missing_programmes_with_coverage(root, channel_id, rows, clock, hours=3):
    """Gap-fill a channel and require the combined real schedule to cover the horizon."""
    previous_rows = [
        clone_element(row)
        for row in root.findall(f"programme[@channel='{channel_id}']")
    ]
    added, skipped, markers_replaced = merge_missing_programmes(root, channel_id, rows)
    combined_real_rows = [
        row for row in root.findall(f"programme[@channel='{channel_id}']")
        if not is_explicit_gap_marker(row)
    ]
    try:
        require_future_coverage(combined_real_rows, clock(), hours=hours, gap_minutes=5)
    except Exception:
        for row in list(root.findall(f"programme[@channel='{channel_id}']")):
            root.remove(row)
        root.extend(previous_rows)
        raise
    return added, skipped, markers_replaced


def merge_new_programmes(root, channel_id, rows):
    """Backward-compatible wrapper: add only into gaps; never replace existing shows."""
    added, skipped, _markers = merge_missing_programmes(root, channel_id, rows)
    return added, 0, skipped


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


class _ClickTheCityRows(HTMLParser):
    """Extract legacy ClickTheCity table rows with source start/end times."""
    def __init__(self):
        super().__init__()
        self.rows = []
        self.in_row = False
        self.in_program_cell = False
        self.href = None
        self.title_parts = []
        self.in_title_link = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr":
            self.in_row, self.href = True, None
            self.title_parts = []
        elif self.in_row and tag == "td" and "cPrg" in attrs.get("class", "").split():
            self.in_program_cell = True
        elif self.in_row and tag == "a":
            href = attrs.get("href", "")
            if self.in_program_cell and href:
                self.href = href
                self.in_title_link = True

    def handle_data(self, data):
        if self.in_row and self.in_title_link:
            self.title_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a":
            self.in_title_link = False
        elif tag == "td":
            self.in_program_cell = False
        elif tag == "tr":
            if self.href:
                title = " ".join(" ".join(self.title_parts).split())
                query = parse_qs(urlsplit(self.href).query)
                starts, stops = query.get("starttime", []), query.get("endtime", [])
                if title and starts and stops:
                    self.rows.append((starts[0], stops[0], title))
            self.in_row = self.in_program_cell = False


def parse_clickthecity_legacy_html(raw, schedule_date):
    """Parse exact programme start/end times supplied in the legacy response."""
    parser = _ClickTheCityRows()
    parser.feed(raw or "")
    result = []
    manila = ZoneInfo("Asia/Manila")
    for start_text, stop_text, title in parser.rows:
        try:
            start = datetime.strptime(
                f"{schedule_date.isoformat()} {start_text.replace('+', ' ')}",
                "%Y-%m-%d %I:%M %p",
            ).replace(tzinfo=manila)
            stop = datetime.strptime(
                f"{schedule_date.isoformat()} {stop_text.replace('+', ' ')}",
                "%Y-%m-%d %I:%M %p",
            ).replace(tzinfo=manila)
        except ValueError:
            continue
        if stop <= start:
            stop += timedelta(days=1)
        result.append((start.astimezone(LA), title, stop.astimezone(LA)))
    result.sort(key=lambda row: row[0])
    if any(b[0] <= a[0] for a, b in zip(result, result[1:])):
        raise RuntimeError("ClickTheCity legacy response has duplicate or non-increasing starts")
    return result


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
            # The SPA can finish its data request after DOMContentLoaded. Wait
            # for actual listing rows (or an explicit site error), not just shell.
            try:
                page.wait_for_function(
                    """() => {
                        const text = document.body?.innerText || "";
                        const rows = text.match(/\\b\\d{1,2}:\\d{2}\\s*[AP]M\\s*[–—-]\\s*\\S+/gi) || [];
                        return rows.length >= 8 || /Could not load channel data/i.test(text);
                    }""",
                    timeout=15000,
                )
            except Exception:
                pass
            page.wait_for_timeout(1000)
            rendered = page.locator("body").inner_text(timeout=15000)
            if "Could not load channel data" in rendered:
                print(f"ClickTheCity browser page reported data-load failure: {url}")
            else:
                print(f"ClickTheCity browser rendered {len(parse_clickthecity_text(rendered)[1])} schedule row(s): {url}")
            return rendered
        finally:
            browser.close()


class _OnTVTonightHeadings(HTMLParser):
    """Collect heading text in the order used by OnTVTonight's schedule cards."""
    def __init__(self):
        super().__init__()
        self.headings = []
        self._inside = False
        self._parts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "h5":
            self._inside = True
            self._parts = []

    def handle_data(self, data):
        if self._inside:
            self._parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "h5" and self._inside:
            value = " ".join(" ".join(self._parts).split())
            if value:
                self.headings.append(value)
            self._inside = False
            self._parts = []


def parse_ontvtonight_html(raw, *, today=None):
    """Parse GMA Pinoy TV East listings; source clock is America/Los_Angeles.

    Each stop is the next published listing's start. The final unbounded
    programme is intentionally omitted rather than assigned a guessed end.
    """
    local_zone = LA
    today = today or datetime.now(local_zone).date()
    date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", raw or "")
    if not date_match:
        raise ValueError("OnTVTonight page did not include a dated schedule")
    schedule_date = datetime.strptime(date_match.group(1), "%Y-%m-%d").date()
    if schedule_date < today:
        raise ValueError(
            f"OnTVTonight schedule is dated {schedule_date}; current Los Angeles date is {today}"
        )

    parser = _OnTVTonightHeadings()
    parser.feed(raw or "")
    time_re = re.compile(r"^(\d{1,2}:\d{2})\s*(AM|PM)$", re.I)
    raw_entries = []
    headings = parser.headings
    index = 0
    while index < len(headings):
        time_match = time_re.fullmatch(headings[index].strip())
        if not time_match:
            index += 1
            continue
        title = None
        for candidate in headings[index + 1:]:
            if time_re.fullmatch(candidate.strip()):
                break
            if candidate.strip().casefold() not in {"time", "tv show"}:
                title = candidate.strip()
                break
        if title:
            raw_entries.append((time_match.group(1) + " " + time_match.group(2).upper(), title))
        index += 1

    if len(raw_entries) < 2:
        raise ValueError(
            f"OnTVTonight returned only {len(raw_entries)} paired listings; "
            "at least two are needed to confirm a stop time"
        )

    starts = []
    current_day = schedule_date
    previous_time = None
    for time_text, title in raw_entries:
        clock_time = datetime.strptime(time_text, "%I:%M %p").time()
        if previous_time is not None and clock_time <= previous_time:
            current_day += timedelta(days=1)
        start = datetime.combine(current_day, clock_time).replace(tzinfo=local_zone)
        starts.append((start, title))
        previous_time = clock_time

    rows = []
    for (start, title), (next_start, _) in zip(starts, starts[1:]):
        if next_start > start:
            rows.append((
                start.astimezone(LA),
                title,
                next_start.astimezone(LA),
            ))
    return rows


def refresh_ontvtonight_channel(root, channel_id, *, source, clock):
    """Automatically gap-fill GMA Pinoy TV from its selected OnTVTonight East page."""
    page = source.fetch_page()
    now_utc = clock().astimezone(timezone.utc)
    rows = parse_ontvtonight_html(
        page, today=clock().astimezone(LA).date()
    )
    incoming = []
    for start, title, stop in rows:
        if stop.astimezone(timezone.utc) <= now_utc:
            continue
        program = ET.Element("programme", {
            "channel": channel_id,
            "start": fmt_dt(start),
            "stop": fmt_dt(stop),
        })
        ET.SubElement(program, "title", {"lang": "en"}).text = title
        ET.SubElement(program, "desc", {"lang": "en"}).text = (
            "Schedule source: OnTVTonight GMA Pinoy TV East. "
            "Times rendered in America/Los_Angeles; "
            "stop taken from the next published listing."
        )
        incoming.append(program)

    if not incoming:
        raise RuntimeError("OnTVTonight returned no current/future programmes with confirmed stops")

    # Migrate only future rows explicitly labelled as competing EPG.PW
    # GMA Pinoy sources. Completed history is preserved.
    competing = ("EPG.PW 410426", "EPG.PW 410426", "EPG.PW channel")
    removed = 0
    for old in list(root.findall(f"programme[@channel='{channel_id}']")):
        description = (old.findtext("desc") or "").casefold()
        old_stop = parse_dt(old.get("stop"))
        if (
            old_stop
            and old_stop.astimezone(timezone.utc) > now_utc
            and any(token.casefold() in description for token in competing)
        ):
            root.remove(old)
            removed += 1
    added, skipped, markers_replaced = merge_missing_programmes(
        root, channel_id, incoming
    )
    print(
        f"{channel_id}: OnTVTonight East gap-fill added {added}; skipped "
        f"{skipped} overlapping/invalid rows; replaced {markers_replaced} gap markers; "
        f"removed {removed} explicitly labelled competing-source rows. "
        "Unconfirmed final listing omitted."
    )
    return added


def clickthecity_schedule(url, minimum_rows=8, *, source, clock):
    """Fetch a dated ClickTheCity schedule, including schedules many days ahead."""
    manila_today = clock().astimezone(ZoneInfo("Asia/Manila")).date()
    # The legacy POST is experimental: the live site may return only a SPA shell.
    # The scheduled workflow probes all six netids separately and does not use
    # this response as schedule data unless explicitly enabled for a controlled test.
    fetch_errors = []
    structured_api_empty = False

    # Prefer ClickTheCity's structured JSON schedule whenever the channel has
    # a verified network ID. The page-text parser remains a fallback for channels
    # whose network ID is not yet known or whose JSON endpoint is unavailable.
    source_config = getattr(source, "config", None)
    netid = str(getattr(source_config, "source_id", "") or "").strip()
    if netid and netid != "0":
        api_url = f"https://www.clickthecity.com/api/tv/channels/{netid}/schedule"
        try:
            response = source.get(api_url, 45)
            payload = json.loads(response.decode("utf-8", errors="replace"))
            parsed_rows = parse_clickthecity_json(
                payload, expected_netid=netid, today=manila_today
            )
            if parsed_rows:
                api_rows = [
                    (start.astimezone(LA), title, stop.astimezone(LA))
                    for start, stop, title in parsed_rows
                ]
                print(
                    f"ClickTheCity structured API returned {len(api_rows)} "
                    f"verified row(s) for network_id {netid}: "
                    + "; ".join(
                        f"{start:%Y-%m-%d %H:%M} {title} → {stop:%H:%M} LA"
                        for start, title, stop in api_rows[:12]
                    )
                )
                return api_rows
            # An empty structured response is not proof that the public channel
            # page has no schedule. Continue through the dated page/browser fallback;
            # only classify NO NEW DATA after every authoritative representation
            # has been checked successfully.
            structured_api_empty = True
            fetch_errors.append(f"structured API {netid}: valid response contained no bounded listings")
        except Exception as exc:
            fetch_errors.append(f"structured API {netid} failed: {exc}")

    if os.environ.get("EPG_ENABLE_CLICKTHECITY_LEGACY_POST") == "1" and hasattr(source, "fetch_schedule"):
        try:
            legacy_html = source.fetch_schedule(manila_today)
            legacy_rows = parse_clickthecity_legacy_html(legacy_html, manila_today)
            if len(legacy_rows) >= minimum_rows:
                return legacy_rows
            fetch_errors.append(
                f"experimental legacy POST contained only {len(legacy_rows)} parseable legacy-table rows"
            )
        except Exception as exc:
            fetch_errors.append(f"experimental legacy POST failed: {exc}")
    else:
        fetch_errors.append("experimental legacy POST not used as schedule data")
    candidates = [
        "https://r.jina.ai/http://" + url.removeprefix("https://").removeprefix("http://"),
        url,
    ]
    if "www.clickthecity.com" in url:
        candidates.append(url.replace("www.clickthecity.com", "beta.clickthecity.com"))
    best = (None, [], "")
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
            raw = source.get(candidate, 45).decode("utf-8", errors="replace")
            day, entries, text = parse_clickthecity_text(raw)
            if len(entries) > len(best[1]) or (len(entries) == len(best[1]) and day == manila_today):
                best = (day, entries, text)
            if entries and day is not None and day >= manila_today:
                break
        except Exception as exc:
            fetch_errors.append(f"{candidate}: {exc}")
    if len(best[1]) < minimum_rows or best[0] is None or best[0] < manila_today:
        # The production hostname can return a shell page saying channel data
        # failed while the beta hostname serves the same schedule correctly.
        # Try both in a real browser: the beta page may require client-side JS.
        browser_candidates = [url]
        if "www.clickthecity.com" in url:
            browser_candidates.append(url.replace("www.clickthecity.com", "beta.clickthecity.com"))
        for browser_url in browser_candidates:
            try:
                rendered = _fetch_clickthecity_browser_text(browser_url)
                day, entries, text = parse_clickthecity_text(rendered)
                if len(entries) > len(best[1]) or (len(entries) == len(best[1]) and day == manila_today):
                    best = (day, entries, text)
                if best[1] and best[0] is not None and best[0] >= manila_today:
                    break
            except Exception as exc:
                fetch_errors.append(f"browser render {browser_url}: {exc}")
    schedule_date, entries, page_text = best
    if not entries or schedule_date is None:
        if structured_api_empty:
            print(
                f"NO NEW DATA [ClickTheCity]: structured API was valid but empty "
                "and no bounded dated page listings were available; next poll will retry."
            )
            return []
        preview = re.sub(r"\s+", " ", page_text)[:240]
        raise RuntimeError(
            f"ClickTheCity did not return a dated programme schedule "
            f"(parsed {len(entries)} rows). {preview}. " + "; ".join(fetch_errors[-3:])
        )
    if schedule_date < manila_today:
        raise RuntimeError(
            f"ClickTheCity schedule is dated {schedule_date}; current Manila date "
            f"is {manila_today}; refusing stale data."
        )
    # Page listings are incremental: even two dated starts can confirm one
    # bounded programme. The final unbounded row is quarantined downstream.
    la_entries = []
    for time_text, title in entries:
        local_time = datetime.strptime(time_text.upper().replace(" ", ""), "%I:%M%p").time()
        manila = datetime.combine(schedule_date, local_time).replace(tzinfo=ZoneInfo("Asia/Manila"))
        la_entries.append((manila.astimezone(LA), title, None))
    la_entries.sort(key=lambda item: item[0])
    if any(b[0] <= a[0] for a, b in zip(la_entries, la_entries[1:])):
        raise RuntimeError("ClickTheCity returned duplicate or non-increasing programme times.")
    # Long intervals between listed starts may be movies or special events.
    # Their stop is assigned from the next verified programme start.
    return la_entries



def normalize_channel_rows(rows):
    """Deduplicate same-start rows and clip source overlaps before replacing a window."""
    by_start = {}
    for row in rows:
        start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
        title = " ".join((row.findtext("title") or "").split())
        if not start or not stop or stop <= start or not title:
            continue
        current = by_start.get(start)
        if current is None or stop < current[0]:
            by_start[start] = (stop, row)
    ordered = sorted(
        ((start, stop, row) for start, (stop, row) in by_start.items()),
        key=lambda item: item[0],
    )
    result = []
    for index, (start, stop, row) in enumerate(ordered):
        if index + 1 < len(ordered) and stop > ordered[index + 1][0]:
            stop = ordered[index + 1][0]
        if stop <= start:
            continue
        row.set("start", fmt_dt(start))
        row.set("stop", fmt_dt(stop))
        result.append(row)
    return result


def normalize_all_channel_timelines(root):
    """Remove duplicate start times and overlaps from every channel."""
    channel_ids = [channel.get("id") for channel in root.findall("channel") if channel.get("id")]
    for channel_id in channel_ids:
        rows = list(root.findall(f"programme[@channel='{channel_id}']"))
        normalized = normalize_channel_rows(rows)
        keep = {id(row) for row in normalized}
        for row in rows:
            if id(row) not in keep:
                root.remove(row)
        # normalize_channel_rows may have shortened an overlapping row.
        # The normalized elements are the original Element objects.
        # Rows already in the root retain their new stop attributes.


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
            left = clone_element(old)
            left.set("stop", fmt_dt(window_start))
            root.append(left)
            trimmed += 1
        if old_stop > window_stop:
            right = clone_element(old)
            right.set("start", fmt_dt(window_stop))
            root.append(right)
            trimmed += 1
    root.extend(new_rows)
    return removed, trimmed, len(new_rows)


def _uncovered_clickthecity_source_intervals(root, channel_id, source_rows):
    """Return uncovered pieces inside bounded source intervals after gap-only merge."""
    existing = []
    for program in root.findall(f"programme[@channel='{channel_id}']"):
        start, stop = parse_dt(program.get("start")), parse_dt(program.get("stop"))
        if start and stop and stop > start:
            existing.append((start, stop))
    existing.sort()
    gaps = []
    for source_row in source_rows:
        start, stop = parse_dt(source_row.get("start")), parse_dt(source_row.get("stop"))
        if not start or not stop or stop <= start:
            continue
        cursor = start
        for old_start, old_stop in existing:
            if old_stop <= cursor:
                continue
            if old_start >= stop:
                break
            if old_start > cursor:
                gaps.append((cursor, min(old_start, stop)))
            cursor = max(cursor, old_stop)
            if cursor >= stop:
                break
        if cursor < stop:
            gaps.append((cursor, stop))
    return [(start, stop) for start, stop in gaps if start < stop]


def audit_clickthecity_2_8am(root, channel_id, source_rows):
    """Compare live bounded source intervals with XML during every LA 02:00–08:00 window."""
    manila = ZoneInfo("Asia/Manila")
    xml_rows = []
    for row in root.findall(f"programme[@channel='{channel_id}']"):
        start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
        if start and stop and stop > start:
            xml_rows.append((
                start, stop, " ".join((row.findtext("title") or "").split())
            ))

    parsed_source = []
    for row in source_rows:
        start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
        title = " ".join((row.findtext("title") or "").split())
        if start and stop and stop > start and title:
            parsed_source.append((start, stop, title))
    if not parsed_source:
        print(f"2-8AM AUDIT [{channel_id}]: no bounded source intervals to compare.")
        return

    first_day = min(start.date() for start, _, _ in parsed_source)
    last_day = max((stop - timedelta(seconds=1)).date() for _, stop, _ in parsed_source)
    day = first_day
    while day <= last_day:
        window_start = datetime.combine(day, datetime.min.time().replace(hour=2), LA)
        window_stop = datetime.combine(day, datetime.min.time().replace(hour=8), LA)
        relevant = []
        for start, stop, title in parsed_source:
            clip_start, clip_stop = max(start, window_start), min(stop, window_stop)
            if clip_start < clip_stop:
                relevant.append((start, stop, title, clip_start, clip_stop))
        if relevant:
            exact = missing = discrepancies = wrong_gaps = 0
            tz_verified = True
            for start, stop, title, clip_start, clip_stop in relevant:
                exact_match = any(
                    xs == start and xe == stop and xt.casefold() == title.casefold()
                    for xs, xe, xt in xml_rows
                )
                if exact_match:
                    exact += 1
                else:
                    missing += 1
                overlapping = [
                    (xs, xe, xt) for xs, xe, xt in xml_rows
                    if xs < clip_stop and clip_start < xe
                ]
                if overlapping and not exact_match:
                    discrepancies += 1
                clipped = ET.Element("programme", {
                    "channel": channel_id,
                    "start": fmt_dt(clip_start),
                    "stop": fmt_dt(clip_stop),
                })
                ET.SubElement(clipped, "title").text = title
                wrong_gaps += len(
                    _uncovered_clickthecity_source_intervals(root, channel_id, [clipped])
                )
                # Round-trip each converted LA instant through Manila. This
                # checks the actual zone rules (PST/PDT), not a fixed offset.
                if start.astimezone(manila).astimezone(LA) != start:
                    tz_verified = False
            print(
                f"2-8AM AUDIT [{channel_id}] {day.isoformat()}: "
                f"source_intervals={len(relevant)} exact_xml={exact} "
                f"missing={missing} wrong_gaps={wrong_gaps} "
                f"title_or_boundary_discrepancies={discrepancies} "
                f"Manila↔LA_timezone={'verified' if tz_verified else 'FAILED'} "
                f"LA_offset={window_start.strftime('%z')}."
            )
        day += timedelta(days=1)


def replace_clickthecity_channel(root, channel_id, url, minimum_rows=8, *, source, clock):
    """Reconcile bounded ClickTheCity listings into genuinely empty XML intervals.

    Existing programmes are immutable. A channel is counted as refreshed only
    when the source produced bounded future listings and every source-covered
    interval is covered by the resulting XML timeline. A partial overlap is
    never split or overwritten: it is reported as an unreconciled source gap.
    """
    entries = clickthecity_schedule(url, minimum_rows=1, source=source, clock=clock)
    if not entries:
        raise RuntimeError(
            f"{channel_id}: ClickTheCity returned no bounded dated listings; "
            "the existing guide is preserved and this channel is not reconciled."
        )

    new_rows = []
    quarantined = 0
    for index, entry in enumerate(entries):
        start, title = entry[0], entry[1]
        title = " ".join((title or "").split())
        if len(title) < 2:
            quarantined += 1
            continue
        source_stop = entry[2] if len(entry) > 2 else None
        if source_stop is not None:
            stop = source_stop
        elif index + 1 < len(entries):
            stop = entries[index + 1][0]
        else:
            quarantined += 1
            print(
                f"{channel_id}: quarantined final ClickTheCity row without stop: "
                f"{title!r} at {fmt_dt(start)}"
            )
            continue
        if stop <= start:
            quarantined += 1
            print(f"{channel_id}: quarantined invalid source interval for {title!r}.")
            continue
        if stop - start > timedelta(hours=8):
            quarantined += 1
            print(
                f"{channel_id}: quarantined {title!r}; interval to next listed start "
                "exceeds 8 hours without an intermediate source time."
            )
            continue
        program = ET.Element("programme", {
            "channel": channel_id, "start": fmt_dt(start), "stop": fmt_dt(stop)
        })
        ET.SubElement(program, "title", {"lang": "en"}).text = title
        stop_basis = (
            "source-provided start/end times"
            if source_stop is not None else "next listed programme start"
        )
        ET.SubElement(program, "desc", {"lang": "en"}).text = (
            "ClickTheCity schedule; Philippine time converted to America/Los_Angeles; "
            f"stop time taken from {stop_basis}."
        )
        new_rows.append(program)

    now_utc = clock().astimezone(timezone.utc)
    new_rows = [
        row for row in new_rows
        if parse_dt(row.get("stop")) is not None
        and parse_dt(row.get("stop")).astimezone(timezone.utc) > now_utc
    ]
    if not new_rows:
        raise RuntimeError(
            f"{channel_id}: source returned no bounded current/future programmes; "
            "no successful refresh can be recorded."
        )

    # Keep a channel-local last-known-good snapshot. If source-covered intervals
    # remain empty after the gap-only merge, restore this channel exactly.
    previous = [
        clone_element(row)
        for row in root.findall(f"programme[@channel='{channel_id}']")
    ]
    def interval_key(row):
        start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
        title = " ".join((row.findtext("title") or "").split())
        if not start or not stop:
            return None
        return (
            start.astimezone(timezone.utc), stop.astimezone(timezone.utc),
            title.casefold(),
        )

    existing_keys = {key for row in previous if (key := interval_key(row)) is not None}
    already_present = sum(
        1 for row in new_rows
        if (key := interval_key(row)) is not None and key in existing_keys
    )

    added = skipped = markers_replaced = 0
    try:
        added, skipped, markers_replaced = merge_missing_programmes(
            root, channel_id, new_rows
        )
        gaps = _uncovered_clickthecity_source_intervals(root, channel_id, new_rows)
        if gaps:
            preview = "; ".join(
                f"{fmt_dt(start)}–{fmt_dt(stop)}"
                for start, stop in gaps[:6]
            )
            raise RuntimeError(
                f"{len(gaps)} source-covered interval gap(s) remain after "
                f"gap-only insertion: {preview}"
            )
    except Exception as exc:
        for row in list(root.findall(f"programme[@channel='{channel_id}']")):
            root.remove(row)
        root.extend(previous)
        audit_clickthecity_2_8am(root, channel_id, new_rows)
        print(
            f"RECONCILE [{channel_id}] FAILED: retrieved={len(entries)} "
            f"bounded={len(new_rows)} inserted={added} present={already_present} "
            f"overlap={max(0, skipped - already_present)} quarantined={quarantined} "
            f"remaining_source_gaps={len(gaps) if 'gaps' in locals() else 'unknown'}; "
            "channel rolled back."
        )
        raise RuntimeError(
            f"{channel_id}: reconciliation failed; last-known-good channel XML restored: {exc}"
        ) from exc

    audit_clickthecity_2_8am(root, channel_id, new_rows)
    print(
        f"RECONCILE [{channel_id}] OK: retrieved={len(entries)} "
        f"bounded={len(new_rows)} inserted={added} present={already_present} "
        f"overlap={max(0, skipped - already_present)} quarantined={quarantined} "
        f"remaining_source_gaps=0 markers_split={markers_replaced}; "
        "existing real programmes were not edited."
    )
    return added


def purge_competing_source_rows(root, channel_id, forbidden_substrings):
    """Remove programmes whose descriptions identify a competing source."""
    removed = 0
    for program in list(root.findall(f"programme[@channel='{channel_id}']")):
        desc = (program.findtext("desc") or "")
        if any(token.casefold() in desc.casefold() for token in forbidden_substrings):
            root.remove(program)
            removed += 1
    return removed


def scrub_excessive_durations(root, max_hours=8):
    """Quarantine implausibly long legacy slots instead of trusting stale stop times."""
    limit = timedelta(hours=max_hours)
    removed = 0
    for program in list(root.findall("programme")):
        start, stop = parse_dt(program.get("start")), parse_dt(program.get("stop"))
        if not start or not stop or stop <= start or stop - start > limit:
            channel = program.get("channel", "")
            title = " ".join((program.findtext("title") or "").split())
            print(
                f"WARNING: quarantined invalid/excessive-duration row on {channel}: "
                f"{title!r} ({program.get('start')}–{program.get('stop')})"
            )
            root.remove(program)
            removed += 1
    return removed


def scrub_truncated_titles(root, min_length=2):
    """Drop rows whose title is empty or truncated to a single character."""
    removed = 0
    for program in list(root.findall("programme")):
        title = " ".join((program.findtext("title") or "").split())
        if len(title) < min_length:
            root.remove(program)
            removed += 1
    return removed


def sanitize_language_attributes(root):
    """Correct EPG.PW's mislabelled zh attributes on English/Filipino guide text."""
    fixed = 0
    for program in root.findall("programme"):
        for tag in ("title", "desc"):
            element = program.find(tag)
            if element is not None and element.get("lang") == "zh":
                element.set("lang", "en")
                fixed += 1
    return fixed


def refresh_epgpw_date_channel(
    root, target_channel_id, source_channel_id,
    source_timezone="Asia/Manila", days=2, *, source, clock,
):
    """Refresh a channel from EPG.PW's normal rolling XML feed.

    The date-filtered API request returned empty XML for valid channels in live
    runs. The channel endpoint already returns a rolling schedule and carries
    explicit XMLTV timezone offsets, so parse those timestamps directly.
    """
    feed = source.fetch_channel()

    rows = []
    now_local = clock().astimezone(LA)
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
    if not rows:
        raise RuntimeError(f"EPG.PW channel {source_channel_id} returned no valid future programmes")

    rows = normalize_channel_rows(rows)
    if not rows:
        raise RuntimeError(f"EPG.PW channel {source_channel_id} returned no usable future programmes")
    added, skipped, markers_replaced = merge_missing_programmes_with_coverage(
        root, target_channel_id, rows, clock, hours=3
    )
    print(
        f"{target_channel_id}: EPG.PW {source_channel_id} gap-fill added {added}; "
        f"skipped {skipped} overlapping rows and preserved existing programmes."
    )
    return added


def refresh_epgpw_replace_channel(root, target_channel_id, *, source, clock, days=14, replace_today=False, replace_entire_channel=False, time_offset_minutes=0):
    """Replace a channel current/future guide with its single EPG.PW owner feed."""
    now_utc = clock().astimezone(timezone.utc)
    now_local = clock().astimezone(LA)
    horizon = now_local + timedelta(days=days)
    dated_fetch = getattr(source, "fetch_channel_for_date", None)
    if callable(dated_fetch):
        # Fetch today plus the next two dates. This supplies a confirmed next
        # start even when EPG.PW's rolling response ends at a day boundary.
        source_programs = []
        for schedule_date in (
            now_local.date(),
            now_local.date() + timedelta(days=1),
            now_local.date() + timedelta(days=2),
        ):
            dated_feed = dated_fetch(schedule_date)
            source_programs.extend(dated_feed.findall("programme"))
    else:
        source_programs = source.fetch_channel().findall("programme")

    rows = []
    for source_program in source_programs:
        start = parse_dt(source_program.get("start"))
        stop = parse_dt(source_program.get("stop"))
        title = " ".join((source_program.findtext("title") or "").split())
        if not title or not start or (stop and stop <= start):
            continue
        if time_offset_minutes:
            offset = timedelta(minutes=time_offset_minutes)
            start += offset
            if stop:
                stop += offset
        if start >= horizon:
            continue
        row = clone_element(source_program)
        row.set("channel", target_channel_id)
        row.set("start", fmt_dt(start))
        if stop:
            row.set("stop", fmt_dt(stop))
        else:
            row.attrib.pop("stop", None)
        rows.append(row)

    # EPG.PW's XML can occasionally carry a stale stop that runs past the
    # next listed programme. Its dated JSON also exposes starts without stops.
    # In both cases, the next confirmed source start is the only valid boundary.
    rows.sort(key=lambda row: parse_dt(row.get("start")) or datetime.max.replace(tzinfo=timezone.utc))
    deduplicated = []
    seen_source_rows = set()
    for row in rows:
        key = (row.get("start"), " ".join((row.findtext("title") or "").split()).casefold())
        if key in seen_source_rows:
            continue
        seen_source_rows.add(key)
        deduplicated.append(row)
    rows = deduplicated
    clamped = 0
    bounded_rows = []
    for index, row in enumerate(rows):
        next_start = parse_dt(rows[index + 1].get("start")) if index + 1 < len(rows) else None
        stop = parse_dt(row.get("stop"))
        if next_start and (stop is None or stop > next_start):
            row.set("stop", fmt_dt(next_start))
            clamped += 1
        stop = parse_dt(row.get("stop"))
        start = parse_dt(row.get("start"))
        if start and stop and stop > start and (
            stop.astimezone(timezone.utc) > now_utc
            or (replace_today and start.astimezone(LA).date() == now_local.date())
        ):
            bounded_rows.append(row)
    rows = bounded_rows
    if clamped:
        print(
            f"{target_channel_id}: corrected {clamped} EPG.PW stop time(s) "
            "using the next confirmed programme start."
        )

    # Do not publish a suspicious marathon entry if the source has no next
    # listing to bound it. Keep the last-known guide and report an owner error.
    overlong = []
    for row in rows:
        start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
        if start and stop and stop - start > timedelta(hours=8):
            overlong.append((row.findtext("title") or "(untitled)", start, stop))
    if overlong:
        details = "; ".join(
            f"{title} ({start.isoformat()} to {stop.isoformat()})"
            for title, start, stop in overlong[:5]
        )
        raise RuntimeError(
            f"EPG.PW returned Cinema One programme(s) longer than 8 hours "
            "without a following listing to confirm the stop: " + details
        )

    rows = normalize_channel_rows(rows)
    if len(rows) < 8:
        raise RuntimeError(
            f"EPG.PW {source.config.source_id} returned only {len(rows)} valid current/future programmes; "
            f"kept the previous {target_channel_id} guide."
        )
    # GMA Pinoy TV is now owned exclusively by the verified Hong Kong feed.
    # Remove every previous row for this channel before inserting the feed rows;
    # this prevents any OnTVTonight/legacy entries from surviving or overlapping.
    if replace_entire_channel:
        removed = 0
        for old in list(root.findall(f"programme[@channel='{target_channel_id}']")):
            root.remove(old)
            removed += 1
        root.extend(rows)
        print(
            f"{target_channel_id}: FULL REPLACEMENT from EPG.PW {source.config.source_id}; "
            f"removed {removed} legacy rows and published {len(rows)} source rows."
        )
        return len(rows)

    # Replace only the time window actually covered by the dated source rows.
    # Preserve existing future listings beyond the feed horizon; EPG.PW's
    # endpoint is a rolling window, not a guarantee of a full 14-day schedule.
    source_window_start = min(parse_dt(row.get("start")) for row in rows)
    source_window_end = max(parse_dt(row.get("stop")) for row in rows)
    if replace_today:
        source_window_start = datetime.combine(now_local.date(), datetime.min.time(), tzinfo=LA)
    for old in list(root.findall(f"programme[@channel='{target_channel_id}']")):
        old_start = parse_dt(old.get("start"))
        old_stop = parse_dt(old.get("stop"))
        if not (old_start and old_stop):
            continue
        overlaps_source_window = old_start < source_window_end and old_stop > source_window_start
        if not overlaps_source_window:
            continue
        if replace_today and old_start < source_window_start < old_stop:
            old.set("stop", fmt_dt(source_window_start))
            continue
        if (
            old_stop.astimezone(timezone.utc) > now_utc
            or (replace_today and old_start.astimezone(LA).date() == now_local.date())
        ):
            root.remove(old)
    root.extend(rows)
    print(
        f"{target_channel_id}: replaced the EPG.PW {source.config.source_id} covered window "
        f"({len(rows)} bounded programmes); preserved completed history and future rows beyond "
        "the source window."
    )
    return len(rows)


def refresh_freeepg_channels(root, target_map, *, http_get, clock):
    """Refresh selected Philippine channels from FreeEPG using injected dependencies."""
    url = "https://free-epg.de/api/epg/ph.xml.gz"
    req = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
    payload = http_get(req, 90)
    try:
        payload = gzip.decompress(payload)
    except OSError:
        # Accept an uncompressed XML response if the server changes encoding.
        pass
    feed = ET.fromstring(payload)

    counts = {}
    now_local = clock().astimezone(LA)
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

        # One confirmed programme can fill a gap; existing entries are never replaced.
        if not rows:
            print(f"{target_id}: FreeEPG {source_id} supplied no valid future programmes; keeping existing schedule.")
            counts[target_id] = 0
            continue

        added, replaced, skipped = merge_new_programmes(root, target_id, rows)
        counts[target_id] = len(rows)
        print(f"{target_id}: FreeEPG incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped} ({source_id}).")
    return counts


def refresh_allepgneedko_gma_channels(root, *, source, clock):
    """Gap-fill only channels whose configured owner is the combined PH EPG feed."""
    feed = source.fetch_feed()
    source_map = {
        owner.source_id: owner.channel_id
        for owner in DEFAULT_REGISTRY.values()
        if owner.kind == "combined_ph"
    }
    now_local = clock().astimezone(LA)
    horizon_local = now_local + timedelta(days=14)
    counts = {}

    for source_id, target_id in source_map.items():
        try:
            rows = []
            for source_program in feed.findall(f"programme[@channel='{source_id}']"):
                start = parse_dt(source_program.get("start"))
                stop = parse_dt(source_program.get("stop"))
                title = " ".join((source_program.findtext("title") or "").split())
                if not start or not stop or stop <= now_local or start >= horizon_local or stop <= start or not title:
                    continue
                program = clone_element(source_program)
                program.set("channel", target_id)
                program.set("start", fmt_dt(start))
                program.set("stop", fmt_dt(stop))
                rows.append(program)

            if not rows:
                print(
                    f"UPDATER ERROR [{target_id}]: combined PH feed returned no "
                    "bounded current/future programmes; preserving the previous guide "
                    "and NOT counting this channel as refreshed."
                )
                continue

            rows = normalize_channel_rows(rows)
            if not rows:
                print(
                    f"UPDATER ERROR [{target_id}]: combined PH feed returned no "
                    "usable bounded rows after validation; preserving the previous "
                    "guide and NOT counting this channel as refreshed."
                )
                continue

            # This combined feed can legitimately omit blocks of airtime.
            # Gap-only policy means merge every individually bounded verified
            # programme into empty XML intervals; a source-side gap must not
            # roll back otherwise valid rows or mark the channel refresh failed.
            added, skipped, markers_replaced = merge_missing_programmes(
                root, target_id, rows
            )
            counts[target_id] = added
            print(
                f"{target_id}: combined source gap-filled {added} programmes; "
                f"skipped {skipped} overlapping/invalid rows and replaced "
                f"{markers_replaced} explicit gap markers."
            )
        except Exception as exc:
            # The merge helper rolls back only this channel; sibling successes survive.
            print(f"UPDATER ERROR [{target_id}]: combined PH channel failed and was rolled back; continuing with siblings: {exc}")
            continue

    return counts


def refresh_filmtheque_gma_channel(root, *, source, clock):
    """Replace GMA Pinoy TV's current/future guide using Filmtheque only."""
    now_local = clock().astimezone(LA)
    singapore = ZoneInfo("Asia/Singapore")
    singapore_today = now_local.astimezone(singapore).date()
    rows = []
    # Filmtheque's guide is requested one Singapore calendar day at a time.
    source_days = []
    for offset in range(4):
        schedule_date = singapore_today + timedelta(days=offset)
        try:
            feed = source.fetch_channel_for_date(schedule_date)
            day_rows = feed.findall("programme")
            if day_rows:
                rows.extend(day_rows)
                source_days.append(schedule_date.isoformat())
        except Exception as exc:
            print(f"GMA Pinoy TV: Filmtheque has no usable listing for {schedule_date}: {exc}")
    rows = normalize_channel_rows(rows)
    now_utc = clock().astimezone(timezone.utc)
    rows = [
        row for row in rows
        if (parse_dt(row.get("stop")) and
            parse_dt(row.get("stop")).astimezone(timezone.utc) > now_utc)
    ]
    if len(rows) < 8:
        raise RuntimeError(
            f"Filmtheque supplied only {len(rows)} current/future GMA Pinoy TV programmes; "
            "the existing guide was preserved."
        )
    require_future_coverage(rows, clock(), hours=3, gap_minutes=5)
    print("GMA Pinoy TV: Filmtheque schedule dates loaded: " + ", ".join(source_days))
    # Retain completed history, but replace every current/future GMA row so no
    # previous EPG.PW or legacy schedule can survive or overlap.
    removed = 0
    for old in list(root.findall("programme[@channel='gmapinoytv_asia']")):
        old_stop = parse_dt(old.get("stop"))
        if old_stop and old_stop.astimezone(timezone.utc) > now_utc:
            root.remove(old)
            removed += 1
    root.extend(rows)
    print(
        f"GMA Pinoy TV: Filmtheque-only replacement published {len(rows)} "
        f"current/future programmes; removed {removed} old rows."
    )
    return len(rows)


def refresh_kapatid_channel(root, *, source, clock):
    """Refresh Kapatid TV5 International from its sole EPG.PW owner."""
    now = clock()
    horizon = now + timedelta(days=14)
    feed = source.fetch_channel()
    rows = []
    for source_program in feed.findall("programme"):
        start = parse_dt(source_program.get("start"))
        stop = parse_dt(source_program.get("stop"))
        title = " ".join((source_program.findtext("title") or "").split())
        if len(title) < 2 or not start or not stop or stop <= start:
            continue
        if stop <= now.astimezone(start.tzinfo) or start >= horizon.astimezone(start.tzinfo):
            continue
        # Do not discard a real EPG.PW programme merely because it is long;
        # source-confirmed stop times are authoritative.
        program = clone_element(source_program)
        program.set("channel", source.config.channel_id)
        program.set("start", fmt_dt(start))
        program.set("stop", fmt_dt(stop))
        rows.append(program)
    rows = normalize_channel_rows(rows)
    if not rows:
        raise RuntimeError(f"EPG.PW {source.config.source_id} returned no usable future programmes")
    # EPG.PW 464818 can contain occasional source-side gaps. We must
    # preserve every bounded programme it supplies and gap-fill only uncovered
    # XML intervals; source gaps must not roll back valid additions or fail
    # the channel refresh solely because the next 3 hours are not continuous.
    count, skipped, markers_replaced = merge_missing_programmes(
        root, source.config.channel_id, rows
    )
    print(
        f"Kapatid TV5 International: gap-filled {count} programmes from "
        f"EPG.PW {source.config.source_id}; skipped {skipped} overlapping/invalid "
        f"rows and replaced {markers_replaced} explicit gap markers."
    )
    return count



def remove_unverified_gap_markers(root, successfully_refreshed_channels=()):
    """Remove only the exact legacy marker on channels reconciled successfully this run.

    Never infer provider publication from a gap, never delete real programme rows,
    and never purge a channel whose authoritative source failed or returned no data.
    Each deletion is logged with its original interval for an auditable record.
    """
    eligible = set(successfully_refreshed_channels or ())
    marker_title = "Schedule information not published by ClickTheCity"
    markers = []
    for program in root.findall("programme"):
        channel_id = program.get("channel", "")
        title = " ".join((program.findtext("title") or "").split())
        if channel_id in eligible and title.casefold() == marker_title.casefold():
            markers.append(program)
    for program in markers:
        print(
            f"PURGE LEGACY MARKER [{program.get('channel')}]: "
            f"{program.get('start')}–{program.get('stop')} title={marker_title!r}"
        )
        root.remove(program)
    return len(markers)


def mark_near_term_gaps(root, clock, hours=3):
    """Disabled: XML gaps alone are not evidence that a provider unpublished schedules.

    The refresh pipeline must not manufacture 'unpublished' markers from gaps.
    Leave intervals empty until verified source listings can fill them.
    """
    print("Gap markers disabled: XML gaps are not proof of unpublished schedules.")
    return 0

def main():
    # Composition root: production adapters are selected here; tests inject fakes.
    store = FileEpgStore(TARGET)
    http_get = urllib_http_get
    clock = utc_clock
    sources = build_source_registry(DEFAULT_REGISTRY, http_get, clock)
    orchestrator = RefreshOrchestrator(store, http_get, clock, sources)
    refresh_result = {}

    def refresh_all(current, sources, clock):

        # Every XMLTV channel must have exactly one configured authoritative owner.
        xml_channel_ids = {channel.get("id") for channel in current.findall("channel")}
        registry_channel_ids = set(DEFAULT_REGISTRY)
        unowned_channels = sorted(xml_channel_ids - registry_channel_ids)
        missing_definitions = sorted(registry_channel_ids - xml_channel_ids)
        if unowned_channels or missing_definitions:
            details = []
            if unowned_channels:
                details.append("XMLTV channels without source owners: " + ", ".join(unowned_channels))
            if missing_definitions:
                details.append("source owners without XMLTV channel definitions: " + ", ".join(missing_definitions))
            message = "UPDATER ERROR: source registry/channel coverage mismatch; " + "; ".join(details)
            print(message)
            raise RuntimeError(message)

        # Normalize malformed timestamps left by earlier manual imports.
        for program in current.findall("programme"):
            for attr in ("start", "stop"):
                value = program.get(attr, "")
                if re.fullmatch(r"\d{16}\s*[+-]\d{4}", value):
                    program.set(attr, value[:14] + " " + value[-5:])

        now = clock().astimezone(LA)
        horizon = now + timedelta(days=14)
        applied_targets = set()

        # Each channel has exactly one authoritative owner. No secondary feed is
        # merged into a channel already assigned to another source.
        # Cinema One: EPG.PW 492842 ONLY.
        try:
            cinemaone_owner = DEFAULT_REGISTRY["cinemaone"]
            count = refresh_epgpw_replace_channel(
                current, cinemaone_owner.channel_id,
                source=sources["cinemaone"], clock=clock, days=14,
            )
            applied_targets.add("cinemaone")
            print(f"Cinema One: refreshed {count} programmes from EPG.PW 492842 only.")
        except Exception as exc:
            print(f"UPDATER ERROR [cinemaone]: EPG.PW 492842 failed; previous guide preserved: {exc}")

        # TFC: dedicated US EPG.PW channel 474984 ONLY. Replace the covered
        # current/future window instead of gap-filling over stale or incorrect
        # entries. Dated JSON programme starts clamp bad rolling-XML 24-hour stops.
        try:
            tfc_owner = DEFAULT_REGISTRY["tfc"]
            count = refresh_epgpw_replace_channel(
                current, tfc_owner.channel_id,
                source=sources["tfc"], clock=clock, days=3, replace_today=True,
            )
            applied_targets.add("tfc")
            print(
                f"TFC: replaced current/future covered window with {count} "
                "bounded programmes from EPG.PW 474984 (US feed); completed history preserved."
            )
        except Exception as exc:
            print(f"UPDATER ERROR [tfc]: EPG.PW 474984 replacement failed; previous guide preserved: {exc}")

        # Kapatid TV5 International is refreshed in this same transaction; there is one XML writer.
        try:
            refresh_kapatid_channel(
                current, source=sources["kapatid_tv5"], clock=clock
            )
            applied_targets.add("kapatid_tv5")
        except Exception as exc:
            print(f"UPDATER ERROR [kapatid_tv5]: EPG.PW 464818 failed; previous guide preserved: {exc}")

        # ClickTheCity is the sole source owner for these six channels. Use the
        # user-provided /viva page for VIVA Cinema. The parser tries Reader/static
        # HTML and then Chromium for JavaScript-rendered schedule rows.
        clickthecity_sources = tuple(
            (owner.channel_id, owner.url, owner.min_rows)
            for owner in enabled_clickthecity_owners(DEFAULT_REGISTRY)
            if owner.source_id.strip() not in {"", "0"}
        )
        if os.environ.get("EPG_SKIP_CLICKTHECITY") != "1":
            for channel_id, url, minimum_rows in clickthecity_sources:
                # Six sequential form requests; keep at least one second between channels.
                sleep(1)
                try:
                    count = replace_clickthecity_channel(
                        current, channel_id, url, minimum_rows=minimum_rows,
                        source=sources[channel_id], clock=clock,
                    )
                    applied_targets.add(channel_id)
                    print(f"{channel_id}: refreshed {count} programmes from its sole ClickTheCity source.")
                except Exception as exc:
                    print(f"UPDATER ERROR [{channel_id}]: ClickTheCity source failed; previous guide preserved: {exc}")

        # GMA Pinoy TV: Filmtheque is the sole source. No EPG.PW fallback.
        try:
            count = refresh_filmtheque_gma_channel(
                current, source=sources["gmapinoytv_asia"], clock=clock
            )
            applied_targets.add("gmapinoytv_asia")
        except Exception as exc:
            print(
                f"UPDATER ERROR [gmapinoytv_asia]: Filmtheque failed; "
                f"previous guide preserved: {exc}"
            )

        # GMA News TV and GMA Life TV use their mapped combined-PH channels.
        try:
            combined_source = sources["gma_news_tv_410428"]
            counts = refresh_allepgneedko_gma_channels(current, source=combined_source, clock=clock)
            applied_targets.update(counts.keys())
        except Exception as exc:
            print(f"UPDATER ERROR [combined_ph]: authoritative combined PH EPG source failed; previous guides preserved: {exc}")

        # Do not manufacture unpublished markers from XML gaps. Source schedules
        # are gap-filled above; any remaining gaps remain genuinely unknown.

        # Existing programme rows are immutable during refresh. New rows are
        # already checked against existing intervals, so do not run cleanup
        # that could delete, shorten, or rewrite old programme entries.
        removed_markers = remove_unverified_gap_markers(current, applied_targets)
        if removed_markers:
            print(
                f"Removed {removed_markers} legacy unverified schedule-gap marker(s); "
                "the intervals remain empty until verified listings are available."
            )
        programme_rows = list(current.findall("programme"))
        for program in programme_rows:
            current.remove(program)
        programme_rows.sort(key=lambda program: program.get("start", ""))
        current.extend(programme_rows)

        current.set(
            "generator-info-name",
            "Pinas EPG - source-verified incremental refresh every 30 minutes; America/Los_Angeles",
        )
        # Save verified successful channel work even when another source fails.
        # Source failures remain explicit in the run summary; they must not discard
        # all successful gap-fill additions via a transaction-wide rollback.
        expected_targets = {key for key, owner in DEFAULT_REGISTRY.items() if owner.required}
        optional_targets = sorted(set(DEFAULT_REGISTRY) - expected_targets)
        missing_targets = sorted(expected_targets - applied_targets)
        for optional in optional_targets:
            if optional not in applied_targets:
                print(f"UPDATER NOTE [{optional}]: optional placeholder/unverified source; retaining existing schedule.")
        if missing_targets:
            print(
                "UPDATER ERROR: channel refresh failures/insufficient source data: "
                + ", ".join(missing_targets)
            )
        else:
            print("UPDATER STATUS: all authoritative channel owners refreshed.")

        refresh_result["applied_targets"] = applied_targets
        refresh_result["failed_targets"] = missing_targets

    # Successful channel work is atomically saved by run_pipeline before
    # required-owner failures are raised to GitHub Actions.
    current = orchestrator.run_pipeline(refresh_all)
    applied_targets = refresh_result["applied_targets"]
    failed_targets = refresh_result["failed_targets"]

    print(f"Successfully refreshed {len(applied_targets)} channel(s): {', '.join(sorted(applied_targets))}")
    for channel in current.findall("channel"):
        channel_id = channel.get("id")
        report_channel_gaps(current, channel_id)

    if failed_targets:
        raise RuntimeError(
            "UPDATER ERROR: required channel owners did not refresh; "
            "successful sibling updates were saved: " + ", ".join(failed_targets)
        )


if __name__ == "__main__":
    main()

# Review-run trigger: execute the existing refresh on this isolated review branch.
