"""The files the application writes on its own stay in the repository's data/.

FLEX_STATEMENT_ARCHIVE, EXEC_ID_CAPTURE_PATH and EXEC_ID_VERDICT_PATH
default to `./data/...`, and were read against the working directory:
a server started from any other folder wrote a statement holding trades
and the account reference wherever that folder was, and a setting could
point them anywhere at all. Now a relative path is read against the
repository, and a path that resolves anywhere but below its data/
folder refuses the start. Empty still keeps nothing.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

import ad_journal.config as config
from ad_journal.config import ConfigurationError, DATA_PATH_SETTINGS, Settings, validate
from ad_journal.desktop.launcher import HOST, LauncherError, setup_logging, start_server, stop_server
from ad_journal.security import tokens
from ad_journal.security.dependencies import SESSION_COOKIE_NAME
from conftest import TEST_SESSION_SECRET, make_settings
from test_desktop import copy_of_the_app, free_port, server_env

DEFAULTS = {field: Settings.model_fields[field].default for field in DATA_PATH_SETTINGS}


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """A repository root of the test's own, its data/ the confinement root."""
    root = tmp_path / "repo"
    (root / "data").mkdir(parents=True)
    monkeypatch.setattr(config, "REPO_ROOT", root)
    monkeypatch.setattr(config, "DATA_ROOT", root / "data")
    return root


def test_the_defaults_are_under_data() -> None:
    assert all(value.startswith("./data/") for value in DEFAULTS.values())


def test_a_relative_path_is_read_against_the_repository_not_the_working_directory(
    repo, tmp_path, monkeypatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    settings = make_settings(**DEFAULTS)
    for field, default in DEFAULTS.items():
        assert Path(getattr(settings, field)) == (repo / default).resolve()
    validate(settings)


@pytest.mark.parametrize("field", list(DATA_PATH_SETTINGS))
@pytest.mark.parametrize(
    "where",
    ["outside", "repository-root", "climbs-out", "the-folder-itself"],
)
def test_a_path_outside_data_refuses_the_start(repo, tmp_path, field, where) -> None:
    value = {
        "outside": str(tmp_path / "elsewhere" / "kept.xml"),
        "repository-root": "./kept.xml",
        "climbs-out": "./data/../kept.xml",
        "the-folder-itself": "./data",
    }[where]
    with pytest.raises(ConfigurationError) as refused:
        validate(make_settings(**{field: value}))
    message = str(refused.value)
    assert DATA_PATH_SETTINGS[field] in message and "outside the repository's data/" in message
    # The message names the variable, never the value.
    assert value not in message and str(tmp_path) not in message


@pytest.mark.parametrize("field", list(DATA_PATH_SETTINGS))
def test_empty_still_keeps_nothing(repo, field) -> None:
    settings = make_settings(**{field: ""})
    assert getattr(settings, field) == ""
    validate(settings)


def test_a_nested_path_under_data_is_accepted(repo) -> None:
    settings = make_settings(flex_statement_archive="./data/kept/last_statement.xml")
    validate(settings)
    assert Path(settings.flex_statement_archive).parent == (repo / "data" / "kept").resolve()


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def _confined_env(work: Path) -> dict[str, str]:
    return {
        **server_env(work),
        "SESSION_SECRET": TEST_SESSION_SECRET,
        "FLEX_STATEMENT_ARCHIVE": DEFAULTS["flex_statement_archive"],
        "EXEC_ID_CAPTURE_PATH": DEFAULTS["exec_id_capture_path"],
        "EXEC_ID_VERDICT_PATH": DEFAULTS["exec_id_verdict_path"],
    }


def test_uvicorn_started_from_another_folder_writes_only_into_the_repositorys_data(tmp_path) -> None:
    """The real server, started where the repository is not, with the
    defaults as written. Asked to mark the exec-ID verdict seen, it
    rewrites the verdict in the repository's data/ -- read against the
    working directory it would have found nothing -- and the folder it
    was started from stays empty."""
    app = copy_of_the_app(tmp_path / "app")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    verdict = app / "data" / "exec_id_verdict.json"
    verdict.write_text(json.dumps({"verdict": "SAME", "final": True, "seen": False}), encoding="utf-8")

    setup_logging(tmp_path / "desktop.log")
    port = free_port()
    env = _confined_env(tmp_path)
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{(app / 'data' / 'journal.db').as_posix()}"
    process, _ = start_server(
        port, repo=app, cwd=elsewhere, python=Path(sys.executable), env=env,
        log_path=app / "data" / "server.log",
    )
    try:
        answered = httpx.post(
            f"http://{HOST}:{port}/api/sync/exec-ids/seen",
            cookies={SESSION_COOKIE_NAME: tokens.issue(TEST_SESSION_SECRET, 1)},
        )
        assert answered.status_code == 204
    finally:
        stop_server(process)

    assert json.loads(verdict.read_text(encoding="utf-8"))["seen"] is True
    assert _files(elsewhere) == []
    outside = [name for name in _files(tmp_path) if not name.startswith("app/") and name != "desktop.log"]
    assert outside == []


def test_uvicorn_refuses_to_start_with_a_path_outside_data(tmp_path) -> None:
    app = copy_of_the_app(tmp_path / "app")
    setup_logging(tmp_path / "desktop.log")
    env = {**_confined_env(tmp_path), "FLEX_STATEMENT_ARCHIVE": str(tmp_path / "loose" / "kept.xml")}
    with pytest.raises(LauncherError, match="stopped while starting"):
        start_server(
            free_port(), repo=app, cwd=tmp_path, python=Path(sys.executable), env=env,
            log_path=app / "data" / "server.log",
        )
    assert "FLEX_STATEMENT_ARCHIVE resolves outside" in (app / "data" / "server.log").read_text(
        encoding="utf-8", errors="replace"
    )
    assert not (tmp_path / "loose").exists()
