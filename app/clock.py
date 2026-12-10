from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

DHAKA = ZoneInfo("Asia/Dhaka")


def now_dhaka() -> datetime:
    return datetime.now(DHAKA)


def to_dhaka(dt: datetime) -> datetime:
    return dt.astimezone(DHAKA)
