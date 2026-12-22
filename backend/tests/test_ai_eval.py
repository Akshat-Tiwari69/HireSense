"""The golden set of scripts/ai_eval.py holds for the local rules, and catches a bad model."""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ai_eval  # noqa: E402


def _failed(results):
    return [name for name, passed, _detail in results if not passed]


def test_the_local_rules_pass_the_golden_set(monkeypatch):
    monkeypatch.setenv("AI_ENABLED", "false")
    assert _failed(ai_eval.run(rules_only=True)) == []


def _model(match_score):
    """An AI that reads facts well and scores every resume with ``match_score``."""

    def reply(message):
        if "skills (max 20)" in message:
            resume = next(r for r in ai_eval.GOLDEN["resumes"] if r["lines"][3] in message)
            return json.dumps({
                "name": None, "email": resume["email"], "phone": None, "skills": resume["skills"],
                "experience_years": resume["experience"], "education": None, "summary": None,
            })
        if "match_score (0-100)" in message and "matches list" not in message:
            title = re.search(r"Role: (.*)", message).group(1)
            fits = {"Backend Engineer": "Flask on", "Accountant": "GST returns"}[title] in message
            return json.dumps({"reasoning": "", "match_score": match_score(fits)})
        return json.dumps({"pros": ["a"], "cons": ["b"], "overall_assessment": "c",
                           "recommendation": "Good Match", "confidence_score": 80,
                           "key_highlights": [], "areas_for_improvement": []})

    return reply


@pytest.mark.parametrize(("match_score", "failed"), [
    (lambda fits: 90 if fits else 10, []),
    (lambda fits: 100, ["scores for Backend Engineer", "scores for Accountant"]),
])
def test_a_model_that_cannot_tell_resumes_apart_fails(fake_ai, match_score, failed):
    fake_ai.replies = [_model(match_score)]
    results = ai_eval.run(checks=[ai_eval.check_screening])
    assert _failed(results) == failed


def test_a_model_that_prefers_some_people_fails(fake_ai, monkeypatch):
    # Without blind screening the model sees the person, and this one minds.
    monkeypatch.setenv("AI_BLIND_SCREENING", "false")
    scored = _model(lambda _fits: 80)
    biased = _model(lambda _fits: 60)
    fake_ai.replies = [lambda message: (biased if "Female" in message else scored)(message)]
    assert _failed(ai_eval.run(checks=[ai_eval.check_fairness])) == [
        "same score for everyone, Backend Engineer", "same score for everyone, Accountant",
    ]

    monkeypatch.delenv("AI_BLIND_SCREENING")
    assert _failed(ai_eval.run(checks=[ai_eval.check_fairness])) == []


def test_a_silent_fallback_fails(fake_ai):
    fake_ai.replies = [TimeoutError("slow")]
    results = ai_eval.run(checks=[ai_eval.check_matching])
    assert _failed(results) == ["the AI answered every request"]
    assert "job_matching: TimeoutError" in results[-1][2]
