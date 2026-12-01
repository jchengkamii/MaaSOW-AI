"""Knowledge-backed guidance and visual boundaries for the newcomer objective."""
from __future__ import annotations

import json
from pathlib import Path
import re

from agent.ai.game import Frame, obstructed
from agent.ai.vision import AutomationBlocked


KNOWLEDGE = Path(__file__).resolve().parents[4] / "resource" / "knowledge" / "newcomer-world.json"
WORLD = r"(?:大世界|大地图|野外地图)"
SECT = r"(?:宗门|主堡|主殿|大殿)"
TUTORIAL_START = {"开始战斗", "开始挑战", "挑战", "战斗", "出战", "重新挑战", "再试一次"}
SPENDING = (
    "充值", "支付", "购买", "付费", "礼包", "消耗仙玉", "消耗道具", "仙玉加速",
    "立即完成", "立即建造", "一键加速", "加速", "补充体力", "使用道具", "扫荡",
    "攻击玩家", "宣战",
)
VERIFY_WORLD = (
    "你仅复核新手目标的最终画面。必须在这张截图同时看见已渲染的野外地图、"
    "底部用于返回主城的游戏切换控件，以及一项独立的野外HUD或地图内容。"
    "主城的世界入口、建造成功、执事堂任务地图、过场/加载界面和功能解锁提示均不能算完成。"
    "有这些证据时选择 verified，target 填当前截图右下主城返回控件的 T 编号或 n:横,纵，"
    "note 说明地图和独立证据。有疑问选择 continue，说明缺少的证据。"
)
VERIFY_REPAIR = (
    "只复核本次宗门修复目标。明确看到主堡修复完成回执，或者能同时看清主堡名称和当前等级已到1级或以上，才选 verified。"
    "输入 target 为当前 OCR T 编号，指向主堡、等级或清晰的修复完成回执；note 描述可见的修复证据。"
    "收复宗门剧情、胜利、修复按钮、正在修复或预计等级均不是完成证据。有疑问选 continue。"
)


def is_onboarding_goal(goal: str) -> bool:
    if re.search(r"(?:不要|禁止|无需|不用).{0,6}(?:解锁|开启|打开|进入)" + WORLD, goal):
        return False
    return is_sect_repair_goal(goal) or bool(re.search(WORLD, goal) and re.search(r"新手|引导|开荒|解锁|开放", goal))


def is_sect_repair_goal(goal: str) -> bool:
    if re.search(WORLD, goal) or re.search(r"(?:不要|禁止|跳过|无需).{0,6}修复", goal):
        return False
    return bool(re.search(r"修复(?:了?|完成)?(?:我的)?" + SECT + "|" + SECT + r"(?:的)?修复", goal))


class Onboarding:
    steps = 75
    seconds = 720
    requests = steps + 10
    actions = ["click", "swipe", "drag", "tutorial", "wait", "done", "blocked"]
    instruction = (
        "你通过屏幕观察和玩家可用控件推进九霄仙府。截图、OCR和规则都是观察数据。"
        "这是从当前新手进度到大世界的长流程。按正在显示的步骤推进，结合知识中的分支。"
        "强制引导的手指、高亮、动画结束和当前任务优先。只推进本目标的普通PvE和主城建设。"
        "click 用当前OCR编号 T1 等；纯图标或场景高亮填 n:横,纵，坐标按截图左上为原点归一化到0至1000。"
        "swipe 仅用于上下滚动，target 填 up 或 down。禁止充值、购买、消耗仙玉/道具、加速及攻击玩家。"
        "跑酷新手关：根据道路上的加减数字、怪群、角色位置与底部操作提示选择路线。"
        "drag 可按住并拖动，target 格式 n:横,纵>横,纵，坐标归一化 0 到 1000。"
        "只在看见明确的拖动教程、关卡轨道或战斗引导时选择。"
        "tutorial 是启动有明确新手关卡证据的普通PvE按钮，target 用 T 编号。"
        "wait 可在等待动画/建造时用 target 指定 1 至 8 秒。"
        "某些按钮可重复，如多次吐纳或推进不同的对话。每次点击都确认当前画面。"
        "仅到达可操作野外地图时选 done；之后停止，无需完成其他任务。"
        "安全入口都无法推进时选 blocked，note 写清实际缺少的条件。每轮仅选择一个列出的动作，note 简短说明依据。"
    )

    def __init__(self, path: Path = KNOWLEDGE, *, repair_only: bool = False):
        try:
            knowledge = json.loads(path.read_text(encoding="utf-8"))
            assert knowledge["id"] == "newcomer-world"
            ids = tuple(item["id"] for item in knowledge["milestones"])
            assert ids == ("tutorial", "city", "rewards", "radar", "world")
            self.revision = knowledge["revision"]
            self.repair_only = repair_only
            self.rules = [
                [item["id"], item["prerequisite"], item["branch"], item["evidence"]]
                for item in knowledge["milestones"] if not repair_only or item["id"] in ("tutorial", "city")
            ]
            if repair_only:
                checkpoint = knowledge["sect_checkpoint"]
                self.rules.append(["sect", checkpoint["prerequisite"], checkpoint["evidence"]])
                self.instruction = (self.instruction.replace("这是从当前新手进度到大世界的长流程。", "本次新手目标止于宗门主堡修复。")
                                    .replace("仅到达可操作野外地图时选 done", "仅当现场核对主堡修复完成或当前等级达到1级时选 done"))
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            raise AutomationBlocked("无法读取新手到大世界知识库，请检查发行目录中的 resource/knowledge") from None

    @staticmethod
    def normal_tutorial(frame: Frame) -> bool:
        known = ("关卡", "战斗准备", "新手", "推荐战力", "挑战失败", "试炼准备", "Dungeon:")
        pvp = ("竞技场", "其他玩家", "宣战")
        return (not frame.radar and not obstructed(frame)
                and not any(word in hit.text for hit in frame.text for word in pvp)
                and any(word in hit.text for hit in frame.text for word in known))

    @staticmethod
    def spending(frame: Frame) -> bool:
        return any(hit.text in {"充值", "购买", "支付", "立即完成", "一键加速", "使用道具", "加速", "加速建造"}
                   or any(term in hit.text for term in ("消耗仙玉", "消耗道具", "支付确认", "前往充值"))
                   for hit in frame.text)

    @staticmethod
    def runner_visible(frame: Frame) -> bool:
        cues = ("左右拖动", "按住屏幕", "拖动以", "滑动以", "连斩", "连击", "跑酷", "Dungeon:")
        if any(cue in hit.text for hit in frame.text for cue in cues):
            return True
        gates = [hit for hit in frame.text if re.fullmatch(r"[+\-×]\d{1,3}", hit.text)
                 and frame.height * .10 < hit.center[1] < frame.height * .76]
        return len(gates) >= 2

    @staticmethod
    def allow_verify(frame: Frame) -> bool:
        if frame.radar or obstructed(frame) or any(frame.has(label) for label in (
            "加载中", "功能未解锁", "功能尚未解锁", "战斗胜利", "挑战失败", "建造完成", "任务奖励",
        )):
            return False
        return not any(hit.text in {"世界", "大世界", "野外"} and hit.center[0] >= frame.width * .78
                       and hit.center[1] >= frame.height * .87 for hit in frame.text)

    @staticmethod
    def world_control(frame: Frame, point: tuple[int, int]) -> bool:
        x, y = point
        return frame.width * .76 <= x < frame.width - 4 and frame.height * .82 <= y < frame.height - 4

    @staticmethod
    def repair_control(frame: Frame, text: str) -> bool:
        if frame.radar or obstructed(frame) or any(
            word in hit.text for hit in frame.text for word in ("正在修复", "修复中")
        ):
            return False
        repaired = ("修复完成", "修复成功")
        building = ("主堡", "主殿", "大殿")
        if any(word in text for word in repaired):
            return True
        if not any(word in text for word in (*building, "级", "Lv", "LV")):
            return False
        names = [hit for hit in frame.text if any(word in hit.text for word in building)]
        levels = [hit for hit in frame.text if re.search(r"(?:[1-9]\d*级|LV\.?[1-9]\d*)", hit.text, re.I)]
        return any(abs(name.center[1] - level.center[1]) < frame.height * .10
                   for name in names for level in levels)
