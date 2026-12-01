from __future__ import annotations

from collections.abc import Collection
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from .presets import is_demon_chronicle_goal


CHAT_INSTRUCTION = (
    "你是九霄小助手 AI 工作台里的对话助手。阅读当前消息和同一任务的近期问答，直接回答用户。"
    "用用户的语言，信息不足时说明，并延续追问中的上下文。"
    "当前回合只提供文字回复。可以说明做法，但不要声称已操作客户端、读到实时画面或完成任务。"
    "对于诛妖行纪，建议先对准增员球打破它来增加弟子，再对准增益门打高数值并穿过，"
    "避开减益门和贴近的障碍，调整横移后清理小怪。具体目标和车道取决于当关画面。"
)
QUESTION = re.compile(
    r"怎么|怎样|如何|为什么|什么时候|在哪里|在哪|请问|是什么|什么是|什么意思|第几关|"
    r"(?:能玩|能打|完成|通关|打完)了?吗"
)
TOPIC = re.compile(r"(?:攻略|打法|规则|奖励|用途|进度|策略|建议|介绍)$")
DISCUSSION = re.compile(
    r"^(?:请|麻烦)?(?:帮我|替我|给我|我|你)?(?:暂时)?"
    r"(?:先别|别|不要|不想|不需要|不用|暂停|停止|中止|终止|取消|退出|释放|"
    r"介绍|解释|分析|复盘|讲|告诉|说说|问|继续说|继续讲)"
)
COMMAND = re.compile(
    r"^(?:(?:请|麻烦|能不能|能|可以|你|我想让你|我想|现在|立刻|先|顺便|再|去|过来|"
    r"帮我|帮忙|给我|替我|用AI|用DeepSeek|你好|嗨))*"
    r"(?:把|自动|执行|运行|启动|开始|继续|接着|完成|做|玩|打|刷|挑战|通关|打开|关闭|进入|"
    r"出征|加入|回到|前往|清理|清完|清掉|领取|收取|派遣|采集|治疗|加速|建造|切换|扫荡|撤回|查看|检查).+",
    re.IGNORECASE,
)
CASUAL = re.compile(r"^(?:你好[呀啊]?(?:助手)?|您好|嗨|哈喽|hello|hi|在吗|谢谢[你啦]?|多谢|那.+呢)$", re.IGNORECASE)
CUSTOM_OPTIONS = re.compile(r"(?:\d+|[零一二两三四五六七八九十百]+)\s*(?:次|轮|关|分钟|小时|队|级)")
ROUTE_INSTRUCTION = (
    "判断用户这条消息要助手直接完成游戏操作，还是要一段文字答复。"
    "祈使、委托和口语化任务，例如请你去打、把活动刷一下、关掉弹窗、回城或帮我看看当前游戏画面，"
    "均是需要调用游戏的请求。询问做法、规则或建议、闲聊和明确表示先别执行，选文字回复。"
    "如果委托刚好对应一个已安装任务，而且无需自定义次数、时间或多个步骤，选择这个任务的标识。"
    "需要理解游戏现场、自定义参数、连续执行多个动作或找不到完全对应的任务，选 execute。"
    "本轮只决定去哪里处理消息，不能虚构执行结果。"
)
MAX_TURNS = 6
MAX_CONTEXT = 4900


def compact(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?：；:;「」『』]+", "", text)


def request_intent(goal: str, task_names: Collection[str], known_task: bool = False) -> str:
    text = compact(goal)
    if not text or is_demon_chronicle_goal(goal):
        return "execute"
    if DISCUSSION.match(text):
        return "reply"
    if QUESTION.search(text):
        clauses = (compact(clause) for clause in re.split(r"[，。！？、,.!?；;]+", goal))
        if any(COMMAND.match(clause) and not QUESTION.search(clause) for clause in clauses):
            return "infer"
        return "reply"
    if known_task or text in task_names or COMMAND.match(text):
        return "execute"
    if CASUAL.fullmatch(text) or TOPIC.search(text):
        return "reply"
    return "infer"


def choose_route(client, goal: str, catalog: list[dict], preferred: dict | None) -> str:
    available = [item for item in catalog if item is not preferred]
    if preferred is not None:
        available.insert(0, preferred)
    tasks = {} if CUSTOM_OPTIONS.search(goal) else {item["id"]: item["label"] for item in available[:12]}
    choices = ["execute", *tasks, "reply"]
    context = {"用户消息": goal, "可调用任务": tasks, "当前选中任务": preferred["label"] if preferred else None}
    return client.choose(None, ROUTE_INSTRUCTION, json.dumps(context, ensure_ascii=False), choices)


def _recent(path: Path, scope: str) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path, timeout=1)) as db:
            rows = db.execute(
                "SELECT question, answer FROM turns WHERE scope = ? ORDER BY id DESC LIMIT ?",
                (scope, MAX_TURNS),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return []
    return rows


def _remember(path: Path, scope: str, goal: str, reply: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=1)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS turns ("
                "id INTEGER PRIMARY KEY, scope TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL)"
            )
            db.execute("INSERT INTO turns (scope, question, answer) VALUES (?, ?, ?)", (scope, goal, reply))
            db.execute(
                "DELETE FROM turns WHERE scope = ? AND id NOT IN "
                "(SELECT id FROM turns WHERE scope = ? ORDER BY id DESC LIMIT ?)",
                (scope, scope, MAX_TURNS),
            )
    except (OSError, sqlite3.Error):
        # A conversation can still be answered if local history is unavailable.
        pass


def respond(client, goal: str, preset: dict | None, path: Path) -> str:
    scope = preset["id"] if preset else "workbench"
    context = {"当前消息": goal, "近期问答": []}
    if preset:
        context["当前选中任务"] = preset["label"]
    for question, answer in _recent(path, scope):
        turn = {"用户": question, "助手": answer}
        context["近期问答"].insert(0, turn)
        if len(json.dumps(context, ensure_ascii=False)) > MAX_CONTEXT:
            context["近期问答"].pop(0)
            break
    reply = client.reply(CHAT_INSTRUCTION, json.dumps(context, ensure_ascii=False))
    _remember(path, scope, goal, reply)
    return reply
