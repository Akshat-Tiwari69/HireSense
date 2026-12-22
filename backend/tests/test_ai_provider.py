from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import ai_provider
from ai_provider import chat_model, chat_params


def test_default_model_is_gpt_6_luna():
    with patch.dict("os.environ", {}, clear=True):
        assert chat_model() == "gpt-6-luna"
        assert chat_model("OPENAI_RESUME_MODEL") == "gpt-6-luna"


def test_env_overrides_model_and_specific_setting_wins():
    env = {"OPENAI_MODEL": " gpt-4o-mini\n", "OPENAI_RESUME_MODEL": "gpt-6.1-terra"}
    with patch.dict("os.environ", env, clear=True):
        assert chat_model() == "gpt-4o-mini"
        assert chat_model("OPENAI_RESUME_MODEL") == "gpt-6.1-terra"


def test_reasoning_model_params_drop_temperature_and_seed():
    with patch.dict("os.environ", {}, clear=True):
        params = chat_params("gpt-6-luna", max_tokens=800, temperature=0.1, seed=42)
    assert params == {
        "model": "gpt-6-luna",
        "max_completion_tokens": 800,
        "reasoning_effort": "none",
    }


def test_reasoning_effort_setting_adds_headroom_and_rejects_unknown_values():
    with patch.dict("os.environ", {"OPENAI_REASONING_EFFORT": "LOW"}, clear=True):
        params = chat_params("gpt-6-luna", max_tokens=800)
    assert params["reasoning_effort"] == "low"
    assert params["max_completion_tokens"] == 800 + ai_provider.REASONING_TOKEN_HEADROOM

    with patch.dict("os.environ", {"OPENAI_REASONING_EFFORT": "turbo"}, clear=True):
        assert chat_params("gpt-6-luna", max_tokens=10)["reasoning_effort"] == "none"


def test_legacy_models_keep_max_tokens_temperature_and_seed():
    for model in ("gpt-4o-mini", "gpt-4.1", "ft:gpt-4o-mini:acme::x", "gpt-3.5-turbo"):
        params = chat_params(model, max_tokens=1500, temperature=0.7, seed=42)
        assert params == {
            "model": model,
            "max_tokens": 1500,
            "temperature": 0.7,
            "seed": 42,
        }


SCHEMA = ai_provider.object_of(answer=ai_provider.STRING)


def ask(**changes):
    return ai_provider.ask_json("job_matching", "system", "user", SCHEMA, max_tokens=50, **changes)


def test_a_request_carries_the_schema_and_the_tasks_model_and_limits(fake_ai, monkeypatch):
    monkeypatch.setenv("OPENAI_MATCHING_MODEL", "gpt-4o-mini")
    monkeypatch.setenv("OPENAI_MAX_RETRIES", "99")
    monkeypatch.delenv("OPENAI_TIMEOUT_SECONDS", raising=False)
    fake_ai.replies = ['{"answer": "yes"}']

    assert ask(temperature=0.1) == {"answer": "yes"}

    request = fake_ai.requests[0]
    assert (request["model"], request["temperature"]) == ("gpt-4o-mini", 0.1)
    assert request["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "job_matching", "strict": True, "schema": {
            "type": "object", "properties": {"answer": {"type": "string"}},
            "required": ["answer"], "additionalProperties": False,
        }},
    }
    assert fake_ai.options == [{"timeout": 30, "max_retries": 5}]
    assert fake_ai.recorded == [("job_matching", "ok")]


@pytest.mark.parametrize("reply", ["", None, "not json", '["a list"]', '"' + "x" * 100_001 + '"'])
def test_an_unusable_reply_is_a_value_error_and_still_counted(fake_ai, reply):
    fake_ai.replies = [reply]
    with pytest.raises(ValueError):
        ask()
    assert fake_ai.recorded == [("job_matching", "unusable")]


def test_a_reply_that_was_cut_off_is_unusable():
    choice = SimpleNamespace(finish_reason="length", message=SimpleNamespace(content='{"answer": "ye"}'))
    with pytest.raises(ValueError, match="cut off"):
        ai_provider._parsed_reply(SimpleNamespace(choices=[choice]))


def test_a_failed_request_is_recorded_and_raised(fake_ai):
    fake_ai.replies = [TimeoutError("slow")]
    with pytest.raises(TimeoutError):
        ask()
    assert fake_ai.recorded == [("job_matching", "failed")]


@pytest.mark.parametrize(("name", "value"), [
    ("AI_ENABLED", "false"), ("AI_ENABLED", " OFF "), ("OPENAI_API_KEY", ""),
])
def test_the_switch_and_a_missing_key_stop_every_request(fake_ai, monkeypatch, name, value):
    assert ai_provider.available()
    monkeypatch.setenv(name, value)
    assert not ai_provider.available()
    with pytest.raises(ai_provider.AIUnavailable):
        ask()
    assert fake_ai.requests == []


def test_the_monthly_budget_stops_requests(fake_ai, monkeypatch):
    fake_ai.replies = ['{"answer": "yes"}']
    spent = {"usd": Decimal("4.99")}
    monkeypatch.setattr(ai_provider, "spent_this_month", lambda: spent["usd"])
    monkeypatch.setenv("AI_MONTHLY_BUDGET_USD", "5")
    ask()
    spent["usd"] = Decimal("5.01")
    with pytest.raises(ai_provider.AIUnavailable, match="this month's budget is used"):
        ask()

    # A mistyped limit, or a model whose price is unknown, never means "no limit".
    spent["usd"] = Decimal(0)
    monkeypatch.setenv("AI_MONTHLY_BUDGET_USD", "five")
    with pytest.raises(ai_provider.AIUnavailable):
        ask()
    monkeypatch.setenv("AI_MONTHLY_BUDGET_USD", "5")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-9-unknown")
    with pytest.raises(ai_provider.AIUnavailable, match="price"):
        ask()
    monkeypatch.setenv("OPENAI_PRICES", "1, 0.1, 5")
    ask()
    assert len(fake_ai.requests) == 2


def test_cost_counts_cached_input_apart(monkeypatch):
    monkeypatch.delenv("OPENAI_PRICES", raising=False)
    # 600,000 new + 400,000 cached input tokens and 200,000 output tokens.
    assert ai_provider.estimated_cost("gpt-6-luna", 1_000_000, 400_000, 200_000) == Decimal("0.164")
    assert ai_provider.estimated_cost("gpt-9-unknown", 1, 0, 1) is None


def test_no_other_module_calls_the_provider():
    backend = Path(ai_provider.__file__).parent
    for path in [*backend.glob("*.py"), *backend.glob("scripts/*.py")]:
        if path.name != "ai_provider.py":
            source = path.read_text(encoding="utf-8")
            assert "from openai" not in source and "import openai" not in source, path.name
            assert "chat.completions" not in source, path.name
