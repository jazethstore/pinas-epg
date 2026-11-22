# Pinas EPG — final review package

This package is a review build from the `epg-live-feed-review` branch. It does not replace the live `main` branch.

## Contents
- `pinas_epg001.xml`: assembled XMLTV guide.
- `scripts/update_epg.py`: EPG.PW updater.
- `scripts/update_kapatid.py`: Kapatid TV5 International and ClickTheCity updater.
- `scripts/validate_epg.py`: strict XMLTV structure and timing validator.
- `.github/workflows/`: scheduled refresh workflows, including the branch-safe Kapatid push fix.

## Source ownership
- Cinema One: EPG.PW channel 492842 only.
- Kapatid TV5 International: EPG.PW channel 464818.
- PBO, Kapamilya Channel, Solar Flix, VIVA Cinema, GTV: ClickTheCity channel pages.
- GTV has its own XMLTV channel ID (`gtv`) and is not mapped to GMA News TV.
- Other existing channel schedules are preserved from the repository XML and refreshed only by their configured EPG.PW mappings.

All programme times use explicit Los Angeles offsets. When a ClickTheCity row omitted a stop time but the next listed programme supplied a definite start, the stop was set to that next start and marked as inferred in the programme description.

## Review status
This is a review build. Check the XML and channel mapping before using it in production. The live `main` branch is intentionally unchanged by this review workflow.
