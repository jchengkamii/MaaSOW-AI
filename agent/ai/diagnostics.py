"""Explain repeated automation failures from the evidence recorded at the decision."""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import time
from traceback import walk_tb

import numpy as np

from .storage import save_record
from .vision import AutomationBlocked

SOURCE_FILES = frozenset({
    "agent/ai/autonomous.py", "agent/ai/game.py", "agent/ai/presets.py", "agent/ai/vision.py",
    "agent/custom/action/ai_radar/automation.py", "agent/custom/action/ai_radar/battle.py",
    "agent/custom/action/ai_radar/workflow.py", "agent/custom/action/onboarding/autonomous.py",
    "agent/custom/action/onboarding/knowledge.py",
})


@dataclass(frozen=True)
class RepairProbe:
    setting: str
    observed: float
    current: float


class RecognitionBlocked(AutomationBlocked):
    def __init__(self, message: str, rule: str, *, details: dict, probe: RepairProbe | None = None):
        super().__init__(message)
        self.rule = rule
        self.details = details
        self.probe = probe


def hit_evidence(hit):
    box = hit.box
    return {"text": hit.text[:64], "box": [box.x, box.y, box.w, box.h], "score": hit.score}


class LocalDiagnosticSession:
    """Source excerpts and evidence stay in the local report, outside model I/O."""

    def __init__(self, root: Path, cache: Path, task: str, progress, check_stop):
        self.root = root.resolve()
        self.report_path = cache / "last-diagnosis.json"
        self.retry_path = cache / "last-failures.json"
        self.task = hashlib.sha256(task.encode()).hexdigest()
        self.progress = progress
        self.check_stop = check_stop
        self.events = deque(maxlen=6)
        self.probes = deque(maxlen=6)
        self.screens = deque(maxlen=6)
        self.last_error = None
        self.repeated = False
        self.requested = False
        self.previous = self._previous_failures()

    def _previous_failures(self):
        try:
            with self.retry_path.open(encoding="utf-8") as source:
                data = json.loads(source.read(16_384))
            if data["task"] == self.task and 0 <= time.time() - data["time"] <= 900:
                return set(data["keys"][:6])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return set()

    def _locations(self, error):
        locations = []
        for frame, line in walk_tb(error.__traceback__):
            try:
                file = Path(frame.f_code.co_filename).resolve().relative_to(self.root).as_posix()
            except (ValueError, OSError):
                continue
            if file in SOURCE_FILES:
                locations.append({"file": file, "line": line, "function": frame.f_code.co_name})
        return locations[-2:]

    def record(self, error, action, frame=None):
        if error is self.last_error or self.repeated or self.requested:
            return self.repeated
        if self.last_error is not None and error.__cause__ is self.last_error:
            return self.repeated
        locations = self._locations(error)
        if not locations:
            return False
        self.last_error = error
        site = locations[-1]
        evidence = isinstance(error, RecognitionBlocked)
        rule = error.rule if evidence else type(error).__name__
        details = error.details if evidence else {}
        probe = error.probe if evidence else None
        label = details.get("control", details.get("template", ""))
        key = f"{site['file']}:{site['line']}:{rule}:{label}"
        event = {"key": key, "rule": rule, "action": action, "message": str(error)[:200],
                 "source": locations, "details": details}
        if frame is not None:
            event["screen"] = {"size": [frame.width, frame.height], "radar": frame.radar}
        if probe is not None:
            event["measurement"] = asdict(probe)
        self.events.append(event)
        self.probes.append(probe)
        repeated_rule = key in self.previous or sum(item["key"] == key for item in self.events) >= 2
        sample = None if frame is None else frame.pixels[::32, ::32, :3].astype(np.int16)
        self.screens.append(sample)
        same_screen_failures = sample is not None and sum(
            old is not None and old.shape == sample.shape and float(np.abs(old - sample).mean()) < 12
            for old in self.screens
        ) >= 3
        self.repeated = repeated_rule or same_screen_failures
        self._save(self.retry_path, {"task": self.task, "time": time.time(),
                                     "keys": [item["key"] for item in self.events]})
        return self.repeated

    def clear_recent(self):
        if not self.events and not self.previous:
            return
        self.events.clear()
        self.probes.clear()
        self.screens.clear()
        self.previous.clear()
        self._save(self.retry_path, {"task": self.task, "time": time.time(), "keys": []})

    def _save(self, path, data):
        try:
            save_record(path, data, self.check_stop)
        except InterruptedError:
            raise
        except OSError:
            self.progress("诊断记录写入失败")

    def _source_excerpts(self, latest):
        excerpts = []
        for site in latest["source"]:
            path = self.root / site["file"]
            try:
                if not path.resolve().is_relative_to(self.root):
                    continue
                lines = path.read_text(encoding="utf-8-sig").splitlines()
            except (OSError, UnicodeError):
                continue
            line = site["line"]
            excerpts.append({**site, "excerpt": [[i + 1, lines[i][:180]]
                             for i in range(max(0, line - 6), min(line + 4, len(lines)))]})
        return excerpts

    @staticmethod
    def _finding(event, probe, description):
        details = event["details"]
        if probe is not None:
            return f"{description}为 {probe.current}，唯一可复核候选的测量值为 {probe.observed:.4f}"
        if event["rule"] in {"restricted_near_click", "restricted_scene"}:
            hits = details.get("hits", [])
            if hits:
                evidence = "、".join(f"「{hit['text']}」{hit['box']}" for hit in hits[:2])
                return f"{event['message']}。命中的 OCR 文字与识别框为 {evidence}"
        return event["message"]

    def finish(self):
        if not self.events:
            return None
        self.check_stop()
        events = list(self.events)
        report = {"time": time.time(), "failures": events, "status": "recorded"}
        if not (self.repeated or self.requested):
            self._save(self.report_path, report)
            return None

        from .repair import RULES, RepairRejected, suggest_value, verify_and_apply

        latest = events[-1]
        site = latest["source"][-1]
        self.progress(f"开始本地诊断 {site['file']}:{site['line']}")
        probe = self.probes[-1]
        description = RULES[probe.setting].description if probe is not None else ""
        finding = self._finding(latest, probe, description)
        report.update(status="diagnosed", finding=finding, source=self._source_excerpts(latest))
        self.progress(f"诊断结果：{finding}")
        if probe is None or not self.repeated:
            self._save(self.report_path, report)
            return None

        checks = [item for item in self.probes if item is not None and item.setting == probe.setting]
        try:
            value = suggest_value(checks)
            report["patch"] = verify_and_apply(self.root, checks, value, self.progress, self.check_stop)
            report["status"] = "applied"
        except InterruptedError:
            raise
        except (RepairRejected, OSError) as exc:
            report.update(status="repair_blocked", reason=str(exc)[:250])
            self.progress(f"诊断或修复未完成：{report['reason']}")
        self._save(self.report_path, report)

        if report["status"] == "applied":
            self.clear_recent()
            return "已验证并应用识别修复，下次任务将加载。当前游戏任务仍待完成"
        return None
