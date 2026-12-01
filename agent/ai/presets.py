"""Load the built-in daily presets and dispatch only their approved game actions."""
from __future__ import annotations

import json
from pathlib import Path

from .vision import AutomationBlocked

CATALOG = Path(__file__).resolve().parents[2] / "resource" / "ai_presets.json"
RADAR_PRESET = "radar_clear_monsters"
CASES = {
    RADAR_PRESET: None,
    "ling_er_rally_once": "auto_ling_er",
    "fu_hu_once": "auto_fu_hu",
    "pixiu_dispatch_once": "auto_pixiu",
    "close_face_popups": "close_face_popups",
}
WORKER_OPTIONS = {
    "auto_fu_hu": {"attack_count", "attack_queues"},
    "auto_pixiu": {"attack_count", "attack_queues"},
    "auto_ling_er": {"rally_level", "rally_count", "rally_queues"},
}

PLAN_INSTRUCTION = (
    "你是九霄仙府日常任务助手。用户在客户端选中了一个内置预设，程序已验证固定参数和边界。"
    "判断用户附加目标是否和该预设一致。如果没有矛盾，选 run_preset。"
    "仅在附加要求明显超出预设、授权不清或要求付费及补体时选择 stop。"
    "不得更改预设选择、次数、队列或增加操作。"
)


def load_presets(path: Path = CATALOG) -> list[dict]:
    try:
        with path.open(encoding="utf-8") as source:
            catalog = json.load(source)
        entries = catalog["presets"]
        if catalog["version"] != 1 or type(entries) is not list:
            raise ValueError
        seen = set()
        for preset in entries:
            preset_id = preset["id"]
            if (preset_id not in CASES or preset_id in seen or preset["case_id"] != CASES[preset_id]
                    or preset["requires_api"] is not (preset_id != RADAR_PRESET)
                    or not isinstance(preset["goal"], str)):
                raise ValueError
            seen.add(preset_id)
        return entries
    except (OSError, ValueError, TypeError, KeyError):
        raise AutomationBlocked("内置日常预设目录无法加载或版本不受支持") from None


def options_for(preset: dict, supplied: object) -> dict:
    if supplied is None:
        supplied = {}
    if not isinstance(supplied, dict):
        raise AutomationBlocked("预设参数必须是有效的 JSON 对象")
    schema = {option["key"]: option for option in preset["options"]}
    allowed = WORKER_OPTIONS.get(preset["case_id"], set())
    if supplied.keys() - schema.keys() or schema.keys() - allowed:
        raise AutomationBlocked("该预设不支持指定的参数")
    values = {}
    for key, spec in schema.items():
        value = supplied.get(key, spec["default"])
        if spec["type"] == "integer":
            if type(value) is not int or not spec["min"] <= value <= spec["max"]:
                raise AutomationBlocked(f"「{spec['label']}」超出允许范围")
        elif spec["type"] == "queues":
            if isinstance(value, str) and re.fullmatch(r"[1-4](?:,[1-4]){0,3}", value):
                value = [int(queue) for queue in value.split(",")]
            if (type(value) is not list or not 1 <= len(value) <= 4
                    or any(type(queue) is not int or queue not in (1, 2, 3, 4) for queue in value)
                    or len(set(value)) != len(value)):
                raise AutomationBlocked(f"「{spec['label']}」必须填写不重复的 1–4 号队列")
        else:
            raise AutomationBlocked("该预设的参数定义不受支持")
        values[key] = value
    return values


def approve(client, preset: dict, options: dict, goal: str) -> None:
    context = json.dumps({
        "preset": preset["label"],
        "goal": preset["goal"],
        "parameters": options,
        "user_note": goal,
        "completion": preset["completion"],
        "bounds": "只执行本预设，自动补体关闭",
    }, ensure_ascii=False)
    if client.choose(None, PLAN_INSTRUCTION, context, ["run_preset", "stop"]) != "run_preset":
        raise AutomationBlocked("模型未确认附加目标与所选预设一致，请检查所选预设和参数")


def execute_worker(preset: dict, options: dict, stopped, progress, stop_callbacks) -> dict:
    from agent.worker import execute

    results = []
    engine_stop = []

    def register(engine):
        engine_stop.append(engine.request_stop)
        stop_callbacks.append(engine_stop[-1])

    try:
        exit_code = execute(
            preset["case_id"], **options, auto_stamina=False,
            on_progress=progress, on_result=results.append, on_engine=register, external_stop=stopped,
        )
    finally:
        if engine_stop:
            stop_callbacks.remove(engine_stop[0])
    if stopped.is_set():
        raise InterruptedError("用户停止了日常预设")
    if len(results) != 1 or results[0]["case_id"] != preset["case_id"]:
        raise AutomationBlocked("日常预设未返回可核对的运行结果")
    result = results[0]
    if exit_code != 0 or result["status"] != "passed":
        raise AutomationBlocked(result["message"])
    return {"case_id": result["case_id"], "message": result["message"]}

