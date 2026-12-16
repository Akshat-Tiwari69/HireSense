"""How the backend calls the code runner: limits, outages, and one turn per candidate."""

import io
import json
import urllib.error

import pytest
from flask import Flask

import interviewee_answers
from code_harness import RESULT_MARKER
from code_runner_turns import runner_turn

PROBLEM = {
    "coding_problem": {
        "id": 5,
        "starter_code": {"python": "def solve(value):\n    pass"},
        "test_cases": [
            {"input": "2", "expected": "4"},
            {"input": "3", "expected": "6"},
            {"input": "50", "expected": "100", "is_hidden": True},
        ],
    }
}


class RunnerResponse:
    def __init__(self, run):
        self.body = json.dumps({"language": "python", "version": "3.12.3", "run": run}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, limit):
        return self.body[:limit]


def _runner_answers(monkeypatch, run):
    calls = []

    def urlopen(request, timeout):
        calls.append({"payload": json.loads(request.data), "timeout": timeout})
        return RunnerResponse(run)

    monkeypatch.setattr(interviewee_answers.urllib.request, "urlopen", urlopen)
    return calls


def _runner_refuses(monkeypatch, status):
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, status, "busy", {}, io.BytesIO(b'{"message": "busy"}')
        )

    monkeypatch.setattr(interviewee_answers.urllib.request, "urlopen", urlopen)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(interviewee_answers, "code_runner_enabled", lambda: True)
    monkeypatch.setattr(interviewee_answers, "demo_mode_enabled", lambda: False)
    monkeypatch.setattr(
        interviewee_answers,
        "get_assessment_by_token",
        lambda _token: {"assessment_id": 7, "status": "in_progress"},
    )
    monkeypatch.setattr(interviewee_answers, "get_assessment_questions", lambda _aid: PROBLEM)
    monkeypatch.setattr(
        interviewee_answers, "verify_assessment_access_token", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        interviewee_answers,
        "get_assessment_by_id",
        lambda aid: {"id": aid, "status": "in_progress"},
    )
    app = Flask(__name__)
    app.register_blueprint(interviewee_answers.interviewee_answers_bp, url_prefix="/api/interviewee")
    return app.test_client()


def _run(client, address="198.51.100.4"):
    return client.post(
        "/api/interviewee/run-code",
        headers={"X-Assessment-Token": "token"},
        json={
            "language": "python",
            "code": "def solve(value):\n    return value * 2",
            "problem_id": 5,
            "test_case_index": 0,
        },
        environ_base={"REMOTE_ADDR": address},
    )


def _submit(client):
    return client.post(
        "/api/interviewee/assessment/7/submit-answer",
        headers={"X-Assessment-Token": "token"},
        json={
            "type": "coding",
            "questionId": 5,
            "language": "python",
            "code": "def solve(value):\n    return value * 2",
        },
    )


# --------------------------------------------------------------- one test case

@pytest.mark.parametrize(
    "run",
    [
        # This repository's runner: killed at the time limit.
        {"stdout": "", "stderr": "", "code": 137, "signal": "SIGKILL", "status": "TO",
         "message": "Time limit exceeded (3000 ms)"},
        # Piston: killed with a signal and no exit code.
        {"stdout": "", "stderr": "", "code": None, "signal": "SIGKILL", "status": "SG"},
        {"stdout": "", "stderr": "", "code": None, "signal": "SIGKILL"},
        # Output limit, even if the program happened to exit cleanly.
        {"stdout": f"\n{RESULT_MARKER}4", "stderr": "", "code": 0, "signal": None,
         "status": "OL"},
        # Out of memory: Python raises MemoryError and exits non-zero.
        {"stdout": "", "stderr": "MemoryError", "code": 1, "signal": None, "status": "RE"},
    ],
)
def test_a_program_stopped_at_a_limit_fails_the_case(monkeypatch, run):
    _runner_answers(monkeypatch, run)

    result = interviewee_answers._run_case("print(1)", "python")

    assert result["finished"] is False
    if run.get("status") in {"TO", "SG", "OL"} or run["code"] is None:
        assert result["message"]


def test_an_internal_runner_error_is_an_outage(monkeypatch):
    _runner_answers(monkeypatch, {"stdout": "", "stderr": "", "code": None, "signal": None,
                                  "status": "XX", "message": "internal error"})

    with pytest.raises(interviewee_answers.CodeEvaluationUnavailable):
        interviewee_answers._run_case("print(1)", "python")


def test_a_busy_runner_is_an_outage_not_a_failed_case(monkeypatch):
    _runner_refuses(monkeypatch, 503)

    with pytest.raises(interviewee_answers.CodeRunnerBusy):
        interviewee_answers._run_case("print(1)", "python")


def test_runner_requests_outlast_the_runners_own_slot_wait(monkeypatch):
    calls = _runner_answers(
        monkeypatch, {"stdout": "4\n", "stderr": "", "code": 0, "signal": None, "status": None}
    )

    result = interviewee_answers._run_case("print(4)", "javascript")

    assert (result["finished"], result["stdout"]) == (True, "4")
    # The runner waits up to 15 s for a slot and runs for up to 3 s.
    assert calls[0]["timeout"] >= 18
    assert calls[0]["payload"]["language"] == "javascript"
    assert calls[0]["payload"]["files"][0]["name"] == "main.js"


# ------------------------------------------------------------------- run-code

def test_run_code_explains_a_time_limit(client, monkeypatch):
    _runner_answers(monkeypatch, {
        "stdout": "", "stderr": "", "code": 137, "signal": "SIGKILL", "status": "TO",
        "message": "Time limit exceeded (3000 ms)",
    })

    response = _run(client)

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["passed"] is False
    assert data["message"] == "Time limit exceeded (3000 ms)"


def test_run_code_names_the_signal_when_piston_gives_no_message(client, monkeypatch):
    _runner_answers(monkeypatch, {"stdout": "", "stderr": "", "code": None, "signal": "SIGKILL"})

    data = _run(client).get_json()["data"]

    assert data["passed"] is False
    assert data["message"] == "Stopped by SIGKILL (a time or memory limit)"


def test_run_code_refuses_a_second_run_while_the_first_is_going(client, monkeypatch):
    calls = _runner_answers(monkeypatch, {"stdout": "", "stderr": "", "code": 0})

    with runner_turn([("assessment", 7)]):
        response = _run(client)

    assert response.status_code == 429
    assert "still going" in response.get_json()["message"]
    assert calls == []


def test_run_code_reports_a_busy_runner(client, monkeypatch):
    _runner_refuses(monkeypatch, 503)

    response = _run(client)

    assert response.status_code == 503
    assert response.get_json()["message"] == (
        "The code runner is busy. Please try again in a moment."
    )


def test_other_candidates_keep_their_turn(client, monkeypatch):
    _runner_answers(monkeypatch, {"stdout": f"\n{RESULT_MARKER}4\n", "stderr": "", "code": 0})

    with runner_turn([("assessment", 8)]):
        response = _run(client)

    assert response.status_code == 200
    assert response.get_json()["data"]["passed"] is True


def test_demo_visitors_get_one_turn_per_address(client, monkeypatch):
    monkeypatch.setattr(interviewee_answers, "demo_mode_enabled", lambda: True)
    _runner_answers(monkeypatch, {"stdout": f"\n{RESULT_MARKER}4\n", "stderr": "", "code": 0})

    # In the demo anyone can create assessments, so the address is limited too.
    with runner_turn([("client", "198.51.100.4")]):
        assert _run(client, address="198.51.100.4").status_code == 429
        assert _run(client, address="198.51.100.5").status_code == 200


def test_production_candidates_sharing_an_address_are_not_limited_together(client, monkeypatch):
    _runner_answers(monkeypatch, {"stdout": f"\n{RESULT_MARKER}4\n", "stderr": "", "code": 0})

    with runner_turn([("client", "198.51.100.4")]):
        assert _run(client, address="198.51.100.4").status_code == 200


# ------------------------------------------------------------------- scoring

def test_scoring_runs_cases_one_at_a_time(monkeypatch):
    running = []
    overlaps = []

    def run_one(wrapper, language):
        overlaps.append(len(running))
        running.append(1)
        try:
            doubled = 2 * int(wrapper.rsplit('solve(', 1)[1].split(')')[0])
            return {"stdout": f"\n{RESULT_MARKER}{doubled}", "stderr": "", "code": 0,
                    "signal": None, "status": None}
        finally:
            running.pop()

    monkeypatch.setattr(interviewee_answers, "_call_runner", run_one)

    passed, total, _cases = interviewee_answers._evaluate_server_side(
        "def solve(value):\n    return value * 2",
        "python",
        PROBLEM["coding_problem"]["test_cases"],
        PROBLEM["coding_problem"]["starter_code"],
    )

    assert (passed, total) == (3, 3)
    assert overlaps == [0, 0, 0]


def test_scoring_stops_when_its_time_budget_is_spent(monkeypatch):
    calls = []
    monkeypatch.setattr(interviewee_answers, "EVALUATION_BUDGET_SECONDS", 0)
    monkeypatch.setattr(
        interviewee_answers, "_call_runner", lambda *_args: calls.append(1) or None
    )

    with pytest.raises(interviewee_answers.CodeEvaluationUnavailable, match="timed out"):
        interviewee_answers._evaluate_server_side(
            "def solve(value):\n    return value * 2",
            "python",
            PROBLEM["coding_problem"]["test_cases"],
            PROBLEM["coding_problem"]["starter_code"],
        )
    assert calls == []


def test_a_submission_waits_for_the_candidates_run_then_gives_up(client, monkeypatch):
    saved = []
    monkeypatch.setattr(interviewee_answers, "SUBMISSION_TURN_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(
        interviewee_answers, "save_coding_submission", lambda **kwargs: saved.append(kwargs)
    )
    monkeypatch.setattr(interviewee_answers, "_evaluate_server_side", lambda *_args: (3, 3, []))

    with runner_turn([("assessment", 7)]):
        response = _submit(client)

    assert response.status_code == 429
    assert "not saved" in response.get_json()["message"]
    assert saved == []


def test_a_submission_records_how_long_scoring_took(client, monkeypatch):
    saved = []
    clock = {"now": 100.0}

    case_results = [{"passed": True}, {"passed": True}, {"passed": False}]

    def slow_scoring(*_args):
        clock["now"] += 4.2
        return 2, 3, case_results

    monkeypatch.setattr(interviewee_answers, "_monotonic", lambda: clock["now"])
    monkeypatch.setattr(
        interviewee_answers, "save_coding_submission", lambda **kwargs: saved.append(kwargs)
    )
    monkeypatch.setattr(interviewee_answers, "_evaluate_server_side", slow_scoring)

    response = _submit(client)

    assert response.status_code == 200
    assert saved[0]["test_cases_passed"] == 2
    assert saved[0]["test_results"] == case_results
    # Scoring that ends after the time limit still saves a solution sent in time.
    assert saved[0]["scoring_seconds"] == 5
