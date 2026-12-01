from __future__ import annotations

import argparse
import json
import time
from dataclasses import replace

from agent.core import AutomationEngine, CaseLoader
from agent.custom.action.auto_help.automation_mutex import AutomationMutex


RESULT_PREFIX = "__MXU_CASE_RESULT__="


def _emit_result(payload: dict[str, object]) -> None:
    print(
        RESULT_PREFIX + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        flush=True,
    )


def execute(
    case_id: str,
    auto_stamina: bool = False,
    target_minutes: int | None = None,
    attack_count: int | None = None,
    rally_level: int | None = None,
    rally_count: int | None = None,
    rally_queues: list[int] | str | None = None,
    attack_queues: list[int] | str | None = None,
    *,
    on_progress=None,
    on_result=None,
    on_engine=None,
    external_stop=None,
    case_parameters: dict | None = None,
) -> int:
    started = time.monotonic()
    try:
        cases = {case.id: case for case in CaseLoader().load()}
        case = cases.get(case_id)
        if case is None:
            raise RuntimeError(f"未找到外部用例：{case_id}")
        if target_minutes is not None:
            if case.id != "auto_treatment":
                raise RuntimeError("治疗时长参数只能用于自动治疗")
            if not 1 <= target_minutes <= 10000:
                raise RuntimeError("治疗目标分钟数必须在 1–10000 之间")
            parameters = dict(case.parameters or {})
            parameters["target_seconds"] = target_minutes * 60
            case = replace(case, parameters=parameters)

        if attack_count is not None:
            from agent.custom.action.auto_pixiu import attack_count as validate_count
            if case.id not in {"auto_pixiu", "auto_fu_hu"}:
                raise RuntimeError("进攻次数参数只能用于自动打貔貅或自动伏虎降妖")
            parameters = dict(case.parameters or {})
            parameters["attack_count"] = validate_count(attack_count)
            case = replace(case, parameters=parameters)

        if attack_queues is not None:
            from agent.custom.action.auto_pixiu import attack_queues as validate_queues
            if case.id not in {"auto_pixiu", "auto_fu_hu"}:
                raise RuntimeError("出征队列参数只能用于自动打貔貅或自动伏虎降妖")
            parameters = dict(case.parameters or {})
            parameters["attack_queues"] = validate_queues(attack_queues)
            case = replace(case, parameters=parameters)

        if rally_level is not None or rally_count is not None or rally_queues is not None:
            from agent.custom.action.auto_ling_er import rally_level as validate_level, rally_queues as validate_queues
            from agent.custom.action.auto_pixiu import attack_count as validate_count
            if case.id != "auto_ling_er":
                raise RuntimeError("集结参数只能用于自动玲儿降妖")
            parameters = dict(case.parameters or {})
            if rally_level is not None:
                parameters["rally_level"] = validate_level(rally_level)
            if rally_count is not None:
                parameters["rally_count"] = validate_count(rally_count)
            if rally_queues is not None:
                parameters["rally_queues"] = validate_queues(rally_queues)
            case = replace(case, parameters=parameters)

        def log(message):
            if on_progress is None:
                print(f"[Worker] {message}", flush=True)
            else:
                on_progress(message)

        log(f"开始执行：{case.name}")
        if case_parameters:
            case = replace(case, parameters={**(case.parameters or {}), **case_parameters})
        engine = AutomationEngine(log=log, auto_stamina=auto_stamina)
        if external_stop is not None:
            engine.stop_event = external_stop
        if on_engine is not None:
            on_engine(engine)
        # 长驻协作用例会在真正操作游戏时自行加锁，并在等待阶段释放锁，
        # 让自动帮助等后台任务获得执行窗口。
        if bool((case.parameters or {}).get("cooperative_mutex", False)):
            result = engine.execute_case(case)
        elif external_stop is None:
            with AutomationMutex():
                result = engine.execute_case(case)
        else:
            mutex = AutomationMutex()
            try:
                deadline = time.monotonic() + 8
                while not mutex.acquire(timeout=0.2):
                    if external_stop.is_set():
                        raise InterruptedError("用户停止了日常预设")
                    if time.monotonic() >= deadline:
                        raise RuntimeError("另一个 MaaSOW 任务正在操作游戏窗口")
                result = engine.execute_case(case)
            finally:
                mutex.close()
        payload: dict[str, object] = {
            "case_id": case.id,
            "name": case.name,
            "status": result.status,
            "message": result.message,
            "elapsed": result.elapsed,
        }
    except Exception as exc:
        payload = {
            "case_id": case_id,
            "name": case_id,
            "status": "stopped" if isinstance(exc, InterruptedError) else "failed",
            "message": str(exc),
            "elapsed": time.monotonic() - started,
        }

    (on_result or _emit_result)(payload)
    return 0 if payload["status"] in {"passed", "skipped"} else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="在独立 MaaFramework 进程中执行一个用例")
    parser.add_argument("--case-id", required=True, help="cases 目录中的用例 ID")
    parser.add_argument(
        "--auto-stamina",
        action="store_true",
        help="行军体力不足时执行通用自动补体流程",
    )
    parser.add_argument(
        "--target-minutes",
        type=int,
        help="自动治疗的单批目标分钟数",
    )
    parser.add_argument("--attack-count", type=int, help="貔貅或伏虎降妖的进攻次数")
    parser.add_argument("--attack-queues", help="貔貅或伏虎降妖的出征队列，例如 1,3；默认值随任务配置")
    parser.add_argument("--rally-level", type=int, help="玲儿降妖集结等级")
    parser.add_argument("--rally-count", type=int, help="玲儿降妖集结次数")
    parser.add_argument("--rally-queues", help="玲儿降妖参与队列，例如 1,2,3；默认 1")
    args = parser.parse_args()
    return execute(
        args.case_id.strip(),
        auto_stamina=args.auto_stamina,
        target_minutes=args.target_minutes,
        attack_count=args.attack_count,
        attack_queues=args.attack_queues,
        rally_level=args.rally_level,
        rally_count=args.rally_count,
        rally_queues=args.rally_queues,
    )


if __name__ == "__main__":
    raise SystemExit(main())
