"""Narrow schedule policy for verified GMA/GTV daily off-air intervals."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

MANILA = ZoneInfo("Asia/Manila")
GMA_GTV_CHANNELS = {"gma", "gtv"}
OFF_AIR_START = time(23, 30)
OFF_AIR_END = time(5, 30)


def is_gma_gtv_daily_off_air_window(now):
    """True only during the established 23:30–05:30 Manila off-air window."""
    local = now.astimezone(MANILA)
    clock = local.timetz().replace(tzinfo=None)
    return clock >= OFF_AIR_START or clock < OFF_AIR_END


def has_recent_verified_gma_gtv_off_air(channel_id, record, now, max_age_hours=3):
    """Require a recent explicit 'No schedule' page observation and matching owner."""
    if channel_id not in GMA_GTV_CHANNELS or not is_gma_gtv_daily_off_air_window(now):
        return False
    if not isinstance(record, dict):
        return False
    expected_id = "2" if channel_id == "gma" else "143"
    if record.get("source_kind") != "clickthecity" or str(record.get("source_id")) != expected_id:
        return False
    value = record.get("last_verified_off_air_utc")
    if not isinstance(value, str):
        return False
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if observed.tzinfo is None or not is_gma_gtv_daily_off_air_window(observed):
            return False
        age = (now.astimezone(timezone.utc) - observed.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return False
    return 0 <= age <= max_age_hours * 3600
