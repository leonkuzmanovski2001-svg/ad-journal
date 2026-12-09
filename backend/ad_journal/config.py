"""Application configuration, validated to fail closed.

Every check in this module refuses to start the application rather than
starting it in a weaker state. A journal whose intent records can be
quietly rewritten is worse than a journal that will not boot, because
the first one still looks like it is working.

No validation message in this module ever contains a configuration
value. Messages name the variable and say what is wrong with it. That
rule holds even for values that are not obviously secret: a message is
the single most likely thing to reach a log, a terminal, or a bug
report.
"""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# An argon2 encoded hash always begins with this. Anything else in
# APP_PASSWORD_HASH is either a plaintext password or a hash from a
# different algorithm, and both are configuration errors we can catch
# before the first login attempt rather than after.
ARGON2_PREFIX = "$argon2"

MIN_SESSION_SECRET_LENGTH = 32


# The repository this code runs from: backend/ad_journal/config.py is two
# levels below it. In the container that is /app, which uvicorn's
# --app-dir puts first on the path. Files the application writes on its
# own -- the kept statement, the TWS capture, the exec-ID verdict -- go
# under its data/ folder and nowhere else, wherever the process was
# started from. Read at call time, so the suite can point it at a
# throwaway directory; nothing in the environment can.
REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = REPO_ROOT / "data"

# The settings confined to DATA_ROOT, by their environment names.
DATA_PATH_SETTINGS = {
    "flex_statement_archive": "FLEX_STATEMENT_ARCHIVE",
    "exec_id_capture_path": "EXEC_ID_CAPTURE_PATH",
    "exec_id_verdict_path": "EXEC_ID_VERDICT_PATH",
}


def resolve_data_path(raw: str) -> str:
    """A data path, absolute: a relative one is read against the
    repository, never the working directory. Empty stays empty -- that
    is how each of these is turned off."""
    if not raw:
        return ""
    path = Path(raw)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return str(path.resolve(strict=False))


def inside_data_root(value: str) -> bool:
    """Whether a resolved data path is a file below DATA_ROOT."""
    root = DATA_ROOT.resolve(strict=False)
    path = Path(value).resolve(strict=False)
    return path != root and path.is_relative_to(root)


class ConfigurationError(RuntimeError):
    """Configuration is unsafe. Raised at startup, never at request time."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        # Compose-only variables (POSTGRES_*) live in the same .env and
        # are not application settings.
        extra="ignore",
    )

    # ── Runtime ───────────────────────────────────────────────────────
    # Production by default. `development` is not merely a logging
    # setting -- it publishes the interactive API documentation, and an
    # unset variable must not be the thing that decides to expose the
    # whole API surface to an unauthenticated caller.
    app_env: Literal["development", "production"] = "production"
    app_port: int = 8000
    # A closed set, not a string.
    #
    # `debug` is not a verbosity setting here: `basicConfig(level=DEBUG)`
    # sets the root level, every driver logger inherits it, and aiosqlite
    # then logs each statement together with its bound parameters --
    # on successful requests, with no exception involved, continuously.
    # The redaction filter is attached to that logger and does not
    # match, because it keys on SQLAlchemy's exception markers and
    # driver debug output carries none.
    #
    # The value is still accepted: an operator debugging a sync needs
    # it. What changed is that `_configure_logging` pins the third-party
    # loggers regardless, so turning this up raises this application's
    # verbosity and not the drivers'.
    #
    # Enforced by tests/test_log_redaction.py::test_debug_logging_does_not_write_row_contents.
    log_level: Literal["critical", "error", "warning", "info", "debug"] = "info"

    # The single escape hatch. It governs the session-secret requirement
    # and the Secure flag on the session cookie together, because they
    # describe the same situation: this process is running somewhere
    # nothing else can reach.
    # Governs five things, all of them about this process being
    # unreachable from anywhere but this machine: SESSION_SECRET,
    # APP_PASSWORD_HASH and SYNC_SECRET may be unset, the session cookie
    # loses its Secure flag, and -- nothing else. It used to govern a
    # sixth, below.
    #
    # Enforced by tests/test_config_fail_closed.py::test_the_insecure_switch_governs_exactly_these.
    allow_insecure_local: bool = False

    # Deliberately separate from the switch above.
    #
    # A plaintext Flex endpoint is not a property of this process being
    # local. The broker is somewhere else by definition, so "unreachable
    # from anywhere but this machine" says nothing about the network the
    # token crosses -- and ALLOW_INSECURE_LOCAL=1 used to permit it, so
    # the switch that means "nothing can reach me" also let a credential
    # cross the wire in clear.
    #
    # A loopback endpoint needs no switch at all: that is a local stub,
    # and the traffic does not leave the machine.
    allow_insecure_flex_url: bool = False

    # ── Auth ──────────────────────────────────────────────────────────
    # SecretStr so that repr(), logging, and any accidental f-string
    # render a mask instead of the value.
    session_secret: SecretStr = SecretStr("")
    app_password_hash: SecretStr = SecretStr("")
    session_ttl_hours: int = 336
    sync_secret: SecretStr = SecretStr("")

    # ── Database ──────────────────────────────────────────────────────
    # Secret because the Postgres form carries a password in the URL.
    database_url: SecretStr = SecretStr("sqlite+aiosqlite:///./data/ad_journal.db")

    # ── HTTP ──────────────────────────────────────────────────────────
    cors_allowed_origins: str = "http://localhost:5173"
    static_root: str = "./frontend/dist"
    api_list_limit_max: int = 200

    # ── Journal behaviour ─────────────────────────────────────────────
    display_timezone: str = "UTC"
    intent_match_window_minutes: int = 240

    # ── IBKR Flex Web Service ─────────────────────────────────────────
    ibkr_flex_token: SecretStr = SecretStr("")
    ibkr_flex_query_id: SecretStr = SecretStr("")
    ibkr_flex_base_url: str = (
        "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService"
    )
    # The zone the statement's bare `YYYYMMDD;HHMMSS` timestamps are in.
    # The statement does not say: no attribute anywhere in it names a
    # zone. No default, because a wrong-but-plausible default is how a
    # year of fills ends up silently four hours out. Verified on every
    # sync against `whenGenerated`; see ad_journal.flex.clock.
    flex_statement_timezone: str = ""
    flex_backoff_max_seconds: int = 90
    flex_request_timeout_seconds: int = 30

    # When this account's option fills can happen: a zone and a window,
    # `<IANA zone> HH:MM-HH:MM`. US-listed equity options by default.
    # A second check on FLEX_STATEMENT_TIMEZONE that a cached statement
    # cannot defeat; see ad_journal.flex.session. Specific to how this
    # account trades, and to be revisited for a different one.
    flex_option_session: str = "America/New_York 09:30-16:15"
    # Where the most recently fetched statement is kept, overwritten by
    # each fetch, so a parser change can be replayed without asking
    # IBKR for another. Empty keeps nothing. See README.
    flex_statement_archive: str = "./data/last_statement.xml"
    flex_option_session_tolerance_minutes: int = 15

    # ── The execution-ID measurement ──────────────────────────────────
    # Fills the desktop app captured from TWS, and the verdict on whether
    # TWS's execId is Flex's execID; see ad_journal.services.exec_ids.
    # Both beside the database, which git ignores. Empty turns the
    # measurement off.
    exec_id_capture_path: str = "./data/tws_fills_capture.json"
    exec_id_verdict_path: str = "./data/exec_id_verdict.json"

    @field_validator(*DATA_PATH_SETTINGS, mode="after")
    @classmethod
    def _against_the_repository(cls, value: str) -> str:
        # Resolved here, so every reader gets the same file whatever the
        # working directory; refused in `_problems` if it is not in data/.
        return resolve_data_path(value)

    # ── Derived ───────────────────────────────────────────────────────

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    @property
    def cookie_secure(self) -> bool:
        """The Secure flag. One switch governs this and the secret rule."""
        return not self.allow_insecure_local

    @property
    def docs_enabled(self) -> bool:
        """Interactive API docs, and the API schema.

        Keyed to the environment and to nothing else. A previous design
        enabled docs when a secret happened to be absent, which means a
        misconfigured production deployment published its own API
        surface. Absence of a secret is a reason to refuse to start, not
        a reason to expose more.

        These routes are unauthenticated -- FastAPI mounts them outside
        the dependency system, so no router guard reaches them. Enabling
        them publishes every path, every schema and every field name to
        anyone who can reach the port. `app_env` therefore defaults to
        production, and the startup route audit refuses to run with them
        present unless this says otherwise.
        """
        return self.app_env == "development"

    @property
    def sync_enabled(self) -> bool:
        # The zone too: a statement whose timestamps cannot be read is
        # not one to fetch. `validate` refuses to start in that state;
        # this holds for a Settings that never went through it.
        return (
            bool(self.ibkr_flex_token.get_secret_value())
            and bool(self.ibkr_flex_query_id.get_secret_value())
            and bool(self.flex_statement_timezone)
        )


def _problems(s: Settings) -> list[str]:
    """Collect every configuration problem, so one boot reports them all."""
    out: list[str] = []

    session_secret = s.session_secret.get_secret_value()
    password_hash = s.app_password_hash.get_secret_value()
    sync_secret = s.sync_secret.get_secret_value()

    # ── Secrets must exist ────────────────────────────────────────────
    if not s.allow_insecure_local:
        if not session_secret:
            out.append(
                "SESSION_SECRET is not set. Generate one with "
                "`python -c \"import secrets; print(secrets.token_urlsafe(64))\"`, "
                "or set ALLOW_INSECURE_LOCAL=1 if this process is reachable "
                "from nowhere but this machine."
            )
        if not password_hash:
            out.append(
                "APP_PASSWORD_HASH is not set. Generate one with "
                "`python -m ad_journal.tools.hash_password`."
            )
        if not sync_secret:
            out.append(
                "SYNC_SECRET is not set. It is mandatory whenever auth is "
                "enabled, because the sync endpoint accepts writes."
            )

    if session_secret and len(session_secret) < MIN_SESSION_SECRET_LENGTH:
        out.append(
            f"SESSION_SECRET is shorter than {MIN_SESSION_SECRET_LENGTH} characters."
        )

    # ── Secrets must be the right kind of thing ───────────────────────
    if password_hash and not password_hash.startswith(ARGON2_PREFIX):
        out.append(
            "APP_PASSWORD_HASH is not an argon2 hash. It must hold a hash, "
            "never a plaintext password."
        )

    # ── Secrets must be distinct ──────────────────────────────────────
    # A signing key and a stored credential have different lifetimes and
    # different blast radii. Sharing one value collapses both.
    if session_secret and password_hash and secrets.compare_digest(
        session_secret, password_hash
    ):
        out.append("SESSION_SECRET and APP_PASSWORD_HASH hold the same value.")
    if session_secret and sync_secret and secrets.compare_digest(
        session_secret, sync_secret
    ):
        out.append("SESSION_SECRET and SYNC_SECRET hold the same value.")
    if password_hash and sync_secret and secrets.compare_digest(
        password_hash, sync_secret
    ):
        out.append("APP_PASSWORD_HASH and SYNC_SECRET hold the same value.")

    # ── CORS ──────────────────────────────────────────────────────────
    # Credentials are always allowed, because auth is a cookie. A
    # wildcard origin with credentials is rejected by every browser, so
    # the failure would otherwise appear as an unexplained CORS error in
    # a console rather than as the configuration mistake it is.
    origins = s.cors_origins
    if not origins:
        out.append("CORS_ALLOWED_ORIGINS is empty. List the origins explicitly.")
    for origin in origins:
        if origin == "*":
            out.append(
                "CORS_ALLOWED_ORIGINS contains '*'. This application "
                "authenticates with a cookie, so credentials are always "
                "allowed and a wildcard origin is invalid. List origins "
                "explicitly."
            )
            continue
        parts = urlsplit(origin)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            out.append(
                f"CORS_ALLOWED_ORIGINS contains an entry that is not a valid "
                f"origin: {origin!r}."
            )
        elif parts.path or parts.query or parts.fragment:
            out.append(
                f"CORS_ALLOWED_ORIGINS entry {origin!r} has a path. An origin "
                f"is scheme, host and port only."
            )

    # ── Timezone ──────────────────────────────────────────────────────
    try:
        ZoneInfo(s.display_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        out.append(
            f"DISPLAY_TIMEZONE is not a known IANA timezone: {s.display_timezone!r}."
        )

    # Required whenever any Flex setting is present, not only when both
    # are: half a configuration is still a configuration someone is
    # about to finish. The message never carries the value.
    flex_configured = bool(
        s.ibkr_flex_token.get_secret_value() or s.ibkr_flex_query_id.get_secret_value()
    )
    if s.flex_statement_timezone:
        try:
            ZoneInfo(s.flex_statement_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            out.append("FLEX_STATEMENT_TIMEZONE is not a known IANA timezone.")
    elif flex_configured:
        out.append(
            "FLEX_STATEMENT_TIMEZONE is not set. Flex statements carry bare "
            "local timestamps with no zone, so there is no safe default. Set "
            "it to the IANA zone the statement is reported in; every sync "
            "verifies it against the statement's own clock."
        )

    from ad_journal.flex.session import parse_session

    if parse_session(s.flex_option_session) is None:
        out.append(
            "FLEX_OPTION_SESSION is not `<IANA zone> HH:MM-HH:MM` with the "
            "open before the close."
        )

    # ── Bounds ────────────────────────────────────────────────────────
    for name, value, low, high in (
        ("SESSION_TTL_HOURS", s.session_ttl_hours, 1, 24 * 365),
        ("API_LIST_LIMIT_MAX", s.api_list_limit_max, 1, 1000),
        ("INTENT_MATCH_WINDOW_MINUTES", s.intent_match_window_minutes, 1, 60 * 24 * 7),
        ("FLEX_BACKOFF_MAX_SECONDS", s.flex_backoff_max_seconds, 1, 600),
        ("FLEX_REQUEST_TIMEOUT_SECONDS", s.flex_request_timeout_seconds, 1, 300),
        (
            "FLEX_OPTION_SESSION_TOLERANCE_MINUTES",
            s.flex_option_session_tolerance_minutes,
            0,
            240,
        ),
        ("APP_PORT", s.app_port, 1, 65535),
    ):
        if not low <= value <= high:
            out.append(f"{name} must be between {low} and {high}.")

    # ── Files the application writes ──────────────────────────────────
    for field, name in DATA_PATH_SETTINGS.items():
        value = getattr(s, field)
        if value and not inside_data_root(value):
            out.append(
                f"{name} resolves outside the repository's data/ folder. "
                "Relative paths are read against the repository, not the "
                "working directory; give a path under data/, or leave it "
                "empty to keep nothing."
            )

    # ── Flex ──────────────────────────────────────────────────────────
    flex_url = urlsplit(s.ibkr_flex_base_url)
    loopback = flex_url.hostname in {"127.0.0.1", "::1", "localhost"}
    if flex_url.scheme != "https" and not loopback and not s.allow_insecure_flex_url:
        out.append(
            "IBKR_FLEX_BASE_URL is not https. The Flex token is sent in the "
            "request body and must not cross a plaintext connection. A "
            "loopback address needs no exception; anything else needs "
            "ALLOW_INSECURE_FLEX_URL=1, which ALLOW_INSECURE_LOCAL does not "
            "imply and should not."
        )

    return out


def validate(s: Settings) -> None:
    """Raise if the configuration is unsafe. Reports every problem at once."""
    problems = _problems(s)
    if problems:
        raise ConfigurationError(
            "Refusing to start. "
            + str(len(problems))
            + " configuration problem(s):\n"
            + "\n".join(f"  - {p}" for p in problems)
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    s = Settings()
    validate(s)
    return s
