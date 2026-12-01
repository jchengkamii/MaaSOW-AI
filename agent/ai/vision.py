"""Vision requests and a persistent, cross-process budget for the radar trial."""
from __future__ import annotations

import base64
from contextlib import closing, contextmanager
import io
import json
from pathlib import Path
import secrets
import sqlite3
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image

OFFICIAL_URL = "https://api.openai.com/v1"
DEEPSEEK_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
QWEN_URLS = ("https://dashscope.aliyuncs.com/compatible-mode/v1",
             "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")
CLAUDE_URL = "https://api.anthropic.com/v1"

# Nanodollars per token. Use undiscounted rates, the higher Qwen region and
# DeepSeek peak prices. For Sol cover its 12h cache-write input rate.
RATES = {
    "gpt-6.2-sol": (5000, 10000),
    "gpt-5.4-mini": (750, 4500),
    "gpt-5.4-mini-2026-03-17": (750, 4500),
    DEEPSEEK_MODEL: (300, 1200),
    "gemini-3.6-flash": (1500, 9000),
    "qwen3.8-flash": (150, 470),
    "claude-sonnet-4-6": (3000, 15000),
}
PROVIDER_BY_URL = {
    OFFICIAL_URL: "openai",
    DEEPSEEK_URL: "deepseek",
    DEEPSEEK_URL + "/v1": "deepseek",
    GEMINI_URL: "gemini",
    QWEN_URLS[0]: "qwen",
    QWEN_URLS[1]: "qwen",
    CLAUDE_URL: "claude",
}
MODELS = {
    "openai": ("gpt-6.2-sol", "gpt-5.4-mini", "gpt-5.4-mini-2026-03-17"),
    "deepseek": (DEEPSEEK_MODEL,),
    "gemini": ("gemini-3.6-flash",),
    "qwen": ("qwen3.8-flash",),
    "claude": ("claude-sonnet-4-6",),
}
RESPONSE_MODEL_ALIASES = {
    "gpt-5.4-mini": "gpt-5.4-mini-2026-03-17",
    "gemini-3.6-flash": "models/gemini-3.6-flash",
}
MAX_OUTPUT_TOKENS = 800
MAX_INPUT_TOKENS = 10000
PARAMETERS = {
    "openai": {"service_tier": "default", "reasoning_effort": "low",
               "max_completion_tokens": MAX_OUTPUT_TOKENS, "store": False},
    "deepseek": {"thinking": {"type": "disabled"}, "max_tokens": MAX_OUTPUT_TOKENS},
    "gemini": {"reasoning_effort": "minimal", "max_tokens": MAX_OUTPUT_TOKENS},
    "qwen": {"enable_thinking": False, "max_tokens": MAX_OUTPUT_TOKENS},
    "claude": {"max_tokens": MAX_OUTPUT_TOKENS},
}
MAX_REQUESTS = 8
AGENT_REQUESTS = 24
USD = 1_000_000_000
TOTAL_LIMIT = 15 * USD
MAX_RESPONSE_BYTES = 256 * 1024
# 720x1360 yields at most 989 image patches. The rest leaves room for prompt,
# schema and framing. Reserve more than Standard to cover price-tier variance.
REQUEST_RESERVE = MAX_INPUT_TOKENS * 10_000 + MAX_OUTPUT_TOKENS * 60_000


def _reservation(model: str) -> int:
    if model in MODELS["openai"]:
        return REQUEST_RESERVE
    input_rate, output_rate = RATES[model]
    return MAX_INPUT_TOKENS * input_rate + MAX_OUTPUT_TOKENS * output_rate


class AutomationBlocked(RuntimeError):
    """Cannot continue without guessing or exceeding a supported limit."""


class InvalidModelAction(AutomationBlocked):
    """The provider replied, but the reply did not match the action schema."""


class BudgetLedger:
    def __init__(self, path: Path, budget_usd: object = 1, *, autonomous: bool = False, max_requests: int | None = None):
        try:
            if type(budget_usd) not in (int, float, str):
                raise ValueError
            value = Decimal(str(budget_usd))
            if not value.is_finite() or not Decimal("0.01") <= value <= 15:
                raise ValueError
        except (InvalidOperation, ValueError):
            raise AutomationBlocked("单次预算必须在 0.01–15 美元之间") from None
        self.limit = int(value * USD)
        self.request_limit = max_requests if max_requests is not None else (AGENT_REQUESTS if autonomous else MAX_REQUESTS)
        self.path = path
        self.session = secrets.token_hex(16)
        self.requests = 0
        self.committed = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests (id INTEGER PRIMARY KEY, "
                "session TEXT NOT NULL, model TEXT NOT NULL, cost INTEGER NOT NULL, "
                "settled INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            with db:
                yield db

    def reserve(self, model: str) -> int:
        reservation = _reservation(model)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            total, current, count = db.execute(
                "SELECT COALESCE(SUM(cost),0), "
                "COALESCE(SUM(CASE WHEN session=? THEN cost ELSE 0 END),0), "
                "COALESCE(SUM(CASE WHEN session=? THEN 1 ELSE 0 END),0) FROM requests",
                (self.session, self.session),
            ).fetchone()
            if count >= self.request_limit:
                raise AutomationBlocked("已达到本次运行的大模型请求次数上限")
            if current + reservation > self.limit or total + reservation > TOTAL_LIMIT:
                raise AutomationBlocked("AI 任务计费预算不足，已停止在发出请求前")
            row_id = db.execute(
                "INSERT INTO requests(session,model,cost) VALUES(?,?,?)",
                (self.session, model, reservation),
            ).lastrowid
        self.requests += 1
        self.committed += reservation
        return row_id

    def settle(self, row_id: int, model: str, usage: object) -> bool:
        if not isinstance(usage, dict):
            return False
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if (type(prompt) is not int or not 0 <= prompt <= MAX_INPUT_TOKENS
                or type(completion) is not int or not 0 <= completion <= MAX_OUTPUT_TOKENS):
            return False
        if model in MODELS["gemini"]:
            # Gemini's compatibility response may count thinking in total but
            # not in the visible completion token count.
            total = usage.get("total_tokens")
            if type(total) is not int or not prompt + completion <= total <= prompt + MAX_OUTPUT_TOKENS:
                return False
            completion = total - prompt
        input_rate, output_rate = RATES[model]
        cost = prompt * input_rate + completion * output_rate
        with self.connect() as db:
            changed = db.execute(
                "UPDATE requests SET cost=?, settled=1 WHERE id=? AND session=? AND settled=0",
                (cost, row_id, self.session),
            ).rowcount
        if changed:
            self.committed -= _reservation(model) - cost
        return bool(changed)

    def metrics(self) -> dict:
        return {"api_requests": self.requests, "spent_usd": self.committed / USD}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_request(url: str, key: str, payload: bytes) -> dict:
    request = Request(url, data=payload, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
    }, method="POST")
    try:
        with build_opener(_NoRedirect()).open(request, timeout=18) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        raise AutomationBlocked(f"模型 API 返回 HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError):
        raise AutomationBlocked("模型 API 连接失败或超时") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise AutomationBlocked("模型 API 返回内容超过限制")
    try:
        return json.loads(raw)
    except (UnicodeError, ValueError):
        raise AutomationBlocked("模型 API 未返回有效 JSON") from None


class VisionClient:
    def __init__(self, base_url, model, api_key, ledger, check_stop, *, transport=_http_request):
        base = base_url.rstrip("/") if isinstance(base_url, str) else ""
        provider = PROVIDER_BY_URL.get(base)
        if (provider is None or not isinstance(model, str)
                or model not in MODELS[provider]):
            raise AutomationBlocked("请使用设置中列出的官方 API 地址及对应的可计费模型")
        self.provider = provider
        self.base_url = DEEPSEEK_URL if provider == "deepseek" else base
        if (not isinstance(api_key, str) or not 8 <= len(api_key) <= 2048
                or any(not 33 <= ord(char) <= 126 for char in api_key)):
            raise AutomationBlocked("请在模型设置中填写有效的 API Key")
        self.model = model
        self.api_key = api_key
        self.ledger = ledger
        self.check_stop = check_stop
        self.transport = transport

    def choose(self, image: Image.Image | None, instruction: str, context: str, choices: list[str]) -> str:
        if not choices or len(choices) > 14:
            raise AutomationBlocked("模型的当前画面决策范围超过限制")
        result = self._complete(
            image, instruction, context, {"choice": {"type": "string", "enum": choices}},
            {"choice": choices[0]},
        )
        if result["choice"] not in choices:
            raise InvalidModelAction("模型未返回允许的画面动作")
        return result["choice"]

    def reply(self, instruction: str, context: str) -> str:
        result = self._complete(
            None, instruction, context,
            {"reply": {"type": "string"}},
            {"reply": "你好，我可以回答你的问题。"},
        )
        reply = result["reply"].strip()
        if not reply:
            raise InvalidModelAction("模型没有返回可显示的文字回复。")
        return reply

    def review(self, instruction: str, context: str, options: dict[str, tuple[str, ...]]) -> dict[str, str]:
        properties = {name: {"type": "string", "enum": list(choices)} for name, choices in options.items()}
        properties.update(summary={"type": "string"}, next_step={"type": "string"})
        example = {name: choices[0] for name, choices in options.items()}
        example.update(summary="任务在进入下一画面前停下。", next_step="先确认当前入口，再执行下一步。")
        result = self._complete(None, instruction, context, properties, example)
        if any(result.get(name) not in choices for name, choices in options.items()):
            raise InvalidModelAction("复盘结果包含未支持的策略选项。")
        return result

    def decide(self, image: Image.Image, instruction: str, context: str, actions: list[str]) -> dict[str, str]:
        result = self._complete(image, instruction, context, {
            "action": {"type": "string", "enum": actions},
            "target": {"type": "string"},
            "note": {"type": "string"},
        }, {"action": "wait" if "wait" in actions else actions[-1], "target": "", "note": ""})
        if result["action"] not in actions or len(result["target"]) > 60 or len(result["note"]) > 220:
            raise InvalidModelAction("模型返回的自主操作超出允许范围")
        return result

    def _complete(self, image: Image.Image | None, instruction: str, context: str,
                  properties: dict, example: dict) -> dict[str, str]:
        self.check_stop()
        if len(context.encode("utf-8")) > 5200:
            raise AutomationBlocked("模型的当前画面决策范围超过限制")
        user_content = [{"type": "text", "text": context}]
        if image is not None:
            preview = image.convert("RGB")
            preview.thumbnail((720, 1360))
            with io.BytesIO() as output:
                preview.save(output, format="JPEG", quality=78)
                encoded = base64.b64encode(output.getvalue()).decode("ascii")
            image_url = {"url": f"data:image/jpeg;base64,{encoded}"}
            if self.provider in ("openai", "deepseek"):
                image_url["detail"] = "high"
            user_content.append({"type": "image_url", "image_url": image_url})
        if self.provider in ("deepseek", "qwen"):
            instruction += (
                " Return only a JSON object matching these fields: "
                + json.dumps(properties, ensure_ascii=False, separators=(",", ":"))
                + ". Example: " + json.dumps(example, ensure_ascii=False)
            )
            response_format = {"type": "json_object"}
        else:
            response_format = {
                "type": "json_schema", "json_schema": {
                    "name": "radar_choice", "strict": True, "schema": {
                        "type": "object",
                        "properties": properties,
                        "required": list(properties), "additionalProperties": False,
                    },
                },
            }
        payload = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "developer" if self.provider == "openai" else "system", "content": instruction},
                {"role": "user", "content": user_content},
            ],
            "response_format": response_format,
            **PARAMETERS[self.provider],
        }, ensure_ascii=False).encode("utf-8")
        self.check_stop()
        row_id = self.ledger.reserve(self.model)
        response = self.transport(f"{self.base_url}/chat/completions", self.api_key, payload)
        returned_model = response.get("model") if isinstance(response, dict) else None
        expected_model = RESPONSE_MODEL_ALIASES.get(self.model, self.model)
        if (returned_model not in (self.model, expected_model)
                or (self.provider == "openai" and response.get("service_tier") != "default")):
            raise AutomationBlocked("模型服务返回了未确认的模型或计费档，已保留本次费用预占")
        if not self.ledger.settle(row_id, self.model, response.get("usage")):
            raise AutomationBlocked("模型响应缺少可核对的计费用量，已保留本次费用预占并停止")
        self.check_stop()
        try:
            first = response["choices"][0]
            result = json.loads(first["message"]["content"])
            if (first["finish_reason"] == "stop" and type(result) is dict
                    and result.keys() == properties.keys()
                    and all(isinstance(value, str) for value in result.values())):
                return result
        except (ValueError, TypeError, IndexError, KeyError):
            pass
        raise InvalidModelAction("模型未返回允许的画面动作")

    def probe(self) -> None:
        color = secrets.choice(("red", "blue"))
        value = self.choose(
            Image.new("RGB", (64, 64), color),
            "Inspect the image and return its dominant color in the required schema.",
            "The image is a solid color. Choose red or blue based on the image.",
            ["red", "blue"],
        )
        if value != color:
            raise AutomationBlocked("模型返回了结构化结果，但没有正确识别测试图像")

