"""Dependency-injected source construction and single-writer XMLTV orchestration.

The public pipeline depends on protocols, not urllib, wall-clock, or filesystem
implementations. Family factories are wiring objects; runtime state belongs to
source clients and the orchestrator.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
import re
import json
from datetime import datetime, timezone
from pathlib import Path
import os
import tempfile
from typing import Callable, Mapping, Protocol
from zoneinfo import ZoneInfo
from urllib.request import Request, urlopen
from urllib.parse import urlencode, urlsplit, parse_qsl, urlunsplit
from urllib.error import HTTPError, URLError
from email.utils import parsedate_to_datetime
from time import sleep
import xml.etree.ElementTree as ET


class HttpGet(Protocol):
    def __call__(self, request: Request, timeout: int) -> bytes: ...


class Clock(Protocol):
    def __call__(self) -> datetime: ...


class EpgStore(Protocol):
    def load(self) -> ET.Element: ...
    def save(self, root: ET.Element) -> None: ...


def sanitize_xml_text(value: str | None) -> str | None:
    """Remove characters forbidden by XML 1.0 while preserving valid whitespace."""
    if value is None:
        return None
    return "".join(
        char for char in value
        if char in "\t\n\r"
        or "\x20" <= char <= "\ud7ff"
        or "\ue000" <= char <= "\ufffd"
        or "\U00010000" <= char <= "\U0010ffff"
    )

def sanitize_xml_tree(root: ET.Element) -> ET.Element:
    """Sanitize element text, tails, and attribute values in-place."""
    for node in root.iter():
        node.text = sanitize_xml_text(node.text)
        node.tail = sanitize_xml_text(node.tail)
        for key, value in list(node.attrib.items()):
            node.set(key, sanitize_xml_text(value) or "")
    return root


def clone_element(node: ET.Element) -> ET.Element:
    """Clone an XML node only after removing XML 1.0-illegal characters."""
    sanitize_xml_tree(node)
    return ET.fromstring(ET.tostring(node, encoding="utf-8"))


class FileEpgStore:
    """Production XMLTV store; tests can inject an in-memory implementation."""
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> ET.Element:
        try:
            return ET.parse(self.path).getroot()
        except ET.ParseError as exc:
            raise RuntimeError(
                f"UPDATER ERROR: local XMLTV file {self.path} is malformed "
                f"({exc}). No refresh was run and the original file was left untouched."
            ) from exc

    def save(self, root: ET.Element) -> None:
        sanitize_xml_tree(root)
        ET.indent(root, space="  ")
        payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        # Atomic replacement: never leave the live XML truncated if writing fails.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


def _retry_after_seconds(error: HTTPError) -> float | None:
    """Parse Retry-After as seconds or an HTTP date; return None if absent/invalid."""
    value = error.headers.get("Retry-After") if error.headers else None
    if not value:
        return None
    try:
        return max(0.0, float(value.strip()))
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def urllib_http_get(request: Request, timeout: int) -> bytes:
    """Fetch with bounded transient-error retries and provider Retry-After support.

    Permanent HTTP errors are never retried. A provider asking for a long cooldown
    is deferred to the next scheduled run instead of being hammered or blocking a
    GitHub Actions runner for several minutes.
    """
    retryable_statuses = {408, 425, 429, 500, 502, 503, 504}
    backoff_seconds = (1.0, 3.0)
    for attempt in range(3):
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code not in retryable_statuses or attempt == 2:
                raise
            retry_after = _retry_after_seconds(exc)
            if retry_after is not None and retry_after > 60:
                exc.close()
                raise RuntimeError(
                    f"Source returned HTTP {exc.code} with Retry-After={retry_after:.0f}s; "
                    "deferring this source to the next scheduled refresh."
                ) from exc
            delay = max(backoff_seconds[attempt], retry_after or 0.0)
            exc.close()
            print(
                f"Transient source HTTP {exc.code}; retry {attempt + 2}/3 "
                f"after {delay:.1f}s."
            )
            sleep(delay)
        except (URLError, TimeoutError, OSError) as exc:
            if attempt == 2:
                raise
            delay = backoff_seconds[attempt]
            print(
                f"Transient source network error ({exc}); retry {attempt + 2}/3 "
                f"after {delay:.1f}s."
            )
            sleep(delay)
    raise RuntimeError("Source request exhausted its bounded retry policy.")


def utc_clock() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class SourceConfig:
    channel_id: str
    kind: str
    source_id: str
    url: str = ""
    min_rows: int = 8


class SourceClient(Protocol):
    config: SourceConfig
    def get(self, url: str, timeout: int = 90) -> bytes: ...


class _HttpSource:
    def __init__(self, config: SourceConfig, http_get: HttpGet, clock: Clock):
        self.config = config
        self._http_get = http_get
        self._clock = clock

    def get(self, url: str, timeout: int = 90) -> bytes:
        request = Request(url, headers={"User-Agent": "pinas-epg-updater/1.0"})
        return self._http_get(request, timeout)

    def now(self) -> datetime:
        return self._clock()


class ClickTheCitySource(_HttpSource):
    def fetch_page(self, url: str | None = None) -> str:
        return self.get(url or self.config.url, 45).decode("utf-8", errors="replace")

    def fetch_schedule(self, schedule_date) -> str:
        """Fetch the schedule using ClickTheCity's legacy form POST endpoint."""
        endpoint = f"https://www.clickthecity.com/tv/channels/?netid={self.config.source_id}"
        body = urlencode({"optDate": schedule_date.isoformat(), "optTime": "00:00:00"}).encode("ascii")
        request = Request(
            endpoint, data=body,
            headers={
                "User-Agent": "pinas-epg-updater/1.0",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "text/html,application/xhtml+xml",
            },
            method="POST",
        )
        return self._http_get(request, 45).decode("utf-8", errors="replace")


class StreamingTVGuidesSource(_HttpSource):
    """StreamingTVGuides channel page; its published schedule is UTC."""
    def fetch_schedule_text(self) -> str:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright is required to read StreamingTVGuides") from exc
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(
                    locale="en-US",
                    timezone_id="UTC",
                    user_agent=(
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
                    ),
                )
                page = context.new_page()
                response = page.goto(self.config.url, wait_until="domcontentloaded", timeout=60000)
                if response is not None and response.status >= 400:
                    raise RuntimeError(f"StreamingTVGuides returned HTTP {response.status}")
                try:
                    page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
                    pass
                body = page.locator("body").inner_text(timeout=15000)
                if not body.strip():
                    raise RuntimeError("StreamingTVGuides returned an empty schedule")
                return body
            finally:
                browser.close()


class FilmthequeNoSchedule(RuntimeError):
    """The identified Singapore guide explicitly has no published schedule."""


class FilmthequeSource(_HttpSource):
    """Filmtheque's GMA Pinoy TV Singapore guide; output is LA-local XMLTV."""
    def _fetch_html(self, url: str) -> str:
        # Filmtheque's edge sometimes rejects the updater's generic Python UA.
        # Use a normal browser request first, then a real Chromium page only
        # when the direct request is explicitly denied (HTTP 403).
        request = Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://www.filmtheque.com/en/guide/",
                "Cache-Control": "no-cache",
            },
        )
        try:
            return self._http_get(request, 60).decode("utf-8", errors="replace")
        except Exception as exc:
            if getattr(exc, "code", None) != 403:
                raise
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as import_exc:
                raise RuntimeError(
                    "Filmtheque returned HTTP 403 and Playwright is unavailable"
                ) from import_exc
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                try:
                    page = browser.new_page(
                        locale="en-US",
                        timezone_id="Asia/Singapore",
                        user_agent=(
                            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                        ),
                    )
                    response = page.goto(
                        url, wait_until="domcontentloaded", timeout=60000
                    )
                    try:
                        page.wait_for_load_state("networkidle", timeout=12000)
                    except Exception:
                        pass
                    page.wait_for_timeout(1500)
                    if response is not None and response.status >= 400:
                        raise RuntimeError(
                            f"Filmtheque browser fallback returned HTTP {response.status}"
                        )
                    return page.content()
                finally:
                    browser.close()

    def fetch_channel_for_date(self, schedule_date: date) -> ET.Element:
        url = f"{self.config.url}?day={schedule_date.isoformat()}"
        html = self._fetch_html(url)

        class ScheduleText(HTMLParser):
            """Read only the identified guide section, never sidebar recommendations."""
            def __init__(self):
                super().__init__()
                self.heading = None
                self.heading_parts = []
                self.channel_headings = []
                self.schedule_heading = None
                self.in_schedule = False
                self.parts = []
                self.hidden = None

            def handle_starttag(self, tag, attrs):
                if tag in {"script", "style", "template"}:
                    self.hidden = tag
                if self.hidden:
                    return
                if tag in {"h1", "h2"}:
                    self.in_schedule = False
                    self.heading = tag
                    self.heading_parts = []

            def handle_endtag(self, tag):
                if self.hidden:
                    if tag == self.hidden:
                        self.hidden = None
                    return
                if tag != self.heading:
                    return
                heading = " ".join(self.heading_parts)
                if tag == "h1":
                    self.channel_headings.append(heading)
                elif heading.casefold().startswith("schedule for "):
                    if self.schedule_heading is not None:
                        raise RuntimeError("Filmtheque returned multiple daily schedule headings")
                    self.schedule_heading = heading
                    self.in_schedule = True
                self.heading = None

            def handle_data(self, data):
                if self.hidden:
                    return
                value = " ".join(data.split())
                if value:
                    if self.heading:
                        self.heading_parts.append(value)
                    elif self.in_schedule:
                        self.parts.append(value)

        parser = ScheduleText()
        parser.feed(html)
        if [h.casefold() for h in parser.channel_headings] != ["gma pinoy tv tv schedule"]:
            raise RuntimeError("Filmtheque response does not identify the configured GMA Pinoy TV guide")
        heading = parser.schedule_heading or ""
        match = re.fullmatch(r"Schedule for (\w{3}) (\d{1,2}) (\w{3})(?: (\d{4}))? \(Singapore time\)", heading, re.I)
        if not match:
            raise RuntimeError(f"Filmtheque has no verified Singapore schedule heading for {schedule_date}")
        weekday, day, month, year = match.groups()
        expected = (schedule_date.strftime("%a").casefold(), schedule_date.day, schedule_date.strftime("%b").casefold())
        if (weekday.casefold(), int(day), month.casefold()) != expected or (year and int(year) != schedule_date.year):
            raise RuntimeError(f"Filmtheque returned the wrong schedule date for {schedule_date}: {heading}")
        text = " ".join(parser.parts)
        if "no current schedule for this channel" in text.casefold():
            raise FilmthequeNoSchedule(f"Filmtheque explicitly reports no current schedule for {schedule_date}")
        # Only verified same-channel, same-day schedule text can supply rows.
        pattern = re.compile(
            r"(\d{2}:\d{2})\s*[–—-]\s*(\d{2}:\d{2})\s+"
            r"(.+?)(?=\s+(?:\d+\.\s*)?\d{2}:\d{2}\s*[–—-]\s*\d{2}:\d{2}|$)"
        )
        singapore = ZoneInfo("Asia/Singapore")
        los_angeles = ZoneInfo("America/Los_Angeles")
        root = ET.Element("tv")
        parsed = []
        for match in pattern.finditer(text):
            start_text, stop_text, title = match.groups()
            title = " ".join(unescape(title).split()).strip(" .")
            if not title or title.lower().startswith(("schedule for", "movies and series")):
                continue
            start_time = datetime.strptime(start_text, "%H:%M").time()
            stop_time = datetime.strptime(stop_text, "%H:%M").time()
            start = datetime.combine(schedule_date, start_time, tzinfo=singapore)
            stop = datetime.combine(schedule_date, stop_time, tzinfo=singapore)
            if stop == start:
                continue  # An equal timestamp is not evidence of a 24-hour programme.
            if stop < start:
                stop += timedelta(days=1)
            # Agreed live alignment: shift Filmtheque's converted schedule 30 minutes earlier.
            adjustment = timedelta(minutes=-30)
            start = (start + adjustment).astimezone(los_angeles)
            stop = (stop + adjustment).astimezone(los_angeles)
            if stop <= start:
                continue
            parsed.append((start, stop, title))
        parsed.sort(key=lambda row: row[0])
        for start, stop, title in parsed:
            row = ET.SubElement(root, "programme", {
                "channel": self.config.channel_id,
                "start": start.strftime("%Y%m%d%H%M%S %z"),
                "stop": stop.strftime("%Y%m%d%H%M%S %z"),
            })
            ET.SubElement(row, "title").text = title
        if len(parsed) < self.config.min_rows:
            raise RuntimeError(
                f"Filmtheque returned only {len(parsed)} valid rows for {schedule_date}; "
                f"expected at least {self.config.min_rows}"
            )
        return root


class GmaPinoyBackupSource(_HttpSource):
    """Approved EPG.pw Singapore XMLTV feed; never infer a date or timezone."""

    def _fetch_intervals(self, url, now):
        payload = self.get(url, 30)
        if len(payload) > 2_000_000 or b"<!DOCTYPE" in payload.upper():
            raise RuntimeError("GMA Pinoy TV backup returned an unexpected XML document")
        feed = ET.fromstring(payload)
        channels = feed.findall("channel")
        if (
            feed.tag != "tv" or feed.get("generator-info-name") != "epg.pw"
            or len(channels) != 1 or channels[0].get("id") != self.config.source_id
            or not any(
                (name.text or "").strip().casefold() == "gma pinoy tv"
                and name.get("lang", "").casefold() == "singapore"
                for name in channels[0].findall("display-name")
            )
        ):
            raise RuntimeError("GMA Pinoy TV backup did not identify Singapore channel 491168")
        intervals = []
        adjustment = timedelta(minutes=-30)  # Same verified live alignment as Filmtheque.
        source_rows = feed.findall("programme")
        for index, row in enumerate(source_rows):
            if row.get("channel") != self.config.source_id:
                raise RuntimeError("GMA Pinoy TV backup returned a foreign channel")
            title = " ".join((row.findtext("title") or "").split())
            times = [row.get(attr, "") for attr in ("start", "stop")]
            if not title or not all(re.fullmatch(r"\d{14} [+-]\d{4}", value) for value in times):
                raise RuntimeError("GMA Pinoy TV backup returned an invalid programme")
            start, stop = (
                datetime.strptime(value, "%Y%m%d%H%M%S %z").astimezone(timezone.utc) + adjustment
                for value in times
            )
            if stop <= start:
                raise RuntimeError("GMA Pinoy TV backup returned a nonpositive programme interval")
            # EPG.pw can give its final listing a synthetic 24-hour stop when
            # no subsequent listing is known. Never publish that interval.
            if stop - start >= timedelta(hours=24):
                if index == len(source_rows) - 1:
                    continue
                raise RuntimeError("GMA Pinoy TV backup returned an unbounded programme")
            if stop <= now or start >= now + timedelta(days=4):
                continue
            intervals.append((start, stop, title))
        intervals.sort()
        for previous, current in zip(intervals, intervals[1:]):
            if previous[1] > current[0]:
                raise RuntimeError("GMA Pinoy TV backup returned an overlap")
        return intervals

    def _dated_url(self, day):
        parts = urlsplit(self.config.url)
        query = dict(parse_qsl(parts.query))
        query.update(date=day.strftime("%Y%m%d"), timezone="None")
        return urlunsplit(parts._replace(query=urlencode(query)))

    def fetch_feed(self) -> ET.Element:
        now = self.now().astimezone(timezone.utc)
        intervals = self._fetch_intervals(self.config.url, now)
        # The default endpoint can return the final hours of an old UTC date.
        # Fetch explicitly dated pages if current/future coverage is too short.
        if len(intervals) < self.config.min_rows or not intervals or not intervals[0][0] <= now < intervals[0][1]:
            source_today = (now + timedelta(minutes=30)).date()
            for offset in range(2):
                day = source_today + timedelta(days=offset)
                try:
                    dated = self._fetch_intervals(self._dated_url(day), now)
                except (HTTPError, URLError, TimeoutError, OSError) as exc:
                    print(f"GMA Pinoy TV: dated EPG.pw request for {day} unavailable: {exc}")
                    continue
                # Exact duplicates across pages are safe; contradictory overlaps are not.
                intervals = sorted(set(intervals + dated))
                if (len(intervals) >= self.config.min_rows and intervals[0][0] <= now < intervals[0][1]
                        and all(left[1] == right[0] for left, right in zip(intervals, intervals[1:]))):
                    break
        result = ET.Element("tv")
        la = ZoneInfo("America/Los_Angeles")
        # Require actual current coverage and a contiguous batch of at least the
        # existing eight-row minimum. Refuse future-only or overlapping feeds.
        if not intervals or not intervals[0][0] <= now < intervals[0][1]:
            raise RuntimeError("GMA Pinoy TV backup does not cover the current time")
        previous_stop = None
        for start, stop, title in intervals:
            if previous_stop is not None and start != previous_stop:
                raise RuntimeError("GMA Pinoy TV backup returned a gap or overlap")
            programme = ET.SubElement(result, "programme", {
                "channel": self.config.channel_id,
                "start": start.astimezone(la).strftime("%Y%m%d%H%M%S %z"),
                "stop": stop.astimezone(la).strftime("%Y%m%d%H%M%S %z"),
            })
            ET.SubElement(programme, "title").text = title
            previous_stop = stop
        if len(intervals) < self.config.min_rows:
            raise RuntimeError("GMA Pinoy TV backup supplied fewer than the required programme rows")
        return result


class GmaPinoyBackupFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if (config.kind, config.channel_id, config.source_id, config.url) != (
            "epg_pw", "gmapinoytv_asia", "491168", "https://epg.pw/api/epg.xml?channel_id=491168"
        ):
            raise ValueError("EPG.pw is approved only for GMA Pinoy TV Singapore 491168")
        return GmaPinoyBackupSource(config, http_get, clock)


class CombinedPhSource(_HttpSource):
    FEED_URL = "https://raw.githubusercontent.com/kupsbabaero-ux/allepgneedko-mo/main/epg/epg.xml"

    def fetch_feed(self) -> ET.Element:
        return ET.fromstring(self.get(self.FEED_URL, 120))



class TVPassportPageUnavailable(RuntimeError):
    """A date could not be fetched; distinct from invalid station/date evidence."""


class TVPassportSource(_HttpSource):
    """TV Passport Kapatid TV5 guide rendered and pinned to Pacific time."""
    def fetch_day_text(self, schedule_date: date) -> str:
        try:
            from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout
        except ImportError as exc:
            raise RuntimeError("Playwright is required for TV Passport timezone selection") from exc
        url = (
            f"{self.config.url.rstrip('/')}/{schedule_date.isoformat()}"
            "?tz=America%2FLos_Angeles"
        )
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(
                    locale="en-US",
                    timezone_id="America/Los_Angeles",
                    user_agent=(
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                    ),
                )
                page = context.new_page()
                try:
                    response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                except BrowserTimeout as exc:
                    raise TVPassportPageUnavailable(f"TV Passport navigation timed out for {schedule_date}") from exc
                if response is not None and response.status >= 400:
                    if response.status in {404, 408, 410, 425, 429, 500, 502, 503, 504}:
                        raise TVPassportPageUnavailable(f"TV Passport returned HTTP {response.status} for {schedule_date}")
                    raise RuntimeError(f"TV Passport returned HTTP {response.status}")
                try:
                    page.wait_for_load_state("networkidle", timeout=12000)
                except Exception:
                    pass
                # Explicitly select the Pacific zone in the site's own selector;
                # browser timezone alone is not proof that the guide changed zones.
                selection = page.evaluate("""() => {
                    const selects = Array.from(document.querySelectorAll('select'));
                    for (const select of selects) {
                        const option = Array.from(select.options).find(o =>
                            /America\\/Los_Angeles/i.test(o.value) ||
                            /Pacific( Standard)? Time/i.test(o.textContent || '')
                        );
                        if (option) {
                            select.value = option.value;
                            select.dispatchEvent(new Event('input', {bubbles:true}));
                            select.dispatchEvent(new Event('change', {bubbles:true}));
                            return {value: option.value, label: (option.textContent || '').trim()};
                        }
                    }
                    return null;
                }""")
                if selection is None:
                    raise RuntimeError("TV Passport Pacific timezone option was not found; refusing unverified times")
                page.wait_for_timeout(1800)
                heading = page.locator("h1").inner_text(timeout=10000)
                expected_station = {
                    "kapatid_tv5": "Kapatid TV5",
                    "tfc": "TFC",
                }.get(self.config.channel_id)
                if not expected_station or expected_station.casefold() not in heading.casefold():
                    raise RuntimeError(
                        f"Unexpected TV Passport station heading for {self.config.channel_id}: {heading!r}"
                    )
                # A past-date URL may redirect or display a different broadcast
                # day. Verify the visible date before assigning any timestamps.
                day_label = page.locator("#daySelector").inner_text(timeout=10000)
                expected_day = f"{schedule_date:%A, %B} {schedule_date.day}"
                import re
                if not re.search(r"(?<![\w])" + re.escape(expected_day) +
                                 r"(?:st|nd|rd|th)?(?![\w])", day_label, re.I):
                    raise RuntimeError(
                        f"TV Passport requested {schedule_date} but displayed {day_label!r}"
                    )
                if f"/{schedule_date.isoformat()}" not in page.url:
                    raise RuntimeError(f"TV Passport redirected away from requested date {schedule_date}")
                body = page.locator("body").inner_text(timeout=15000)
                if "Your Time Zone" not in body or len(body) < 300:
                    raise RuntimeError("TV Passport returned an incomplete guide page")
                return body
            finally:
                browser.close()


class TVPassportFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "tvpassport":
            raise ValueError(f"TVPassportFactory cannot create {config.kind!r}")
        if not config.url:
            raise ValueError(f"TV Passport URL missing for {config.channel_id}")
        return TVPassportSource(config, http_get, clock)


class OnTVTonightSource(_HttpSource):
    """Render the selected OnTVTonight page in the XMLTV owner's local timezone."""
    def fetch_page(self) -> str:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright is required to fetch OnTVTonight in Los Angeles time") from exc
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(
                    locale="en-US",
                    timezone_id="America/Los_Angeles",
                    user_agent=(
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                    ),
                )
                page.goto(self.config.url, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.wait_for_load_state("networkidle", timeout=12000)
                except Exception:
                    pass
                page.wait_for_timeout(1000)
                return page.content()
            finally:
                browser.close()


class FamilyFactory(Protocol):
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient: ...


class CombinedPhFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "combined_ph":
            raise ValueError(f"CombinedPhFactory cannot create {config.kind!r}")
        return CombinedPhSource(config, http_get, clock)


class ClickTheCityFamilyFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "clickthecity":
            raise ValueError(f"ClickTheCityFamilyFactory cannot create {config.kind!r}")
        if not config.url:
            raise ValueError(f"ClickTheCity URL missing for {config.channel_id}")
        return ClickTheCitySource(config, http_get, clock)


class StreamingTVGuidesFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "streamingtvguides":
            raise ValueError(f"StreamingTVGuidesFactory cannot create {config.kind!r}")
        if not config.url:
            raise ValueError(f"StreamingTVGuides URL missing for {config.channel_id}")
        return StreamingTVGuidesSource(config, http_get, clock)


class FilmthequeFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "filmtheque":
            raise ValueError(f"FilmthequeFactory cannot create {config.kind!r}")
        if not config.url:
            raise ValueError(f"Filmtheque URL missing for {config.channel_id}")
        return FilmthequeSource(config, http_get, clock)


class OnTVTonightFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "ontvtonight":
            raise ValueError(f"OnTVTonightFactory cannot create {config.kind!r}")
        if not config.url:
            raise ValueError(f"OnTVTonight URL missing for {config.channel_id}")
        return OnTVTonightSource(config, http_get, clock)


class StreamFixSource(_HttpSource):
    """StreamFix Philippines guide rendered as visible page text.

    StreamFix occasionally rate-limits automated requests. Retry only explicit
    HTTP 429 responses with bounded backoff; do not switch providers or reuse
    unverified schedule data.
    """
    def fetch_schedule(self, schedule_date: date) -> str:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright is required to read StreamFix schedules") from exc

        url = f"{self.config.url}?den={schedule_date.isoformat()}"
        # StreamFix applies an IP-level limit to automated page loads. The old
        # 20s/45s retries were too aggressive and repeated the same blocked
        # request before the limit could clear. Retry politely with longer
        # backoff, and honor Retry-After when the server provides it.
        delays = (0, 180, 420)
        last_error = None
        import time
        from email.utils import parsedate_to_datetime
        for attempt, delay in enumerate(delays, start=1):
            if delay:
                time.sleep(delay)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                try:
                    context = browser.new_context(
                        locale="en-PH",
                        timezone_id="Asia/Manila",
                        user_agent=(
                            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
                        ),
                        extra_http_headers={
                            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                            "Accept-Language": "en-PH,en-US;q=0.9,en;q=0.8",
                            "Referer": "https://www.streamfix.io/en/tv-guide/philippines",
                            "Cache-Control": "no-cache",
                        },
                    )
                    page = context.new_page()
                    response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    if response is not None and response.status == 429:
                        retry_after = response.headers.get("retry-after")
                        wait_seconds = delays[attempt] if attempt < len(delays) else 0
                        if retry_after:
                            try:
                                wait_seconds = max(wait_seconds, int(retry_after))
                            except ValueError:
                                try:
                                    retry_at = parsedate_to_datetime(retry_after)
                                    if retry_at.tzinfo is None:
                                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                                    wait_seconds = max(
                                        wait_seconds,
                                        int((retry_at - datetime.now(timezone.utc)).total_seconds()),
                                    )
                                except (TypeError, ValueError, OverflowError):
                                    pass
                        if wait_seconds > 600:
                            raise RuntimeError(
                                f"StreamFix asked this client to wait {wait_seconds}s after HTTP 429; "
                                "deferring refresh to the next scheduled run."
                            )
                        last_error = RuntimeError(
                            f"StreamFix rate-limited request (HTTP 429), attempt {attempt}/{len(delays)}"
                            + (f"; Retry-After={retry_after}" if retry_after else "")
                        )
                        continue
                    try:
                        page.wait_for_load_state("networkidle", timeout=12000)
                    except Exception:
                        pass
                    if response is not None and response.status >= 400:
                        raise RuntimeError(f"StreamFix returned HTTP {response.status}")
                    body = page.locator("body").inner_text(timeout=15000)
                    if not body.strip():
                        raise RuntimeError("StreamFix returned an empty schedule page")
                    return body
                finally:
                    browser.close()

        raise RuntimeError(
            f"StreamFix remained rate-limited after {len(delays)} attempts; "
            "the previous XML schedule was preserved. "
            f"Last response: {last_error}"
        )

class StreamFixFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "streamfix":
            raise ValueError(f"StreamFixFactory cannot create {config.kind!r}")
        if not config.url:
            raise ValueError(f"StreamFix URL missing for {config.channel_id}")
        return StreamFixSource(config, http_get, clock)


FAMILY_FACTORIES: Mapping[str, type] = {
    "combined_ph": CombinedPhFactory,
    "filmtheque": FilmthequeFactory,
    "epg_pw": GmaPinoyBackupFactory,
    "clickthecity": ClickTheCityFamilyFactory,
    "ontvtonight": OnTVTonightFactory,
    "tvpassport": TVPassportFactory,
    "streamfix": StreamFixFactory,
    "streamingtvguides": StreamingTVGuidesFactory,
}


def make_family(kind: str, http_get: HttpGet, clock: Clock) -> FamilyFactory:
    try:
        factory_type = FAMILY_FACTORIES[kind]
    except KeyError as exc:
        raise ValueError(f"Unsupported EPG source family: {kind}") from exc
    return factory_type()


def build_source_registry(
    owners: Mapping[str, object], http_get: HttpGet, clock: Clock
) -> dict[str, SourceClient]:
    """Build exactly one concrete source client for each validated channel owner."""
    result: dict[str, SourceClient] = {}
    for key, owner in owners.items():
        if not getattr(owner, "enabled", True):
            continue
        config = SourceConfig(
            channel_id=owner.channel_id,
            kind=owner.kind,
            source_id=owner.source_id,
            url=getattr(owner, "url", ""),
            min_rows=getattr(owner, "min_rows", 8),
        )
        if key != config.channel_id or key in result:
            raise ValueError(f"Duplicate or mismatched source owner: {key}")
        result[key] = make_family(config.kind, http_get, clock).create(config, http_get, clock)
    return result


class RefreshOrchestrator:
    """Loads once, applies channel refresh callbacks, and writes once on success."""
    def __init__(
        self,
        store: EpgStore,
        http_get: HttpGet,
        clock: Clock,
        registry: Mapping[str, SourceClient],
    ):
        self.store = store
        self.http_get = http_get
        self.clock = clock
        self.registry = dict(registry)

    def load(self) -> ET.Element:
        return self.store.load()

    def save(self, root: ET.Element) -> None:
        self.store.save(root)

    def run(self, refreshers: Mapping[str, Callable[[ET.Element, SourceClient], object]]) -> ET.Element:
        root = self.load()
        for channel_id, refresh in refreshers.items():
            source = self.registry.get(channel_id)
            if source is None:
                raise ValueError(f"No registered source owner for {channel_id}")
            refresh(root, source)
        self.save(root)
        return root

    def run_pipeline(
        self,
        refresh: Callable[[ET.Element, Mapping[str, SourceClient], Clock], object],
    ) -> ET.Element:
        """Execute the coordinated pipeline with one load and one final save."""
        root = self.load()
        refresh(root, self.registry, self.clock)
        self.save(root)
        return root
