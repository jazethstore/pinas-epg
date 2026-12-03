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
from urllib.parse import urlencode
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


def urllib_http_get(request: Request, timeout: int) -> bytes:
    with urlopen(request, timeout=timeout) as response:
        return response.read()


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


class EpgPwSource(_HttpSource):
    def fetch_channel(self) -> ET.Element:
        return ET.fromstring(self.get(
            f"https://epg.pw/api/epg.xml?channel_id={self.config.source_id}", 90
        ))

    def fetch_channel_for_date(self, schedule_date: date) -> ET.Element:
        """Fetch EPG.PW's dated JSON starts so the next day's first listing can bound the final show.

        EPG.PW's rolling XML sometimes assigns a 24-hour stop to its final row
        while omitting the next day's first programme. The dated JSON endpoint
        exposes programme starts; we deliberately leave stops blank here so the
        updater can derive each stop only from the next confirmed source start.
        """
        date_token = schedule_date.strftime("%Y%m%d")
        url = (
            "https://epg.pw/api/epg.json?"
            f"channel_id={self.config.source_id}&date={date_token}"
        )
        try:
            payload = json.loads(self.get(url, 90))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError(
                f"EPG.PW dated JSON for {self.config.source_id} on {date_token} is invalid"
            ) from exc
        listings = payload.get("epg_list") if isinstance(payload, dict) else None
        if not isinstance(listings, list) or not listings:
            raise RuntimeError(
                f"EPG.PW dated JSON for {self.config.source_id} on {date_token} has no programme rows"
            )
        root = ET.Element("tv")
        la = ZoneInfo("America/Los_Angeles")
        parsed = []
        for item in listings:
            if not isinstance(item, dict):
                continue
            title = " ".join(str(item.get("title") or "").split())
            raw_start = item.get("start_date")
            if not title or not isinstance(raw_start, str):
                continue
            try:
                start = datetime.fromisoformat(raw_start)
            except ValueError:
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            parsed.append((start.astimezone(la), title))
        parsed.sort(key=lambda item: item[0])
        for start, title in parsed:
            row = ET.SubElement(root, "programme", {
                "channel": self.config.channel_id,
                "start": start.strftime("%Y%m%d%H%M%S %z"),
            })
            ET.SubElement(row, "title").text = title
        if not parsed:
            raise RuntimeError(
                f"EPG.PW dated JSON for {self.config.source_id} on {date_token} has no valid programme starts"
            )
        return root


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

        class TextOnly(HTMLParser):
            def __init__(self):
                super().__init__()
                self.parts = []
            def handle_data(self, data):
                value = " ".join(data.split())
                if value:
                    self.parts.append(value)

        parser = TextOnly()
        parser.feed(html)
        text = " ".join(parser.parts)
        # Filmtheque displays explicit Singapore-local start and stop times.
        # Ignore the recommendation cards after the actual daily schedule.
        text = text.split("Movies and series coming up", 1)[0]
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
            if stop <= start:
                stop += timedelta(days=1)
            # Agreed live alignment: shift Filmtheque's converted schedule by +47 minutes.
            adjustment = timedelta(minutes=47)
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


class CombinedPhSource(_HttpSource):
    FEED_URL = "https://raw.githubusercontent.com/kupsbabaero-ux/allepgneedko-mo/main/epg/epg.xml"

    def fetch_feed(self) -> ET.Element:
        return ET.fromstring(self.get(self.FEED_URL, 120))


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


class PhilippineDomesticFactory:
    """Creates EPG.PW source clients only."""
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "epgpw":
            raise ValueError(f"PhilippineDomesticFactory cannot create {config.kind!r}")
        return EpgPwSource(config, http_get, clock)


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
    """StreamFix Philippines guide rendered as visible page text."""
    def fetch_schedule(self, schedule_date: date) -> str:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright is required to read StreamFix schedules") from exc
        url = f"{self.config.url}?den={schedule_date.isoformat()}"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(
                    locale="en-PH", timezone_id="Asia/Manila",
                    user_agent=(
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                    ),
                )
                response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.wait_for_load_state("networkidle", timeout=12000)
                except Exception:
                    pass
                if response is not None and response.status >= 400:
                    raise RuntimeError(f"StreamFix returned HTTP {response.status}")
                return page.locator("body").inner_text(timeout=15000)
            finally:
                browser.close()


class StreamFixFactory:
    def create(self, config: SourceConfig, http_get: HttpGet, clock: Clock) -> SourceClient:
        if config.kind != "streamfix":
            raise ValueError(f"StreamFixFactory cannot create {config.kind!r}")
        if not config.url:
            raise ValueError(f"StreamFix URL missing for {config.channel_id}")
        return StreamFixSource(config, http_get, clock)


FAMILY_FACTORIES: Mapping[str, type] = {
    "epgpw": PhilippineDomesticFactory,
    "combined_ph": CombinedPhFactory,
    "filmtheque": FilmthequeFactory,
    "clickthecity": ClickTheCityFamilyFactory,
    "ontvtonight": OnTVTonightFactory,
    "streamfix": StreamFixFactory,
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
