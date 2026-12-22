"""AI output is checked before anyone relies on it: coding problems, question banks, skills."""

import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import admin_content
import coding_problem_check
import interviewee_answers
import questions_bank
from ai_question_generator import AIQuestionGenerator
from coding_problem_check import ProblemRejected, verified_problem

STARTER = "def add(a, b):\n    pass"
SOLUTION = "def add(a, b):\n    return a + b"


def _case(args, expected, hidden=True):
    return {"input": args, "expected": expected, "is_hidden": hidden}


GOOD_CASES = [_case("1, 2", "3", False), _case("0, 0", "0"), _case("-1, 1", "0"), _case("5, 5", "10")]


def _problem(cases=None, starters=None):
    return {
        "title": "Add", "starter_code": starters or {"python": STARTER},
        "test_cases": GOOD_CASES if cases is None else cases,
    }


@pytest.fixture
def runner(monkeypatch):
    """A stand-in runner that really runs the Python programs it is given."""
    def call(code, language):
        assert language == "python"
        done = subprocess.run(
            [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=20
        )
        return {"stdout": done.stdout, "stderr": done.stderr, "code": done.returncode}

    monkeypatch.setattr(coding_problem_check, "code_runner_enabled", lambda: True)
    monkeypatch.setattr(interviewee_answers, "_call_runner", call)


def test_a_wrong_expected_answer_is_dropped(runner):
    wrong = _case("2, 2", "5")
    checked = verified_problem(_problem([*GOOD_CASES, wrong]), {"python": SOLUTION})
    assert checked["test_cases"] == GOOD_CASES


@pytest.mark.parametrize(("problem", "solutions"), [
    (_problem(), None),
    (_problem(), {"python": "def other(a, b):\n    return a + b"}),
    (_problem(), {"python": "def add(a, b):\n    return a - b"}),
    # List is never imported, so this starter fails before any candidate code runs.
    (_problem(starters={"python": "def add(a: List[int], b):\n    pass"}), {"python": SOLUTION}),
    (_problem(GOOD_CASES[:2]), {"python": SOLUTION}),
    (_problem([{**case, "is_hidden": False} for case in GOOD_CASES]), {"python": SOLUTION}),
])
def test_problems_that_do_not_hold_together_are_rejected(runner, problem, solutions):
    with pytest.raises(ProblemRejected):
        verified_problem(problem, solutions)


def test_a_language_without_a_working_solution_is_removed(runner):
    starters = {"python": STARTER, "javascript": "function add(a, b) {}"}
    checked = verified_problem(_problem(starters=starters), {"python": SOLUTION})
    assert set(checked["starter_code"]) == {"python"}


def test_nothing_is_run_while_the_runner_is_switched_off(monkeypatch):
    monkeypatch.setattr(coding_problem_check, "code_runner_enabled", lambda: False)
    problem = _problem()
    assert verified_problem(problem, None) is problem


def _raw_problem(solution):
    return {
        **_problem(), "description": "Add two numbers.",
        "reference_solution": {"python": solution},
    }


def _generator():
    with patch.dict("os.environ", {}, clear=True):
        generator = AIQuestionGenerator()
    generator.client = MagicMock()
    return generator


def test_generation_retries_once_and_never_returns_the_solution(runner):
    generator = _generator()
    replies = [_raw_problem("def add(a, b):\n    return 7"), _raw_problem(SOLUTION)]
    with patch.object(generator, "_generate_problem_from_api", side_effect=replies) as call:
        problem = generator.generate_coding_problem(["Python"])
    assert call.call_count == 2
    assert problem["title"] == "Add"
    assert "return a + b" not in json.dumps(problem)


def test_generation_uses_the_bank_when_the_runner_is_down(runner, monkeypatch):
    def down(*_args):
        raise interviewee_answers.CodeRunnerBusy("busy")

    monkeypatch.setattr(interviewee_answers, "_call_runner", down)
    generator = _generator()
    with patch.object(
        generator, "_generate_problem_from_api", return_value=_raw_problem(SOLUTION)
    ) as call:
        problem = generator.generate_coding_problem(["Python"])
    assert call.call_count == 1
    assert problem["title"] in {item["title"] for item in questions_bank.CODING_PROBLEMS}


@pytest.mark.parametrize(("skill", "languages"), [
    ("Java", '["python","javascript"]'),
    ("C++", '["python","javascript"]'),
    ("Node.js", '["javascript"]'),
])
def test_only_languages_the_runner_supports_are_requested(skill, languages):
    generator = _generator()
    with patch.object(generator, "_generate_problem_from_api", return_value={}) as call:
        generator.generate_coding_problem([skill])
    assert f'"languages":{languages}' in call.call_args.args[1]


def _client(reply):
    def create(**kwargs):
        content = reply(kwargs["messages"][-1]["content"])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    client = MagicMock()
    client.chat.completions.create.side_effect = create
    return client


def _bank(count):
    return "\n".join(
        f"{n}. Question number {n} {'about ledgers ' * 12}?\n"
        f"A) one\nB) two\nC) three\nD) four\nAnswer: B"
        for n in range(1, count + 1)
    )


def _numbers(questions):
    return [int(q["question"].split()[2]) for q in questions]


def _reply_for(chunk):
    return json.dumps([
        {"question": line.split(". ", 1)[1], "options": ["one", "two", "three", "four"],
         "correct_answer": "two"}
        for line in chunk.splitlines() if ". Question" in line
    ])


def test_a_long_question_bank_is_read_to_the_end(monkeypatch):
    client = _client(_reply_for)
    monkeypatch.setattr(admin_content, "_create_openai_client", lambda: client)
    questions = admin_content.parse_questions_from_text(_bank(100))
    assert client.chat.completions.create.call_count > 1
    assert _numbers(questions) == list(range(1, 101))
    client.close.assert_called_once()


def test_short_questions_are_limited_by_number_per_part():
    chunks = admin_content._question_text_chunks("\n".join(f"{n}. Why {n}?" for n in range(1, 51)))
    assert [len(chunk.splitlines()) for chunk in chunks] == [20, 20, 10]


def test_an_unusable_reply_only_affects_its_own_part(monkeypatch):
    replies = iter(["[{ cut off"])
    client = _client(lambda chunk: next(replies, None) or _reply_for(chunk))
    monkeypatch.setattr(admin_content, "_create_openai_client", lambda: client)
    assert _numbers(admin_content.parse_questions_from_text(_bank(60))) == list(range(1, 61))
    assert client.chat.completions.create.call_count > 1


def test_a_provider_outage_is_not_waited_for_again(monkeypatch):
    client = MagicMock()
    client.chat.completions.create.side_effect = RuntimeError("down")
    monkeypatch.setattr(admin_content, "_create_openai_client", lambda: client)
    assert _numbers(admin_content.parse_questions_from_text(_bank(60))) == list(range(1, 61))
    assert client.chat.completions.create.call_count == 1


def test_enhanced_skills_keep_their_official_spelling(monkeypatch):
    client = _client(lambda _message: json.dumps({
        "enhanced_title": "Engineer", "enhanced_description": "Builds things",
        "required_skills": "AWS, PostgreSQL, CI/CD, Internet of Things",
        "preferred_skills": ["contract law", "iOS"],
    }))
    monkeypatch.setattr(admin_content, "_create_openai_client", lambda: client)
    result = admin_content.enhance_text("job", "engineer", "things")
    assert result["required_skills"] == "AWS, PostgreSQL, CI/CD, Internet of Things"
    assert result["preferred_skills"] == "Contract Law, iOS"


def test_each_request_draws_its_own_subjects():
    generator = _generator()
    with patch.object(generator, "_generate_problem_from_api", return_value={}) as call:
        for _ in range(20):
            generator.generate_coding_problem(["Python"])
    assert len({item.args[1] for item in call.call_args_list}) > 1

    with patch.object(generator, "_call_openai_api", return_value="[]") as call:
        for _ in range(20):
            generator.generate_psychometric_scenarios("Engineer", 3)
    assert len({item.kwargs["user_message"] for item in call.call_args_list}) > 1

    with (
        patch.object(generator, "_generate_questions_from_api", return_value=[]) as call,
        patch.object(generator, "_get_custom_questions", return_value=[]),
    ):
        for _ in range(20):
            generator.generate_mcq_questions(["Python"], count=2)
    assert len({item.args[1] for item in call.call_args_list}) > 1
