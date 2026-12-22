"""What scoring keeps of each coding test, and how the review reads it back (#65)."""

import time

import pytest

import assessment_review
import interviewee_answers
from assessment_db import (
    MAX_SCORED_TEST_CASES,
    coding_results_document,
    trusted_test_results,
)
from code_harness import RESULT_MARKER

CODE = "def double(value):\n    return value * 2\n"
CASES = [{"passed": True}, {"passed": False}, {"passed": True}]


def _run(stdout="", stderr="", code=0, status=None, signal=None, message=None):
    run = {"stdout": stdout, "stderr": stderr, "code": code, "signal": signal, "status": status}
    if message:
        run["message"] = message
    return run


# ------------------------------------------------------------- stored results

def test_stored_results_are_trusted_only_for_the_code_and_score_they_describe():
    document = coding_results_document(CODE, CASES)

    assert trusted_test_results(document, CODE, 2, 3) == CASES
    assert trusted_test_results(document, CODE + "\n", 2, 3) is None
    assert trusted_test_results(document, CODE, 3, 3) is None
    assert trusted_test_results(document, CODE, 2, 4) is None
    assert trusted_test_results(None, CODE, 2, 3) is None
    assert trusted_test_results({**document, "cases": ["passed"] * 3}, CODE, 0, 3) is None


# ------------------------------------------------------------ one scored case

def _score(monkeypatch, run, case=None):
    monkeypatch.setattr(interviewee_answers, "_call_runner", lambda *_args: run)
    return interviewee_answers._score_case(
        CODE, "python", case or {"input": "2", "expected": "4", "is_hidden": True}, "double"
    )


def test_a_passing_case_keeps_what_the_code_returned_and_printed(monkeypatch):
    result = _score(monkeypatch, _run(stdout=f"looking at 2\n{RESULT_MARKER}4\n"))

    assert result == {
        "passed": True, "hidden": True, "output": "4", "stdout": "looking at 2",
        "stderr": "", "exit_code": 0, "message": None,
    }


def test_a_case_stopped_at_the_time_limit_says_why(monkeypatch):
    result = _score(monkeypatch, _run(
        code=137, status="TO", signal="SIGKILL", message="Time limit exceeded (3000 ms)",
    ))

    assert (result["passed"], result["output"]) == (False, None)
    assert result["message"] == "Time limit exceeded (3000 ms)"


def test_long_output_is_cut_before_it_is_stored(monkeypatch):
    limit = interviewee_answers.REVIEW_OUTPUT_CHARS
    result = _score(monkeypatch, _run(stderr="Traceback " * 1_000, code=1, status="RE"))

    assert result["stderr"].startswith("Traceback ")
    assert result["stderr"].endswith(f"[Cut at {limit:,} characters]")
    assert len(result["stderr"]) < limit + 40


@pytest.mark.parametrize(
    ("stderr", "shown"),
    [
        ('Traceback:\n  File "/tmp/hiresense-runner-x1/4f8b/main.py", line 3, in double\nValueError: no',
         'Traceback:\n  File "main.py", line 3, in double\nValueError: no'),
        ("Error: no\n    at double (/tmp/hiresense-runner-x1/4f8b/main.js:3:9)\n    at node:internal/main:1:1",
         "Error: no\n    at double (main.js:3:9)\n    at node:internal/main:1:1"),
        ("OSError: /etc/hosts is not readable", "OSError: /etc/hosts is not readable"),
    ],
)
def test_errors_name_the_program_file_not_the_runners_directory(monkeypatch, stderr, shown):
    result = _score(monkeypatch, _run(stderr=stderr, code=1, status="RE"))

    assert result["stderr"] == shown


@pytest.mark.parametrize("piece", ["/", "/a", "/main.py", "//main.js:"])
def test_long_error_output_is_tidied_quickly(piece):
    started = time.perf_counter()
    interviewee_answers._tidy_errors(piece * (1_000_000 // len(piece)))

    assert time.perf_counter() - started < 5


def test_a_malformed_case_fails_without_running(monkeypatch):
    monkeypatch.setattr(
        interviewee_answers, "_call_runner", lambda *_args: pytest.fail("nothing should run")
    )

    result = interviewee_answers._score_case(CODE, "python", "not a case", "double")

    assert (result["passed"], result["hidden"]) == (False, False)
    assert result["message"] == "This test case is not valid"


# --------------------------------------------------------------- the review

@pytest.mark.parametrize(
    ("stored", "position"),
    [("B", 1), ("b", 1), ("Two", 1), ("E", None), ("", None), (None, None)],
)
def test_an_mcq_answer_is_read_as_a_letter_or_as_the_option_text(stored, position):
    assert assessment_review._selected_option(stored, ["One", "Two", "Three", "Four"]) == position


def test_the_review_lists_only_the_test_cases_that_are_scored():
    problem = {
        "id": 3,
        "title": "Many tests",
        "test_cases": [{"input": [index], "expected": index} for index in range(12)],
    }

    coding = assessment_review._coding_review(problem, None)

    assert len(coding["tests"]) == MAX_SCORED_TEST_CASES
    # Inputs and expected values that are not text are shown as JSON.
    assert (coding["tests"][1]["input"], coding["tests"][1]["expected"]) == ("[1]", "1")
    assert coding["examples"] == {"passed": None, "total": MAX_SCORED_TEST_CASES}
