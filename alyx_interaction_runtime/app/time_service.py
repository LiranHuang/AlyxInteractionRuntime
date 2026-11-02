from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

BEIJING_TZ_NAME = 'Asia/Shanghai'
BEIJING_TZ = ZoneInfo(BEIJING_TZ_NAME)
BERLIN_TZ_NAME = 'Europe/Berlin'
BERLIN_TZ = ZoneInfo(BERLIN_TZ_NAME)


def beijing_now() -> datetime:
    return datetime.now(BEIJING_TZ)


def berlin_now() -> datetime:
    return datetime.now(BERLIN_TZ)


def beijing_date_str() -> str:
    return beijing_now().date().isoformat()


def beijing_iso(timespec: str = 'seconds') -> str:
    return beijing_now().isoformat(timespec=timespec)
