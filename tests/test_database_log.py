"""The database keeps a log of its own, and nobody had looked at it.

Six rounds hardened this application's log: the redaction filter, the
`hide_parameters` setting, the driver-error whitelist, the migration
excepthook. All of it is about what the *application* writes.

PostgreSQL writes its own log, and stock settings put the row in it.
Reproduced against a real server:

    ERROR:  new row for relation "playbooks" violates check constraint
            "ck_playbooks_hue_index_non_negative"
    DETAIL:  Failing row contains (1, CANARYROWVALUE, 99).

Not a provoked path. The 409 conflict path -- the one
`test_api_postgres.py` exercises with sixteen concurrent requests --
writes the playbook name to that log once per conflict.

Two settings fix it, and they are the same policy `sanitise.py` applies
to exceptions: keep the constraint name, drop the values.

    log_error_verbosity=terse      -- no DETAIL, HINT or CONTEXT lines
    log_min_error_statement=panic  -- no statement text for an ERROR

The lesson generalises past this file: we kept auditing the component
we had been auditing. Anything the deployment starts has a log, and
none of the others had been read either.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine

import dialects
from hostile import CANARY
from reading import command_arguments as _command_arguments

REPO = Path(__file__).resolve().parent.parent

# Letters and digits only. The value has to survive a round trip
# through a VARCHAR and be findable in a log file whose encoding is the
# server's, so the hostile shapes are the wrong tool here -- what is
# under test is whether the value reaches the file at all.
ROW_CANARY = "CANARYROWVALUE" + CANARY[-4:].encode("ascii", "ignore").decode() or "CANARYROWVALUE"

SETTINGS = {
    "log_error_verbosity": "terse",
    "log_min_error_statement": "panic",
}


def _server_log() -> Path | None:
    """The file the temporary server writes to, if it has started."""
    directory = dialects._SERVER_DIRECTORY
    if directory is None:
        return None
    candidate = Path(str(directory)) / "log"
    return candidate if candidate.is_file() else None


async def _provoke(url: str, *, applied: bool, value: str) -> None:
    """A CHECK violation, with or without the settings applied."""
    engine = create_async_engine(url, future=True)
    try:
        async with engine.begin() as connection:
            if applied:
                for name, setting in SETTINGS.items():
                    await connection.execute(
                        sqlalchemy.text(f"SET {name} = {setting}")
                    )
            await connection.execute(
                sqlalchemy.text("DROP TABLE IF EXISTS logprobe CASCADE")
            )
            await connection.execute(
                sqlalchemy.text(
                    "CREATE TABLE logprobe (id INT PRIMARY KEY, "
                    "n VARCHAR(120), k INT CONSTRAINT ck_logprobe "
                    "CHECK (k BETWEEN 1 AND 5))"
                )
            )
        try:
            async with engine.begin() as connection:
                if applied:
                    for name, setting in SETTINGS.items():
                        await connection.execute(
                            sqlalchemy.text(f"SET {name} = {setting}")
                        )
                await connection.execute(
                    sqlalchemy.text("INSERT INTO logprobe VALUES (1, :n, 99)"),
                    {"n": value},
                )
        except Exception:  # noqa: BLE001 -- the failure is the point
            pass
    finally:
        await engine.dispose()


@pytest.fixture
def postgres_url() -> str:
    url = dialects._postgres_url()
    if url is None:
        pytest.skip(
            "No PostgreSQL available, so the database's own log is NOT "
            "being checked. Set AD_JOURNAL_TEST_POSTGRES_URL or install "
            "the postgres extra."
        )
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _log_text() -> str:
    log = _server_log()
    if log is None:
        pytest.skip(
            "the test server writes no log file here, so what the database "
            "records cannot be read -- this check is NOT running"
        )
    return log.read_text(encoding="utf-8", errors="replace")


def test_the_defaults_really_do_write_the_row(postgres_url) -> None:
    """The control, and the finding.

    Without this the test below could pass because nothing was logged
    at all, which would say nothing about the settings.
    """
    value = ROW_CANARY + "DEFAULTS"
    before = _log_text()
    asyncio.run(_provoke(postgres_url, applied=False, value=value))
    after = _log_text()

    added = after[len(before):] if after.startswith(before) else after
    assert "ck_logprobe" in added, (
        "the violation was not logged at all, so this module is not "
        f"reading the log the server writes:\n{added[-1500:]}"
    )
    assert value in added, (
        "PostgreSQL no longer writes the failing row with stock settings, "
        "so the finding this module exists for is fixed upstream and the "
        f"notes here are stale:\n{added[-1500:]}"
    )


def test_the_settings_keep_the_row_out_of_the_log(postgres_url) -> None:
    """The fix, measured the same way."""
    value = ROW_CANARY + "APPLIED"
    before = _log_text()
    asyncio.run(_provoke(postgres_url, applied=True, value=value))
    after = _log_text()

    added = after[len(before):] if after.startswith(before) else after
    assert value not in added, (
        f"the row reached the database's own log with "
        f"{SETTINGS} applied:\n{added[-1500:]}"
    )
    assert "Failing row contains" not in added, added[-1500:]


def test_the_constraint_name_still_reaches_the_log(postgres_url) -> None:
    """Keep the name, drop the values -- the same policy as sanitise.py.

    A setting that silenced the log entirely would pass the test above
    and leave an operator with nothing.
    """
    value = ROW_CANARY + "NAMED"
    before = _log_text()
    asyncio.run(_provoke(postgres_url, applied=True, value=value))
    after = _log_text()

    added = after[len(before):] if after.startswith(before) else after
    assert "ck_logprobe" in added, (
        f"the constraint name is gone from the log as well, so an operator "
        f"has nothing to act on:\n{added[-1500:]}"
    )
    assert "ERROR" in added


# ══════════════════════════════════════════════════════════════════════
#  The settings are the ones the deployment actually starts with
# ══════════════════════════════════════════════════════════════════════


def compose_text() -> str:
    """The compose file as text.

    Read rather than parsed: `pyyaml` is a transitive entry in the lock
    and not a declared dependency of this project, and every other test
    that looks at this file reads it the same way. A test depending on a
    library nobody declared is a test that breaks when something
    unrelated stops pulling it in.
    """
    return (REPO / "docker-compose.yml").read_text(encoding="utf-8")


def service_blocks() -> dict[str, str]:
    """Each top-level service and the text of its block."""
    text = compose_text()
    body = text[text.index("\nservices:") + len("\nservices:") :]
    blocks: dict[str, str] = {}
    current: str | None = None
    collected: list[str] = []
    for line in body.splitlines():
        if line and not line[0].isspace() and not line.startswith("#"):
            break  # a new top-level key, such as `volumes:`
        stripped = line.strip()
        is_service = (
            line.startswith("  ")
            and not line.startswith("   ")
            and stripped.endswith(":")
            and not stripped.startswith("#")
        )
        if is_service:
            if current:
                blocks[current] = "\n".join(collected)
            current, collected = stripped[:-1], []
        elif current:
            collected.append(line)
    if current:
        blocks[current] = "\n".join(collected)
    return blocks


def command_arguments(service: str) -> list[str]:
    """The `command:` items for a service, comments stripped.

    Delegates to `reading.command_arguments`, which is the one
    implementation. This module had its own copy, and two copies of a
    rule are two rules -- the second being the one nobody maintains.
    """
    return _command_arguments(service_blocks()[service])


def test_the_compose_file_starts_the_database_with_those_settings() -> None:
    """Measuring a setting nothing applies is measuring nothing."""
    command = " ".join(command_arguments("db"))
    for name, setting in SETTINGS.items():
        assert f"{name}={setting}" in command, (
            f"the compose file does not start the database with "
            f"{name}={setting}, so the tests above describe a server "
            f"nobody runs: {command!r}"
        )


def test_the_check_reads_the_command_and_not_the_comment() -> None:
    """The control for the check above.

    The comment beside these settings names them, so a check over the
    whole block is satisfied by the explanation rather than by the
    configuration. That is the Dockerfile lesson from an earlier round,
    in a different file.
    """
    arguments = command_arguments("db")
    assert arguments, "no command arguments were found at all"
    assert not any(argument.startswith("#") for argument in arguments)

    block = service_blocks()["db"]
    assert "log_error_verbosity" in block.split("command:")[0], (
        "the comment no longer mentions the setting, so this control is "
        "not demonstrating the confusion it exists for"
    )
    assert "log_error_verbosity=terse" in " ".join(arguments)


def test_every_service_bounds_its_log() -> None:
    """An unbounded log is a disk that fills.

    json-file is Docker's default driver and its default is no limit.
    """
    for name, block in service_blocks().items():
        assert "logging:" in block, f"{name} declares no logging options"
        assert "max-size:" in block, f"{name} has no log size bound"
        assert "max-file:" in block, f"{name} has no log file count bound"


def test_no_service_in_the_deployment_is_unaccounted_for() -> None:
    """The general question, asked once and answered here.

    Anything the deployment starts has a log. This one names every
    service and what was decided about its log, so adding a service
    without thinking about its log fails rather than passing quietly.
    """
    accounted = {
        "db": (
            "PostgreSQL's own log. Stock settings write the failing row; "
            "terse verbosity and a panic-level statement threshold keep the "
            "constraint name and drop the values."
        ),
        "api": (
            "This application's log, which six rounds of work are about: "
            "the redaction filter, hide_parameters, the driver whitelist "
            "and the process-wide excepthooks."
        ),
    }
    services = set(service_blocks())
    unaccounted = sorted(services - set(accounted))
    assert not unaccounted, (
        f"these services are started by the deployment and nothing here "
        f"says what their log contains: {unaccounted}. Six rounds went by "
        f"with the database's log unread; the way that does not repeat is "
        f"to name every log at the point a service is added."
    )
