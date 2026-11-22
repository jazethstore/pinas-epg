# Pinas EPG — updater and XMLTV package

This package contains the current assembled guide and the updater scripts used by the repository.

## Files
- `pinas_epg001.xml`: XMLTV guide for IPTV players.
- `scripts/update_epg.py`: EPG.PW and other configured source updater.
- `scripts/update_kapatid.py`: Kapatid TV5 International and ClickTheCity updater.
- `scripts/validate_epg.py`: XMLTV structure, channel-reference, timing, duplicate, and duration validator.
- `.github/workflows/`: scheduled refresh and review-package workflows.

## Source ownership
- Cinema One: EPG.PW channel 492842 only.
- Kapatid TV5 International: EPG.PW channel 464818.
- PBO, Kapamilya Channel, Solar Flix, VIVA Cinema, and GTV: ClickTheCity channel pages.
- GTV has its own XMLTV channel ID (`gtv`) and is not mapped to GMA News TV.
- Other channels retain their configured source mappings.

## Update behavior
- All automatic sources refresh together every 8 hours.
- New programme slots are merged into the existing guide; known slots are preserved when a source temporarily omits them.
- A same-start-time source row may correct that slot.
- Uncovered intervals are reported instead of being filled with invented programme titles.
- All programme timestamps are converted to America/Los_Angeles.

## Validation notes
The current review build contains 13 channels and 724 programme entries, with 0 structural validation errors. Two ClickTheCity stop times are inferred from the next listed programme start and are marked in their descriptions.
