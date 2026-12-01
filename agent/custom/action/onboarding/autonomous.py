"""Autonomous actions and completion evidence for the newcomer workflow."""
from __future__ import annotations

import re
import unicodedata

import numpy as np
from PIL import ImageDraw

from agent.ai.autonomous import CONTROL_WORDS, AutonomousFlow
from agent.ai.game import Frame
from agent.ai.vision import AutomationBlocked

from .knowledge import Onboarding, SPENDING, TUTORIAL_START, VERIFY_REPAIR, VERIFY_WORLD


class OnboardingFlow(AutonomousFlow):
    control_words = CONTROL_WORDS + SPENDING

    def __init__(self, game, client, cache, progress, stop_callbacks, onboarding: Onboarding):
        self.onboarding = onboarding
        self.instruction = onboarding.instruction
        self.actions = onboarding.actions
        self.seconds = onboarding.seconds
        self.steps = onboarding.steps
        self.memory_name = "last-onboarding-repair.json" if onboarding.repair_only else "last-onboarding-world.json"
        self.last_stalled_drag: Frame | None = None
        super().__init__(game, client, cache, progress, stop_callbacks)

    def run(self, goal):
        return super().run(goal, [], None, {})

    def _context_fields(self, frame):
        return {"雷达地图": frame.radar, "GM15新手规则": self.onboarding.rules}

    def _blocked_view(self, frame):
        return super()._blocked_view(frame) or self.onboarding.spending(frame)

    def _confirm_changed_target(self, frame, x, y, intention):
        return not self._blocked_view(frame) and self._confirm_guide_target(frame, x, y, intention)

    def _is_repeat_click(self, old, fresh, old_x, old_y, x, y, hit):
        if hit is not None and hit.text in {"吐纳", "继续", "点击继续", "下一步", "跳过"}:
            return False
        dialogue_changed = y > fresh.height * .85 and any(
            "点击继续" in item.text for item in fresh.text
        ) and {item.text for item in fresh.text if item.center[1] > fresh.height * .80} != {
            item.text for item in old.text if item.center[1] > fresh.height * .80
        }
        return (not dialogue_changed and self._same_play_area(old, fresh)
                and super()._is_repeat_click(old, fresh, old_x, old_y, x, y, hit))

    def _before_model(self, frame):
        return self._advance_dialogue(frame)

    def _same_failure_scene(self, old, new):
        return self._same_play_area(old, new)

    def _wait_seconds(self, target):
        return int(target) if re.fullmatch("[1-8]", target) else super()._wait_seconds(target)

    def _completion_message(self, note):
        if self.onboarding.repair_only:
            return "已核对主堡修复，停在宗门修复节点"
        return "已进入可操作的大世界地图，核对到回主城入口"

    def _perform(self, frame, action, target, targets, note):
        if action == "tutorial":
            self._click(frame, target, targets, check=self._check_tutorial)
            self._remember(note or "已进入新手战斗，等待结算")
        elif action == "drag":
            self._drag(frame, target)
            self._remember(note or "已在新手场景拖动")
        else:
            super()._perform(frame, action, target, targets, note)

    def _check_tutorial(self, frame, hit):
        if hit is None or hit.text not in TUTORIAL_START or not self.onboarding.normal_tutorial(frame):
            raise AutomationBlocked("请核对当前画面的关卡名称、战斗准备和普通挑战按钮")

    def _confirm_guide_target(self, frame, x, y, intention):
        image = frame.image()
        draw = ImageDraw.Draw(image)
        draw.ellipse((x - 10, y - 10, x + 10, y + 10), outline="#ff24be", width=3)
        return self.client.choose(
            image,
            "复核九霄仙府新手页的标记。仅在圈内是当前仍可见的引导手指指向处、"
            "明显的剧情角色/高亮目标或普通继续按钮，且与动作说明相符时选 confirm。"
            "无关界面、付费、加速、道具、派遣、看不清时一律选 retry。",
            f"拟操作说明：{intention}",
            ["confirm", "retry"],
        ) == "confirm"

    def _advance_dialogue(self, frame):
        if self._blocked_view(frame):
            return False
        choices = [hit for hit in frame.text if hit.text == "点击继续"
                   and hit.center[1] > frame.height * .88 and self._inside(frame, *hit.center)]
        if len(choices) != 1:
            return False
        hit = choices[0]
        lines = {item.text for item in frame.text if item.center[1] > frame.height * .80}
        if len(lines) < 2:
            return False
        if self.last_click is not None:
            last, x, y = self.last_click
            if max(abs(x - hit.center[0]), abs(y - hit.center[1])) <= 12 and lines == {
                item.text for item in last.text if item.center[1] > last.height * .80
            }:
                return False
        try:
            self._click(frame, "T1", {"T1": hit})
        except AutomationBlocked:
            return False
        self._remember("已通过可见「点击继续」推进一段新手对白")
        return True

    def _drag(self, frame, target):
        normalized = "".join(unicodedata.normalize("NFKC", target).split()).replace("→", ">")
        match = re.fullmatch(r"n:(\d{1,4},\d{1,4})>(?:n:)?(\d{1,4},\d{1,4})", normalized)
        if match is None:
            raise AutomationBlocked("拖动目标须为 n:起点横,起点纵>终点横,终点纵")
        first, last = (self._point(frame, "n:" + point) for point in match.groups())
        if not all(self._inside(frame, *point) for point in (first, last)):
            raise AutomationBlocked("拖动超出游戏区域")
        if abs(last[0] - first[0]) < frame.width * .12:
            raise AutomationBlocked("跑酷需要向左或向右选路线，请明确横向位移")
        fresh = self.game.capture()
        if fresh.pixels.shape != frame.pixels.shape or self._blocked_view(fresh):
            raise AutomationBlocked("拖动前出现受限操作或窗口已发生变化")
        if self.last_stalled_drag is not None and self._same_play_area(self.last_stalled_drag, fresh):
            raise AutomationBlocked("新手画面未响应上一轮拖动，请核对输入方式或选择界面上的其他操作")
        if not self.onboarding.runner_visible(fresh) and self.client.choose(
            fresh.image(),
            "仅当画面明显是正在进行的数字门新手跑酷才选 runner。必须能同时看到透视轨道、"
            "下方可操控角色和上方数字门、敌群或路障。若出现弹窗、奖励、对话、倒地、加载或任何疑问选 retry。",
            "此复核只允许正常跑酷横向拖动。",
            ["runner", "retry"],
        ) != "runner":
            raise AutomationBlocked("拖动前无法验证当前画面是新手轨道或操作提示")
        y = int(fresh.height * .78)
        center = int(fresh.width * .50)
        destination = int(fresh.width * (.90 if last[0] > first[0] else .10))
        self.game.drag(center, y, destination, y, 660)
        self.game.wait(.35)
        after = self.game.capture()
        if self._same_play_area(fresh, after):
            self.last_stalled_drag = after
            raise AutomationBlocked("拖动已发送，但没有观察到角色或引导变化")
        self.last_stalled_drag = None

    @staticmethod
    def _same_play_area(old: Frame, new: Frame) -> bool:
        if old.pixels.shape != new.pixels.shape:
            return False
        area = np.s_[int(old.height*.22):int(old.height*.90):4, int(old.width*.16):int(old.width*.84):4, :3]
        delta = np.abs(old.pixels[area].astype(np.int16) - new.pixels[area].astype(np.int16))
        return bool(delta.size and delta.mean() < 3)

    def _verify(self, goal, frame, catalog, preferred_options):
        targets = self._targets(frame)
        context = self._context(goal, frame, targets, catalog, preferred_options)
        if self.onboarding.repair_only and self._blocked_view(frame):
            return False
        if not self.onboarding.repair_only and not self.onboarding.allow_verify(frame):
            return False
        instruction = VERIFY_REPAIR if self.onboarding.repair_only else VERIFY_WORLD
        result = self.client.decide(frame.image(), instruction, context, ["verified", "continue"])
        if result["action"] != "verified" or not result["note"].strip():
            return False
        hit = targets.get(result["target"])
        if self.onboarding.repair_only:
            return hit is not None and self.onboarding.repair_control(frame, hit.text)
        if hit is not None and "主城" not in hit.text and "回城" not in hit.text:
            return False
        try:
            point = hit.center if hit is not None else self._point(frame, result["target"])
        except AutomationBlocked:
            return False
        return self.onboarding.world_control(frame, point)
