"""Branches the whole suite never reached.

A line trace of every test in this suite over `backend/ad_journal`
found 278 lines that never execute. Three of them were functions with
no caller anywhere in the repository -- `session_scope`, `ping` and
`needs_rehash` -- and those are gone; a function nobody calls is not
untested code.

The rest split two ways. Most are application surface with no tests at
all, which is a larger finding and is recorded as one. What is here is
the smaller and sharper set: defensive branches on paths that matter,
each reachable, each never taken by anything. A guard nothing has ever
tripped is a guard nobody has watched work.
"""

from __future__ import annotations

import pytest

from ad_journal.db import sanitise
from ad_journal.errors import _redact_args
from ad_journal.security.ratelimit import FixedWindowLimiter


# ══════════════════════════════════════════════════════════════════════
#  The driver-error listener
# ══════════════════════════════════════════════════════════════════════


def test_a_sqlstate_that_is_not_one_is_discarded() -> None:
    """`describe` keeps a five-character code and nothing else.

    A driver is free to put anything on that attribute. If whatever is
    there were passed through, the field advertised as carrying only a
    code would carry whatever the driver put in it.
    """
    class Odd(Exception):
        sqlstate = "duplicate key value violates unique constraint (name)=(secret)"

    sqlstate, _ = sanitise.describe(Odd())
    assert sqlstate is None, (
        f"a non-code was kept as a SQLSTATE: {sqlstate!r}"
    )


def test_a_real_sqlstate_is_kept() -> None:
    """The control, so the test above is not passing on everything."""
    class Normal(Exception):
        sqlstate = "23505"

    assert sanitise.describe(Normal()) == ("23505", None)


def test_a_context_with_no_original_exception_is_left_alone() -> None:
    """SQLAlchemy calls `handle_error` for failures with no driver error.

    Returning a replacement there would substitute a database error for
    something that was not one.
    """
    class Context:
        original_exception = None

    assert sanitise._replace(Context()) is None


def test_an_unsanitised_integrity_error_is_still_recognised() -> None:
    """The fallback for an engine with no listener on it.

    Every engine this application builds has one, so this branch is
    dead in the application and live for anything else -- a script, an
    embedder, a session made by hand.
    """
    # A stand-in with the shape the fallback looks for. Constructed
    # rather than provoked, because provoking it needs an engine
    # deliberately built without the defence.
    from sqlalchemy.exc import DBAPIError

    class FakeIntegrityError(DBAPIError):
        def __init__(self) -> None:
            pass

    assert sanitise.is_integrity_error(FakeIntegrityError()) is True


def test_an_unrelated_dbapi_error_is_not_recognised() -> None:
    from sqlalchemy.exc import DBAPIError

    class OperationalError(DBAPIError):
        def __init__(self) -> None:
            pass

    assert sanitise.is_integrity_error(OperationalError()) is False
    assert sanitise.is_integrity_error(ValueError("nothing to do with it")) is False


# ══════════════════════════════════════════════════════════════════════
#  The redaction filter's argument handling
# ══════════════════════════════════════════════════════════════════════


def test_args_that_are_neither_a_tuple_nor_a_mapping_pass_through() -> None:
    """`record.args` can be a bare object.

    `logger.info("%s", something)` with a single non-tuple argument
    reaches the filter as that object. Returning it unchanged is
    correct; the branch had never run.
    """
    sentinel = object()
    assert _redact_args(sentinel) is sentinel
    assert _redact_args(None) is None
    assert _redact_args(42) == 42


def test_a_bare_string_argument_is_still_cleaned_when_it_carries_a_statement() -> None:
    """The control: the pass-through is not swallowing the real case."""
    carrying = ("[SQL: INSERT INTO t VALUES (?)] [parameters: ('a thesis',)]",)
    cleaned = _redact_args(carrying)
    assert "a thesis" not in cleaned[0]


# ══════════════════════════════════════════════════════════════════════
#  The rate limiter
# ══════════════════════════════════════════════════════════════════════


def test_retry_after_is_zero_when_nothing_has_been_recorded() -> None:
    """Asking a limiter that has seen nothing.

    A non-zero answer here would tell a caller to wait for a window
    that is not running.
    """
    window = FixedWindowLimiter(max_attempts=5, window_seconds=300)
    assert window.retry_after("nobody") == 0


def test_retry_after_is_positive_once_something_has_been() -> None:
    """The control."""
    window = FixedWindowLimiter(max_attempts=5, window_seconds=300)
    window.record("somebody")
    assert window.retry_after("somebody") > 0


# ══════════════════════════════════════════════════════════════════════
#  The constraint pattern's contract
# ══════════════════════════════════════════════════════════════════════
#
# `describe` says it reads the message "through a pattern that can
# match a constraint name and cannot match a value". That is a claim
# about what the pattern cannot do, and it had no test: loosening it to
# capture whatever follows the word `constraint` survived a full
# mutation run.
#
# No driver this application uses puts a value on that line today --
# PostgreSQL puts the row in a `DETAIL:` line underneath, which was
# checked against a real server. The claim is about the pattern, not
# about today's drivers, so it is tested against messages built here.


@pytest.mark.parametrize(
    "message",
    [
        'new row violates check constraint "ck_conviction" for row (1, CANARY, 3)',
        'violates unique constraint "uq_name": Key (name)=(CANARY) exists',
        'could not create unique index "uq_name" over value CANARY',
        'constraint CANARY',
        'index (name)=(CANARY)',
    ],
)
def test_nothing_is_read_out_of_a_driver_message(message: str) -> None:
    """The new guarantee, which is stronger than the old one.

    This used to assert that the scraping pattern was tight enough to
    capture an identifier and not a value. Nothing is scraped now: a
    constraint name arrives from the driver's own structured attribute,
    and a name read from SQLite's message is kept only when this
    schema declares it. So the assertion is no longer "the pattern is
    tight enough" but "there is no pattern in this path at all".
    """
    class Driver(Exception):
        def __str__(self) -> str:
            return message

    _, constraint = sanitise.describe(Driver())
    assert constraint is None, (
        f"a name was taken out of {message!r}: {constraint!r}. Message text "
        f"is written by whoever typed the value and must not reach the "
        f"field advertised as safe."
    )


# `test_the_constraint_pattern_still_finds_a_real_name` stood here.
# It asserted that a constraint name IS read out of a driver's
# message text -- which was true, and is now deliberately false:
# nothing is read out of message text at all. What replaced it is
# `test_the_constraint_name_comes_from_the_driver_attribute` in
# tests/test_whitelist_only.py, which asserts the name arrives from
# the structured attribute, and `test_a_name_in_message_text_is_not_read`
# beside it, which asserts the old path is gone.
#
# A test proving a pattern works has no value once the pattern
# stopped being the guarantee.


def test_the_whole_sanitised_message_carries_no_value() -> None:
    """End of the chain: what an operator and a log actually see."""
    class Driver(Exception):
        sqlstate = "23514"

        def __str__(self) -> str:
            return (
                'new row violates check constraint "ck_conviction" '
                'for row (1, CANARY, 3)'
            )

    rendered = str(sanitise.SanitisedDatabaseError(*sanitise.describe(Driver())))
    assert "CANARY" not in rendered, rendered
    # The SQLSTATE survives, so this does not pass by producing nothing.
    assert "23514" in rendered
