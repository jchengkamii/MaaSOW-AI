"""Read the AI model usage ledger for the desktop settings panel."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .storage import AI_BUDGET_LEDGER
from .vision import USD


def usage_totals(path: Path = AI_BUDGET_LEDGER) -> dict[str, int | float]:
    if not path.is_file():
        return {"requests": 0, "estimated_usd": 0, "pending_requests": 0, "reserved_usd": 0}

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        requests, cost, pending, reserved = db.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(cost), 0),
                   COUNT(CASE WHEN settled = 0 THEN 1 END),
                   COALESCE(SUM(CASE WHEN settled = 0 THEN cost ELSE 0 END), 0)
            FROM requests
            """
        ).fetchone()
    return {
        "requests": requests,
        "estimated_usd": cost / USD,
        "pending_requests": pending,
        "reserved_usd": reserved / USD,
    }


if __name__ == "__main__":
    print(json.dumps(usage_totals()))
