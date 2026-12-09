"""The dialect parametrisation, and what it actually covers.

`tests/dialects.py` said this module "fails if a module that touches a
database takes a single-dialect fixture instead". The module did not
exist -- not in the tree, not in git, never written. An audit planted a
SQLite-only redaction test and it passed, and the mutant that makes
`every_dialect_async`'s PostgreSQL branch hand back the SQLite URL
survived the whole suite.

The claims checker did not catch the bogus reference because its
pattern requires a `tests/` prefix and the docstring wrote a bare
filename. That is fixed in `tests/test_claims.py`; this is the module.

Two jobs here:

* **The fixture returns the dialect it was asked for.** Without this,
  a fallback -- an exception handler, a stale branch, a mutant --
  could answer every request with SQLite and every dialect-parametrised
  test in the suite would run twice against the same database and
  report twice the coverage.

* **A module that touches a database is parametrised, or is on a list
  that says why not.** The list is honest rather than empty:
  `test_api.py` is SQLite-only and it is where this round's conflict
  and seal work is tested.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from dialects import DEPLOYED_DIALECT, DIALECTS, every_dialect, every_dialect_async  # noqa: F401

TESTS = Path(__file__).resolve().parent


# ══════════════════════════════════════════════════════════════════════
#  The fixture hands back what it was asked for
# ══════════════════════════════════════════════════════════════════════
#
# The scheme is checked against the parameter that produced it, so a
# branch that quietly returns the wrong URL cannot pass. Asserting only
# that "a URL came back" is what let the mutant survive.

SCHEMES = {
    "sqlite": ("sqlite+aiosqlite://", "sqlite://"),
    "postgresql": ("postgresql+asyncpg://", "postgresql://"),
}


def test_the_async_fixture_returns_the_dialect_it_was_asked_for(
    request, every_dialect_async
) -> None:
    asked = request.node.callspec.params["every_dialect_async"]
    allowed = SCHEMES[asked]
    assert every_dialect_async.startswith(allowed), (
        f"the fixture was asked for {asked} and returned "
        f"{every_dialect_async.split('://')[0]}://... -- so a test taking "
        f"this fixture runs twice against one database and reports twice "
        f"the coverage"
    )


def test_the_sync_fixture_returns_the_dialect_it_was_asked_for(
    request, every_dialect
) -> None:
    asked = request.node.callspec.params["every_dialect"]
    assert every_dialect.startswith(SCHEMES[asked])


def test_both_dialects_are_actually_reached(request, every_dialect_async) -> None:
    """Across the two runs, both schemes are seen.

    The per-run check above would still pass if the parametrisation
    collapsed to one value, so this records what was seen and the
    check below reads it.
    """
    _SEEN.add(every_dialect_async.split("://")[0])
    assert _SEEN


_SEEN: set[str] = set()


def test_the_parametrisation_did_not_collapse() -> None:
    """Ordered after the test above by name, which pytest runs in file order."""
    assert len(_SEEN) >= 2, (
        f"only {_SEEN} was reached. The parametrisation is over "
        f"{DIALECTS}, and a collapse to one means every dialect test in "
        f"this suite is testing one database twice."
    )
    assert any(scheme.startswith(DEPLOYED_DIALECT) for scheme in _SEEN), (
        f"the deployed dialect was never reached: {_SEEN}"
    )


# ══════════════════════════════════════════════════════════════════════
#  A module that touches a database is parametrised
# ══════════════════════════════════════════════════════════════════════

# Anything that opens a database of its own.
ENGINE_MARKERS = (
    "create_async_engine",
    "create_engine",
    "sqlite+aiosqlite",
    "sqlite:///",
    "postgresql+asyncpg",
)

# Modules that touch a database and are deliberately not parametrised,
# each with the reason. An entry here is a statement about coverage,
# not an exemption from thinking about it.
SINGLE_DIALECT = {
    "test_data_confinement.py": (
        "Starts the real server against a throwaway SQLite file to show "
        "where it writes its data files; the confinement is in config, "
        "before any database, and no query in it differs by dialect."
    ),
    "test_desktop.py": (
        "Starts the desktop launcher's server against a throwaway SQLite "
        "file to read which addresses it listens on, whether a second "
        "launch reuses it and whether closing stops it. The database is "
        "there only because the server will not start without one; no "
        "test in it reads or writes a row, so a second dialect would "
        "repeat the same socket checks."
    ),
    "test_every_engine_is_covered.py": (
        "Opens no database on any dialect. It parses the repository's "
        "own source and asserts about which engines install the "
        "listener; the URLs in it are strings in constructed sources "
        "fed to a scanner, never connected to. Dialect parametrisation "
        "would run the same parse twice."
    ),
    "test_api.py": (
        "The whole HTTP surface, on SQLite only, through the `api` "
        "fixture -- 128 uses. It is also where this round's 409 conflict "
        "path and the seal's third layer are tested, so those are "
        "verified on SQLite and on PostgreSQL only through "
        "test_whitelist_only.py and test_driver_redaction.py. Making the "
        "`api` fixture dialect-parametrised is a larger change than any "
        "audit has asked for, and pretending otherwise by leaving this "
        "list empty would be the misreport."
    ),
    "test_api_postgres.py": (
        "PostgreSQL by definition, and the answer to this list's own "
        "largest entry: it drives the 409 conflict path, the sixteen "
        "concurrent creates and the seal's third layer through the real "
        "HTTP API on the deployed dialect, which test_api.py covers only "
        "on SQLite."
    ),
    "test_database_log.py": (
        "PostgreSQL by definition: what this module reads is the log "
        "PostgreSQL itself writes, and SQLite has no server and no log "
        "of its own to read. The compose assertions beside it are about "
        "the deployed database and nothing else."
    ),
    "test_postgres.py": (
        "PostgreSQL by definition, and the one module that should not be "
        "parametrised: the PL/pgSQL trigger, the native enum types and the "
        "seal race under multi-version concurrency have no SQLite "
        "equivalent to run against."
    ),
    "test_log_redaction.py": (
        "Exercises the redaction filter against text, and builds a SQLite "
        "engine only to produce a realistic error string. The dialect the "
        "string came from does not change what the pattern does; the "
        "dialect-dependent half is test_driver_redaction.py."
    ),
    "test_intent_seal.py": (
        "The ORM flush guard and the SQLite trigger, including the third "
        "layer answering 409 on its own. The PostgreSQL trigger and the "
        "seal race under MVCC are test_postgres.py, which runs against a "
        "real server."
    ),
    "test_schema.py": (
        "Reads the models and the migration as declarations, comparing "
        "what each says. It builds no engine that touches user data, so "
        "there is no dialect behaviour for it to cover."
    ),
    "test_window_edge.py": (
        "Positions opened before the statement window and closed inside it, "
        "through a sync on SQLite. The rule reads executions in Python; no "
        "assertion depends on how a dialect stores them."
    ),
    "test_kept_ingest.py": (
        "Ingesting a kept statement through the sync pipeline, on SQLite. "
        "What it tests is which facts the pipeline is given and what it "
        "records, not how a dialect stores the rows."
    ),
    "test_pre_window_closes.py": (
        "Fills that close a position opened before the statement window, "
        "and asset categories the parser does not read. The rules are "
        "Python's over rows written on SQLite; no assertion depends on how "
        "a dialect stores them."
    ),
    "test_flex_pacing.py": (
        "Request pacing and IBKR's error codes, against a mock broker on a "
        "fake clock. It opens no database at all."
    ),
    "test_expirations.py": (
        "How expirations are read and the invariant that none opens a "
        "position. Rows are inserted by this module or the application on "
        "SQLite; the rules are Python's and no assertion depends on how a "
        "dialect stores them."
    ),
    "test_statement_sections.py": (
        "Which sections a statement has, read from the XML and recorded as "
        "integers. The rows are written by the application under test on "
        "SQLite; no assertion depends on how a dialect stores an integer."
    ),
    "test_statement_clock.py": (
        "Reading statement timestamps in a zone and checking them against "
        "a clock. The arithmetic is Python's and the rows are inserted by "
        "this module, as in test_ingest_and_matching.py; no assertion "
        "depends on how a dialect stores them."
    ),
    "test_ingest_and_matching.py": (
        "Fill matching and trade building, on SQLite. The logic under "
        "test is arithmetic over rows this module inserts itself, and it "
        "is the same arithmetic on either dialect."
    ),
    "test_hardening.py": (
        "Security headers, the body-size ceiling and the content policy. "
        "Builds an app so responses can be read; every assertion is over "
        "headers, status codes and text. "
        "This reason used to be false: the module also held a redaction "
        "section that built a real engine and provoked a real integrity "
        "error on SQLite, excused by a reason saying the dialect does "
        "not matter. It did. That section is "
        "tests/test_redaction_on_both_dialects.py now, parametrised -- "
        "rewriting the reason would have left a redaction test on one "
        "dialect, which is the defect round five was about."
    ),
    "test_auth_guard.py": (
        "Route guarding: which routes require a session and which are "
        "listed as public. Builds an app to enumerate them, so a database "
        "exists behind it, and no assertion depends on the dialect."
    ),
    "test_config_fail_closed.py": (
        "Settings validation. Names database URLs as configuration values "
        "to accept or refuse, and never connects to one, so there is no "
        "dialect behaviour to cover."
    ),
    "test_mutation_honesty.py": (
        "The mutation tool's own honesty. Names engine functions because "
        "it reads mutant anchors that point at them, and opens a database "
        "only in the two declared-equivalent measurements, where the "
        "property under test is SQLAlchemy's own behaviour rather than "
        "any dialect's."
    ),
    "test_repo_hygiene.py": (
        "Reads the Dockerfile, the compose file and the tracked tree as "
        "text. Names database URLs because it checks none is committed, "
        "and opens nothing at all."
    ),
    "test_login_limits.py": (
        "The rate limiter, the argon2 cost and the per-loop semaphore. "
        "Builds an app so a sign-in can be attempted; nothing it asserts "
        "reaches a database, and no assertion depends on the dialect."
    ),
    "test_sync_secret.py": (
        "The shared-secret comparison and the header it is read from. "
        "Builds an app to send a request; the comparison is over bytes and "
        "no assertion depends on the dialect."
    ),
    "test_unexercised_guards.py": (
        "Calls `describe`, `_redact_args` and the rate limiter directly "
        "with constructed exceptions and values. It opens no engine at "
        "all, so there is no dialect for it to run against."
    ),
    "test_csp_enforcement.py": (
        "Reads the built page and the policy header the application "
        "serves. Builds an app so the header can be read; no assertion in "
        "it reaches a database at all."
    ),
}


def modules_touching_a_database() -> dict[str, set[str]]:
    """Test modules that open a database, and which markers they use."""
    found: dict[str, set[str]] = {}
    for path in sorted(TESTS.rglob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        source = path.read_text(encoding="utf-8")
        markers = {m for m in ENGINE_MARKERS if m in source}
        if markers:
            found[path.name] = markers
    return found


def parametrised_modules() -> set[str]:
    """Modules that take a dialect fixture in at least one test."""
    found = set()
    for path in sorted(TESTS.rglob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source)
        except SyntaxError:  # pragma: no cover
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {a.arg for a in node.args.args}
                if names & {"every_dialect", "every_dialect_async"}:
                    found.add(path.name)
    return found


def test_every_database_module_is_parametrised_or_says_why_not() -> None:
    """The check `tests/dialects.py` claimed and nothing performed.

    A module that opens a database and takes no dialect fixture is a
    module testing one dialect while the suite reports both. That is
    the shape the row-content leak hid behind for five rounds.
    """
    touching = modules_touching_a_database()
    parametrised = parametrised_modules()
    unaccounted = sorted(
        name
        for name in touching
        if name not in parametrised and name not in SINGLE_DIALECT
    )
    assert not unaccounted, (
        "these open a database and run against one dialect, with nothing "
        f"saying so: {unaccounted}. Take a dialect fixture, or add an "
        "entry to SINGLE_DIALECT saying what is and is not covered."
    )


def test_a_planted_single_dialect_module_would_be_caught(tmp_path) -> None:
    """The control, constructed.

    An audit planted a SQLite-only redaction test and it passed. This
    is that, as an assertion: a new module that opens a database and
    takes no dialect fixture is unaccounted for.
    """
    # Assembled, not written out: a literal here is a filename the
    # claims scanner would try to resolve as a module reference, and it
    # is a file this test creates and deletes.
    planted = TESTS / ("test_" + "planted_single_dialect_control" + ".py")
    planted.write_text(
        "def test_redaction_on_sqlite_only():\n"
        "    url = 'sqlite+aiosqlite:///:memory:'\n"
        "    assert url\n",
        encoding="utf-8",
    )
    try:
        touching = modules_touching_a_database()
        assert planted.name in touching, (
            "a module that names a SQLite URL is not recognised as touching "
            "a database, so the check above cannot see a planted one"
        )
        assert planted.name not in parametrised_modules()
        assert planted.name not in SINGLE_DIALECT
    finally:
        planted.unlink()


def test_every_single_dialect_entry_carries_a_reason() -> None:
    """An entry without a reason is a gap with permission."""
    for name, reason in SINGLE_DIALECT.items():
        assert len(reason.split()) >= 15, f"{name}'s reason is too thin: {reason}"


def test_every_single_dialect_entry_is_still_a_module() -> None:
    """A stale entry excuses a module that no longer exists."""
    stale = sorted(name for name in SINGLE_DIALECT if not (TESTS / name).is_file())
    assert not stale, f"these are excused and no longer exist: {stale}"


def test_the_deployed_dialect_is_covered_by_something() -> None:
    """At least one module runs the deployed dialect, or none of this means anything."""
    parametrised = parametrised_modules()
    assert parametrised, "no module takes a dialect fixture at all"
    assert DEPLOYED_DIALECT in DIALECTS
