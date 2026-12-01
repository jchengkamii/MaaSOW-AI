"""NDJSON worker for the MaaSOW-AI client."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from threading import Event, Thread

from . import presets
from .conversation import choose_route, compact, request_intent, respond
from .review import ReviewStore, conversation_id, review_requested, review_subject, revise, task_key
from .steering import Steering
from .storage import AI_BUDGET_LEDGER, AI_CACHE_DIR as CACHE_DIR
from .vision import (
    MODELS, PROVIDER_BY_URL, BudgetLedger, AutomationBlocked, VisionClient,
)

PROJECT_DIR = Path(__file__).resolve().parents[2]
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


def _listen(stream, stopped, stop_callbacks, steering=None):
    for raw in iter(lambda: stream.readline(MAX_REQUEST_BYTES + 1), b""):
        try:
            value = json.loads(raw)
        except (UnicodeError, ValueError):
            continue
        if not isinstance(value, dict):
            continue
        if value.get("type") == "cancel":
            stopped.set()
            for stop in tuple(stop_callbacks):
                stop()
            return
        if steering is not None and value.get("type") == "followup":
            message_id, text = value.get("id"), value.get("text")
            if isinstance(message_id, str) and isinstance(text, str) and text.strip():
                steering.submit(message_id, text)


def _worker(request, stopped, emit, stop_callbacks, steering=None):
    from sqlite3 import Error as StorageError
    from time import monotonic

    from .vision import InvalidModelAction

    ledger = None
    model = None
    game = None
    diagnostics = None
    failure = None
    attempt = None
    facts = {}
    learned = None
    local_recovery = False

    def check_stop():
        if stopped.is_set():
            raise InterruptedError("用户停止了 AI 任务")

    def report_settlement(values):
        facts.clear()
        facts.update(values)

    def check_model():
        check_stop()
        if autonomous and steering is not None:
            steering.check()

    def connect_model(extended=False, max_requests=None):
        nonlocal ledger, model
        ledger = BudgetLedger(
            AI_BUDGET_LEDGER, request.get("budget_usd", 1), autonomous=extended,
            max_requests=max_requests,
        )
        model = VisionClient(request.get("base_url"), request.get("model"), request.get("api_key"),
                             ledger, check_model)

    try:
        check_stop()
        mode = request["mode"]
        picked = None
        options = {}
        goal = request.get("goal", "")
        autonomous = mode == "run" and bool(goal)
        direct_radar = False
        direct_chronicle = False
        conversation = False
        feedback = False
        review_target = None
        resolve_intent = False
        onboarding = None
        catalog = []
        preset_issue = ""
        review_store = ReviewStore(CACHE_DIR / "task_reviews.sqlite3")

        def progress(message):
            emit({"type": "progress", "message": message})

        if mode == "run":
            from .diagnostics import LocalDiagnosticSession
            from agent.custom.action.onboarding.knowledge import (
                Onboarding, is_onboarding_goal, is_sect_repair_goal,
            )

            selected_preset_id = request.get("preset_id")
            preset_id = selected_preset_id
            feedback = review_requested(goal)
            chronicle_goal = not feedback and presets.is_demon_chronicle_goal(goal)
            if chronicle_goal:
                preset_id = presets.DEMON_CHRONICLE_PRESET
            direct_chronicle = (preset_id == presets.DEMON_CHRONICLE_PRESET
                                and not feedback and (chronicle_goal or not goal))
            if not direct_chronicle and not feedback:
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
            task_names = {compact(text): item for item in catalog for text in (item["label"], item["goal"])}
            intent = request_intent(goal, task_names, onboarding_goal or radar_goal)
            conversation = feedback or (not direct_chronicle and intent == "reply")
            matched_preset = task_names.get(compact(goal)) if intent == "execute" and not direct_chronicle else None
            if matched_preset is not None:
                preset_id = matched_preset["id"]
            elif intent == "execute" and radar_goal and not direct_chronicle:
                preset_id = presets.RADAR_PRESET
            supplied_options = request.get("options") if preset_id == selected_preset_id else None
            if conversation:
                picked = next((item for item in catalog if item["id"] == preset_id), None)
                diagnostics = None
                if feedback:
                    subject = review_subject(goal, catalog) or (picked["id"] if picked else None)
                    review_target = review_store.latest(subject, conversation_id(request))
            elif preset_id is not None:
                picked = next((preset for preset in catalog if preset["id"] == preset_id), None)
                if picked is None:
                    preset_issue = preset_issue or "当前版本没有该日常预设"
                    if not autonomous:
                        raise AutomationBlocked(preset_issue)
                else:
                    options = presets.options_for(picked, supplied_options)
            elif not autonomous:
                raise AutomationBlocked("请输入任务目标，或选择一个预设直接运行")
            elif radar_goal:
                picked = next((preset for preset in catalog if preset["id"] == presets.RADAR_PRESET), None)
                if picked is not None:
                    options = presets.options_for(picked, supplied_options)
            direct_radar = (
                picked is not None and picked["id"] == presets.RADAR_PRESET
                and (not goal or radar_goal)
            )
            if direct_chronicle and picked is None:
                raise AutomationBlocked(preset_issue or "诛妖行纪任务预设不可用。")
            named_task = matched_preset is not None and picked is matched_preset
            direct_radar = intent == "execute" and (
                direct_radar or (named_task and matched_preset["id"] == presets.RADAR_PRESET)
            )
            autonomous = autonomous and not (direct_radar or direct_chronicle or conversation or named_task)
            resolve_intent = autonomous and intent == "infer"
            if steering is not None:
                emit({"type": "steering", "enabled": autonomous and not resolve_intent})

            if autonomous and onboarding_goal:
                onboarding = Onboarding(repair_only=is_sect_repair_goal(goal))
                progress("已加载 GM15 知识，本次停在宗门主堡修复完成"
                         if onboarding.repair_only else "已加载 GM15 知识：新手关卡、主城建设、章节领奖、执事堂和世界地图")

        configured_model = request.get("model")
        if direct_chronicle and not configured_model:
            raise AutomationBlocked("请先在 AI 工作台配置模型，再运行诛妖行纪。")
        if direct_chronicle and presets.requests_deepseek(goal) and configured_model not in MODELS["deepseek"]:
            raise AutomationBlocked("请在 AI 工作台选择已配置的 DeepSeek 模型。")
        if mode in ("probe", "run") and not direct_radar and (not feedback or review_target is not None):
            connect_model(autonomous or direct_chronicle, onboarding.requests if onboarding else None)
        if resolve_intent:
            progress("正在识别游戏任务")
            route = choose_route(model, goal, catalog, picked)
            if route == "reply":
                conversation = True
                autonomous = False
                diagnostics = None
            elif route != "execute":
                supplied_options = request.get("options") if route == selected_preset_id else None
                picked = next(item for item in catalog if item["id"] == route)
                options = presets.options_for(picked, supplied_options)
                direct_radar = route == presets.RADAR_PRESET
                direct_chronicle = route == presets.DEMON_CHRONICLE_PRESET
                autonomous = False
                if direct_chronicle:
                    diagnostics = None
                progress(f"已识别任务 · {picked['label']}")
            if steering is not None:
                emit({"type": "steering", "enabled": autonomous})
            if not autonomous:
                onboarding = None

        if mode == "run" and not conversation:
            key, label = task_key(goal, picked, onboarding is not None)
            learned = review_store.plan(key)
            if learned is not None:
                if model is None and configured_model:
                    connect_model(True)
                if model is not None:
                    progress(f"已加载上次复盘策略 · {label} · {learned.guidance}")
                    if not direct_chronicle and not autonomous:
                        autonomous = True
                        direct_radar = False
                        goal = goal or picked["goal"]
                        catalog = [picked]
                        if steering is not None:
                            emit({"type": "steering", "enabled": True})
            attempt = (key, label, monotonic())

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
        elif feedback:
            if review_target is None:
                message = "还没有找到这项任务的失败结算。工作台会记录下一次运行的结果。"
            else:
                progress(f"正在结合结算和反馈复盘 · {review_target.label}")
                message = revise(model, review_store, review_target, goal, check_stop)
            outcome = {"reply": message}
        elif conversation:
            progress("正在生成文字回复")
            message = respond(model, goal, picked, CACHE_DIR / "workbench_conversation.sqlite3")
            outcome = {"reply": message}
        elif mode == "run" and not autonomous and picked["case_id"] is not None:
            progress(f"正在请模型确认预设「{picked['label']}」")
            if picked["requires_api"] and not direct_chronicle:
                presets.approve(model, picked, options, request["goal"])
            if direct_chronicle:
                options = {**options, "case_parameters": {
                    "strategy_client": model, "review_plan": learned, "report_settlement": report_settlement,
                }}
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
                    agent.review_guidance = learned.guidance if learned else ""
                    agent.steering = steering
                    agent.conversation = request.get("conversation", [])
                    outcome = agent.run(goal)
                else:
                    from agent.custom.action.ai_radar.automation import RadarAutomation

                    agent = RadarAutomation(game, model, CACHE_DIR, progress, stop_callbacks)
                    agent.diagnostics = diagnostics
                    agent.review_guidance = learned.guidance if learned else ""
                    agent.steering = steering
                    agent.conversation = request.get("conversation", [])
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
                    local_recovery = True
                    result["message"] = f"{result['message']}。{recovery}"
        except InterruptedError:
            result = {"ok": False, "status": "cancelled", "message": "用户停止了 AI 任务"}
    if attempt is not None and result["status"] in {"failed", "blocked"} and not stopped.is_set():
        key, label, started_at = attempt
        autonomous = False
        if steering is not None:
            emit({"type": "steering", "enabled": False})
        recorded = None
        try:
            recorded = review_store.record(
                key, label, conversation_id(request), result["status"],
                {**facts, "attempt_seconds": int(monotonic() - started_at)},
            )
            # Local recognition repair already handles its own evidence and recovery.
            if not local_recovery or facts.get("outcome") == "defeat":
                if model is None and request.get("model"):
                    connect_model()
                if model is not None:
                    progress(f"正在复盘失败任务 · {label}")
                    review = revise(model, review_store, recorded, "", check_stop)
                    result["message"] += f"\n\n{review}"
        except InterruptedError:
            pass
        except (OSError, StorageError, AutomationBlocked, InvalidModelAction):
            result["message"] += ("\n\n已保留失败结算，自动复盘暂未完成。"
                                  if recorded else "\n\n当前无法保存失败结算。")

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
        steering = Steering(emit)
        Thread(target=_listen, args=(stream, stopped, stop_callbacks, steering), daemon=True).start()
        return _worker(request, stopped, emit, stop_callbacks, steering)

