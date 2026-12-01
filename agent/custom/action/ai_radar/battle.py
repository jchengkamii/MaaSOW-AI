"""Screen evidence for the scoped radar beast encounter."""
from __future__ import annotations

from dataclasses import dataclass
import re

import numpy as np
from PIL import Image, ImageFilter

from agent.custom.action.march.dispatch_panel import ZeroDisciples
from agent.custom.action.march.march import March, similarity

from agent.ai.game import Frame, TextHit, obstructed
from agent.ai import recognition_tuning
from agent.ai.vision import AutomationBlocked

BEAST = "清理妖兽"


@dataclass(frozen=True)
class BeastTarget:
    name: str
    power: str
    title: TextHit

    def matches(self, other: BeastTarget | None) -> bool:
        return other is not None and (self.name, self.power) == (other.name, other.power)


def world_target(frame: Frame) -> BeastTarget | None:
    if frame.radar or obstructed(frame):
        return None
    titles = []
    powers = []
    for hit in frame.text:
        x, y = hit.center
        if not .20 * frame.width <= x <= .75 * frame.width:
            continue
        if .28 * frame.height <= y <= .40 * frame.height:
            match = re.fullmatch(r"[^等级]{0,2}等级(\d{1,3}[\u3400-\u9fff]{2,12})", hit.text)
            if match:
                titles.append((match[1], hit))
        if .45 * frame.height <= y <= .59 * frame.height:
            match = re.fullmatch(r"推荐战力[:：]?(\d{4,10})", hit.text)
            if match:
                powers.append(match[1])
    if len(titles) != 1 or len(powers) != 1:
        return None
    name, title = titles[0]
    return BeastTarget(name, powers[0], title)


@dataclass(frozen=True)
class Marker:
    x: int
    y: int
    patch: np.ndarray

    @staticmethod
    def _red_mark(frame: Frame, x: int, y: int) -> np.ndarray:
        corner = frame.pixels[max(y - 43, 0):max(y - 9, 0), x + 11:x + 48, :3].astype(np.int16)
        if corner.size == 0:
            return np.zeros((0, 0), dtype=bool)
        blue, green, red = np.moveaxis(corner, -1, 0)
        return (red >= 185) & (red - green >= 80) & (red - blue >= 65)

    def red_pixels(self, frame: Frame) -> int:
        return int(np.count_nonzero(self._red_mark(frame, self.x, self.y)))

    def finished(self, frame: Frame) -> bool:
        if not frame.radar:
            return False
        # The event icon shifts by 5px between selected and unselected states
        # in the real captures. Search only close to the original pinned icon.
        left, top = self.x - 23, self.y - 23
        region = frame.pixels[top:top + 46, left:left + 46, :3].astype(np.int16)
        if region.shape != (46, 46, 3):
            return False
        windows = np.lib.stride_tricks.sliding_window_view(region, (32, 32), axis=(0, 1))
        reference = self.patch.transpose(2, 0, 1).astype(np.int16)
        errors = np.abs(windows - reference).mean(axis=(2, 3, 4))
        dy, dx = np.unravel_index(errors.argmin(), errors.shape)
        if errors[dy, dx] > 18:
            return False
        center_x, center_y = left + int(dx) + 16, top + int(dy) + 16
        rows, cols = np.nonzero(self._red_mark(frame, center_x, center_y))
        if len(rows) < 35:
            return False
        width, height = int(np.ptp(cols)) + 1, int(np.ptp(rows)) + 1
        return (5 <= width <= 25 and 5 <= height <= 25
                and .55 <= width / height <= 1.8 and len(rows) >= .42 * width * height)


def selected_marker(frame: Frame) -> Marker | None:
    # The actual detail view has four yellow corner marks around the blue skull.
    # The 720-pixel short side here is the normal capture size used by MaaSOW.
    if frame.width != 720 or not frame.radar:
        return None
    image = frame.pixels[:, :, :3].astype(np.int16)
    blue, green, red = np.moveaxis(image, -1, 0)
    yellow = ((red >= 225) & (green >= 160) & (blue <= 150)
              & (red >= green + 10) & (green >= blue + 48))
    near = np.asarray(Image.fromarray(yellow.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(9))) > 0
    arena = np.zeros(near.shape, dtype=bool)
    arena[int(.25 * frame.height):int(.67 * frame.height), 49:-49] = True
    matches = np.zeros(near.shape, dtype=bool)
    for step in (35, 38, 41):
        corners = arena.copy()
        for dx, dy in ((-step, -step), (step, -step), (-step, step), (step, step)):
            corners &= np.roll(near, shift=(dy, dx), axis=(0, 1))
        matches |= corners
    ys, xs = np.nonzero(matches)
    if not len(xs) or np.ptp(xs) > 26 or np.ptp(ys) > 26:
        return None
    is_blue = (blue > red + 50) & (blue > green + 18)
    if np.count_nonzero(matches & is_blue) < len(xs) / 3:
        return None
    x, y = round(float(np.median(xs))), round(float(np.median(ys)))
    marker = Marker(x, y, image[y - 16:y + 16, x - 16:x + 16].copy())
    return marker if marker.red_pixels(frame) < 12 else None


def radar_forward(frame: Frame, *, max_y=None) -> TextHit | None:
    if not frame.radar or obstructed(frame) or frame.has("一键领取") or frame.has("一键执行"):
        return None
    if max_y is None:
        max_y = recognition_tuning.RADAR_FORWARD_MAX_Y
    actions = [hit for hit in frame.text if hit.text == "前往"
               and .88 <= hit.center[1] / frame.height <= max_y
               and .28 <= hit.center[0] / frame.width <= .72]
    return actions[0] if len(actions) == 1 else None


def _blue_markers(game, frame: Frame, bottom: float, threshold: float):
    region = (45, int(frame.height * .26), frame.width - 45, int(frame.height * bottom))
    for box in game.template(frame, region, "AutoRadar/event_blue_skull_ai.png", threshold):
        icon = TextHit("清理妖兽图标", box)
        x, y = icon.center
        patch = frame.pixels[y - 16:y + 16, x - 16:x + 16, :3]
        blue, green, red = np.moveaxis(patch.astype(np.int16), -1, 0)
        if np.count_nonzero((blue > red + 50) & (blue > green + 18)) >= 32 * 32 * .30:
            yield icon, Marker(x, y, patch)


def scan_beast_icons(game, frame: Frame, *, include_detail=False) -> tuple[list[TextHit], int] | None:
    if frame.width != 720 or not frame.radar or obstructed(frame):
        return None
    detail = include_detail and radar_forward(frame) is not None
    if not detail:
        for hit in frame.text:
            x, y = hit.center
            if y <= frame.height * .68:
                continue
            # Bulk actions and small OCR digits belong to the radar footer.
            if y >= frame.height * .90:
                if .28 <= x / frame.width <= .72 and hit.text in {"一键领取", "一键执行"}:
                    continue
                if (x <= .14 * frame.width or x >= .86 * frame.width) and re.fullmatch(r"[0-9]{1,2}", hit.text):
                    continue
            return None
    # A radar event sheet starts at 68% of the capture. Only select icons
    # wholly above it when switching away from another open event.
    bottom = .67 if detail else .71
    candidates = []
    completed = 0
    for icon, marker in _blue_markers(game, frame, bottom, .92):
        if marker.red_pixels(frame) < 12:
            candidates.append(icon)
        elif marker.finished(frame):
            completed += 1
    if not candidates and not detail:
        # The changing map background lowers the template score of some
        # finished icons. The extra matches are only used to report red dots.
        completed = max(completed, sum(marker.finished(frame)
                                        for _, marker in _blue_markers(game, frame, bottom, .88)))
    return sorted(candidates, key=lambda option: (option.center[1], option.center[0])), completed


def attack_option(game, frame: Frame, target: BeastTarget) -> TextHit | None:
    x, y = target.title.center
    left = max(0, round(x - 80))
    right = min(frame.width, round(x + 145))
    top = max(round(frame.height * .60), y)
    bottom = round(frame.height * .85)
    hits = game.template(frame, (left, top, right, bottom), "Common/March/attack.png", 0.73)
    if len(hits) != 1:
        return None
    return TextHit("进攻", hits[0])


class RadarMarch(March):
    def __init__(self, game, target: BeastTarget, record_submission):
        super().__init__(game.engine)
        self.game = game
        self.target = target
        self.record_submission = record_submission

    def _empty_baseline_from_panel(self, queue, slots):
        # A radar target tooltip hides the world HUD. A fully identified,
        # unchanged dispatch panel can prove that there are no other marches.
        if len(slots) != 4 or len(self.panel_busy) != 4 or any(self.panel_busy) or not all(slot[0] for slot in slots):
            return False
        self.pause(.35)
        selected, fresh = self.panel(self.screenshot())
        if (len(fresh) != 4 or len(self.panel_busy) != 4 or selected != queue or self.panel_busy[queue - 1]
                or similarity(slots[queue - 1][2], fresh[queue - 1][2]) < .80):
            raise AutomationBlocked("复核空闲面板时选中队伍发生变化，未点击出征")
        return (not any(self.panel_busy) and all(slot[0] for slot in fresh)
                and all(similarity(old[2], new[2]) >= .80 for old, new in zip(slots, fresh)))

    def text_button(self, text, timeout=8):
        if text != self.dispatch_caption:
            return super().text_button(text, timeout)
        if self.zero_disciples():
            raise ZeroDisciples("弟子数量为 0，停止出征")

        frame = self.game.capture()
        power_seen = any(hit.text == self.target.power and
                         .45 * frame.width <= hit.center[0] <= .70 * frame.width and
                         .49 * frame.height <= hit.center[1] <= .56 * frame.height
                         for hit in frame.text)
        if obstructed(frame) or not power_seen or not frame.has("弟子数量") or not frame.has("必胜"):
            raise AutomationBlocked("未确认出征面板中同一目标的战力、弟子数和必胜提示")
        cost = self.game.explicit_stamina_cost(frame)
        if cost is None or not 1 <= cost <= 8:
            raise AutomationBlocked("出征体力消耗未能确认或超过 8，停止出征")
        actions = [hit for hit in frame.text if hit.text == self.dispatch_caption
                   and .16 <= hit.center[0] / frame.width <= .71
                   and .61 <= hit.center[1] / frame.height <= .86]
        if len(actions) != 1:
            raise AutomationBlocked("未确认同一画面中唯一的出征按钮")
        # A click with an uncertain result must remain pending for the existing
        # March reconciliation. Do not re-enter the generic OCR click loop.
        self.record_submission()
        self.pending_dispatch = True
        self.click(*actions[0].center)
        self.pause(.4)
        return True
