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
| GMA Pinoy TV | EPG.pw Singapore 491168 (best-effort; Filmtheque paused) |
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

EPG.pw is prohibited for every channel except GMA Pinoy TV Singapore. TFC uses only its assigned StreamingTVGuides FILPEHD source; if that source is unavailable, the last-known-good guide is retained.

GMA Pinoy TV uses only the approved EPG.pw Singapore channel 491168 (https://epg.pw/api/epg.xml?channel_id=491168). Filmtheque is paused and is not polled. The feed must identify the exact Singapore channel, use explicit timezone offsets and supply at least eight contiguous current/future programmes; dated UTC requests repair short default responses at day/year rollover. The same 30-minute earlier live alignment and Los Angeles timestamps apply. GMA Pinoy TV is best-effort: missing, stale or invalid source data is reported as a non-blocking warning, does not advance its successful-fetch timestamp, and retains existing real programmes. The other 13 channel owners and all structural, mandatory ClickTheCity coverage and Worker checks remain required. The combined Philippine EPG is used for GMA News TV and GMA Life TV only.

Cinema One is refreshed exclusively from StreamingTVGuides CINEONE. Kapatid TV5 uses TV Passport station 11379.

## Refresh and gap-handling rules

- The scheduled workflow polls ClickTheCity every **30 minutes**, within the 08:30–21:00 America/Los_Angeles automatic refresh window. Manual user dispatch remains available outside the window; watchdog recovery honors the window even if its job starts late.
- For every configured ClickTheCity network ID, the structured schedule API is the sole authoritative source. Public page text and Chromium output are diagnostic only and are never substituted when the API is empty or unavailable.
- ClickTheCity rows are reconciled using a **gap-only** merge. Existing real programme rows are not replaced, split, shortened, or rewritten. A partially overlapping source row is reported as a reconciliation failure and the channel is restored to its last-known-good state.
- A ClickTheCity stop is taken from an explicit source end time or the next published listing's start. An unbounded final listing is omitted; the updater does not invent a stop time.
- GMA News TV and GMA Life TV use incremental gap-filling. TFC and Kapatid TV5 are refreshed only from their individually assigned sources. GMA Pinoy TV is gap-filled from EPG.pw Singapore, with times converted to Los Angeles time.
- GMA 7 and GTV are reconciled from their configured ClickTheCity channel IDs only; source failures preserve the previous guide and are reported.
- If an authoritative source is unavailable, empty, stale, or insufficient and no approved fallback succeeds, the previous guide is preserved and the updater reports the channel error. GMA Pinoy TV is the only non-blocking source; no missing listings are fabricated.
- Blank intervals of five minutes or more are reported. **An XML gap alone is not evidence that a provider withheld a schedule**, so no “schedule not published” marker is generated from a blank interval.
- All timestamps are converted to `America/Los_Angeles`.

## Validation

The scheduled workflow runs the regression suite, refreshes configured sources, validates the XMLTV file, and verifies the Cloudflare Worker feed against the published XML on `main`. The obsolete ClickTheCity legacy POST probe is opt-in on manual dispatch, time-bounded, non-blocking, and never supplies schedule data. The XML is committed only when it changes.

A successful GitHub Actions job can be an intentional overnight skip: check the durable run outcome and the per-channel source freshness rather than the green icon alone. The watchdog waits up to 12 minutes for a dispatched or active recovery to actually finish its refresh, mandatory coverage and public Worker verification, then rechecks the latest jointly published XML and freshness snapshot up to three times. Dispatch acceptance, a skipped green run, or old fresh-looking XML cannot count as a confirmed recovery. Failed dispatched refreshes have a 15-minute cooldown before another watchdog retry. The recovery and watchdog independently enforce the same inclusive 35-minute source freshness limit, reject future timestamps, and distinguish the three-hour permitted off-air coverage exception from the 35-minute source-observation deadline. Each successful authoritative provider's verification timestamp is recorded when its own response passes validation; the global batch timestamp records ledger publication only.

Independent CI checks code and workflow changes on main and pull requests, without running the production updater.

The refresh runs tests once against the exact latest source revision. It may publish validated sibling updates after the explicit required-source failure exit (42), but unexpected updater or diagnostic-write failures cannot publish candidate files. An incomplete required poll is explicitly identified as retained coverage rather than a fresh success. The TV Passport updater can stop at an unavailable future page or use the existing exact current-programme prefix when a previous broadcast page is unavailable; all existing source-identity, minimum-row and contiguous three-hour checks remain mandatory. Existing programme history is retained; gap-fill and overnight audits parse existing timestamps once per batch instead of repeatedly parsing every archived row.

To validate locally:

```bash
python -m unittest discover -s tests -v
python scripts/validate_epg.py pinas_epg001.xml
```

## Scheduler recovery

Both GitHub cron triggers share GitHub's scheduling service; an interruption can suppress both. A manual dispatch of the watchdog on main now runs the same recovery checks within 08:30–21:00 Los Angeles time, with active-run and cooldown protections. An independent authorized monitor can use this entry point when no recent production run exists. Outside the refresh window a manual watchdog reports status but cannot dispatch a refresh. This is a recovery mechanism, not a guarantee of GitHub scheduler delivery.

TV5 uses a narrow Saturday 07:00 Manila sign-on exception observed from its authoritative ClickTheCity network 5 schedule in run #1099. It leaves the earlier interval blank and requires three continuous hours of actual source listings from sign-on; other initial and internal gaps still fail.
