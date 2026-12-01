from __future__ import annotations

from dataclasses import dataclass
import json
from queue import Empty, SimpleQueue
import re
from threading import Thread
import time

from agent.ai.vision import AutomationBlocked, InvalidModelAction

from .vision import Field, LANES, NUMBER_PATTERNS, Tactic, lane_x, object_lane


LANE_LABELS = {-1: "左路", 0: "中路", 1: "右路"}
TARGET_LABELS = {"recruit": "增员球", "boost": "增益门", "enemy": "小怪", "penalty": "减益门"}
LANE_IDS = {-1: "left", 0: "center", 1: "right"}

INSTRUCTION = (
    "你是微信小游戏诛妖行纪的战术规划助手，目标是提高当前关卡的通关概率。"
    "弟子会向瞄准方向持续攻击。打破增员球增加弟子，攻击增益门可以提高门的数字，"
    "经过增益门获得额外弟子。最后要击杀小怪。避开减益门和即将撞上的小怪。"
    "观察当前路况和数值，选一个整体优先目标，或选一条车道的可打目标。"
    "车道选择是战术目标，瞄准和安全换道由实时控制器完成。"
)


@dataclass(frozen=True)
class Choice:
    label: str
    tactic: Tactic | None


POLICIES = {
    "build_squad": Choice("优先打破增员球", Tactic("recruit")),
    "grow_gates": Choice("优先打高并通过增益门", Tactic("boost")),
    "clear_monsters": Choice("优先击杀小怪", Tactic("enemy")),
    "balanced": Choice("兼顾增员与清怪", None),
}


def describe_field(field: Field, player_x: float) -> tuple[dict, dict[str, Choice]]:
    crossing = field.crossing_y
    current = min(LANES, key=lambda lane: abs(lane_x(lane, crossing, field.height) - player_x))
    choices = dict(POLICIES)
    lanes = {label: [] for label in LANE_LABELS.values()}
    for item in sorted(field.objects, key=lambda target: -target.y):
        distance = crossing - item.y
        if item.kind not in TARGET_LABELS or not -5 < distance <= field.height * .60:
            continue
        lane = object_lane(item, field.height)
        targets = lanes[LANE_LABELS[lane]]
        if len(targets) >= 4:
            continue
        proximity = "即将接触" if distance <= 52 else "前方" if distance <= 185 else "远处"
        target = {"类型": TARGET_LABELS[item.kind], "位置": proximity}
        pattern = NUMBER_PATTERNS.get(item.kind)
        if pattern and re.fullmatch(pattern, item.value):
            target["数值"] = item.value
        targets.append(target)
        if item.kind != "penalty" and (item.kind != "enemy" or proximity != "即将接触"):
            key = f"{LANE_IDS[lane]}_{item.kind}"
            choices[key] = Choice(f"对准{LANE_LABELS[lane]}{TARGET_LABELS[item.kind]}", Tactic(item.kind, lane))
    return {"弟子所在车道": LANE_LABELS[current], "前方目标": lanes}, choices


class StrategyAdvisor:
    """Run model decisions away from the capture and steering loop."""

    def __init__(self, client, progress, review_guidance=""):
        self.client = client
        self.model_name = "DeepSeek" if getattr(client, "provider", None) == "deepseek" else "AI"
        self.progress = progress
        self.review_guidance = review_guidance
        self.plan = None
        self.stage = None
        self.generation = 0
        self.pending = None
        self.last_snapshot = None
        self.next_request = 0.0
        self.requests_in_stage = 0
        self.updates_enabled = True

    def _choose(self, context: dict, choices: dict[str, Choice]) -> Choice:
        context = {**context, "可选战术": {key: value.label for key, value in choices.items()}}
        if self.review_guidance:
            context["已保存打法"] = self.review_guidance
        picked = self.client.choose(None, INSTRUCTION, json.dumps(context, ensure_ascii=False), list(choices))
        try:
            return choices[picked]
        except KeyError as exc:
            raise InvalidModelAction("模型返回的战术不在可选范围内。") from exc

    def prepare(self):
        self.progress(f"正在请 {self.model_name} 规划诛妖行纪的开局战术")
        choice = self._choose({"阶段": "开局前", "目标": "积累弟子并通关"}, POLICIES)
        self.plan = choice.tactic
        self.progress(f"{self.model_name} 开局战术 · {choice.label}")

    def stage_started(self, stage: int):
        self.stage = stage
        self.generation += 1
        if self.plan is not None:
            self.plan = Tactic(self.plan.kind)
        self.last_snapshot = None
        self.next_request = 0.0
        self.requests_in_stage = 0

    def _request(self, context: dict, choices: dict[str, Choice], result):
        try:
            result.put(self._choose(context, choices))
        except Exception as exc:
            # Hand failures back to the automation thread.
            result.put(exc)

    def update(self, field: Field, player_x: float) -> Tactic | None:
        now = time.monotonic()
        if self.pending is not None:
            generation, result = self.pending
            try:
                response = result.get_nowait()
            except Empty:
                return self.plan
            self.pending = None
            if isinstance(response, InvalidModelAction):
                self.progress(f"{self.model_name} 本次返回的战术无效，沿用上一次决策")
            elif isinstance(response, AutomationBlocked):
                self.updates_enabled = False
                self.progress(f"{self.model_name} 暂停更新战术，继续执行最近一次有效决策")
            elif isinstance(response, Exception):
                raise response
            elif generation == self.generation:
                self.plan = response.tactic
                self.progress(f"{self.model_name} 第 {self.stage} 关战术 · {response.label}")

        if not self.updates_enabled or now < self.next_request or self.requests_in_stage >= 3:
            return self.plan
        board, choices = describe_field(field, player_x)
        if len(choices) == len(POLICIES) or board == self.last_snapshot:
            return self.plan
        self.last_snapshot = board
        self.next_request = now + 10
        self.requests_in_stage += 1
        result = SimpleQueue()
        self.pending = (self.generation, result)
        context = {"阶段": "战斗中", "关卡": self.stage, "当前局面": board}
        Thread(target=self._request, args=(context, choices, result), daemon=True).start()
        return self.plan
