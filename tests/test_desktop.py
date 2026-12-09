"""The desktop launcher, the server it starts, and the Sync button's bridge.

The server is started for real here -- the same command, the same
hidden process -- against a throwaway database, and asked what it is
listening on. "Bound to 127.0.0.1" was a flag in a command line until
something read the socket table.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
import types
from pathlib import Path

import httpx
import psutil
import pytest

from ad_journal.db.enums import SyncErrorCode
from ad_journal.desktop import launcher
from ad_journal.desktop.bridge import Bridge
from ad_journal.api.routes.health import LAUNCH_NONCE_FILE, LAUNCH_NONCE_HEADER
from ad_journal.desktop.launcher import (
    HOST,
    LauncherError,
    answers_as_this_app,
    frontend_stale,
    healthy,
    server_command,
    setup_logging,
    start_server,
    stop_server,
)
from ad_journal.desktop.words import WORDS, describe
from ad_journal.security.dependencies import SESSION_COOKIE_NAME

REPO = Path(__file__).resolve().parent.parent
SECRET = "ZZ-DESKTOP-SYNC-SECRET-7f3a"
COOKIE = "ZZ-DESKTOP-SESSION-COOKIE-91c2"


def free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def server_env(tmp_path: Path) -> dict[str, str]:
    """The environment the test server runs in: nothing from a real .env.

    The process starts in tmp_path, where there is no .env, and every
    setting it needs is given here.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith(("IBKR_", "FLEX_"))}
    env.update(
        {
            "APP_ENV": "production",
            "ALLOW_INSECURE_LOCAL": "1",
            "SESSION_SECRET": "",
            "APP_PASSWORD_HASH": "",
            "SYNC_SECRET": "",
            "DATABASE_URL": f"sqlite+aiosqlite:///{(tmp_path / 'desktop.db').as_posix()}",
            "STATIC_ROOT": str(tmp_path / "no-frontend"),
            "FLEX_STATEMENT_ARCHIVE": "",
        }
    )
    return env


def copy_of_the_app(destination: Path) -> Path:
    """The application's code in a folder of its own, so a server started
    from it has its own data/ -- not the real one, which the suite must
    not write to, and not another test's."""
    shutil.copytree(
        REPO / "backend",
        destination / "backend",
        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
    )
    shutil.copy2(REPO / "alembic.ini", destination / "alembic.ini")
    (destination / "data").mkdir()
    return destination


@pytest.fixture
def app_copy(tmp_path) -> Path:
    return copy_of_the_app(tmp_path / "app")


@pytest.fixture
def server(tmp_path, app_copy):
    """A server started by the launcher, stopped afterwards whatever happens."""
    setup_logging(tmp_path / "desktop.log")
    port = free_port()
    process, reused = start_server(
        port,
        repo=app_copy,
        cwd=tmp_path,
        python=Path(sys.executable),
        env=server_env(tmp_path),
        log_path=tmp_path / "desktop-server.log",
    )
    try:
        yield port, process, reused
    finally:
        stop_server(process)


# ══════════════════════════════════════════════════════════════════════
#  The server
# ══════════════════════════════════════════════════════════════════════


def _listening(process: subprocess.Popen) -> list[str]:
    found = []
    for proc in [psutil.Process(process.pid), *psutil.Process(process.pid).children(recursive=True)]:
        found += [
            c.laddr.ip for c in proc.net_connections(kind="inet") if c.status == psutil.CONN_LISTEN
        ]
    return found


def _other_addresses() -> list[str]:
    """This machine's addresses that are not loopback, if it has any."""
    found = set()
    for addresses in psutil.net_if_addrs().values():
        for a in addresses:
            if a.family == socket.AF_INET and not a.address.startswith("127."):
                found.add(a.address)
    return sorted(found)


def test_the_server_listens_on_loopback_and_nowhere_else(server) -> None:
    port, process, reused = server
    assert process is not None and reused is False
    assert healthy(port)

    listening = _listening(process)
    assert listening, "the server process listens on nothing"
    assert set(listening) == {"127.0.0.1"}, listening

    # And from every other address this machine has, nothing answers.
    for address in _other_addresses():
        with socket.socket() as probe:
            probe.settimeout(1.0)
            assert probe.connect_ex((address, port)) != 0, address


def test_the_command_names_loopback_only() -> None:
    command = server_command(Path("python"), REPO, 8123)
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert "0.0.0.0" not in command and "::" not in command


def test_the_server_runs_without_a_window(monkeypatch, tmp_path) -> None:
    """CREATE_NO_WINDOW on Windows: no console flashes up beside the app."""
    seen = {}

    class Started:
        returncode = None

        def poll(self):
            return None

    def popen(command, **kwargs):
        seen.update(kwargs, command=command)
        return Started()

    monkeypatch.setattr(launcher, "answers_as_this_app", lambda port, nonce, timeout=1.0: "command" in seen)
    monkeypatch.setattr(launcher, "port_taken", lambda port: False)
    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    setup_logging(tmp_path / "desktop.log")
    start_server(9, repo=REPO, log_path=tmp_path / "server.log", data_dir=tmp_path / "data")
    if sys.platform == "win32":
        assert seen["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["command"][seen["command"].index("--host") + 1] == "127.0.0.1"


def test_a_running_server_is_reused_not_doubled(server, tmp_path, app_copy) -> None:
    port, process, _ = server
    again, reused = start_server(port, repo=app_copy, cwd=tmp_path, env=server_env(tmp_path))
    assert (again, reused) == (None, True)
    # Still the one process listening.
    owners = {
        c.pid for c in psutil.net_connections(kind="inet")
        if c.status == psutil.CONN_LISTEN and c.laddr.port == port
    }
    assert owners <= {process.pid, *(p.pid for p in psutil.Process(process.pid).children())}


def test_closing_stops_the_server_it_started(server) -> None:
    port, process, _ = server
    stop_server(process)
    assert process.poll() is not None
    assert not healthy(port)


def test_closing_leaves_a_reused_server_running(server) -> None:
    """A reused server is no process of the launcher's: nothing to stop."""
    port, _, _ = server
    stop_server(None)
    assert healthy(port)


def test_a_port_held_by_something_else_is_refused(tmp_path) -> None:
    setup_logging(tmp_path / "desktop.log")
    with socket.socket() as squatter:
        squatter.bind((HOST, 0))
        squatter.listen()
        port = squatter.getsockname()[1]
        with pytest.raises(LauncherError, match="not this app"):
            start_server(port, repo=REPO, cwd=tmp_path, env=server_env(tmp_path), data_dir=tmp_path / "data")


def test_the_launch_nonce_is_written_fresh_and_echoed_only_to_its_holder(server, app_copy) -> None:
    """The proof of identity: a nonce in this checkout's data/, echoed by
    the server only to a caller that sends it. Without it, /healthz says
    what it always said and nothing more."""
    port, _, _ = server
    nonce = (app_copy / "data" / LAUNCH_NONCE_FILE).read_text(encoding="ascii")
    assert len(nonce) == 32
    assert answers_as_this_app(port, nonce)

    plain = httpx.get(f"http://{HOST}:{port}/healthz")
    assert plain.json() == {"status": "ok"} and LAUNCH_NONCE_HEADER not in plain.headers
    wrong = httpx.get(f"http://{HOST}:{port}/healthz", headers={LAUNCH_NONCE_HEADER: "0" * 32})
    assert LAUNCH_NONCE_HEADER not in wrong.headers
    assert not answers_as_this_app(port, "0" * 32)


def test_this_app_from_another_folder_is_not_reused(server, tmp_path) -> None:
    """The same application on the port, from another checkout: it reads
    its own data/, never echoes this launch's nonce, and is refused like
    anything else holding the port."""
    port, _, _ = server
    other = copy_of_the_app(tmp_path / "other")
    setup_logging(tmp_path / "desktop.log")
    with pytest.raises(LauncherError, match="not this app"):
        start_server(port, repo=other, cwd=tmp_path, env=server_env(tmp_path))


def test_something_that_copies_the_health_answer_is_refused(tmp_path) -> None:
    """`{"status": "ok"}` from /healthz is not proof: anything can say it."""

    class Impostor(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status": "ok"}'
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    impostor = ThreadingHTTPServer((HOST, 0), Impostor)
    threading.Thread(target=impostor.serve_forever, daemon=True).start()
    try:
        port = impostor.server_address[1]
        assert healthy(port)
        setup_logging(tmp_path / "desktop.log")
        with pytest.raises(LauncherError, match="not this app"):
            start_server(port, repo=REPO, cwd=tmp_path, env=server_env(tmp_path), data_dir=tmp_path / "data")
    finally:
        impostor.shutdown()
        impostor.server_close()


def test_a_server_that_dies_starting_is_reported(tmp_path) -> None:
    """A database URL nothing can open: the process exits, and it is said so."""
    setup_logging(tmp_path / "desktop.log")
    env = {**server_env(tmp_path), "DATABASE_URL": "not-a-database-url"}
    with pytest.raises(LauncherError, match="stopped while starting"):
        start_server(
            free_port(),
            repo=copy_of_the_app(tmp_path / "app"),
            cwd=tmp_path,
            python=Path(sys.executable),
            env=env,
            log_path=tmp_path / "server.log",
        )


# ══════════════════════════════════════════════════════════════════════
#  The frontend is rebuilt when its sources are newer
# ══════════════════════════════════════════════════════════════════════


def _tree(tmp_path: Path, source_at: float, built_at: float | None) -> Path:
    src = tmp_path / "frontend" / "src" / "views"
    src.mkdir(parents=True)
    (src / "Trades.jsx").write_text("x")
    os.utime(src / "Trades.jsx", (source_at, source_at))
    if built_at is not None:
        dist = tmp_path / "frontend" / "dist"
        dist.mkdir(parents=True)
        (dist / "index.html").write_text("x")
        os.utime(dist / "index.html", (built_at, built_at))
    return tmp_path


def test_dist_older_than_a_source_is_stale(tmp_path) -> None:
    assert frontend_stale(_tree(tmp_path, source_at=2_000_000, built_at=1_000_000))


def test_dist_newer_than_every_source_is_not(tmp_path) -> None:
    assert not frontend_stale(_tree(tmp_path, source_at=1_000_000, built_at=2_000_000))


def test_no_dist_is_stale(tmp_path) -> None:
    assert frontend_stale(_tree(tmp_path, source_at=1_000_000, built_at=None))


def test_a_stale_build_without_npm_is_logged_and_served(monkeypatch, tmp_path) -> None:
    setup_logging(tmp_path / "desktop.log")
    monkeypatch.setattr(launcher.shutil, "which", lambda name: None)
    assert launcher.rebuild_frontend(tmp_path) is False
    assert "npm is not on PATH" in (tmp_path / "desktop.log").read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════
#  The Sync button, in words
# ══════════════════════════════════════════════════════════════════════


def test_every_sync_outcome_has_words() -> None:
    codes = {code.value for code in SyncErrorCode} - {SyncErrorCode.NONE.value}
    assert codes == set(WORDS), sorted(codes ^ set(WORDS))
    for code in codes:
        said = describe(200, {"status": "failed", "error_code": code})
        assert said["ok"] is False and said["title"] and said["detail"]
        assert code not in said["title"]  # words, not the identifier


def test_a_rejected_token_says_what_to_do_about_the_ip_address() -> None:
    said = describe(200, {"status": "failed", "error_code": "auth_rejected"})
    assert "IP address" in said["detail"]
    assert "Client Portal" in said["detail"]
    assert "IBKR_FLEX_TOKEN" in said["detail"]


def test_a_cached_refusal_says_to_sync_tomorrow() -> None:
    said = describe(200, {"status": "failed", "error_code": "statement_cached"})
    assert "tomorrow" in said["detail"]


def test_the_servers_explanation_leads_the_detail() -> None:
    said = describe(
        200,
        {"status": "failed", "error_code": "statement_cached", "explanation": "Run 7 asked first."},
    )
    assert said["detail"].startswith("Run 7 asked first.")


def test_a_success_is_counted_in_words() -> None:
    said = describe(
        200,
        {"status": "ok", "error_code": "none", "executions_new": 1, "trades_rebuilt": 3,
         "intents_sealed": 2, "skipped_unreadable": 0, "ambiguous": 1},
    )
    assert said["ok"] and said["title"] == "Synced: 1 new fill, 3 trades rebuilt."
    assert "2 intents sealed" in said["detail"] and "1 trade needs attention" in said["detail"]
    nothing = describe(200, {"status": "ok", "executions_new": 0})
    assert nothing["title"] == "Synced. Nothing new since the last sync."


def test_signed_out_and_a_refused_secret_are_named() -> None:
    assert describe(401, {"error": {"code": "unauthenticated"}})["title"] == "You are signed out."
    assert "SYNC_SECRET" in describe(403, {"error": {"code": "forbidden"}})["detail"]
    # A server started with no SYNC_SECRET refuses every sync: said so,
    # found in the desktop window against such a server.
    unset = describe(503, {"error": {"code": "sync_not_configured"}})
    assert unset["title"] == "The sync is not configured on this server."
    assert "SYNC_SECRET" in unset["detail"]


# ══════════════════════════════════════════════════════════════════════
#  The bridge
# ══════════════════════════════════════════════════════════════════════


class Window:
    """What the bridge reads from a pywebview window: where it is, and its
    cookies."""

    def __init__(self, url: str = "http://127.0.0.1:9/") -> None:
        self.url = url

    def get_current_url(self):
        return self.url

    def get_cookies(self):
        cookie = SimpleCookie()
        cookie[SESSION_COOKIE_NAME] = COOKIE
        other = SimpleCookie()
        other["unrelated"] = "x"
        return [other, cookie]


def bridge_over(handler, tmp_path: Path) -> Bridge:
    log = setup_logging(tmp_path / "desktop.log")
    # Positional: the sync secret is read through a function, never held as a value.
    bridge = Bridge("http://127.0.0.1:9", lambda: SECRET, 90, log)
    bridge._attach(Window())
    bridge._transport = httpx.MockTransport(handler)
    return bridge


def test_the_page_sees_three_methods_and_no_secret(tmp_path) -> None:
    """pywebview exposes every public attribute, walking into objects."""
    bridge = bridge_over(lambda request: httpx.Response(200), tmp_path)
    public = sorted(name for name in dir(bridge) if not name.startswith("_"))
    assert public == ["auto_sync", "last_result", "sync"]


def test_sync_sends_the_secret_and_the_session_and_logs_neither(tmp_path) -> None:
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200, json={"status": "failed", "error_code": "auth_rejected", "explanation": None}
        )

    said = bridge_over(handler, tmp_path).sync()
    # It has the journal take in the capture, asks whether today's sync
    # has run, runs it, and asks where the TWS fills stand.
    ingest, status, request, confirmation = sent
    assert (ingest.method, ingest.url.path) == ("POST", "/api/sync/tws")
    assert (status.method, status.url.path) == ("GET", "/api/sync/status")
    assert (request.method, request.url.path) == ("POST", "/api/sync/flex")
    assert (confirmation.method, confirmation.url.path) == ("GET", "/api/sync/confirmation")
    assert request.headers["X-Sync-Secret"] == ingest.headers["X-Sync-Secret"] == SECRET
    assert "X-Sync-Secret" not in status.headers and "X-Sync-Secret" not in confirmation.headers
    assert f"{SESSION_COOKIE_NAME}={COOKIE}" in request.headers["cookie"]
    assert "unrelated" not in request.headers["cookie"]
    assert said["code"] == "auth_rejected" and said["tone"] == "bad"
    assert said["sections"][1]["lines"][0]["text"] == "Refused: IBKR refused the Flex token."

    written = (tmp_path / "desktop.log").read_text(encoding="utf-8")
    assert "auth_rejected" in written  # it did log
    assert SECRET not in written and COOKIE not in written
    assert SECRET not in json.dumps(said) and COOKIE not in json.dumps(said)


def test_auto_sync_asks_first_and_syncs_only_when_due(tmp_path) -> None:
    for due, expect_posts in ((False, 0), (True, 1)):
        posts = []

        def handler(request: httpx.Request, due=due, posts=posts) -> httpx.Response:
            if request.url.path == "/api/sync/status":
                return httpx.Response(
                    200,
                    json={"auto_sync_due": due, "auto_sync_reason": "due" if due else "ran_today"},
                )
            if request.url.path == "/api/sync/flex":
                posts.append(request)
            return httpx.Response(200, json={"status": "ok", "executions_new": 0})

        said = bridge_over(handler, tmp_path).auto_sync()
        assert len(posts) == expect_posts
        assert (said is None) is (not due)
        if due:
            assert said["title"].startswith("On opening: ")


def test_a_server_that_does_not_answer_is_said_in_words(tmp_path) -> None:
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    said = bridge_over(handler, tmp_path).sync()
    assert said["ok"] is False and said["tone"] == "bad"
    flex = said["sections"][1]["lines"][0]["text"]
    assert flex == "Refused: The app's server did not answer."
    assert "ConnectError" in (tmp_path / "desktop.log").read_text(encoding="utf-8")


def test_the_launcher_log_is_its_own_and_bounded(tmp_path) -> None:
    log = setup_logging(tmp_path / "desktop.log")
    handler = log.handlers[0]
    assert isinstance(handler, logging.handlers.RotatingFileHandler)
    assert handler.maxBytes and handler.backupCount
    assert log.propagate is False  # never into the server's or a test's log


def test_the_icon_is_the_ad_mark_at_every_shell_size(tmp_path) -> None:
    from PIL import Image

    from ad_journal.desktop.icon import SIZES, ensure_icon

    path = ensure_icon(tmp_path / "ad-journal.ico")
    with Image.open(path) as ico:
        assert set(ico.info["sizes"]) == set(SIZES)
    # Drawn once, then left alone.
    stamp = path.stat().st_mtime_ns
    assert ensure_icon(path) == path and path.stat().st_mtime_ns == stamp


def test_a_server_it_starts_runs_on_a_migrated_database(tmp_path, monkeypatch) -> None:
    """`alembic upgrade head`, hidden, before the server it starts; and a
    migration that fails stops the launch with words."""
    from ad_journal.desktop import launcher

    order: list[str] = []

    def run(command, **kwargs):
        order.append(" ".join(command[1:]))
        assert kwargs["creationflags"] == launcher._no_window()
        return types.SimpleNamespace(returncode=run.code)

    class Started:
        def __init__(self, command, **kwargs):
            order.append("server")

        def poll(self):
            return None

    run.code = 0
    answers = iter([False, True])
    monkeypatch.setattr(launcher, "answers_as_this_app", lambda port, nonce, timeout=1.0: next(answers))
    monkeypatch.setattr(launcher, "port_taken", lambda port: False)
    monkeypatch.setattr(launcher.subprocess, "run", run)
    monkeypatch.setattr(launcher.subprocess, "Popen", Started)
    launcher.start_server(8999, repo=tmp_path, python=Path("py"), log_path=tmp_path / "s.log", migrate=True)
    assert order == ["-m alembic upgrade head", "server"]

    run.code = 1
    order.clear()
    monkeypatch.setattr(launcher, "answers_as_this_app", lambda port, nonce, timeout=1.0: False)
    with pytest.raises(launcher.LauncherError, match="brought up to date"):
        launcher.start_server(8999, repo=tmp_path, python=Path("py"), log_path=tmp_path / "s.log", migrate=True)
    assert order == ["-m alembic upgrade head"]


class Lost:
    """A window that cannot say where it is."""

    def get_current_url(self):
        raise RuntimeError("no address")

    def get_cookies(self):
        return []


@pytest.mark.parametrize(
    "window",
    [
        None,
        Window("https://elsewhere.example/"),
        Window("http://127.0.0.1:9999/"),
        Window("http://localhost:9/"),
        Window("https://127.0.0.1:9/"),
        Window("file:///page.html"),
        Window(""),
        Lost(),
    ],
    ids=["no-window", "other-site", "other-port", "other-host-name", "other-scheme", "file", "blank", "unreadable"],
)
def test_the_bridge_answers_only_the_apps_own_page(tmp_path, window) -> None:
    """Each method the page may call answers nothing, and asks the server
    nothing, unless the window is on the app's own base URL."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={"auto_sync_due": True, "flex_due": True})

    bridge = bridge_over(handler, tmp_path)
    bridge._result_path = tmp_path / "last.json"
    bridge._result_path.write_text('{"title": "kept"}', encoding="utf-8")
    bridge._attach(window)
    assert bridge.sync() is None
    assert bridge.auto_sync() is None
    assert bridge.last_result() is None
    assert asked == []


def test_the_bridge_answers_its_own_page_at_any_path(tmp_path) -> None:
    bridge = bridge_over(lambda request: httpx.Response(200, json={}), tmp_path)
    bridge._result_path = tmp_path / "last.json"
    bridge._result_path.write_text('{"title": "kept"}', encoding="utf-8")
    bridge._attach(Window("http://127.0.0.1:9/trades?day=2031-03-13#top"))
    assert bridge.last_result() == {"title": "kept"}
