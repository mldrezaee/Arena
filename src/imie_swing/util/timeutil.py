"""Time utilities.

All stored timestamps are UTC ISO-8601 with explicit offset. Market dates (Tehran
trading session dates) are Gregorian ISO dates as returned by the provider (which
converts from Jalali). Nothing here guesses a trading calendar: the provider's own
`market_date` values are authoritative for the past.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec="microseconds")


def tehran_now() -> dt.datetime:
    return dt.datetime.now(TEHRAN)


def tehran_today() -> dt.date:
    return tehran_now().date()


def parse_iso_date(value: str | None) -> dt.date | None:
    """Parse YYYY-MM-DD (or full ISO timestamp) into a date; None when absent/invalid."""
    if not value:
        return None
    try:
        s = str(value).strip()[:10]
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def parse_iso_dt(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def days_between(a: str | None, b: str | None) -> int | None:
    da, db = parse_iso_date(a), parse_iso_date(b)
    if da is None or db is None:
        return None
    return (db - da).days


def is_weekend_iran(d: dt.date) -> bool:
    """Thursday(3)=half-open/closed, Friday(4)=closed in the Iranian week. Friday is the weekend."""
    return d.weekday() == 4
