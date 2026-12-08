"""Verify the clock a Flex statement is written in, before trusting it.

A Flex statement's timestamps are bare `YYYYMMDD;HHMMSS` readings. No
attribute anywhere in the document names a zone; the first real
statement this application fetched was checked for one and had none.
FLEX_STATEMENT_TIMEZONE says which zone to read them in. This module
checks that claim against the one reading whose true time we can bracket
with our own clock: `whenGenerated`.

The rule: read in the configured zone, `whenGenerated` must fall between
our SendRequest and the statement's arrival, each widened by
`CLOCK_SKEW_MAX`. A statement generated for our request was generated
after we asked for it and before we received it. Outside that bracket
the sync refuses and ingests nothing; the offset from our SendRequest is
recorded on the run either way.

Two corrections to an earlier version of this module, kept here because
the numbers they replace looked measured and were not:

  * It bounded `whenGenerated` against arrival with a 30-minute
    allowance for "generation lag, measured at about five minutes".
    That was never measured. The five minutes was the age of a cached
    statement, observed once, by a probe that ran five minutes after
    the sync that generated it. The 30-minute bound rested on nothing.
  * It called the case where a wrong zone hides behind an equal lag
    unlikely. It is not. IBKR serves cached statements: a probe sent
    SendRequest nine times over 105 minutes and got the
    same statement every time -- same reference code, same body, same
    `whenGenerated`, 166 minutes old at the last request, no 1019 on
    any of them. One reading of `whenGenerated` against a receive time
    cannot separate zone error from cache age, so a zone an hour west
    read against an hour-old copy looked correct.

What the bracket rests on now: one fresh statement, the only one
observed, whose `whenGenerated` fell eight seconds after our SendRequest
and three before arrival. If IBKR ever stamps a freshly generated
statement before the request that caused it, by more than the skew, this
refuses correct statements -- loudly, with the offset recorded, which is
the failure to prefer.

What it costs: a cached copy is refused, because it predates our
request. Refusing one loses nothing in steady state -- it is the
statement the previous sync already ingested, byte for byte -- but a
sync while IBKR is serving a cached copy reports a refusal, not success.

Why there is a second check: the bracket verifies the zone only as well
as it trusts `whenGenerated`. ad_journal.flex.session checks the zone
against when option fills can happen, which no statement age can move.
A wrong zone gets through only if both are wrong at once. The matcher's
own-clock rules in ad_journal.flex.ingest depend on neither.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ad_journal.db.enums import SyncErrorCode
from ad_journal.flex.parser import ParsedExecution, _flex_datetime, _parse_root

# How far our clock and the broker's may disagree, either way. The only
# allowance in the bracket: it has no lag term, because a statement
# generated for our request has no lag before our request to allow for.
CLOCK_SKEW_MAX = timedelta(minutes=2)


@dataclass(frozen=True)
class StatementClock:
    ok: bool
    # whenGenerated minus our SendRequest. Negative beyond the skew is a
    # cached copy or a zone too far east; positive beyond the arrival is
    # a zone too far west. None when there is no readable whenGenerated,
    # which is itself a refusal.
    offset_seconds: int | None
    generated_at: datetime | None
    # Generated before our request, beyond the skew: a cached copy, or a
    # zone too far east. None when there is no readable whenGenerated.
    predates_request: bool | None = None


def verify_statement_clock(
    xml: str, zone: ZoneInfo, requested_at: datetime, received_at: datetime
) -> StatementClock:
    """Every FlexStatement's `whenGenerated` lies in our request's bracket.

    Enforced by tests/test_statement_clock.py::test_the_right_zone_passes_and_records_the_offset,
    tests/test_statement_clock.py::test_a_cached_copy_is_refused,
    tests/test_statement_clock.py::test_a_zone_west_of_the_truth_is_refused,
    tests/test_statement_clock.py::test_a_zone_east_of_the_truth_is_refused,
    tests/test_statement_clock.py::test_the_bracket_is_exactly_the_request_and_arrival_plus_skew
    and tests/test_statement_clock.py::test_a_statement_without_when_generated_is_refused.
    """
    root = _parse_root(xml)
    statements = root.findall(".//FlexStatement") if root is not None else []
    if not statements:
        return StatementClock(ok=False, offset_seconds=None, generated_at=None)

    generated: list[datetime] = []
    for statement in statements:
        moment = _flex_datetime(statement.get("whenGenerated"), zone)
        if moment is None:
            return StatementClock(ok=False, offset_seconds=None, generated_at=None)
        generated.append(moment)

    earliest = requested_at - CLOCK_SKEW_MAX
    latest = received_at + CLOCK_SKEW_MAX
    # The one furthest from the request is the one worth recording.
    worst = max((moment - requested_at for moment in generated), key=abs)
    return StatementClock(
        ok=all(earliest <= moment <= latest for moment in generated),
        offset_seconds=round(worst.total_seconds()),
        generated_at=max(generated),
        predates_request=min(generated) < earliest,
    )


def no_fill_postdates_the_statement(
    executions: Iterable[ParsedExecution], generated_at: datetime
) -> bool:
    """A fill cannot have happened after the statement listing it.

    Both sides are read in the same zone, so this holds or fails
    whichever zone is configured: it catches a statement that
    contradicts itself, not a wrong setting.

    Enforced by tests/test_statement_clock.py::test_a_fill_after_the_statement_was_generated_is_refused.
    """
    return all(execution.executed_at <= generated_at for execution in executions)


@dataclass(frozen=True)
class EarlierRequest:
    """A SendRequest an earlier sync run of ours made, whose time falls
    before a statement's `whenGenerated`: a request it may answer."""

    run_id: int
    requested_at: datetime
    # The earlier run never received a statement for its request: it
    # timed out, was rate-limited, or found IBKR busy. Only such a run's
    # statement can be recovered; see `recover_from_earlier`.
    unanswered: bool = False


# How long after an earlier run's request a later run may accept the
# statement IBKR generated for it.
#
# The case: a run asks, gives up waiting (or is rate-limited), and the
# process restarts, so the in-memory resume in ad_journal.flex.client is
# gone. The next run sends a new request and IBKR answers with the
# statement the first one started -- dated before the new request, so
# the bracket refuses it as cached, and the day is lost. But the bracket
# needs only two bounds from our own clock, and the earlier run's request
# time is persisted: a statement generated after it and received now is
# bracketed by [earlier request - skew, arrival + skew] just as well,
# whoever's request triggered the generation. No reference code is
# needed, so none is stored.
#
# What it costs: the bracket is as wide as the gap between the earlier
# request and this arrival, and a zone error inside that width cannot be
# seen by the clock. Why 45 minutes and not 60: a zone one hour west of
# the truth -- the dangerous direction, reading every fill late -- makes
# a statement truly generated just after the earlier request read about
# 60 minutes later. To pass, that reading must fall before arrival plus
# the 2-minute skew, so arrival must be at least 58 minutes after the
# earlier request. At 45 that cannot happen: the clock alone still
# rejects every whole-hour error. Smaller errors are what the session
# check in ad_journal.flex.session is for, and it is independent of the
# bracket and of statement age entirely.
#
# Enforced by tests/test_recovery.py::test_a_whole_hour_zone_error_cannot_hide_inside_the_window.
RECOVERY_WINDOW = timedelta(minutes=45)


def recover_from_earlier(
    xml: str,
    zone: ZoneInfo,
    earlier: EarlierRequest | None,
    received_at: datetime,
) -> StatementClock | None:
    """The bracket measured from an earlier, unanswered request of ours,
    if the statement fits it; None if it may not be recovered.

    Enforced by tests/test_recovery.py::test_a_statement_an_earlier_run_never_received_is_recovered_after_a_restart,
    tests/test_recovery.py::test_recovery_ends_at_the_window
    and tests/test_recovery.py::test_a_statement_an_earlier_run_already_received_is_not_recovered.
    """
    if earlier is None or not earlier.unanswered:
        return None
    if received_at - earlier.requested_at > RECOVERY_WINDOW:
        return None
    clock = verify_statement_clock(xml, zone, earlier.requested_at, received_at)
    return clock if clock.ok else None


def refusal_code(
    clock: StatementClock,
    not_ready_polls: int | None,
    earlier: EarlierRequest | None = None,
) -> SyncErrorCode:
    """Which refusal a statement that failed the bracket gets.

    A statement dated before our request has three possible causes, and
    they are told apart rather than guessed at:

      * served at once, with no 1019: a cached copy -- every one observed
        did that, and every fresh statement observed answered 1019 first;
      * made to wait for, and generated after a request an earlier run
        of ours recorded: that run's statement, finished after it gave
        up. This used to be reported as a zone set too far east;
      * made to wait for, with no request of ours it could answer: not
        known. Something outside this application asked for it, or the
        zone is set east. Nothing here can tell which, so nothing says.

    Enforced by tests/test_statement_clock.py::test_a_cached_copy_is_named_as_one,
    tests/test_statement_clock.py::test_a_late_statement_from_an_earlier_run_is_named_as_that_runs
    and tests/test_statement_clock.py::test_a_fresh_statement_dated_before_the_request_is_not_called_cached.
    """
    if clock.predates_request and not not_ready_polls:
        return SyncErrorCode.STATEMENT_CACHED
    if clock.predates_request and earlier is not None:
        return SyncErrorCode.STATEMENT_FROM_EARLIER_REQUEST
    return SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED


def explain_refusal(
    code: SyncErrorCode,
    offset_seconds: int | None,
    not_ready_polls: int | None,
    earlier: EarlierRequest | None = None,
    missing_sections: list[str] | None = None,
    opened_by_expiration: int | None = None,
    fields_missing: list[str] | None = None,
    unreadable: int | None = None,
) -> str | None:
    """What an operator should read, for the refusals this module and
    ad_journal.flex.session produce. Built from our own wording and our
    own integers; nothing from the broker reaches it.

    Enforced by tests/test_statement_clock.py::test_a_cached_copy_is_named_as_one.
    """
    minutes = None if offset_seconds is None else round(abs(offset_seconds) / 60)
    whose = (
        ""
        if earlier is None
        else f" It was generated after sync run {earlier.run_id}'s request at "
        f"{earlier.requested_at:%H:%M} UTC."
    )
    if code is SyncErrorCode.STATEMENT_FROM_EARLIER_REQUEST:
        return (
            f"The statement was generated {minutes} minutes before this request.{whose} "
            "That run gave up waiting before IBKR finished, and this is its "
            "statement, finished late: IBKR made this run wait for it too. It was "
            "not recovered: that run either received a statement of its own, or "
            "its request is more than 45 minutes old, past which a statement "
            "dated between the two requests is not accepted. Nothing was "
            "ingested."
        )
    if code is SyncErrorCode.STATEMENT_CACHED:
        return (
            f"The statement was generated {minutes} minutes before this request.{whose} "
            "IBKR serves one fresh statement per query per day, to the first "
            "request after it rebuilds overnight, and a cached copy to every "
            "request after that. This is a cached copy: today's fresh statement "
            "has already been used. Nothing was ingested. Retry after IBKR's "
            "overnight rebuild, and let nothing else request the query first."
        )
    if code is SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED:
        if offset_seconds is None:
            return (
                "The statement carries no readable whenGenerated, so the zone "
                "its timestamps are in cannot be checked. Nothing was ingested."
            )
        if offset_seconds > 0:
            return (
                f"The statement reads as generated {minutes} minutes after this "
                "request was sent, which no correct zone allows. "
                "FLEX_STATEMENT_TIMEZONE is set west of the zone the statement "
                "is written in. Nothing was ingested."
            )
        return (
            f"The statement reads as generated {minutes} minutes before this "
            f"request, yet IBKR answered not-ready {not_ready_polls or 0} times "
            "first, which no cached copy observed has done, and no earlier "
            "request this application recorded could have produced it. The cause "
            "is not known: either something outside this application requested "
            "it, or FLEX_STATEMENT_TIMEZONE is set east of the zone the statement "
            "is written in. Nothing was ingested."
        )
    if code is SyncErrorCode.STATEMENT_SECTIONS_MISSING:
        from ad_journal.flex.parser import REQUIRED_SECTIONS

        missing = missing_sections or list(REQUIRED_SECTIONS)
        named = "; ".join(f"{REQUIRED_SECTIONS[tag]} ({tag})" for tag in missing)
        return (
            f"The statement has no {named} section. The Flex query is configured "
            "differently from what this application reads: in Client Portal, edit "
            "the Activity Flex Query to include it (Trades at execution level). "
            "Nothing was ingested -- a statement without it would have synced "
            "as an empty journal."
        )
    if code is SyncErrorCode.EXPIRATION_OPENS_POSITION:
        return (
            f"Ingesting this statement would have left {opened_by_expiration} "
            "trade(s) opened by an option expiration. An expiration can only "
            "close a position, so the statement reports something this "
            "application does not read correctly -- an expiration listed twice, "
            "or a fill it never saw. Nothing was ingested. The statement is kept "
            "at FLEX_STATEMENT_ARCHIVE; replay it with "
            "`python -m ad_journal.tools.replay_statement` after a fix."
        )
    if code is SyncErrorCode.STATEMENT_FIELDS_MISSING:
        named = "; ".join(fields_missing or [])
        return (
            f"The statement's rows lack fields this application needs: {named}. "
            "In Client Portal, add them to the Activity Flex Query -- the labels "
            "are Client Portal's as best known, the names in brackets are exactly "
            "what the statement carries. Nothing was ingested: these rows would "
            "all have been skipped, and the journal left empty."
        )
    if code is SyncErrorCode.STATEMENT_UNREADABLE:
        return (
            f"The statement has rows and not one could be read ({unreadable} "
            "skipped as unreadable). The query is configured in a way this "
            "application does not read and the field check does not name. "
            "Nothing was ingested."
        )
    if code is SyncErrorCode.RATE_LIMITED:
        return (
            "IBKR refused the request as too many from this token (1018). This "
            "is a rate limit -- IBKR allows one request a second and ten a "
            "minute -- not a problem with the token. A request IBKR had already "
            "accepted stays parked; retry in a few minutes."
        )
    if code is SyncErrorCode.REFERENCE_INVALID:
        return (
            "IBKR no longer recognises the reference code for the request being "
            "collected (1017). The next sync sends a new request."
        )
    if code is SyncErrorCode.BROKER_BUSY:
        return (
            "IBKR asked for the request to be tried again shortly (statement not "
            "generated, incomplete, data not ready, heavy load, or not "
            "retrievable). A request IBKR had already accepted stays parked; "
            "retry in a few minutes."
        )
    if code is SyncErrorCode.QUERY_REJECTED:
        return (
            "IBKR did not accept the query or the request (statement not "
            "available, legacy query, query invalid, or request invalid). Check "
            "the Activity Flex Query in Client Portal and IBKR_FLEX_QUERY_ID."
        )
    if code is SyncErrorCode.AUTH_REJECTED:
        return (
            "IBKR rejected the token, its IP restriction, or the account "
            "(token expired or invalid, IP restriction, account invalid or "
            "inactive). Check IBKR_FLEX_TOKEN and the token's settings in "
            "Client Portal."
        )
    if code is SyncErrorCode.CLOSING_FILL_OPENS_POSITION:
        return (
            f"Ingesting this statement would have left {opened_by_expiration} "
            "trade(s) opened by a fill IBKR marks closing. A closing fill with "
            "nothing open is recorded as a close of a position opened before "
            "the statement window, so this means the rebuild has changed. "
            "Nothing was ingested."
        )
    if code is SyncErrorCode.TIMEOUT:
        return (
            "IBKR had not finished generating the statement when "
            "FLEX_BACKOFF_MAX_SECONDS ran out. A fresh statement has taken "
            "almost four minutes. This request has likely started today's "
            "generation, so the next request may get it as a cached copy."
        )
    if code is SyncErrorCode.FILL_OUTSIDE_SESSION:
        return (
            "An option fill, read in FLEX_STATEMENT_TIMEZONE, falls outside "
            "FLEX_OPTION_SESSION. Either the zone is wrong or this account "
            "trades outside that session. Nothing was ingested."
        )
    return None
