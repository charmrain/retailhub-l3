"""The one way Retail Hub calls AI (system design 7.1).

complete_json() sends chat messages to the configured provider, validates the
JSON answer against a pydantic schema, retries failures, and logs every attempt
in AICallLog. Providers: "openai" (any OpenAI-compatible API: Azure OpenAI,
Qwen, DeepSeek, ...) or "stub" (offline, see stub.py).
"""

import base64
import hashlib
import json
import time
from dataclasses import dataclass

import httpx
from django.conf import settings
from pydantic import BaseModel, ValidationError

from apps.ai import stub
from apps.ai.models import AICallLog


class AIError(Exception):
    """The AI call failed for good; the caller decides what that means for its record."""


class _Retryable(Exception):
    pass


class _Rejected(Exception):
    pass


@dataclass
class AIResult:
    data: BaseModel
    model: str
    call_log_id: int


def complete_json(purpose, messages, schema, *, prompt_version="", object_ref="", transport=None, run_id=None):
    provider = settings.AI_PROVIDER
    if provider not in ("openai", "stub"):
        raise AIError(f"AI_PROVIDER 未配置或不支持：{provider!r}（可用 openai、stub）")
    if provider == "openai" and not settings.AI_BASE_URL:
        raise AIError("AI_BASE_URL 未配置")
    model = "stub" if provider == "stub" else settings.AI_MODEL
    attempts = 1 + settings.AI_RETRIES
    problem = ""

    for attempt in range(1, attempts + 1):
        log = AICallLog(
            purpose=purpose, model=model, prompt_version=prompt_version, object_ref=object_ref,
            attempt=attempt, request=loggable(messages), run_id=run_id,
        )
        started = time.monotonic()
        try:
            if provider == "stub":
                log.response = json.dumps(stub.respond(purpose, messages), ensure_ascii=False)
            else:
                log.response, log.tokens_in, log.tokens_out = _openai_chat(model, messages, transport)
            data = schema.model_validate_json(log.response)
        except _Rejected as exc:
            _finish(log, started, AICallLog.Status.ERROR, str(exc))
            raise AIError(f"AI 服务拒绝了请求：{exc}") from None
        except _Retryable as exc:
            problem = str(exc)
            _finish(log, started, AICallLog.Status.ERROR, problem)
        except ValidationError as exc:
            problem = f"返回内容不符合要求：{exc.errors()[0]['msg']}"
            _finish(log, started, AICallLog.Status.INVALID, str(exc))
        else:
            _finish(log, started, AICallLog.Status.SUCCESS)
            return AIResult(data=data, model=model, call_log_id=log.pk)
        if attempt < attempts:
            time.sleep(settings.AI_RETRY_BACKOFF_SECONDS * attempt)

    raise AIError(f"AI 调用失败（共尝试 {attempts} 次）：{problem}")


def loggable(messages):
    """The messages as the call log keeps them: a picture is only named by its size and SHA-256,
    never kept itself (system design 7.1)."""
    kept = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            content = [_picture_note(part) if part.get("type") == "image_url" else part for part in content]
        kept.append({**message, "content": content})
    return kept


def _picture_note(part):
    url = part["image_url"]["url"]
    data = base64.b64decode(url.split(",", 1)[1]) if url.startswith("data:") else url.encode()
    return {"type": "image_url", "image_url": {"url": f"图片 {len(data)} 字节 sha256:{hashlib.sha256(data).hexdigest()}"}}


def _finish(log, started, status, error=""):
    log.status = status
    log.error = error
    log.latency_ms = int((time.monotonic() - started) * 1000)
    log.save()


def _openai_chat(model, messages, transport):
    body = {"model": model, "messages": messages, "temperature": 0}
    if settings.AI_JSON_MODE:
        body["response_format"] = {"type": "json_object"}
    url = settings.AI_BASE_URL.rstrip("/") + "/chat/completions"
    try:
        with httpx.Client(transport=transport, timeout=settings.AI_TIMEOUT_SECONDS) as http:
            response = http.post(url, json=body, headers={"Authorization": f"Bearer {settings.AI_API_KEY}"})
    except httpx.TransportError as exc:
        raise _Retryable(f"连接失败：{exc!r}") from None
    if response.status_code >= 500 or response.status_code == 429:
        raise _Retryable(f"HTTP {response.status_code}")
    if response.status_code >= 400:
        raise _Rejected(f"HTTP {response.status_code} {response.text[:200]}")
    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise _Retryable(f"返回结构无法识别：{response.text[:200]}") from None
    usage = data.get("usage") or {}
    return content, usage.get("prompt_tokens"), usage.get("completion_tokens")
