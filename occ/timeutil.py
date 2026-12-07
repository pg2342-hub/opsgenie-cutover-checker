"""Small time helpers shared by both engines. Everything is minute resolution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_ts(s: str) -> datetime:
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def local(dt: datetime, tz: str) -> datetime:
    return dt.astimezone(ZoneInfo(tz))


def minute_of_week(dt: datetime, tz: str) -> int:
    """Minutes since Monday 00:00 in the given timezone."""
    l = local(dt, tz)
    return l.weekday() * 1440 + l.hour * 60 + l.minute


def period(kind: str, length: int) -> timedelta:
    if kind == "hourly":
        return timedelta(hours=length)
    if kind == "daily":
        return timedelta(days=length)
    if kind == "weekly":
        return timedelta(weeks=length)
    raise ValueError(f"unknown rotation type {kind}")


def minutes(start: datetime, end: datetime, step: int = 1):
    t = start
    while t < end:
        yield t
        t += timedelta(minutes=step)
