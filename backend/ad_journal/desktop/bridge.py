"""What the desktop window's page may ask of the launcher: to sync.

pywebview hands every public attribute of this object to the page as
`window.pywebview.api`, walking into nested objects as it goes. So the
only public names here are the three methods the page calls; the window,
the address, the secret and the log are underscored and never reach
JavaScript (tests/test_desktop.py::test_the_page_sees_three_methods_and_no_secret).

The Sync result says, source by source, what was synced and what was
not, and why (desktop.words.build_report). The last one is kept in
data/last_sync_result.json, so the rail can open it again after the
message is dismissed or the app restarted.

The sync is the one the scheduled harness runs: `POST /api/sync/flex`
with the page's own session cookie and the `X-Sync-Secret` header. The
secret is read from the server's settings in this process and sent
from it; the page never holds it. A browser tab has no bridge and so
no Sync button -- the secret is what keeps a session alone from
spending the day's statement, and handing it to page script would end
that.

Each method the page may call first asks the window where it is, and
answers nothing unless the window is on the app's own address: a link
followed, or a redirect, to any other page must not find a bridge that
syncs, captures or hands back the last result
(tests/test_desktop.py::test_the_bridge_answers_only_the_apps_own_page).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ad_journal.desktop.words import build_report
from ad_journal.security.dependencies import SESSION_COOKIE_NAME

# Longest a sync waits on IBKR, plus the ingest. FLEX_BACKOFF_MAX_SECONDS
# is the ceiling the server applies; this only stops the window waiting
# for ever on a server that has gone away.
_SYNC_TIMEOUT_MARGIN_SECONDS = 120.0


def _origin(url: str) -> tuple[str, str, int | None] | None:
    try:
        parts = urlsplit(url)
        return (parts.scheme.lower(), (parts.hostname or "").lower(), parts.port)
    except ValueError:
        return None


def _only_on_the_apps_page(method):
    """Nothing, unless the window is showing the app's own base URL."""

    @wraps(method)
    def guarded(self, *args, **kwargs):
        if not self._on_the_apps_page():
            self._log.warning("bridge call refused: the window is not on the app's page")
            return None
        return method(self, *args, **kwargs)

    return guarded


class Bridge:
    def __init__(
        self,
        base_url: str,
        secret: Callable[[], str],
        backoff_max_seconds: float,
        log: logging.Logger,
        capture: Callable[[], str | dict] | None = None,
        result_path: Path | None = None,
    ) -> None:
        self._base_url = base_url
        # One TWS capture, run now, returning its outcome, or the outcome
        # and its counts (desktop.capture.Capturer.run_report). Private,
        # like everything here.
        self._capture = capture
        # Where the last Sync result is kept, for the rail to reopen.
        self._result_path = result_path
        self._last_result: dict | None = None
        # What the server said the last time it ingested a capture.
        self._last_ingest: dict | None = None
        self._secret = secret
        self._timeout = float(backoff_max_seconds) + _SYNC_TIMEOUT_MARGIN_SECONDS
        self._log = log
        self._window = None
        self._transport: httpx.BaseTransport | None = None

    def _attach(self, window) -> None:
        self._window = window

    def _on_the_apps_page(self) -> bool:
        """Whether the window's current URL is on the app's base URL:
        the same scheme, host and port. No window, or a window that
        cannot say where it is, is not."""
        if self._window is None:
            return False
        try:
            current = self._window.get_current_url()
        except Exception as exc:  # the class only
            self._log.warning("could not read the window's address: %s", type(exc).__name__)
            return False
        if not isinstance(current, str) or not current:
            return False
        ours = _origin(self._base_url)
        return ours is not None and _origin(current) == ours

    def _cookies(self) -> dict[str, str]:
        """The page's session cookie, read from the window's browser.

        HttpOnly, so page script cannot read it; the WebView2 cookie
        manager can, and only this process asks it.
        """
        if self._window is None:
            return {}
        found: dict[str, str] = {}
        try:
            jar = self._window.get_cookies()
        except Exception as exc:  # the class only: a message can carry a value
            self._log.warning("could not read the window's cookies: %s", type(exc).__name__)
            return {}
        for cookie in jar or []:
            morsel = cookie.get(SESSION_COOKIE_NAME) if hasattr(cookie, "get") else None
            if morsel is not None:
                found[SESSION_COOKIE_NAME] = morsel.value
        return found

    def _client(self, timeout: float) -> httpx.Client:
        return httpx.Client(
            base_url=self._base_url,
            cookies=self._cookies(),
            timeout=timeout,
            transport=self._transport,
        )

    def _ingest_capture(self) -> dict | None:
        """Have the server put the capture into the journal, provisional
        (POST /api/sync/tws). Called after every capture that kept
        something. Counts are logged; nothing else."""
        try:
            with self._client(30.0) as client:
                response = client.post("/api/sync/tws", headers={"X-Sync-Secret": self._secret()})
        except httpx.HTTPError as exc:
            self._log.warning("tws ingest request failed: %s", type(exc).__name__)
            return None
        if response.status_code != 200:
            self._log.info("tws ingest answered http=%s", response.status_code)
            return None
        try:
            body = response.json()
        except ValueError:
            return None
        self._log.info(
            "tws ingest: status=%s new=%s provisional_today=%s skipped=%s",
            body.get("status"),
            body.get("new"),
            body.get("provisional_today"),
            len(body.get("skipped") or []),
        )
        self._last_ingest = body
        return body

    def _get(self, path: str) -> dict | None:
        try:
            with self._client(15.0) as client:
                response = client.get(path)
        except httpx.HTTPError as exc:
            self._log.warning("%s unavailable: %s", path, type(exc).__name__)
            return None
        if response.status_code != 200:
            self._log.info("%s answered http=%s", path, response.status_code)
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def _status(self) -> dict | None:
        return self._get("/api/sync/status")

    def _keep(self, result: dict) -> dict:
        self._last_result = result
        if self._result_path is not None:
            try:
                self._result_path.parent.mkdir(parents=True, exist_ok=True)
                self._result_path.write_text(json.dumps(result, indent=1), encoding="utf-8")
            except OSError as exc:  # the class only: its text carries the path
                self._log.warning("could not keep the sync result: %s", type(exc).__name__)
        return result

    # ── what the page may call ──────────────────────────────────────────

    @_only_on_the_apps_page
    def last_result(self) -> dict | None:
        """The last Sync result, for the rail to open again."""
        if self._last_result is None and self._result_path is not None:
            try:
                self._last_result = json.loads(self._result_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        return self._last_result

    @_only_on_the_apps_page
    def sync(self) -> dict | None:
        """Capture from TWS now and take it into the journal; then the
        Activity sync, unless today a sync succeeded and its statement
        covered through the last trading day, or today's latest run was
        refused as a cached copy (services.autosync); then where the TWS
        fills stand. Say what each did, and what did not sync."""
        self._log.info("sync requested from the window")
        capture = None
        self._last_ingest = None
        if self._capture is not None:
            outcome = self._capture()
            capture = outcome if isinstance(outcome, dict) else {"outcome": outcome}
        # A capture that kept something was taken in by the launcher's
        # hook; otherwise the journal is asked now, so the result can say
        # what the capture file holds that is not in it.
        ingest = self._last_ingest if self._last_ingest is not None else self._ingest_capture()

        status = self._status()
        # The server's rule (services.autosync.flex_decision): run unless
        # today's success covered through the last trading day, or today's
        # statement is spent. A failure blocks nothing. Without a status,
        # it runs: a sync that should not have run says so itself.
        today_run = None
        if status is not None:
            today_run = {
                **(status.get("today_run") or {}),
                "reason": status.get("flex_reason"),
                "last_trading_day": status.get("last_trading_day"),
            }
        if status is not None and status.get("flex_due") is False:
            self._log.info("flex sync skipped: %s", status.get("flex_reason"))
            flex_answer = None
        else:
            flex_answer = self._flex_sync()

        result = build_report(
            capture=capture,
            ingest=ingest,
            today_run=today_run,
            flex_answer=flex_answer,
            confirmation=self._get("/api/sync/confirmation"),
            at=datetime.now().astimezone().isoformat(timespec="seconds"),
        )
        self._log.info(
            "sync result: tone=%s not_synced=%d", result["tone"], len(result["not_synced"])
        )
        return self._keep(result)

    def _flex_sync(self) -> tuple[int, dict | None]:
        """(HTTP status, body) of POST /api/sync/flex; (0, None) when the
        server did not answer."""
        try:
            with self._client(self._timeout) as client:
                response = client.post(
                    "/api/sync/flex", headers={"X-Sync-Secret": self._secret()}
                )
        except httpx.HTTPError as exc:
            self._log.warning("sync request failed: %s", type(exc).__name__)
            return (0, None)
        try:
            body = response.json()
        except ValueError:
            body = None
        # Codes and counts only, as the server's own sync log line is.
        code = body.get("error_code") if isinstance(body, dict) else None
        self._log.info(
            "sync answered: http=%s ok=%s code=%s",
            response.status_code,
            isinstance(body, dict) and body.get("status") == "ok",
            code or "none",
        )
        return (response.status_code, body if isinstance(body, dict) else None)

    @_only_on_the_apps_page
    def auto_sync(self) -> dict | None:
        """Sync if the server says one is due now; otherwise nothing.

        Asked each time the window opens. Whether it is due is decided by
        the server from the runs it has recorded (services.autosync): not
        before 11:00 in DISPLAY_TIMEZONE, and then unless today a sync
        succeeded and its statement covered through the last trading day,
        or today's latest run was refused as a cached copy. Any other
        failure blocks nothing, so the next opening tries again.
        """
        try:
            with self._client(15.0) as client:
                response = client.get("/api/sync/status")
        except httpx.HTTPError as exc:
            self._log.warning("sync status unavailable: %s", type(exc).__name__)
            return None
        if response.status_code != 200:
            self._log.info("auto-sync skipped: status http=%s", response.status_code)
            return None
        status = response.json()
        if not status.get("auto_sync_due"):
            self._log.info("auto-sync not due: %s", status.get("auto_sync_reason"))
            return None
        self._log.info("auto-sync due; syncing")
        said = self.sync()
        if said is None:
            return None
        said["title"] = f"On opening: {said['title']}"
        return self._keep(said)
