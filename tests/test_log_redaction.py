"""Bound parameters must not reach a log, on the path that actually runs.

An audit reproduced a leak live: the same unhandled error written twice
into the same file, once redacted and once in full, 150 lines apart,
with a canary in the bound parameters. The filter was attached to
`logging.getLogger().handlers` and to nothing else, and uvicorn's
handler hangs off the `uvicorn` logger with `propagate: false`. That is
the README's command and the Dockerfile's CMD.

The tests that were supposed to cover this each built their own handler
and called `addFilter` on it themselves, so neither could observe which
handlers the application filters. They tested the substitution, which
worked, and nothing about its reach.

So every test here asserts against handlers that uvicorn's own logging
configuration installs. Nothing in this module adds a filter to
anything.
"""

from __future__ import annotations

import io
import logging
import logging.config

import pytest
import sqlalchemy
import uvicorn.config

from ad_journal.errors import RedactSQL, install_redaction, redaction_coverage
from ad_journal.main import NOISY_LOGGER_FLOOR


def coverage_gaps(coverage: dict[str, bool]) -> list[str]:
    """Attachment points that can receive a record unfiltered.

    One implementation, called by the check and by the control that
    proves the check can report a gap. They each had their own copy,
    which is the shape that let a mutation of one leave the other
    passing.
    """
    return sorted(name for name, ok in coverage.items() if not ok)
from ad_journal.main import create_app
from conftest import make_settings

CANARY = "CANARY-a-private-thesis-that-must-never-reach-a-log"


@pytest.fixture
def uvicorn_logging():
    """The server's real logging configuration, as uvicorn applies it.

    `uvicorn.Config.__init__` calls `configure_logging()`, so on the
    deployed path these loggers and handlers exist before the
    application factory runs. Reproduced here rather than imitated: the
    handler this asserts on is the one uvicorn installs.
    """
    before = {
        name: (logger.handlers[:], logger.filters[:], logger.propagate)
        for name, logger in logging.Logger.manager.loggerDict.items()
        if isinstance(logger, logging.Logger)
    }
    root_before = (logging.getLogger().handlers[:], logging.getLogger().filters[:])

    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    yield

    for name, (handlers, filters, propagate) in before.items():
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.filters[:] = filters
        logger.propagate = propagate
    logging.getLogger().handlers[:], logging.getLogger().filters[:] = root_before


def _capture(logger_name: str) -> io.StringIO:
    """Point an existing handler's stream at a buffer.

    The handler is uvicorn's. This replaces where it writes and nothing
    else -- in particular it adds no filter, because whether a filter is
    there is the whole question.
    """
    stream = io.StringIO()
    logger = logging.getLogger(logger_name)
    seen = 0
    current = logger
    while current:
        for handler in current.handlers:
            if isinstance(handler, logging.StreamHandler):
                handler.setStream(stream)
                seen += 1
        current = current.parent if current.propagate else None
    assert seen, f"no stream handler is reachable from {logger_name!r}"
    return stream


def _database_error() -> Exception:
    """A genuine driver error, with the canary in the bound parameters."""
    engine = sqlalchemy.create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as connection:
        connection.execute(
            sqlalchemy.text("CREATE TABLE intents (id INTEGER PRIMARY KEY, thesis TEXT)")
        )
        try:
            for _ in range(2):
                connection.execute(
                    sqlalchemy.text(
                        "INSERT INTO intents (id, thesis) VALUES (:id, :thesis)"
                    ),
                    {"id": 1, "thesis": CANARY},
                )
        except sqlalchemy.exc.SQLAlchemyError as error:
            return error
    raise AssertionError("the duplicate insert did not fail")


def test_the_error_carries_the_canary_in_its_parameters() -> None:
    """The control for every test below: there is something to redact."""
    text = str(_database_error())
    assert CANARY in text
    assert "[parameters:" in text


# ══════════════════════════════════════════════════════════════════════
#  The leak, on the deployed configuration
# ══════════════════════════════════════════════════════════════════════


def test_uvicorns_handler_does_not_write_bound_parameters(uvicorn_logging) -> None:
    """The reproduction, turned into a test.

    `uvicorn.error` has no handler of its own and propagates to
    `uvicorn`, which has one and does not propagate further. A filter on
    the root logger's handlers never sees that record.
    """
    create_app(make_settings())
    stream = _capture("uvicorn.error")

    logging.getLogger("uvicorn.error").error(
        "Exception in ASGI application", exc_info=_database_error()
    )

    written = stream.getvalue()
    assert written, "uvicorn's handler wrote nothing; this test proved nothing"
    assert CANARY not in written, (
        "the bound parameters reached uvicorn's handler in full:\n" + written[:2000]
    )
    assert "INSERT INTO" not in written
    # And the traceback an operator needs is still there.
    assert "IntegrityError" in written


def test_the_filter_survives_logging_being_configured_afterwards() -> None:
    """The other order: the application starts, the server reconfigures.

    `dictConfig` replaces a logger's handlers and leaves its filters
    alone, which is why the filter is attached to the loggers and not
    only to their handlers.
    """
    root = logging.getLogger()
    before = (root.handlers[:], root.filters[:])
    saved = {
        name: (lg.handlers[:], lg.filters[:], lg.propagate)
        for name, lg in logging.Logger.manager.loggerDict.items()
        if isinstance(lg, logging.Logger)
    }
    try:
        create_app(make_settings())
        logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
        stream = _capture("uvicorn.error")

        logging.getLogger("uvicorn.error").error(
            "Exception in ASGI application", exc_info=_database_error()
        )
        written = stream.getvalue()
        assert written
        assert CANARY not in written, (
            "a later logging configuration undid the redaction:\n" + written[:2000]
        )
    finally:
        for name, (handlers, filters, propagate) in saved.items():
            logger = logging.getLogger(name)
            logger.handlers[:], logger.filters[:] = handlers, filters
            logger.propagate = propagate
        root.handlers[:], root.filters[:] = before


def test_an_ordinary_uvicorn_line_is_untouched(uvicorn_logging) -> None:
    """The negative control: the filter is not eating the server's log."""
    create_app(make_settings())
    stream = _capture("uvicorn.error")
    logging.getLogger("uvicorn.error").info("Application startup complete.")
    assert "Application startup complete." in stream.getvalue()


# ══════════════════════════════════════════════════════════════════════
#  Coverage, measured against what is in the process
# ══════════════════════════════════════════════════════════════════════


def test_every_logger_and_handler_in_the_process_is_filtered(uvicorn_logging) -> None:
    """Not a list this test wrote. What is actually installed.

    A test that asserts "the filter is on the handler I made" cannot
    fail for the reason this finding existed.
    """
    create_app(make_settings())
    coverage = redaction_coverage()

    assert len(coverage) >= 8, f"only {len(coverage)} attachment points found"
    unfiltered = coverage_gaps(coverage)
    assert not unfiltered, f"these can receive a record unfiltered: {unfiltered}"


def test_uvicorns_own_handlers_are_among_them(uvicorn_logging) -> None:
    """Named, so the coverage check cannot pass by finding nothing."""
    create_app(make_settings())
    coverage = redaction_coverage()
    uvicorn_points = [name for name in coverage if "uvicorn" in name]
    assert len(uvicorn_points) >= 3, (
        f"uvicorn's logging is not in the coverage at all: {sorted(coverage)}"
    )
    assert all(coverage[name] for name in uvicorn_points)


def test_the_coverage_reader_can_report_a_gap(uvicorn_logging) -> None:
    """The negative control for the two tests above.

    If `redaction_coverage` reported True unconditionally, both would
    pass with the filter installed nowhere.
    """
    create_app(make_settings())
    orphan = logging.getLogger("ad_journal.test.orphan")
    orphan.handlers[:] = [logging.StreamHandler(io.StringIO())]
    try:
        coverage = redaction_coverage()
        gaps = coverage_gaps(coverage)
        assert gaps, "a handler installed after startup was reported as filtered"
        assert any("orphan" in name for name in gaps)

        # And installing again closes it, which is what the lifespan does.
        install_redaction()
        assert all(redaction_coverage().values())
    finally:
        orphan.handlers[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.orphan", None)


# The test that used to sit here asserted the startup floor by making
# `install_redaction` return zero. That floor is gone: it compared a
# number against two when the function only returns at all after
# refusing every gap, so it could not fire. What replaced it is
# `test_startup_refuses_when_redaction_cannot_be_installed`, which
# makes the install refuse and asserts the refusal reaches the factory.


def test_the_filter_class_is_what_is_being_counted() -> None:
    """That `redaction_coverage` looks for the real filter.

    Without this, renaming or replacing RedactSQL would leave the
    coverage check counting something else.
    """
    root = logging.getLogger()
    saved = root.filters[:]
    try:
        root.filters[:] = []
        assert redaction_coverage()["logger:(root)"] is False
        root.addFilter(RedactSQL())
        assert redaction_coverage()["logger:(root)"] is True
    finally:
        root.filters[:] = saved


# ══════════════════════════════════════════════════════════════════════
#  What a person might actually type
#
#  A `]` in any bound parameter truncated the redaction and sent every
#  remaining value to disk in full. A playbook named `Breakout [tight]`
#  was enough. It survived three rounds because every canary in the
#  suite was bracket-free: the tests proved the filter was reached, and
#  none proved it worked.
#
#  Two defences now. `hide_parameters=True` keeps the values out of the
#  exception string, so there is nothing for a pattern to get wrong;
#  the filter stays behind it, line-anchored.
# ══════════════════════════════════════════════════════════════════════

from hostile import CANARY as HOSTILE_CANARY  # noqa: E402
from hostile import hostile_variants  # noqa: E402


def _error_with(value: str, *, hide: bool = False) -> Exception:
    """A real driver error carrying `value` as a bound parameter."""
    engine = sqlalchemy.create_engine(
        "sqlite:///:memory:", future=True, hide_parameters=hide
    )
    with engine.begin() as connection:
        connection.execute(
            sqlalchemy.text("CREATE TABLE playbooks (id INTEGER PRIMARY KEY, name TEXT)")
        )
        try:
            for _ in range(2):
                connection.execute(
                    sqlalchemy.text(
                        "INSERT INTO playbooks (id, name) VALUES (:id, :name)"
                    ),
                    {"id": 1, "name": value},
                )
        except sqlalchemy.exc.SQLAlchemyError as error:
            return error
    raise AssertionError("the duplicate insert did not fail")


def test_a_bracket_in_a_value_does_not_reach_the_log(uvicorn_logging) -> None:
    """The finding, exactly: ordinary user data, no attacker."""
    create_app(make_settings())
    stream = _capture("uvicorn.error")
    logging.getLogger("uvicorn.error").error(
        "Exception in ASGI application",
        exc_info=_error_with("Breakout [tight] " + HOSTILE_CANARY),
    )
    written = stream.getvalue()
    assert written
    assert HOSTILE_CANARY not in written, written[:1500]


@pytest.mark.parametrize("name,value", hostile_variants(), ids=[n for n, _ in hostile_variants()])
def test_every_hostile_shape_is_redacted(name: str, value: str) -> None:
    """One shape at a time, so a failure says which one broke it."""
    from ad_journal.errors import redact_sql_from

    marker = "CANARY-second-parameter"
    text = (
        "(sqlite3.IntegrityError) UNIQUE constraint failed: playbooks.id\n"
        "[SQL: INSERT INTO playbooks (id, name, thesis)\nVALUES (?, ?, ?)]\n"
        f"[parameters: (1, {value!r}, {marker!r})]\n"
        "(Background on this error at: https://sqlalche.me/e/20/gkpj)"
    )
    cleaned = redact_sql_from(text)
    assert marker not in cleaned, f"{name} let the next parameter through"
    assert "IntegrityError" in cleaned
    assert "Background on this error" in cleaned


def test_the_engine_keeps_parameters_out_of_the_exception_entirely() -> None:
    """The primary defence: nothing for a pattern to get wrong."""
    hidden = str(_error_with(HOSTILE_CANARY, hide=True))
    assert HOSTILE_CANARY not in hidden


def test_the_application_engine_hides_parameters() -> None:
    """The setting is on the engine the application builds, not a test's."""
    from ad_journal.db.session import create_engine as app_engine

    engine = app_engine("sqlite+aiosqlite:///:memory:")
    assert engine.sync_engine.hide_parameters is True


def test_the_unhidden_error_really_carries_the_value() -> None:
    """The control: without the setting there is something to redact."""
    exposed = str(_error_with(HOSTILE_CANARY, hide=False))
    # Compared through `repr`, because that is how the value appears in
    # the exception: a newline in the canary is written as an escape.
    assert repr(HOSTILE_CANARY)[1:-1] in exposed
    assert "[parameters:" in exposed


def test_a_multi_line_statement_is_redacted_whole() -> None:
    """SQLAlchemy pretty-prints long SQL, which the old pattern could not span."""
    from ad_journal.errors import redact_sql_from

    text = (
        "(sqlite3.OperationalError) no such column\n"
        "[SQL: SELECT playbooks.id,\n       playbooks.name,\n"
        "       playbooks.thesis\nFROM playbooks\nWHERE name = ?]\n"
        f"[parameters: ({HOSTILE_CANARY!r},)]"
    )
    cleaned = redact_sql_from(text)
    assert HOSTILE_CANARY not in cleaned
    assert "playbooks.thesis" not in cleaned


def test_an_executemany_error_is_redacted() -> None:
    """A list of parameter sets, with a bracket inside one of them."""
    from ad_journal.errors import redact_sql_from

    inner = "A" + "]" + "B"
    text = (
        "(sqlite3.IntegrityError) UNIQUE constraint failed: t.id\n"
        "[SQL: INSERT INTO t (id, n) VALUES (?, ?)]\n"
        f"[parameters: [(1, {inner!r}), (1, {HOSTILE_CANARY!r})]]\n"
        "(Background on this error at: https://sqlalche.me/e/20/gkpj)"
    )
    assert HOSTILE_CANARY not in redact_sql_from(text)


# ══════════════════════════════════════════════════════════════════════
#  Debug logging, where there is no error at all
# ══════════════════════════════════════════════════════════════════════


def test_debug_logging_does_not_write_row_contents() -> None:
    """`LOG_LEVEL=debug` wrote every bound parameter of every statement.

    Not an error path: successful requests, continuously. The root level
    goes to DEBUG and driver loggers inherit it, and aiosqlite logs the
    statement together with its parameters itself. The redaction filter
    is attached to that logger and does not match, because it keys on
    SQLAlchemy exception markers and driver debug output carries none.

    Debug is the first thing an operator sets when a sync misbehaves.
    """
    import asyncio

    from ad_journal.db.session import create_engine as app_engine

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    saved = logging.getLogger().handlers[:]
    logging.getLogger().handlers[:] = [handler]
    try:
        create_app(make_settings(log_level="debug"))
        assert logging.getLogger().level == logging.DEBUG, (
            "the application did not honour LOG_LEVEL at all, so this test "
            "would pass without the pinning doing anything"
        )

        async def write() -> None:
            engine = app_engine("sqlite+aiosqlite:///:memory:")
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text("CREATE TABLE t (id INTEGER PRIMARY KEY, n TEXT)")
                )
                await connection.execute(
                    sqlalchemy.text("INSERT INTO t (id, n) VALUES (:i, :n)"),
                    {"i": 1, "n": HOSTILE_CANARY},
                )
            await engine.dispose()

        asyncio.run(write())
    finally:
        logging.getLogger().handlers[:] = saved

    written = stream.getvalue()
    assert HOSTILE_CANARY not in written, (
        "a bound parameter was written on a successful statement:\n" + written[:1500]
    )


@pytest.mark.parametrize("name", ["aiosqlite", "sqlalchemy.engine", "asyncpg", "httpx"])
def test_a_driver_logger_is_pinned_whatever_the_level(name: str) -> None:
    """At WARNING, not merely at or above INFO.

    This asserted `>= logging.INFO`, and INFO is 20 against WARNING's
    30. Setting the floor to INFO -- the precise change the comment
    beside `NOISY_LOGGER_FLOOR` records as having switched statement
    logging on for every deployment -- passes that assertion. The test
    written for a finding could not have caught the finding.
    """
    create_app(make_settings(log_level="debug"))
    assert logging.getLogger(name).level >= logging.WARNING, (
        f"{name} follows LOG_LEVEL, and its debug output is the row"
    )
    assert logging.getLogger(name).level == NOISY_LOGGER_FLOOR


def test_the_difference_between_the_floor_and_info_is_visible() -> None:
    """That WARNING is doing work, observed rather than asserted.

    A threshold nobody has watched move is a threshold that might not
    matter. SQLAlchemy emits every statement at INFO on
    `sqlalchemy.engine`; at the floor this application sets, it emits
    nothing. Both halves are run here, so the floor is shown to be the
    thing keeping the statement out.
    """
    logger = logging.getLogger("sqlalchemy.engine")
    saved_level, saved_handlers = logger.level, logger.handlers[:]
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger.handlers[:] = [handler]
    logger.propagate = False
    try:
        logger.setLevel(logging.INFO)
        logger.info("SELECT * FROM playbooks WHERE name = ?")
        at_info = stream.getvalue()

        stream.truncate(0)
        stream.seek(0)
        logger.setLevel(NOISY_LOGGER_FLOOR)
        logger.info("SELECT * FROM playbooks WHERE name = ?")
        at_floor = stream.getvalue()
    finally:
        logger.handlers[:] = saved_handlers
        logger.setLevel(saved_level)
        logger.propagate = True

    assert "SELECT" in at_info, (
        "INFO no longer lets a statement through, so the floor is not the "
        "thing keeping it out and this note is stale"
    )
    assert at_floor == "", f"the floor let a statement through: {at_floor!r}"


def test_the_application_logger_still_follows_the_level() -> None:
    """The negative control: debug is not being ignored altogether."""
    create_app(make_settings(log_level="debug"))
    assert logging.getLogger().level == logging.DEBUG
    create_app(make_settings(log_level="warning"))
    assert logging.getLogger().level == logging.WARNING


def test_an_unknown_log_level_is_refused() -> None:
    """A closed set, so the value cannot be something nobody considered."""
    import pydantic

    with pytest.raises(pydantic.ValidationError):
        make_settings(log_level="trace")


def test_install_refuses_to_report_a_partial_attachment() -> None:
    """LOW 8: the floor was a constant of 2 against sixteen real points.

    `install_redaction` already knows both numbers; comparing the
    smaller against a constant meant fourteen unfiltered handlers
    cleared it. It now closes every gap and reports the total, and
    raises rather than returning while one is open.
    """
    create_app(make_settings())
    orphan = logging.getLogger("ad_journal.test.partial")
    orphan.handlers[:] = [logging.StreamHandler(io.StringIO())]
    orphan.filters[:] = []
    try:
        total = install_redaction()
        coverage = redaction_coverage()
        assert total == len(coverage)
        assert all(coverage.values())
    finally:
        orphan.handlers[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.partial", None)


# ══════════════════════════════════════════════════════════════════════
#  The four defences an honest mutation run found standing on nothing
#
#  Each of these could be deleted with the whole suite passing: the
#  startup refusal, the gap refusal inside `install_redaction`, the
#  lifespan re-install, and the server loggers named in
#  `REDACTED_LOGGERS`. They are rounds three and four's headline work
#  and none of them had ever been verified -- the mutation run that
#  said otherwise was failing on its own self-check for every mutant.
# ══════════════════════════════════════════════════════════════════════


def test_install_refuses_when_a_gap_would_remain(monkeypatch) -> None:
    """`install_redaction` raises rather than returning a small number.

    Mutating `if uncovered:` to `if False:` left it reporting a total
    and the application starting with handlers unfiltered.
    """
    from ad_journal import errors as errors_module

    monkeypatch.setattr(
        errors_module,
        "redaction_coverage",
        lambda: {"logger:(root)": True, "handler:uvicorn[0]": False},
    )
    with pytest.raises(RuntimeError, match="handler:uvicorn"):
        errors_module.install_redaction()


def test_install_returns_the_total_when_there_is_no_gap(monkeypatch) -> None:
    """The negative control: it is not refusing every time."""
    from ad_journal import errors as errors_module

    monkeypatch.setattr(
        errors_module,
        "redaction_coverage",
        lambda: {"logger:(root)": True, "handler:uvicorn[0]": True},
    )
    assert errors_module.install_redaction() == 2


def test_startup_refuses_when_redaction_cannot_be_installed(monkeypatch) -> None:
    """And the refusal reaches the application factory as a refusal."""
    from ad_journal import main as main_module
    from ad_journal.config import ConfigurationError

    def refuse() -> int:
        raise RuntimeError("the log redaction filter is not attached to: handler:x")

    monkeypatch.setattr(main_module, "install_redaction", refuse)
    with pytest.raises(ConfigurationError, match="not attached"):
        create_app(make_settings())


def test_a_handler_installed_after_the_factory_is_filtered_at_startup() -> None:
    """The lifespan re-installs, which is the only thing covering a late handler.

    A server that finishes wiring its logging after the factory runs
    leaves a handler the factory never saw. Deleting the lifespan call
    passed everything.
    """
    from starlette.testclient import TestClient

    app = create_app(make_settings())

    late = logging.getLogger("ad_journal.test.late")
    late.handlers[:] = [logging.StreamHandler(io.StringIO())]
    late.filters[:] = []
    try:
        assert not any(isinstance(f, RedactSQL) for f in late.filters), (
            "the logger is already filtered, so this test cannot show anything"
        )
        with TestClient(app, base_url="https://testserver") as client:
            client.get("/healthz")
        assert any(isinstance(f, RedactSQL) for f in late.filters), (
            "startup did not re-install the filter, so a handler installed "
            "after the factory ran receives records unfiltered"
        )
    finally:
        late.handlers[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.late", None)


@pytest.mark.parametrize("name", ["uvicorn", "uvicorn.error", "uvicorn.access"])
def test_the_server_loggers_are_created_and_filtered_by_name(name: str) -> None:
    """`REDACTED_LOGGERS` names them, so they exist and carry the filter.

    The point is the ones that do not exist yet: on the deployed path
    the server configures its logging first, but an embedder or a
    worker may not have, and a logger created later inherits no filter.
    Naming it here creates it filtered.
    """
    # Remove them entirely, so only REDACTED_LOGGERS can bring them back.
    for existing in list(logging.Logger.manager.loggerDict):
        if existing.startswith("uvicorn"):
            logging.Logger.manager.loggerDict.pop(existing, None)
    assert name not in logging.Logger.manager.loggerDict

    create_app(make_settings())

    assert name in logging.Logger.manager.loggerDict, (
        f"{name} was not created, so nothing attached a filter to it"
    )
    assert any(isinstance(f, RedactSQL) for f in logging.getLogger(name).filters), (
        f"{name} exists and carries no redaction filter"
    )


def test_the_named_list_covers_the_servers_this_is_deployed_behind() -> None:
    """Pinned, so dropping a name is an edit to this list as well."""
    from ad_journal.errors import REDACTED_LOGGERS

    for expected in ("uvicorn", "uvicorn.error", "uvicorn.access", "gunicorn"):
        assert expected in REDACTED_LOGGERS, f"{expected} is no longer named"


# ══════════════════════════════════════════════════════════════════════
#  The handler half of the coverage reader
# ══════════════════════════════════════════════════════════════════════
#
# `redaction_coverage` reports a `logger:` entry and a `handler:` entry
# for every attachment point. Only the logger half was pinned: the one
# gap test added an orphan logger whose logger AND handler were both
# unfiltered, and asserted that some gap mentioned it -- which the
# logger entry alone satisfies. The refusal test went further and
# replaced `redaction_coverage` with a dictionary written by hand, so
# the real handler loop produced a False in no test at all.


def test_a_filtered_logger_with_an_unfiltered_handler_is_a_gap() -> None:
    """Only the handler entry can satisfy this one.

    The logger carries the filter, so if the handler half of the reader
    did nothing, there would be no gap to find.
    """
    logger = logging.getLogger("ad_journal.test.handler_half")
    logger.filters[:] = [RedactSQL()]
    logger.handlers[:] = [logging.StreamHandler(io.StringIO())]
    try:
        coverage = redaction_coverage()
        assert coverage["logger:ad_journal.test.handler_half"] is True
        assert coverage["handler:ad_journal.test.handler_half[0]"] is False, (
            "an unfiltered handler under a filtered logger was reported as "
            "covered, so the handler half of the reader is not reading"
        )
    finally:
        logger.handlers[:] = []
        logger.filters[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.handler_half", None)


def test_every_handler_under_one_logger_is_reported_separately() -> None:
    """Two handlers, one filtered. The index is what makes them distinct."""
    logger = logging.getLogger("ad_journal.test.two_handlers")
    covered = logging.StreamHandler(io.StringIO())
    covered.addFilter(RedactSQL())
    logger.filters[:] = [RedactSQL()]
    logger.handlers[:] = [covered, logging.StreamHandler(io.StringIO())]
    try:
        coverage = redaction_coverage()
        assert coverage["handler:ad_journal.test.two_handlers[0]"] is True
        assert coverage["handler:ad_journal.test.two_handlers[1]"] is False
    finally:
        logger.handlers[:] = []
        logger.filters[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.two_handlers", None)


def test_install_refuses_over_a_handler_it_genuinely_cannot_cover() -> None:
    """The refusal, reached without replacing the coverage reader.

    The existing refusal test hands `install_redaction` a dictionary
    written by hand, which tests the `if uncovered:` branch and nothing
    underneath it. This puts a real handler in the process that
    silently discards filters, so the real reader produces the real
    gap and the real message names it.
    """
    class Deaf(logging.StreamHandler):
        """Accepts addFilter and keeps nothing. A plugin could do this."""

        def addFilter(self, filter) -> None:  # noqa: A002 -- logging's name
            return None

    logger = logging.getLogger("ad_journal.test.deaf")
    logger.handlers[:] = [Deaf(io.StringIO())]
    try:
        with pytest.raises(RuntimeError) as refused:
            install_redaction()
        assert "handler:ad_journal.test.deaf[0]" in str(refused.value), str(
            refused.value
        )
    finally:
        logger.handlers[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.deaf", None)
    # And with it gone, the install succeeds again -- so the refusal
    # above was caused by the handler and not by the state of the
    # process.
    install_redaction()


def test_a_handler_on_a_logger_that_never_propagates_is_still_covered() -> None:
    """The uvicorn shape, constructed.

    `propagate: false` is why attaching to the root logger alone was
    not enough. A record created on such a logger never reaches the
    root, so the root's filter never sees it.
    """
    logger = logging.getLogger("ad_journal.test.isolated")
    stream = io.StringIO()
    logger.handlers[:] = [logging.StreamHandler(stream)]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    try:
        install_redaction()
        logger.error(
            "failed: %s",
            "[SQL: INSERT INTO playbooks (name) VALUES (?)] "
            "[parameters: ('a secret thesis',)]",
        )
        written = stream.getvalue()
        assert "a secret thesis" not in written, written
        assert written.strip(), "nothing was logged, so nothing was proven"
    finally:
        logger.handlers[:] = []
        logger.filters[:] = []
        logger.propagate = True
        logging.Logger.manager.loggerDict.pop("ad_journal.test.isolated", None)


def test_a_record_whose_args_are_a_mapping_is_redacted() -> None:
    """The other half of `_redact_args`.

    `logger.info("%(detail)s", {"detail": ...})` puts a dict in
    `record.args`, not a tuple. Every test of this filter passed a
    tuple, so the dict branch never ran -- and `%(name)s` formatting is
    ordinary in an application that logs structured detail.
    """
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactSQL())
    logger = logging.getLogger("ad_journal.test.mapping")
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    try:
        logger.info(
            "sync failed: %(detail)s",
            {
                "detail": "[SQL: INSERT INTO playbooks (name) VALUES (?)] "
                "[parameters: ('a private thesis',)]"
            },
        )
    finally:
        logger.handlers[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.mapping", None)

    written = stream.getvalue()
    assert written.strip(), "nothing was logged, so nothing was proven"
    assert "a private thesis" not in written, written
    assert "sync failed" in written, "the message itself was lost"


def test_a_mapping_argument_that_carries_nothing_is_left_alone() -> None:
    """The negative control: it is not rewriting every mapping value."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactSQL())
    logger = logging.getLogger("ad_journal.test.mapping_ok")
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    try:
        logger.info("sync finished: %(count)s executions", {"count": 4})
    finally:
        logger.handlers[:] = []
        logging.Logger.manager.loggerDict.pop("ad_journal.test.mapping_ok", None)

    assert "sync finished: 4 executions" in stream.getvalue()
