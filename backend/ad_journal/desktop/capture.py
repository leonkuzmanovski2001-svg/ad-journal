"""The fills TWS holds, captured quietly while the desktop app is open.

For one measurement only: whether TWS's execId is Flex's execID for the
same fill (ad_journal.services.exec_ids judges it after each sync). A
captured fill is never stored as a fill, shown as a trade, or sent
anywhere; it is kept in data/tws_fills_capture.json, which git ignores
and the step 5 scan reads.

When the window opens, every CAPTURE_EVERY while it stays open, and when
Sync is pressed: if TWS or IB Gateway listens on 127.0.0.1 at one of
the usual ports, connect, ask for the current time and the executions,
disconnect. Nothing listening means no connection, no file and no log
line. After a capture the launcher has the server ingest it as
provisional fills (flex.provisional). It goes on whatever the
execution-ID verdict says. Only the comparison stops once that verdict is final
(services.exec_ids.after_sync).

What it asks TWS, and nothing else (tests/test_capture.py holds this):

  * connect with ib_async's `readonly=True`, which skips its own
    requests for open and completed orders, with `StartupFetchNONE`,
    which skips account and execution fetches on connect, and with a
    client ID that is not 0 -- client 0 makes ib_async bind TWS's
    manual orders;
  * reqCurrentTime and reqExecutions;
  * reqContractDetails by conid, only for fills captured before the
    capture kept a contract's description (no side can be recovered
    that way, and none is guessed);
  * disconnect.

ib_async still asks for positions on connect, which it does whatever it
is told. Whether TWS's own "Read-Only API" box is ticked cannot be read
by a client: the API has no request that reports it, and the only sign
of it is an order request being refused (error 321). This module sends
no order request and so cannot tell; see the README.

Fills of paper accounts (IBKR's start with D) are dropped: they are in
no Activity statement of the live account and could only ever make the
check inconclusive. Logged as counts; never an ID, a contract, a price
or an account.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ad_journal.services import exec_ids

HOST = "127.0.0.1"
# TWS live, Gateway live, TWS paper, Gateway paper.
PORTS = (7496, 4001, 7497, 4002)
CLIENT_ID = 917
CONNECT_TIMEOUT_SECONDS = 15.0
PROBE_TIMEOUT_SECONDS = 0.3
CAPTURE_EVERY_SECONDS = 15 * 60


@dataclass(frozen=True)
class TwsFill:
    exec_id: str
    at: datetime
    conid: str
    shares: float
    price: float
    account: str
    # What the journal needs to build a provisional trade from it
    # (flex.provisional): the side, the contract, and TWS's commission,
    # which is not final.
    side: str = ""
    symbol: str = ""
    local_symbol: str = ""
    commission: float | None = None
    sec_type: str = ""
    right: str = ""
    strike: float = 0.0
    expiry: str = ""
    multiplier: float = 1.0


@dataclass(frozen=True)
class TwsAnswer:
    server_time: datetime
    zone: str | None
    fills: list[TwsFill]
    # Contract details asked for by conid, for fills captured without
    # them: {conid: {symbol, local_symbol, sec_type, right, strike,
    # expiry, multiplier}}.
    contracts: dict = field(default_factory=dict)


# fetch(port, conids to describe) -> what TWS said.
Fetch = Callable[[int, list[str]], Awaitable[TwsAnswer]]

CONTRACT_FIELDS = ("symbol", "local_symbol", "sec_type", "right", "strike", "expiry", "multiplier")


def _contract(contract) -> dict:
    return {
        "symbol": str(contract.symbol or ""),
        "local_symbol": str(getattr(contract, "localSymbol", "") or ""),
        "sec_type": str(contract.secType or ""),
        "right": str(contract.right or ""),
        "strike": float(contract.strike or 0),
        "expiry": str(contract.lastTradeDateOrContractMonth or ""),
        "multiplier": float(contract.multiplier or 1),
    }


def _commission(fill) -> float | None:
    """TWS's commission for the fill, when it has reported one: not
    final, and absent until TWS sends its commission report."""
    report = getattr(fill, "commissionReport", None)
    value = getattr(report, "commission", None)
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    # ib_async's "unset" is the largest double.
    return value if 0 <= value < 1e9 else None


def listening(port: int, host: str = HOST, timeout: float = PROBE_TIMEOUT_SECONDS) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, port)) == 0


async def fetch_from_tws(port: int, describe: list[str] | None = None) -> TwsAnswer:
    """reqCurrentTime, reqExecutions and, for conids captured without a
    description, reqContractDetails: read-only, and nothing else."""
    import ib_async
    from ib_async import IB, Contract, StartupFetchNONE
    from ib_async import decoder

    # ib_async 2.0.1 caches the first event loop it is asked for
    # (util.getLoop is functools.cache'd), and asyncio.run closes each
    # loop it runs. Without this, every capture after the process's first
    # is handed that closed loop and fails with AttributeError before it
    # reaches TWS (tests/test_capture.py::
    # test_every_capture_in_a_process_gets_its_own_event_loop).
    cached = getattr(getattr(ib_async, "util", None), "getLoop", None)
    if hasattr(cached, "cache_clear"):
        cached.cache_clear()

    # The zone TWS names in each execution's time ("YYYYMMDD HH:MM:SS
    # US/Eastern", measured), noted on its way to ib_async's parser:
    # TWS's own word for its clock, where TimezoneTWS is often empty.
    named: set[str] = set()
    parse = decoder.parseIBDatetime

    def noting(text):
        parts = str(text).split()
        if len(parts) == 3:
            named.add(parts[2])
        return parse(text)

    ib = IB()
    decoder.parseIBDatetime = noting
    try:
        await ib.connectAsync(
            HOST,
            port,
            clientId=CLIENT_ID,
            timeout=CONNECT_TIMEOUT_SECONDS,
            readonly=True,
            fetchFields=StartupFetchNONE,
        )
        try:
            server_time = await ib.reqCurrentTimeAsync()
            fills = await ib.reqExecutionsAsync()
            zone = ib.TimezoneTWS or ",".join(sorted(named))
            contracts = {}
            for conid in describe or []:
                details = await ib.reqContractDetailsAsync(Contract(conId=int(conid)))
                if details:
                    contracts[str(conid)] = _contract(details[0].contract)
        finally:
            ib.disconnect()
    finally:
        decoder.parseIBDatetime = parse
    return TwsAnswer(
        server_time=server_time,
        zone=str(zone) if zone else None,
        contracts=contracts,
        fills=[
            TwsFill(
                exec_id=str(fill.execution.execId),
                at=fill.execution.time,
                conid=str(fill.contract.conId),
                shares=float(fill.execution.shares),
                price=float(fill.execution.price),
                account=str(fill.execution.acctNumber or ""),
                side=str(fill.execution.side or ""),
                commission=_commission(fill),
                **{
                    name: value
                    for name, value in _contract(fill.contract).items()
                },
            )
            for fill in fills
        ],
    )


def _quiet_ib_async() -> None:
    """ib_async logs what it receives, account numbers among it. Its
    loggers write nowhere."""
    quiet = logging.getLogger("ib_async")
    quiet.handlers[:] = [logging.NullHandler()]
    quiet.propagate = False
    quiet.setLevel(logging.CRITICAL)


def is_paper(account: str) -> bool:
    return account.upper().startswith("D")


class Capturer:
    """Captures on request, one at a time, for as long as the window is
    open. A final execution-ID verdict does not stop it."""

    def __init__(
        self,
        capture_path: Path,
        log: logging.Logger,
        *,
        ports: tuple[int, ...] = PORTS,
        fetch: Fetch = fetch_from_tws,
        probe: Callable[[int], bool] = listening,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._capture_path = capture_path
        self._log = log
        self._ports = ports
        self._fetch = fetch
        self._probe = probe
        self._clock = clock
        self._lock = threading.Lock()
        # Called after a capture that kept something: the launcher has
        # the server ingest it and the page reload.
        self._on_captured: Callable[[], None] | None = None
        # What the last capture did, for the Sync result: the outcome,
        # the port, the counts, and the class of a failure. Never an ID,
        # a contract or an account.
        self._last: dict = {}

    def on_captured(self, callback: Callable[[], None]) -> None:
        self._on_captured = callback

    def run_report(self) -> dict:
        """One capture, and what it did: {outcome, port, fills, new,
        paper_skipped, error}. What the Sync button runs."""
        outcome = self.run_once()
        return {**self._last, "outcome": outcome}

    def run_once(self) -> str:
        """One capture. Returns what happened, as a code."""
        self._last = {}
        outcome = self._attempt()
        if outcome == "captured" and self._on_captured is not None:
            try:
                self._on_captured()
            except Exception as exc:  # noqa: BLE001 -- the window may be closing
                self._log.info("capture not passed on: %s", type(exc).__name__)
        return outcome

    def _undescribed(self) -> list[str]:
        """Conids of captured fills with no contract description: fills
        captured before the capture kept one. TWS is asked for them."""
        fills = exec_ids.capture_fills(exec_ids.read_json(self._capture_path))
        return sorted({str(f.get("conid")) for f in fills.values() if not f.get("symbol")})

    def _attempt(self) -> str:
        if not self._lock.acquire(blocking=False):
            return "busy"
        try:
            port = next((p for p in self._ports if self._probe(p)), None)
            if port is None:
                self._last = {"ports": list(self._ports)}
                return "no_tws"
            _quiet_ib_async()
            try:
                answer = asyncio.run(self._fetch(port, self._undescribed()))
            except Exception as exc:  # noqa: BLE001 -- the class only: a message can carry a value
                self._log.info("tws capture on port %s did not complete: %s", port, type(exc).__name__)
                self._last = {"port": port, "error": type(exc).__name__}
                return "failed"
            return self._keep(port, answer)
        finally:
            self._lock.release()

    def _keep(self, port: int, answer: TwsAnswer) -> str:
        local_now = self._clock()
        capture = exec_ids.read_json(self._capture_path) or {}
        fills = dict(exec_ids.capture_fills(capture))
        new = paper = 0
        for fill in answer.fills:
            if is_paper(fill.account):
                paper += 1
                continue
            new += fill.exec_id not in fills
            before = fills.get(fill.exec_id) or {}
            fills[fill.exec_id] = {
                "time": fill.at.astimezone(UTC).isoformat(),
                "conid": fill.conid,
                "shares": fill.shares,
                "price": fill.price,
                "side": fill.side,
                # TWS sends a fill's commission report after the fill; a
                # later capture keeps the one an earlier one saw.
                "commission": fill.commission if fill.commission is not None else before.get("commission"),
                **{name: getattr(fill, name) for name in CONTRACT_FIELDS},
            }
        # Fills captured without a contract, described now by conid.
        described = 0
        for kept in fills.values():
            if not kept.get("symbol") and str(kept.get("conid")) in answer.contracts:
                kept.update(answer.contracts[str(kept.get("conid"))])
                described += 1
        captures = list(capture.get("captures") or []) if "fills" in capture else []
        server_time = answer.server_time
        if server_time.tzinfo is None:
            server_time = server_time.replace(tzinfo=UTC)
        captures.append(
            {
                "at": local_now.isoformat(),
                "port": port,
                "fills": len(answer.fills) - paper,
                "new": new,
                "paper_skipped": paper,
                "tws_zone": answer.zone,
                "tws_clock_minus_local_s": round((server_time - local_now).total_seconds()),
            }
        )
        if fills or captures:
            exec_ids.write_json(
                self._capture_path,
                {"format": exec_ids.FORMAT, "fills": fills, "captures": captures[-200:]},
            )
        self._last = {
            "port": port,
            "fills": len(answer.fills) - paper,
            "new": new,
            "paper_skipped": paper,
        }
        self._log.info(
            "tws capture on port %s: fills=%d new=%d paper_skipped=%d described=%d",
            port,
            len(answer.fills) - paper,
            new,
            paper,
            described,
        )
        return "captured"

    def trigger(self) -> None:
        """A capture in the background, unless one is running."""
        threading.Thread(target=self._run_quietly, name="tws-capture", daemon=True).start()

    def every(self, seconds: float, stop: threading.Event) -> None:
        """Capture now and every `seconds` until `stop` is set, which is
        when the window closes. Runs in its own thread."""

        def loop() -> None:
            while not stop.is_set():
                self._run_quietly()
                stop.wait(seconds)

        threading.Thread(target=loop, name="tws-capture-timer", daemon=True).start()

    def _run_quietly(self) -> None:
        try:
            self.run_once()
        except Exception as exc:  # noqa: BLE001 -- never reaches the window
            self._log.info("tws capture failed: %s", type(exc).__name__)
