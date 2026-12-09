#!/usr/bin/env python3
"""Controlled, read-only probe of ClickTheCity's legacy schedule POST.

This deliberately does not modify XMLTV. It records HTTP/redirect behavior and
whether the legacy programme-table selectors still exist in the returned HTML.
"""
from __future__ import annotations

from datetime import date
import json
from http.client import HTTPException
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import (
    HTTPRedirectHandler, Request, build_opener, urlopen,
)

try:
    from deps import DEFAULT_REGISTRY
except ImportError:
    from scripts.deps import DEFAULT_REGISTRY


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def classify_response(body: bytes) -> tuple[str, int]:
    """Classify legacy response markup without treating a SPA shell as data."""
    text = body.decode("utf-8", errors="replace")
    import re

    table_rows = len(re.findall(r'class=["\'][^"\']*\bcPrg\b', text, re.I))
    has_listing_table = bool(re.search(r'id=["\']tvlistings["\']', text, re.I))
    if has_listing_table and table_rows:
        return "legacy_table_present", table_rows
    lowered = text.lower()
    if "could not load channel data" in lowered or (
        "<html" in lowered and not has_listing_table and table_rows == 0
    ):
        return "spa_shell_no_legacy_rows", 0
    return "no_legacy_rows", 0


def probe_one(channel_id: str, netid: str, schedule_date: date) -> dict:
    endpoint = f"https://www.clickthecity.com/tv/channels/?netid={netid}"
    payload = urlencode({
        "optDate": schedule_date.isoformat(),
        "optTime": "00:00:00",
    }).encode("ascii")
    request = Request(
        endpoint,
        data=payload,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "text/html,application/xhtml+xml",
        },
        method="POST",
    )
    opener = build_opener(_NoRedirect())
    initial_status = None
    redirect_location = None
    final_url = endpoint
    final_status = None
    body = b""
    try:
        try:
            response = opener.open(request, timeout=35)
        except HTTPError as exc:
            initial_status = exc.code
            if exc.code in (301, 302, 303, 307, 308):
                redirect_location = exc.headers.get("Location")
                exc.close()
                if not redirect_location:
                    raise RuntimeError(f"HTTP {exc.code} without Location header")
                final_url = urljoin(endpoint, redirect_location)
                # Browser-compatible handling for the observed 301/302/303:
                # follow with GET after the POST redirect.
                follow = Request(final_url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
                response = urlopen(follow, timeout=35)
            else:
                body = exc.read()
                final_status = exc.code
                classification, row_count = classify_response(body)
                return _record(channel_id, netid, initial_status, redirect_location,
                               final_url, final_status, body, classification, row_count,
                               f"HTTP {exc.code}")
        if initial_status is None:
            initial_status = response.status
        final_status = response.status
        final_url = response.geturl()
        body = response.read()
        response.close()
        classification, row_count = classify_response(body)
        return _record(channel_id, netid, initial_status, redirect_location,
                       final_url, final_status, body, classification, row_count, "")
    except (HTTPException, OSError, URLError, RuntimeError, TimeoutError) as exc:
        return _record(channel_id, netid, initial_status, redirect_location,
                       final_url, final_status, body, "network_or_http_error", 0, str(exc))


def _record(channel_id, netid, initial_status, redirect_location, final_url,
            final_status, body, classification, row_count, error):
    return {
        "channel": channel_id,
        "netid": netid,
        "initial_http_status": initial_status,
        "redirect_location": redirect_location,
        "final_http_status": final_status,
        "final_url": final_url,
        "response_bytes": len(body),
        "classification": classification,
        "legacy_table_rows": row_count,
        "error": error,
    }


def probe_structured_api(channel_id: str, netid: str) -> dict:
    """Read-only identity probe for ClickTheCity's structured JSON schedule."""
    endpoint = f"https://www.clickthecity.com/api/tv/channels/{netid}/schedule"
    try:
        request = Request(
            endpoint,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json,text/plain,*/*",
                "Cache-Control": "no-cache",
            },
        )
        with urlopen(request, timeout=35) as response:
            status = response.status
            body = response.read()
        payload = json.loads(body.decode("utf-8", errors="replace"))
        data = payload.get("data") if isinstance(payload, dict) else None
        details = data.get("details") if isinstance(data, dict) else None
        sched = data.get("sched") if isinstance(data, dict) else None
        actual_id = str((details or {}).get("network_id", "")).strip()
        actual_name = " ".join(str((details or {}).get("name", "")).split())
        item_count = sum(
            len(day.get("sched", []))
            for day in (sched if isinstance(sched, list) else [])
            if isinstance(day, dict) and isinstance(day.get("sched"), list)
        )
        identity_ok = (
            status == 200
            and isinstance(payload, dict)
            and payload.get("status") is True
            and actual_id == str(netid)
            and actual_name.casefold() == "cinema one"
        )
        return {
            "channel": channel_id,
            "netid": netid,
            "url": endpoint,
            "http_status": status,
            "identity_verified": identity_ok,
            "returned_network_id": actual_id,
            "returned_name": actual_name,
            "schedule_day_count": len(sched) if isinstance(sched, list) else 0,
            "raw_item_count": item_count,
            "error": "" if identity_ok else "API identity/status did not match Cinema One",
        }
    except Exception as exc:
        return {
            "channel": channel_id,
            "netid": netid,
            "url": endpoint,
            "http_status": None,
            "identity_verified": False,
            "returned_network_id": "",
            "returned_name": "",
            "schedule_day_count": 0,
            "raw_item_count": 0,
            "error": str(exc),
        }


def main():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    schedule_date = datetime.now(ZoneInfo("Asia/Manila")).date()
    owners = [
        owner for owner in DEFAULT_REGISTRY.values()
        if owner.kind == "clickthecity" and owner.channel_id != "cinemaone"
    ]
    print(f"ClickTheCity legacy POST experiment — {schedule_date} (Asia/Manila)")
    print("Read-only: this probe never edits pinas_epg001.xml.")
    results = []
    for index, owner in enumerate(owners):
        if owner.source_id == "0":
            print(f"{owner.channel_id}: skipped legacy POST probe; modern page scraper uses its URL and has no verified legacy netid.")
            continue
        if index:
            sleep(1)
        result = probe_one(owner.channel_id, owner.source_id, schedule_date)
        results.append(result)
        print(
            f"{result['channel']} netid={result['netid']}: "
            f"POST={result['initial_http_status']} "
            f"final={result['final_http_status']} "
            f"bytes={result['response_bytes']} "
            f"legacy_rows={result['legacy_table_rows']} "
            f"classification={result['classification']} "
            f"error={result['error'] or '-'}"
        )
    cinema_owner = DEFAULT_REGISTRY.get("cinemaone")
    structured_api = (
        probe_structured_api("cinemaone", cinema_owner.source_id)
        if cinema_owner and cinema_owner.enabled and cinema_owner.kind == "clickthecity"
        else None
    )
    if structured_api is not None:
        print(
            "Cinema One structured API: "
            f"HTTP={structured_api['http_status']} "
            f"identity_verified={structured_api['identity_verified']} "
            f"network_id={structured_api['returned_network_id'] or '-'} "
            f"name={structured_api['returned_name'] or '-'} "
            f"days={structured_api['schedule_day_count']} "
            f"raw_items={structured_api['raw_item_count']} "
            f"error={structured_api['error'] or '-'}"
        )
    with open("clickthecity-probe.json", "w", encoding="utf-8") as report:
        json.dump({
            "date_manila": schedule_date.isoformat(),
            "results": results,
            "cinemaone_structured_api": structured_api,
        }, report, indent=2)
    usable = sum(item["classification"] == "legacy_table_present" for item in results)
    print(f"Probe summary: {usable}/{len(results)} responses contain legacy programme-table rows.")
    if usable == 0:
        print("Legacy POST is not a usable schedule source in this run; retain modern fallback and last-known-good XML.")


if __name__ == "__main__":
    main()
