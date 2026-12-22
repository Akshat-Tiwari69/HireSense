"""The one place HireSense talks to its AI provider (OpenAI).

``ask_json`` sends one request and returns the parsed JSON object. It picks the
model for the task, applies the timeout and retries, makes the reply follow a
JSON schema, and records tokens, time and estimated cost. It raises
``AIUnavailable`` when AI is switched off, has no key or has used the month's
budget, and ``ValueError`` when the reply is unusable. Every feature falls back
to its own rules or the question bank on any of these, and still checks the
values it gets: a schema fixes the shape, not the truth.

OpenAI shuts gpt-4o-mini down on 2027-01-14 and names gpt-6-luna as its
replacement, so that is the default. gpt-6-luna (like the gpt-5 and o-series
models) is a reasoning model: it takes ``max_completion_tokens`` and
``reasoning_effort`` and rejects a custom ``temperature``. Older chat models
take ``max_tokens`` and ``temperature``. ``chat_params`` returns the right set,
so changing the model is a setting. scripts/ai_eval.py checks a new model.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple, Optional

from db_config import db_connection

logger = logging.getLogger(__name__)

DEFAULT_CHAT_MODEL = "gpt-6-luna"
DEFAULT_REASONING_EFFORT = "none"
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# Extra completion tokens allowed for hidden reasoning when effort is not "none",
# so the visible answer keeps the budget the caller asked for.
REASONING_TOKEN_HEADROOM = 4_000
MAX_REPLY_CHARS = 100_000


class Task(NamedTuple):
    model_env: str
    timeout_seconds: float


# What each request is for: its own model setting and default timeout.
TASKS = {
    "resume_facts": Task("OPENAI_RESUME_MODEL", 20),
    "resume_analysis": Task("OPENAI_RESUME_MODEL", 20),
    "resume_score": Task("OPENAI_RESUME_MODEL", 20),
    "job_matching": Task("OPENAI_MATCHING_MODEL", 30),
    # A coding problem with its solutions is a long reply.
    "assessment_questions": Task("OPENAI_QUESTIONS_MODEL", 45),
    "question_bank": Task("OPENAI_QUESTIONS_MODEL", 45),
    "writing_help": Task("OPENAI_WRITING_MODEL", 30),
}

# US dollars per million tokens: input, cached input, output (checked 2026-12-22).
PRICES = {
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.01"), Decimal("0.50")),
    "gpt-4o-mini": (Decimal("0.15"), Decimal("0.075"), Decimal("0.60")),
}

_LEGACY_MODEL = re.compile(r"^(ft:)?(gpt-4|gpt-3\.5|chatgpt-4o)", re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class AIUnavailable(RuntimeError):
    """AI is switched off, not configured or out of budget. The text is safe to show staff."""


# --- JSON schemas -----------------------------------------------------------
# Strict structured outputs need every property to be required, so a value that
# may be missing is nullable instead.

STRING = {"type": "string"}
INTEGER = {"type": "integer"}
NUMBER = {"type": "number"}
BOOLEAN = {"type": "boolean"}


def object_of(**properties) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def list_of(item) -> dict[str, Any]:
    return {"type": "array", "items": item}


def one_of(*values) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def nullable(schema) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


# --- Settings ---------------------------------------------------------------


def _clean(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return _CONTROL_CHARS.sub("", value).strip()[:100]


def _setting(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return min(max(value, minimum), maximum) if math.isfinite(value) else default


def chat_model(override_env: Optional[str] = None) -> str:
    """The model to use: ``override_env`` if set, else OPENAI_MODEL, else the default."""
    if override_env:
        specific = _clean(os.environ.get(override_env))
        if specific:
            return specific
    return _clean(os.environ.get("OPENAI_MODEL")) or DEFAULT_CHAT_MODEL


def is_reasoning_model(model: str) -> bool:
    """True unless the model is one of the older non-reasoning chat models."""
    return not _LEGACY_MODEL.match(model or "")


def reasoning_effort() -> str:
    effort = _clean(os.environ.get("OPENAI_REASONING_EFFORT")).lower()
    return effort if effort in REASONING_EFFORTS else DEFAULT_REASONING_EFFORT


def chat_params(
    model: str,
    *,
    max_tokens: int,
    temperature: Optional[float] = None,
    seed: Optional[int] = None,
) -> dict[str, Any]:
    """Keyword arguments for ``client.chat.completions.create`` besides messages."""
    params: dict[str, Any] = {"model": model}
    if is_reasoning_model(model):
        effort = reasoning_effort()
        budget = max_tokens if effort == "none" else max_tokens + REASONING_TOKEN_HEADROOM
        params["max_completion_tokens"] = budget
        params["reasoning_effort"] = effort
        return params

    params["max_tokens"] = max_tokens
    if temperature is not None:
        params["temperature"] = temperature
    if seed is not None:
        params["seed"] = seed
    return params


def _api_key() -> str:
    return (os.environ.get("OPENAI_API_KEY") or "").strip()


def switched_off() -> bool:
    return _clean(os.environ.get("AI_ENABLED")).lower() in {"0", "false", "no", "off"}


def available() -> bool:
    """Whether AI is switched on and has a key. The budget is checked per request."""
    return bool(_api_key()) and not switched_off()


# --- Cost -------------------------------------------------------------------


def _decimal(value: object) -> Optional[Decimal]:
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def monthly_budget() -> Optional[Decimal]:
    """AI_MONTHLY_BUDGET_USD, or None for no limit."""
    raw = _clean(os.environ.get("AI_MONTHLY_BUDGET_USD"))
    if not raw:
        return None
    budget = _decimal(raw)
    if budget is None:
        # A mistyped limit must not mean "no limit".
        logger.error("AI_MONTHLY_BUDGET_USD is not a number; AI stays off until it is")
        return Decimal(0)
    return budget


def prices(model: str) -> Optional[tuple[Decimal, ...]]:
    """OPENAI_PRICES ("input,cached input,output" per million tokens), else the known price."""
    raw = _clean(os.environ.get("OPENAI_PRICES"))
    if raw:
        values = tuple(_decimal(part) for part in raw.split(","))
        if len(values) == 3 and None not in values:
            return values
        logger.error("OPENAI_PRICES must be three numbers: input,cached input,output")
    return PRICES.get(model)


def estimated_cost(model: str, input_tokens: int, cached_tokens: int, output_tokens: int):
    """US dollars, or None when the model's price is not known."""
    price = prices(model)
    if price is None:
        return None
    fresh, cached, output = price
    cached_tokens = min(cached_tokens, input_tokens)
    return (
        (input_tokens - cached_tokens) * fresh + cached_tokens * cached + output_tokens * output
    ) / 1_000_000


def spent_this_month() -> Decimal:
    """Estimated cost of this calendar month's requests (UTC)."""
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM ai_usage "
            "WHERE created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"
        )
        return cursor.fetchone()[0]


def _require_budget(model: str) -> None:
    """Stop before a request once the month's budget is used.

    Requests that run at the same moment each see the spending before the
    others, so the total can pass the limit by those few requests.
    """
    budget = monthly_budget()
    if budget is None:
        return
    if prices(model) is None:
        logger.error("No price is known for %s, so the AI budget cannot be kept; set OPENAI_PRICES", model)
        raise AIUnavailable("AI is paused because the price of its model is not set.")
    if spent_this_month() >= budget:
        logger.error("The AI budget for this month (%s USD) is used; using the local fallbacks", budget)
        raise AIUnavailable("AI is paused because this month's budget is used.")


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _record(task: str, model: str, outcome: str, started: float, usage: Any = None) -> None:
    """Log one request and store it for the budget. Never holds personal data."""
    latency_ms = round((time.monotonic() - started) * 1000)
    input_tokens = _count(getattr(usage, "prompt_tokens", 0))
    output_tokens = _count(getattr(usage, "completion_tokens", 0))
    cached_tokens = _count(
        getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0)
    )
    cost = estimated_cost(model, input_tokens, cached_tokens, output_tokens)
    logger.info(
        "[AI] task=%s model=%s outcome=%s input_tokens=%s cached_tokens=%s output_tokens=%s "
        "latency_ms=%s cost_usd=%s",
        task, model, outcome, input_tokens, cached_tokens, output_tokens, latency_ms,
        "unknown" if cost is None else f"{cost:.6f}",
    )
    try:
        with db_connection() as conn:
            conn.cursor().execute(
                "INSERT INTO ai_usage (task, model, outcome, input_tokens, cached_tokens, "
                "output_tokens, latency_ms, cost_usd) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (task, model, outcome, input_tokens, cached_tokens, output_tokens, latency_ms, cost),
            )
            conn.commit()
    except Exception as error:
        logger.warning("[AI] The request could not be recorded (%s)", type(error).__name__)


# --- Requests ---------------------------------------------------------------

_client_instance = None
_client_key: Optional[str] = None
_client_lock = threading.Lock()


def _client():
    """The shared SDK client, built again when the key changes."""
    global _client_instance, _client_key
    key = _api_key()
    with _client_lock:
        if _client_instance is None or key != _client_key:
            from openai import OpenAI

            _client_instance = OpenAI(api_key=key)
            _client_key = key
        return _client_instance


def _parsed_reply(response: Any) -> dict[str, Any]:
    choices = getattr(response, "choices", None)
    if not choices:
        raise ValueError("the AI provider returned no reply")
    choice = choices[0]
    if getattr(choice, "finish_reason", None) == "length":
        raise ValueError("the AI provider's reply was cut off")
    content = choice.message.content
    # A refusal has no content.
    if not isinstance(content, str) or not content.strip():
        raise ValueError("the AI provider returned no content")
    if len(content) > MAX_REPLY_CHARS:
        raise ValueError("the AI provider's reply is too long")
    reply = json.loads(content)
    if not isinstance(reply, dict):
        raise ValueError("the AI provider's reply is not a JSON object")
    return reply


def ask_json(
    task: str,
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    max_tokens: int,
    temperature: Optional[float] = None,
    seed: Optional[int] = None,
) -> dict[str, Any]:
    """Send one request and return its JSON object, shaped by ``schema``.

    ``task`` names an entry of TASKS. The SDK retries a failed connection, a
    timeout, a rate limit and a server error, waiting longer each time.
    """
    if switched_off():
        raise AIUnavailable("AI is switched off.")
    if not _api_key():
        raise AIUnavailable("AI is not configured.")
    settings = TASKS[task]
    model = chat_model(settings.model_env)
    _require_budget(model)
    client = _client().with_options(
        timeout=_setting("OPENAI_TIMEOUT_SECONDS", settings.timeout_seconds, 1, 120),
        max_retries=int(_setting("OPENAI_MAX_RETRIES", 1, 0, 5)),
    )
    started = time.monotonic()
    try:
        response = client.chat.completions.create(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": task, "strict": True, "schema": schema},
            },
            **chat_params(model, max_tokens=max_tokens, temperature=temperature, seed=seed),
        )
    except Exception:
        _record(task, model, "failed", started)
        raise
    usage = getattr(response, "usage", None)
    try:
        reply = _parsed_reply(response)
    except ValueError:
        _record(task, model, "unusable", started, usage)
        raise
    _record(task, model, "ok", started, usage)
    return reply
