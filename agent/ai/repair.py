"""Apply a local recognition edit only after replay and project tests."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from agent.custom.action.auto_help.automation_mutex import AutomationMutex

from .diagnostics import RepairProbe

TUNING_FILE = Path("agent/ai/recognition_tuning.py")
TEST_TIMEOUT = 60
TEST_RUNNER = """
import json
import sys
import unittest

def offline(event, args):
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system", "os.spawn", "os.exec"):
        raise PermissionError("Repair verification runs offline")

sys.addaudithook(offline)
sys.path.insert(0, '.')
from agent.ai import recognition_tuning
from agent.ai.diagnostics import RepairProbe
from agent.ai.repair import probes_pass
with open("repair-probes.json", encoding="utf-8") as source:
    probes = [RepairProbe(**item) for item in json.load(source)]
if not probes_pass(probes, getattr(recognition_tuning, probes[-1].setting)):
    raise SystemExit("The staged recognition parameters failed to replay the recorded evidence")
suite = unittest.defaultTestLoader.discover('tests')
if not suite.countTestCases():
    raise SystemExit('No project tests were found')
result = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(0 if result.wasSuccessful() else 1)
"""


class RepairRejected(RuntimeError):
    pass


@dataclass(frozen=True)
class Rule:
    minimum: float
    maximum: float
    description: str
    strict: bool = False

    def accepts(self, observed, value):
        return observed < value if self.strict else observed <= value


RULES = {
    "NAVIGATION_PATCH_DELTA": Rule(20, 28, "已验证导航控件的图块平均变化上限", strict=True),
    "RADAR_MARKER_SHIFT": Rule(12, 16, "同一模板雷达标记的中心最大偏移像素"),
    "RADAR_FORWARD_MAX_Y": Rule(.98, .99, "已锚定的雷达前往按钮中心最大纵坐标比例"),
}


def suggest_value(probes: list[RepairProbe]) -> str:
    setting = probes[-1].setting
    observed = max(probe.observed for probe in probes)
    if setting == "RADAR_MARKER_SHIFT":
        return str(math.ceil(observed))
    if setting == "RADAR_FORWARD_MAX_Y":
        return f"{math.ceil(observed * 10000) / 10000:.4f}"
    return f"{(math.floor(observed * 10) + 1) / 10:.1f}"


def probes_pass(probes: list[RepairProbe], value: float) -> bool:
    setting, current = probes[-1].setting, probes[-1].current
    rule = RULES[setting]
    return all(probe.setting == setting and probe.current == current
               and not rule.accepts(probe.observed, current)
               and rule.accepts(probe.observed, value) for probe in probes)


def _candidate(original, setting, current, value):
    expression = re.compile(rb"(?m)^(" + setting.encode() + rb" = )(\d{1,2}(?:\.\d{1,4})?)(?=\r?$)")
    matches = list(expression.finditer(original))
    if len(matches) != 1 or float(matches[0][2]) != current:
        raise RepairRejected("识别源码已变化，无法对原参数应用候选修复")
    return expression.sub(lambda match: match[1] + value.encode(), original, count=1)


def _test_candidate(root, candidate, probes, check_stop):
    # Use the running interpreter and an explicit staged import root. The
    # embedded Windows interpreter still has the installation on sys.path.
    with tempfile.TemporaryDirectory(prefix="maasow-ai-repair-") as temporary:
        stage = Path(temporary)
        for name in ("agent", "resource", "tests"):
            check_stop()
            shutil.copytree(root / name, stage / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for name in ("interface.json", "generate_interface.py", "tools/build_distribution.py"):
            destination = stage / name
            destination.parent.mkdir(exist_ok=True)
            shutil.copy2(root / name, destination)
        (stage / TUNING_FILE).write_bytes(candidate)
        (stage / "repair-probes.json").write_text(json.dumps([asdict(probe) for probe in probes]), encoding="utf-8")
        check_stop()
        with tempfile.TemporaryFile() as output:
            with subprocess.Popen(
                [sys.executable, "-I", "-B", "-X", "utf8", "-c", TEST_RUNNER], cwd=stage,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as process:
                until = time.monotonic() + TEST_TIMEOUT
                try:
                    while process.poll() is None:
                        check_stop()
                        if time.monotonic() >= until:
                            raise RepairRejected("项目测试超时")
                        time.sleep(.1)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                output.seek(max(0, output.tell() - 4096))
                tail = output.read().decode("utf-8", errors="replace")
            if process.returncode:
                raise RepairRejected(f"项目测试失败。{tail[-1800:]}")
            count = re.search(r"Ran (\d+) tests? in", tail)
            if count is None or int(count[1]) < 1:
                raise RepairRejected("项目测试没有返回可核对的用例数")
            return int(count[1])


def verify_and_apply(root: Path, probes: list[RepairProbe], value: str, progress, check_stop):
    check_stop()
    if not probes or probes[-1].setting not in RULES:
        raise RepairRejected("当前拦截没有可重放的识别误差，已保留原规则")
    setting, current = probes[-1].setting, probes[-1].current
    rule = RULES[setting]
    if not re.fullmatch(r"\d{1,2}(?:\.\d{1,4})?", value):
        raise RepairRejected("候选修复必须是一个十进制数")
    proposed = float(value)
    if (not rule.minimum <= proposed <= rule.maximum
            or (setting == "RADAR_MARKER_SHIFT" and not proposed.is_integer())):
        raise RepairRejected("候选修复超出对应识别参数的范围")
    if not probes_pass(probes, proposed):
        raise RepairRejected("候选修复没有通过失败样本重放")

    root = root.resolve()
    path = root / TUNING_FILE
    if path.resolve() != path:
        raise RepairRejected("识别源码不在项目的预期路径")
    original = path.read_bytes()
    candidate = _candidate(original, setting, current, value)
    progress(f"已重放 {len(probes)} 条失败记录，正在隔离目录运行项目测试")
    count = _test_candidate(root, candidate, probes, check_stop)
    check_stop()
    mutex = AutomationMutex(root / "cache" / "ai_radar" / "repair.lock")
    temporary = None
    try:
        if not mutex.acquire(timeout=1):
            raise RepairRejected("另一个诊断正在应用修复")
        if path.resolve() != path or path.read_bytes() != original:
            raise RepairRejected("测试期间源码已变化，需要基于新版本重新诊断")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(candidate)
            output.flush()
            os.fsync(output.fileno())
        check_stop()
        if path.read_bytes() != original:
            raise RepairRejected("应用前源码已变化，需要基于新版本重新诊断")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        mutex.close()
    progress(f"{count} 项项目测试通过，已应用 {TUNING_FILE.as_posix()} 中的 {setting}，新值为 {value}")
    return {"file": TUNING_FILE.as_posix(), "setting": setting, "before": current, "after": proposed,
            "replayed": len(probes), "tests_passed": count}
