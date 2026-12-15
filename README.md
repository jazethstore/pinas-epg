# Pinas EPG — updater and XMLTV package

This repository contains the assembled XMLTV guide, its source-specific updater, regression tests, and scheduled publisher.

## Files

- `pinas_epg001.xml`: XMLTV guide for IPTV players.
- `scripts/update_epg.py`: the coordinated refresh for all configured channel owners.
- `scripts/update_kapatid.py`: legacy compatibility entry point; delegates to the coordinated refresh.
- `scripts/fill_clickthecity_gaps.py`: legacy compatibility entry point; it does not create schedule-gap placeholders.
- `scripts/validate_epg.py`: validates XMLTV structure, channel references, timestamps, durations, duplicates, overlaps, and reports blank intervals.
- `.github/workflows/daily-epg.yml`: scheduled refresh and publication workflow.
- `.github/workflows/kapatid-epg.yml`: manual compatibility workflow using the same coordinated updater.

## Authoritative source ownership

Each actively refreshed channel has one configured source owner. Source IDs and URLs are centralized in `scripts/deps.py`.

| XMLTV channel | Configured authoritative source |
|---|---|
| Cinema One | ClickTheCity dated channel page (`/tv/channels/cinema-one`); page/browser fallback (no numeric network ID assumed) |
| TFC | StreamingTVGuides FILPEHD (UTC, converted to Los Angeles time) |
| Kapatid TV5 | TV Passport station **11379** |
| GMA Pinoy TV | Filmtheque Singapore guide only |
| GMA News TV | Combined Philippine EPG channel **491164** |
| GMA Life TV | Combined Philippine EPG channel **491154** |
| GMA 7 | StreamFix Philippines guide only |
| GTV | StreamFix Philippines guide only |
| PBO | ClickTheCity network ID **142** |
| Kapamilya Channel | ClickTheCity network ID **184** |
| Solar Flix | ClickTheCity network ID **137** |
| VIVA Cinema | ClickTheCity network ID **155** |
| TV5 | ClickTheCity network ID **5** |
| Jeepney TV | ClickTheCity network ID **179** |
| ANC | Disabled until a Singapore-specific source is verified |

GMA 7 and GTV use StreamFix exclusively at https://www.streamfix.io/en/tv-guide/philippines. They must not silently fall back to ClickTheCity or another provider when StreamFix is unavailable or rate-limited. StreamFix HTTP 429 responses use bounded backoff; if the source remains unavailable, the previous guide is preserved and the error is reported.

EPG.PW is prohibited for every channel, including TFC. TFC uses only its assigned StreamingTVGuides FILPEHD source; if that source is unavailable, the last-known-good guide is retained.

GMA Pinoy TV uses only the Filmtheque Singapore guide at https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg. Its schedule is converted to Los Angeles time and shifted by the agreed 47-minute live alignment. The combined Philippine EPG is used for GMA News TV and GMA Life TV only.

Cinema One is refreshed from ClickTheCity's dated channel page at https://www.clickthecity.com/tv/channels/cinema-one. Because no numeric network ID is assumed, the updater uses the existing page-text/browser fallback and accepts only dated, bounded schedule entries. Kapatid TV5 uses TV Passport station 11379. ANC remains disabled until a Singapore-specific source is verified.

## Refresh and gap-handling rules

- The scheduled workflow polls ClickTheCity every **30 minutes** because publication times are unpredictable.
- ClickTheCity structured JSON is preferred; dated page text and Chromium rendering are fallbacks when the structured endpoint is unavailable.
- ClickTheCity rows are reconciled using a **gap-only** merge. Existing real programme rows are not replaced, split, shortened, or rewritten. A partially overlapping source row is reported as a reconciliation failure and the channel is restored to its last-known-good state.
- A ClickTheCity stop is taken from an explicit source end time or the next published listing's start. An unbounded final listing is omitted; the updater does not invent a stop time.
- GMA News TV and GMA Life TV use incremental gap-filling. TFC and Kapatid TV5 are refreshed only from their individually assigned sources. GMA Pinoy TV is gap-filled from Filmtheque only, with its times converted to Los Angeles time.
- GMA 7 and GTV are reconciled from StreamFix only. A StreamFix failure does not trigger a provider fallback; the previous guide is preserved and the channel error is reported.
- If an authoritative source is unavailable, empty, stale, or insufficient, the previous guide is preserved and the updater reports the channel error.
- Blank intervals of five minutes or more are reported. **An XML gap alone is not evidence that a provider withheld a schedule**, so no “schedule not published” marker is generated from a blank interval.
- All timestamps are converted to `America/Los_Angeles`.

## Validation

The scheduled workflow runs the regression suite, probes the ClickTheCity legacy endpoint without treating an empty probe as schedule data, refreshes configured sources, validates the XMLTV file, and verifies the Cloudflare Worker feed against the published XML on `main`. The XML is committed only when it changes.

To validate locally:

```bash
python -m unittest discover -s tests -v
python scripts/validate_epg.py pinas_epg001.xml
```
