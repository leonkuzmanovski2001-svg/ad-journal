"""Is TWS's execId the same identifier as Flex's execID, for the same fill?

The measurement the live-fills design waits on, and nothing more: no
fill seen in TWS is ever stored as a fill. The desktop app captures the
executions TWS holds (ad_journal.desktop.capture) into a file under
data/; after each Activity sync that succeeds, this compares the
captured fills against the stored executions and records a verdict
beside it:

  SAME          every captured fill on a day the statements cover was
                found under its own ID, naming the same contract,
                quantity and price;
  DIFFERENT     at least one was found only by contract, quantity,
                price and time -- the same fill under another ID -- or
                an ID named a different fill;
  inconclusive  anything else: no covered fill yet, or some covered
                fill found in neither form.

SAME or DIFFERENT is final only on enough evidence: at least
MIN_FINAL_FILLS covered fills across at least MIN_FINAL_DAYS trading
days. Then the comparison stops and the verdict is no longer recomputed;
before that it is recomputed after every sync, as inconclusive is. A
final SAME is what lets a provisional trade's work carry over by
execution ID, and one quiet day of a handful of fills is too little to
stake that on. The capture goes on regardless, for the journal's
provisional fills.

What is written holds counts, offsets in seconds and zone names --
never an ID, a contract, a price or an account -- because it is shown
on screen and read back by tests/test_exec_ids.py.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.db.models import Execution

SAME, DIFFERENT, INCONCLUSIVE = "SAME", "DIFFERENT", "inconclusive"
FINAL = (SAME, DIFFERENT)
# The evidence a verdict needs before it is final.
MIN_FINAL_FILLS = 10
MIN_FINAL_DAYS = 2
# How far apart in time a fill found by its attributes may be. A fill
# is timestamped to the second on both sides; two minutes allows for a
# clock disagreement without admitting the next fill at the same price.
NEAR = timedelta(minutes=2)
FORMAT = 1


@dataclass(frozen=True)
class Fill:
    exec_id: str
    at: datetime
    conid: str
    shares: float
    price: float


@dataclass(frozen=True)
class Stored:
    exec_id: str
    at: datetime
    conid: str
    quantity: float
    price: float


# ── the files ───────────────────────────────────────────────────────────


def write_json(path: Path, value: dict) -> None:
    """Whole or not at all: the other process may be reading it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(value, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(partial, path)


def read_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def capture_fills(capture: dict | None) -> dict[str, dict]:
    """The captured fills by ID, from either format.

    The first capture tool wrote the fills as the whole file; the
    desktop app writes them under "fills", beside what each capture saw.
    """
    if not capture:
        return {}
    fills = capture.get("fills") if "fills" in capture else capture
    return fills if isinstance(fills, dict) else {}


def _moment(text: str) -> datetime:
    moment = datetime.fromisoformat(str(text).replace(" ", "T"))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def fills_from(capture: dict | None) -> list[Fill]:
    found = []
    for exec_id, fill in capture_fills(capture).items():
        try:
            found.append(
                Fill(
                    exec_id=str(exec_id),
                    at=_moment(fill["time"]),
                    conid=str(fill["conid"]),
                    shares=float(fill["shares"]),
                    price=float(fill["price"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return found


def enough_evidence(verdict: dict | None) -> bool:
    """At least MIN_FINAL_FILLS covered fills across MIN_FINAL_DAYS days."""
    return bool(
        verdict
        and int(verdict.get("covered") or 0) >= MIN_FINAL_FILLS
        and int(verdict.get("days") or 0) >= MIN_FINAL_DAYS
    )


def is_final(verdict: dict | None) -> bool:
    """SAME or DIFFERENT, on enough real fills to stop comparing.

    Read from the counts every time, never from a stored flag, so a
    verdict file recorded under an older rule is held to this one.
    """
    return bool(verdict and verdict.get("verdict") in FINAL and enough_evidence(verdict))


# ── the judgement ───────────────────────────────────────────────────────


def _same_fill(row: Stored, fill: Fill) -> bool:
    return (
        row.conid == fill.conid
        and abs(abs(row.quantity) - abs(fill.shares)) < 1e-9
        and abs(row.price - fill.price) < 1e-6
    )


def judge(fills: list[Fill], stored: list[Stored], zone: ZoneInfo, today: date) -> dict:
    """The verdict on `fills` against `stored`, standing on `today`.

    Only fills from a trading day before today count -- today's are
    not in any statement yet -- and of those only fills on a day some
    stored execution falls on: a day no sync ever covered says nothing
    about identifiers. Days are read in the statement's zone.
    """
    def day(moment: datetime) -> date:
        return moment.astimezone(zone).date()

    earlier = [f for f in fills if day(f.at) < today]
    stored_days = {day(row.at) for row in stored}
    covered = [f for f in earlier if day(f.at) in stored_days]
    by_id = {row.exec_id: row for row in stored}
    # A stored row found by another captured fill's ID is that fill's;
    # it cannot also be this one's under another name.
    claimed = {f.exec_id for f in covered if f.exec_id in by_id}
    unclaimed = [row for row in stored if row.exec_id not in claimed]

    same_id = disagree = by_attributes = neither = 0
    offsets: dict[int, int] = {}
    for fill in covered:
        row = by_id.get(fill.exec_id)
        if row is not None:
            same_id += 1
            disagree += not _same_fill(row, fill)
            offset = round((fill.at - row.at).total_seconds())
            offsets[offset] = offsets.get(offset, 0) + 1
        elif any(_same_fill(r, fill) and abs(r.at - fill.at) <= NEAR for r in unclaimed):
            by_attributes += 1
        else:
            neither += 1

    if not covered:
        verdict = INCONCLUSIVE
    elif by_attributes or disagree:
        verdict = DIFFERENT
    elif neither == 0:
        verdict = SAME
    else:
        verdict = INCONCLUSIVE
    return {
        "verdict": verdict,
        "captured": len(fills),
        "earlier": len(earlier),
        "covered": len(covered),
        "days": len({day(f.at) for f in covered}),
        "same_id": same_id,
        "disagree": disagree,
        "by_attributes": by_attributes,
        "neither": neither,
        # JSON keys are strings; seconds, TWS's time minus the statement's.
        "offsets": {str(k): v for k, v in sorted(offsets.items())},
    }


def due(fills: list[Fill], zone: ZoneInfo, today: date) -> bool:
    """Whether any captured fill is from a trading day before today."""
    return any(f.at.astimezone(zone).date() < today for f in fills)


# ── after a sync ────────────────────────────────────────────────────────


async def _stored_near(session: AsyncSession, fills: list[Fill]) -> list[Stored]:
    """The stored executions that could answer `fills`: by ID, or on a
    day around any of them."""
    windows = []
    for moment in sorted({f.at.astimezone(UTC).date() for f in fills}):
        start = datetime.combine(moment, datetime.min.time(), tzinfo=UTC) - timedelta(days=1)
        windows.append(Execution.executed_at.between(start, start + timedelta(days=3)))
    ids = [f.exec_id for f in fills]
    clauses = [*windows]
    for chunk in range(0, len(ids), 500):
        clauses.append(Execution.exec_id.in_(ids[chunk : chunk + 500]))
    if not clauses:
        return []
    rows = await session.execute(
        select(
            Execution.exec_id,
            Execution.executed_at,
            Execution.conid,
            Execution.quantity,
            Execution.price,
        )
        .where(or_(*clauses))
        # The statement's fills only: a provisional one is TWS's own fill,
        # and would find itself.
        .where(Execution.provisional.is_(False))
    )
    return [
        Stored(
            exec_id=exec_id,
            at=at if at.tzinfo else at.replace(tzinfo=UTC),
            conid=str(conid),
            quantity=float(quantity),
            price=float(price),
        )
        for exec_id, at, conid, quantity, price in rows
    ]


async def after_sync(
    session: AsyncSession,
    capture_path: Path,
    verdict_path: Path,
    zone: ZoneInfo,
    now: datetime,
    sync_run_id: int | None,
) -> dict | None:
    """Compare and record, after an Activity sync succeeded.

    Nothing when there is no capture, when no captured fill is from an
    earlier trading day, or when the recorded verdict is already final.
    Returns what was recorded.
    """
    previous = read_json(verdict_path)
    if is_final(previous):
        return None
    capture = read_json(capture_path)
    fills = fills_from(capture)
    today = now.astimezone(zone).date()
    if not fills or not due(fills, zone, today):
        return None

    stored = await _stored_near(session, fills)
    verdict = judge(fills, stored, zone, today)
    captures = (capture or {}).get("captures") or []
    verdict.update(
        {
            "format": FORMAT,
            "decided_at": now.astimezone(UTC).isoformat(),
            "sync_run_id": sync_run_id,
            "statement_zone": zone.key,
            # What TWS said about its own clock, as captured.
            "tws_zones": sorted({str(c.get("tws_zone")) for c in captures if c.get("tws_zone")}),
            "tws_clock_minus_local_s": sorted(
                {int(c["tws_clock_minus_local_s"]) for c in captures if "tws_clock_minus_local_s" in c}
            ),
            # Shown once: a verdict the person has seen stays seen until
            # it changes.
            "seen": bool(previous and previous.get("verdict") == verdict["verdict"] and previous.get("seen")),
        }
    )
    verdict["final"] = is_final(verdict)
    write_json(verdict_path, verdict)
    return verdict


def mark_seen(verdict_path: Path) -> bool:
    verdict = read_json(verdict_path)
    if verdict is None:
        return False
    if not verdict.get("seen"):
        verdict["seen"] = True
        write_json(verdict_path, verdict)
    return True


# ── in words ────────────────────────────────────────────────────────────


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _offsets_in_words(offsets: dict) -> str:
    if not offsets:
        return ""
    if set(offsets) == {"0"}:
        return "TWS's fill times agreed with the statement's to the second."
    parts = [
        f"{int(seconds):+d} s on {_n(count, 'fill', 'fills')}"
        for seconds, count in sorted(offsets.items(), key=lambda kv: int(kv[0]))
    ]
    return "TWS's fill times minus the statement's: " + ", ".join(parts) + "."


def describe(verdict: dict | None, capture: dict | None) -> dict | None:
    """{verdict, title, detail, line, seen, final} for the app, or None
    when there is nothing to say."""
    captured = len(capture_fills(capture))
    if verdict is None:
        if not captured:
            return None
        return {
            "verdict": None,
            "title": "",
            "detail": "",
            "line": f"Exec-ID check: {_n(captured, 'fill', 'fills')} captured from TWS, "
            "waiting for the sync that covers them.",
            "seen": True,
            "final": False,
        }

    word = verdict.get("verdict")
    covered = int(verdict.get("covered") or 0)
    days = int(verdict.get("days") or 0)
    offsets = _offsets_in_words(verdict.get("offsets") or {})
    final = is_final(verdict)
    if word in FINAL and not final:
        so_far = "the same way" if word == SAME else "differently"
        title = "Exec-ID check: not decided yet."
        detail = (
            f"So far TWS and the Activity statement name fills {so_far}: "
            f"{_n(covered, 'captured fill', 'captured fills')} on {_n(days, 'day', 'days')} "
            f"compared. A verdict needs at least {MIN_FINAL_FILLS} fills across "
            f"{MIN_FINAL_DAYS} trading days before it is final, so live fills are "
            f"not matched on execution ID yet. {offsets} The comparison runs again "
            "after the next sync."
        )
        line = (
            f"Exec-ID check: {word} so far ({_n(covered, 'fill', 'fills')}, "
            f"{_n(days, 'day', 'days')}; final at {MIN_FINAL_FILLS} over {MIN_FINAL_DAYS})."
        )
    elif word == SAME:
        title = "TWS and the Activity statement name fills the same way."
        detail = (
            f"All {_n(covered, 'captured fill', 'captured fills')} on "
            f"{_n(days, 'day', 'days')} the statement covers were found under the "
            "same execution ID, with the same contract, quantity and price. "
            f"{offsets} Matching live fills on execution ID is supported by this. "
            "The comparison has stopped; capturing goes on for the journal's live fills."
        )
        line = f"Exec-ID check: SAME ({_n(covered, 'fill', 'fills')}, {_n(days, 'day', 'days')})."
    elif word == DIFFERENT:
        other = int(verdict.get("by_attributes") or 0)
        wrong = int(verdict.get("disagree") or 0)
        reasons = []
        if other:
            reasons.append(
                f"{_n(other, 'fill was', 'fills were')} in the statement under another ID "
                "(found by contract, quantity, price and time)"
            )
        if wrong:
            reasons.append(f"{_n(wrong, 'ID named', 'IDs named')} a different fill")
        title = "TWS and the Activity statement do not name fills the same way."
        detail = (
            f"Of {_n(covered, 'captured fill', 'captured fills')} the statement covers, "
            + "; ".join(reasons)
            + ". Matching live fills on execution ID would be guessing. "
            f"{offsets} The comparison has stopped; capturing goes on for the journal's live fills."
        )
        line = f"Exec-ID check: DIFFERENT ({_n(covered, 'fill', 'fills')} compared)."
    else:
        if covered == 0:
            title = "Exec-ID check: not decided yet."
            detail = (
                f"None of the {_n(captured, 'captured fill', 'captured fills')} is on "
                "a day the synced statements cover yet. The comparison runs again after the next sync."
            )
        else:
            missing = int(verdict.get("neither") or 0)
            title = "Exec-ID check: not decided yet."
            detail = (
                f"{_n(missing, 'covered fill was', 'covered fills were')} found neither "
                "by ID nor by contract, quantity, price and time, so nothing can be "
                f"concluded. {offsets} The comparison runs again after the next sync."
            )
        line = f"Exec-ID check: inconclusive so far ({_n(captured, 'fill', 'fills')} captured)."

    return {
        "verdict": word,
        "title": title,
        "detail": " ".join(detail.split()),
        "line": line,
        "seen": bool(verdict.get("seen")),
        "final": final,
    }
