"""Every engine either carries the listener or says why it does not.

`sanitise.install` attaches per engine, deliberately -- so a test that
wants the raw driver error can build one without it. The cost of that
choice is that "does this engine sanitise its errors?" has a different
answer for every engine in the repository, and nothing enumerated them.

This module enumerates them. Each construction either installs the
listener or appears below with a reason, and a new one that does
neither fails the run.

It exists because of a wrong diagnosis rather than a leak. An
intermittent raw `IntegrityError` was attributed for two rounds to
`_replace` raising. Reading `sqlalchemy/engine/base.py` settled that it
cannot be: a listener that raises has its own exception raised with the
original attached, while a bare `IntegrityError` comes from the branch
reached when no listener returned anything. Which makes "no listener on
this engine" the shape worth being able to see at a glance, whether or
not it turns out to be the cause -- and it is not: the uncovered
engines are uncovered on purpose, and a missing listener fails every
time rather than one run in three.

The cause is still unconfirmed. This is what was checked, kept so the
next person does not have to check it again.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

BUILDERS = frozenset({"create_engine", "create_async_engine"})


def _imported_names(tree: ast.AST) -> dict[str, tuple[str, str]]:
    """Local name -> (module it came from, name in that module).

    Resolved rather than matched. The first version of this checked the
    name at the call site against `BUILDERS` and so could not see
    `from sqlalchemy import create_engine as _create_engine` -- which is
    the spelling used by the one site anybody had actually asked about.
    """
    origin: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                origin[alias.asname or alias.name] = (node.module, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                origin[alias.asname or alias.name] = (alias.name, alias.name)
    return origin


def _called_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _installs(node: ast.Call) -> bool:
    """Whether this call attaches the `handle_error` listener."""
    name = _called_name(node)
    if name == "install":
        return True
    return (
        name == "listen"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "handle_error"
    )


def engine_sites(source: str) -> list[tuple[str, int, bool]]:
    """Every raw SQLAlchemy engine built here: (scope, line, covered).

    `covered` means the listener is installed in the same function as
    the construction, or in one enclosing it. The application's own
    `ad_journal.db.session.create_engine` is not a site -- it is the
    wrapper that installs -- so resolving where the name came from is
    what separates the two.
    """
    tree = ast.parse(source)
    origin = _imported_names(tree)

    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def enclosing(node: ast.AST) -> list[ast.AST]:
        chain, current = [], node
        while current in parents:
            current = parents[current]
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                chain.append(current)
        return chain

    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _called_name(node)
        if name is None:
            continue
        module, original = origin.get(name, ("", name))
        if original not in BUILDERS or not module.startswith("sqlalchemy"):
            continue

        chain = enclosing(node)
        # Functions only, never the module.
        #
        # Walking the module scope walks the whole file, so one
        # `install()` anywhere in it marked every engine in that file as
        # covered -- including engines built deliberately without one.
        # Found when a new test in `test_whitelist_only.py` called
        # `install` and an excused site in the same file silently became
        # "covered". A sweep that over-reports coverage is a sweep that
        # cannot report the thing it exists for.
        functions = [
            scope for scope in chain
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        covered = any(
            _installs(inner)
            for scope in functions
            for inner in ast.walk(scope)
            if isinstance(inner, ast.Call)
        )
        scope_name = next(
            (getattr(s, "name", "<module>") for s in chain if hasattr(s, "name")),
            "<module>",
        )
        sites.append((scope_name, node.lineno, covered))
    return sites


# Engines built without the listener, and why that is right. A reason
# has to say what the engine is for, because "it is only a test" is
# true of every one of them.
#
# Keyed `path#scope`. Not `::`: that is pytest's node-id separator, and
# the claims checker reads any `file.py::name` in the repository as a
# reference to a test it must be able to resolve -- which most of these
# scopes are not, being nested helpers.
UNCOVERED_ON_PURPOSE = {
    "tests/dialects.py#create": (
        "an admin connection that issues CREATE DATABASE and nothing "
        "else; it carries no application row and a failure here is a "
        "harness failure the harness should see whole"
    ),
    "tests/dialects.py#drop": (
        "the same admin connection issuing DROP DATABASE during teardown, "
        "carrying no application row either"
    ),
    "tests/test_alembic_engine.py#provoke": (
        "provokes a genuine unredacted driver error on the deployed "
        "dialect, which is the subject of that module -- installing the "
        "listener would remove the thing being measured"
    ),
    "tests/test_api_postgres.py#_build_schema": (
        "creates the tables and the triggers on a fresh database before "
        "the application under test is started against it"
    ),
    "tests/test_api_postgres.py#_drop_schema": (
        "drops that schema again afterwards; neither of the two carries "
        "application traffic or reads a row"
    ),
    "tests/test_api_postgres.py#seal": (
        "seals an intent directly through SQL to set up a trigger test, "
        "bypassing the application on purpose"
    ),
    "tests/test_database_isolation.py#leave_a_mess": (
        "writes a table into one test's database to prove the next test "
        "does not see it; isolation is the subject, errors are not"
    ),
    "tests/test_database_isolation.py#tables": (
        "reads the table list of a freshly created database to prove that "
        "it starts empty; it issues no write at all"
    ),
    "tests/test_database_log.py#_provoke": (
        "provokes a failure in order to read what the PostgreSQL server "
        "writes to its own log, which the listener cannot affect"
    ),
    "tests/test_ingest_and_matching.py#sessions": (
        "a synchronous SQLite engine for fill-matching fixtures; the "
        "matching logic under test raises no database errors"
    ),
    "tests/test_postgres.py#run": (
        "runs two concurrent transactions to observe MVCC behaviour; "
        "the serialisation failure it expects is the result"
    ),
    "tests/test_redaction_on_both_dialects.py#provoke": (
        "builds a genuine unredacted error with hide_parameters=False "
        "specifically to feed the redaction filter; sanitising it first "
        "would leave that module testing nothing"
    ),
    "tests/test_schema.py#test_enum_columns_carry_a_check_when_built_from_the_models": (
        "builds a schema from the models on a temporary SQLite file and "
        "reads the CHECK constraints back out of it; it asserts on DDL, "
        "never on a row"
    ),
    "tests/test_schema.py#test_an_invalid_vocabulary_value_is_refused_by_a_model_built_schema": (
        "writes a value the vocabulary forbids and expects the driver's "
        "own refusal; the raw error is the assertion"
    ),
    "tests/test_schema.py#test_a_stored_value_comes_back_aware": (
        "stores and re-reads one timestamp to show SQLite drops the zone "
        "and the type decorator puts it back; no failure path at all"
    ),
    "tests/test_schema.py#test_the_migration_produces_the_model_schema": (
        "compares a migrated schema against the models; it issues DDL "
        "and reads metadata, never application rows"
    ),
    "tests/test_whitelist_only.py#_provoke_raw": (
        "produces the raw driver exception that the whitelist is then "
        "asked to describe, which is this module's whole subject"
    ),
    "tests/test_statement_clock.py#_journal": (
        "the same short-lived builder as conftest.py#api, for the tests "
        "that make two syncs against one application; disposed before the "
        "application starts, which builds its own engine, listener included"
    ),
    "tests/test_statement_clock.py#_sync": (
        "the same short-lived builder as conftest.py#api: it creates the "
        "schema and triggers and is disposed before the application "
        "starts, and the engine the sync request uses is built by the "
        "application, listener included"
    ),
    "tests/conftest.py#api": (
        "a short-lived builder that creates the schema and triggers, "
        "then is disposed before the application starts; the engine the "
        "fixture's requests actually use is built by the application "
        "itself and does carry the listener"
    ),
}


def _all_sites() -> dict[str, bool]:
    found: dict[str, bool] = {}
    for directory in ("tests", "backend"):
        for path in sorted((REPO / directory).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            relative = path.relative_to(REPO).as_posix()
            for scope, _line, covered in engine_sites(
                path.read_text(encoding="utf-8")
            ):
                key = f"{relative}#{scope}"
                found[key] = found.get(key, False) or covered
    return found


def test_every_engine_is_covered_or_excused() -> None:
    """The enumeration. A new engine has to say which it is."""
    unaccounted = [
        key
        for key, covered in _all_sites().items()
        if not covered and key not in UNCOVERED_ON_PURPOSE
    ]
    assert not unaccounted, (
        f"these build a SQLAlchemy engine with no `handle_error` listener "
        f"and no recorded reason: {unaccounted}. An engine without it "
        f"raises the driver's own exception, and on PostgreSQL that "
        f"carries the row in its DETAIL line."
    )


def test_no_excuse_names_an_engine_that_is_gone() -> None:
    """An excuse outliving its engine reads like coverage."""
    sites = _all_sites()
    stale = sorted(key for key in UNCOVERED_ON_PURPOSE if key not in sites)
    assert not stale, f"these are excused and no longer exist: {stale}"


def test_no_excuse_covers_an_engine_that_now_installs() -> None:
    """And one that has since been covered should lose its excuse."""
    sites = _all_sites()
    redundant = sorted(
        key for key in UNCOVERED_ON_PURPOSE if sites.get(key) is True
    )
    assert not redundant, (
        f"these now install the listener and are still excused: {redundant}"
    )


def test_every_excuse_says_what_the_engine_is_for() -> None:
    for key, reason in UNCOVERED_ON_PURPOSE.items():
        assert len(reason.split()) >= 12, f"{key}'s reason is too thin: {reason}"


def test_the_application_engine_is_covered() -> None:
    """The one that matters, asserted by name rather than by count."""
    sites = _all_sites()
    key = "backend/ad_journal/db/session.py#create_engine"
    assert key in sites, "the application no longer builds its engine here"
    assert sites[key], (
        "the engine every request uses is built without the listener"
    )


def test_the_scanner_resolves_a_renamed_import() -> None:
    """The control, and the bug it is a control for.

    The first version matched the name at the call site against
    `BUILDERS`, so `create_engine as _create_engine` was invisible to
    it -- and that spelling is the one used by the site this module was
    written to examine. A scanner that cannot see the case it was built
    for reports a clean sweep.
    """
    renamed = (
        "from sqlalchemy import create_engine as _create_engine\n"
        "def build():\n"
        "    return _create_engine('sqlite://')\n"
    )
    sites = engine_sites(renamed)
    assert sites == [("build", 3, False)], sites

    covered = (
        "from sqlalchemy.ext.asyncio import create_async_engine\n"
        "from ad_journal.db import sanitise\n"
        "def build():\n"
        "    engine = create_async_engine('sqlite://')\n"
        "    sanitise.install(engine)\n"
        "    return engine\n"
    )
    assert engine_sites(covered) == [("build", 4, True)], engine_sites(covered)

    # The application's own wrapper is not a raw construction.
    wrapper = (
        "from ad_journal.db.session import create_engine\n"
        "def build():\n"
        "    return create_engine('sqlite://')\n"
    )
    assert engine_sites(wrapper) == [], engine_sites(wrapper)

    # An install elsewhere in the same file does not cover this one.
    elsewhere = (
        "from sqlalchemy import create_engine\n"
        "from ad_journal.db import sanitise\n"
        "def covered():\n"
        "    engine = create_engine('sqlite://')\n"
        "    sanitise.install(engine)\n"
        "    return engine\n"
        "def bare():\n"
        "    return create_engine('sqlite://')\n"
    )
    found = {scope: covered for scope, _line, covered in engine_sites(elsewhere)}
    assert found == {"covered": True, "bare": False}, found

    # And a mention in a comment is not a construction.
    commented = (
        "from sqlalchemy import create_engine\n"
        "def build():\n"
        "    # return create_engine('sqlite://')\n"
        "    return None\n"
    )
    assert engine_sites(commented) == [], engine_sites(commented)
