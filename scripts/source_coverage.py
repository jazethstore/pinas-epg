"""Shared source-specific real programme coverage checks."""
from datetime import datetime, timedelta, timezone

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


GMA_PINOY_RETAINED_STATUS = "retained_verified_coverage"
GMA_PINOY_RETENTION_MAX_AGE = timedelta(hours=3)
GMA_PINOY_RETENTION_MIN_COVERAGE = timedelta(hours=3)


def gma_pinoy_retention_allowed(rows, record, now):
    """Bounded grace: approved last-success identity, actual continuous guide, no fabricated freshness."""
    if not isinstance(record, dict):
        return False
    if (record.get("source_kind"), str(record.get("source_id"))) not in {
        ("filmtheque", "gma-pinoy-tv-sg"), ("epg_pw", "491168")
    }:
        return False
    try:
        fetched = datetime.fromisoformat(record["last_successful_fetch_utc"].replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            return False
        now = now.astimezone(timezone.utc)
        age = now - fetched.astimezone(timezone.utc)
    except (KeyError, AttributeError, TypeError, ValueError):
        return False
    if not timedelta(0) <= age <= GMA_PINOY_RETENTION_MAX_AGE:
        return False
    cursor = now
    for start, stop in sorted(verified_intervals(rows)):
        if stop <= cursor:
            continue
        if start > cursor:
            break
        cursor = stop
        if cursor >= now + GMA_PINOY_RETENTION_MIN_COVERAGE:
            return True
    return False
