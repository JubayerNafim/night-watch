from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    DHAKA: tzinfo = ZoneInfo("Asia/Dhaka")
except ZoneInfoNotFoundError:  # no tz database on this host; Dhaka has no DST
    DHAKA = timezone(timedelta(hours=6))


def now_dhaka() -> datetime:
    return datetime.now(DHAKA)


def to_dhaka(dt: datetime) -> datetime:
    return dt.astimezone(DHAKA)
