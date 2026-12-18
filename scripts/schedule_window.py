"""Shared Los Angeles local-time window for scheduled EPG jobs."""
from datetime import datetime
from zoneinfo import ZoneInfo

LOS_ANGELES = ZoneInfo("America/Los_Angeles")


def is_active_refresh_window(now=None):
    """Return True from 09:00 inclusive to 21:00 exclusive in Los Angeles."""
    local_now = (now or datetime.now(LOS_ANGELES)).astimezone(LOS_ANGELES)
    return 9 <= local_now.hour < 21
