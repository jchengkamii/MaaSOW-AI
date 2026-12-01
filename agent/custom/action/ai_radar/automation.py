"""Radar tools for the autonomous runner, including guarded beast dispatch."""
from __future__ import annotations

import json
import os
import time

from agent.ai.autonomous import PLANNER, AutonomousFlow
from agent.ai import recognition_tuning
from agent.ai.diagnostics import RecognitionBlocked, RepairProbe, hit_evidence
from agent.ai.game import Frame, TextHit, obstructed, same_control
from agent.ai.storage import AUTONOMOUS_PENDING, PENDING_DISPATCH
from agent.ai.vision import AutomationBlocked

from .battle import Marker, RadarMarch, attack_option, radar_forward, world_target
from .workflow import RadarFlow

RADAR_ICONS = {
    "蓝色雷达标记": ("event_blue_skull_ai", .92, False),
    "紫色雷达标记": ("event_purple_runtime", .73, True),
    "黄色雷达标记": ("event_yellow_runtime", .63, True),
    "红色雷达标记": ("event_red_runtime", .73, True),
}


class RadarAutomation(AutonomousFlow):
    instruction = PLANNER.format(
        entry_tools="radar：仅在尚未进入执事堂时使用。",
        scene_tools=(
            "attack：仅当目标需要战斗且当前大世界妖兽详情可用时使用。程序会核对目标并派遣一次。"
            "前往后若看到目标妖兽详情，可通过 attack 继续对应战斗。保留详情以核对当前目标。"
        ),
    )
    actions = ("preset", "radar", "click", "swipe", "attack", "wait", "done", "blocked")

    def _context_fields(self, frame):
        return {"雷达地图": frame.radar}

    def _actions_for(self, frame, catalog):
        return [
            action for action in super()._actions_for(frame, catalog)
            if (action != "radar" or not frame.radar)
            and (action != "attack" or world_target(frame) is not None)
        ]

    def _targets(self, frame: Frame) -> dict[str, TextHit]:
        targets = super()._targets(frame)
        if not frame.radar or obstructed(frame) or frame.has("前往"):
            return targets

        region = (25, int(frame.height * .22), frame.width - 25, int(frame.height * .74))
        icons = []
        for label, (asset, threshold, mask) in RADAR_ICONS.items():
            for box in self.game.template(frame, region, f"AutoRadar/{asset}.png", threshold, green_mask=mask):
                item = TextHit(label, box)
                x, y = item.center
                if any(max(abs(x - old.center[0]), abs(y - old.center[1])) < 24 for old in icons):
                    continue
                if Marker(x, y, frame.pixels[y-16:y+16, x-16:x+16, :3]).finished(frame):
                    continue
                icons.append(item)
        icons.sort(key=lambda item: (item.center[1], item.center[0]))
        targets.update((f"V{i}", item) for i, item in enumerate(icons[:10], 1))
        return targets

    def _control_padding(self, frame, fresh, old, new):
        if old == radar_forward(frame) and new == radar_forward(fresh):
            return 0, 0
        return super()._control_padding(frame, fresh, old, new)

    def _is_navigation_target(self, frame, fresh, old, new):
        return (old == radar_forward(frame) and new == radar_forward(fresh)
                or super()._is_navigation_target(frame, fresh, old, new))

    def _guard_repair_probe(self, frame, fresh, old, new):
        if old != radar_forward(frame, max_y=.99) or new != radar_forward(fresh, max_y=.99):
            return None
        if self._restricted_hits(fresh, *new.center, 0, 0):
            return None
        observed = max(old.center[1] / frame.height, new.center[1] / fresh.height)
        limit = recognition_tuning.RADAR_FORWARD_MAX_Y
        return RepairProbe("RADAR_FORWARD_MAX_Y", observed, limit) if observed > limit else None

    def _match_visual_target(self, frame, hit):
        if not frame.radar or frame.has("前往") or obstructed(frame):
            raise RecognitionBlocked(
                "原雷达标记在新画面上无法复核", "radar_marker_scene",
                details={"control": hit.text, "radar": frame.radar,
                         "forward": frame.has("前往"), "obstructed": obstructed(frame)},
            )
        x, y = hit.center
        box = hit.box
        region = (max(0, box.x - 18), max(0, box.y - 18), min(frame.width, box.x + box.w + 18),
                  min(frame.height, box.y + box.h + 18))
        asset, threshold, mask = RADAR_ICONS[hit.text]
        template = f"AutoRadar/{asset}.png"
        candidates = []
        for found in self.game.template(frame, region, template, threshold, green_mask=mask):
            item = TextHit(hit.text, found)
            nx, ny = item.center
            shift = max(abs(nx - x), abs(ny - y))
            if shift <= 16:
                finished = Marker(nx, ny, frame.pixels[ny-16:ny+16, nx-16:nx+16, :3]).finished(frame)
                candidates.append((item, shift, finished))
        limit = recognition_tuning.RADAR_MARKER_SHIFT
        matches = [(item, finished) for item, shift, finished in candidates if shift <= limit]
        if len(matches) == 1 and not matches[0][1]:
            return matches[0][0]
        probe = None
        if len(candidates) == 1:
            item, shift, finished = candidates[0]
            if (shift > limit and not finished and self._inside(frame, *item.center)
                    and not self._restricted_hits(frame, *item.center, 35, 32)):
                probe = RepairProbe("RADAR_MARKER_SHIFT", shift, limit)
        raise RecognitionBlocked(
            "原雷达标记在新画面上无法复核", "radar_marker_recheck",
            details={"template": template, "threshold": threshold, "region": region, "max_shift": limit,
                     "original": hit_evidence(hit),
                     "candidates": [{**hit_evidence(item), "shift": shift, "completed": finished}
                                    for item, shift, finished in candidates[:4]]},
            probe=probe,
        )

    def _attack(self, frame: Frame):
        journal = self.cache / AUTONOMOUS_PENDING
        if self.dispatch_uncertain or journal.exists() or (self.cache / PENDING_DISPATCH).exists():
            raise AutomationBlocked("已有未核对的派遣结果，请先查看事件状态")
        target = world_target(frame)
        if target is None:
            raise AutomationBlocked("请先在大世界打开目标妖兽详情")
        button = attack_option(self.game, frame, target)
        if button is None:
            raise AutomationBlocked("当前详情中未确认妖兽的唯一进攻入口")

        def record_submission():
            journal.parent.mkdir(parents=True, exist_ok=True)
            with journal.open("x", encoding="utf-8") as output:
                json.dump({"target": target.name, "power": target.power, "time": time.time()}, output)
                output.flush()
                os.fsync(output.fileno())

        march = RadarMarch(self.game, target, record_submission)
        baseline = march.pre_dispatch_rows()
        fresh = self.game.capture()
        if not target.matches(world_target(fresh)):
            raise AutomationBlocked("操作前所选妖兽已变化")
        current = attack_option(self.game, fresh, target)
        if current is None or not same_control(frame, fresh, button, current):
            raise AutomationBlocked("操作前无法复核进攻按钮")
        self.game.click(*current.center)
        try:
            handle = march.dispatch_from_panel(existing=baseline, timeout=12)
            self._remember("已确认队伍出发，等待同一队伍返回")
            march.wait(handle, timeout=150)
        except (RuntimeError, TimeoutError) as exc:
            if not journal.exists():
                raise
            raise RecognitionBlocked(
                f"已尝试提交出征，当前队伍结果待核对。{exc}", "radar_dispatch_confirmation",
                details={"control": target.name, "power": target.power,
                         "hud_baseline_reliable": getattr(march, "pre_snapshot_reliable", False),
                         "confirmation_baseline_reliable": getattr(march, "pending_baseline_reliable", False),
                         "original_rows": len(baseline), "hud_reason": getattr(march, "snapshot_reason", ""),
                         "hud_status": getattr(march, "snapshot_status_texts", [])},
            ) from exc
        journal.unlink(missing_ok=True)

    def _skill(self, preset, options):
        if preset["case_id"] is None:
            self.used.add(preset["id"])
            return RadarFlow(self.game, self.cache / "last-success.json", self.progress).run(self.client)
        return super()._skill(preset, options)

    def _perform(self, frame, action, target, targets, note):
        if action == "radar":
            if frame.radar:
                raise AutomationBlocked("当前已在雷达地图，请查看画面上标记或已打开的详情")
            if obstructed(frame) or not self.game.navigate():
                raise AutomationBlocked("当前无法从此画面打开雷达，请先寻找游戏内返回入口")
            self._remember("已定位执事堂雷达，继续检查事件")
        elif action == "attack":
            self._attack(frame)
            self._remember("已核验对应队伍返回，继续检查事件结果")
        else:
            super()._perform(frame, action, target, targets, note)
