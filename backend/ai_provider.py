"""Which OpenAI chat model HireSense uses, and how to build a request for it.

Every AI feature reads its model from here so a model retirement is a one-line
change. OpenAI shuts gpt-4o-mini down on 2027-01-14 and names gpt-6-luna as its
replacement, so that is the default.

gpt-6-luna (like the gpt-5 and o-series models) is a reasoning model: it takes
``max_completion_tokens`` and ``reasoning_effort`` and rejects a custom
``temperature``. Older chat models (gpt-4o, gpt-4.1, gpt-3.5) take ``max_tokens``
and ``temperature``. ``chat_params`` returns the right set for the configured
model, so setting ``OPENAI_MODEL=gpt-4o-mini`` still works as a rollback until
that model is shut down.
"""

from __future__ import annotations

import os
import re
from typing import Any, Optional

DEFAULT_CHAT_MODEL = "gpt-6-luna"
DEFAULT_REASONING_EFFORT = "none"
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# Extra completion tokens allowed for hidden reasoning when effort is not "none",
# so the visible answer keeps the budget the caller asked for.
REASONING_TOKEN_HEADROOM = 4_000

_LEGACY_MODEL = re.compile(r"^(ft:)?(gpt-4|gpt-3\.5|chatgpt-4o)", re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _clean(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return _CONTROL_CHARS.sub("", value).strip()[:100]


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
