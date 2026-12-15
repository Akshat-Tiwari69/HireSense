"""The answer and code review for interviewers (#65) against a real PostgreSQL.

Skipped unless HIRESENSE_TEST_DATABASE_URL names a database with the current
schema; CI points it at its disposable database. The tests only touch rows they
create, but the database's name must still end in _ci or _test.

The assessment is taken the real way: answers are saved, the code is scored by
the real scoring code (with Python run locally instead of the code runner) and
the assessment is finalized, so the review is compared with the official result.
"""

import os
import re
import secrets
import subprocess
import sys
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import assessment_db
import assessment_review
import interviewee_answers
import interviewer_routes
from mcq_answers import resolve_correct_letter

DATABASE_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set HIRESENSE_TEST_DATABASE_URL to run the review against PostgreSQL"
)

DOMAIN = "review-tests.invalid"

MCQ_QUESTIONS = [
    {"id": 11, "question": "Which keyword defines a function in Python?",
     "options": ["func", "def", "lambda", "fn"], "correct_answer": "def", "correct_index": 1,
     "category": "python", "difficulty": "easy"},
    {"id": 12, "question": "What does len([1, 2, 3]) return?",
     "options": ["2", "3", "4", "C"], "correct_answer": "3", "correct_index": 1,
     "category": "python", "difficulty": "easy"},
    {"id": 13, "question": "Which HTTP status means Not Found?",
     "options": ["200", "301", "404", "500"], "correct_answer": "404", "correct_index": 2,
     "category": "web", "difficulty": "easy"},
]
SCENARIOS = [
    {"id": 21, "trait": "teamwork", "scenario": "A teammate's change breaks the build.",
     "options": ["Revert it quietly", "Pair with them on a fix", "Report them", "Ignore it"],
     "optimal_choice": 1},
    {"id": 22, "trait": "resilience", "scenario": "Your design is rejected late.",
     "options": ["Ask what to change", "Argue", "Give up", "Escalate"],
     "optimal_choice": 0},
]
PROBLEM = {
    "id": 41,
    "title": "Double it",
    "description": "Return twice the value.",
    "difficulty": "easy",
    "starter_code": {"python": "def double(value):\n    pass\n"},
    "test_cases": [
        {"input": "2", "expected": "4"},
        {"input": "5", "expected": "10"},
        {"input": "-3", "expected": "-6", "is_hidden": True},
        {"input": "0", "expected": "0", "is_hidden": True},
    ],
}
# Passes both examples, crashes on the first hidden test, is wrong on the second.
CANDIDATE_CODE = (
    "def double(value):\n"
    "    print('checking', value)\n"
    "    if value < 0:\n"
    "        raise ValueError('negative')\n"
    "    return value * 2 if value else 1\n"
)


@contextmanager
def _connect():
    connection = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.DictCursor)
    try:
        yield connection
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _sql(query, params=()):
    with _connect() as connection:
        cursor = connection.cursor()
        cursor.execute(query, params)
        rows = cursor.fetchall() if cursor.description else None
        connection.commit()
    return rows


def _clean():
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM job_descriptions WHERE title LIKE 'Review tests %%'")
    _sql("DELETE FROM sectors WHERE name LIKE 'Review tests %%'")


def _run_python(wrapped_code, language):
    """Stand-in for the code runner: run the harness locally, answer like Piston."""
    assert language == "python"
    completed = subprocess.run(
        [sys.executable, "-I", "-c", wrapped_code],
        capture_output=True, text=True, timeout=20, check=False,
    )
    return {
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "code": completed.returncode,
        "signal": None,
        "status": None if completed.returncode == 0 else "RE",
    }


@pytest.fixture
def world(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    for module in (assessment_db, assessment_review, interviewer_routes):
        monkeypatch.setattr(module, "db_connection", _connect)
    monkeypatch.setattr(interviewee_answers, "_call_runner", _run_python)
    _clean()

    suffix = secrets.token_hex(4)
    sector_a, sector_b = (
        _sql("INSERT INTO sectors (name) VALUES (%s) RETURNING id", (f"Review tests {label} {suffix}",))[0][0]
        for label in ("A", "B")
    )
    job = _sql(
        "INSERT INTO job_descriptions (title, sector_id) VALUES (%s, %s) RETURNING id",
        (f"Review tests engineer {suffix}", sector_a),
    )[0][0]

    users = {}
    for key, role, sector in (
        ("interviewer", "interviewer", None),
        ("other_interviewer", "interviewer", None),
        ("recruiter", "recruiter", sector_a),
        ("recruiter_b", "recruiter", sector_b),
        ("sector_admin", "sector_admin", sector_a),
        ("proctor", "proctor", None),
        ("admin", "admin", None),
    ):
        users[key] = _sql(
            "INSERT INTO users (email, password_hash, role, name, sector_id) "
            "VALUES (%s, 'x', %s, %s, %s) RETURNING id",
            (f"{key}-{suffix}@{DOMAIN}", role, key.replace("_", " ").title(), sector),
        )[0][0]

    app = Flask(__name__)
    app.config.update(JWT_SECRET_KEY="test-secret-key-that-is-long-enough", TESTING=True)
    JWTManager(app)
    app.register_blueprint(interviewer_routes.interviewer_bp, url_prefix="/api/interviewer")

    def headers(key):
        role = _sql("SELECT role, sector_id FROM users WHERE id = %s", (users[key],))[0]
        claims = {"role": role[0], "name": key}
        if role[1] is not None:
            claims["sector_id"] = role[1]
        with app.app_context():
            token = create_access_token(identity=str(users[key]), additional_claims=claims)
        return {"Authorization": f"Bearer {token}"}

    def assessment(reviewer, *, sector=sector_a, technical=True):
        """A started assessment assigned to ``reviewer``, with its questions stored."""
        candidate = _sql(
            "INSERT INTO candidates (name, email, phone, resume_path, sector_id, applied_job_id, status) "
            "VALUES ('Ravi Kumar', %s, '0', '/dev/null', %s, %s, 'under_review') RETURNING id",
            (f"candidate-{secrets.token_hex(4)}@{DOMAIN}", sector, job),
        )[0][0]
        schedule = _sql(
            "INSERT INTO scheduled_assessments (candidate_id, interviewer_id, scheduled_time, "
            "status, access_token_hash, is_technical_role, job_id) "
            "VALUES (%s, %s, CURRENT_TIMESTAMP - INTERVAL '10 minutes', 'in_progress', %s, %s, %s) "
            "RETURNING id",
            (candidate, users[reviewer], secrets.token_hex(32), technical, job),
        )[0][0]
        questions = {
            "mcq_questions": MCQ_QUESTIONS,
            "psychometric_scenarios": SCENARIOS,
            "coding_problem": PROBLEM if technical else None,
        }
        return _sql(
            "INSERT INTO assessments (candidate_id, job_id, scheduled_assessment_id, status, "
            "started_at, questions_data) "
            "VALUES (%s, %s, %s, 'in_progress', CURRENT_TIMESTAMP - INTERVAL '5 minutes', %s) "
            "RETURNING id",
            (candidate, job, schedule, psycopg2.extras.Json(questions)),
        )[0][0]

    yield {
        "client": app.test_client(),
        "headers": headers,
        "assessment": assessment,
        "users": users,
    }
    _clean()


def _take(assessment_id, *, code=True):
    """Answer like the candidate did, score the code for real, and finish."""
    first, second, _unanswered = MCQ_QUESTIONS
    assessment_db.save_mcq_response(
        assessment_id, first["id"], "B", "B" == resolve_correct_letter(first), 31
    )
    assessment_db.save_mcq_response(
        assessment_id, second["id"], "D", "D" == resolve_correct_letter(second), 12
    )
    assessment_db.save_psychometric_response(assessment_id, 21, "teamwork", 10, "1")
    assessment_db.save_psychometric_response(assessment_id, 22, "resilience", 1, "3")
    if code:
        passed, total, cases = interviewee_answers._evaluate_server_side(
            CANDIDATE_CODE, "python", PROBLEM["test_cases"], PROBLEM["starter_code"]
        )
        assessment_db.save_coding_submission(
            assessment_id=assessment_id, problem_id=PROBLEM["id"], language="python",
            code=CANDIDATE_CODE, test_cases_passed=passed, total_test_cases=total,
            test_results=cases,
        )
    assessment_db.finalize_assessment(assessment_id)


def _review(world, assessment_id, who):
    return world["client"].get(
        f"/api/interviewer/assessments/{assessment_id}/review", headers=world["headers"](who)
    )


def test_the_assigned_interviewer_sees_every_answer_the_code_and_each_test(world):
    assessment_id = world["assessment"]("interviewer")
    _take(assessment_id)

    response = _review(world, assessment_id, "interviewer")

    assert response.status_code == 200
    review = response.get_json()["data"]

    mcq = review["mcq"]
    assert [item["id"] for item in mcq] == [11, 12, 13]
    assert [item["answered"] for item in mcq] == [True, True, False]
    assert [item["selected_option"] for item in mcq] == [1, 3, None]
    assert [item["correct_option"] for item in mcq] == [1, 1, 2]
    assert [item["is_correct"] for item in mcq] == [True, False, False]
    # An option whose text is a letter stays an option, not an answer key (#56).
    assert mcq[1]["options"][3] == "C"

    scenarios = review["psychometric"]
    assert [(item["selected_option"], item["best_option"], item["score"]) for item in scenarios] == [
        (1, 1, 10), (3, 0, 1),
    ]

    coding = review["coding"]
    assert coding["submitted"] is True
    assert (coding["language"], coding["code"]) == ("python", CANDIDATE_CODE)
    assert coding["results_recorded"] is True
    assert coding["examples"] == {"passed": 2, "total": 2}
    assert coding["hidden_tests"] == {"passed": 0, "total": 2}
    tests = coding["tests"]
    assert [(test["hidden"], test["passed"]) for test in tests] == [
        (False, True), (False, True), (True, False), (True, False),
    ]
    assert (tests[0]["input"], tests[0]["expected"], tests[0]["output"]) == ("2", "4", "4")
    assert tests[0]["stdout"] == "checking 2"
    assert tests[2]["output"] is None
    assert "ValueError: negative" in tests[2]["stderr"]
    assert tests[2]["exit_code"] == 1
    assert (tests[3]["expected"], tests[3]["output"]) == ("0", "1")


def test_the_review_agrees_with_the_official_result(world):
    assessment_id = world["assessment"]("interviewer")
    _take(assessment_id)
    candidate_id = _sql("SELECT candidate_id FROM assessments WHERE id = %s", (assessment_id,))[0][0]

    review = _review(world, assessment_id, "interviewer").get_json()["data"]
    official = assessment_db.get_latest_completed_assessment_by_candidate_id(candidate_id)

    for name in ("technical_score", "psychometric_score", "overall_score"):
        assert review[name] == pytest.approx(official[name])
    for name, value in review["sections"].items():
        assert official[name] == value
    assert review["sections"]["mcq_correct"] == sum(item["is_correct"] for item in review["mcq"])
    assert review["sections"]["coding_tests_passed"] == sum(
        test["passed"] for test in review["coding"]["tests"]
    )
    assert review["sections"]["coding_tests_total"] == len(review["coding"]["tests"])


@pytest.mark.parametrize(
    ("reviewer", "viewer", "status"),
    [
        ("interviewer", "interviewer", 200),
        ("interviewer", "other_interviewer", 403),
        ("interviewer", "recruiter", 403),
        ("interviewer", "sector_admin", 403),
        ("interviewer", "proctor", 403),
        ("interviewer", "admin", 403),
        ("recruiter", "recruiter", 200),
        ("recruiter", "sector_admin", 403),
        ("sector_admin", "sector_admin", 200),
        # Assigned, but the application is in another sector than the reviewer's.
        ("recruiter_b", "recruiter_b", 403),
    ],
)
def test_only_the_assigned_reviewer_in_the_sector_may_read_the_review(world, reviewer, viewer, status):
    assessment_id = world["assessment"](reviewer)
    _take(assessment_id)

    assert _review(world, assessment_id, viewer).status_code == status


def test_a_candidate_cannot_read_the_review(world):
    assessment_id = world["assessment"]("interviewer")
    _take(assessment_id)

    response = world["client"].get(
        f"/api/interviewer/assessments/{assessment_id}/review",
        headers={"X-Assessment-Token": "the-candidates-link-token"},
    )

    assert response.status_code == 401


def test_an_unfinished_assessment_cannot_be_reviewed_yet(world):
    assessment_id = world["assessment"]("interviewer")

    response = _review(world, assessment_id, "interviewer")

    assert response.status_code == 409
    assert "not finished" in response.get_json()["message"]


def test_without_code_or_coding_section_there_is_nothing_to_show(world):
    no_code = world["assessment"]("interviewer")
    _take(no_code, code=False)
    non_technical = world["assessment"]("interviewer", technical=False)
    _take(non_technical, code=False)

    coding = _review(world, no_code, "interviewer").get_json()["data"]["coding"]
    assert (coding["submitted"], coding["code"], coding["results_recorded"]) == (False, None, False)
    assert [test["passed"] for test in coding["tests"]] == [None] * 4
    assert _review(world, non_technical, "interviewer").get_json()["data"]["coding"] is None


@pytest.mark.parametrize(
    "older_release_write",
    [
        # Saved before per-test results were kept.
        "UPDATE coding_submissions SET test_results = NULL WHERE assessment_id = %s",
        # An older release saving new code over the row keeps the old results.
        "UPDATE coding_submissions SET code = code || '\n# edited' WHERE assessment_id = %s",
    ],
)
def test_results_that_do_not_describe_the_code_are_not_shown(world, older_release_write):
    assessment_id = world["assessment"]("interviewer")
    _take(assessment_id)
    _sql(older_release_write, (assessment_id,))

    coding = _review(world, assessment_id, "interviewer").get_json()["data"]["coding"]

    assert coding["submitted"] is True
    assert coding["results_recorded"] is False
    assert coding["examples"] == {"passed": None, "total": 2}
    assert [test["passed"] for test in coding["tests"]] == [None] * 4
    assert all(test["output"] is None for test in coding["tests"])
