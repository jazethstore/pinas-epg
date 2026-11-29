# Pinas EPG — updater and XMLTV package

This package contains the assembled XMLTV guide, its source-specific updater scripts, and its scheduled publisher.

## Files
- `pinas_epg001.xml`: XMLTV guide for IPTV players.
- `scripts/update_epg.py`: updates all channels except Kapatid TV5 International.
- `scripts/update_kapatid.py`: updates Kapatid TV5 International only.
- `scripts/fill_clickthecity_gaps.py`: adds an explicit "schedule information not published" marker when ClickTheCity omits a near-term slot; it never invents a programme title.
- `scripts/validate_epg.py`: validates XMLTV structure, channel references, timestamps, durations, duplicates, overlaps, and near-term coverage.
- `.github/workflows/daily-epg.yml`: automatic 30-minute update, validation, and publication.
- `.github/workflows/kapatid-epg.yml`: manual full refresh using the same source ownership and validation process.

## One authoritative source per channel

| XMLTV channel | Sole configured source |
|---|---|
| Cinema One | EPG.PW channel **492842 only** |
| Kapatid TV5 International | EPG.PW channel **464818 only** |
| TFC | EPG.PW channel **474984 only** |
| GMA Pinoy TV | OnTVTonight East **69027006** |
| GMA News TV | Combined Philippine EPG channel **491164** |
| GMA Life TV | Combined Philippine EPG channel **491154** |
| GMA | ClickTheCity GMA page |
| GTV | ClickTheCity GTV page |
| PBO | ClickTheCity PBO page |
| Kapamilya Channel | ClickTheCity Kapamilya Channel page |
| Solar Flix | ClickTheCity Solar Flix page |
| VIVA Cinema | ClickTheCity VIVA page |

TV5, Jeepney TV, and ANC are optional placeholder owners (ClickTheCity source ID `0`) until verified network IDs are confirmed; existing schedules are retained.

## Permanent blank-guide safeguards

- Each channel has one source owner. Competing feeds are not merged into the same channel.
- A successful refresh replaces the old listings only within the verified source time window.
- If a source is unavailable, stale, empty, or incomplete, the last working schedule is preserved.
- ClickTheCity uses static/Reader retrieval first and Chromium rendering as a fallback for JavaScript-loaded schedules.
- Duplicate start times are resolved; the shorter valid slot wins over a malformed long duplicate.
- Overlapping programmes are normalized before publication, and the validator rejects any remaining overlap.
- Blank intervals of five minutes or more are reported for every channel.
- For the six ClickTheCity channels, an explicit gap marker is inserted when the publisher provides no near-term programme. The marker clearly says the schedule was not published; it does not pretend to be a real show.
- The publishing workflow requires continuous coverage for the next eight hours on GMA, GTV, Kapamilya Channel, PBO, Solar Flix, and VIVA Cinema.
- All timestamps are converted to `America/Los_Angeles`.
- Automatic updates run every **30 minutes** (UTC).

## Validation

The scheduled workflow runs regression tests, refreshes the sources, marks any remaining unpublished ClickTheCity intervals, then validates XMLTV structure and eight-hour coverage before committing the XML.

To validate locally:

```bash
python -m unittest discover -s tests -v
python scripts/validate_epg.py pinas_epg001.xml --require-coverage gma,gtv,kapamilya_channel,pbo,solar_flix,viva_cinema --coverage-hours 8
```
