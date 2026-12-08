"""Is TWS's execId the same identifier as Flex's ibExecID, for the same fill?

The desktop app answers this by itself: it captures TWS's fills while
it is open (ad_journal.desktop.capture) and judges them after each
Activity sync that succeeds (ad_journal.services.exec_ids), showing the
verdict once and then as a line under the Sync button. This is the
same code by hand, for a look without the window. It prints counts,
offsets and zones -- never an ID, a contract, a price or an account.

  python tools/verify_exec_ids.py capture [--port 7496]
  python tools/verify_exec_ids.py compare

`capture` writes data/tws_fills_capture.json, as the app does.
`compare` judges it against the stored executions and prints the
verdict without recording it; the app records its own after a sync.

Needs the desktop extra (ib_async). Reads the SQLite database at
data/ad_journal.db.
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "backend"))

from ad_journal.desktop.capture import Capturer  # noqa: E402
from ad_journal.services import exec_ids  # noqa: E402

CAPTURE = REPO / "data" / "tws_fills_capture.json"
DB = REPO / "data" / "ad_journal.db"


def capture(port: int) -> None:
    log = logging.getLogger("verify_exec_ids")
    log.addHandler(logging.StreamHandler(sys.stdout))
    log.setLevel(logging.INFO)
    outcome = Capturer(CAPTURE, log, ports=(port,)).run_once()
    print(f"capture: {outcome}")


def compare(zone_name: str) -> None:
    fills = exec_ids.fills_from(exec_ids.read_json(CAPTURE))
    if not fills:
        sys.exit("Nothing captured yet.")
    db = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    stored = [
        exec_ids.Stored(
            exec_id=exec_id,
            at=exec_ids._moment(at),
            conid=str(conid),
            quantity=float(quantity),
            price=float(price),
        )
        for exec_id, conid, quantity, price, at in db.execute(
            "select exec_id, conid, quantity, price, executed_at from executions"
            " where provisional = 0"
        )
    ]
    zone = ZoneInfo(zone_name)
    verdict = exec_ids.judge(fills, stored, zone, datetime.now(UTC).astimezone(zone).date())
    print(json.dumps(verdict, indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("step", choices=["capture", "compare"])
    parser.add_argument("--port", type=int, default=7496)
    parser.add_argument("--zone", default="America/New_York", help="FLEX_STATEMENT_TIMEZONE")
    args = parser.parse_args()
    capture(args.port) if args.step == "capture" else compare(args.zone)
