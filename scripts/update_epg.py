#!/usr/bin/env python3
"""Refresh matching channels in the family XMLTV file from the EPG.PW public feed.

Only channels that can be positively matched by display name are replaced.
Unmatched channels retain their existing entries; the job reports match coverage.
"""
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from time import sleep
from zoneinfo import ZoneInfo
from urllib.request import Request
try:
    from refresh_core import FileEpgStore, RefreshOrchestrator, build_source_registry, urllib_http_get, utc_clock
except ImportError:
    from scripts.refresh_core import FileEpgStore, RefreshOrchestrator, build_source_registry, urllib_http_get, utc_clock
import base64
import gzip
import os
import re
import xml.etree.ElementTree as ET

TARGET = "pinas_epg001.xml"
try:
    from deps import DEFAULT_REGISTRY
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY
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



def require_future_coverage(rows, now, hours=8, gap_minutes=5):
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
    """Fill only empty intervals; never replace or shorten an existing programme.

    Explicit gap-marker rows may be removed or split around a newly verified
    programme. Real existing programme rows are immutable in this operation.
    """
    existing = list(root.findall(f"programme[@channel='{channel_id}']"))
    added = skipped = markers_replaced = 0
    for incoming in sorted(rows, key=lambda p: p.get("start", "")):
        start, stop = parse_dt(incoming.get("start")), parse_dt(incoming.get("stop"))
        title = " ".join((incoming.findtext("title") or "").split())
        if not start or not stop or stop <= start or not title or is_explicit_gap_marker(incoming):
            skipped += 1
            continue

        conflicts = []
        markers = []
        for old in list(existing):
            old_start, old_stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
            if not old_start or not old_stop or old_stop <= start or old_start >= stop:
                continue
            if is_explicit_gap_marker(old):
                markers.append((old, old_start, old_stop))
            else:
                conflicts.append(old)

        # Even a same-start source correction must not overwrite an existing
        # programme. Only a candidate wholly inside a genuine empty interval fits.
        if conflicts:
            skipped += 1
            continue

        for marker, marker_start, marker_stop in markers:
            root.remove(marker)
            if marker in existing:
                existing.remove(marker)
            if marker_start < start:
                left = ET.fromstring(ET.tostring(marker, encoding="utf-8"))
                left.set("stop", fmt_dt(start))
                root.append(left)
                existing.append(left)
            if marker_stop > stop:
                right = ET.fromstring(ET.tostring(marker, encoding="utf-8"))
                right.set("start", fmt_dt(stop))
                root.append(right)
                existing.append(right)
            markers_replaced += 1

        root.append(incoming)
        existing.append(incoming)
        added += 1
    return added, skipped, markers_replaced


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


def clickthecity_schedule(url, minimum_rows=8, *, source, clock):
    """Fetch a dated, complete ClickTheCity schedule; use Chromium for JS-loaded rows."""
    manila_today = clock().astimezone(ZoneInfo("Asia/Manila")).date()
    # The legacy POST is experimental: the live site may return only a SPA shell.
    # The scheduled workflow probes all six netids separately and does not use
    # this response as schedule data unless explicitly enabled for a controlled test.
    fetch_errors = []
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
            if len(entries) >= minimum_rows and day == manila_today:
                break
        except Exception as exc:
            fetch_errors.append(f"{candidate}: {exc}")
    if len(best[1]) < minimum_rows or best[0] != manila_today:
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
                if len(best[1]) >= minimum_rows and best[0] == manila_today:
                    break
            except Exception as exc:
                fetch_errors.append(f"browser render {browser_url}: {exc}")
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


def replace_clickthecity_channel(root, channel_id, url, minimum_rows=8, *, source, clock):
    """Replace stale rows using only ClickTheCity entries with a confirmed next-start stop.

    The final listed programme has no source-confirmed stop and is therefore
    quarantined rather than assigned an invented duration.
    """
    entries = clickthecity_schedule(url, minimum_rows=minimum_rows, source=source, clock=clock)
    new_rows = []
    dropped_tail = 0
    for index, entry in enumerate(entries):
        start, title = entry[0], entry[1]
        title = " ".join((title or "").split())
        if len(title) < 2:
            continue
        source_stop = entry[2] if len(entry) > 2 else None
        if source_stop is not None:
            stop = source_stop
        elif index + 1 < len(entries):
            stop = entries[index + 1][0]
        else:
            dropped_tail += 1
            print(
                f"{channel_id}: quarantined final ClickTheCity row without stop: "
                f"{title!r} at {fmt_dt(start)}"
            )
            continue
        if stop <= start:
            raise RuntimeError(f"{channel_id}: invalid inferred stop for {title!r}")
        if stop - start > timedelta(hours=8):
            print(
                f"{channel_id}: quarantined {title!r}; interval to next listed start "
                f"exceeds 8 hours without an intermediate source time."
            )
            continue
        program = ET.Element("programme", {
            "channel": channel_id, "start": fmt_dt(start), "stop": fmt_dt(stop)
        })
        ET.SubElement(program, "title", {"lang": "en"}).text = title
        stop_basis = "source-provided start/end times" if source_stop is not None else "next listed programme start"
        ET.SubElement(program, "desc", {"lang": "en"}).text = (
            "ClickTheCity schedule; Philippine time converted to America/Los_Angeles; "
            f"stop time taken from {stop_basis}."
        )
        new_rows.append(program)
    if len(new_rows) < minimum_rows:
        raise RuntimeError(
            f"{channel_id}: only {len(new_rows)} programmes with confirmed stops "
            f"(need {minimum_rows}); refused partial schedule."
        )
    # Merge only into real gaps. Existing programme rows are never replaced,
    # even when the source reports a different title for the same time slot.
    # Validate the combined old+new timeline, not the new source in isolation.
    previous_rows = [
        ET.fromstring(ET.tostring(row, encoding="utf-8"))
        for row in root.findall(f"programme[@channel='{channel_id}']")
    ]
    added, skipped, markers_replaced = merge_missing_programmes(root, channel_id, new_rows)
    combined_real_rows = [
        row for row in root.findall(f"programme[@channel='{channel_id}']")
        if not is_explicit_gap_marker(row)
    ]
    try:
        require_future_coverage(combined_real_rows, clock(), hours=8, gap_minutes=5)
    except Exception:
        for row in list(root.findall(f"programme[@channel='{channel_id}']")):
            root.remove(row)
        root.extend(previous_rows)
        raise
    print(
        f"{channel_id}: gap-fill added {added} verified programmes; "
        f"kept all existing shows, skipped {skipped} conflicting/invalid rows, "
        f"replaced or split {markers_replaced} display-only gap marker(s), "
        f"quarantined {dropped_tail} unconfirmed final row(s)."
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
    if len(rows) < 8:
        raise RuntimeError(
            f"EPG.PW channel {source_channel_id} returned only {len(rows)} future programmes"
        )

    rows = normalize_channel_rows(rows)
    if len(rows) < 8:
        raise RuntimeError(
            f"EPG.PW channel {source_channel_id} returned only {len(rows)} usable future programmes"
        )
    window_start = parse_dt(rows[0].get("start"))
    window_stop = max(parse_dt(row.get("stop")) for row in rows)
    removed, trimmed, added = replace_authoritative_window(
        root, target_channel_id, rows, window_start, window_stop
    )
    if target_channel_id == "cinemaone" and str(source_channel_id) == "492842":
        purged = purge_competing_source_rows(
            root, "cinemaone", ("ClickTheCity",)
        )
        if purged:
            print(f"cinemaone: purged {purged} legacy ClickTheCity row(s) after EPG.PW 492842 refresh.")
    print(
        f"{target_channel_id}: EPG.PW {source_channel_id} replaced {added} programmes; "
        f"removed {removed} stale overlaps and preserved {trimmed} outside fragments."
    )
    return added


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

        # Require a meaningful schedule before replacing existing listings.
        if len(rows) < 8:
            print(f"{target_id}: FreeEPG {source_id} supplied only {len(rows)} future programmes; keeping existing schedule.")
            counts[target_id] = 0
            continue

        added, replaced, skipped = merge_new_programmes(root, target_id, rows)
        counts[target_id] = len(rows)
        print(f"{target_id}: FreeEPG incremental merge added {added}, corrected {replaced}, preserved/skipped overlaps {skipped} ({source_id}).")
    return counts


def refresh_allepgneedko_gma_channels(root, *, source, clock):
    """Use the combined PH EPG as a secondary source for the three GMA feeds."""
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

        rows = normalize_channel_rows(rows)
        if len(rows) < 8:
            counts[target_id] = 0
            print(f"{target_id}: combined source returned too few usable rows; preserved previous guide.")
            continue
        window_start = parse_dt(rows[0].get("start"))
        window_stop = max(parse_dt(row.get("stop")) for row in rows)
        removed, trimmed, added = replace_authoritative_window(
            root, target_id, rows, window_start, window_stop
        )
        counts[target_id] = added
        print(
            f"{target_id}: combined source replaced {added} programmes; "
            f"removed {removed} stale overlaps and preserved {trimmed} outside fragments."
        )

    return counts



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
        program = ET.fromstring(ET.tostring(source_program, encoding="utf-8"))
        program.set("channel", source.config.channel_id)
        program.set("start", fmt_dt(start))
        program.set("stop", fmt_dt(stop))
        rows.append(program)
    rows = normalize_channel_rows(rows)
    if len(rows) < 8:
        raise RuntimeError(f"EPG.PW {source.config.source_id} returned only {len(rows)} usable future programmes")
    require_future_coverage(rows, now, hours=8, gap_minutes=5)
    window_start = parse_dt(rows[0].get("start"))
    window_stop = max(parse_dt(row.get("stop")) for row in rows)
    removed, trimmed, count = replace_authoritative_window(
        root, source.config.channel_id, rows, window_start, window_stop
    )
    print(
        f"Kapatid TV5 International: refreshed {count} programmes from "
        f"EPG.PW {source.config.source_id}; removed {removed} stale overlaps "
        f"and preserved {trimmed} outside fragments."
    )
    return count



def mark_near_term_gaps(root, clock, hours=8):
    """Add honest unpublished-schedule markers inside the same XML transaction."""
    channels = ("gma", "gtv", "kapamilya_channel", "pbo", "solar_flix", "viva_cinema", "kapatid_tv5")
    now = clock().astimezone(timezone.utc)
    horizon = now + timedelta(hours=hours)
    missing = [channel for channel in channels
               if root.find(f"channel[@id='{channel}']") is None]
    if missing:
        raise RuntimeError("Missing XMLTV channel definitions: " + ", ".join(missing))
    labels = {
        "kapatid_tv5": (
            "Kapatid schedule information not published by EPG.PW",
            "EPG.PW channel 464818 did not provide a verified programme for this interval. "
            "This marker is not a claimed programme title.",
        )
    }
    total = 0
    for channel_id in channels:
        intervals = []
        for program in root.findall(f"programme[@channel='{channel_id}']"):
            start, stop = parse_dt(program.get("start")), parse_dt(program.get("stop"))
            title = (program.findtext("title") or "").strip()
            if not start or not stop or stop <= start or not title:
                continue
            start, stop = start.astimezone(timezone.utc), stop.astimezone(timezone.utc)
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
        gaps, cursor = [], now
        for start, stop in merged:
            if start - cursor >= timedelta(minutes=1):
                gaps.append((cursor, start))
            cursor = max(cursor, stop)
        if horizon - cursor >= timedelta(minutes=1):
            gaps.append((cursor, horizon))
        for start, stop in gaps:
            local_start, local_stop = start.astimezone(LA), stop.astimezone(LA)
            row = ET.Element("programme", {
                "channel": channel_id, "start": fmt_dt(local_start), "stop": fmt_dt(local_stop)
            })
            title, description = labels.get(channel_id, (
                "Schedule information not published by ClickTheCity",
                "Explicit gap marker: ClickTheCity did not publish a programme "
                "for this interval. This is not a claimed programme title.",
            ))
            ET.SubElement(row, "title", {"lang": "en"}).text = title
            ET.SubElement(row, "desc", {"lang": "en"}).text = description
            root.append(row)
            total += 1
            print(f"{channel_id}: marked unpublished interval {local_start.isoformat()} – {local_stop.isoformat()}.")
        if not gaps:
            print(f"{channel_id}: no empty intervals in the next {hours} hours.")
    print(f"Added {total} explicit gap marker(s); no programme names were fabricated.")
    return total


def main():
    # Composition root: production adapters are selected here; tests inject fakes.
    store = FileEpgStore(TARGET)
    http_get = urllib_http_get
    clock = utc_clock
    sources = build_source_registry(DEFAULT_REGISTRY, http_get, clock)
    orchestrator = RefreshOrchestrator(store, http_get, clock, sources)
    refresh_result = {}

    def refresh_all(current, sources, clock):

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
            count = refresh_epgpw_date_channel(
                current, cinemaone_owner.channel_id, cinemaone_owner.source_id,
                source_timezone="America/Chicago", days=8,
                source=sources["cinemaone"], clock=clock,
            )
            applied_targets.add("cinemaone")
            print(f"Cinema One: refreshed {count} programmes from EPG.PW 492842 only.")
        except Exception as exc:
            print(f"Cinema One source unavailable/incomplete; preserved last good schedule: {exc}")

        # TFC: dedicated EPG.PW channel 474984 ONLY.
        try:
            tfc_owner = DEFAULT_REGISTRY["tfc"]
            feed = sources["tfc"].fetch_channel()
            rows = []
            for source_program in feed.findall("programme"):
                start, stop = parse_dt(source_program.get("start")), parse_dt(source_program.get("stop"))
                title = " ".join((source_program.findtext("title") or "").split())
                if not title or not start or not stop or stop <= now or start >= horizon or stop <= start:
                    continue
                row = ET.fromstring(ET.tostring(source_program, encoding="utf-8"))
                row.set("channel", "tfc")
                row.set("start", fmt_dt(start))
                row.set("stop", fmt_dt(stop))
                rows.append(row)
            rows = normalize_channel_rows(rows)
            if len(rows) < 10:
                raise RuntimeError(f"only {len(rows)} valid future programmes")
            window_start = parse_dt(rows[0].get("start"))
            window_stop = max(parse_dt(row.get("stop")) for row in rows)
            removed, trimmed, count = replace_authoritative_window(
                current, "tfc", rows, window_start, window_stop
            )
            applied_targets.add("tfc")
            print(f"TFC: refreshed {count} programmes from EPG.PW 474984 only.")
        except Exception as exc:
            print(f"TFC source unavailable/incomplete; preserved last good schedule: {exc}")

        # Kapatid TV5 International is refreshed in this same transaction; there is one XML writer.
        try:
            refresh_kapatid_channel(
                current, source=sources["kapatid_tv5"], clock=clock
            )
            applied_targets.add("kapatid_tv5")
        except Exception as exc:
            print(f"Kapatid TV5 International source unavailable/incomplete; preserved last good schedule: {exc}")

        # ClickTheCity is the sole source owner for these six channels. Use the
        # user-provided /viva page for VIVA Cinema. The parser tries Reader/static
        # HTML and then Chromium for JavaScript-rendered schedule rows.
        clickthecity_sources = tuple(
            (owner.channel_id, owner.url, owner.min_rows)
            for owner in DEFAULT_REGISTRY.values()
            if owner.kind == "clickthecity"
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
                    print(f"{channel_id}: ClickTheCity unavailable/stale/incomplete; preserved last good schedule: {exc}")

        # GMA Pinoy TV, GMA News TV, and GMA Life TV each use their mapped
        # channel in the combined PH EPG feed; no EPG.PW/FreeEPG competitor.
        try:
            combined_source = sources["gma_news_tv_410428"]
            counts = refresh_allepgneedko_gma_channels(current, source=combined_source, clock=clock)
            applied_targets.update(target for target, count in counts.items() if count >= 8)
        except Exception as exc:
            print(f"Combined PH EPG unavailable/incomplete; preserved existing GMA schedules: {exc}")

        # Honest gap markers are generated before the one final XML write.
        mark_near_term_gaps(current, clock, hours=8)

        # Remove stale/unsafe legacy metadata before final timeline normalization.
        # Remove only genuinely empty/truncated titles. Preserve valid long
        # source-confirmed programmes and original language metadata.
        scrub_truncated = scrub_truncated_titles(current)
        if scrub_truncated:
            print(f"Final XML cleanup: removed {scrub_truncated} empty/single-character title row(s).")

        # Retire legacy duplicate-start and overlap records created by older
        # multi-source workflows, then sort the XMLTV programme section.
        normalize_all_channel_timelines(current)
        programme_rows = list(current.findall("programme"))
        for program in programme_rows:
            current.remove(program)
        programme_rows.sort(key=lambda program: program.get("start", ""))
        current.extend(programme_rows)

        current.set(
            "generator-info-name",
            "Pinas EPG - one authoritative source per channel; refreshed every 8 hours; America/Los_Angeles",
        )
        refresh_result["applied_targets"] = applied_targets

    current = orchestrator.run_pipeline(refresh_all)
    applied_targets = refresh_result["applied_targets"]

    print(f"Successfully refreshed {len(applied_targets)} channel(s): {', '.join(sorted(applied_targets))}")
    for channel in current.findall("channel"):
        channel_id = channel.get("id")
        report_channel_gaps(current, channel_id)


if __name__ == "__main__":
    main()

# Review-run trigger: execute the existing refresh on this isolated review branch.
