"""A sync writes to the log, and what it writes.

Before this, a successful or refused sync wrote nothing at all, so every
check that a log holds no token, query id or account reference was a
check over an empty file. These tests make the log non-empty first and
then look for the values in it.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr

from ad_journal.flex.client import FlexClient
from ad_journal.flex.parser import broker_error_number
from conftest import make_settings
from test_ingest_and_matching import fixture_xml
from test_statement_clock import RECEIVED, REQUESTED, _sync

# Hostile by default: brackets, quotes, per-cent, backslash, non-ASCII.
TOKEN = "ZZTOKEN-[\"%s\\]-ü-DISTINCTIVE"
QUERY_ID = "ZZQUERY-[%d]-ü-DISTINCTIVE"
ACCOUNT = "ZZ-TEST-ACCOUNT-1"
SYMBOL = "ZZALFA"


def _logged(caplog) -> str:
    return "\n".join(record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    "code, expected",
    [
        ("1019", "1019"),
        ("1013", "1013"),
        ("1019 [ZZTOKEN]", None),
        ("12345", None),
        ("10a9", None),
        ("", None),
    ],
)
def test_only_a_four_digit_broker_code_reaches_the_log(code: str, expected) -> None:
    xml = f"<FlexStatementResponse><ErrorCode>{code}</ErrorCode></FlexStatementResponse>"
    assert broker_error_number(xml) == expected
    assert broker_error_number("not xml [%s]") is None


async def test_a_sync_logs_each_broker_step(caplog) -> None:
    replies = iter(
        [
            fixture_xml("flex_send_request_success.xml"),
            fixture_xml("flex_statement_not_ready.xml"),
            fixture_xml("flex_trades_basic.xml"),
        ]
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=next(replies)))
    settings = make_settings(
        ibkr_flex_token=SecretStr(TOKEN),
        ibkr_flex_query_id=SecretStr(QUERY_ID),
        ibkr_flex_base_url="https://flex.example.invalid/svc",
        flex_statement_timezone="America/New_York",
        flex_backoff_max_seconds=5,
    )
    with caplog.at_level(logging.INFO, logger="ad_journal"):
        result = await FlexClient(settings, transport=transport).fetch()
    assert result.ok

    text = _logged(caplog)
    assert "flex SendRequest: http=200" in text
    assert "flex GetStatement: http=200" in text
    assert "broker_code=1019" in text
    assert "flex statement not ready; waiting" in text
    for value in (TOKEN, QUERY_ID, ACCOUNT, SYMBOL, "flex.example.invalid"):
        assert value not in text, value


def test_a_sync_logs_its_outcome(tmp_path, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="ad_journal"):
        body, _ = _sync(
            tmp_path,
            "America/New_York",
            REQUESTED,
            RECEIVED,
            ibkr_flex_token=SecretStr(TOKEN),
            ibkr_flex_query_id=SecretStr(QUERY_ID),
        )
    assert body["status"] == "ok"

    text = _logged(caplog)
    assert "sync started" in text
    assert "sync finished: status=ok error_code=none" in text
    assert "new=4" in text
    assert "clock_offset_s=8" in text
    for value in (TOKEN, QUERY_ID, ACCOUNT, SYMBOL, "flex.example.invalid"):
        assert value not in text, value


def test_a_refused_sync_logs_why(tmp_path, caplog) -> None:
    hour = timedelta(hours=1)
    with caplog.at_level(logging.INFO, logger="ad_journal"):
        _sync(tmp_path, "America/New_York", REQUESTED + hour, RECEIVED + hour, not_ready=0)
    text = _logged(caplog)
    assert "status=failed error_code=statement_cached" in text
    assert f"clock_offset_s={8 - 3600} cached=True not_ready_polls=0" in text
    assert "sync refused: The statement was generated 60 minutes before this request" in text
