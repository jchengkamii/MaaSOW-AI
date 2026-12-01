from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from .presets import DEMON_CHRONICLE_PRESET, DEMON_CHRONICLE_TITLE
from .vision import AutomationBlocked, InvalidModelAction


APPROACHES = {
    "observe_first": "从当前画面重新定位任务入口和目标，再执行",
    "verify_steps": "每个关键操作后核对结果，确认状态变化后再继续",
    "alternate_entry": "原入口未推进时，改用一个识别清楚的备用入口",
}
PRIORITIES = {
    "balanced": "兼顾增员和清怪",
    "recruit": "优先打破增员球",
    "boost": "优先打高并通过增益门",
    "enemy": "优先集中火力清怪",
}
ALIGNMENTS = {"normal": "常规对位", "precise": "小幅精确对位", "steady": "减少来回换道"}
FACTS = ("stage", "kills", "elapsed_seconds", "cleared", "completed", "dispatched", "attempt_seconds")

REVIEW_PREFIX = re.compile(
    r"^(?:请|麻烦|帮我|你|现在|主动|来)*(?:复盘|总结失败|分析失败|调整打法|更新打法|更新通关策略|失败反馈)"
)
FAILURE_FEEDBACK = re.compile(
    r"(?:失败|没通关|没过|输了)(?:的)?原因|(?:失败|没通关|没过|输了|失败了).{0,18}(?:因为|是|由于)|"
    r"(?:刚才|上一局|这局|这一关|上次).{0,26}(?:没打破|没对准|没躲开|太早|太晚|切线太|移动不准)"
)
EXECUTION_PREFIX = re.compile(
    r"^(?:请|麻烦|帮我|给我|你|现在|先|直接|再|去)*(?:把|玩|打|刷|挑战|继续|开始|运行|执行|领取|打开|关闭)"
)
REVIEW_INSTRUCTION = (
    "你负责复盘九霄小助手 AI 工作台的一次已结束的失败任务。结合结构化结算和用户补充的原因，"
    "说明可以证实的结果、仍待确认的原因，并给出一条下一次可执行的短策略。"
    "字段缺失时请说明信息不足，不要编造游戏状态。延续同一任务的当前目标和用户设置，"
    "等待已在途或待核对的派遣确认，不要建议重复提交、跳过校验或扩展操作范围。"
    "如果有可选的战斗优先目标和对位方式，请按失败原因决定。"
)
CLEAN_LOG = re.compile(
    r"(?mi)^\s*(?:Traceback\b|File [\"']|stacktrace\b|开始本地诊断|诊断结果\s*[:：]|[A-Z]:[\\/])"
)


@dataclass(frozen=True)
class ReviewPlan:
    approach: str
    next_step: str
    priority: str = "balanced"
    alignment: str = "normal"

    @property
    def guidance(self) -> str:
        return f"{APPROACHES[self.approach]}。{self.next_step}"

    def describe(self) -> str:
        return f"{self.guidance}。{PRIORITIES[self.priority]}，{ALIGNMENTS[self.alignment]}。"


@dataclass(frozen=True)
class Failure:
    id: int
    key: str
    label: str
    status: str
    facts: dict


def review_requested(goal: str) -> bool:
    first = re.split(r"[，。！？,.!?；;\r\n]+", goal.strip(), maxsplit=1)[0]
    first = re.sub(r"\s+", "", first)
    first = re.sub(r"^(?:请|帮我)?用DeepSeek(?:模型)?", "", first, flags=re.IGNORECASE)
    if re.match(r"^(?:请|麻烦)?(?:先别|不要|不用|不想|先不要|先不用)", first):
        return False
    if REVIEW_PREFIX.match(first):
        return True
    action = first.removeprefix(DEMON_CHRONICLE_TITLE).removeprefix("活动")
    if EXECUTION_PREFIX.match(action):
        return False
    return FAILURE_FEEDBACK.search(goal) is not None


def conversation_id(request: dict) -> str:
    value = request.get("conversation")
    return value if isinstance(value, str) and len(value) <= 128 else ""


def task_key(goal: str, preset: dict | None, onboarding: bool) -> tuple[str, str]:
    if preset:
        return preset["id"], preset["label"]
    if onboarding:
        return "onboarding", "宗门引导"
    text = re.sub(r"[\s，。！？、,.!?；;]+", "", goal)
    text = re.sub(r"^(?:请|麻烦|帮我|替我|给我|现在)+", "", text)
    return "goal_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24], clean_text(goal, 160) or "游戏操作"


def review_subject(goal: str, catalog: list[dict]) -> str | None:
    for preset in catalog:
        label = re.split(r"[:：]", preset["label"], maxsplit=1)[0].removesuffix("自动挑战")
        if label and label in goal:
            return preset["id"]
    return None


def clean_text(text: str, limit: int) -> str:
    text = re.sub(r"\x60{3}[\s\S]*?(?:\x60{3}|$)", "", text)
    text = CLEAN_LOG.split(text, maxsplit=1)[0]
    return text.strip()[:limit]


def safe_facts(facts: dict) -> dict:
    if not isinstance(facts, dict):
        return {}
    values = {key: facts[key] for key in FACTS
              if type(facts.get(key)) is int and 0 <= facts[key] <= 1_000_000}
    if facts.get("outcome") in ("defeat", "victory"):
        values["outcome"] = facts["outcome"]
    return values


class ReviewStore:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self):
        return sqlite3.connect(self.path, timeout=2)

    def record(self, key: str, label: str, conversation: str, status: str, facts: dict) -> Failure:
        facts = safe_facts(facts)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS failures (id INTEGER PRIMARY KEY, "
                " task TEXT NOT NULL, label TEXT NOT NULL, conversation TEXT NOT NULL,"
                " status TEXT NOT NULL, facts TEXT NOT NULL)"
            )
            cursor = db.execute(
                "INSERT INTO failures (task,label,conversation,status,facts) VALUES (?,?,?,?,?)",
                (key, label, conversation, status, json.dumps(facts)),
            )
            return Failure(cursor.lastrowid, key, label, status, facts)

    def latest(self, key: str | None = None, conversation: str = "") -> Failure | None:
        if not self.path.is_file():
            return None
        where = "WHERE task = ?" if key else "WHERE conversation = ?" if conversation else ""
        args = (key or conversation,) if where else ()
        try:
            with closing(self._connect()) as db:
                row = db.execute(
                    f"SELECT id,task,label,status,facts FROM failures {where} ORDER BY id DESC LIMIT 1", args
                ).fetchone()
            if row:
                return Failure(*row[:4], safe_facts(json.loads(row[4])))
        except (sqlite3.Error, ValueError, TypeError):
            return None
        return None

    def plan(self, key: str) -> ReviewPlan | None:
        if not self.path.is_file():
            return None
        try:
            with closing(self._connect()) as db:
                row = db.execute("SELECT plan FROM reviews WHERE task = ?", (key,)).fetchone()
            return decode_plan(json.loads(row[0])) if row else None
        except (sqlite3.Error, ValueError, TypeError, InvalidModelAction):
            return None

    def save(self, failure: Failure, plan: ReviewPlan) -> bool:
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS reviews ("
                "task TEXT PRIMARY KEY, failure_id INTEGER NOT NULL, plan TEXT NOT NULL)"
            )
            cursor = db.execute(
                "INSERT INTO reviews (task,failure_id,plan) VALUES (?,?,?) "
                "ON CONFLICT(task) DO UPDATE SET failure_id=excluded.failure_id, plan=excluded.plan "
                "WHERE excluded.failure_id >= reviews.failure_id",
                (failure.key, failure.id, json.dumps(asdict(plan), ensure_ascii=False)),
            )
            return cursor.rowcount > 0


def decode_plan(values: dict) -> ReviewPlan:
    if not isinstance(values, dict):
        raise InvalidModelAction("复盘结果缺少可保存的策略。")
    approach = values.get("approach")
    priority = values.get("priority", "balanced")
    alignment = values.get("alignment", "normal")
    step = values.get("next_step")
    if (approach not in APPROACHES or priority not in PRIORITIES or alignment not in ALIGNMENTS
            or not isinstance(step, str) or not clean_text(step, 500)):
        raise InvalidModelAction("复盘结果包含不可用的策略选项。")
    return ReviewPlan(approach, clean_text(step, 500), priority, alignment)


def revise(client, store: ReviewStore, failure: Failure, feedback: str, check_stop) -> str:
    options = {"approach": tuple(APPROACHES)}
    labels = {"执行方式": APPROACHES}
    if failure.key == DEMON_CHRONICLE_PRESET:
        options.update(priority=tuple(PRIORITIES), alignment=tuple(ALIGNMENTS))
        labels.update(攻击优先级=PRIORITIES, 对位方式=ALIGNMENTS)
    previous = store.plan(failure.key)
    context = {
        "任务": failure.label,
        "任务状态": failure.status,
        "已核对的结算": failure.facts,
        "用户补充": clean_text(feedback, 1500),
        "已保存策略": asdict(previous) if previous else None,
        "选项含义": labels,
    }
    response = client.review(REVIEW_INSTRUCTION, json.dumps(context, ensure_ascii=False), options)
    plan = decode_plan(response)
    summary = response.get("summary")
    if not isinstance(summary, str) or not clean_text(summary, 700):
        raise InvalidModelAction("模型没有返回复盘说明。")
    check_stop()
    if not store.save(failure, plan):
        raise AutomationBlocked("这项任务已有更新的复盘策略，请按最近一次失败继续复盘。")
    guidance = plan.describe() if failure.key == DEMON_CHRONICLE_PRESET else plan.guidance
    return f"{clean_text(summary, 700)}\n\n已保存下一次打法 · {guidance}"
