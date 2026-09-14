"""Error responses that carry codes, not strings.

Two rules hold everywhere in this application:

1. An exception string never reaches an API response. Callers get a
   stable machine-readable code and a fixed human sentence chosen by us.
   Exception text is written by libraries, and library exception text
   has a habit of containing the argument that caused it -- a URL with a
   token in it, a connection string with a password in it, a row that
   should not leave the database.

2. An exception string never reaches the database either. Persisted
   failure records store a status code and a short slug from a closed
   set. See the sync run model.
"""

from __future__ import annotations

import logging
import re
import traceback
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

log = logging.getLogger("ad_journal")

# SQLAlchemy appends the failing statement and its bound parameters to
# every database exception. Those parameters are row contents -- a
# thesis, a symbol, a price -- and a traceback is the one place they
# would otherwise be written to disk in plain text.
#
# The traceback itself is kept: an operator needs it, and it is the
# difference between a debuggable failure and a shrug. Only the
# statement and the values are removed.
# Anchored to the start of a line, and to the end of the text or the
# start of the next marker -- never to the first `]` it meets.
#
# The previous pattern was `\[parameters:.*?\]`, non-greedy. A value
# containing a `]` closed the match early and everything after it went
# to the log in full. That is ordinary user data: a playbook called
# `Breakout [tight]` was enough. SQLAlchemy also pretty-prints long
# statements across several lines, which the old pattern could not
# span.
#
# Enforced by tests/test_log_redaction.py::test_a_bracket_in_a_value_does_not_reach_the_log
# and tests/test_log_redaction.py::test_every_hostile_shape_is_redacted.
_SQL_NOISE = re.compile(
    r"^\[SQL:.*?(?=^\[parameters:|\Z)|^\[parameters:.*?\]\s*$",
    re.M | re.S,
)
_REDACTED = "[SQL and parameters redacted]"

# PostgreSQL's driver puts the row in continuation lines of its own:
#
#     DETAIL:  Key (name)=(<the value>) already exists.
#     DETAIL:  Failing row contains (<every column>).
#     CONTEXT: ...
#
# The primary line names the constraint and is worth keeping; these
# carry values and are not. Line-anchored, so a value containing the
# word DETAIL cannot extend or truncate the match.
#
# Depth rather than the defence: `ad_journal.db.sanitise` replaces the
# exception at the source, so on an engine this application built there
# is nothing here to remove. This covers an engine it did not build --
# Alembic's, a script's, a future one.
#
# Enforced by tests/test_driver_redaction.py::test_driver_detail_lines_are_removed.
# Not `.*$`: a value can contain a newline, and then the rest of it is
# on the next line. `Breakout [tight]` broke the parameters rule the
# same way -- a pattern that stops at the first plausible boundary
# stops inside the value. This runs to the next thing that is
# recognisably not part of the detail: another driver line, the
# statement block, or a traceback.
_DRIVER_STOP = (
    r"(?:DETAIL|HINT|CONTEXT|STATEMENT|LOCATION):"
    r"|\[SQL:|\(Background on this error"
    r"|Traceback \(most recent|\s+File \"|The above exception|During handling"
)
_DRIVER_DETAIL = re.compile(
    r"^(?:DETAIL|HINT|CONTEXT|STATEMENT|LOCATION):.*?(?=^(?:" + _DRIVER_STOP + r")|\Z)",
    re.M | re.S,
)
_DRIVER_REDACTED = "[driver detail redacted]"


# Used to render a traceback ourselves. A filter runs before any
# handler's formatter, so at filter time `record.exc_text` is normally
# empty and there is nothing to substitute over; the formatter then
# builds the traceback from `exc_info` afterwards, unredacted. The first
# version of this filter did exactly that and additionally reset
# `exc_text` back to None, so the one path the redaction was written for
# -- an unhandled database error -- wrote the statement and its bound
# parameters to disk in full. Rendering it here is what puts the
# redacted text where the formatter will find it.
#
# Enforced by tests/test_redaction_on_both_dialects.py::test_a_real_database_error_is_redacted_in_handler_output.
_TRACEBACK = logging.Formatter()


class RedactSQL(logging.Filter):
    """Strip statements and bound parameters from anything logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Never raises.

        A filter that raises propagates out of the `logger.error(...)`
        call that invoked it -- so the caller fails, and whatever
        catches that failure logs it somewhere this filter did not
        reach. The record it was supposed to clean is not cleaned; it
        is merely emitted by a different route.

        This is the same shape as every other callback this application
        registers: an exception inside one hands control back to
        something that does less. On failure this blanks the record
        rather than passing it on, because a log line that says "a
        record could not be redacted" is strictly better than one that
        might contain a row.

        Enforced by tests/test_callbacks_never_decline.py.
        """
        try:
            return self._redact(record)
        except Exception:  # noqa: BLE001 -- see above; this may not propagate
            record.msg = "[a log record could not be redacted and was dropped]"
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
            return True

    def _redact(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "[SQL:" in record.msg:
            record.msg = redact_sql_from(record.msg)

        # `log.error("failed: %s", exc)` puts the whole exception string
        # -- statement and parameters included -- in the arguments
        # rather than the message.
        if record.args:
            record.args = _redact_args(record.args)

        if record.exc_info:
            text = record.exc_text or _TRACEBACK.formatException(record.exc_info)
            # No `or None`: an empty result here would hand the
            # formatter permission to regenerate the traceback from
            # `exc_info` and undo the whole substitution.
            record.exc_text = redact_sql_from(text)

        if record.stack_info:
            record.stack_info = redact_sql_from(record.stack_info)

        return True


def _redact_args(args: Any) -> Any:
    def clean(value: Any) -> Any:
        if isinstance(value, str) and "[SQL:" in value:
            return redact_sql_from(value)
        if isinstance(value, BaseException) and "[SQL:" in str(value):
            # Only when it actually carries a statement, so `%r` on an
            # ordinary exception argument still renders as it did.
            return redact_sql_from(str(value))
        return value

    if isinstance(args, tuple):
        return tuple(clean(value) for value in args)
    if isinstance(args, dict):
        return {key: clean(value) for key, value in args.items()}
    return args


def redact_sql_from(text: str) -> str:
    """Every substitution, in one place.

    The filter below calls this rather than applying a pattern of its
    own. It did apply its own, and adding the driver rule here alone
    left the filter running the older one: the test that exercised this
    function passed and the test that exercised the filter did not,
    which is the only reason it was noticed.
    """
    return _DRIVER_DETAIL.sub(_DRIVER_REDACTED, _SQL_NOISE.sub(_REDACTED, text))


# Loggers whose records carry database errors on the deployed path.
# Named explicitly so they exist and carry the filter even when the
# server configures its own logging after this runs.
REDACTED_LOGGERS = (
    "",  # root
    "ad_journal",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "gunicorn",
    "gunicorn.error",
    "sqlalchemy",
    "sqlalchemy.engine",
    "asyncio",
)


def install_excepthooks() -> None:
    """Redact what the interpreter prints for an unhandled exception.

    `SanitisedDatabaseError` refuses a cause with a property, and that
    property is a Python-attribute illusion. `raise X from Y` calls
    `PyException_SetCause`, which writes the C struct field directly
    without going through any descriptor, and the interpreter's own
    printer reads it back with `PyException_GetCause`. So:

      * `traceback.format_exception` -- which asks for `__cause__` as an
        attribute -- sees nothing, and
      * `sys.__excepthook__` prints the driver's message in full.

    Every test of that defence asserted on `traceback.format_exception`,
    so the suite was structurally incapable of seeing it. Measured:
    the same exception, the same moment, one renderer clean and the
    other carrying `DETAIL:  Key (n)=(<the value>)`.

    No reachable path in the shipped artefact renders that way -- the
    application catches its own exceptions and logs through the filter
    -- but a guarantee that holds only because nothing happens to take
    the other branch is not a guarantee. This closes the branch.

    What closes it is narrower than it looks, and was measured rather
    than assumed: rendering through `traceback.format_exception`. That
    is the renderer which asks for `__cause__` as an attribute, so the
    property answers None and the cause is never emitted. Replacing the
    printer is the whole of the fix.

    The redaction applied afterwards is depth, not the guarantee --
    verified by making it a no-op and watching the migration tests
    still pass. It is kept for what the driver puts in a *primary*
    message on an engine nothing installed a listener on.

    Both hooks, because a failure on a worker thread goes to
    `threading.excepthook`, which is a separate C builtin.

    The previous hooks are deliberately NOT chained to. Handing the
    original exception on to `sys.__excepthook__` is exactly the leak;
    a crash reporter installed before this would print what this exists
    to remove.

    Enforced by tests/test_excepthooks.py, which asserts against the
    output of `sys.__excepthook__` rather than
    `traceback.format_exception` -- that distinction is the whole test.
    """
    import sys
    import threading

    def _render(kind, value, tb) -> str:
        return redact_sql_from("".join(traceback.format_exception(kind, value, tb)))

    # Neither hook may raise.
    #
    # When `sys.excepthook` raises, the interpreter prints "Error in
    # sys.excepthook:", then the hook's failure, then **the original
    # exception** -- which is the one carrying the row. Measured: the
    # value is in the output. So a hook that fails is worse than no
    # hook at all, because it looks installed.
    def _safely(render) -> str:
        try:
            return render()
        except Exception:  # noqa: BLE001 -- see above
            return "[an unhandled error could not be rendered safely]\n"

    def _hook(kind, value, tb) -> None:
        sys.stderr.write(_safely(lambda: _render(kind, value, tb)))

    def _thread_hook(args) -> None:
        sys.stderr.write(
            _safely(
                lambda: _render(args.exc_type, args.exc_value, args.exc_traceback)
            )
        )

    sys.excepthook = _hook
    threading.excepthook = _thread_hook


def install_redaction() -> int:
    """Attach the filter everywhere a record carrying a statement can go.

    Raises on any gap. Returns how many attachment points it covered --
    the total, not the number newly added, because counting only what
    this call added reports zero on the second call in a process and
    says nothing about whether anything is covered.

    No caller treats that number as a floor, and none should: a floor
    of two against sixteen attachment points was a guard that could not
    fire in front of one that already had. The refusal below is the
    guarantee; the number is for a human reading a startup line.

    Enforced by tests/test_log_redaction.py::test_install_refuses_over_a_handler_it_genuinely_cannot_cover.

    The first version of this attached the filter to
    `logging.getLogger().handlers` and nothing else. Uvicorn puts its
    handler on the `uvicorn` logger with `propagate: false`, and
    Starlette's `ServerErrorMiddleware` re-raises after our exception
    handler has answered -- so every unhandled error was logged twice:
    once by us, redacted, and once by uvicorn, in full. That is the
    README's command and the Dockerfile's CMD, which makes it the
    default deployment path, and the parameters of a failing statement
    are a thesis, a symbol and a price.

    Attached to the loggers as well as to their handlers. A filter on a
    logger runs when the record is created, before it propagates
    anywhere, so a handler installed later -- by a server that
    configures logging after this module does -- receives a record that
    has already been cleaned. `logging.config.dictConfig` replaces a
    logger's handlers and leaves its filters alone, which is what makes
    that hold.

    Enforced by tests/test_log_redaction.py, which asserts against the
    handlers uvicorn's own configuration installs, never against a
    handler a test built for itself.
    """
    installed = RedactSQL()

    def attach(target) -> None:
        if not any(isinstance(f, RedactSQL) for f in target.filters):
            target.addFilter(installed)

    known = [logging.getLogger(name) for name in REDACTED_LOGGERS]
    existing = [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger)
    ]
    for logger in [logging.getLogger(), *known, *existing]:
        attach(logger)
        for handler in list(logger.handlers):
            attach(handler)

    coverage = redaction_coverage()
    uncovered = sorted(name for name, ok in coverage.items() if not ok)
    if uncovered:
        # Not a threshold. This function already knows both numbers, and
        # comparing the smaller one against a constant of 2 was a floor
        # that sixteen attachment points could clear with fourteen of
        # them unfiltered.
        raise RuntimeError(
            "the log redaction filter is not attached to: " + ", ".join(uncovered)
        )
    return len(coverage)


def redaction_coverage() -> dict[str, bool]:
    """Every logger and handler in the process, and whether it is filtered.

    Used by the tests rather than by the application, so that what is
    asserted is the real set of attachment points in the process rather
    than a set the test assembled.

    A logger and its handlers are reported separately because they fail
    separately: a filter on a logger cleans records that logger
    creates, and a handler attached to a *different* logger -- or
    receiving a record by propagation from one -- is a second place the
    record can arrive. The handler half of this had no test that could
    fail on its own; the only gap test left the logger unfiltered too,
    so either entry satisfied it.

    Enforced by tests/test_log_redaction.py::test_a_filtered_logger_with_an_unfiltered_handler_is_a_gap.
    """
    def filtered(target) -> bool:
        return any(isinstance(f, RedactSQL) for f in target.filters)

    coverage: dict[str, bool] = {}
    loggers = [logging.getLogger()] + [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger)
    ]
    root = logging.getLogger()
    for logger in loggers:
        name = "(root)" if logger is root else logger.name
        coverage[f"logger:{name}"] = filtered(logger)
        for index, handler in enumerate(logger.handlers):
            coverage[f"handler:{name}[{index}]"] = filtered(handler)
    return coverage


class ApiError(Exception):
    """An error we chose to raise, with wording we control."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


class SealedIntentError(ApiError):
    """A mutation was attempted against an intent that is already sealed."""

    def __init__(self) -> None:
        super().__init__(
            status_code=409,
            code="intent_sealed",
            message=(
                "This intent was sealed when its first fill arrived and can no "
                "longer be changed."
            ),
        )


def _body(code: str, message: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if extra:
        payload["error"]["detail"] = extra
    return payload


async def handle_api_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(
        status_code=exc.status_code,
        content=_body(exc.code, exc.message, exc.extra),
    )


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all.

    The exception is logged with a traceback, on the server, where it is
    useful. The client is told only that something failed. There is one
    user and they can read the log.
    """
    # Logging must not be able to stop the response.
    #
    # If this raises, its own exception propagates: Starlette calls an
    # exception handler outside the `try` in `_exception_handler.py`,
    # so the original is not re-raised and `ServerErrorMiddleware`
    # renders the handler's failure instead of the one being handled.
    # Either way the caller's fallback does less than this does.
    #
    # Enforced by tests/test_callbacks_never_decline.py::test_the_catch_all_answers_even_when_logging_fails.
    try:
        log.exception(
            "unhandled error serving %s %s",
            request.method,
            request.url.path,
            exc_info=exc,
        )
    except Exception:  # noqa: BLE001 -- see above
        pass

    return JSONResponse(
        status_code=500,
        content=_body("internal_error", "Something went wrong. Check the server log."),
    )


async def handle_validation_error(_: Request, exc: Exception) -> JSONResponse:
    """FastAPI's own 422, in the envelope this module documents.

    Without this, a request that fails schema validation answers with
    FastAPI's shape -- `{"detail": [...]}` -- while every other error in
    the application answers with `{"error": {"code", "message"}}`. The
    interface reads `payload.error`, finds nothing, and renders "HTTP
    422" with no explanation of what was wrong.

    The report names field locations and error types. Never the
    submitted value: FastAPI's default includes an `input` key holding
    what was sent, and on this application that is a thesis.

    Enforced by tests/test_api.py::test_a_schema_validation_error_uses_the_error_envelope
    and ::test_a_schema_validation_error_does_not_echo_the_submitted_value.
    """
    fields: list[str] = []
    errors = getattr(exc, "errors", None)
    if callable(errors):
        for error in errors():
            location = ".".join(
                str(part) for part in error.get("loc", ()) if part != "body"
            )
            fields.append(location or "(body)")

    return JSONResponse(
        status_code=422,
        content=_body(
            "invalid_body",
            "The request body did not validate.",
            {"fields": sorted(set(fields))},
        ),
    )
