from __future__ import annotations

import re
import time

import numpy as np
from maa.pipeline import JOCR, JRecognitionType
from maa.tasker import Tasker

from .strategy import StrategyAdvisor
from .vision import NUMBER_PATTERNS, WIDTH, aim_point, apply_gate_values, choose_lane, observe


TITLE = {"诛妖行纪", "下山诛妖"}
VICTORY = {"胜利", "战斗胜利", "挑战成功", "挑战胜利", "通关成功", "恭喜通关", "通关奖励", "成功通关"}
DEFEAT = {"失败", "战斗失败", "挑战失败", "本次挑战失败", "闯关失败"}
CONTINUE = ("下一关", "继续挑战", "返回活动", "返回", "继续", "确定", "确认", "领取奖励", "领取",
            "点击空白处关闭", "点击任意处关闭")


class Chronicle:
    def __init__(self, engine, strategy_client=None, review_plan=None, report_settlement=None):
        self.engine = engine
        self.advisor = (StrategyAdvisor(strategy_client, engine.log, review_plan.describe() if review_plan else "")
                        if strategy_client is not None else None)
        self.report_settlement = report_settlement
        self.priority = review_plan.priority if review_plan else None
        self.aim_deadband, self.drag_scale = {
            "precise": (5, .70),
            "steady": (9, .62),
        }.get(review_plan.alignment if review_plan else None, (7, .79))
        self.controller = engine._controller_for("game")
        engine.reload_resources()
        self.tasker = Tasker()
        if not self.tasker.bind(engine._resource, self.controller):
            raise RuntimeError("诛妖行纪无法绑定本地识别资源")

    def check_stop(self):
        if self.engine.stop_event.is_set():
            raise InterruptedError("诛妖行纪已停止")

    def capture(self):
        self.check_stop()
        frame = self.controller.post_screencap().wait().get()
        if frame is None or frame.ndim != 3 or not 0.44 <= frame.shape[1] / frame.shape[0] <= 0.70:
            raise RuntimeError("九霄窗口截图不可用，请保持活动界面打开")
        return frame

    def ocr(self, frame, roi, chinese=True):
        self.check_stop()
        params = JOCR(roi=roi, threshold=.71, model="march_zh" if chinese else "")
        task = self.tasker.post_recognition(JRecognitionType.OCR, params, frame).wait().get()
        detail = task.nodes[-1].recognition if task and task.nodes else None
        return detail.filtered_results if detail else []

    def click(self, x, y):
        self.check_stop()
        if not self.controller.post_click(round(x), round(y)).wait().succeeded:
            raise RuntimeError("九霄窗口点击失败")

    def steer(self, frame, dx):
        self.check_stop()
        width, height = frame.shape[1], frame.shape[0]
        x = width // 2
        y = round(height * .775)
        end = x + round(dx * width / WIDTH)
        duration = min(145, max(68, round(abs(dx) * 2.6)))
        if not self.controller.post_swipe(x, y, end, y, duration).wait().succeeded:
            raise RuntimeError("九霄窗口横向拖动失败")

    def wait(self, seconds):
        if self.engine.stop_event.wait(seconds):
            self.check_stop()

    def ui(self, frame):
        h, w = frame.shape[:2]
        hits = self.ocr(frame, (0, round(h * .056), w, round(h * .93)))
        return {hit.text.strip().replace(" ", ""): hit for hit in hits}

    @staticmethod
    def stage(hits):
        for text in hits:
            if (match := re.fullmatch(r"第(\d+)关", text)):
                return int(match[1])
        return None

    @staticmethod
    def result_level(hits):
        for text in hits:
            if (match := re.fullmatch(r"诛妖行纪(?:初入|险境|绝境)?第(\d+)关", text)):
                return int(match[1])
        return None

    @staticmethod
    def settlement_stage(hits):
        if "获得奖励" not in hits or not any(
            re.fullmatch(r"超过了[\d.%％]+的掌门[!！]?|累计击杀[:：]?\d+", text)
            for text in hits
        ):
            return None
        return Chronicle.result_level(hits)

    @staticmethod
    def settlement_facts(hits, stage, succeeded, cleared) -> dict:
        facts = {"outcome": "victory" if succeeded else "defeat", "cleared": cleared}
        if stage is not None:
            facts["stage"] = stage
        for text in hits:
            if match := re.fullmatch(r"(?:累计)?击杀[:：]?(\d+)", text):
                facts["kills"] = int(match[1])
            if match := re.fullmatch(r"关卡用时[:：]?(\d{1,3})[:：]([0-5]\d)", text):
                facts["elapsed_seconds"] = int(match[1]) * 60 + int(match[2])
        return facts

    def enter(self, frame, hits):
        if not TITLE.intersection(hits):
            return False
        challenge = hits.get("挑战中")
        if challenge is None:
            return False
        x, y, width, _ = challenge.box
        self.click(x + width / 2, y - frame.shape[0] * .038)
        return True

    def run(self):
        if self.advisor:
            self.check_stop()
            self.advisor.prepare()
        ui_until = time.monotonic() + 9
        next_control = 0.0
        cleared = 0
        previous_stage = None
        stage = None
        lane, estimated_x, gain = 0, WIDTH / 2, 1.0
        motion = None
        idle_from = time.monotonic()
        result_counted = False
        battle_started = False
        prompted = False
        open_attempts = 0
        settlement_presses = 0
        moves = 0
        map_without_challenge = 0
        retries = set()
        last_capture = None
        last_ui = 0.0
        while True:
            tick = time.monotonic()
            frame = self.capture()
            field = observe(frame, estimated_x)
            can_plan = field.hud and stage is not None
            check_ui = tick - last_ui >= (1.2 if can_plan else .30)
            if check_ui:
                last_ui = tick
                hits = self.ui(frame)
                activity_map = bool(TITLE.intersection(hits))
                if not activity_map or "挑战中" in hits:
                    map_without_challenge = 0
                settled = self.settlement_stage(hits)
                retry = hits.get("再次挑战")
                failed = retry is not None and self.result_level(hits) is not None and "获得奖励" not in hits
                if failed or DEFEAT.intersection(hits):
                    if tick < next_control:
                        self.wait(.10)
                        continue
                    failed_stage = self.result_level(hits) or stage
                    if self.report_settlement:
                        self.report_settlement(self.settlement_facts(hits, failed_stage, False, cleared))
                    if retry is not None and failed_stage is not None and failed_stage not in retries:
                        x, y, w, h = retry.box
                        self.click(x + w / 2, y + h / 2)
                        retries.add(failed_stage)
                        stage = None
                        ui_until, next_control = tick + 8, tick + 2
                        self.engine.log(f"第 {failed_stage} 关挑战失败，横向拖动 {moves} 次，正在重试")
                        self.wait(.14)
                        continue
                    raise RuntimeError(f"第 {failed_stage or '?'} 关挑战失败，已完成 {cleared} 关，横向拖动 {moves} 次")
                if settled is not None or VICTORY.intersection(hits):
                    if not result_counted:
                        cleared += 1
                        previous_stage = settled if settled is not None else stage
                        if self.report_settlement:
                            self.report_settlement(self.settlement_facts(hits, previous_stage, True, cleared))
                        stage = None
                        result_counted = True
                        ui_until = tick + 8
                        self.engine.log(f"诛妖行纪已确认第 {previous_stage or '?'} 关通关")
                    for label in CONTINUE:
                        if label in hits:
                            x, y, w, h = hits[label].box
                            if y + h / 2 >= frame.shape[0] * .38 and tick >= next_control:
                                if settlement_presses >= 2:
                                    raise RuntimeError(f"结算页未关闭，已完成 {cleared} 关")
                                self.click(x + w / 2, y + h / 2)
                                settlement_presses += 1
                                next_control = tick + 1.4
                                break
                    if tick > ui_until:
                        raise RuntimeError(f"未找到可用的结算按钮，已完成 {cleared} 关")
                    self.wait(.12)
                    continue
                if activity_map and tick >= next_control:
                    if stage is not None and not result_counted:
                        raise RuntimeError(f"第 {stage} 关已离开战斗，结果无法确认，已完成 {cleared} 关")
                    if "挑战中" in hits and open_attempts >= 2:
                        raise RuntimeError(f"未能进入当前挑战关卡，已完成 {cleared} 关")
                    if self.enter(frame, hits):
                        self.engine.log("已点击当前挑战中的关卡")
                        stage = None
                        open_attempts += 1
                        next_control, ui_until = tick + 2.4, tick + 8
                        self.wait(.16)
                        continue
                    if cleared:
                        map_without_challenge += 1
                        if map_without_challenge >= 3:
                            return f"诛妖行纪已完成 {cleared} 关，当前页面暂无挑战中关卡"
                        self.wait(.15)
                        continue
                visible_stage = self.stage(hits)
                if field.hud and visible_stage is not None and stage != visible_stage:
                    if previous_stage == visible_stage:
                        raise RuntimeError("活动仍停留在已结算关卡，已停止重复挑战")
                    if stage is not None:
                        cleared += 1
                        self.engine.log(f"诛妖行纪已进入第 {visible_stage} 关，上一关已推进")
                    stage = visible_stage
                    lane, estimated_x, gain = 0, WIDTH / 2, 1.0
                    motion, last_capture = None, None
                    result_counted, battle_started, prompted = False, False, False
                    open_attempts, settlement_presses, moves = 0, 0, 0
                    idle_from, ui_until = tick, tick + 8
                    self.engine.log(f"诛妖行纪第 {stage} 关")
                    if self.advisor:
                        self.advisor.stage_started(stage)
            if not field.hud or stage is None:
                if tick > ui_until and tick >= next_control:
                    raise RuntimeError(f"未识别到活动关卡或结算界面，已完成 {cleared} 关")
                self.wait(.10)
                continue

            # Compare the visible track between samples so movement can start on
            # the first drag in stages that wait for a gesture.
            h, w = frame.shape[:2]
            sample = frame[int(h * .14):int(h * .61):13, ::13, :3]
            if (last_capture is not None and last_capture.shape == sample.shape
                    and np.mean(np.abs(sample.astype(np.int16) - last_capture)) > 2):
                idle_from = tick
                battle_started = True
            last_capture = sample.astype(np.int16)
            if field.player_x is not None:
                if motion is not None:
                    before, dx = motion
                    ratio = (field.player_x - before) / dx
                    if .17 <= ratio <= 4:
                        gain = .73 * gain + .27 * ratio
                estimated_x, motion = field.player_x, None
            if tick - idle_from > 5:
                raise RuntimeError(f"第 {stage} 关画面未继续推进，请检查窗口是否被暂停")
            ui_until = tick + 8

            if any(item.kind in NUMBER_PATTERNS for item in field.objects):
                scale = WIDTH / w
                hits = self.ocr(frame, (0, round(h * .10), w, round(h * .64)), chinese=False)
                numbers = [(hit.text, (hit.box[0] + hit.box[2] / 2) * scale,
                            (hit.box[1] + hit.box[3] / 2) * scale) for hit in hits]
                field = apply_gate_values(field, numbers)
            tactic = self.advisor.update(field, estimated_x) if self.advisor else None
            lane = choose_lane(field, estimated_x, lane, tactic, preference=self.priority)
            target = aim_point(field, lane, tactic, preference=self.priority)
            distance = target - estimated_x
            start_battle = not battle_started and not prompted and tick - idle_from > .50
            if abs(distance) >= self.aim_deadband or start_battle:
                movement = float(np.clip(distance * self.drag_scale / gain, -55.0, 55.0))
                if start_battle and abs(movement) < 8:
                    movement = 9 if estimated_x < WIDTH / 2 else -9
                self.steer(frame, movement)
                moves += 1
                prompted = True
                motion = estimated_x, movement
                estimated_x = float(np.clip(estimated_x + movement * gain, 18, WIDTH - 18))
                if not battle_started:
                    next_control = tick + .35
            self.wait(.045)


def run(engine, case):
    parameters = case.parameters or {}
    chronicle = Chronicle(engine, parameters.get("strategy_client"),
                          parameters.get("review_plan"), parameters.get("report_settlement"))
    previous_tasker = engine._current_tasker
    engine._current_tasker = chronicle.tasker
    try:
        return chronicle.run()
    finally:
        engine._current_tasker = previous_tasker
