"""Check FLEX_STATEMENT_TIMEZONE against when option fills can happen.

ASSUMPTION, stated because it is the whole of this check: this account
trades US-listed equity options, which fill only during the US regular
session. FLEX_OPTION_SESSION says so explicitly (default
`America/New_York 09:30-16:15`) rather than this module assuming it.
An account trading something else -- index options in global trading
hours, options on another exchange, a different session -- makes this
check refuse correct statements, loudly, and the setting has to be
revisited for that account rather than widened until it passes.

Why it exists alongside ad_journal.flex.clock: the clock check compares
`whenGenerated` with our clock, and one reading cannot separate a zone
error from the age of a cached statement. IBKR does serve cached
statements -- that is how the clock check first refused a correct one.
A wrong zone also moves every fill by the zone error, and how old the
statement is cannot move a fill back inside the session. The two checks
fail independently; a wrong zone gets through only if both miss.

What it catches depends on the tolerance and on this account's fills,
and that is a limit, not a detail. A zone wrong by D hours moves every
fill by D. It is refused if any option fill lands outside the session
widened by the tolerance:

  * zone too far **west** (fills read late -- the dangerous direction):
    caught when some fill really happened within D minus the tolerance
    of the close;
  * zone too far **east** (fills read early): caught when some fill
    really happened within D minus the tolerance of the open.

A wide tolerance catches only large errors. Weekends are refused
outright, which catches a shift across midnight whatever the hour.

Expirations and stock fills are not checked: an expiration carries a
date, not a time, and stocks trade in extended hours.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ad_journal.db.enums import SecurityType
from ad_journal.flex.parser import ParsedExecution

_SESSION = re.compile(r"^(\S+) (\d{2}):(\d{2})-(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class Session:
    zone: ZoneInfo
    opens: time
    closes: time


def parse_session(text: str) -> Session | None:
    """`<IANA zone> HH:MM-HH:MM`, open before close, or None.

    Enforced by tests/test_statement_clock.py::test_a_malformed_session_refuses_to_start.
    """
    match = _SESSION.fullmatch(text.strip())
    if match is None:
        return None
    name, oh, om, ch, cm = match.groups()
    try:
        zone = ZoneInfo(name)
        opens, closes = time(int(oh), int(om)), time(int(ch), int(cm))
    except (ZoneInfoNotFoundError, ValueError):
        return None
    if opens >= closes:
        return None
    return Session(zone=zone, opens=opens, closes=closes)


def expiration_moment(session: Session, tolerance: timedelta) -> Callable[[date], datetime]:
    """When an OptionEAE expiration is stamped, for the fallback case in
    which Trades carries no `Ep` row for it: the session's close plus the
    tolerance, in UTC. The latest moment `option_fills_inside_session`
    accepts a fill on that date, so the expiration sorts after every one
    of them, and still on the same calendar day. Most expirations do not
    use it: IBKR's own `Ep` row is ingested instead. See
    `ad_journal.flex.parser._expiration_element`.
    """

    def at(day: date) -> datetime:
        closes = datetime.combine(day, session.closes, tzinfo=session.zone) + tolerance
        return closes.astimezone(UTC)

    return at


def _inside(moment: datetime, session: Session, tolerance: timedelta) -> bool:
    local = moment.astimezone(session.zone)
    if local.weekday() >= 5:
        return False
    day = local.date()
    opens = datetime.combine(day, session.opens, tzinfo=session.zone) - tolerance
    closes = datetime.combine(day, session.closes, tzinfo=session.zone) + tolerance
    return opens <= local <= closes


def option_fills_inside_session(
    executions: Iterable[ParsedExecution], session: Session, tolerance: timedelta
) -> bool:
    """Every option fill, as read, falls inside the session.

    Enforced by tests/test_statement_clock.py::test_a_zone_west_of_the_truth_puts_fills_after_the_close,
    tests/test_statement_clock.py::test_a_zone_east_of_the_truth_puts_fills_before_the_open
    and tests/test_statement_clock.py::test_a_cached_statement_in_the_wrong_zone_is_still_refused.
    """
    return all(
        _inside(execution.executed_at, session, tolerance)
        for execution in executions
        if execution.sec_type is SecurityType.OPT and not execution.is_expiration
    )
