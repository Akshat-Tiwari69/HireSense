"""Unsaved code follows a candidate between devices, on a real PostgreSQL (#106).

Skipped unless HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL
name a database with the current schema whose name ends in _ci or _test.
"""

import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest
from psycopg2.extras import RealDictCursor

import assessment_db
import candidate_privacy

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)
DOMAIN = "code-drafts-test.invalid"
QUESTIONS = {
    "mcq_questions": [],
    "coding_problem": {
        "id": 7, "title": "Add", "description": "Add two numbers.",
        "difficulty": "easy",
        "starter_code": {
            "python": "def solve(a, b):\n    pass\n",
            "javascript": "function solve(a, b) {\n}\n",
        },
        "test_cases": [{"input": "1, 2", "expected": "3"}],
    },
    "psychometric_scenarios": [],
}


def _sql(query, params=()):
    connection = psycopg2.connect(OWNER_URL)
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall() if cursor.description else None
    finally:
        connection.close()


def _clean():
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))


@pytest.fixture
def candidate(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    monkeypatch.setenv("DATABASE_URL", APP_URL)

    import app as app_module
    import db_config

    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    for limiter in app_module.app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)
    _clean()
    interviewer = _sql(
        "INSERT INTO users (email, password_hash, role, name) VALUES (%s, 'x', 'interviewer', 'I') "
        "RETURNING id", (f"interviewer@{DOMAIN}",),
    )[0][0]
    candidate_id = _sql(
        "INSERT INTO candidates (name, email, phone, resume_path) "
        "VALUES ('Mira Shah', %s, '0', '/dev/null') RETURNING id", (f"mira@{DOMAIN}",),
    )[0][0]
    access = secrets.token_urlsafe(16)
    assessment_db.create_scheduled_assessment(
        candidate_id, interviewer, datetime.now(timezone.utc) + timedelta(minutes=5),
        is_technical_role=True, access_token=access,
    )
    started = assessment_db.start_assessment_by_token(
        access, rules_version=assessment_db.ASSESSMENT_RULES_VERSION
    )
    assessment_id = started["assessment_id"]
    assessment_db.save_assessment_questions(assessment_id, QUESTIONS)
    client = app_module.app.test_client()
    headers = {"X-Assessment-Token": access}

    def keep(code, language="python", token=access, **changes):
        return client.put(
            f"/api/interviewee/assessment/{assessment_id}/code-draft",
            json={"problem_id": 7, "language": language, "code": code, **changes},
            headers={"X-Assessment-Token": token},
        )

    def resume():
        response = client.post("/api/interviewee/assessment/start", headers=headers)
        assert response.status_code == 200, response.get_json()
        return response.get_json()["data"]

    yield {"id": candidate_id, "assessment": assessment_id, "keep": keep, "resume": resume}
    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _clean()


def _drafts(assessment_id):
    return _sql(
        "SELECT language, code FROM coding_drafts WHERE assessment_id = %s ORDER BY language",
        (assessment_id,),
    )


def _save(assessment_id, code):
    assessment_db.save_coding_submission(assessment_id, 7, "python", code, 1, 1)


def test_unsaved_code_is_there_when_the_assessment_is_resumed_elsewhere(candidate):
    assert candidate["keep"]("first").status_code == 200
    assert candidate["keep"]("let x;", "javascript").status_code == 200
    assert candidate["keep"]("second").status_code == 200

    resumed = candidate["resume"]()

    assert resumed["saved_coding"] is None
    assert [(draft["language"], draft["code"], draft["problem_id"]) for draft in resumed["code_drafts"]] == [
        ("python", "second", 7), ("javascript", "let x;", 7),
    ]
    assert all(0 <= draft["age_seconds"] < 60 for draft in resumed["code_drafts"])


def test_a_saved_solution_beats_an_older_draft_and_a_newer_draft_goes_on_from_it(candidate):
    candidate["keep"]("old idea")
    _save(candidate["assessment"], "saved")
    resumed = candidate["resume"]()
    assert (resumed["saved_coding"]["code"], resumed["code_drafts"]) == ("saved", [])

    candidate["keep"]("saved, and more")
    resumed = candidate["resume"]()
    assert resumed["saved_coding"]["code"] == "saved"
    assert [draft["code"] for draft in resumed["code_drafts"]] == ["saved, and more"]


def test_finishing_scores_the_saved_solution_only_and_removes_the_drafts(candidate):
    candidate["keep"]("never saved")
    result = assessment_db.finalize_assessment(candidate["assessment"])

    assert result["scores"]["technical"] == 0
    assert _drafts(candidate["assessment"]) == []
    assert _sql("SELECT COUNT(*) FROM coding_submissions WHERE assessment_id = %s",
                (candidate["assessment"],)) == [(0,)]
    # A draft still on its way when the assessment ended changes nothing.
    assert candidate["keep"]("late").status_code in (403, 409)
    assert _drafts(candidate["assessment"]) == []


def test_the_candidates_copy_holds_the_draft_and_deleting_them_removes_it(candidate):
    candidate["keep"]("my draft")
    connection = psycopg2.connect(OWNER_URL)
    try:
        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            answers = candidate_privacy._assessments(cursor, [candidate["id"]])
    finally:
        connection.close()
    assert "my draft" in json.dumps(answers, default=str)

    _sql("DELETE FROM candidates WHERE id = %s", (candidate["id"],))
    assert _drafts(candidate["assessment"]) == []


def test_only_this_candidates_own_problem_and_languages_are_kept(candidate):
    keep = candidate["keep"]
    for response, status in (
        (keep("x", token="someone-else"), 403),
        (keep("x", problem_id=8), 400),
        (keep("x", language="ruby"), 400),
        (keep("x", language=["python"]), 400),
        (keep(None), 400),
        (keep("a\x00b"), 400),
        (keep("x" * 100_001), 413),
    ):
        assert response.status_code == status, response.get_json()
    assert _drafts(candidate["assessment"]) == []
    assert keep("x" * 100_000).status_code == 200
    assert keep("").status_code == 200
    assert _drafts(candidate["assessment"]) == [("python", "")]
