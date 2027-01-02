#!/usr/bin/env python3
"""Refresh configured Philippine channel schedules from verified sources."""
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from time import sleep
from zoneinfo import ZoneInfo
try:
    from source_schedule_policy import is_gma_gtv_daily_off_air_window
    from source_coverage import is_explicit_gap_marker, has_current_programme, gma_pinoy_retention_allowed, GMA_PINOY_RETAINED_STATUS
except ImportError:
    from scripts.source_schedule_policy import is_gma_gtv_daily_off_air_window
    from scripts.source_coverage import is_explicit_gap_marker, has_current_programme, gma_pinoy_retention_allowed, GMA_PINOY_RETAINED_STATUS
from urllib.request import Request
from urllib.error import HTTPError, URLError
try:
    from refresh_core import FileEpgStore, RefreshOrchestrator, build_source_registry, urllib_http_get, utc_clock, clone_element, GmaPinoyBackupSource, SourceConfig, FilmthequeNoSchedule, TVPassportPageUnavailable
except ImportError:
    from scripts.refresh_core import FileEpgStore, RefreshOrchestrator, build_source_registry, urllib_http_get, utc_clock, clone_element, GmaPinoyBackupSource, SourceConfig, FilmthequeNoSchedule, TVPassportPageUnavailable
import base64
import gzip
import json
import os
import re
import xml.etree.ElementTree as ET

TARGET = "pinas_epg001.xml"
try:
    from deps import DEFAULT_REGISTRY, enabled_clickthecity_owners, GMA_PINOY_BACKUP_KIND, GMA_PINOY_BACKUP_ID, GMA_PINOY_BACKUP_URL, source_identity_matches
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY, enabled_clickthecity_owners, GMA_PINOY_BACKUP_KIND, GMA_PINOY_BACKUP_ID, GMA_PINOY_BACKUP_URL, source_identity_matches
LA = ZoneInfo("America/Los_Angeles")
ALIASES = {
    "gmapinoytv_asia": ["GMA Pinoy TV", "GMA Pinoy"],
    "tfc": ["TFC", "The Filipino Channel"],
    "cinemaone": ["Cinema One", "Cinema 1"],
    "pbo": ["PBO", "Pinoy Box Office"],
    "gma_news_tv_410428": ["GMA News TV"],
    "gma_life_tv_410427": ["GMA Life TV", "GMA Life"],
    "viva_cinema": ["VIVA Cinema", "Viva Cinemas"],
    "solar_flix": ["Solar Flix", "SolarFlix"],
    "gma": ["GMA 7", "GMA", "GMA-7"],
    "gtv": ["GTV"],
    "kapamilya_channel": ["Kapamilya Channel"],
}

def norm(value):
    return re.sub(r"[^a-z0-9]+", "", value.lower())

def la_boundary(dt):
    """Return a Los Angeles timestamp with its actual offset frozen for comparisons.

    ZoneInfo wall-clock comparisons can collapse the two 01:00 hours during
    the autumn transition. Explicit fixed offsets preserve distinct instants
    while keeping XMLTV's Los Angeles date/time and offset representation.
    """
    local = dt.astimezone(LA)
    return local.replace(tzinfo=timezone(local.utcoffset()))


def parse_dt(value):
    # XMLTV date: YYYYMMDDHHMMSS +HHMM (or -HHMM).
    # An invalid source row must return None rather than abort a healthy sibling.
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r"(\d{14})\s*([+-]\d{4})?", value)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
        zone = m.group(2)
        if zone:
            hours, minutes = int(zone[1:3]), int(zone[3:5])
            if hours > 14 or minutes >= 60 or (hours == 14 and minutes):
                return None
            sign = 1 if zone[0] == "+" else -1
            offset = timezone(sign * timedelta(hours=hours, minutes=minutes))
            dt = dt.replace(tzinfo=offset)
        else:
            dt = dt.replace(tzinfo=timezone.utc)
        return la_boundary(dt)
    except (ValueError, OverflowError):
        return None


def programme_sort_key(row):
    """Order by the actual instant, not lexical wall time across DST folds."""
    start = parse_dt(row.get("start"))
    return start.astimezone(timezone.utc) if start else datetime.min.replace(tzinfo=timezone.utc)


def fmt_dt(dt):
    return dt.strftime("%Y%m%d%H%M%S %z")


def should_refresh_clickthecity(now):
    """Allow explicit/manual runs to refresh at any time.

    Scheduled production runs are paused by the GitHub Actions workflow from
    21:00 through 08:59 America/Los_Angeles. Keeping this function permissive
    prevents a manual dispatch or a code push from silently skipping CTC.
    """
    return True



def parse_streamingtvguides_text(text, *, now):
    """Parse StreamingTVGuides listings using the timezone named by the page.

    Supports compact date/time cards and separate date, time, Now, and title
    lines. Markdown emphasis/heading markers are removed before parsing.
    Stops are derived only from the next listed programme start.
    """
    raw_text = text or ""
    zone_match = re.search(
        r"listings in\s+([A-Za-z_][A-Za-z0-9_+.-]*(?:/[A-Za-z0-9_+.-]+)+|UTC|GMT)\b",
        raw_text,
        re.I,
    )
    if not zone_match:
        raise ValueError("StreamingTVGuides page is missing its listings timezone label")
    zone_name = zone_match.group(1)
    try:
        source_zone = timezone.utc if zone_name.upper() in {"UTC", "GMT"} else ZoneInfo(zone_name)
    except Exception as exc:
        raise ValueError(f"StreamingTVGuides has an unknown timezone: {zone_name}") from exc

    # Playwright inner_text may retain Markdown-like emphasis and headings.
    lines = [
        re.sub(r"\s+", " ", re.sub(r"[*#`]+", "", line)).strip(" •\t")
        for line in raw_text.splitlines()
    ]
    date_only_re = re.compile(
        r"^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day)?,?\s+)?"
        r"(?P<month>[A-Za-z]{3,9})\s+(?P<day>\d{1,2}),?$",
        re.I,
    )
    compact_re = re.compile(
        r"^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day)?,?\s+)?"
        r"(?P<month>[A-Za-z]{3,9})\s+(?P<day>\d{1,2}),?\s+"
        r"(?P<clock>\d{1,2}:\d{2}\s*[AP]M)"
        r"(?P<now>\s+Now)?(?:\s+(?P<title>.+))?$",
        re.I,
    )
    clock_re = re.compile(r"^(?P<clock>\d{1,2}:\d{2}\s*[AP]M)(?:\s+(?P<now>Now))?$", re.I)
    ignored = {
        "now", "details", "program details", "playing right now",
        "upcoming schedule", "watch now", "more info", "read more",
        "movie", "movie to be announced", "tba", "to be announced",
        "now playing", "showing the single most recent current program for this channel",
    }
    now_source = now.astimezone(source_zone)

    def resolve_day(month, day_text):
        candidates = []
        for year in (now_source.year - 1, now_source.year, now_source.year + 1):
            try:
                candidates.append(datetime.strptime(
                    f"{month[:3]} {day_text} {year}", "%b %d %Y"
                ).date())
            except ValueError:
                continue
        if not candidates:
            raise ValueError(f"Invalid StreamingTVGuides date: {month} {day_text}")
        return min(candidates, key=lambda d: abs((d - now_source.date()).days))

    def title_after(position):
        for candidate in lines[position:position + 20]:
            candidate = candidate.strip(" #•\t")
            if not candidate:
                continue
            normalized_candidate = candidate.casefold().strip(" .:;!?")
            if normalized_candidate in {"movie", "movie to be announced", "tba", "to be announced"}:
                # Keep the placeholder as a start-time boundary so the preceding
                # real programme ends here. The refresh layer quarantines this title.
                return "Movie to be announced"
            if normalized_candidate in ignored:
                continue
            if date_only_re.fullmatch(candidate) or compact_re.fullmatch(candidate):
                break
            if clock_re.fullmatch(candidate):
                break
            if candidate.startswith("["):
                continue
            if candidate.casefold().startswith(("button:", "image:")):
                continue
            return candidate
        return ""

    starts = []
    for index, line in enumerate(lines):
        compact = compact_re.fullmatch(line)
        if compact:
            month, day_text = compact.group("month"), compact.group("day")
            clock_text = compact.group("clock")
            is_now = bool(compact.group("now"))
            title = (compact.group("title") or "").strip() or title_after(index + 1)
        else:
            date_match = date_only_re.fullmatch(line)
            if not date_match:
                continue
            month, day_text = date_match.group("month"), date_match.group("day")
            time_index = index + 1
            while time_index < min(index + 5, len(lines)) and not lines[time_index]:
                time_index += 1
            if time_index >= len(lines):
                continue
            time_match = clock_re.fullmatch(lines[time_index])
            if not time_match:
                continue
            clock_text = time_match.group("clock")
            is_now = bool(time_match.group("now"))
            if (not is_now and time_index + 1 < len(lines)
                    and lines[time_index + 1].casefold() == "now"):
                is_now = True
            title = title_after(time_index + 1)

        is_placeholder = title.casefold() in {
            "movie", "movie to be announced", "tba", "to be announced"
        }
        if title.casefold() in ignored and not is_placeholder:
            title = ""
        try:
            schedule_day = resolve_day(month, day_text)
            clock_time = datetime.strptime(
                clock_text.upper().replace(" ", ""), "%I:%M%p"
            ).time()
        except ValueError:
            continue
        # Resolve wall clocks to real instants before sorting. On spring-forward
        # days a skipped wall clock cannot define a programme or boundary. On
        # fall-back days an observed backward clock during the repeated hour
        # identifies the second occurrence; retain separate UTC instants.
        naive = datetime.combine(schedule_day, clock_time)
        candidates = sorted({
            local.astimezone(timezone.utc)
            for fold in (0, 1)
            for local in (naive.replace(tzinfo=source_zone, fold=fold),)
            if local.astimezone(timezone.utc).astimezone(source_zone).replace(tzinfo=None) == naive
        })
        if not candidates:
            continue
        start_source = candidates[0]
        if len(candidates) == 2 and starts:
            previous = starts[-1][0]
            previous_wall = previous.astimezone(source_zone).replace(tzinfo=None)
            if previous_wall.date() == naive.date():
                if previous_wall == naive:
                    # Identical consecutive cards continue to use the same
                    # instant; conflicting titles still fail closed below.
                    if previous in candidates:
                        start_source = previous
                elif previous_wall > naive and candidates[0] < previous < candidates[1]:
                    start_source = candidates[1]
                elif previous_wall < naive and candidates[0] < previous < candidates[1]:
                    start_source = candidates[1]
        starts.append((start_source, title, is_now))

    unique = {}
    for start, title, is_now in starts:
        previous_title, previous_now = unique.get(start, ("", False))
        if previous_title and title and previous_title.casefold() != title.casefold():
            raise ValueError(f"StreamingTVGuides has conflicting titles at {start.isoformat()}")
        unique[start] = (previous_title or title, is_now or previous_now)
    ordered = sorted(
        ((start, value[0], value[1]) for start, value in unique.items()),
        key=lambda row: row[0],
    )
    result = []
    for index, (start_source, title, is_now) in enumerate(ordered[:-1]):
        stop_source = ordered[index + 1][0]
        if not title or stop_source <= start_source or stop_source - start_source > timedelta(hours=8):
            continue
        result.append((
            la_boundary(start_source),
            la_boundary(stop_source),
            title,
            is_now,
        ))
    return result

def resolve_tvpassport_title(existing, incoming, start, generic_title=None):
    """Prefer a real same-source listing over the station-name filler at one start.

    Do not guess between two different named programmes. Case-only duplicates
    retain the original spelling; no timestamps or programme boundaries change.
    """
    if existing.casefold() == incoming.casefold():
        return existing
    if not existing:
        return incoming
    if not incoming:
        return existing
    if generic_title:
        generic = generic_title.casefold()
        if existing.casefold() == generic:
            return incoming
        if incoming.casefold() == generic:
            return existing
    raise ValueError(
        f"TV Passport conflicting titles at {fmt_dt(start)}: {existing!r} vs {incoming!r}"
    )


def parse_tvpassport_text(text, schedule_date, *, generic_title=None):
    """Parse TV Passport's visible time/title rows as Pacific-local starts."""
    lines = [re.sub(r"\s+", " ", line).strip() for line in (text or "").splitlines()]
    time_re = re.compile(r"^(\d{1,2}:\d{2}\s*[AP]M)$", re.I)
    excluded = {
        "today", "tomorrow", "your time zone", "select", "tv schedule for kapatid tv5",
        "about tv passport", "quick links", "tv listings",
    }
    found = []
    for index, line in enumerate(lines):
        match = time_re.fullmatch(line)
        if not match:
            continue
        title = ""
        for candidate in lines[index + 1:index + 4]:
            if time_re.fullmatch(candidate):
                break
            if (candidate and candidate.casefold() not in excluded
                    and not candidate.lower().startswith(("basketball games featuring", "newscast anchored", "a story of", "the longest", "host "))):
                title = candidate
                break
        try:
            clock_time = datetime.strptime(match.group(1).upper().replace(" ", ""), "%I:%M%p").time()
        except ValueError:
            continue
        found.append((clock_time, title))
    # Resolve Pacific wall clocks to actual instants. A fall-back clock
    # decrease is not midnight; spring-forward times that never occurred
    # cannot be treated as programme starts. Freeze offsets to keep the
    # two real 01:xx hours distinct during sorting and deduplication.
    def valid_instants(day, wall_time):
        naive = datetime.combine(day, wall_time)
        candidates = {}
        for fold in (0, 1):
            local = naive.replace(tzinfo=LA, fold=fold)
            utc = local.astimezone(timezone.utc)
            if utc.astimezone(LA).replace(tzinfo=None) == naive:
                candidates[utc] = la_boundary(local)
        return [candidates[utc] for utc in sorted(candidates)]

    result = []
    day = schedule_date
    previous_clock = None
    previous_start = None
    for clock_time, title in found:
        candidates = valid_instants(day, clock_time)
        # Equal-clock cards alone do not prove a fall-back transition;
        # retain the existing same-start conflict rule instead of guessing.
        if previous_clock == clock_time and previous_start is not None:
            start, prior_title = result[-1]
            result[-1] = (start, resolve_tvpassport_title(prior_title, title, start, generic_title))
            continue
        else:
            later = [item for item in candidates if previous_start is None or item > previous_start]
            if not candidates:
                # This local clock was skipped by the DST transition.
                # Do not let it manufacture a conflicting programme or
                # change the date of subsequent valid clock readings.
                continue
            if later:
                chosen = later[0]
            elif previous_clock is not None and previous_clock.hour >= 12 and clock_time.hour < 12:
                # A normal overnight rollover crosses from PM to AM.
                # A small backwards change within the same half-day is
                # not evidence of tomorrow and must not invent a date.
                day += timedelta(days=1)
                candidates = valid_instants(day, clock_time)
                if not candidates:
                    continue
                chosen = candidates[0]
            else:
                raise ValueError(f"TV Passport non-increasing programme time: {day} {clock_time}")
        result.append((chosen, title))
        previous_clock = clock_time
        previous_start = chosen
    return result


def refresh_tvpassport_tfc(root, *, source, clock):
    """Refresh TFC from its US TV Passport station guide, pinned to Pacific time.

    The source's listed starts define each programme boundary. The currently
    airing programme is clipped at 'now' so elapsed history is preserved while
    the confirmed current listing replaces any conflicting future slice.
    """
    today = clock().astimezone(LA).date()
    entries = []
    loaded_days = []
    for offset in range(4):
        day = today + timedelta(days=offset)
        body = source.fetch_day_text(day)
        day_rows = parse_tvpassport_text(body, day)
        if len(day_rows) < 8:
            raise RuntimeError(
                f"TV Passport returned only {len(day_rows)} parseable TFC listings for {day}; "
                "previous guide preserved."
            )
        entries.extend(day_rows)
        loaded_days.append(day.isoformat())

    entries.sort(key=lambda row: row[0])
    deduped = {}
    for start, title in entries:
        if start not in deduped:
            deduped[start] = title
        elif deduped[start].casefold() != title.casefold():
            raise RuntimeError(
                f"TV Passport conflicting TFC titles at {fmt_dt(start)}: "
                f"{deduped[start]!r} vs {title!r}"
            )

    normalized = sorted(deduped.items(), key=lambda row: row[0])
    now = clock().astimezone(LA)
    rows = []
    for index, (start, title) in enumerate(normalized[:-1]):
        stop = normalized[index + 1][0]
        if stop <= start or stop - start > timedelta(hours=8):
            continue
        if stop <= now:
            continue
        # Preserve the elapsed part of a currently airing old XML entry;
        # replace only the still-future portion with the confirmed source row.
        effective_start = max(start, now)
        if stop <= effective_start:
            continue
        row = ET.Element(
            "programme",
            {"start": fmt_dt(effective_start), "stop": fmt_dt(stop), "channel": "tfc"},
        )
        ET.SubElement(row, "title", {"lang": "en"}).text = title
        rows.append(row)

    if len(rows) < source.config.min_rows:
        raise RuntimeError(
            f"TV Passport supplied only {len(rows)} bounded current/future TFC rows; "
            "previous guide preserved."
        )

    added, skipped, markers, replaced = merge_verified_future_programmes_with_coverage(
        root, "tfc", rows, clock, hours=3
    )
    print("TFC: TV Passport Pacific schedule dates loaded: " + ", ".join(loaded_days))
    print(
        f"TFC: TV Passport verified refresh added {added}, replaced {replaced} conflicting "
        f"future rows, skipped {skipped}, replaced {markers} gap markers; "
        "elapsed programme history preserved."
    )
    return len(rows)


def refresh_tvpassport_kapatid(root, *, source, clock):
    """Refresh the verified station; a partial far-future page is not a failed poll."""
    channel_id = "kapatid_tv5"
    today = clock().astimezone(LA).date()
    entries = []
    dates_ok = []
    minimum = DEFAULT_REGISTRY[channel_id].min_rows
    for offset in range(4):
        day = today + timedelta(days=offset)
        try:
            body = source.fetch_day_text(day)
        except TVPassportPageUnavailable as exc:
            if offset == 0:
                raise
            # A distant unpublished/unreachable page is not evidence that the
            # already verified dates are invalid. Stop at the first missing
            # date; the existing minimum-row, fresh and merged coverage gates
            # still decide whether those earlier pages are sufficient.
            print(f"Kapatid TV5: future date {day} unavailable ({exc}); validating earlier verified dates.")
            break
        rows = parse_tvpassport_text(body, day, generic_title="Kapatid TV5")
        if not rows:
            if offset == 0:
                raise RuntimeError("TV Passport has no parseable Kapatid listings for the current day")
            # Do not derive a stop across a missing calendar-day page or use
            # later days to disguise an incomplete earlier publication.
            print(f"Kapatid TV5: no listings for future date {day}; retaining earlier verified dates only.")
            break
        if len(rows) < minimum:
            print(f"Kapatid TV5: {day} has {len(rows)} listed starts; validating the aggregate bounded current/future schedule rather than rejecting a partial date.")
        entries.extend(rows)
        dates_ok.append(day.isoformat())
    deduped = {}
    for start, title in entries:
        if start not in deduped:
            deduped[start] = title
        else:
            try:
                deduped[start] = resolve_tvpassport_title(
                    deduped[start], title, start, generic_title="Kapatid TV5"
                )
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc
    normalized = sorted(deduped.items(), key=lambda row: row[0])
    # TV Passport's Pacific broadcast day can begin at 03:00, not midnight.
    # The previous dated page contains the early morning starts (and the
    # shared first start on today's page). Fetch it only when needed, and
    # require that shared boundary; never infer across a missing page.
    now = clock().astimezone(timezone.utc)
    first = normalized[0][0]
    if (first.astimezone(timezone.utc) > now + timedelta(minutes=5)
            and first.astimezone(LA).date() == today
            and first.astimezone(LA).hour < 8):
        yesterday = today - timedelta(days=1)
        try:
            prior_body = source.fetch_day_text(yesterday)
        except TVPassportPageUnavailable as exc:
            # Do not require this extra historical page when the existing real
            # on-air programme independently bridges today's first start.
            # Without that exact bridge, require_fresh_source_coverage fails.
            print(f"Kapatid TV5: previous broadcast date unavailable ({exc}); checking verified existing prefix.")
            prior = []
        else:
            prior = parse_tvpassport_text(prior_body, yesterday, generic_title="Kapatid TV5")
        prefix = [(start, title) for start, title in prior
                  if now - timedelta(hours=8) <= start.astimezone(timezone.utc)
                  <= first.astimezone(timezone.utc)]
        if (prefix and prefix[-1][0] == first and
                any(start.astimezone(timezone.utc) <= now for start, _ in prefix[:-1])):
            for start, title in prefix:
                deduped[start] = (resolve_tvpassport_title(deduped[start], title, start,
                                    generic_title="Kapatid TV5")
                                  if start in deduped else title)
            normalized = sorted(deduped.items(), key=lambda row: row[0])
            print(f"Kapatid TV5: verified previous broadcast-day carryover from {yesterday}.")
    previous = [clone_element(row) for row in root.findall(f"programme[@channel='{channel_id}']")]
    try:
        # The same independent next-start boundaries, unbounded-tail quarantine
        # and eight-hour maximum used in reconciliation also validate source evidence.
        source_only = ET.Element("tv")
        reconcile_source_channel(source_only, channel_id, normalized,
            source_name="TV Passport (Pacific / America/Los_Angeles)", clock=clock)
        source_rows = source_only.findall("programme")
        if len(source_rows) < minimum:
            raise RuntimeError(f"TV Passport supplied only {len(source_rows)} bounded current/future Kapatid programmes; expected at least {minimum}")
        require_fresh_source_coverage(source_rows, previous, clock(), channel_id=channel_id)
        count = reconcile_source_channel(root, channel_id, normalized,
            source_name="TV Passport (Pacific / America/Los_Angeles)", clock=clock)
        require_future_coverage([row for row in root.findall(f"programme[@channel='{channel_id}']")
                                 if not is_explicit_gap_marker(row)], clock(), hours=3, gap_minutes=5)
    except Exception:
        for row in list(root.findall(f"programme[@channel='{channel_id}']")):
            root.remove(row)
        root.extend(previous)
        raise
    print("Kapatid TV5: TV Passport Pacific guide dates loaded: " + ", ".join(dates_ok))
    print(f"Kapatid TV5: verified {len(source_rows)} bounded current/future rows; {count} gap-filled; existing programmes preserved.")
    return count


def parse_clickthecity_json(payload, *, expected_netid=None, expected_name=None, today=None):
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
    actual_name = " ".join(str(details.get("name") or "").split())
    if expected_name is not None and actual_name.casefold() != str(expected_name).strip().casefold():
        raise ValueError(
            f"ClickTheCity channel identity mismatch: expected name {expected_name!r}, "
            f"got {actual_name!r}"
        )
    sched_days = data.get("sched")
    if not isinstance(sched_days, list):
        raise ValueError("ClickTheCity JSON sched must be a list")
    if not sched_days:
        return []

    def parse_day(label):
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
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                candidates.append(datetime.strptime(f"{month_day} {year}", "%B %d %Y").date())
            except ValueError:
                continue
        if not candidates:
            raise ValueError(f"Invalid ClickTheCity date: {label!r}")
        candidate = min(candidates, key=lambda d: abs((d - today).days))
        # Never turn a stale date into a programme a year in the future.
        # Retain yesterday's cross-midnight boundary and the updater's
        # existing 14-day future horizon; ignore unrelated dated groups.
        if not today - timedelta(days=1) <= candidate <= today + timedelta(days=14):
            return None
        weekday_match = re.match(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),", label.strip(), re.I)
        if weekday_match and candidate.strftime("%A").casefold() != weekday_match.group(1).casefold():
            raise ValueError(f"ClickTheCity weekday does not match date {label!r}")
        return candidate

    # A source may repeat a day group or return groups out of order.
    # Index by actual date/time, not by response position.
    titles_by_start = {}
    for day_obj in sched_days:
        if not isinstance(day_obj, dict):
            raise ValueError("ClickTheCity schedule day must be an object")
        day = parse_day(day_obj.get("date"))
        if day is None:
            continue
        items = day_obj.get("sched")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_title = item.get("title")
            title = " ".join(raw_title.split()) if isinstance(raw_title, str) else ""
            raw_time = item.get("time")
            time_text = " ".join(raw_time.split()) if isinstance(raw_time, str) else ""
            try:
                local_time = datetime.strptime(time_text.upper(), "%I:%M %p").time()
            except ValueError:
                continue
            start = datetime.combine(day, local_time).replace(tzinfo=manila)
            titles = titles_by_start.setdefault(start, {})
            if len(title) >= 2:
                titles.setdefault(title.casefold(), title)

    all_starts = sorted(titles_by_start)
    result = []
    for start, stop in zip(all_starts, all_starts[1:]):
        titles = titles_by_start[start]
        # A missing or ambiguous title is still a known start boundary. It
        # must not lengthen the preceding show or become a guessed listing.
        # Do not infer a boundary across an entirely missing calendar day.
        if len(titles) == 1 and (stop.date() - start.date()).days <= 1:
            result.append((start, stop, next(iter(titles.values()))))
    return result
def require_future_coverage(
    rows, now, hours=3, gap_minutes=5, *,
    allow_gma_daily_signon=False, allow_kapamilya_daily_signon=False,
    allow_tv5_daily_signon=False, allow_pbo_daily_signon=False,
    allow_gtv_0600_daily_signon=False,
):
    """Require three hours of listed programmes, with exact daily sign-on exceptions.

    GMA and GTV have a verified 05:30 Asia/Manila daily start. Run #832 also
    recorded Kapamilya Channel's first bounded listing at 02:00 Manila, and
    production run #839 repeatedly observed TV5's first listing at 04:30 Manila.
    Run #1099 verified TV5's Saturday first listing at 07:00 Manila, with
    identity-verified listings continuously through 10:00 and beyond.
    These channel-specific daily sign-ons are allowed only at the exact times,
    the refresh occurring before that listing. These narrowly scoped
    exceptions leave the pre-listing interval blank; they do not count it as
    programme coverage. In every case, the first source row must be at the
    exact configured time on the current Manila date, followed by three
    continuous hours of real listings.
    """
    cursor = now.astimezone(timezone.utc).replace(microsecond=0)
    horizon = cursor + timedelta(hours=hours)
    tolerance = timedelta(minutes=gap_minutes)
    intervals = []
    for row in rows:
        start, stop = parse_dt(row.get("start")), parse_dt(row.get("stop"))
        if start and stop and stop > start:
            intervals.append((start.astimezone(timezone.utc), stop.astimezone(timezone.utc)))
    intervals.sort()

    first_future = next(
        ((start, stop) for start, stop in intervals if stop > cursor),
        None,
    )
    if first_future and first_future[0] > cursor + tolerance:
        first_start_local = first_future[0].astimezone(ZoneInfo("Asia/Manila"))
        now_local = now.astimezone(ZoneInfo("Asia/Manila"))
        permitted_signons = []
        if allow_gma_daily_signon:
            permitted_signons.append((5, 30, "GMA/GTV"))
        if allow_gtv_0600_daily_signon:
            permitted_signons.append((6, 0, "GTV 06:00"))
        if allow_kapamilya_daily_signon:
            permitted_signons.append((2, 0, "Kapamilya Channel"))
        if allow_tv5_daily_signon:
            permitted_signons.append((4, 30, "TV5"))
            # Source network 5, run #1099: Saturday 07:00 Manila, not
            # a mid-broadcast gap. Still require three real hours from sign-on.
            if first_start_local.weekday() == 5:
                permitted_signons.append((7, 0, "TV5 Saturday"))
        if allow_pbo_daily_signon:
            permitted_signons.append((1, 30, "PBO"))
        matched_signon = next(
            (
                label for hour, minute, label in permitted_signons
                if first_start_local.date() == now_local.date()
                and first_start_local.hour == hour
                and first_start_local.minute == minute
                and first_start_local.second == 0
                and now_local < first_start_local
            ),
            None,
        )
        if not matched_signon:
            raise RuntimeError(
                f"source has a {int((first_future[0] - cursor).total_seconds() // 60)}-minute "
                f"gap before the next listing; refusing to replace the working guide"
            )
        # The source has no listed programme before its 05:30 Manila daily
        # start. Preserve that as an honest blank interval; do not fabricate a
        # programme or count the blank interval as covered.
        cursor = first_future[0]
        horizon = cursor + timedelta(hours=hours)
        print(
            f"ClickTheCity {matched_signon} daily sign-on: first verified listing "
            f"is {first_start_local:%H:%M} Asia/Manila; leaving the earlier "
            f"unlisted interval blank and requiring {hours} hours of continuous "
            "listings from sign-on."
        )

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

def require_fresh_source_coverage(source_rows, previous, now, *, channel_id, **signon):
    """Validate fresh rows, with one tightly bounded, existing on-air prefix.

    Some sources omit a programme already in progress. Only an existing real
    programme that covers now and ends exactly at the first new source start
    may bridge that prefix. All three hours after the new start must be fresh
    and independently covered, and the merged guide must still pass the normal
    production gate. Historical/future rows cannot hide gaps inside the batch.
    """
    real = [row for row in source_rows if not is_explicit_gap_marker(row)
            and (row.findtext("title") or "").strip()]
    try:
        require_future_coverage(real, now, hours=3, gap_minutes=5, **signon)
        return
    except RuntimeError as original:
        now_utc = now.astimezone(timezone.utc)
        starts = [parse_dt(row.get("start")).astimezone(timezone.utc) for row in real
                  if parse_dt(row.get("start")) and parse_dt(row.get("stop"))
                  and parse_dt(row.get("stop")).astimezone(timezone.utc) > now_utc]
        first = min(starts, default=None)
        if first is None or not now_utc < first <= now_utc + timedelta(hours=3):
            raise
        bridges = [row for row in previous if row.get("channel") == channel_id
                   and not is_explicit_gap_marker(row) and (row.findtext("title") or "").strip()
                   and parse_dt(row.get("start")) and parse_dt(row.get("stop"))
                   and parse_dt(row.get("start")).astimezone(timezone.utc) <= now_utc
                   and parse_dt(row.get("stop")).astimezone(timezone.utc) == first
                   and first - parse_dt(row.get("start")).astimezone(timezone.utc) <= timedelta(hours=8)]
        if len(bridges) != 1:
            raise original
        # No daily sign-on exceptions or old rows within the fresh batch.
        require_future_coverage(real, first, hours=3, gap_minutes=5)
        require_future_coverage(bridges + real, now, hours=3, gap_minutes=5)
        print(f"VERIFIED CURRENT-PROGRAMME BRIDGE [{channel_id}]: existing on-air programme ends exactly at new authoritative listing {first.isoformat()}; fresh source covers next three hours independently.")


def merge_missing_programmes(root, channel_id, rows):
    """Apply one channel's gap fill atomically; do not leak a partially applied merge."""
    rows = list(rows)
    if any(row.get("channel") != channel_id for row in rows):
        raise ValueError(f"{channel_id}: source supplied a row belonging to a different channel")
    original_children = list(root)
    try:
        return _merge_missing_programmes(root, channel_id, rows)
    except Exception:
        # The merge only adds/removes/clones children; existing real elements
        # themselves are never edited. Restoring references also preserves order.
        root[:] = original_children
        raise


def _merge_missing_programmes(root, channel_id, rows):
    """Fill uncovered slices of source intervals without editing real existing shows.

    Incoming rows are clipped against existing real programmes so an overlap
    does not discard an otherwise valid programme's uncovered portions.
    """
    # Parse each incoming and existing timestamp once, and keep only existing
    # intervals intersecting the batch's full time range. This prevents the
    # indefinitely retained XML history from being reparsed for every new row.
    prepared = []
    skipped = 0
    for incoming in rows:
        start, stop = parse_dt(incoming.get("start")), parse_dt(incoming.get("stop"))
        title = " ".join((incoming.findtext("title") or "").split())
        if not start or not stop or stop <= start or not title or is_explicit_gap_marker(incoming):
            skipped += 1
            continue
        prepared.append((start, stop, incoming))
    if not prepared:
        return 0, skipped, 0
    prepared.sort(key=lambda item: item[0])
    batch_start, batch_stop = prepared[0][0], max(item[1] for item in prepared)
    existing = []
    for old in root.findall(f"programme[@channel='{channel_id}']"):
        old_start, old_stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
        if old_start and old_stop and old_start < batch_stop and old_stop > batch_start:
            existing.append((old, old_start, old_stop, is_explicit_gap_marker(old)))
    added = markers_replaced = 0
    for start, stop, incoming in prepared:
        markers = []
        occupied = []
        for old, old_start, old_stop, marker in existing:
            if old_stop <= start or old_start >= stop:
                continue
            if marker:
                markers.append((old, old_start, old_stop, marker))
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
        for marker, marker_start, marker_stop, marker_flag in markers:
            root.remove(marker)
            existing.remove((marker, marker_start, marker_stop, marker_flag))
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
                    existing.append((fragment, frag_start, frag_stop, True))
            markers_replaced += 1
        for piece_start, piece_stop in pieces:
            if piece_stop <= piece_start:
                continue
            row = clone_element(incoming)
            row.set("start", fmt_dt(piece_start))
            row.set("stop", fmt_dt(piece_stop))
            root.append(row)
            existing.append((row, piece_start, piece_stop, False))
            added += 1
        if not pieces:
            skipped += 1
    return added, skipped, markers_replaced

def merge_verified_future_programmes(root, channel_id, rows, clock):
    """Reject cross-channel rows and restore the original tree if replacement fails."""
    rows = list(rows)
    if any(row.get("channel") != channel_id for row in rows):
        raise ValueError(f"{channel_id}: source supplied a row belonging to a different channel")
    original_children = list(root)
    try:
        return _merge_verified_future_programmes(root, channel_id, rows, clock)
    except Exception:
        root[:] = original_children
        raise


def _merge_verified_future_programmes(root, channel_id, rows, clock):
    """Replace only conflicting future intervals with fully verified source rows.

    Past entries are immutable. If an old entry crosses the current time, its
    already elapsed portion is retained and only the overlapping future slice
    is replaced. Any non-overlapping fragments of old entries are preserved.
    """
    now = clock().astimezone(timezone.utc)
    existing = list(root.findall(f"programme[@channel='{channel_id}']"))
    added = skipped = markers_replaced = programmes_replaced = 0

    for incoming in sorted(rows, key=programme_sort_key):
        start, stop = parse_dt(incoming.get("start")), parse_dt(incoming.get("stop"))
        title = " ".join((incoming.findtext("title") or "").split())
        # TFC constructs the currently airing source row with start=the clock
        # captured immediately before this merge. A second clock read can be a
        # few milliseconds later; reject genuinely stale rows, but tolerate
        # this tiny read-to-read skew so the authoritative active title can
        # replace the incorrect current XML row. The old row is still split at
        # the incoming start, preserving its elapsed history.
        starts_in_past = (
            start is not None
            and start.astimezone(timezone.utc) < now
            and now - start.astimezone(timezone.utc) > timedelta(seconds=5)
        )
        if (
            not start or not stop or stop <= start or starts_in_past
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
        result.append((la_boundary(start), title, la_boundary(stop)))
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
            def log_schedule_response(response):
                try:
                    request = response.request
                    if request.resource_type not in {"xhr", "fetch"}:
                        return
                    parsed_url = urlsplit(response.url)
                    content_type = response.headers.get("content-type", "")
                    print(
                        "CLICKTHECITY NETWORK RESPONSE: "
                        f"method={request.method} path={parsed_url.path} "
                        f"status={response.status} content_type={content_type[:80]}"
                    )
                    if "json" not in content_type.casefold():
                        return
                    payload = response.json()
                    if not isinstance(payload, dict):
                        print(
                            "CLICKTHECITY NETWORK JSON SHAPE: "
                            f"path={parsed_url.path} root_type={type(payload).__name__}"
                        )
                        return
                    data = payload.get("data")
                    details = data.get("details") if isinstance(data, dict) else None
                    sched = data.get("sched") if isinstance(data, dict) else None
                    row_count = sum(
                        len(day.get("sched", []))
                        for day in (sched if isinstance(sched, list) else [])
                        if isinstance(day, dict) and isinstance(day.get("sched"), list)
                    )
                    print(
                        "CLICKTHECITY NETWORK JSON SHAPE: "
                        f"path={parsed_url.path} root_keys={sorted(payload.keys())[:20]} "
                        f"data_keys={sorted(data.keys())[:20] if isinstance(data, dict) else []} "
                        f"network_id={str((details or {}).get('network_id', ''))[:24]} "
                        f"channel={str((details or {}).get('name', ''))[:80]} "
                        f"schedule_days={len(sched) if isinstance(sched, list) else 0} "
                        f"schedule_rows={row_count}"
                    )
                except Exception as exc:
                    print(
                        "CLICKTHECITY NETWORK RESPONSE DIAGNOSTIC ERROR: "
                        f"{type(exc).__name__}: {str(exc)[:180]}"
                    )

            # Capture browser data requests as well as rendered text. The path
            # and JSON shape reveal the live SPA contract without logging query
            # strings, cookies, authorization headers, or raw response bodies.
            page.on("response", log_schedule_response)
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
    """Fetch a dated schedule for ClickTheCity-owned channels only."""
    source_config = getattr(source, "config", None)
    if getattr(source_config, "channel_id", "") == "cinemaone":
        raise RuntimeError(
            "Cinema One is exclusively owned by StreamingTVGuides; "
            "ClickTheCity schedule retrieval is prohibited."
        )
    manila_today = clock().astimezone(ZoneInfo("Asia/Manila")).date()
    # The legacy POST is experimental: the live site may return only a SPA shell.
    # The scheduled workflow probes ClickTheCity-owned channels separately and
    # does not use this response as schedule data unless explicitly enabled.
    fetch_errors = []
    structured_api_empty = False
    api_rows = []

    # Configured ClickTheCity network IDs use the structured JSON schedule only.
    # HTML/browser parsing is not an authorized fallback for these source owners.
    netid = str(getattr(source_config, "source_id", "") or "").strip()
    if netid and netid != "0":
        api_url = f"https://www.clickthecity.com/api/tv/channels/{netid}/schedule"
        try:
            response = source.get(api_url, 45)
            payload = json.loads(response.decode("utf-8", errors="replace"))
            parsed_rows = parse_clickthecity_json(
                payload, expected_netid=netid, today=manila_today,
            )
            api_rows = [
                (la_boundary(start), title, la_boundary(stop))
                for start, stop, title in parsed_rows
            ]
            if api_rows:
                print(
                    f"ClickTheCity structured API returned {len(api_rows)} "
                    f"bounded, identity-verified row(s) for network_id {netid} "
                    f"(configured min_rows diagnostic={minimum_rows}): "
                    + "; ".join(
                        f"{start:%Y-%m-%d %H:%M} {title} → {stop:%H:%M} LA"
                        for start, title, stop in api_rows[:12]
                    )
                )
                # The production source-only and combined 3-hour coverage gates
                # validate these rows. Do not consult the less reliable public page.
            else:
                structured_api_empty = True
                fetch_errors.append(
                    f"structured API {netid}: zero bounded rows; "
                    f"configured minimum is {minimum_rows}"
                )
                print(
                    f"ClickTheCity structured API returned zero bounded rows for "
                    f"network_id {netid}; no HTML/browser fallback is permitted, "
                    "so the last-known-good guide will be preserved."
                )
        except Exception as exc:
            fetch_errors.append(f"structured API {netid} failed: {exc}")

    # Configured ClickTheCity network IDs have an authoritative structured
    # schedule endpoint. Its rows contain starts/titles only; the parser
    # derives stops from the next independently listed start and drops the
    # final unbounded row. Do not replace these verified rows with the public
    # HTML/browser fallback: that page can be unavailable or expose a
    # truncated/one-day fragment, and its date parameter is not reliable.
    # The production 3-hour coverage gate decides whether these real bounded
    # rows are sufficient; if not, reconciliation preserves last-known-good.
    if netid and netid != "0":
        if api_rows:
            print(
                f"ClickTheCity network_id {netid}: using {len(api_rows)} "
                "bounded structured-API rows as the sole authoritative schedule; "
                "unbounded final listing remains excluded."
            )
            return api_rows
        if structured_api_empty:
            print(
                f"NO NEW DATA [ClickTheCity]: authoritative structured API "
                f"{netid} returned no bounded rows; preserving last-known-good."
            )
            return []
        raise RuntimeError(
            f"ClickTheCity authoritative structured API {netid} failed; "
            "refusing unreliable HTML/browser fallback. "
            + "; ".join(fetch_errors[-4:])
        )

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
    # The structured API is the primary source. When its payload is thin,
    # probe only the canonical dated page and one beta-host fallback. Earlier
    # code tried five query variants on two hosts (20 direct requests plus
    # 10 browser launches per channel), even when every rendered page showed
    # the same short schedule. That redundant sweep made scheduled runs exceed
    # their 30-minute budget without producing additional verified listings.
    page_bases = [url]
    if "www.clickthecity.com" in url:
        page_bases.append(url.replace("www.clickthecity.com", "beta.clickthecity.com"))

    def dated_url(base_url, requested_day):
        if requested_day == manila_today:
            return base_url
        parts = urlsplit(base_url)
        query = parse_qs(parts.query, keep_blank_values=True)
        query["date"] = [requested_day.isoformat()]
        return urlunsplit((
            parts.scheme, parts.netloc, parts.path,
            urlencode(query, doseq=True), parts.fragment,
        ))

    dated_pages = []
    # Fetch tomorrow for every ClickTheCity owner so a next-day first start can
    # establish today's final boundary when continuity is verified.
    requested_days = (manila_today, manila_today + timedelta(days=1))
    for requested_day in requested_days:
        accepted = None
        best_direct = None
        best_browser = None
        attempted = []
        direct_candidates = []
        browser_candidates = []
        if requested_day == manila_today:
            for base_url in page_bases:
                page_url = dated_url(base_url, requested_day)
                browser_candidates.append(page_url)
                direct_candidates.extend((
                    "https://r.jina.ai/http://" + page_url.removeprefix("https://").removeprefix("http://"),
                    page_url,
                ))
        else:
            # Tomorrow is only a boundary check, not a second full scrape.
            # One canonical dated-page request keeps the refresh bounded.
            direct_candidates.append(dated_url(url, requested_day))
        for candidate in dict.fromkeys(direct_candidates):
            try:
                raw = source.get(candidate, 45).decode("utf-8", errors="replace")
                page_day, page_entries, page_text = parse_clickthecity_text(raw)
                attempted.append(f"{candidate} => {page_day}, {len(page_entries)} rows")
                if page_day == requested_day:
                    candidate_data = (page_entries, page_text, candidate)
                    if len(page_entries) >= minimum_rows:
                        accepted = candidate_data
                        break
                    # A one-row fragment cannot bound any programme. Keep a
                    # multi-row direct result as a fallback, but continue to
                    # Chromium for today's fuller rendered schedule.
                    if len(page_entries) >= 2 and (
                        best_direct is None or len(page_entries) > len(best_direct[0])
                    ):
                        best_direct = candidate_data
            except Exception as exc:
                fetch_errors.append(f"{candidate}: {exc}")

        # Chromium is the expensive fallback. Use it for today's page only;
        # tomorrow's page is used solely when its dated direct response is
        # independently verifiable. If tomorrow is not published, do not
        # manufacture a boundary.
        if accepted is None and requested_day == manila_today:
            for browser_url in dict.fromkeys(browser_candidates):
                try:
                    rendered = _fetch_clickthecity_browser_text(browser_url)
                    page_day, page_entries, page_text = parse_clickthecity_text(rendered)
                    attempted.append(f"browser {browser_url} => {page_day}, {len(page_entries)} rows")
                    if page_day == requested_day:
                        candidate_data = (page_entries, page_text, browser_url)
                        if len(page_entries) >= minimum_rows:
                            accepted = candidate_data
                            break
                        if len(page_entries) >= 2 and (
                            best_browser is None or len(page_entries) > len(best_browser[0])
                        ):
                            best_browser = candidate_data
                except Exception as exc:
                    fetch_errors.append(f"browser {browser_url}: {exc}")

        if accepted is None:
            candidates = [candidate for candidate in (best_direct, best_browser) if candidate]
            if candidates:
                accepted = max(candidates, key=lambda candidate: len(candidate[0]))

        if accepted is None:
            # Some ClickTheCity channels publish only today's schedule. Keep
            # today's verified page when tomorrow is not available; its final
            # row remains unbounded and is quarantined rather than guessed.
            if (
                requested_day > manila_today
                and dated_pages
                and dated_pages[-1][0] == manila_today
            ):
                print(
                    f"ClickTheCity next-day schedule is not published yet for "
                    f"network_id {netid or 'page-only'}; retaining today's verified listings."
                )
                break
            if api_rows:
                print(
                    f"ClickTheCity network_id {netid}: dated-page fallback did not "
                    "produce a verified schedule; retaining structured API rows "
                    "for the unchanged production coverage gate."
                )
                return api_rows
            if structured_api_empty and netid != "0":
                print(
                    f"NO NEW DATA [ClickTheCity]: structured API {netid} was valid but empty "
                    f"and no bounded dated page listings were available; next poll will retry."
                )
                return []
            detail = "; ".join(attempted[-4:])
            preview = re.sub(r"\s+", " ", page_text if "page_text" in locals() else "")[:180]
            raise RuntimeError(
                f"ClickTheCity could not verify a {requested_day} schedule for "
                f"{getattr(source_config, 'source_id', 'unknown')} (minimum "
                f"{minimum_rows} rows). Attempts: {detail}. Preview: {preview}. "
                + "; ".join(fetch_errors[-4:])
            )
        entries_for_day, _, accepted_url = accepted
        print(
            f"ClickTheCity dated page verified: {requested_day}; "
            f"{len(entries_for_day)} rows; {accepted_url}"
        )
        dated_pages.append((requested_day, entries_for_day))

    # Convert each dated page to Manila instants, then to LA. Within a dated
    # page, the next listed start bounds the previous listing. At the day
    # boundary, only infer continuity when the cross-midnight gap is no larger
    # than the median interval observed on the preceding day's own schedule.
    # Otherwise leave that final row explicitly unbounded for quarantine.
    manila_zone = ZoneInfo("Asia/Manila")
    starts_by_day = {}
    for schedule_day, page_entries in dated_pages:
        rows_for_day = []
        for time_text, title in page_entries:
            local_time = datetime.strptime(
                time_text.upper().replace(" ", ""), "%I:%M%p"
            ).time()
            start_manila = datetime.combine(
                schedule_day, local_time, tzinfo=manila_zone
            )
            rows_for_day.append((start_manila, title))
        rows_for_day.sort(key=lambda item: item[0])
        if any(b[0] <= a[0] for a, b in zip(rows_for_day, rows_for_day[1:])):
            raise RuntimeError(
                f"ClickTheCity returned duplicate or non-increasing starts for {schedule_day}."
            )
        starts_by_day[schedule_day] = rows_for_day

    la_entries = []
    for page_index, (schedule_day, day_rows) in enumerate(dated_pages):
        rows_for_day = starts_by_day[schedule_day]
        same_day_intervals = [
            (rows_for_day[i + 1][0] - rows_for_day[i][0]).total_seconds()
            for i in range(len(rows_for_day) - 1)
        ]
        typical_interval = (
            sorted(same_day_intervals)[len(same_day_intervals) // 2]
            if same_day_intervals else None
        )
        for index, (start_manila, title) in enumerate(rows_for_day):
            stop_manila = None
            if index + 1 < len(rows_for_day):
                stop_manila = rows_for_day[index + 1][0]
            elif page_index + 1 < len(dated_pages):
                next_day_rows = starts_by_day[dated_pages[page_index + 1][0]]
                if next_day_rows:
                    candidate_stop = next_day_rows[0][0]
                    gap_seconds = (candidate_stop - start_manila).total_seconds()
                    if (
                        typical_interval is not None
                        and gap_seconds > 0
                        and gap_seconds <= typical_interval
                    ):
                        stop_manila = candidate_stop
                    else:
                        print(
                            f"ClickTheCity overnight boundary left unresolved for "
                            f"{title!r}: next listing is {gap_seconds / 3600:.2f}h later "
                            f"and does not establish continuity."
                        )
            la_start = la_boundary(start_manila)
            la_stop = la_boundary(stop_manila) if stop_manila else None
            la_entries.append((la_start, title, la_stop))

    la_entries.sort(key=lambda item: item[0])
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


def _uncovered_intervals(existing, start, stop):
    """Find gaps inside a source window using sorted real programme intervals."""
    cursor = start
    gaps = []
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
    return gaps


def _uncovered_clickthecity_source_intervals(root, channel_id, source_rows):
    """Return uncovered pieces inside bounded source intervals after gap-only merge."""
    existing = []
    for program in root.findall(f"programme[@channel='{channel_id}']"):
        if is_explicit_gap_marker(program) or not (program.findtext("title") or "").strip():
            continue
        start, stop = parse_dt(program.get("start")), parse_dt(program.get("stop"))
        if start and stop and stop > start:
            existing.append((start, stop))
    existing.sort()
    gaps = []
    for source_row in source_rows:
        start, stop = parse_dt(source_row.get("start")), parse_dt(source_row.get("stop"))
        if start and stop and stop > start:
            gaps.extend(_uncovered_intervals(existing, start, stop))
    return gaps


def audit_clickthecity_2_8am(root, channel_id, source_rows):
    """Compare live bounded source intervals with XML during every LA 02:00–08:00 window."""
    manila = ZoneInfo("Asia/Manila")
    xml_rows = []
    for row in root.findall(f"programme[@channel='{channel_id}']"):
        if is_explicit_gap_marker(row) or not (row.findtext("title") or "").strip():
            continue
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

    # Reuse the already parsed snapshot for each clipped audit interval instead
    # of reparsing the entire channel archive for every source programme.
    real_intervals = sorted((start, stop) for start, stop, _ in xml_rows)
    exact_keys = {(start, stop, title.casefold()) for start, stop, title in xml_rows}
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
                exact_match = (start, stop, title.casefold()) in exact_keys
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
                wrong_gaps += len(_uncovered_intervals(real_intervals, clip_start, clip_stop))
                # Round-trip each converted LA instant through Manila. This
                # checks the actual zone rules (PST/PDT), not a fixed offset.
                if start.astimezone(manila).astimezone(timezone.utc) != start.astimezone(timezone.utc):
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


def replace_clickthecity_channel(
    root, channel_id, url, minimum_rows=8, *, source, clock, entries=None
):
    """Reconcile already-fetched ClickTheCity starts, fetching only when omitted."""
    if channel_id == "cinemaone":
        raise RuntimeError(
            "Cinema One is exclusively owned by StreamingTVGuides; "
            "ClickTheCity is prohibited for this channel."
        )
    if entries is None:
        entries = clickthecity_schedule(
            url, minimum_rows=minimum_rows, source=source, clock=clock
        )
    # Enforce the configured usable-row floor after unbounded/invalid rows
    # have been quarantined. This guard is intentionally channel-specific so
    # test doubles or unrelated legacy owners cannot weaken Cinema One safety.
    reconcile_minimum = minimum_rows if channel_id == "cinemaone" else None
    return reconcile_source_channel(
        root, channel_id, entries, source_name="ClickTheCity", clock=clock,
        minimum_rows=reconcile_minimum,
    )


def coalesce_streamingtvguides_poll_fragments(root, channel_id):
    """Join adjacent same-show STVG fragments split at poll-time seconds.

    StreamingTVGuides programme starts are minute-aligned. The old updater
    clipped an active row at each poll timestamp, creating adjacent fragments
    with identical titles and source attribution but non-zero seconds at the
    artificial boundary. Only those unmistakable poll-time boundaries are
    joined; minute-aligned boundaries (which may be genuine repeat airings)
    are left untouched.
    """
    rows = sorted(
        list(root.findall(f"programme[@channel='{channel_id}']")),
        key=lambda row: parse_dt(row.get("start")) or datetime.min.replace(tzinfo=LA),
    )
    merged = 0
    previous = None
    for row in rows:
        start = parse_dt(row.get("start"))
        stop = parse_dt(row.get("stop"))
        title = " ".join((row.findtext("title") or "").split()).casefold()
        desc = " ".join((row.findtext("desc") or "").split()).casefold()
        if not start or not stop or stop <= start or not title or not desc.startswith(
            "schedule source: streamingtvguides"
        ):
            previous = row
            continue
        if previous is not None:
            prev_stop = parse_dt(previous.get("stop"))
            prev_title = " ".join((previous.findtext("title") or "").split()).casefold()
            prev_desc = " ".join((previous.findtext("desc") or "").split()).casefold()
            canonical_desc = desc.replace("cinema one", "cinemaone")
            canonical_prev_desc = prev_desc.replace("cinema one", "cinemaone")
            if (
                prev_stop == start
                and prev_title == title
                and prev_desc.startswith("schedule source: streamingtvguides")
                and canonical_prev_desc == canonical_desc
                and start.second != 0
            ):
                previous.set("stop", row.get("stop"))
                root.remove(row)
                merged += 1
                continue
        previous = row
    return merged


def refresh_streamingtvguides_channel(root, *, channel_id, source, clock):
    """Replace a channel's covered future schedule using StreamingTVGuides UTC data."""
    body = source.fetch_schedule_text()
    now = clock().astimezone(LA)
    parsed = parse_streamingtvguides_text(body, now=now)
    if not parsed:
        sample_lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
        sample = " | ".join(sample_lines[:24])[:2400]
        raise RuntimeError(
            f"StreamingTVGuides returned no bounded {channel_id} listings; "
            f"rendered_chars={len(body or '')}; rendered_lines={len(sample_lines)}; "
            f"sample={sample!r}"
        )

    # A bounded source interval that contains the current instant is
    # sufficient evidence of the active programme. Some valid guide renders
    # omit the decorative "Now" label, so requiring that UI marker can reject
    # an otherwise complete schedule and block the entire channel refresh.
    active = [
        item for item in parsed
        if item[0] <= now < item[1]
    ]
    if len(active) != 1:
        raise RuntimeError(
            f"StreamingTVGuides must have exactly one bounded {channel_id} "
            f"programme covering the current time; found {len(active)}."
        )

    coverage = []
    new_rows = []
    real_programmes = 0
    placeholders_published = 0
    placeholders_quarantined = 0
    for start, stop, title, is_now in parsed:
        if stop <= now:
            continue
        # Keep the complete source interval for an airing programme. Clipping
        # this row to the poll time causes every refresh to split the same show.
        effective_start = start
        coverage.append((start, stop))
        normalized = " ".join(title.split())
        is_placeholder = normalized.casefold() in {
            "movie", "movie to be announced", "tba", "to be announced"
        }
        if is_placeholder and channel_id != "tfc":
            # Cinema One and every other STVG channel retain the strict
            # quarantine policy. Its source interval still counts as known
            # coverage below, but is not published as a programme.
            placeholders_quarantined += 1
            continue
        if is_placeholder:
            # FILPEHD explicitly publishes this bounded slot as a movie TBA.
            # Preserve the source's meaning and exact boundary; never invent
            # a film title.
            normalized = "Movie to be announced"
            placeholders_published += 1
        else:
            real_programmes += 1

        row = ET.Element(
            "programme",
            {"channel": channel_id, "start": fmt_dt(effective_start), "stop": fmt_dt(stop)},
        )
        ET.SubElement(row, "title", {"lang": "en"}).text = normalized
        description = (
            f"Schedule source: StreamingTVGuides {channel_id}; source times are UTC "
            "and converted to America/Los_Angeles. Stop time is the next listed start."
        )
        if is_placeholder:
            description += (
                " StreamingTVGuides identifies this bounded slot as a movie to be "
                "announced; no movie title has been supplied by the source."
            )
        ET.SubElement(row, "desc", {"lang": "en"}).text = description
        new_rows.append(row)

    # Keep the minimum-row safety threshold tied to actual named programmes;
    # publishing explicit TBA slots must not make a thin/broken source look healthy.
    if real_programmes < source.config.min_rows:
        raise RuntimeError(
            f"StreamingTVGuides supplied only {real_programmes} named bounded "
            f"{channel_id} programmes; minimum is {source.config.min_rows}. Previous guide preserved."
        )
    if not coverage:
        raise RuntimeError(f"StreamingTVGuides supplied no current/future {channel_id} coverage")

    # Repair legacy rows created by the former poll-time clipping behavior.
    # This is deliberately limited to adjacent, same-title STVG rows whose
    # shared boundary has non-zero seconds (source starts are minute-aligned).
    # This channel has a sole authoritative StreamingTVGuides owner. Replace
    # only the portions covered by the source's bounded intervals. Subtracting
    # those intervals (rather than clipping at poll-time) removes old refresh
    # fragments while preserving any unrelated history outside source coverage.
    previous = [
        clone_element(row)
        for row in root.findall(f"programme[@channel='{channel_id}']")
    ]
    try:
        coalesced = coalesce_streamingtvguides_poll_fragments(root, channel_id)
        if coalesced:
            print(
                f"{channel_id}: coalesced {coalesced} legacy StreamingTVGuides "
                "poll-time fragment(s)."
            )
        source_intervals = sorted(
            (start.astimezone(timezone.utc), stop.astimezone(timezone.utc))
            for start, stop in coverage
        )
        first_source_start = source_intervals[0][0]
        last_source_stop = max(stop for _, stop in source_intervals)
        for old in list(root.findall(f"programme[@channel='{channel_id}']")):
            old_start = parse_dt(old.get("start"))
            old_stop = parse_dt(old.get("stop"))
            if (not old_start or not old_stop or old_stop <= old_start
                    or old_stop <= first_source_start or old_start >= last_source_stop):
                continue
            remaining = [(old_start.astimezone(timezone.utc), old_stop.astimezone(timezone.utc))]
            for source_start, source_stop in source_intervals:
                next_remaining = []
                for segment_start, segment_stop in remaining:
                    if source_stop <= segment_start or source_start >= segment_stop:
                        next_remaining.append((segment_start, segment_stop))
                        continue
                    if segment_start < source_start:
                        next_remaining.append((segment_start, source_start))
                    if source_stop < segment_stop:
                        next_remaining.append((source_stop, segment_stop))
                remaining = next_remaining
                if not remaining:
                    break
            if remaining != [(old_start.astimezone(timezone.utc), old_stop.astimezone(timezone.utc))]:
                root.remove(old)
                for segment_start, segment_stop in remaining:
                    if segment_stop <= segment_start:
                        continue
                    preserved = clone_element(old)
                    preserved.set("start", fmt_dt(segment_start.astimezone(LA)))
                    preserved.set("stop", fmt_dt(segment_stop.astimezone(LA)))
                    root.append(preserved)

        root.extend(new_rows)
        # Coverage is about whether the authoritative source accounts for
        # the interval, not whether every slot has a named programme. A
        # bounded source TBA is explained coverage even when Cinema One's
        # publication policy quarantines that placeholder from XML.
        coverage_rows = [
            ET.Element("programme", {"start": fmt_dt(start), "stop": fmt_dt(stop)})
            for start, stop in coverage
        ]
        require_future_coverage(
            coverage_rows, clock(), hours=3, gap_minutes=5,
        )
    except Exception:
        for row in list(root.findall(f"programme[@channel='{channel_id}']")):
            root.remove(row)
        root.extend(previous)
        raise

    placeholder_status = (
        f"published {placeholders_published} source-provided TBA placeholder(s); "
        if channel_id == "tfc" else ""
    )
    quarantine_status = (
        f"quarantined {placeholders_quarantined} generic placeholder(s); "
        if placeholders_quarantined else ""
    )
    print(
        f"{channel_id}: StreamingTVGuides refreshed {len(new_rows)} bounded programmes; "
        f"{placeholder_status}{quarantine_status}"
        "UTC converted to America/Los_Angeles; stale future rows replaced."
    )
    return len(new_rows)


def refresh_streamingtvguides_cinemaone(root, *, source, clock):
    """Backward-compatible Cinema One wrapper for the shared StreamingTVGuides refresh."""
    return refresh_streamingtvguides_channel(
        root, channel_id="cinemaone", source=source, clock=clock
    )


def reconcile_source_channel(root, channel_id, entries, *, source_name, clock, minimum_rows=None):
    """Gap-fill only bounded source intervals; preserve every existing programme."""
    if not entries:
        raise RuntimeError(
            f"{channel_id}: {source_name} returned no bounded dated listings; "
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
        if len(entry) > 2:
            if source_stop is None:
                quarantined += 1
                print(
                    f"{channel_id}: quarantined unbounded {source_name} row: "
                    f"{title!r} at {fmt_dt(start)}; no verified continuous boundary."
                )
                continue
            stop = source_stop
        elif index + 1 < len(entries):
            stop = entries[index + 1][0]
        else:
            quarantined += 1
            print(
                f"{channel_id}: quarantined final {source_name} row without stop: "
                f"{title!r} at {fmt_dt(start)}"
            )
            continue
        if stop.astimezone(timezone.utc) <= start.astimezone(timezone.utc):
            quarantined += 1
            print(f"{channel_id}: quarantined invalid source interval for {title!r}.")
            continue
        if stop.astimezone(timezone.utc) - start.astimezone(timezone.utc) > timedelta(hours=8):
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
            f"{source_name} schedule; Philippine time converted to America/Los_Angeles; "
            f"stop time taken from {stop_basis}."
        )
        new_rows.append(program)

    if minimum_rows is not None and len(new_rows) < minimum_rows:
        raise RuntimeError(
            f"{channel_id}: only {len(new_rows)} bounded, usable {source_name} "
            f"rows remain after quarantine; configured minimum is {minimum_rows}. "
            "The existing guide is preserved and this channel is not refreshed."
        )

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



def refresh_clickthecity_channel_with_coverage(
    root, channel_id, url, minimum_rows=8, *, source, clock
):
    """Refresh atomically, requiring fresh and final three-hour coverage.

    Only an exact currently airing prefix can bridge an omitted source row.
    Empty/short incoming source batches and internal gaps still fail closed.
    """
    previous = [
        clone_element(row)
        for row in root.findall(f"programme[@channel='{channel_id}']")
    ]
    try:
        # Fetch exactly once so source-only validation and reconciliation use
        # the same identity-verified snapshot.
        entries = clickthecity_schedule(
            url, minimum_rows=minimum_rows, source=source, clock=clock
        )
        if not entries:
            raise RuntimeError(
                f"{channel_id}: ClickTheCity returned no bounded source rows; "
                "preserving the last-known-good guide."
            )

        allow_daily_signon = channel_id in {"gma", "gtv"}
        allow_gtv_0600_signon = channel_id == "gtv"
        allow_kapamilya_signon = channel_id == "kapamilya_channel"
        allow_tv5_signon = channel_id == "tv5"
        allow_pbo_signon = channel_id == "pbo"
        source_only = ET.Element("tv")
        reconcile_source_channel(
            source_only, channel_id, entries,
            source_name="ClickTheCity", clock=clock,
        )
        source_real_rows = [
            row for row in source_only.findall(f"programme[@channel='{channel_id}']")
            if not is_explicit_gap_marker(row)
        ]
        require_fresh_source_coverage(
            source_real_rows, previous, clock(), channel_id=channel_id,
            allow_gma_daily_signon=allow_daily_signon,
            allow_gtv_0600_daily_signon=allow_gtv_0600_signon,
            allow_kapamilya_daily_signon=allow_kapamilya_signon,
            allow_tv5_daily_signon=allow_tv5_signon,
            allow_pbo_daily_signon=allow_pbo_signon,
        )

        # Reuse the prefetched entries; never make a second HTTP request.
        count = replace_clickthecity_channel(
            root, channel_id, url, minimum_rows=minimum_rows,
            source=source, clock=clock, entries=entries,
        )
        combined_real_rows = [
            row for row in root.findall(f"programme[@channel='{channel_id}']")
            if not is_explicit_gap_marker(row)
        ]
        require_future_coverage(
            combined_real_rows, clock(), hours=3, gap_minutes=5,
            allow_gma_daily_signon=allow_daily_signon,
            allow_gtv_0600_daily_signon=allow_gtv_0600_signon,
            allow_kapamilya_daily_signon=allow_kapamilya_signon,
            allow_tv5_daily_signon=allow_tv5_signon,
            allow_pbo_daily_signon=allow_pbo_signon,
        )
        return count
    except Exception:
        for row in list(root.findall(f"programme[@channel='{channel_id}']")):
            root.remove(row)
        root.extend(previous)
        raise

def parse_streamfix_text(raw, schedule_date):
    """Parse StreamFix's ordered daily listings and retain their confirmed starts."""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    try:
        start_at = next(i for i, line in enumerate(lines)
                        if line.lower() == "schedule for the whole day") + 1
    except StopIteration as exc:
        raise RuntimeError("StreamFix page has no whole-day schedule section") from exc
    end_at = next(
        (i for i in range(start_at, len(lines))
         if lines[i].lower().startswith("shows on ")),
        len(lines),
    )
    lines = lines[start_at:end_at]
    time_re = re.compile(r"^(1[0-2]|0?[1-9]):([0-5][0-9])\s*(AM|PM)$", re.I)
    ignored = {
        "image", "news", "drama", "variety show", "talk show", "game show",
        "reality show", "kids", "comedy", "film", "sport", "documentary",
    }
    current_day = schedule_date
    previous_minutes = None
    parsed = []
    for index, line in enumerate(lines):
        match = time_re.match(line)
        if not match:
            continue
        hour = int(match.group(1)) % 12
        if match.group(3).upper() == "PM":
            hour += 12
        minute = int(match.group(2))
        minute_of_day = hour * 60 + minute
        if previous_minutes is not None and minute_of_day <= previous_minutes:
            current_day += timedelta(days=1)
        previous_minutes = minute_of_day
        title = next(
            (candidate for candidate in lines[index + 1:]
             if not time_re.match(candidate) and candidate.lower() not in ignored
             and not candidate.lower().startswith(("up next", "where to watch"))
             and len(candidate) > 1),
            None,
        )
        if not title:
            continue
        manila = datetime.combine(current_day, datetime.min.time()).replace(
            hour=hour, minute=minute, tzinfo=ZoneInfo("Asia/Manila")
        )
        parsed.append((manila.astimezone(LA), title, None))
    unique = {}
    for start, title, stop in parsed:
        unique[start] = (start, title, stop)
    ordered = sorted(unique.values(), key=lambda item: item[0])
    if len(ordered) < 8:
        raise RuntimeError(f"StreamFix returned only {len(ordered)} schedule starts")
    return ordered


def replace_streamfix_channel(root, channel_id, *, source, clock):
    """Fetch StreamFix's LA-date-selected schedule and reconcile verified rows."""
    la_today = clock().astimezone(LA).date()
    raw = source.fetch_schedule(la_today)
    # StreamFix's den parameter is the LA date; its displayed schedule is Manila time.
    entries = parse_streamfix_text(raw, la_today + timedelta(days=1))
    return reconcile_source_channel(
        root, channel_id, entries, source_name="StreamFix", clock=clock
    )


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
    """Normalize language tags on imported English and Filipino guide text."""
    fixed = 0
    for program in root.findall("programme"):
        for tag in ("title", "desc"):
            element = program.find(tag)
            if element is not None and element.get("lang") == "zh":
                element.set("lang", "en")
                fixed += 1
    return fixed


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


def reconcile_combined_future_splits(root, channel_id, rows, now):
    """Correct a future overlong row only if the authoritative feed fully tiles it.

    A matching first title/start plus contiguous, bounded successor listings
    can prove that an older extended programme hid a later real programme.
    Never truncate on a sparse source, replace elapsed rows, or erase data
    beyond the complete source window.
    """
    incoming_by_start = {parse_dt(row.get("start")): row for row in rows}
    corrected = 0
    for old in list(root.findall(f"programme[@channel='{channel_id}']")):
        start, stop = parse_dt(old.get("start")), parse_dt(old.get("stop"))
        if not start or not stop or start < now or stop <= start or is_explicit_gap_marker(old):
            continue
        first = incoming_by_start.get(start)
        old_title = " ".join((old.findtext("title") or "").split()).casefold()
        first_title = " ".join((first.findtext("title") or "").split()).casefold() if first is not None else ""
        if not old_title or first_title != old_title:
            continue
        cursor, replacements = start, []
        while cursor < stop:
            row = incoming_by_start.get(cursor)
            if row is None:
                break
            end = parse_dt(row.get("stop"))
            if not end or end <= cursor or end > stop:
                break
            replacements.append(row)
            cursor = end
        if cursor != stop or len(replacements) < 2:
            continue
        # A complete bounded split is only safe if the old row is the sole
        # real programme intersecting that interval.
        other_overlap = False
        for other in root.findall(f"programme[@channel='{channel_id}']"):
            if other is old or is_explicit_gap_marker(other):
                continue
            left, right = parse_dt(other.get("start")), parse_dt(other.get("stop"))
            if left and right and left < stop and right > start:
                other_overlap = True
                break
        if other_overlap:
            continue
        root.remove(old)
        root.extend(clone_element(row) for row in replacements)
        corrected += 1
    return corrected


def refresh_allepgneedko_gma_channels(root, *, source, clock):
    """Gap-fill combined PH owners; reconcile fully evidenced future splits."""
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
                if is_explicit_gap_marker(source_program):
                    continue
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
            original_children = list(root)
            try:
                corrected = reconcile_combined_future_splits(root, target_id, rows, now_local)
                added, skipped, markers_replaced = merge_missing_programmes(
                    root, target_id, rows
                )
            except Exception:
                root[:] = original_children
                raise
            counts[target_id] = added + corrected
            if corrected:
                print(f"{target_id}: corrected {corrected} fully evidenced future programme split(s).")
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


class GmaPinoyNoUpdate(RuntimeError):
    """Filmtheque explicitly has no schedule for every queried day."""


class GmaPinoyTemporaryUnavailable(RuntimeError):
    """No primary update and a temporary backup transport failure."""


def refresh_filmtheque_gma_channel(root, *, source, clock):
    """Gap-fill GMA Pinoy TV from Filmtheque only; existing programme rows are immutable."""
    now_local = clock().astimezone(LA)
    singapore_today = now_local.astimezone(ZoneInfo("Asia/Singapore")).date()
    rows = []
    source_days = []
    explicit_no_schedule_days = 0
    # Filmtheque is polled by Singapore calendar day. A day with no published
    # listing is simply skipped; it must not invalidate confirmed rows from
    # adjacent days.
    for offset in range(4):
        schedule_date = singapore_today + timedelta(days=offset)
        try:
            feed = source.fetch_channel_for_date(schedule_date)
            day_rows = feed.findall("programme")
            if day_rows:
                rows.extend(day_rows)
                source_days.append(schedule_date.isoformat())
        except FilmthequeNoSchedule as exc:
            explicit_no_schedule_days += 1
            print(f"GMA Pinoy TV: no new Filmtheque schedule for {schedule_date}: {exc}")
        except Exception as exc:
            print(f"GMA Pinoy TV: Filmtheque has no usable listing for {schedule_date}: {exc}")

    rows = normalize_channel_rows(rows)
    now_utc = clock().astimezone(timezone.utc)
    rows = [
        row for row in rows
        if (not is_explicit_gap_marker(row) and parse_dt(row.get("stop")) and
            parse_dt(row.get("stop")).astimezone(timezone.utc) > now_utc)
    ]
    if len(rows) < 8:
        error_type = GmaPinoyNoUpdate if explicit_no_schedule_days == 4 else RuntimeError
        raise error_type(
            f"Filmtheque supplied only {len(rows)} current/future GMA Pinoy TV programmes; "
            "the existing guide was preserved."
        )

    # A future-only source batch must not mask a hole in the currently airing
    # schedule. Existing verified real rows may cover now; no row is rewritten.
    existing_rows = root.findall("programme[@channel='gmapinoytv_asia']")
    if not has_current_programme(existing_rows + rows, now_utc):
        raise RuntimeError("Filmtheque and retained XML have no currently airing GMA Pinoy TV programme")

    # Do not reject a valid source batch just because its next confirmed listing
    # starts more than five minutes from 'now'. That interval may already be
    # covered by a currently airing programme in the existing XML. Merge each
    # bounded Filmtheque listing into uncovered time only; never delete, shorten,
    # shift, or replace an existing real programme.
    added, skipped, markers_replaced = merge_missing_programmes(
        root, "gmapinoytv_asia", rows
    )
    print("GMA Pinoy TV: Filmtheque schedule dates loaded: " + ", ".join(source_days))
    print(
        f"GMA Pinoy TV: Filmtheque-only gap fill added {added} programmes; "
        f"skipped {skipped} overlapping/invalid rows and replaced "
        f"{markers_replaced} explicit gap markers; existing real programmes unchanged."
    )
    return len(rows)


def refresh_gma_pinoy_with_backup(root, *, source, backup, clock):
    """Always poll Filmtheque first; use the approved fallback only on failure."""
    try:
        count = refresh_filmtheque_gma_channel(root, source=source, clock=clock)
        return count, ("filmtheque", "gma-pinoy-tv-sg")
    except Exception as primary_error:
        print(f"GMA Pinoy TV: primary Filmtheque unavailable; trying Singapore backup: {primary_error}")
        try:
            rows = [row for row in backup.fetch_feed().findall("programme")
                    if not is_explicit_gap_marker(row)]
            if len(rows) < DEFAULT_REGISTRY["gmapinoytv_asia"].min_rows or not has_current_programme(rows, clock()):
                raise RuntimeError("approved backup lacks the minimum real rows or a currently airing programme")
        except Exception as backup_error:
            retryable = (
                backup_error.code in {408, 425, 429, 500, 502, 503, 504}
                if isinstance(backup_error, HTTPError)
                else isinstance(backup_error, (URLError, TimeoutError, OSError))
            )
            error_type = (GmaPinoyTemporaryUnavailable
                          if isinstance(primary_error, GmaPinoyNoUpdate) and retryable
                          else RuntimeError)
            raise error_type(
                f"Filmtheque failed ({primary_error}); approved backup failed ({backup_error})"
            ) from backup_error
        added, skipped, markers_replaced = merge_missing_programmes(root, "gmapinoytv_asia", rows)
        print(
            f"GMA Pinoy TV: FALLBACK ACTIVE epg_pw/491168; {len(rows)} verified rows, "
            f"{added} added, {skipped} overlapping/invalid, {markers_replaced} gap markers replaced. "
            "Filmtheque remains primary and will be checked again next refresh."
        )
        return len(rows), (GMA_PINOY_BACKUP_KIND, GMA_PINOY_BACKUP_ID)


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

class RequiredSourceRefreshError(RuntimeError):
    """Known required-source failure after verified sibling work and ledger save."""


def main():
    # Composition root: production adapters are selected here; tests inject fakes.
    store = FileEpgStore(TARGET)
    http_get = urllib_http_get
    clock = utc_clock
    sources = build_source_registry(DEFAULT_REGISTRY, http_get, clock)
    orchestrator = RefreshOrchestrator(store, http_get, clock, sources)
    refresh_result = {}
    expected_off_air_targets = set()
    source_check_times = {}
    off_air_check_times = {}
    actual_sources = {}
    temporary_pinoy_unavailable = set()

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

        def mark_verified(*channel_ids):
            # Record when this specific authoritative response finished validation,
            # not the later moment when the entire multi-provider batch is saved.
            verified_at = clock().astimezone(timezone.utc).isoformat()
            for channel_id in channel_ids:
                applied_targets.add(channel_id)
                source_check_times[channel_id] = verified_at

        # Each channel has exactly one authoritative owner; only the approved
        # GMA Pinoy TV Singapore backup may fill gaps when Filmtheque fails.
        # Cinema One and TFC are exclusively owned by their StreamingTVGuides pages (UTC).

        # Cinema One has a separate sole owner; do not request ClickTheCity for it.
        clickthecity_sources = tuple(
            (owner.channel_id, owner.url, owner.min_rows)
            for owner in enabled_clickthecity_owners(DEFAULT_REGISTRY)
            if owner.channel_id != "cinemaone"
        )
        if os.environ.get("EPG_SKIP_CLICKTHECITY") != "1":
            ctc_due = should_refresh_clickthecity(clock())
            if not ctc_due:
                deferred_clickthecity_targets = {channel_id for channel_id, _, _ in clickthecity_sources}
                print(
                    "OVERNIGHT CTC THROTTLE: retaining last-known-good ClickTheCity "
                    "listings; next scheduled source check is on the next even hour "
                    "in America/Los_Angeles."
                )
            else:
                deferred_clickthecity_targets = set()
                for channel_id, url, minimum_rows in clickthecity_sources:
                    sleep(1)
                    try:
                        count = refresh_clickthecity_channel_with_coverage(
                            current, channel_id, url, minimum_rows=minimum_rows,
                            source=sources[channel_id], clock=clock,
                        )
                        mark_verified(channel_id)
                        print(f"{channel_id}: refreshed {count} programmes from its sole ClickTheCity source.")
                    except Exception as exc:
                        message = str(exc)
                        observed_at = clock()
                        if (
                            channel_id in {"gma", "gtv"}
                            and is_gma_gtv_daily_off_air_window(observed_at)
                            and "no schedul" in message.casefold()
                            and "could not verify" in message.casefold()
                        ):
                            expected_off_air_targets.add(channel_id)
                            off_air_check_times[channel_id] = observed_at.astimezone(timezone.utc).isoformat()
                            print(
                                f"VERIFIED DAILY OFF-AIR [{channel_id}]: ClickTheCity explicitly "
                                "reported 'No schedule' during the configured 23:30–05:30 Manila "
                                "off-air window; retaining last-known-good rows without marking "
                                "the source as a successful programme refresh."
                            )
                        else:
                            print(f"UPDATER ERROR [{channel_id}]: ClickTheCity source failed; previous guide preserved: {exc}")
        else:
            deferred_clickthecity_targets = set()

        try:
            count = refresh_streamingtvguides_cinemaone(
                current, source=sources["cinemaone"], clock=clock
            )
            mark_verified("cinemaone")
        except Exception as exc:
            print(f"UPDATER ERROR [cinemaone]: StreamingTVGuides failed; previous guide preserved: {exc}")

        # GMA 7 and GTV are included in the configured ClickTheCity owner list
        # above (network IDs 2 and 143); do not fetch StreamFix for either channel.

        # TFC US: StreamingTVGuides FILPEHD, with source times explicitly in UTC.
        try:
            count = refresh_streamingtvguides_channel(
                current, channel_id="tfc", source=sources["tfc"], clock=clock
            )
            mark_verified("tfc")
            print(f"tfc: refreshed {count} programmes from StreamingTVGuides.")
        except Exception as exc:
            print(f"UPDATER ERROR [tfc]: StreamingTVGuides failed; previous guide preserved: {exc}")

        # Kapatid TV5 International: TV Passport station 11379, Pacific time only.
        try:
            count = refresh_tvpassport_kapatid(
                current, source=sources["kapatid_tv5"], clock=clock
            )
            mark_verified("kapatid_tv5")
            print(f"kapatid_tv5: refreshed {count} programmes from TV Passport.")
        except Exception as exc:
            print(
                f"UPDATER ERROR [kapatid_tv5]: TV Passport failed; "
                f"previous guide preserved: {exc}"
            )

        # Filmtheque is paused; the explicitly approved EPG.pw Singapore
        # channel is best-effort. Never fail sibling-channel refreshes for it.
        try:
            rows = [row for row in sources["gmapinoytv_asia"].fetch_feed().findall("programme")
                    if not is_explicit_gap_marker(row)]
            if len(rows) < DEFAULT_REGISTRY["gmapinoytv_asia"].min_rows or not has_current_programme(rows, clock()):
                raise RuntimeError("EPG.pw lacks the required real rows or current programme")
            added, skipped, markers_replaced = merge_missing_programmes(current, "gmapinoytv_asia", rows)
            print(f"GMA Pinoy TV: EPG.pw/491168 supplied {len(rows)} verified rows; {added} added, {skipped} skipped, {markers_replaced} gap markers replaced.")
            mark_verified("gmapinoytv_asia")
        except Exception as exc:
            print(f"OPTIONAL SOURCE WARNING [gmapinoytv_asia]: EPG.pw refresh unavailable; existing XML retained: {exc}")

        # GMA News TV and GMA Life TV use their mapped combined-PH channels.
        try:
            combined_source = sources["gma_news_tv_410428"]
            counts = refresh_allepgneedko_gma_channels(current, source=combined_source, clock=clock)
            mark_verified(*counts.keys())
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
        programme_rows.sort(key=programme_sort_key)
        current.extend(programme_rows)

        current.attrib.pop("generator-info-url", None)
        current.set(
            "generator-info-name",
            "Pinas EPG - source-verified incremental refresh every 30 minutes; America/Los_Angeles",
        )
        # Save verified successful channel work even when another source fails.
        # Source failures remain explicit in the run summary; they must not discard
        # all successful gap-fill additions via a transaction-wide rollback.
        expected_targets = {key for key, owner in DEFAULT_REGISTRY.items() if owner.required}
        optional_targets = sorted(set(DEFAULT_REGISTRY) - expected_targets)
        missing_targets = sorted(expected_targets - applied_targets - expected_off_air_targets - deferred_clickthecity_targets)
        no_active_source_channels = {
            key for key, owner in DEFAULT_REGISTRY.items()
            if owner.kind == "retained" and not owner.enabled
        }
        for optional in optional_targets:
            if optional not in applied_targets:
                if optional in no_active_source_channels:
                    retained = current.findall(f"programme[@channel='{optional}']")
                    valid_stops = [
                        parse_dt(row.get("stop"))
                        for row in retained
                        if parse_dt(row.get("stop")) is not None
                    ]
                    latest_stop = max(valid_stops) if valid_stops else None
                    expired = latest_stop is None or latest_stop <= clock()
                    latest_text = (
                        latest_stop.astimezone(LA).strftime("%Y-%m-%d %I:%M %p %Z")
                        if latest_stop else "none"
                    )
                    print(
                        f"NO ACTIVE SOURCE [{optional}]: retained_rows={len(retained)}; "
                        f"latest_retained_stop={latest_text}; "
                        f"retained_data_expired={'YES' if expired else 'NO'}; "
                        "no replacement is activated and no programmes are fabricated."
                    )
                else:
                    print(f"UPDATER NOTE [{optional}]: optional source unavailable; retaining existing schedule (non-blocking).")
        if missing_targets:
            print(
                "UPDATER STATUS: channels not freshly verified; evaluating retained coverage: "
                + ", ".join(missing_targets)
            )
        else:
            print("UPDATER STATUS: all required authoritative channel owners refreshed.")

        refresh_result["applied_targets"] = applied_targets
        refresh_result["failed_targets"] = missing_targets
        refresh_result["optional_failed_targets"] = [
            channel_id for channel_id in optional_targets
            if DEFAULT_REGISTRY[channel_id].enabled and channel_id not in applied_targets
        ]

    # Successful channel work is atomically saved by run_pipeline before
    # required-owner failures are raised to GitHub Actions.
    current = orchestrator.run_pipeline(refresh_all)
    applied_targets = refresh_result["applied_targets"]
    failed_targets = refresh_result["failed_targets"]

    print(f"Successfully refreshed {len(applied_targets)} channel(s): {', '.join(sorted(applied_targets))}")
    # Persist per-channel successful source fetches; XML horizon alone is not freshness.
    freshness_path = "source_freshness.json"
    try:
        from freshness_state import load_freshness_state
    except ImportError:
        from scripts.freshness_state import load_freshness_state
    freshness_state, freshness_warning = load_freshness_state(freshness_path)
    if freshness_warning:
        print(
            "WARNING: source_freshness.json metadata is incomplete; "
            "unknown channel timestamps will be treated as stale: "
            + freshness_warning
        )
    checked_at = clock().astimezone(timezone.utc).isoformat()
    for channel_id in sorted(applied_targets):
        owner = DEFAULT_REGISTRY[channel_id]
        kind, source_id = actual_sources.get(channel_id, (owner.kind, owner.source_id))
        freshness_state["channels"][channel_id] = {
            "last_successful_fetch_utc": source_check_times[channel_id],
            "source_kind": kind,
            "source_id": source_id,
        }
        freshness_state["channels"][channel_id].pop("last_verified_off_air_utc", None)
        freshness_state["channels"][channel_id].pop("last_refresh_failure_utc", None)
        freshness_state["channels"][channel_id].pop("last_refresh_status", None)
    # Only the explicit no-schedule + transient transport case can use GMA
    # retained grace. Validate actual continuous coverage and approved source age.
    retained_pinoy = {channel_id for channel_id in temporary_pinoy_unavailable
        if gma_pinoy_retention_allowed(current.findall(f"programme[@channel='{channel_id}']"),
            freshness_state["channels"].get(channel_id), clock())}
    # Record failed attempts without advancing the successful-fetch timestamp.
    # This lets downstream gates distinguish a recent source outage from fresh data.
    for channel_id in sorted(set(failed_targets) | set(refresh_result["optional_failed_targets"])):
        owner = DEFAULT_REGISTRY[channel_id]
        record = freshness_state["channels"].setdefault(channel_id, {})
        # Do not relabel a previous backup success as a primary success.
        record.setdefault("source_kind", owner.kind)
        record.setdefault("source_id", owner.source_id)
        record.update({
            "last_refresh_failure_utc": checked_at,
            "last_refresh_status": (GMA_PINOY_RETAINED_STATUS if channel_id in retained_pinoy
                                    else "incomplete" if owner.required else "optional_source_unavailable"),
        })
    for channel_id in sorted(expected_off_air_targets):
        owner = DEFAULT_REGISTRY[channel_id]
        record = freshness_state["channels"].setdefault(channel_id, {})
        record.update({
            "last_verified_off_air_utc": off_air_check_times[channel_id],
            "source_kind": owner.kind,
            "source_id": owner.source_id,
        })
    freshness_state["version"] = 1
    freshness_state["updated_at_utc"] = checked_at
    temporary_freshness = freshness_path + ".tmp"
    with open(temporary_freshness, "w", encoding="utf-8") as stream:
        json.dump(freshness_state, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary_freshness, freshness_path)
    print("SOURCE FRESHNESS UPDATED: " + ", ".join(sorted(applied_targets)) + "; timestamp=" + checked_at)

    for channel in current.findall("channel"):
        channel_id = channel.get("id")
        report_channel_gaps(current, channel_id)

    # A failed ClickTheCity poll may temporarily retain last-known-good rows.
    # Defer only while the same authoritative source was successfully fetched
    # within the three-hour last-known-good retention window and the retained guide
    # still has a future stop. The watchdog remains the hard expiry boundary.
    fatal_targets = []
    now_utc = clock().astimezone(timezone.utc)
    for channel_id in failed_targets:
        if channel_id in retained_pinoy and gma_pinoy_retention_allowed(
            current.findall(f"programme[@channel='{channel_id}']"),
            freshness_state["channels"].get(channel_id), now_utc,
        ):
            print("GMA_PINOY_RETENTION_ACTIVE: no new Filmtheque schedule; retaining verified continuous three-hour coverage temporarily; successful-fetch timestamp unchanged.")
            continue
        owner = DEFAULT_REGISTRY[channel_id]
        record = freshness_state["channels"].get(channel_id, {})
        fetched_value = record.get("last_successful_fetch_utc")
        fetched_at = None
        if isinstance(fetched_value, str):
            try:
                fetched_at = datetime.fromisoformat(fetched_value.replace("Z", "+00:00"))
                if fetched_at.tzinfo is not None:
                    fetched_at = fetched_at.astimezone(timezone.utc)
                else:
                    fetched_at = None
            except ValueError:
                fetched_at = None
        age_hours = (
            (now_utc - fetched_at).total_seconds() / 3600
            if fetched_at is not None else None
        )
        future_stops = [
            parse_dt(row.get("stop"))
            for row in current.findall(f"programme[@channel='{channel_id}']")
            if parse_dt(row.get("stop")) is not None
        ]
        has_future_lkg = bool(future_stops) and max(future_stops) > now_utc
        if (
            owner.kind == "clickthecity"
            and source_identity_matches(channel_id, owner, record)
            and age_hours is not None
            and 0 <= age_hours <= 3
            and has_future_lkg
        ):
            print(
                f"DEFERRED CTC SOURCE GAP [{channel_id}]: retaining last-known-good "
                f"schedule; last successful authoritative fetch is {age_hours:.2f}h old. "
                "The watchdog still requires an authoritative check within 35 minutes."
            )
        else:
            fatal_targets.append(channel_id)

    if fatal_targets:
        raise RequiredSourceRefreshError(
            "UPDATER ERROR: required channel owners did not refresh and no recent "
            "last-known-good grace applies; successful sibling updates were saved: "
            + ", ".join(fatal_targets)
        )


if __name__ == "__main__":
    try:
        main()
    except RequiredSourceRefreshError as exc:
        # Exit 42 explicitly authorizes ONLY validated sibling updates after a
        # completed pipeline with a successfully written freshness ledger.
        # Other exceptions retain their normal nonzero (unexpected) exit.
        print(exc)
        raise SystemExit(42)

# Review-run trigger: execute the existing refresh on this isolated review branch.
