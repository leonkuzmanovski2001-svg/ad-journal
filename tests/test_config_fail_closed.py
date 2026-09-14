"""Configuration must refuse to start rather than start weakened."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from ad_journal.config import ConfigurationError, validate
from conftest import (
    TEST_PASSWORD_HASH,
    TEST_SESSION_SECRET,
    TEST_SYNC_SECRET,
    make_settings,
)


def _refuses(**overrides) -> str:
    with pytest.raises(ConfigurationError) as caught:
        validate(make_settings(**overrides))
    return str(caught.value)


def test_a_valid_configuration_starts(settings) -> None:
    validate(settings)


# ══════════════════════════════════════════════════════════════════════
#  Secrets must exist
# ══════════════════════════════════════════════════════════════════════


def test_missing_session_secret_refuses_to_start() -> None:
    assert "SESSION_SECRET" in _refuses(session_secret=SecretStr(""))


def test_missing_password_hash_refuses_to_start() -> None:
    assert "APP_PASSWORD_HASH" in _refuses(app_password_hash=SecretStr(""))


def test_missing_sync_secret_refuses_to_start_when_auth_is_on() -> None:
    assert "SYNC_SECRET" in _refuses(sync_secret=SecretStr(""))


def test_allow_insecure_local_is_the_only_way_past_a_missing_secret() -> None:
    validate(
        make_settings(
            allow_insecure_local=True,
            session_secret=SecretStr(""),
            app_password_hash=SecretStr(""),
            sync_secret=SecretStr(""),
        )
    )


def test_a_short_session_secret_refuses_to_start() -> None:
    assert "SESSION_SECRET" in _refuses(session_secret=SecretStr("tooshort"))


# ══════════════════════════════════════════════════════════════════════
#  Secrets must be distinct, and the right kind of thing
# ══════════════════════════════════════════════════════════════════════


def test_session_secret_equal_to_password_hash_refuses_to_start() -> None:
    message = _refuses(
        session_secret=SecretStr(TEST_PASSWORD_HASH),
        app_password_hash=SecretStr(TEST_PASSWORD_HASH),
    )
    assert "same value" in message


def test_session_secret_equal_to_sync_secret_refuses_to_start() -> None:
    message = _refuses(
        session_secret=SecretStr(TEST_SESSION_SECRET),
        sync_secret=SecretStr(TEST_SESSION_SECRET),
    )
    assert "same value" in message


def test_a_plaintext_password_in_the_hash_field_refuses_to_start() -> None:
    message = _refuses(app_password_hash=SecretStr("hunter2"))
    assert "argon2" in message


# ══════════════════════════════════════════════════════════════════════
#  CORS
# ══════════════════════════════════════════════════════════════════════


def test_wildcard_cors_origin_refuses_to_start_loudly() -> None:
    message = _refuses(cors_allowed_origins="*")
    assert "'*'" in message
    assert "cookie" in message


def test_wildcard_among_valid_origins_still_refuses() -> None:
    assert "'*'" in _refuses(cors_allowed_origins="https://journal.example,*")


def test_empty_cors_list_refuses_to_start() -> None:
    assert "CORS_ALLOWED_ORIGINS" in _refuses(cors_allowed_origins="")


def test_origin_with_a_path_refuses_to_start() -> None:
    assert "path" in _refuses(cors_allowed_origins="https://journal.example/app")


def test_origin_without_a_scheme_refuses_to_start() -> None:
    assert "valid origin" in _refuses(cors_allowed_origins="journal.example")


# ══════════════════════════════════════════════════════════════════════
#  Everything else
# ══════════════════════════════════════════════════════════════════════


def test_unknown_timezone_refuses_to_start() -> None:
    assert "DISPLAY_TIMEZONE" in _refuses(display_timezone="Mars/Olympus_Mons")


def test_timezone_defaults_to_utc() -> None:
    from ad_journal.config import Settings

    assert Settings(_env_file=None, allow_insecure_local=True).display_timezone == "UTC"


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("api_list_limit_max", 0, "API_LIST_LIMIT_MAX"),
        ("api_list_limit_max", -1, "API_LIST_LIMIT_MAX"),
        ("session_ttl_hours", 0, "SESSION_TTL_HOURS"),
        ("intent_match_window_minutes", 0, "INTENT_MATCH_WINDOW_MINUTES"),
        ("flex_backoff_max_seconds", 0, "FLEX_BACKOFF_MAX_SECONDS"),
        ("flex_backoff_max_seconds", 10_000, "FLEX_BACKOFF_MAX_SECONDS"),
        ("flex_backfill_days", 0, "FLEX_BACKFILL_DAYS"),
    ],
)
def test_out_of_range_values_refuse_to_start(field, value, expected) -> None:
    assert expected in _refuses(**{field: value})


def test_plaintext_flex_url_refuses_to_start() -> None:
    message = _refuses(ibkr_flex_base_url="http://flex.example/service")
    assert "https" in message


def test_every_problem_is_reported_in_one_pass() -> None:
    """A boot that fixes one problem at a time is a boot nobody finishes."""
    message = _refuses(
        session_secret=SecretStr(""),
        app_password_hash=SecretStr(""),
        cors_allowed_origins="*",
        display_timezone="Nowhere/Nothing",
    )
    for expected in (
        "SESSION_SECRET",
        "APP_PASSWORD_HASH",
        "CORS_ALLOWED_ORIGINS",
        "DISPLAY_TIMEZONE",
    ):
        assert expected in message


# ══════════════════════════════════════════════════════════════════════
#  Never leak a value
# ══════════════════════════════════════════════════════════════════════


def test_validation_messages_never_contain_a_secret_value() -> None:
    """Messages name the variable. They never quote it back."""
    message = _refuses(
        session_secret=SecretStr("xq7zv-distinctive-session-value"),
        app_password_hash=SecretStr("a-plaintext-password-that-is-distinctive"),
        sync_secret=SecretStr("a-distinctive-sync-secret-value"),
    )
    for value in (
        "xq7zv-distinctive-session-value",
        "a-plaintext-password-that-is-distinctive",
        "a-distinctive-sync-secret-value",
    ):
        assert value not in message


def test_repr_of_settings_masks_secrets(settings) -> None:
    """Anything that reaches a log via an f-string must already be masked."""
    rendered = f"{settings!r} {settings}"
    for value in (TEST_SESSION_SECRET, TEST_SYNC_SECRET, TEST_PASSWORD_HASH):
        assert value not in rendered


def test_flex_token_is_masked_in_repr() -> None:
    s = make_settings(ibkr_flex_token=SecretStr("a-distinctive-flex-token"))
    assert "a-distinctive-flex-token" not in f"{s!r} {s}"


def test_database_url_is_masked_in_repr() -> None:
    """The Postgres form carries a password inside the URL."""
    s = make_settings(
        database_url=SecretStr("postgresql+asyncpg://u:a-distinctive-db-password@h/db")
    )
    assert "a-distinctive-db-password" not in f"{s!r} {s}"


# ══════════════════════════════════════════════════════════════════════
#  Docs are never enabled by the absence of something
# ══════════════════════════════════════════════════════════════════════


def test_docs_follow_the_environment_not_the_secrets() -> None:
    assert make_settings(app_env="production").docs_enabled is False
    assert make_settings(app_env="development").docs_enabled is True


def test_removing_secrets_does_not_enable_docs() -> None:
    """The previous design's actual bug, pinned so it cannot return.

    A misconfigured production deployment must not respond to its own
    missing secrets by publishing its API surface.
    """
    weakened = make_settings(
        app_env="production",
        allow_insecure_local=True,
        session_secret=SecretStr(""),
        app_password_hash=SecretStr(""),
        sync_secret=SecretStr(""),
    )
    assert weakened.docs_enabled is False


def test_insecure_local_does_not_enable_docs() -> None:
    assert make_settings(app_env="production", allow_insecure_local=True).docs_enabled is False


def test_cookie_secure_follows_the_single_switch() -> None:
    assert make_settings(allow_insecure_local=False).cookie_secure is True
    assert make_settings(allow_insecure_local=True).cookie_secure is False


# ══════════════════════════════════════════════════════════════════════
#  The factory validates, not only the environment reader
#
#  `get_settings()` validated what it read from the environment, so the
#  path that reads a `.env` was covered. `create_app(settings)` -- the
#  public entry point, the one every test and every embedder uses --
#  validated nothing at all. A `Settings` with a wildcard CORS origin
#  under cookie authentication started and served requests while the
#  module docstring said configuration is validated before anything is
#  constructed.
# ══════════════════════════════════════════════════════════════════════


def test_create_app_validates_what_it_is_handed() -> None:
    from ad_journal.main import create_app

    with pytest.raises(ConfigurationError) as caught:
        create_app(make_settings(cors_allowed_origins="*"))
    assert "CORS" in str(caught.value) or "origin" in str(caught.value).lower()


@pytest.mark.parametrize(
    "overrides",
    [
        {"session_secret": SecretStr("")},
        {"app_password_hash": SecretStr("")},
        {"app_password_hash": SecretStr("a-plaintext-password")},
        {"sync_secret": SecretStr("")},
        {"display_timezone": "Mars/Olympus"},
    ],
    ids=["no session secret", "no hash", "plaintext hash", "no sync secret", "bad zone"],
)
def test_the_factory_refuses_every_configuration_validate_refuses(overrides) -> None:
    """The factory and the validator must agree.

    Anything `validate` rejects must also stop `create_app`, or the
    refusal only applies to whoever remembered to call the validator.
    """
    from ad_journal.main import create_app

    with pytest.raises(ConfigurationError):
        create_app(make_settings(**overrides))


def test_the_factory_still_builds_a_valid_configuration(settings) -> None:
    """The negative control: it is not refusing everything."""
    from ad_journal.main import create_app

    app = create_app(settings)
    assert app.state.settings is settings


# ══════════════════════════════════════════════════════════════════════
#  What an unset variable means
#
#  Every test in this suite builds Settings with `app_env` set, so a
#  mutation run flipped the default to `development` -- publishing the
#  whole API surface to anyone who can reach the port on a machine whose
#  operator never set the variable -- and nothing failed. A default is
#  the value that applies when nobody made a decision, so it is the one
#  that most needs a test.
# ══════════════════════════════════════════════════════════════════════


def _defaults(**overrides):
    """Settings with nothing set beyond what is required to construct one."""
    from ad_journal.config import Settings

    return Settings(
        _env_file=None,
        session_secret=SecretStr(TEST_SESSION_SECRET),
        app_password_hash=SecretStr(TEST_PASSWORD_HASH),
        sync_secret=SecretStr(TEST_SYNC_SECRET),
        **overrides,
    )


def test_an_unset_environment_means_production() -> None:
    assert _defaults().app_env == "production"


def test_an_unset_environment_publishes_no_documentation() -> None:
    assert _defaults().docs_enabled is False


def test_asking_for_development_is_the_only_way_to_get_documentation() -> None:
    """The negative control: the switch still works when it is thrown."""
    assert _defaults(app_env="development").docs_enabled is True


def test_an_unset_timezone_is_utc() -> None:
    """No local wall clock unless someone chose one."""
    assert _defaults().display_timezone == "UTC"


def test_an_unset_insecure_switch_is_off() -> None:
    assert _defaults().allow_insecure_local is False


# ══════════════════════════════════════════════════════════════════════
#  What ALLOW_INSECURE_LOCAL governs, exactly
#
#  It governed five things and the documentation named two. The
#  undocumented ones were that APP_PASSWORD_HASH could be unset, and
#  that IBKR_FLEX_BASE_URL could be plaintext http -- so the switch
#  meaning "nothing can reach this process" also let the Flex token
#  cross the wire in clear. That fifth one now has its own switch,
#  because whether this process is reachable says nothing about the
#  network between here and the broker.
# ══════════════════════════════════════════════════════════════════════

INSECURE_LOCAL_GOVERNS = {
    "SESSION_SECRET may be unset",
    "APP_PASSWORD_HASH may be unset",
    "SYNC_SECRET may be unset",
    "the session cookie loses Secure",
}


def test_the_insecure_switch_governs_exactly_these() -> None:
    """Each one, constructed and observed -- not read off a list."""
    blank = SecretStr("")
    observed = set()

    if not _refuses_with(allow_insecure_local=True, session_secret=blank):
        observed.add("SESSION_SECRET may be unset")
    if not _refuses_with(allow_insecure_local=True, app_password_hash=blank):
        observed.add("APP_PASSWORD_HASH may be unset")
    if not _refuses_with(allow_insecure_local=True, sync_secret=blank):
        observed.add("SYNC_SECRET may be unset")
    if make_settings(allow_insecure_local=True).cookie_secure is False:
        observed.add("the session cookie loses Secure")

    assert observed == INSECURE_LOCAL_GOVERNS, (
        f"governs but undocumented: {sorted(observed - INSECURE_LOCAL_GOVERNS)}; "
        f"documented but does not govern: {sorted(INSECURE_LOCAL_GOVERNS - observed)}"
    )


def _refuses_with(**overrides) -> bool:
    try:
        validate(make_settings(**overrides))
    except ConfigurationError:
        return True
    return False


def test_each_of_those_is_refused_without_the_switch() -> None:
    """The negative control: the switch is what permits them."""
    blank = SecretStr("")
    assert _refuses_with(session_secret=blank)
    assert _refuses_with(app_password_hash=blank)
    assert _refuses_with(sync_secret=blank)
    assert make_settings().cookie_secure is True


def test_the_local_switch_does_not_permit_a_plaintext_flex_endpoint() -> None:
    """The fifth thing it used to govern, and no longer does."""
    assert _refuses_with(
        allow_insecure_local=True,
        ibkr_flex_base_url="http://flex.example.invalid/svc",
    ), "ALLOW_INSECURE_LOCAL still lets the Flex token cross the wire in clear"


def test_a_loopback_stub_needs_no_switch_at_all() -> None:
    for url in (
        "http://127.0.0.1:8123/svc",
        "http://localhost:8123/svc",
        "http://[::1]:8123/svc",
    ):
        validate(make_settings(ibkr_flex_base_url=url))


def test_a_plaintext_endpoint_needs_its_own_switch() -> None:
    assert _refuses_with(ibkr_flex_base_url="http://flex.example.invalid/svc")
    validate(
        make_settings(
            allow_insecure_flex_url=True,
            ibkr_flex_base_url="http://flex.example.invalid/svc",
        )
    )


def test_https_is_accepted_with_no_switch() -> None:
    validate(make_settings(ibkr_flex_base_url="https://flex.example.invalid/svc"))
