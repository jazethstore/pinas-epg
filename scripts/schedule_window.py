"""Shared Los Angeles local-time window for scheduled EPG jobs."""
from datetime import datetime
from zoneinfo import ZoneInfo

LOS_ANGELES = ZoneInfo("America/Los_Angeles")


def is_active_refresh_window(now=None):
    """Return True from 08:30 inclusive to 21:00 exclusive in Los Angeles."""
    local_now = (now or datetime.now(LOS_ANGELES)).astimezone(LOS_ANGELES)
    return (local_now.hour > 8 or (local_now.hour == 8 and local_now.minute >= 30)) and local_now.hour < 21
