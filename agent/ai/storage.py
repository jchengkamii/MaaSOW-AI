"""Durable execution records shared by autonomous tasks and verified replays."""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import tempfile

AI_CACHE_DIR = Path(__file__).resolve().parents[2] / "cache" / "ai_radar"
AI_BUDGET_LEDGER = AI_CACHE_DIR / "budget.sqlite3"

PENDING_DISPATCH = "pending-dispatch.json"
AUTONOMOUS_PENDING = "autonomous-pending-dispatch.json"


def save_record(path: Path, flow: dict, check_stop: Callable[[], None]):
    check_stop()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w",
                                         suffix=".tmp", delete=False) as output:
            temp_path = Path(output.name)
            json.dump(flow, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        check_stop()
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
