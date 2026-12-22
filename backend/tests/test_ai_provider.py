from unittest.mock import patch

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
