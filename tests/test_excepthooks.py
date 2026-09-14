"""What the interpreter prints, which no test had ever looked at.

`SanitisedDatabaseError` refuses a cause with a property. That property
is a Python-attribute illusion: `raise X from Y` calls
`PyException_SetCause`, which writes the C struct field directly
without consulting any descriptor, and the interpreter's own printer
reads it back with `PyException_GetCause`.

So the same exception, at the same moment, renders two ways:

    traceback.format_exception  -> clean
    sys.__excepthook__          -> "DETAIL:  Key (n)=(<the value>)"

Every test of that defence -- including the one named
`test_a_chained_cause_cannot_be_attached` -- asserted on
`traceback.format_exception`. The suite was structurally incapable of
seeing the difference, which is worse than not having tested it: it
reported a guarantee that was false in the one renderer nobody asked.

This module asserts against `sys.__excepthook__` and
`threading.excepthook`. That distinction is the entire point of the
file; a test here that reaches for `traceback.format_exception` has
stopped testing anything.
"""

from __future__ import annotations

import io
import sys
import threading
import traceback

import pytest

from ad_journal.db.sanitise import SanitisedDatabaseError
from ad_journal.errors import install_excepthooks
from hostile import CANARY

ROW = f"DETAIL:  Key (name)=({CANARY}) already exists."


@pytest.fixture
def restored_hooks():
    """Put the process's hooks back, whatever a test does to them."""
    saved = (sys.excepthook, threading.excepthook)
    try:
        yield
    finally:
        sys.excepthook, threading.excepthook = saved


def _chained() -> SanitisedDatabaseError:
    """A sanitised failure with a driver error chained behind it."""
    try:
        try:
            raise ValueError(ROW)
        except ValueError as original:
            raise SanitisedDatabaseError("23505", None) from original
    except SanitisedDatabaseError as caught:
        return caught
    raise AssertionError("unreachable")


def _through(hook, error: BaseException) -> str:
    """What `hook` writes to stderr for `error`."""
    captured = io.StringIO()
    real, sys.stderr = sys.stderr, captured
    try:
        hook(type(error), error, error.__traceback__)
    finally:
        sys.stderr = real
    return captured.getvalue()


# ══════════════════════════════════════════════════════════════════════
#  The blindness, demonstrated
# ══════════════════════════════════════════════════════════════════════


def test_the_two_renderers_disagree() -> None:
    """The finding, as an assertion.

    If these ever agree, the property has started working at the C
    level and the hooks below are belt-and-braces rather than the
    defence. Until then, a test asserting on `format_exception` is
    asking the one renderer that cannot see the problem.
    """
    error = _chained()

    rendered = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )
    assert CANARY not in rendered, (
        "format_exception now sees the cause, so the property has stopped "
        "working for it and this module's premise has changed"
    )

    printed = _through(sys.__excepthook__, error)
    assert CANARY in printed, (
        "the interpreter's own printer no longer follows the cause past "
        "the property, so the hooks below are no longer load-bearing and "
        "this note is stale"
    )


def test_the_property_is_not_what_stops_it() -> None:
    """Stated plainly, because the docstring used to claim otherwise.

    The attribute answers None while the struct field is set. Both are
    true at once.
    """
    error = _chained()
    assert error.__cause__ is None
    assert CANARY in _through(sys.__excepthook__, error)


# ══════════════════════════════════════════════════════════════════════
#  The hooks
# ══════════════════════════════════════════════════════════════════════


def test_the_installed_hook_writes_no_row(restored_hooks) -> None:
    """The defence, through the renderer that showed the problem."""
    install_excepthooks()
    printed = _through(sys.excepthook, _chained())

    assert CANARY not in printed, printed[:800]
    assert "DETAIL" not in printed, printed[:800]


def test_the_installed_hook_still_says_what_failed(restored_hooks) -> None:
    """The control: silence would pass the test above and help nobody."""
    install_excepthooks()
    printed = _through(sys.excepthook, _chained())

    assert printed.strip(), "the hook printed nothing at all"
    assert "SanitisedDatabaseError" in printed
    assert "23505" in printed


def test_the_thread_hook_writes_no_row(restored_hooks) -> None:
    """A failure on a worker thread goes somewhere else entirely.

    `threading.excepthook` is a separate C builtin. The application
    verifies passwords in a threadpool, so this is not hypothetical.
    """
    install_excepthooks()
    error = _chained()

    captured = io.StringIO()
    real, sys.stderr = sys.stderr, captured
    try:
        threading.excepthook(
            threading.ExceptHookArgs(
                (type(error), error, error.__traceback__, None)
            )
        )
    finally:
        sys.stderr = real

    printed = captured.getvalue()
    assert printed.strip(), "the thread hook printed nothing"
    assert CANARY not in printed, printed[:800]


def test_the_default_thread_hook_would_have_written_it(restored_hooks) -> None:
    """The control for the thread hook.

    Without it, the test above could pass on a Python whose default
    thread hook happened to be clean.
    """
    error = _chained()
    captured = io.StringIO()
    real, sys.stderr = sys.stderr, captured
    try:
        # The real named tuple: the C builtin refuses anything else.
        threading.__excepthook__(
            threading.ExceptHookArgs(
                (type(error), error, error.__traceback__, None)
            )
        )
    finally:
        sys.stderr = real

    assert CANARY in captured.getvalue(), (
        "the default thread hook no longer follows the cause, so the "
        "replacement is not load-bearing there"
    )


def test_a_thread_that_actually_raises_is_covered(restored_hooks) -> None:
    """End to end: a real thread, a real unhandled exception.

    Constructing the `args` object by hand tests the hook; this tests
    that the hook is the one a thread reaches.
    """
    install_excepthooks()
    captured = io.StringIO()
    real, sys.stderr = sys.stderr, captured
    try:

        def explode() -> None:
            raise SanitisedDatabaseError("23505", None) from ValueError(ROW)

        worker = threading.Thread(target=explode)
        worker.start()
        worker.join()
    finally:
        sys.stderr = real

    printed = captured.getvalue()
    assert printed.strip(), "nothing was printed for a failing thread"
    assert CANARY not in printed, printed[:800]


# ══════════════════════════════════════════════════════════════════════
#  Installed by the application, not only by this test
# ══════════════════════════════════════════════════════════════════════


def test_creating_the_app_installs_them(restored_hooks) -> None:
    """By the default path.

    A hook this test installs is a hook this test is measuring. What
    matters is whether starting the application installs it.
    """
    sys.excepthook = sys.__excepthook__
    threading.excepthook = threading.__excepthook__

    from ad_journal.main import create_app
    from conftest import make_settings

    create_app(make_settings())

    assert sys.excepthook is not sys.__excepthook__, (
        "creating the application left the interpreter's own printer in "
        "place, so an unhandled failure prints the driver's message"
    )
    assert threading.excepthook is not threading.__excepthook__

    assert CANARY not in _through(sys.excepthook, _chained())


def test_the_migration_path_installs_them_too() -> None:
    """`env.py` and the application share one implementation.

    They had a copy each, which is how the application ended up with no
    excepthook at all while a migration had one.
    """
    source = (
        __import__("pathlib").Path(__file__).resolve().parent.parent
        / "backend"
        / "alembic"
        / "env.py"
    ).read_text(encoding="utf-8")
    assert "install_excepthooks" in source, (
        "the migration path no longer installs the hooks, or has grown its "
        "own copy again"
    )
