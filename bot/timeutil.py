"""Time helpers. The database stores reminder instants in UTC and task due
dates as plain local dates (YYYY-MM-DD) in the user's timezone."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def local_now(tz: str) -> datetime:
    return utcnow().astimezone(ZoneInfo(tz))


def is_valid_tz(tz: str) -> bool:
    try:
        ZoneInfo(tz)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def parse_hhmm(value: str) -> time:
    m = _HHMM.match(value.strip())
    if not m:
        raise ValueError(f"expected HH:MM, got {value!r}")
    return time(int(m.group(1)), int(m.group(2)))


def parse_date(value: str) -> date:
    return date.fromisoformat(value.strip())


def parse_local_datetime(value: str, tz: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' (or with a T) in the user's timezone, return UTC."""
    value = value.strip().replace("T", " ")
    naive = datetime.strptime(value[:16], "%Y-%m-%d %H:%M")
    return naive.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def to_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso_utc(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def fmt_local(dt_utc: datetime, tz: str) -> str:
    return dt_utc.astimezone(ZoneInfo(tz)).strftime("%a %d %b %H:%M")


def next_at(local_day: date, hhmm: str, tz: str) -> datetime:
    """UTC instant of HH:MM on a local day."""
    t = parse_hhmm(hhmm)
    return datetime.combine(local_day, t, tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def week_bounds(today: date) -> tuple[date, date]:
    """Today through the next 6 days."""
    return today, today + timedelta(days=6)
