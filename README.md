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

Each actively refreshed channel has one configured source owner. The source IDs below are centralized in `scripts/deps.py`. The previously used provider has been removed from the updater, source registry, and scheduled refresh path.

| XMLTV channel | Configured authoritative source |
|---|---|
| Cinema One | Retained last-known listings; refresh disabled pending a verified replacement |
| TFC | Retained last-known listings; refresh disabled pending a verified replacement |
| Kapatid TV5 International | Retained last-known listings; refresh disabled pending a verified replacement |
| GMA Pinoy TV | Filmtheque Singapore guide only; converted to Los Angeles time with the agreed +47-minute alignment |
| GMA News TV | Combined Philippine EPG channel **491164** |
| GMA Life TV | Combined Philippine EPG channel **491154** |
| GMA 7 | ClickTheCity network ID **2** |
| GTV | ClickTheCity network ID **143** |
| PBO | ClickTheCity network ID **142** |
| Kapamilya Channel | ClickTheCity network ID **184** |
| Solar Flix | ClickTheCity network ID **137** |
| VIVA Cinema | ClickTheCity network ID **155** |

GMA Pinoy TV uses only the Filmtheque Singapore guide at https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg. Its Singapore schedule is converted to Los Angeles time and shifted by the agreed 47-minute live alignment. The combined Philippine EPG is used for GMA News TV and GMA Life TV only. GMA 7 and GTV use their own ClickTheCity schedules (network IDs **2** and **143**).

Cinema One, TFC, and Kapatid TV5 International retain their existing XML listings, but automatic refresh is disabled until reliable replacement sources are verified. ANC remains disabled until a Singapore-specific source is verified.

## Refresh and gap-handling rules

- The scheduled workflow polls ClickTheCity every **30 minutes**.
- ClickTheCity structured JSON is preferred; dated page text and Chromium rendering are fallbacks when the structured endpoint is unavailable.
- ClickTheCity rows are reconciled using a **gap-only** merge. Existing real programme rows are not replaced, split, shortened, or rewritten. A partially overlapping source row is reported as a reconciliation failure and the channel is restored to its last-known-good state.
- A ClickTheCity stop is taken from an explicit source end time or the next published listing's start. An unbounded final listing is omitted; the updater does not invent a stop time.
- GMA News TV and GMA Life TV use incremental gap-filling. Cinema One, TFC, and Kapatid TV5 International are not automatically refreshed while replacement sources are being verified. Their last-known XML rows remain in place. GMA Pinoy TV is gap-filled from the Filmtheque Singapore guide only, with its times converted to Los Angeles time.
- If an authoritative source is unavailable, empty, stale, or insufficient, the previous guide is preserved and the updater reports the channel error.
- Blank intervals of five minutes or more are reported. **An XML gap alone is not evidence that a provider withheld a schedule**, so no “schedule not published” marker is generated from a blank interval.
- All timestamps are converted to `America/Los_Angeles`.

## Validation

The scheduled workflow runs the complete regression suite, probes the ClickTheCity legacy endpoint without treating an empty probe as schedule data, refreshes the configured sources, validates the XMLTV file, and verifies the Cloudflare Worker feed against the published Cinema One guide on `main`. The XML is committed only when it changes.

To validate locally:

```bash
python -m unittest discover -s tests -v
python scripts/validate_epg.py pinas_epg001.xml
```
