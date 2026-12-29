# Pinas EPG — updater and XMLTV package

This repository contains the assembled XMLTV guide, its source-specific updater, regression tests, and scheduled publisher.

## Files

- `pinas_epg001.xml`: XMLTV guide for IPTV players.
- `scripts/update_epg.py`: the coordinated refresh for all configured channel owners.
- `scripts/update_kapatid.py`: legacy compatibility entry point; delegates to the coordinated refresh.
- `.github/workflows/kapatid-epg.yml`: deprecated, read-only no-op; use the main production workflow for manual refreshes.
- `scripts/fill_clickthecity_gaps.py`: legacy compatibility entry point; it does not create schedule-gap placeholders.
- `scripts/validate_epg.py`: validates XMLTV structure, channel references, timestamps, durations, duplicates, overlaps, and reports blank intervals.
- `.github/workflows/daily-epg.yml`: scheduled refresh and publication workflow.
- `.github/workflows/kapatid-epg.yml`: deprecated read-only no-op; manual refreshes must use `.github/workflows/daily-epg.yml` so all production gates run.

## Authoritative source ownership

Each actively refreshed channel has one configured source owner. Source IDs and URLs are centralized in `scripts/deps.py`.

| XMLTV channel | Configured authoritative source |
|---|---|
| Cinema One | StreamingTVGuides channel **CINEONE** (UTC, converted to Los Angeles time) |
| TFC | StreamingTVGuides channel **FILPEHD** (UTC, converted to Los Angeles time) |
| GMA Pinoy TV | Filmtheque Singapore (primary); EPG.pw Singapore 491168 (fallback) |
| Kapatid TV5 | TV Passport station **11379** |
| PBO | ClickTheCity network ID **142** |
| Kapamilya Channel | ClickTheCity network ID **184** |
| Solar Flix | ClickTheCity network ID **137** |
| VIVA Cinema | ClickTheCity network ID **155** |
| GMA 7 | ClickTheCity network ID **2** |
| GTV | ClickTheCity network ID **143** |
| TV5 | ClickTheCity network ID **5** |
| Jeepney TV | ClickTheCity network ID **179** |
| GMA News TV | Combined Philippine EPG channel **491164** |
| GMA Life TV | Combined Philippine EPG channel **491154** |

GMA 7 and GTV use their configured ClickTheCity network IDs **2** and **143**, respectively. The updater validates channel identity and schedule coverage before accepting source rows.

EPG.PW is prohibited for every channel, including TFC. TFC uses only its assigned StreamingTVGuides FILPEHD source; if that source is unavailable, the last-known-good guide is retained.

GMA Pinoy TV primarily uses the Filmtheque Singapore guide at https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg. Its schedule is converted to Los Angeles time and shifted 30 minutes earlier for the agreed live alignment. If Filmtheque cannot supply its minimum current/future listings, the approved backup is EPG.pw Singapore channel 491168 (https://epg.pw/api/epg.xml?channel_id=491168). The backup must identify the exact Singapore channel and provide at least eight contiguous current/future programmes with explicit timezones; the same 30-minute live alignment applies. Filmtheque is checked every refresh and automatically resumes supplying new listings when available. Existing real programmes are never overwritten. Freshness metadata and the watchdog identify the actual successful source; both source failures remain errors. The combined Philippine EPG is used for GMA News TV and GMA Life TV only.

Cinema One is refreshed exclusively from StreamingTVGuides CINEONE. Kapatid TV5 uses TV Passport station 11379.

## Refresh and gap-handling rules

- The scheduled workflow polls ClickTheCity every **30 minutes**, within the 08:30–21:00 America/Los_Angeles automatic refresh window. Manual user dispatch remains available outside the window; watchdog recovery honors the window even if its job starts late.
- For every configured ClickTheCity network ID, the structured schedule API is the sole authoritative source. Public page text and Chromium output are diagnostic only and are never substituted when the API is empty or unavailable.
- ClickTheCity rows are reconciled using a **gap-only** merge. Existing real programme rows are not replaced, split, shortened, or rewritten. A partially overlapping source row is reported as a reconciliation failure and the channel is restored to its last-known-good state.
- A ClickTheCity stop is taken from an explicit source end time or the next published listing's start. An unbounded final listing is omitted; the updater does not invent a stop time.
- GMA News TV and GMA Life TV use incremental gap-filling. TFC and Kapatid TV5 are refreshed only from their individually assigned sources. GMA Pinoy TV is gap-filled from Filmtheque, or the approved EPG.pw Singapore backup if Filmtheque fails, with times converted to Los Angeles time.
- GMA 7 and GTV are reconciled from their configured ClickTheCity channel IDs only; source failures preserve the previous guide and are reported.
- If an authoritative source is unavailable, empty, stale, or insufficient and no approved fallback succeeds, the previous guide is preserved and the updater reports the channel error. Filmtheque must identify the configured GMA Pinoy TV channel and the requested Singapore date; explicit no-schedule pages never supply programme rows.
- Blank intervals of five minutes or more are reported. **An XML gap alone is not evidence that a provider withheld a schedule**, so no “schedule not published” marker is generated from a blank interval.
- All timestamps are converted to `America/Los_Angeles`.

## Validation

The scheduled workflow runs the regression suite, refreshes configured sources, validates the XMLTV file, and verifies the Cloudflare Worker feed against the published XML on `main`. The obsolete ClickTheCity legacy POST probe is available only on manual dispatch and never supplies schedule data. The XML is committed only when it changes.

A successful GitHub Actions job can be an intentional overnight skip: check the durable run outcome and the per-channel source freshness rather than the green icon alone. The watchdog reports stale coverage even when recovery has been dispatched or deferred; failed dispatched refreshes have a 15-minute cooldown before another watchdog retry.

Independent CI checks code and workflow changes on main and pull requests, without running the production updater.

To validate locally:

```bash
python -m unittest discover -s tests -v
python scripts/validate_epg.py pinas_epg001.xml
```
