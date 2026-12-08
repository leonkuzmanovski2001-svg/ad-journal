"""The time range every view is filtered by.

A range is two calendar days in `DISPLAY_TIMEZONE`, inclusive at both
ends, and the pair of UTC instants those days cover. The days are what a
person chose; the instants are what the database is asked about.

Decided, and enforced by tests/test_ranges.py:

  Calendar periods to date, not trailing windows. "Month" on 6 October
  is 1 to 6 October, not the thirty days before it. A trailing window
  answers a question nobody asked of a journal -- "how did the last
  thirty days go" moves every morning and never lines up with a
  statement.

  Weeks start on Monday. Quarters start in January, April, July and
  October. "Day" is today.

  Every boundary is a local midnight in `DISPLAY_TIMEZONE`, the same zone
  the day-grouping uses. A month boundary at 00:00 in New York is 04:00
  UTC, and a trade closed in between would be in one month on the
  calendar and the other in the totals if the two used different zones.
  Enforced by tests/test_ranges.py::test_the_month_boundary_is_local_midnight_on_both_dialects.

  The end bound is inclusive and is the last microsecond of the last
  day, because `until` is inclusive on every endpoint that takes it and
  both dialects store microseconds. Enforced by
  tests/test_ranges.py::test_the_last_microsecond_of_a_month_is_in_that_month.

  "All time" has no bounds at all. Its days are the first closed trade's
  and today, for the label; with no trades it has no start day and the
  label says so.

  A range nobody can store is refused rather than clamped. Day one in a
  zone east of UTC begins before the first instant a `datetime` can
  hold, and the day after the last one does not exist.
  Enforced by tests/test_ranges.py::test_a_day_with_no_representable_midnight_is_refused.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ad_journal.errors import ApiError

PRESETS = ("day", "week", "month", "quarter", "year", "all", "custom")
DEFAULT_PRESET = "month"

_ONE_MICROSECOND = timedelta(microseconds=1)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Resolved:
    preset: str
    # Local calendar days, inclusive. `start` is None only for All time
    # with nothing in the database.
    start: date | None
    end: date
    # UTC instants handed to the database. Both None for All time.
    since: datetime | None
    until: datetime | None
    label: str
    today: date


def today_in(tz: ZoneInfo, now: datetime | None = None) -> date:
    """Today's date where the person is, not where the server is."""
    return (now or datetime.now(UTC)).astimezone(tz).date()


def period_start(preset: str, today: date) -> date:
    """The first day of the calendar period containing `today`."""
    if preset == "day":
        return today
    if preset == "week":
        return today - timedelta(days=today.weekday())
    if preset == "month":
        return today.replace(day=1)
    if preset == "quarter":
        return today.replace(month=(today.month - 1) // 3 * 3 + 1, day=1)
    if preset == "year":
        return today.replace(month=1, day=1)
    raise ValueError(f"{preset!r} is not a calendar period")


def start_of_day(day: date, tz: ZoneInfo) -> datetime:
    """The first instant of `day` in `tz`, in UTC.

    Local midnight, read with `fold=0`. Where a clock change skips
    midnight, that reading lands on the first instant the day actually
    has; where it repeats one, on the earlier of the two. Enforced over
    every day of several years in zones that move their clocks at
    midnight by tests/test_ranges.py::test_every_instant_belongs_to_the_day_it_falls_on.

    Raises OverflowError for a day whose midnight is outside what a
    `datetime` can hold.
    """
    return datetime.combine(day, time(0), tzinfo=tz).astimezone(UTC)


def day_bounds(start: date, end: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """(since, until) covering `start` to `end` inclusive.

    `until` is the last microsecond before the next day begins, so that
    an inclusive comparison against it keeps 23:59:59.999999 and drops
    00:00 -- the convention every `until` in this API already has.
    """
    try:
        since = start_of_day(start, tz)
        until = start_of_day(end + timedelta(days=1), tz) - _ONE_MICROSECOND
    except OverflowError:
        raise ApiError(
            422,
            "range_out_of_bounds",
            "That range begins or ends outside the dates that can be stored.",
        ) from None
    return since, until


@dataclass(frozen=True)
class WholeDays:
    first: date | None
    last: date | None
    since: datetime | None
    until: datetime | None


def whole_days(
    since: datetime | None, until: datetime | None, tz: ZoneInfo
) -> WholeDays:
    """The local days `since` and `until` fall on, and the instants covering them.

    The journal lists days, and a day's row reports that whole day's
    trades. A bound in the middle of a day selects the day; it does not
    cut the day's figures in half. Enforced by
    tests/test_ranges.py::test_a_journal_row_reports_its_whole_day_under_a_mid_day_bound.
    """
    first = since.astimezone(tz).date() if since is not None else None
    last = until.astimezone(tz).date() if until is not None else None
    try:
        day_since = start_of_day(first, tz) if first is not None else None
        day_until = (
            start_of_day(last + timedelta(days=1), tz) - _ONE_MICROSECOND
            if last is not None
            else None
        )
    except OverflowError:
        raise ApiError(
            422,
            "range_out_of_bounds",
            "That range begins or ends outside the dates that can be stored.",
        ) from None
    return WholeDays(first, last, day_since, day_until)


def label(start: date | None, end: date, today: date) -> str:
    """The range as a person reads it: "1–6 Oct", "29 Sep – 5 Oct".

    The year is shown only when it is not this year or the range crosses
    one, because "1–6 Oct" on 6 October needs no year and "1–6 Oct" in a
    custom range from last year is a different week.
    """
    if start is None:
        return "No trades yet"

    def day_month(d: date) -> str:
        return f"{d.day} {_MONTHS[d.month - 1]}"

    crosses_year = start.year != end.year
    suffix = "" if crosses_year or end.year == today.year else f" {end.year}"

    if crosses_year:
        return f"{day_month(start)} {start.year} – {day_month(end)} {end.year}"
    if start == end:
        return f"{day_month(end)}{suffix}"
    if start.month == end.month:
        return f"{start.day}–{day_month(end)}{suffix}"
    return f"{day_month(start)} – {day_month(end)}{suffix}"


def resolve(
    preset: str,
    tz: ZoneInfo,
    today: date,
    *,
    start: date | None = None,
    end: date | None = None,
    first_trade_day: date | None = None,
) -> Resolved:
    """Turn what the selector says into days and instants.

    Raises ApiError on anything it will not answer, rather than guessing
    at what the caller meant: an unknown preset, dates sent with a preset
    that does not take them, a custom range missing a day, or one that
    ends before it begins.
    """
    if preset not in PRESETS:
        raise ApiError(
            422, "invalid_range_preset", "preset must be one of: " + ", ".join(PRESETS)
        )

    if preset != "custom" and (start is not None or end is not None):
        # Ignoring them would answer a question the caller did not ask
        # and give no sign of it.
        raise ApiError(
            422, "invalid_range", "start and end are only accepted with preset=custom."
        )

    if preset == "custom":
        if start is None or end is None:
            raise ApiError(
                422, "invalid_range", "A custom range needs both a start and an end day."
            )
        if start > end:
            raise ApiError(
                422, "invalid_range", "A range cannot end before it begins."
            )
        since, until = day_bounds(start, end, tz)
        first, last = start, end
    elif preset == "all":
        since = until = None
        first, last = first_trade_day, today
        if first is not None and first > last:
            # A trade dated after today in this zone. Show it rather
            # than draw a range that runs backwards.
            last = first
    else:
        first, last = period_start(preset, today), today
        since, until = day_bounds(first, last, tz)

    return Resolved(
        preset=preset,
        start=first,
        end=last,
        since=since,
        until=until,
        label=label(first, last, today),
        today=today,
    )
