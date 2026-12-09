"""The desktop app: the existing server in a native window.

    python -m ad_journal.desktop [--port 8000]    (pythonw.exe: no console)

One launcher, in order:

1. rebuilds frontend/dist when any of its sources is newer than it;
2. writes a fresh nonce to data/, and reuses a server on 127.0.0.1:PORT
   only if it echoes that nonce from /healthz -- proof that it is this
   application, run from this repository; anything else on the port is
   refused. Otherwise it starts uvicorn from the project's .venv with no
   console window, bound to 127.0.0.1 and nothing else, and waits for
   the same echo;
3. opens a pywebview window on it, with a bridge the page can ask to
   sync (see `bridge`);
4. while the window is open, captures TWS's fills when TWS is running,
   quietly, and has the server write them into the journal as
   provisional (see `capture` and flex.provisional);
5. stops the server when the window closes -- the one it started, never
   one it found running.

Its own log is data/desktop.log, and the server it starts writes to
data/desktop-server.log. Neither ever holds a configuration value: the
launcher logs what it did and the class of anything that failed, and
the server's log is the application's, redacted as it always is.
Enforced by tests/test_desktop.py.
"""

from __future__ import annotations

import argparse
import hmac
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx

from ad_journal.api.routes.health import LAUNCH_NONCE_FILE, LAUNCH_NONCE_HEADER

HOST = "127.0.0.1"
DEFAULT_PORT = 8000
REPO = Path(__file__).resolve().parents[3]
TITLE = "AD Journal"
# What the taskbar groups the window under, instead of under Python.
APP_ID = "ADJournal.Desktop"
# How often the open window captures TWS's fills (desktop.capture).
CAPTURE_EVERY_SECONDS = 15 * 60
# What the page hears when a capture has been ingested (frontend/src/App.jsx).
CAPTURE_EVENT_JS = "window.dispatchEvent(new Event('tws-capture'))"

# The frontend's sources: a change to any of these makes dist stale.
FRONTEND_SOURCES = ("src", "index.html", "package.json", "package-lock.json", "vite.config.js")

log = logging.getLogger("ad_journal.desktop")


class LauncherError(Exception):
    """A reason the window cannot open, in words meant for the person."""


# ── logging ─────────────────────────────────────────────────────────────


def setup_logging(path: Path) -> logging.Logger:
    """The launcher's own log, bounded: three files of a megabyte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.handlers[:] = [handler]
    log.setLevel(logging.INFO)
    log.propagate = False
    return log


# ── the frontend ────────────────────────────────────────────────────────


def _newest(path: Path) -> float:
    if path.is_file():
        return path.stat().st_mtime
    if path.is_dir():
        return max((p.stat().st_mtime for p in path.rglob("*") if p.is_file()), default=0.0)
    return 0.0


def frontend_stale(repo: Path) -> bool:
    """True when dist is missing or any source is newer than its index.html."""
    built = repo / "frontend" / "dist" / "index.html"
    if not built.is_file():
        return True
    built_at = built.stat().st_mtime
    return any(_newest(repo / "frontend" / name) > built_at for name in FRONTEND_SOURCES)


def rebuild_frontend(repo: Path) -> bool:
    """`npm run build`, hidden. Logs the outcome, never the output."""
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if npm is None:
        log.warning("frontend is stale but npm is not on PATH; serving the old build")
        return False
    log.info("frontend sources are newer than dist; rebuilding")
    started = time.monotonic()
    try:
        done = subprocess.run(
            [npm, "run", "build"],
            cwd=repo / "frontend",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_no_window(),
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("frontend rebuild could not run: %s", type(exc).__name__)
        return False
    log.info(
        "frontend rebuild exited %s after %.1f s", done.returncode, time.monotonic() - started
    )
    return done.returncode == 0


# ── the server ──────────────────────────────────────────────────────────


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def venv_python(repo: Path) -> Path:
    """The project's .venv interpreter -- the console one, run hidden.

    pythonw.exe would need no hiding, but it has no stdout to hand the
    server's log to; python.exe with CREATE_NO_WINDOW has both.
    """
    for candidate in (
        repo / ".venv" / "Scripts" / "python.exe",
        repo / ".venv" / "bin" / "python",
    ):
        if candidate.is_file():
            return candidate
    current = Path(sys.executable)
    if current.name.lower() == "pythonw.exe":
        console = current.with_name("python.exe")
        if console.is_file():
            return console
    return current


def server_command(python: Path, repo: Path, port: int) -> list[str]:
    """uvicorn on 127.0.0.1 only. Never 0.0.0.0, never a hostname."""
    return [
        str(python),
        "-m",
        "uvicorn",
        "ad_journal.main:create_app",
        "--factory",
        "--app-dir",
        str(repo / "backend"),
        "--host",
        HOST,
        "--port",
        str(int(port)),
    ]


def healthy(port: int, timeout: float = 1.0) -> bool:
    """Whether this application answers /healthz on 127.0.0.1:port."""
    try:
        response = httpx.get(f"http://{HOST}:{port}/healthz", timeout=timeout)
    except httpx.HTTPError:
        return False
    try:
        return response.status_code == 200 and response.json() == {"status": "ok"}
    except ValueError:
        return False


def write_launch_nonce(data_dir: Path) -> str:
    """A fresh nonce in data/, for the server to echo. New at every
    launch, so a server that answers with it has read this repository's
    data/ folder since this launcher started."""
    nonce = secrets.token_hex(16)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / LAUNCH_NONCE_FILE).write_text(nonce, encoding="ascii")
    return nonce


def answers_as_this_app(port: int, nonce: str, timeout: float = 1.0) -> bool:
    """Whether the server on 127.0.0.1:port echoes this launch's nonce.

    /healthz answering `{"status": "ok"}` proves only that something
    shaped like this application is listening -- another checkout of it,
    or anything that copies the reply. The echo proves it reads the
    nonce this launcher just wrote.
    """
    try:
        response = httpx.get(
            f"http://{HOST}:{port}/healthz",
            headers={LAUNCH_NONCE_HEADER: nonce},
            timeout=timeout,
        )
    except httpx.HTTPError:
        return False
    echoed = response.headers.get(LAUNCH_NONCE_HEADER, "")
    return response.status_code == 200 and hmac.compare_digest(echoed.encode(), nonce.encode())


def port_taken(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((HOST, port)) == 0


def start_server(
    port: int,
    *,
    repo: Path = REPO,
    cwd: Path | None = None,
    python: Path | None = None,
    env: dict[str, str] | None = None,
    log_path: Path | None = None,
    wait_seconds: float = 60.0,
    migrate: bool = False,
    data_dir: Path | None = None,
) -> tuple[subprocess.Popen | None, bool]:
    """(the process started, or None; whether a running server was reused).

    A server that echoes this launch's nonce is reused, whoever started
    it, so opening the app twice does not start two. Anything else on
    the port -- another program, or this application from another
    folder -- is refused rather than shared.
    """
    nonce = write_launch_nonce(data_dir or repo / "data")
    if answers_as_this_app(port, nonce):
        log.info("reusing the server already running on %s:%s", HOST, port)
        return None, True
    if port_taken(port):
        raise LauncherError(
            f"Port {port} on {HOST} is in use by something that is not this app. "
            "Close it, or start the app with --port and another port."
        )

    if migrate:
        migrate_database(python or venv_python(repo), cwd or repo)
    command = server_command(python or venv_python(repo), repo, port)
    out_path = log_path or (repo / "data" / "desktop-server.log")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    log.info("starting the server on %s:%s", HOST, port)
    with open(out_path, "ab") as out:
        process = subprocess.Popen(
            command,
            cwd=cwd or repo,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=_no_window(),
        )

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log.warning("the server exited with %s before answering", process.returncode)
            raise LauncherError(
                "The server stopped while starting. data/desktop-server.log says why."
            )
        if answers_as_this_app(port, nonce):
            log.info("server up after %.1f s", wait_seconds - (deadline - time.monotonic()))
            return process, False
        time.sleep(0.25)
    stop_server(process)
    raise LauncherError(f"The server did not answer within {wait_seconds:.0f} seconds.")


def migrate_database(python: Path, cwd: Path) -> None:
    """`alembic upgrade head`, hidden, before the server it starts.

    The schema grows by additive migrations; a server started on code
    newer than the database would fail on its first query. A server
    found already running is reused as it is, migrated or not. Logs the
    exit code, never the output, which can name the database.
    """
    try:
        done = subprocess.run(
            [str(python), "-m", "alembic", "upgrade", "head"],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_no_window(),
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("database migration could not run: %s", type(exc).__name__)
        raise LauncherError("The database could not be brought up to date.") from None
    log.info("database migration exited %s", done.returncode)
    if done.returncode != 0:
        raise LauncherError(
            "The database could not be brought up to date. Run "
            "'python -m alembic upgrade head' in the project folder to see why."
        )


def stop_server(process: subprocess.Popen | None) -> None:
    """Stop the server this launcher started; a reused one is None here."""
    if process is None or process.poll() is not None:
        return
    log.info("stopping the server")
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)
    log.info("server stopped")


# ── the window ──────────────────────────────────────────────────────────


def _set_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


def _show_error(message: str) -> None:
    """A launcher started without a console still has to say why it stopped."""
    log.error("not opening: %s", message)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x10)
            return
        except (AttributeError, OSError):
            pass
    print(message, file=sys.stderr)


def _window_icon(window, icon: Path | None) -> None:
    """Put the AD mark on the window and its taskbar button (WinForms)."""
    if icon is None or not icon.is_file():
        return
    try:
        from System.Drawing import Icon  # pythonnet, present with pywebview on Windows

        window.native.Icon = Icon(str(icon))
    except Exception as exc:  # cosmetic; the class only
        log.info("window icon not set: %s", type(exc).__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ad_journal.desktop")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    port = parser.parse_args(argv).port
    os.chdir(REPO)
    setup_logging(REPO / "data" / "desktop.log")
    log.info("launcher started")

    if frontend_stale(REPO):
        rebuild_frontend(REPO)

    from ad_journal.desktop.icon import ensure_icon

    icon = ensure_icon(REPO / "data" / "ad-journal.ico")

    closing = threading.Event()
    try:
        process, _reused = start_server(port, migrate=True)
    except LauncherError as problem:
        _show_error(str(problem))
        return 1

    try:
        import webview

        from ad_journal.config import get_settings
        from ad_journal.desktop.bridge import Bridge

        settings = get_settings()
        capturer = make_capturer(settings)
        bridge = Bridge(
            f"http://{HOST}:{port}",
            secret=lambda: settings.sync_secret.get_secret_value(),
            backoff_max_seconds=settings.flex_backoff_max_seconds,
            log=log,
            capture=capturer.run_report if capturer else None,
            result_path=REPO / "data" / "last_sync_result.json",
        )
        _set_app_id()
        window = webview.create_window(
            TITLE,
            f"http://{HOST}:{port}/",
            js_api=bridge,
            width=1440,
            height=920,
            min_size=(900, 600),
        )
        bridge._attach(window)
        window.events.shown += lambda: _window_icon(window, icon)
        if capturer is not None:

            def captured() -> None:
                # Into the journal, provisional; then the page reloads.
                bridge._ingest_capture()
                window.evaluate_js(CAPTURE_EVENT_JS)

            capturer.on_captured(captured)
            capturer.every(CAPTURE_EVERY_SECONDS, closing)
        # Not private: the session cookie and the theme survive a restart,
        # kept under data/, which git ignores.
        webview.start(
            private_mode=False,
            storage_path=str(REPO / "data" / "webview"),
        )
        log.info("window closed")
    except Exception as exc:
        log.error("the window failed: %s", type(exc).__name__)
        _show_error("The window could not open. data/desktop.log has the time it failed.")
        return 1
    finally:
        closing.set()
        stop_server(process)
    return 0


def make_capturer(settings):
    """The background TWS capture, for the journal's provisional fills and the
    execution-ID check, or None when EXEC_ID_CAPTURE_PATH is empty."""
    if not settings.exec_id_capture_path:
        return None
    from ad_journal.desktop.capture import Capturer

    return Capturer(Path(settings.exec_id_capture_path), log)
