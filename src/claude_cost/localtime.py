"""Day arithmetic in one place. Reporting days are local days in the configured time zone
(`tz`; None = the system's local time); price effective dates are UTC days (see price_day)."""
from __future__ import annotations

import os
import re
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo


def local_day(epoch: float, tz: tzinfo | None) -> date:
    """The local calendar day an epoch timestamp falls on."""
    return datetime.fromtimestamp(epoch, tz).date()


def today(now: datetime, tz: tzinfo | None) -> date:
    """`now` as a local calendar day."""
    return now.astimezone(tz).date() if tz else now.date()


def day_start(day: date, tz: tzinfo | None) -> float:
    """Epoch of local midnight at the start of `day`."""
    return datetime.combine(day, time.min, tz).timestamp()


def day_end(day: date, tz: tzinfo | None) -> float:
    """Epoch of local midnight ending `day` (exclusive upper bound)."""
    return day_start(day + timedelta(1), tz)


def days_before(epoch: float, days: int, tz: tzinfo | None) -> float:
    """Epoch of the same local time of day `days` days earlier."""
    return (datetime.fromtimestamp(epoch, tz) - timedelta(days)).timestamp()


@dataclass(frozen=True)
class Period:
    """A span of whole local days, or, with `since` and `until`, between two exact moments (aware
    datetimes); `start` and `end` are then the days those fall on."""
    start: date  # first local day, inclusive
    end: date    # last local day, inclusive
    since: datetime | None = None  # the first moment counted; None: the start of `start`
    until: datetime | None = None  # the first moment left out; None: the end of `end`

    @classmethod
    def of(cls, first: date, last: date) -> Period:
        """From `first` to `last`, each a date (the whole day counts) or a `datetime`, an exact moment."""
        since = first if isinstance(first, datetime) else None
        until = last if isinstance(last, datetime) else None
        return cls(since.date() if since else first, until.date() if until else last, since, until)

    @property
    def first(self) -> str | None:
        """The start as printed: an exact moment with its offset, else the date; None for all time."""
        return None if self == ALL_TIME else (self.since or self.start).isoformat()

    @property
    def last(self) -> str | None:
        """The end as printed, like `first`."""
        return None if self == ALL_TIME else (self.until or self.end).isoformat()

    def __str__(self) -> str:
        return "all time" if self == ALL_TIME else f"{self.first} to {self.last}"

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def bounds(self, tz: tzinfo | None) -> tuple[float, float]:
        """Epoch range [lo, hi) of the Period: the one place a Period becomes bounds. The first and
        last date there are leave their side open."""
        if self.since:
            lo = self.since.timestamp()
        else:
            lo = float("-inf") if self.start == date.min else day_start(self.start, tz)
        if self.until:
            hi = self.until.timestamp()
        else:
            hi = float("inf") if self.end == date.max else day_end(self.end, tz)
        return lo, hi


ALL_TIME = Period(date.min, date.max)


def price_day(epoch: float) -> date:
    """The UTC day a request is priced on. Deliberately not the local day: the price table's
    effective dates and the stored costs are UTC-based, so ingest and the Compact analysis
    must agree on it regardless of the configured time zone."""
    return datetime.fromtimestamp(epoch, timezone.utc).date()


def parse_since(text: str, today_: date) -> date:
    """A `since` value: an ISO date (2026-10-01) or a number of days back (7d).
    Raises ValueError when it is neither."""
    text = text.strip()
    if text.endswith("d"):
        days = int(text[:-1])
        if days < 0:
            raise ValueError("days back cannot be negative")
        try:
            return today_ - timedelta(days=days)
        except OverflowError:
            raise ValueError("days back out of range") from None
    return date.fromisoformat(text)


TIME_FORMS = "YYYY-MM-DD, YYYY-MM-DDTHH:MM[:SS] with an optional Z or ±HH:MM"
_DATE_OR_TIME = re.compile(r"\d{4}-\d\d-\d\d(T\d\d:\d\d(:\d\d)?(Z|[+-]\d\d:\d\d)?)?", re.ASCII)


def parse_time(text: str, today_: date, tz: tzinfo | None, days_back: bool = False) -> date:
    """A date, or a `datetime` for a date with a time (aware, in the configured zone); with
    `days_back`, also a number of days back (7d). A time without an offset is in the configured
    zone, and one that occurs twice there means the first. Raises ValueError for anything else."""
    text = text.strip()
    if days_back and re.fullmatch(r"\d+d", text, re.ASCII):
        return parse_since(text, today_)
    if not _DATE_OR_TIME.fullmatch(text):
        raise ValueError(f"not a date or a time: {text!r}")
    if "T" not in text:
        return date.fromisoformat(text)
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)  # None stays naive: the system's local time
    try:
        epoch = moment.timestamp()
        return datetime.fromtimestamp(epoch, tz) if tz else datetime.fromtimestamp(epoch).astimezone()
    except (OverflowError, OSError):
        raise ValueError(f"time out of range: {text!r}") from None


def zone_in_effect(tz: tzinfo | None) -> str:
    """Names the zone reporting days are cut in, for a key that must change when it does: the
    configured one, else the system's (`TZ`, or the zoneinfo file `/etc/localtime` points to) with
    the offsets and names Python reads from it."""
    key = getattr(tz, "key", None)
    if tz is not None:
        return f"zone:{key or tz}"
    link = os.environ.get("TZ") or os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    return f"system:{link}:{_time.timezone}:{_time.altzone}:{_time.tzname}"
