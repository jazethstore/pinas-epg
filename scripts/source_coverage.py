"""Shared source-specific real programme coverage checks."""
from datetime import timezone

try:
    from validate_epg import parse_stamp
except ImportError:
    from scripts.validate_epg import parse_stamp


def is_explicit_gap_marker(program):
    """Return True for display-only schedule-gap annotations, never real shows."""
    title = " ".join((program.findtext("title") or "").split()).casefold()
    description = " ".join((program.findtext("desc") or "").split()).casefold()
    return (
        title.startswith("schedule information not published")
        or "explicit gap marker" in description
        or "this marker is not a claimed programme title" in description
    )


def verified_intervals(rows):
    """Ignore markers, missing titles, invalid stamps, and nonpositive intervals."""
    for row in rows:
        if not (row.findtext("title") or "").strip() or is_explicit_gap_marker(row):
            continue
        start = parse_stamp(row.get("start"))
        stop = parse_stamp(row.get("stop"))
        if start is not None and stop is not None and stop > start:
            yield start.astimezone(timezone.utc), stop.astimezone(timezone.utc)


def has_current_programme(rows, now):
    now = now.astimezone(timezone.utc)
    return any(start <= now < stop for start, stop in verified_intervals(rows))


def latest_verified_stop(rows):
    return max((stop for _, stop in verified_intervals(rows)), default=None)
