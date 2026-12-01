"""NDJSON worker for the MaaSOW-AI client."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from threading import Event, Thread

from . import presets
from .vision import (
    MODELS, PROVIDER_BY_URL, BudgetLedger, AutomationBlocked, VisionClient,
)

PROJECT_DIR = Path(__file__).resolve().parents[2]
CACHE_DIR = PROJECT_DIR / "cache" / "ai_radar"
MAX_REQUEST_BYTES = 12_000


def _request(stream) -> dict:
    raw = stream.readline(MAX_REQUEST_BYTES + 1)
    if not raw or len(raw) > MAX_REQUEST_BYTES:
        raise AutomationBlocked("AI 执行器没有收到有效请求")
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError):
        raise AutomationBlocked("AI 执行器请求必须是有效的 UTF-8 JSON") from None
    if not isinstance(value, dict) or value.get("mode") not in ("presets", "probe", "run", "replay"):
        raise AutomationBlocked("请选择连接测试、任务运行或雷达重放")
    goal = value.get("goal") if value["mode"] == "run" else ""
    if goal is None:
        goal = ""
    if not isinstance(goal, str) or len(goal) > 1000 or len(goal.encode("utf-8", errors="replace")) > 3200:
        raise AutomationBlocked("任务目标必须在 1000 字符以内")
    value["goal"] = goal.strip()
    return value


def _listen(stream, stopped, stop_callbacks):
    for raw in iter(lambda: stream.readline(MAX_REQUEST_BYTES + 1), b""):
        try:
            value = json.loads(raw)
        except (UnicodeError, ValueError):
            continue
        if isinstance(value, dict) and value.get("type") == "cancel":
            stopped.set()
            for stop in tuple(stop_callbacks):
                stop()
            return


def _worker(request, stopped, emit, stop_callbacks):
    ledger = None
    game = None
    diagnostics = None
    failure = None

    def check_stop():
        if stopped.is_set():
            raise InterruptedError("用户停止了 AI 任务")

    try:
        check_stop()
        mode = request["mode"]
        picked = None
        options = {}
        goal = request.get("goal", "")
        autonomous = mode == "run" and bool(goal)
        direct_radar = False
        onboarding = None
        catalog = []
        preset_issue = ""

        def progress(message):
            emit({"type": "progress", "message": message})

        if mode == "run":
            from .diagnostics import LocalDiagnosticSession
            from agent.custom.action.onboarding.knowledge import (
                Onboarding, is_onboarding_goal, is_sect_repair_goal,
            )

            preset_id = request.get("preset_id")
            diagnostics = LocalDiagnosticSession(PROJECT_DIR, CACHE_DIR, f"{preset_id}\n{goal}", progress, check_stop)
            onboarding_goal = is_onboarding_goal(goal)
            radar_goal = False
            if goal and not onboarding_goal:
                from agent.custom.action.ai_radar.workflow import is_radar_clear_goal

                radar_goal = is_radar_clear_goal(goal)
            try:
                catalog = presets.load_presets()
            except AutomationBlocked as exc:
                if not autonomous:
                    raise
                preset_issue = str(exc)
            if preset_id is not None:
                picked = next((preset for preset in catalog if preset["id"] == preset_id), None)
                if picked is None:
                    preset_issue = preset_issue or "当前版本没有该日常预设"
                    if not autonomous:
                        raise AutomationBlocked(preset_issue)
                else:
                    options = presets.options_for(picked, request.get("options"))
            elif not autonomous:
                raise AutomationBlocked("请输入任务目标，或选择一个预设直接运行")
            elif radar_goal:
                picked = next((preset for preset in catalog if preset["id"] == presets.RADAR_PRESET), None)
                if picked is not None:
                    options = presets.options_for(picked, request.get("options"))
            direct_radar = (
                picked is not None and picked["id"] == presets.RADAR_PRESET
                and (not goal or radar_goal)
            )
            autonomous = autonomous and not direct_radar

            if autonomous and onboarding_goal:
                onboarding = Onboarding(repair_only=is_sect_repair_goal(goal))
                progress("已加载 GM15 知识，本次停在宗门主堡修复完成"
                         if onboarding.repair_only else "已加载 GM15 知识：新手关卡、主城建设、章节领奖、执事堂和世界地图")

        if mode in ("probe", "run") and not direct_radar:
            ledger = BudgetLedger(
                CACHE_DIR / "budget.sqlite3", request.get("budget_usd", 1), autonomous=autonomous,
                max_requests=onboarding.requests if onboarding else None,
            )

            model = VisionClient(request.get("base_url"), request.get("model"), request.get("api_key"),
                                 ledger, check_stop)
        if mode == "presets":
            outcome = {
                "presets": presets.load_presets(),
                "models_by_endpoint": {url: MODELS[provider] for url, provider in PROVIDER_BY_URL.items()},
            }
            message = "已加载内置日常预设"
        elif mode == "probe":
            progress("正在验证模型的图像识别与结构化返回")
            model.probe()
            outcome = {}
            message = "模型连接通过，已验证图像识别与结构化输出"
        elif mode == "run" and not autonomous and picked["case_id"] is not None:
            progress(f"正在请模型确认预设「{picked['label']}」")
            presets.approve(model, picked, options, request["goal"])
            outcome = presets.execute_worker(picked, options, stopped, progress, stop_callbacks)
            message = outcome.pop("message")
        else:
            path = CACHE_DIR / "last-success.json"
            if mode == "replay" and not path.is_file():
                raise AutomationBlocked("尚无通过完成状态验收的本地雷达流程")
            if onboarding is not None:
                from .game import Game

                game = Game(stopped, progress)
            else:
                from agent.custom.action.ai_radar.game import RadarGame

                game = RadarGame(stopped, progress)
            stop_callbacks.append(game.stop)
            if autonomous:
                progress(f"{preset_issue}，继续根据画面执行任务" if preset_issue
                         else "正在观察游戏画面，按你的任务选择可用预设或自主操作")
                if onboarding is not None:
                    from agent.custom.action.onboarding.autonomous import OnboardingFlow

                    agent = OnboardingFlow(game, model, CACHE_DIR, progress, stop_callbacks, onboarding)
                    agent.diagnostics = diagnostics
                    outcome = agent.run(goal)
                else:
                    from agent.custom.action.ai_radar.automation import RadarAutomation

                    agent = RadarAutomation(game, model, CACHE_DIR, progress, stop_callbacks)
                    agent.diagnostics = diagnostics
                    outcome = agent.run(goal, catalog, picked, options)
                message = outcome.pop("message")
            else:
                from agent.custom.action.ai_radar.workflow import RadarFlow

                flow = RadarFlow(game, path, progress)
                if mode == "run":
                    progress(f"运行本地预设「{picked['label']}」")
                    outcome = flow.run(None)
                    message = "已确认同一雷达事件完成并保存本地流程"
                else:
                    outcome = flow.replay()
                    message = "已重放本地流程并重新验证事件完成"
        result = {"ok": True, "status": "success", "message": message, **outcome}
    except InterruptedError:
        result = {"ok": False, "status": "cancelled", "message": "用户停止了 AI 任务"}
    except AutomationBlocked as exc:
        failure = exc
        result = {"ok": False, "status": "blocked", "message": str(exc)}
    except Exception as exc:
        failure = exc
        result = {"ok": False, "status": "failed",
                  "message": "AI 任务遇到本地运行错误，请核对 Python、MaaFramework 及游戏窗口"}
    finally:
        if game is not None:
            stop_callbacks.remove(game.stop)
            game.close()
    if diagnostics is not None and result["status"] != "cancelled":
        try:
            if result["ok"]:
                diagnostics.clear_recent()
            else:
                check_stop()
                if failure is not None:
                    diagnostics.record(failure, "task")
                if recovery := diagnostics.finish():
                    result["message"] = f"{result['message']}。{recovery}"
        except InterruptedError:
            result = {"ok": False, "status": "cancelled", "message": "用户停止了 AI 任务"}
    metrics = ledger.metrics() if ledger is not None else {"api_requests": 0, "spent_usd": 0}
    emit({"type": "result", **result, **metrics})
    return 0 if result["ok"] else 1


def main() -> int:
    # Reserve the original stdout pipe for NDJSON. Framework diagnostics go
    # to stderr so an ordinary Maa log cannot masquerade as a protocol event.
    wire = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", newline="\n")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())

    def emit(event):
        wire.write(json.dumps(event, ensure_ascii=False) + "\n")
        wire.flush()

    with wire:
        stream = os.fdopen(sys.stdin.fileno(), "rb", buffering=0, closefd=False)
        try:
            request = _request(stream)
        except AutomationBlocked as exc:
            emit({"type": "result", "ok": False, "status": "blocked", "message": str(exc)})
            return 1
        if request["mode"] in ("run", "replay"):
            # Native NumPy/Maa initialization must precede the Windows pipe reader.
            from . import game as _game  # noqa: F401

        stopped = Event()
        stop_callbacks = []
        Thread(target=_listen, args=(stream, stopped, stop_callbacks), daemon=True).start()
        return _worker(request, stopped, emit, stop_callbacks)

