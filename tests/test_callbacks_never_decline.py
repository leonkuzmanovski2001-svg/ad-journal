"""A callback that can raise is a defence that can silently decline.

Wherever this application registers a callback with something else, an
exception inside it hands control back to a fallback that does less.
What each fallback does was read out of the library, not inferred from
a symptom -- an earlier version of this docstring inferred one and got
it wrong, which is recorded in the README.

* A SQLAlchemy `handle_error` listener. `engine/base.py` catches
  `Exception` from a listener, assigns it to `newraise`, and ends
  `raise newraise ... from e` -- so the listener's own exception is
  raised with the original, the one carrying the row, as `__cause__`.
  A `BaseException` is not caught there and propagates with the
  original as `__context__`. Measured on PostgreSQL: the `DETAIL:` line
  is in the rendered traceback either way.
* `sys.excepthook` -- the interpreter prints "Error in sys.excepthook:",
  then the hook's failure, then **the original exception**. Measured:
  the row is in the output.
* `threading.excepthook` -- the same, on a worker thread.
* `logging.Filter.filter` -- propagates out of the `logger.error(...)`
  call, so the caller fails and whatever catches that failure logs it
  by a route this filter never saw.
* A Starlette exception handler. `_exception_handler.py` calls the
  handler outside its `try`, so the handler's own exception propagates
  and the original is not re-raised; `ServerErrorMiddleware` then
  renders the handler's failure rather than the one being handled.

So every one of them yields the safe answer on failure and none may
propagate. This module puts each into the failing state and watches
what comes out.
"""

from __future__ import annotations

import ast
import io
import logging
import sys
import threading
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from ad_journal.db import sanitise
from ad_journal.db.sanitise import SanitisedDatabaseError
from ad_journal.errors import RedactSQL, install_excepthooks
from conftest import make_settings
from hostile import CANARY

REPO = Path(__file__).resolve().parent.parent

ROW = f"DETAIL:  Key (name)=({CANARY}) already exists."


def _raises(*args, **kwargs):
    raise RuntimeError("the callback's own work failed")


@pytest.fixture
def restored_hooks():
    saved = (sys.excepthook, threading.excepthook)
    try:
        yield
    finally:
        sys.excepthook, threading.excepthook = saved


def _chained() -> SanitisedDatabaseError:
    try:
        try:
            raise ValueError(ROW)
        except ValueError as original:
            raise SanitisedDatabaseError("23505", None) from original
    except SanitisedDatabaseError as caught:
        return caught
    raise AssertionError("unreachable")


# ══════════════════════════════════════════════════════════════════════
#  The interpreter's hooks
# ══════════════════════════════════════════════════════════════════════


def test_the_excepthook_writes_something_safe_when_rendering_fails(
    restored_hooks, monkeypatch
) -> None:
    """A hook that raises is worse than no hook: it looks installed."""
    install_excepthooks()
    monkeypatch.setattr("ad_journal.errors.traceback.format_exception", _raises)

    error = _chained()
    captured = io.StringIO()
    real, sys.stderr = sys.stderr, captured
    try:
        sys.excepthook(type(error), error, error.__traceback__)
    finally:
        sys.stderr = real

    written = captured.getvalue()
    assert written.strip(), "the hook wrote nothing at all"
    assert CANARY not in written, written[:400]


def test_the_thread_hook_writes_something_safe_when_rendering_fails(
    restored_hooks, monkeypatch
) -> None:
    install_excepthooks()
    monkeypatch.setattr("ad_journal.errors.traceback.format_exception", _raises)

    error = _chained()
    captured = io.StringIO()
    real, sys.stderr = sys.stderr, captured
    try:
        threading.excepthook(
            threading.ExceptHookArgs((type(error), error, error.__traceback__, None))
        )
    finally:
        sys.stderr = real

    assert captured.getvalue().strip()
    assert CANARY not in captured.getvalue()


def test_neither_hook_propagates(restored_hooks, monkeypatch) -> None:
    """The property itself: raising is what hands control back."""
    install_excepthooks()
    monkeypatch.setattr("ad_journal.errors.traceback.format_exception", _raises)
    error = _chained()

    real, sys.stderr = sys.stderr, io.StringIO()
    try:
        sys.excepthook(type(error), error, error.__traceback__)
        threading.excepthook(
            threading.ExceptHookArgs((type(error), error, error.__traceback__, None))
        )
    finally:
        sys.stderr = real


def test_the_hooks_still_render_properly_when_nothing_fails(restored_hooks) -> None:
    """The control: they have not become hooks that always say nothing."""
    install_excepthooks()
    error = _chained()

    captured = io.StringIO()
    real, sys.stderr = sys.stderr, captured
    try:
        sys.excepthook(type(error), error, error.__traceback__)
    finally:
        sys.stderr = real

    written = captured.getvalue()
    assert "SanitisedDatabaseError" in written
    assert "could not be rendered" not in written


# ══════════════════════════════════════════════════════════════════════
#  The logging filter
# ══════════════════════════════════════════════════════════════════════


def _captured_logger(name: str):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactSQL())
    logger = logging.getLogger(name)
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    return logger, stream


def _release(name: str) -> None:
    logging.getLogger(name).handlers[:] = []
    logging.Logger.manager.loggerDict.pop(name, None)


def test_the_filter_drops_a_record_it_cannot_redact(monkeypatch) -> None:
    """Better no line than a line that might carry a row."""
    monkeypatch.setattr("ad_journal.errors.redact_sql_from", _raises)

    name = "ad_journal.test.declining_filter"
    logger, stream = _captured_logger(name)
    try:
        logger.error("failed\n[SQL: INSERT INTO intent (thesis) VALUES (?)]\n"
                     "[parameters: ('%s',)]", CANARY)
    finally:
        _release(name)

    written = stream.getvalue()
    assert CANARY not in written, written
    assert "could not be redacted" in written


def test_the_filter_does_not_make_the_log_call_fail(monkeypatch) -> None:
    """A filter that raises takes its caller down with it.

    The caller is usually `handle_unexpected_error`, so the request's
    own error handling fails and Starlette renders the original.
    """
    monkeypatch.setattr("ad_journal.errors.redact_sql_from", _raises)

    name = "ad_journal.test.filter_raises"
    logger, _ = _captured_logger(name)
    try:
        logger.error("failed\n[SQL: INSERT x]\n[parameters: (1,)]")  # must not raise
    finally:
        _release(name)


def test_the_filter_still_redacts_when_nothing_fails() -> None:
    """The control: it has not become a filter that drops everything.

    The shape matters. Both patterns are line-anchored, because a
    pattern that stops at the first plausible boundary stops inside a
    value; a test writing the whole thing on one line asserts about a
    message SQLAlchemy does not produce.
    """
    name = "ad_journal.test.filter_ok"
    logger, stream = _captured_logger(name)
    try:
        logger.info("sync finished: 4 executions")
        logger.error(
            "failed\n[SQL: INSERT INTO intent (thesis) VALUES (?)]\n"
            "[parameters: ('a thesis',)]"
        )
    finally:
        _release(name)

    written = stream.getvalue()
    assert "sync finished: 4 executions" in written
    assert "a thesis" not in written
    assert "could not be redacted" not in written


# ══════════════════════════════════════════════════════════════════════
#  The catch-all response handler
# ══════════════════════════════════════════════════════════════════════


def test_the_catch_all_answers_even_when_logging_fails(monkeypatch) -> None:
    """If the handler raises, Starlette renders the original instead."""
    from ad_journal import errors as errors_module
    from ad_journal.main import create_app

    monkeypatch.setattr(errors_module.log, "exception", _raises)

    app = create_app(make_settings())

    @app.get("/api/boom-for-the-test")
    async def boom():  # pragma: no cover -- raised, never returned
        raise ValueError(ROW)

    with TestClient(
        app, base_url="https://testserver", raise_server_exceptions=False
    ) as client:
        response = client.get("/api/boom-for-the-test")

    assert response.status_code == 500
    assert CANARY not in response.text, response.text
    assert "internal_error" in response.text


class _Collector(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_the_database_handler_answers_when_recognition_fails(monkeypatch) -> None:
    """Deciding 409-or-500 must not be able to stop the answer.

    What the guard is worth was measured rather than assumed, and it is
    narrower than it looks. Remove it and the *response* does not
    change at all: the handler's own failure propagates to Starlette's
    `ServerErrorMiddleware`, which holds the `Exception` handler, which
    is the same catch-all -- so the client still gets the same 500 in
    the same envelope. A mutant aimed at this survived a full run
    saying exactly that.

    What does change is the log. Without the guard the traceback ends
    at the recognition failure and the database error is demoted to its
    context, so the line an operator reads names the code that was
    deciding how to answer rather than the failure the request hit.
    With it, the log names the failure and the answer is reached
    without consulting anything that can raise.
    """
    from ad_journal import main as main_module
    from ad_journal.main import create_app

    monkeypatch.setattr(main_module, "is_sealed_violation", _raises)

    collector = _Collector()
    logger = logging.getLogger("ad_journal")
    logger.addHandler(collector)

    app = create_app(make_settings())

    @app.get("/api/sealed-for-the-test")
    async def sealed():  # pragma: no cover -- raised, never returned
        raise SanitisedDatabaseError("23514", None, marker="intent_sealed")

    try:
        with TestClient(
            app, base_url="https://testserver", raise_server_exceptions=False
        ) as client:
            response = client.get("/api/sealed-for-the-test")
    finally:
        logger.removeHandler(collector)

    assert response.status_code == 500
    assert "internal_error" in response.text

    reported = [
        record.exc_info[1]
        for record in collector.records
        if record.exc_info and record.exc_info[1] is not None
    ]
    assert reported, "the failure was not logged at all"
    assert isinstance(reported[-1], SanitisedDatabaseError), (
        f"the log names {type(reported[-1]).__name__}, the failure of the "
        f"code deciding how to answer, rather than the failure being "
        f"answered"
    )


# ══════════════════════════════════════════════════════════════════════
#  The listener this all came from
# ══════════════════════════════════════════════════════════════════════


def test_the_driver_listener_still_replaces_when_describing_fails(
    monkeypatch,
) -> None:
    """The original finding, kept beside its generalisation."""
    monkeypatch.setattr(sanitise, "describe", _raises)

    class Context:
        original_exception = ValueError(ROW)

    replaced = sanitise._replace(Context())
    assert isinstance(replaced, SanitisedDatabaseError)
    assert CANARY not in str(replaced)


# ══════════════════════════════════════════════════════════════════════
#  The sweep
# ══════════════════════════════════════════════════════════════════════

# Every callable this application hands to something else, and what
# happens when it raises. Keyed by the name at the registration site,
# which is what the sweep below reads out of the source.
REGISTRATION_POINTS = {
    "_replace": (
        "SQLAlchemy handle_error listener; on failure returns an empty "
        "sanitised error rather than letting the original escape, which "
        "is the round-seven finding itself"
    ),
    "RedactSQL": (
        "logging filter; on failure blanks the record rather than passing "
        "it on unredacted, and never propagates into the log call"
    ),
    "_hook": (
        "sys.excepthook; on failure writes a safe line, because the "
        "interpreter prints the original exception when a hook raises"
    ),
    "_thread_hook": (
        "threading.excepthook; the same on a worker thread, which is a "
        "separate C builtin no logging filter reaches"
    ),
    "handle_unexpected_error": (
        "Starlette exception handler; answers 500 even when logging fails, "
        "because a raising handler makes Starlette render the original"
    ),
    "handle_database_error": (
        "Starlette exception handler; if recognising the seal fails it "
        "answers 500 rather than 409, which refuses the write either way"
    ),
    "handle_api_error": (
        "Starlette exception handler for errors this application raised "
        "itself; the code and sentence are ours, so rendering them cannot "
        "fail on data"
    ),
    "handle_validation_error": (
        "Starlette exception handler; builds its body from field "
        "locations only and never from the submitted value, so there is "
        "no user data in the path that could fail"
    ),
    "guard_sealed_intents": (
        "before_flush listener; raising is how it refuses, and any other "
        "failure aborts the flush too, which fails closed"
    ),
    "_set_pragmas": (
        "connect listener; a failure aborts the connection, which fails "
        "closed rather than handing back one without its pragmas"
    ),
    "CORSMiddleware": (
        "third-party middleware over a validated origin list; a failure "
        "refuses the request rather than admitting it, and the request "
        "never reaches a route"
    ),
    "BodySizeLimitMiddleware": (
        "middleware; raising answers through the handler chain, so a "
        "failure refuses the request rather than admitting a body over "
        "the limit"
    ),
}


def registered_callables(source: str) -> set[str]:
    """Every name this source hands to something else as a callback.

    Parsed, not searched. The first version of this counted occurrences
    of `event.listen(` in the text and found ten registrations where
    there are nine, because `session.py` explains itself with

        # `event.listen(Session, ...)` targets the class, so it applies

    -- a comment satisfying the check that reads the file, for the third
    time in three rounds. An AST cannot contain a comment, so this is
    the version of that rule with nothing left to strip. Proved by
    test_the_sweep_does_not_see_a_commented_out_registration.
    """
    found: set[str] = set()

    def named(node) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Call):
            return named(node.func)
        return None

    tree = ast.parse(source)

    # `installed = RedactSQL()` then `target.addFilter(installed)`: the
    # name at the registration site is the variable, and the answer
    # wanted is the class. One hop is enough for every site here.
    constructed: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call)
        ):
            built = named(node.value.func)
            if built:
                constructed[node.targets[0].id] = built

    def resolved(node) -> str | None:
        name = named(node)
        return constructed.get(name, name) if name else None

    for node in ast.walk(tree):
        # `@event.listens_for(...)` decorating a function.
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                if named(decorator) == "listens_for":
                    found.add(node.name)

        # `sys.excepthook = _hook`, `threading.excepthook = _thread_hook`.
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr in (
                    "excepthook",
                    "unraisablehook",
                ):
                    name = named(node.value)
                    if name:
                        found.add(name)

        if not isinstance(node, ast.Call):
            continue
        call = named(node.func)
        # `event.listen(target, "name", callback)`
        if call == "listen" and len(node.args) >= 3:
            name = resolved(node.args[2])
        # `app.add_exception_handler(ExceptionType, handler)`
        elif call == "add_exception_handler" and len(node.args) >= 2:
            name = resolved(node.args[1])
        # `app.add_middleware(Class, ...)`, `handler.addFilter(instance)`
        elif call in ("add_middleware", "addFilter") and node.args:
            name = resolved(node.args[0])
        else:
            continue
        if name:
            found.add(name)

    return found


def _every_registration() -> set[str]:
    backend = REPO / "backend"
    found: set[str] = set()
    for path in sorted(backend.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        found |= registered_callables(path.read_text(encoding="utf-8"))
    return found


def test_every_registration_point_has_a_decision() -> None:
    """A sweep that is a list is a list that has to be kept."""
    for name, decision in REGISTRATION_POINTS.items():
        assert len(decision.split()) >= 10, (
            f"{name} has no recorded decision about what happens when it "
            f"raises: {decision!r}"
        )


def test_the_callbacks_named_here_are_the_ones_registered() -> None:
    """A stale list excuses a registration point nobody looked at."""
    undecided = sorted(_every_registration() - set(REGISTRATION_POINTS))
    assert not undecided, (
        f"these callables are registered with something else and nothing "
        f"says what happens when they raise: {undecided}. A listener, hook "
        f"or callback that can raise is a defence that can silently "
        f"decline."
    )


def test_the_list_does_not_name_callbacks_that_are_gone() -> None:
    """The other half: a decision about nothing reads like coverage."""
    registered = _every_registration()
    stale = sorted(set(REGISTRATION_POINTS) - registered)
    assert not stale, f"these are accounted for and no longer registered: {stale}"


def test_the_sweep_does_not_see_a_commented_out_registration() -> None:
    """The control for the rule this round added.

    Both directions, because a reader that finds nothing would pass the
    sweep above for every module in the tree.
    """
    real = registered_callables(
        'event.listen(Session, "before_flush", guard)\n'
        "app.add_exception_handler(ValueError, handler)\n"
        "app.add_middleware(Limit)\n"
        "sys.excepthook = hook\n"
        '@event.listens_for(engine, "connect")\n'
        "def pragmas(a, b):\n    pass\n"
    )
    assert real == {"guard", "handler", "Limit", "hook", "pragmas"}, real

    commented = registered_callables(
        '# event.listen(Session, "before_flush", ghost)\n'
        '"""app.add_exception_handler(ValueError, phantom)"""\n'
        "value = 1\n"
    )
    assert commented == set(), (
        f"a commented-out registration was read as a real one: {commented}"
    )
