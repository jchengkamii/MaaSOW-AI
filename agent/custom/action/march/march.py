"""Single dispatch with a reusable handle for concurrent marches.

Coordinates supplied by callers are Maa screenshot coordinates (short side 720).
Target selection is supplied by each task; panel recovery and stamina use are shared.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
import time

import numpy as np
from maa.pipeline import JAnd, JOCR, JRecognitionType, JTemplateMatch
from maa.tasker import Tasker
from maa.define import Rect

from .state import MarchState, MarchTracker, parse_status
from .dispatch_panel import DispatchPanel, NoFreeQueue, ZeroDisciples, RelocateAfterStamina


def portrait(image):
    h, w = image.shape[:2]
    image = image[int(h * .08):int(h * .72), int(w * .12):int(w * .85)]
    if image.size == 0:
        raise RuntimeError("无法截取队伍头像")
    ys = np.linspace(0, image.shape[0] - 1, 24).astype(int)
    xs = np.linspace(0, image.shape[1] - 1, 24).astype(int)
    return image[ys[:, None], xs].astype(float)


def similarity(a, b):
    # Queue cards and compact list portraits have slightly different padding.
    best = 0.0
    for dy in range(-4, 5):
        for dx in range(-4, 5):
            aa = a[max(0, dy):min(24, 24 + dy), max(0, dx):min(24, 24 + dx)].ravel()
            bb = b[max(0, -dy):min(24, 24 - dy), max(0, -dx):min(24, 24 - dx)].ravel()
            aa, bb = aa - aa.mean(), bb - bb.mean()
            denominator = np.linalg.norm(aa) * np.linalg.norm(bb)
            if denominator:
                best = max(best, float(aa @ bb / denominator))
    return best


@dataclass
class SquadRow:
    avatar: np.ndarray
    status: MarchState | None


def new_dispatched_row(existing, rows, count):
    """Identify one added active row using same-sized HUD portraits only."""
    if not 1 <= count <= len(existing) + 1 or len(rows) != count:
        return None
    assigned = set()
    for old in existing:
        matches = [i for i, row in enumerate(rows) if similarity(old.avatar, row.avatar) >= .80]
        # A known returning squad can arrive while the activity is being opened
        # or the new march is being confirmed. It need not remain in the HUD.
        if not matches and old.status == MarchState.RETURNING:
            continue
        if len(matches) != 1 or matches[0] in assigned:
            return None
        assigned.add(matches[0])
    added = [row for i, row in enumerate(rows) if i not in assigned]
    if len(added) != 1 or added[0].status not in (MarchState.ASSEMBLING, MarchState.OUTBOUND, MarchState.FIGHTING):
        return None
    return added[0]


@dataclass
class MarchHandle:
    queue: int
    avatar: np.ndarray
    tracker: MarchTracker
    last_count: int = 0
    panel_avatar: np.ndarray | None = None


class March(DispatchPanel):
    def __init__(self, engine):
        self.engine = engine
        if engine._resource is None:
            engine.reload_resources()
        self.controller = engine._controller_for("game")
        self.tasker = Tasker()
        self.tasker.bind(engine._resource, self.controller)
        if not self.tasker.inited:
            raise RuntimeError("通用行军 Tasker 初始化失败")

    def check_stop(self):
        if self.engine.stop_event.is_set():
            raise InterruptedError("用户停止执行")

    def pause(self, seconds):
        self.check_stop()
        if self.engine.stop_event.wait(seconds):
            raise InterruptedError("用户停止执行")

    def screenshot(self):
        self.check_stop()
        image = self.controller.post_screencap().wait().get()
        if image is None or not image.size:
            raise RuntimeError("通用行军截图失败")
        return image

    def job(self, submit):
        self.check_stop()
        with self.engine._state_lock:
            previous = self.engine._current_tasker
            self.engine._current_tasker = self.tasker
        try:
            result = submit().wait()
            self.check_stop()
            return result
        finally:
            with self.engine._state_lock:
                self.engine._current_tasker = previous

    def pipeline(self, entry):
        # Do not use engine's automatic replay: a dispatch is not idempotent.
        return self.job(lambda: self.tasker.post_task(entry)).succeeded

    def recognize(self, image, kind, params):
        result = self.job(lambda: self.tasker.post_recognition(kind, params, image))
        detail = result.get()
        if detail is None or not detail.nodes:
            raise RuntimeError("行军识别未返回结果")
        recognition = detail.nodes[0].recognition
        for result in recognition.filtered_results:
            if isinstance(getattr(result, "box", None), (list, tuple)):
                result.box = Rect(*result.box)
        return recognition

    def ocr(self, image, expected=None, only_rec=False):
        # Physical crop: the project's full-screen fallback cannot see timers.
        detail = self.recognize(image.copy(), JRecognitionType.OCR,
                                JOCR(expected=expected or [], threshold=.6, only_rec=only_rec, model="march_zh"))
        return detail.filtered_results if detail.hit else []

    def templates(self, image, name, threshold=.72):
        detail = self.recognize(image.copy(), JRecognitionType.TemplateMatch,
                               JTemplateMatch(template=[f"Common/March/{name}.png"],
                                              threshold=[threshold], order_by="Vertical"))
        if name == "bubble" and not detail.hit:
            # Map terrain and marching arrows vary behind the bubble. Ignore
            # that background while retaining the white shape and dark border.
            detail = self.recognize(image.copy(), JRecognitionType.TemplateMatch,
                                   JTemplateMatch(template=["Common/March/bubble_masked.png"],
                                                  threshold=[.85], green_mask=True,
                                                  method=5, order_by="Vertical"))
        if name == "search" and not detail.hit:
            # Exclude the outer edge affected by terrain and marching lines.
            detail = self.recognize(image.copy(), JRecognitionType.TemplateMatch,
                                    JTemplateMatch(template=["Common/March/search_symbol.png"],
                                                   threshold=[.85], order_by="Vertical"))
        return detail.filtered_results if detail.hit else []

    def click(self, x, y):
        self.check_stop()
        if not self.controller.post_click(int(x), int(y)).wait().succeeded:
            raise RuntimeError("通用行军点击失败")

    def text_button(self, text, timeout=8):
        if text == self.dispatch_caption:
            if self.zero_disciples():
                raise ZeroDisciples(f'弟子数量为 0，未点击{self.dispatch_caption}')
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            image = self.screenshot()
            # Exclude top HUD and bottom chat; search variable radial/panel positions.
            y0, y1 = int(image.shape[0] * .25), int(image.shape[0] * .86)
            hits = self.ocr(image[y0:y1], [f"^{text}$"])
            if len(hits) == 1:
                box = hits[0].box
                if text == "进攻":
                    # The caption is outside the radial button's hit area.
                    cx, cy = box.x + box.w / 2, y0 + box.y
                    scale = image.shape[1] / 720
                    left, top = max(0, int(cx - 75 * scale)), max(0, int(cy - 115 * scale))
                    icons = self.templates(image[top:int(cy), left:int(cx + 75 * scale)], "attack", .7)
                    if len(icons) != 1:
                        self.pause(.2)
                        continue
                    icon = icons[0].box
                    self.click(left + icon.x + icon.w / 2, top + icon.y + icon.h / 2)
                else:
                    if text == self.dispatch_caption:
                        self.pending_dispatch = True
                    self.click(box.x + box.w / 2, y0 + box.y + box.h / 2)
                self.pause(.4)
                return True
            self.pause(.2)
        return False

    def slot_number(self, crop, number):
        expected = [f"^{number}$"]
        if self.ocr(crop, expected, only_rec=True):
            return True
        # Isolate the white digit from the coloured portrait behind it, then
        # pad/upscale for single-character OCR. Keep the confidence threshold.
        white = (crop.min(axis=2) >= 200) & (crop.max(axis=2).astype(int) - crop.min(axis=2) < 40)
        clean = np.repeat((white.astype(np.uint8) * 255)[:, :, None], 3, axis=2)
        clean = np.pad(clean, ((4, 4), (4, 4), (0, 0)))
        clean = np.repeat(np.repeat(clean, 3, axis=0), 3, axis=1)
        return bool(self.ocr(clean, expected, only_rec=True))

    def slot_busy(self, image, left, top, size):
        h, w = image.shape[:2]
        # Status badge protrudes above/left of the portrait; the bar sits on
        # its right edge. Neither is part of the portrait identity comparison.
        badge = image[max(0, top - int(size * .18)):top + int(size * .36),
                      max(0, left - int(size * .18)):left + int(size * .38)]
        for name in ("occupied_outbound", "occupied_returning"):
            if self.templates(badge, name, .78):
                return True
        bar = image[max(0, top):min(h, top + size),
                    max(0, left + int(size * .90)):min(w, left + int(size * 1.12))]
        if bar.size == 0:
            return False
        b, g, r = (bar[:, :, i].astype(int) for i in range(3))
        green = (g > 170) & (g > r * 1.3) & (g > b * 1.3)
        yellow = (r > 190) & (g > 160) & (b < 100)
        red = (r > 190) & (g < 110) & (b < 110)
        # Require a near-full-height bar; red clothes and selection borders do not count.
        columns = (green | yellow | red).sum(axis=0) >= size * .85
        run = 0
        for coloured in columns:
            run = run + 1 if coloured else 0
            if run >= max(4, round(size * .035)):
                return True
        return False

    def panel(self, image):
        h, w = image.shape[:2]
        buttons = self.ocr(image[int(h * .5):int(h * .86)], [f"^{self.dispatch_caption}$"])
        if len(buttons) != 1:
            raise RuntimeError(f'未唯一确认{self.dispatch_caption}面板按钮，未检查或派遣队列')
        origin = int(h * .65)
        hits = self.templates(image[origin:], "bubble", .65)
        candidates = []
        for hit in hits:
            try:
                candidate = self.panel_at_bubble(image, origin, hit.box)
            except RuntimeError:
                continue
            selected, slots, busy = candidate
            if slots[selected - 1][0]:
                candidates.append(candidate)
        if len(candidates) != 1:
            raise RuntimeError(f"无法唯一识别出征面板气泡指向（原始候选 {len(hits)}，队号校验通过 {len(candidates)}）")
        selected, slots, self.panel_busy = candidates[0]
        return selected, slots

    def panel_at_bubble(self, image, origin, box):
        h, w = image.shape[:2]
        center = box.x + box.w / 2
        centers = [w * value for value in (.19, .396, .605, .816)]
        selected = min(range(4), key=lambda i: abs(centers[i] - center))
        if abs(centers[selected] - center) > w * .075:
            raise RuntimeError("出征面板气泡未指向有效队列")
        scale = w / 690
        top = round(origin + box.y + box.h + 21 * scale)
        size = round(110 * scale)
        if top < h * .75 or top + size > h * .98:
            raise RuntimeError("气泡不在底部队列上方")
        slots = []
        busy = []
        for i, x in enumerate(centers):
            left = round(x - size / 2)
            crop = image[top:top + size, left:left + size]
            if crop.shape[:2] != (size, size):
                raise RuntimeError("队列区域超出截图")
            blocked = self.templates(crop, "locked", .65) or self.templates(crop, "monthly", .65)
            # Positive number recognition is required; unknown slots are never clicked.
            numbered = False if blocked else self.slot_number(crop[int(size * .72):, :int(size * .25)], i + 1)
            slots.append((numbered, (x, top + size / 2), portrait(crop)))
            busy.append(self.slot_busy(image, left, top, size))
        return selected + 1, slots, busy

    def wait_selected_panel(self, desired):
        confirmations = 0
        last_error = '队列切换未生效'
        for attempt in range(8):
            image = self.screenshot()
            try:
                selected, slots = self.panel(image)
                if selected == desired and slots[desired - 1][0]:
                    confirmations += 1
                    if confirmations >= 2:
                        return selected, slots
                else:
                    confirmations = 0
                    last_error = f'目标第 {desired} 队，当前第 {selected} 队'
            except InterruptedError:
                raise
            except RuntimeError as exc:
                confirmations = 0
                last_error = str(exc)
            if attempt < 7:
                self.pause(.3)
        recorder = getattr(self, 'record_panel_failure', None)
        if callable(recorder):
            recorder(image)
        raise RuntimeError(f'切队后未稳定确认第 {desired} 队：{last_error}')

    def row_anchors(self, image):
        # Gathering squads show recall, while marching squads show speed-up.
        anchors = list(self.templates(image, "speed", .75))
        for candidate in self.templates(image, "recall", .75):
            if not any(abs(candidate.box.y - anchor.box.y) < 15 and
                       abs(candidate.box.x - anchor.box.x) < 15 for anchor in anchors):
                anchors.append(candidate)
        return sorted(anchors, key=lambda anchor: anchor.box.y)

    def snapshot(self):
        image = self.screenshot()
        h, w = image.shape[:2]
        # Find the header in the left upper half, then inspect row text separately.
        xend, ystart, yend = int(w * .37), int(h * .18), int(h * .62)
        self.snapshot_reason = ""
        self.snapshot_status_texts = []
        self.snapshot_rows_reliable = False
        header_region = image[ystart:yend, :xend]
        titles = self.templates(header_region, "header", .75)
        if not titles:
            # The HUD is translucent. Map labels behind 小队 can lower the
            # template score even though its text remains clearly readable.
            labels = [result for result in self.ocr(header_region, ["^小队$"])
                      if result.text.strip() == "小队"]
            if len(labels) == 1:
                box = labels[0].box
                pad = max(3, round(w * 4 / 720))
                top = max(0, box.y - pad)
                title = Rect(box.x, top, box.w, min(header_region.shape[0] - top, box.h + 2 * pad))
            else:
                title = None
        else:
            title = titles[0].box if len(titles) == 1 else None
        if title is None and not titles:
            # With no deployed squads the entire list may disappear.
            world = self.recognize(image, JRecognitionType.And,
                                   JAnd(all_of=["通用行军确认大地图"]))
            anchors = self.row_anchors(image[ystart:yend, :xend])
            valid = bool(world.hit and not anchors)
            self.snapshot_reason = "大地图无小队列表" if valid else "小队标题未识别或当前不是大地图"
            return valid, [], 0
        if title is None:
            self.snapshot_reason = "小队标题匹配不唯一"
            return False, [], 0
        # 数量紧靠标题栏右端，排除左侧地图箭头；每次读取都要求完整分数，失败后才进入下一种读法。
        count_left = int(w * .30)
        count_pattern = r"^[0-4][/／][1-4]$"

        def read_counts(region, only_rec=False):
            # 4/2 等误读格式虽合法，数值仍无效，不能因此跳过后续识别方式。
            values = []
            for result in self.ocr(region, [count_pattern], only_rec=only_rec):
                match = re.fullmatch(r"([0-4])[/／]([1-4])", result.text.strip())
                if match and int(match[1]) <= int(match[2]):
                    values.append(result)
            return values

        top = ystart + title.y
        counts = read_counts(image[top:top + title.h, count_left:xend])
        if len(counts) != 1:
            counts = read_counts(image[top:top + title.h, count_left:xend], only_rec=True)
        if len(counts) != 1:
            # A map label can also produce a false-positive header match.
            # Re-anchor to explicit 小队 text before giving up on the count.
            labels = [result for result in self.ocr(header_region, ["^小队$"])
                      if result.text.strip() == "小队"]
            if len(labels) == 1:
                box = labels[0].box
                pad = max(3, round(w * 4 / 720))
                y = max(0, box.y - pad)
                title = Rect(box.x, y, box.w, min(header_region.shape[0] - y, box.h + 2 * pad))
                top = ystart + title.y
                for only_rec in (False, True):
                    counts = read_counts(image[top:top + title.h, count_left:xend], only_rec=only_rec)
                    if len(counts) == 1:
                        break
        if len(counts) != 1:
            # 窄图可能把斜线漏掉而读成 214；宽区域检测保留上下文，只接受标题同行右侧的分数。
            candidates = read_counts(header_region)
            counts = [result for result in candidates
                      if int(w * .27) <= result.box.x
                      and result.box.x + result.box.w <= xend
                      and title.y <= result.box.y + result.box.h / 2 <= title.y + title.h]
            if len(counts) == 1:
                self.snapshot_reason = '已在小队标题同行的宽区域确认占用数'
        count = None
        if len(counts) == 1:
            match = re.fullmatch(r"([0-4])[/／]([1-4])", counts[0].text.strip())
            if match:
                used, maximum = map(int, match.groups())
                if used <= maximum:
                    count = used
        if count is None:
            self.snapshot_reason = "小队占用数识别失败；仍读取已定位队列状态"
        start = top + title.h
        anchors = self.row_anchors(image[start:yend, :xend])
        complete = count is not None and len(anchors) == count
        if count is not None and not complete:
            self.snapshot_reason = f"小队占用数 {count} 与已识别状态行 {len(anchors)} 不符"
        located = []
        for anchor in anchors:
            row, texts = self.read_squad_row(image, start, anchor.box)
            if row is None:
                self.snapshot_reason = '小队状态行位置无效，等待下一帧'
                return False, [], count or 0
            box = Rect(anchor.box.x, start + anchor.box.y, anchor.box.w, anchor.box.h)
            located.append((box, row, texts))
        # 图标部分漏检时，逐行复核已确认的位置、头像和状态；采集状态同样是有效的可见证据。
        cached_shape, cached_rows = getattr(self, '_snapshot_row_cache', (None, []))
        if (count is not None and 0 < count <= 4 and len(located) < count
                and cached_shape == image.shape[:2] and 0 < len(cached_rows) <= 4):
            # 数量变化时仍可逐行采信头像和状态；完整列表必须重新与当前数量核对，不能沿用旧数量。
            diagnostics = []
            recovered = 0
            for box, old_avatar in cached_rows:
                if any(abs(box.x - current.x) < 15 and abs(box.y - current.y) < 15
                       for current, _, _ in located):
                    continue
                row, texts = self.read_squad_row(image, 0, box)
                score = similarity(row.avatar, old_avatar) if row is not None else 0
                duplicate = row is not None and any(similarity(row.avatar, other.avatar) >= .72
                                                    for _, other, _ in located)
                diagnostics.append((round(score, 3), texts, duplicate))
                readable = row is not None and (row.status is not None
                                               or any(text.strip() == '采集中' for text in texts))
                if readable and score >= .80 and not duplicate:
                    located.append((box, row, texts))
                    recovered += 1
            complete = len(located) == count
            if recovered:
                self.snapshot_reason = ('状态图标漏检；已按原位置、头像和状态文字复核'
                                        if complete else '已恢复部分队列状态，完整列表仍未确认')
            if not complete and time.monotonic() >= getattr(self, '_next_row_recovery_log', 0):
                self.engine.log(f'状态行位置复核未通过：头像相似度、状态原文、头像重复={diagnostics}')
                self.record_panel_failure(image, stage='row_recovery')
                self._next_row_recovery_log = time.monotonic() + 10
        located.sort(key=lambda item: item[0].y)
        rows = [row for _, row, _ in located]
        self.snapshot_status_texts = [texts for _, _, texts in located]
        if complete:
            self._snapshot_row_cache = (image.shape[:2],
                                        [(box, row.avatar.copy()) for box, row, _ in located])
        # A collapsed list cannot provide the row anchors for a nonzero count.
        self.snapshot_rows_reliable = 0 < len(rows) <= 4
        return complete, rows, count if count is not None else len(rows)

    def read_squad_row(self, image, start, box):
        scale = image.shape[1] / 690
        x, y = box.x, start + box.y
        left, top, size = round(x - 197 * scale), round(y - 7 * scale), round(42 * scale)
        if (left < 0 or top - round(6 * scale) < 0
                or top + size > image.shape[0] or left + size > image.shape[1]):
            return None, []
        avatar = portrait(image[top:top + size, left:left + size])
        # Timers below the status are never OCR input.
        crop = image[top - round(6 * scale):top + round(20 * scale),
                     left + round(43 * scale):x - round(5 * scale)]
        texts = [r.text for r in self.ocr(crop, only_rec=True)]
        status = next((s for s in map(parse_status, texts) if s is not None), None)
        if status is None:
            # The left edge may include a map/icon fragment. Keep the complete
            # coordinate line and retry without that edge before shortening.
            inset = [r.text for r in self.ocr(crop[:, round(12 * scale):], only_rec=True)]
            texts.extend(inset)
            status = next((s for s in map(parse_status, inset) if s is not None), None)
        if status is None:
            short = [r.text for r in self.ocr(crop[:, :round(80 * scale)], only_rec=True)]
            texts.extend(short)
            status = next((s for s in map(parse_status, short)
                           if s in (MarchState.ASSEMBLING, MarchState.FIGHTING, MarchState.RETURNING)), None)
        return SquadRow(avatar, status), texts


    def dispatch(self, target, queue=None, select_target=None, timeout=15):
        """Enter world, call target selector (or click point), dispatch exactly once."""
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("出征确认超时必须为有限正数")
        if queue is not None and (type(queue) is not int or not 1 <= queue <= 4):
            raise ValueError("queue 必须是 1–4 或 None")
        if select_target is None and (not isinstance(target, (tuple, list)) or
                                      len(target) != 2 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in target)):
            raise ValueError("调用方必须提供目标坐标或 select_target 回调")
        if not self.pipeline("通用行军进入大地图"):
            self.record_panel_failure(self.screenshot())
            raise RuntimeError("无法进入大地图")
        existing = self.pre_dispatch_rows()
        if select_target is not None:
            select_target(self.engine)
        else:
            image = self.screenshot()
            if not (0 <= target[0] < image.shape[1] and 0 <= target[1] < image.shape[0]):
                raise ValueError("目标坐标超出 Maa 截图")
            self.click(*target)
        if not self.text_button("进攻"):
            raise RuntimeError("未找到目标的进攻按钮")
        self.pause(.6)
        for attempt in range(3):
            try:
                return self.dispatch_from_panel(queue=queue, existing=existing, timeout=timeout)
            except RelocateAfterStamina:
                if attempt == 2 or select_target is None:
                    raise
                existing = self.pre_dispatch_rows()
                select_target(self.engine)
                if not self.open_target_panel():
                    raise RuntimeError('补体后无法重新打开出征面板')

    def _empty_baseline_from_panel(self, queue, slots):
        return False

    def _submit_from_panel(self, queue=None, *, existing=None, timeout=15):
        """Continue an already-open dispatch panel without navigating away."""
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("出征确认超时必须为有限正数")
        if queue is not None and (type(queue) is not int or not 1 <= queue <= 4):
            raise ValueError("queue 必须是 1–4 或 None")
        baseline_known = existing is not None and getattr(self, 'pre_snapshot_reliable', True)
        existing = existing or []
        selected, slots = self.panel(self.screenshot())
        desired = queue or selected
        if getattr(self, 'panel_busy', [False] * 4)[desired - 1]:
            raise RuntimeError(f"第 {desired} 队正在外出，未出征")
        if not slots[desired - 1][0]:
            raise RuntimeError(f"第 {desired} 队未解锁或无法确认，未出征")
        if selected != desired:
            self.click(*slots[desired - 1][1])
            self.pause(.3)
            selected, slots = self.wait_selected_panel(desired)
        # At most one auto-deploy click, followed by a fresh button recognition.
        if self.text_button("一键上阵", timeout=.6):
            self.pause(.6)
        selected, slots = self.panel(self.screenshot())
        if selected != desired or not slots[desired - 1][0]:
            raise RuntimeError("出征前队列确认失败")
        selected_avatar = slots[desired - 1][2]
        if getattr(self, 'panel_busy', [False] * 4)[desired - 1]:
            raise RuntimeError(f"第 {desired} 队出现占用标记，未点击出征")
        if any(similarity(row.avatar, self.hud_avatar(desired, selected_avatar)) >= .65 for row in existing):
            raise RuntimeError("所选队伍已在行军或与已有队伍头像相同，无法唯一跟踪")
        if not baseline_known and not existing and self._empty_baseline_from_panel(desired, slots):
            baseline_known = self.pending_baseline_reliable = True
            self.engine.log("出征面板连续两帧确认四队空闲，用于核对唯一新增队伍")
        if self.zero_disciples():
            raise ZeroDisciples("弟子数量为 0，等待队伍返回")
        handle = MarchHandle(desired, selected_avatar, MarchTracker(), panel_avatar=selected_avatar.copy())
        self.pending_handle = handle
        # text_button 点击前仍会检查数量；检查失败时，不能将未提交的队伍作为未知出征进行复核。
        self.pending_dispatch = False
        if not self.text_button("出征"):
            self.pending_dispatch = False
            raise RuntimeError("未找到出征按钮")
        self.pending_dispatch = True
        deadline = time.monotonic() + timeout
        previous_added = None
        added_confirmations = 0
        previous_portrait = None
        portrait_confirmations = 0
        next_diagnostic = 0
        while time.monotonic() < deadline:
            valid, rows, count = self.snapshot()
            scores = [similarity(row.avatar, self.hud_avatar(desired, selected_avatar)) for row in rows]
            candidate = self.matching_dispatch_row(valid, rows, selected_avatar)
            confirmed = None
            method = "头像唯一匹配"
            if candidate is not None:
                if valid:
                    confirmed = candidate
                else:
                    portrait_confirmations = (portrait_confirmations + 1
                        if previous_portrait is not None
                        and similarity(previous_portrait.avatar, candidate.avatar) >= .85 else 1)
                    previous_portrait = candidate
                    if portrait_confirmations >= 3:
                        confirmed = candidate
                        method = '数量栏不可靠；头像与正确状态连续三帧确认'
            else:
                previous_portrait = None
                portrait_confirmations = 0
            if confirmed is None:
                added = new_dispatched_row(existing, rows, count) if valid and baseline_known else None
                if added is not None and added.status not in self.dispatch_states:
                    added = None
                if added is None:
                    previous_added = None
                    added_confirmations = 0
                else:
                    added_confirmations = (added_confirmations + 1 if previous_added is not None
                                           and similarity(previous_added.avatar, added.avatar) >= .85 else 1)
                    previous_added = added
                    if added_confirmations >= 3:
                        confirmed = added
                        method = "旧队伍匹配（允许已知返回队伍消失）且唯一新增行军队伍，连续三帧确认"
            if confirmed is not None:
                handle.avatar = confirmed.avatar
                handle.last_count = count if valid else len(rows)
                handle.tracker.observe(visible=True, status=confirmed.status, reliable=True)
                self.remember_dispatch_avatar(handle)
                self.engine.log(f"第 {desired} 队已出征：{handle.tracker.state}；确认方式：{method}")
                return handle
            if time.monotonic() >= next_diagnostic:
                self.engine.log(f"第 {desired} 队出征确认中：列表可靠={valid}，占用={count}，"
                                f"出征前基线可靠={baseline_known}，原队伍数={len(existing)}，"
                                f"头像相似度={[round(score, 3) for score in scores]}，"
                                f"状态={[row.status for row in rows]}，新增确认帧={added_confirmations}，头像确认帧={portrait_confirmations}")
                next_diagnostic = time.monotonic() + 3
            self.pause(.3)
        self.engine.log(f"出征确认失败现场：队列={desired}，小队识别原因={getattr(self, 'snapshot_reason', '')}，"
                        f"状态原文={getattr(self, 'snapshot_status_texts', [])}")
        self.record_panel_failure(self.screenshot())
        raise TimeoutError("已点击出征，但未确认对应小队；不会重复点击出征")

    def poll(self, handle):
        if handle.tracker.state == MarchState.COMPLETED:
            return True
        valid, rows, count = self.snapshot()
        matches = [row for row in rows if similarity(row.avatar, handle.avatar) >= .72]
        previous = handle.tracker.state
        done = handle.tracker.observe(visible=bool(matches),
                    status=matches[0].status if len(matches) == 1 else None,
                    reliable=valid and len(matches) <= 1,
                    count_decreased=count < handle.last_count)
        if valid and len(matches) == 1:
            handle.last_count = count
        if handle.tracker.state != previous:
            self.engine.log(f"第 {handle.queue} 队：{handle.tracker.state}")
        return done

    def wait(self, handle, timeout=900, poll_interval=.5):
        if not math.isfinite(timeout) or timeout <= 0 or not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("等待超时和轮询间隔必须为有限正数")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.poll(handle):
                return handle
            self.pause(poll_interval)
        raise TimeoutError(f"第 {handle.queue} 队未确认返回后消失，行军等待超时")


def run(engine, case):
    """Case-compatible entry. Caller owns the automation mutex, as for ordinary cases."""
    params = case.parameters or {}
    timeout = float(params.get("timeout", 900))
    interval = float(params.get("poll_interval", .5))
    if not all(math.isfinite(v) and v > 0 for v in (timeout, interval)):
        raise ValueError("timeout 和 poll_interval 必须为有限正数")
    march = March(engine)
    handle = march.dispatch(params.get("target"), params.get("queue"))
    march.wait(handle, timeout=timeout, poll_interval=interval)
    return f"第 {handle.queue} 队行军结束（已确认返回后消失）"
