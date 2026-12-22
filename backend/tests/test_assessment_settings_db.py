"""Two jobs' assessment settings, from the job form to the score, on PostgreSQL (#88).

Skipped unless HIRESENSE_TEST_DATABASE_URL names a database with the current
schema; CI points it at its disposable database. The tests only touch rows they
create, but the database's name must still end in _ci or _test.
"""

import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg2
import psycopg2.extras
import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import assessment_db
import job_routes
from assessment_settings import DEFAULT_SETTINGS

DATABASE_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set HIRESENSE_TEST_DATABASE_URL to run this against PostgreSQL"
)

DOMAIN = "settings-tests.invalid"
QUESTIONS = {
    "mcq_questions": [
        {"id": number, "question": f"Question {number}?", "options": ["a", "b", "c", "d"],
         "correct_answer": "a", "correct_index": 0}
        for number in (1, 2)
    ],
    "psychometric_scenarios": [
        {"id": 1, "trait": "teamwork", "scenario": "?", "options": ["a", "b", "c", "d"],
         "optimal_choice": 0},
    ],
    "coding_problem": None,
}


@contextmanager
def _connect():
    connection = psycopg2.connect(DATABASE_URL)
    try:
        yield connection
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
    _sql("DELETE FROM job_descriptions WHERE title LIKE 'Settings tests %%'")


@pytest.fixture
def world(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    for module in (assessment_db, job_routes):
        monkeypatch.setattr(module, "db_connection", _connect)
    _clean()
    suffix = secrets.token_hex(4)
    admin = _sql(
        "INSERT INTO users (email, password_hash, role, name) "
        "VALUES (%s, 'x', 'admin', 'Admin') RETURNING id",
        (f"admin-{suffix}@{DOMAIN}",),
    )[0][0]
    app = Flask(__name__)
    app.config.update(JWT_SECRET_KEY="test-secret-key-that-is-long-enough", TESTING=True)
    JWTManager(app)
    app.register_blueprint(job_routes.jobs_bp, url_prefix="/api/jobs")
    with app.app_context():
        token = create_access_token(identity=str(admin), additional_claims={"role": "admin"})
    client = app.test_client()
    headers = {"Authorization": f"Bearer {token}"}

    def save_job(settings, job_id=None):
        if job_id is not None:
            return client.put(
                f"/api/jobs/postings/{job_id}", headers=headers,
                json={"assessment_settings": settings},
            )
        response = client.post("/api/jobs/postings", headers=headers, json={
            "title": f"Settings tests {secrets.token_hex(4)}", "required_skills": ["Python"],
            "assessment_settings": settings,
        })
        assert response.status_code == 201, response.get_json()
        return response.get_json()["data"]["id"]

    def job_settings(job_id):
        jobs = client.get("/api/jobs/postings?status=all", headers=headers).get_json()["data"]
        return next(job for job in jobs if job["id"] == job_id)["assessment_settings"]

    def schedule(job_id):
        candidate = _sql(
            "INSERT INTO candidates (name, email, phone, resume_path, applied_job_id) "
            "VALUES ('Ravi Kumar', %s, '0', '/dev/null', %s) RETURNING id",
            (f"candidate-{secrets.token_hex(4)}@{DOMAIN}", job_id),
        )[0][0]
        access = secrets.token_urlsafe(16)
        assessment_db.create_scheduled_assessment(
            candidate, admin, datetime.now(timezone.utc) + timedelta(minutes=5),
            is_technical_role=False, job_id=job_id, access_token=access,
            settings=job_settings(job_id),
        )
        return access

    yield {"save_job": save_job, "job_settings": job_settings, "schedule": schedule}
    _clean()


def _start(access):
    """Start, store the questions and answer: one of two right, the scenario best."""
    started = assessment_db.start_assessment_by_token(
        access, rules_version=assessment_db.ASSESSMENT_RULES_VERSION
    )
    assessment_id = started["assessment_id"]
    assessment_db.save_assessment_questions(assessment_id, QUESTIONS)
    assessment_db.save_mcq_response(assessment_id, 1, "A", True, 5)
    assessment_db.save_psychometric_response(assessment_id, 1, "teamwork", 10, "0")
    return assessment_id


def test_two_jobs_give_different_durations_and_weights(world):
    short = world["save_job"]({"duration_minutes": 30, "technical_weight": 20, "hire_threshold": 90})
    long = world["save_job"]({"duration_minutes": 120, "technical_weight": 90, "proctoring": False})

    results = {}
    for name, job in (("short", short), ("long", long)):
        access = world["schedule"](job)
        session = assessment_db.get_assessment_by_token(access)
        assessment_id = _start(access)
        assert assessment_db.get_assessment_by_token(access)["duration_seconds"] == session["duration_seconds"]
        results[name] = (session, assessment_db.finalize_assessment(assessment_id))

    (short_session, short_result), (long_session, long_result) = results["short"], results["long"]
    assert (short_session["duration_seconds"], long_session["duration_seconds"]) == (1_800, 7_200)
    assert (short_session["proctoring_enabled"], long_session["proctoring_enabled"]) == (True, False)
    # Technical 50, work style 100.
    assert short_result["scores"]["overall"] == pytest.approx(0.2 * 50 + 0.8 * 100)
    assert long_result["scores"]["overall"] == pytest.approx(0.9 * 50 + 0.1 * 100)
    assert short_result["automated_recommendation"] == "Recommend for Hire"
    assert long_result["automated_recommendation"] == "Consider for Interview"


def test_an_assessment_ends_at_its_own_time_limit(world):
    short = _start(world["schedule"](world["save_job"]({"duration_minutes": 30})))
    access = world["schedule"](world["save_job"]({"duration_minutes": 120}))
    long = _start(access)
    _sql(
        "UPDATE assessments SET started_at = CURRENT_TIMESTAMP - INTERVAL '70 minutes' "
        "WHERE id IN (%s, %s)", (short, long),
    )

    overdue = assessment_db.find_overdue_assessment_ids()
    assert short in overdue and long not in overdue
    with pytest.raises(assessment_db.AssessmentStateError, match="time limit"):
        assessment_db.save_mcq_response(short, 2, "A", True, 5)
    assessment_db.save_mcq_response(long, 2, "A", True, 5)
    assert assessment_db.verify_assessment_access_token(access, long)
    # A client cannot push the clock past the limit, and the row accepts it.
    assessment_db.update_assessment_time_elapsed(long, 9_999)
    assert _sql("SELECT time_elapsed_seconds FROM assessments WHERE id = %s", (long,)) == [(7_200,)]
    assert not assessment_db.verify_assessment_access_token(access, long)
    assert assessment_db.finalize_assessment(short)["time_elapsed_seconds"] == 1_800


def test_editing_a_job_leaves_its_existing_assessments_alone(world):
    job = world["save_job"]({"duration_minutes": 90, "technical_weight": 100})
    finished = _start(world["schedule"](job))
    before = assessment_db.finalize_assessment(finished)
    waiting = world["schedule"](job)

    assert world["save_job"]({"duration_minutes": 20, "technical_weight": 0}, job).status_code == 200
    assert world["job_settings"](job) == {
        **DEFAULT_SETTINGS, "duration_minutes": 20, "technical_weight": 0,
    }

    # Recording the decision recomputes the overall score.
    decided = assessment_db.record_final_decision(finished, "hire")
    assert decided["overall_score"] == pytest.approx(before["scores"]["overall"]) == pytest.approx(50)
    assert assessment_db.get_assessment_by_token(waiting)["duration_seconds"] == 5_400
    assert assessment_db.finalize_assessment(_start(waiting))["scores"]["overall"] == pytest.approx(50)
    assert assessment_db.get_assessment_by_token(world["schedule"](job))["duration_seconds"] == 1_200
    # The trail says which settings changed.
    details = _sql(
        "SELECT details FROM audit_log WHERE action = 'update_job_posting' AND entity_id = %s", (job,)
    )[0][0]
    assert '"duration_minutes"' in str(details).replace("'", '"')


def test_an_assessment_from_before_settings_existed_keeps_the_original_scoring(world):
    job = world["save_job"](None)
    assert world["job_settings"](job) == DEFAULT_SETTINGS
    assessment_id = _start(world["schedule"](job))
    _sql("UPDATE assessments SET assessment_settings = NULL WHERE id = %s", (assessment_id,))

    result = assessment_db.finalize_assessment(assessment_id)

    assert result["scores"]["overall"] == pytest.approx(0.7 * 50 + 0.3 * 100)
    assert result["automated_recommendation"] == "Consider for Interview"
