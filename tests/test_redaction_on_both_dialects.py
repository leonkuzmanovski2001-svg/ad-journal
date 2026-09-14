"""The redaction filter, on both dialects.

This was a section of `tests/test_hardening.py`, excused from the
dialect parametrisation by an entry saying the dialect does not matter
in that module. It does. The section builds a real engine, provokes a
real integrity error and asserts on what a handler writes -- which is
a redaction test, and it ran on SQLite only.

That is the shape of the leak round five was about: the tests were
real, the code path was the right one, and the dialect was the wrong
one. Rewriting the reason to be accurate would have left the test
single-dialect, so the section moved here instead.

What the two dialects do differently is the whole reason this matters.
SQLite says `UNIQUE constraint failed: intents.id` and carries no
value. PostgreSQL puts the row in the driver's own message. A filter
that passes on one says nothing about the other.
"""

from __future__ import annotations

import asyncio
import io
import logging

import pytest
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine

from ad_journal.errors import RedactSQL, handle_unexpected_error, redact_sql_from
from dialects import every_dialect_async  # noqa: F401

# ══════════════════════════════════════════════════════════════════════
#  ...and specifically on the path the redaction was written for
#
#  The two tests above build a LogRecord with `exc_info=None`, which is
#  the branch that already worked. An audit pointed out that the branch
#  that mattered -- an unhandled SQLAlchemy error, where the statement
#  and the bound parameters live in the traceback rather than in the
#  message -- was tested by nothing, and did not work: at filter time
#  `exc_text` is empty, the substitution ran over an empty string, and
#  the formatter then rebuilt the traceback from `exc_info` in full.
#
#  So these assert on what a handler actually writes.
# ══════════════════════════════════════════════════════════════════════

PRIVATE_THESIS = "reclaim the failed breakdown, size down into the number"


def _real_database_error(url: str) -> Exception:
    """A genuine SQLAlchemy error, not a hand-written imitation of one.

    The imitation is what made the first version of this look covered.
    Whether the statement and the parameters are present, and in what
    shape, is SQLAlchemy's decision, so the test has to make SQLAlchemy
    take it.
    """
    # The async driver, because this application ships no synchronous
    # PostgreSQL one. A sync URL reaches for psycopg2 and finds nothing,
    # and testing a driver the application does not use would be the
    # same mistake this move is correcting.
    async def provoke() -> Exception:
        engine = create_async_engine(url, future=True, hide_parameters=False)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text("DROP TABLE IF EXISTS intents")
                )
                await connection.execute(
                    sqlalchemy.text(
                        "CREATE TABLE intents (id INTEGER PRIMARY KEY, "
                        "thesis VARCHAR(200))"
                    )
                )
            try:
                async with engine.begin() as connection:
                    for _ in range(2):
                        await connection.execute(
                            sqlalchemy.text(
                                "INSERT INTO intents (id, thesis) "
                                "VALUES (:id, :thesis)"
                            ),
                            {"id": 1, "thesis": PRIVATE_THESIS},
                        )
            except sqlalchemy.exc.SQLAlchemyError as error:
                return error
        finally:
            await engine.dispose()
        raise AssertionError("the duplicate insert did not fail")

    return asyncio.run(provoke())


def _captured(logger_name: str):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    handler.addFilter(RedactSQL())
    logger = logging.getLogger(logger_name)
    logger.addHandler(handler)
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    return logger, handler, stream


def test_the_error_used_by_these_tests_really_carries_the_parameters(every_dialect_async) -> None:
    """The negative control for the fixture itself.

    If SQLAlchemy ever stops appending the statement and the bound
    values, every test below would pass by having nothing to redact.
    """
    text = str(_real_database_error(every_dialect_async))
    assert "[SQL:" in text
    assert "[parameters:" in text
    assert PRIVATE_THESIS in text


def test_a_real_database_error_is_redacted_in_handler_output(every_dialect_async) -> None:
    error = _real_database_error(every_dialect_async)
    logger, handler, stream = _captured("ad_journal.test.exc_text")
    try:
        logger.error(
            "unhandled error serving %s %s", "POST", "/api/intents", exc_info=error
        )
    finally:
        logger.removeHandler(handler)

    written = stream.getvalue()
    assert written, "nothing was written; this test would pass on an empty string"
    assert PRIVATE_THESIS not in written
    assert "INSERT INTO" not in written
    # The traceback still has to be useful to an operator.
    assert "Traceback" in written
    assert "IntegrityError" in written


def test_the_unhandled_error_handler_redacts_what_it_logs(every_dialect_async) -> None:
    """The production path, not an imitation of it.

    `handle_unexpected_error` is what a database failure inside a route
    reaches, and it logs with `exc_info`.
    """
    import asyncio

    from starlette.requests import Request

    error = _real_database_error(every_dialect_async)
    logger, handler, stream = _captured("ad_journal")
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/intents",
            "headers": [],
            "query_string": b"",
            "scheme": "https",
            "server": ("testserver", 443),
            "root_path": "",
            "client": None,
        }
    )
    try:
        response = asyncio.run(handle_unexpected_error(request, error))
    finally:
        logger.removeHandler(handler)

    written = stream.getvalue()
    assert written, "the handler logged nothing"
    assert PRIVATE_THESIS not in written
    assert "[parameters:" not in written
    # And nothing reached the client either.
    assert PRIVATE_THESIS.encode() not in response.body
    assert response.status_code == 500


def test_an_ordinary_traceback_is_not_blanked() -> None:
    """The negative control: redaction is not eating every traceback."""
    logger, handler, stream = _captured("ad_journal.test.ordinary")
    try:
        raise ValueError("a plain failure with no statement in it")
    except ValueError:
        logger.exception("something went wrong")
    finally:
        logger.removeHandler(handler)

    written = stream.getvalue()
    assert "a plain failure with no statement in it" in written
    assert "Traceback" in written
    assert "redacted" not in written


def test_exc_text_is_not_reset_to_none(every_dialect_async) -> None:
    """The specific line that made the redaction a no-op.

    Assigning `substitution(...) or None` handed the formatter
    permission to rebuild the traceback from `exc_info`, undoing the
    substitution that had just run.
    """
    error = _real_database_error(every_dialect_async)
    record = logging.LogRecord(
        name="ad_journal", level=logging.ERROR, pathname=__file__, lineno=1,
        msg="unhandled", args=(), exc_info=(type(error), error, error.__traceback__),
    )
    assert record.exc_text is None
    RedactSQL().filter(record)
    assert record.exc_text, "the filter left the traceback for the formatter to rebuild"
    assert PRIVATE_THESIS not in record.exc_text


def test_a_statement_passed_as_a_log_argument_is_redacted(every_dialect_async) -> None:
    """A statement can arrive in `args` rather than in `msg`."""
    error = _real_database_error(every_dialect_async)
    logger, handler, stream = _captured("ad_journal.test.args")
    try:
        logger.error("sync failed: %s", error)
    finally:
        logger.removeHandler(handler)

    written = stream.getvalue()
    assert written
    assert PRIVATE_THESIS not in written
