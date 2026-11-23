# Pinas EPG — updater and XMLTV package

This package contains the assembled guide and its scheduled updater.

## Files
- `pinas_epg001.xml`: XMLTV guide for IPTV players.
- `scripts/update_epg.py`: refreshes all channels except Kapatid TV5 International.
- `scripts/update_kapatid.py`: refreshes Kapatid TV5 International only.
- `scripts/validate_epg.py`: validates XMLTV structure, channel references, timestamps, durations, duplicates, and overlapping schedules.
- `.github/workflows/`: scheduled refresh and review workflows.

## Authoritative source ownership

Each channel has one configured owner to prevent competing sources from leaving duplicate or conflicting entries.

| XMLTV channel | Authoritative source |
|---|---|
| Cinema One | EPG.PW channel **492842 only** |
| Kapatid TV5 International | EPG.PW channel **464818 only** |
| TFC | EPG.PW channel **474984 only** |
| GMA Life TV | EPG.PW channel **410427 only** |
| GMA News TV | EPG.PW channel **410428 only** |
| GMA Pinoy TV | Combined Philippine EPG channel **491168 only** |
| GMA | ClickTheCity GMA page only |
| GTV | ClickTheCity GTV page only |
| PBO | ClickTheCity PBO page only |
| Kapamilya Channel | ClickTheCity Kapamilya Channel page only |
| Solar Flix | ClickTheCity Solar Flix page only |
| VIVA Cinema | ClickTheCity VIVA Cinema page only |

ANC and One PH retain their last known working listings until a verified dedicated source is configured.

## Permanent blank-guide safeguards

- A successful source refresh replaces the old programme rows in the time window actually covered by that source.
- A failed, stale, empty, or sparse source does not erase the last known working schedule.
- Duplicate start times are resolved; a malformed long-duration duplicate cannot mask a correctly timed listing.
- Overlapping listings are clipped at the next programme start, and the validator fails if any overlaps remain.
- Blank intervals of five minutes or more are reported with the channel and adjacent programme names. The updater never fabricates programme titles to disguise missing source data.
- Every timestamp is normalized to `America/Los_Angeles`.
- The Kapatid updater no longer refreshes other channels, so it cannot compete with the main updater.
- Automatic refresh remains every **8 hours**.

## Validation

Run after both update scripts:

```bash
python scripts/validate_epg.py
```

The validator checks channel definitions, programme references, titles, XMLTV timestamps, durations, duplicates, and overlapping slots. It reports uncovered intervals separately so a real source gap is visible rather than silently hidden.
