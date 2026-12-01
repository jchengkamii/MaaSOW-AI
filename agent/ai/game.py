"""Operate a single game window using Maa's current screenshot and recognition."""
from __future__ import annotations

from dataclasses import dataclass, field
import time
import unicodedata

import numpy as np
from PIL import Image

from maa.define import Rect
from maa.pipeline import JOCR, JRecognitionType, JTemplateMatch
from maa.tasker import Tasker

from agent.core import AutomationEngine
from agent.custom.action.auto_help.automation_mutex import AutomationMutex
from .vision import AutomationBlocked


def normalized(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


@dataclass(frozen=True)
class TextHit:
    text: str
    box: Rect
    score: float | None = field(default=None, compare=False)

    @property
    def center(self) -> tuple[int, int]:
        return int(self.box.x + self.box.w / 2), int(self.box.y + self.box.h / 2)


@dataclass(frozen=True)
class Frame:
    pixels: np.ndarray
    text: tuple[TextHit, ...]

    @property
    def width(self) -> int:
        return self.pixels.shape[1]

    @property
    def height(self) -> int:
        return self.pixels.shape[0]

    def has(self, text):
        return any(hit.text == text for hit in self.text)

    @property
    def radar(self) -> bool:
        # Crossing this map boundary invalidates generic click and tutorial evidence.
        return (any("执事堂等级" in hit.text for hit in self.text)
                and any("储存次数" in hit.text for hit in self.text))

    def image(self) -> Image.Image:
        return Image.fromarray(self.pixels[:, :, :3][:, :, ::-1])


BLOCKING_TEXT = ("城池宣战", "城池分布", "支付", "购买", "体力不足", "补充体力", "消耗道具")


def obstructed(frame: Frame) -> bool:
    return any(term in hit.text for term in BLOCKING_TEXT for hit in frame.text)


def control_difference(before: Frame, after: Frame, old: TextHit, new: TextHit) -> float | None:
    if before.pixels.shape != after.pixels.shape:
        return None
    x, y = old.center
    nx, ny = new.center
    if max(abs(x - nx), abs(y - ny)) > 12:
        return None
    x0, y0 = max(old.box.x - 12, 0), max(old.box.y - 12, 0)
    x1 = min(old.box.x + old.box.w + 12, before.width)
    y1 = min(old.box.y + old.box.h + 12, before.height)
    delta = np.abs(before.pixels[y0:y1, x0:x1].astype(np.int16) - after.pixels[y0:y1, x0:x1].astype(np.int16))
    return float(delta.mean()) if delta.size else None


def same_control(before: Frame, after: Frame, old: TextHit, new: TextHit) -> bool:
    difference = control_difference(before, after, old, new)
    return difference is not None and difference < 20


class Game:
    def __init__(self, stopped, progress):
        self.stopped = stopped
        self.engine = AutomationEngine(log=progress, framework_logging=False)
        self.mutex = AutomationMutex()
        try:
            self.acquire()
            self.controller = self.engine._controller_for("game")
            self.engine.reload_resources()
            self.tasker = Tasker()
            self.tasker.bind(self.engine._resource, self.controller)
            if not self.tasker.inited:
                raise AutomationBlocked("AI 执行器识别任务初始化失败")
        except BaseException:
            self.mutex.close()
            raise

    def acquire(self):
        self.check_stop()
        until = time.monotonic() + 8
        while not self.mutex.acquire(timeout=0.2):
            self.check_stop()
            if time.monotonic() >= until:
                raise AutomationBlocked("另一个 MaaSOW 任务正在操作游戏窗口")

    def close(self):
        self.mutex.close()

    def stop(self):
        self.engine.request_stop()

    def check_stop(self):
        if self.stopped.is_set():
            raise InterruptedError("用户停止了 AI 执行器")

    def wait(self, seconds):
        if self.stopped.wait(seconds):
            self.check_stop()

    def _job(self, submit):
        self.check_stop()
        with self.engine._state_lock:
            self.engine._current_tasker = self.tasker
        try:
            result = submit().wait()
            self.check_stop()
            return result
        finally:
            with self.engine._state_lock:
                self.engine._current_tasker = None

    def capture(self) -> Frame:
        self.check_stop()
        result = self.controller.post_screencap().wait()
        pixels = result.get()
        if not result.succeeded or pixels is None or pixels.size == 0:
            raise AutomationBlocked("AI 执行器无法获取游戏窗口截图")
        self.check_stop()
        result = self.recognize(pixels, JRecognitionType.OCR,
                                JOCR(expected=[], threshold=0.74, model="march_zh"))
        hits = []
        for hit in result.filtered_results:
            box = Rect(*hit.box) if isinstance(hit.box, (tuple, list)) else hit.box
            text = normalized(hit.text)
            if text and box.w > 0 and box.h > 0:
                hits.append(TextHit(text, box, float(hit.score)))
        return Frame(pixels, tuple(hits))

    def recognize(self, pixels, kind, parameters):
        task = self._job(lambda: self.tasker.post_recognition(kind, parameters, pixels)).get()
        if task is None or not task.nodes or task.nodes[0].recognition is None:
            raise AutomationBlocked("AI 执行器无法识别游戏窗口内容")
        return task.nodes[0].recognition

    def template(self, frame, region, image, threshold, *, green_mask=False):
        left, top, right, bottom = region
        result = self.recognize(frame.pixels[top:bottom, left:right].copy(), JRecognitionType.TemplateMatch,
                                JTemplateMatch(template=[image], threshold=[threshold], green_mask=green_mask))
        return tuple(Rect(*(hit.box)) + (left, top, 0, 0) for hit in result.filtered_results)

    def click(self, x: int, y: int):
        self.check_stop()
        if not self.controller.post_click(x, y).wait().succeeded:
            raise AutomationBlocked("点击状态不明，停止以免重复执行")

    def swipe(self, vertical: str, frame: Frame):
        high, low = int(frame.height * .34), int(frame.height * .70)
        start, end = (low, high) if vertical == "up" else (high, low)
        x = frame.width // 2
        self.drag(x, start, x, end)

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration: int = 420):
        self.check_stop()
        if not self.controller.post_swipe(x1, y1, x2, y2, duration).wait().succeeded:
            raise AutomationBlocked("滑动结果不明确，请重新观察画面")
