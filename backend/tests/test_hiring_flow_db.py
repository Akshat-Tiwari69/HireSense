"""The whole hiring flow through the real app against a real PostgreSQL (#79).

Skipped unless HIRESENSE_TEST_DATABASE_URL (an owner, for set-up and clean-up)
and HIRESENSE_TEST_APP_DATABASE_URL (the runtime role, hiresense_app, which the
app itself uses, as in production) name a database with the current schema; CI
points both at its disposable database. The test only touches rows it creates,
but the database's name must still end in _ci or _test.

Every step goes through the HTTP API with tokens from /api/auth/login, and
checks the rows the step left behind: apply, resume analysis, scheduling and
its invitation, who may see and act on the candidate, the proctor's claim,
start, answers, completion and its scores, the proctor's verdict, and the
decision and its email. The browser tests in e2e/ drive the same flow
through the pages.
"""

import io
import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg2
import psycopg2.extras
import pytest
from docx import Document
from werkzeug.security import generate_password_hash

from privacy_settings import PRIVACY_NOTICE_VERSION

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run the flow",
)

DOMAIN = "hiring-flow.invalid"
PASSWORD = "hiring-flow-test-password"
LETTERS = "ABCD"


@contextmanager
def _connect():
    connection = psycopg2.connect(OWNER_URL, cursor_factory=psycopg2.extras.DictCursor)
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


def _one(query, params=()):
    rows = _sql(query, params)
    assert rows and len(rows) == 1, f"expected one row from {query!r}, got {rows!r}"
    return rows[0]


def _clean():
    _sql("DELETE FROM email_logs WHERE recipient_email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM job_descriptions WHERE title LIKE 'Hiring flow %%'")
    _sql("DELETE FROM sectors WHERE name LIKE 'Hiring flow %%'")


def _resume(name, email):
    document = Document()
    for line in (
        name,
        f"{email} | +91 98765 43210",
        "Skills: SQL, Python, Tableau, statistics",
        "Experience: 4 years of professional experience",
        "B.Tech in Computer Science",
    ):
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    buffer.seek(0)
    return buffer


@pytest.fixture
def flow(monkeypatch, tmp_path):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")

    # The app's own connection pool, pointed at the test database as the runtime role.
    monkeypatch.setenv("DATABASE_URL", APP_URL)
    monkeypatch.setenv("DEMO_MODE", "true")  # email is recorded in email_logs, never sent
    monkeypatch.setenv("FRONTEND_URL", "https://hiresense.invalid")
    monkeypatch.setenv("UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)  # the offline question bank and parser

    import app as app_module
    import background_tasks
    import db_config

    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    flask_app = app_module.app
    monkeypatch.setitem(flask_app.config, "UPLOAD_FOLDER", str(tmp_path))
    # Real accounts: check each token against the user's current auth version.
    monkeypatch.setitem(flask_app.config, "JWT_SKIP_USER_VERSION_CHECK", False)
    for limiter in flask_app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)
    _clean()

    suffix = secrets.token_hex(3)
    sector_a, sector_b = (
        _one("INSERT INTO sectors (name) VALUES (%s) RETURNING id", (f"Hiring flow {label} {suffix}",))[0]
        for label in ("A", "B")
    )
    job_id = _one(
        "INSERT INTO job_descriptions (title, sector_id, required_skills, status) "
        "VALUES (%s, %s, %s, 'active') RETURNING id",
        (f"Hiring flow analyst {suffix}", sector_a, json.dumps(["SQL", "Python", "Tableau"])),
    )[0]
    password_hash = generate_password_hash(PASSWORD)
    for key, role, sector in (
        ("interviewer", "interviewer", None),
        ("other_interviewer", "interviewer", None),
        ("recruiter_b", "recruiter", sector_b),
        ("proctor", "proctor", None),
        ("other_proctor", "proctor", None),
        ("admin", "admin", None),
    ):
        _sql(
            "INSERT INTO users (email, password_hash, role, name, sector_id) VALUES (%s, %s, %s, %s, %s)",
            (f"{key}-{suffix}@{DOMAIN}", password_hash, role, key.replace("_", " ").title(), sector),
        )

    client = flask_app.test_client()

    def token(key):
        response = client.post(
            "/api/auth/login", json={"email": f"{key}-{suffix}@{DOMAIN}", "password": PASSWORD}
        )
        assert response.status_code == 200, response.get_json()
        return {"Authorization": f"Bearer {response.get_json()['data']['access_token']}"}

    def drain(kind):
        background_tasks.run_pending_tasks(kinds=[kind])

    yield {"client": client, "token": token, "drain": drain, "job_id": job_id, "sector_a": sector_a}

    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _clean()


def test_a_candidate_goes_from_application_to_hire(flow):
    client, token, drain = flow["client"], flow["token"], flow["drain"]
    staff = {key: token(key) for key in (
        "interviewer", "other_interviewer", "recruiter_b", "proctor", "other_proctor", "admin",
    )}
    email = f"meera-{secrets.token_hex(3)}@{DOMAIN}"

    # Apply. The resume is read in a background task, queued with the application.
    response = client.post("/api/resume/upload", data={
        "file": (_resume("Meera Iyer", email), "Meera_Iyer_Resume.docx"),
        "job_id": str(flow["job_id"]), "name": "Meera Iyer", "email": email,
        "privacy_notice_version": PRIVACY_NOTICE_VERSION,
    }, content_type="multipart/form-data")
    assert response.status_code == 200, response.get_json()
    candidate_id = response.get_json()["data"]["candidate_id"]
    candidate = _one("SELECT status, applied_job_id, sector_id, resume_path FROM candidates WHERE id = %s",
                     (candidate_id,))
    assert candidate["applied_job_id"] == flow["job_id"]
    assert candidate["sector_id"] == flow["sector_a"]  # the role's sector decides who reviews it
    assert os.path.isfile(candidate["resume_path"])
    # Applying recorded consent to the notice the applicant read.
    consent = _one("SELECT details FROM audit_log WHERE action = 'give_consent' AND entity_id = %s",
                   (candidate_id,))
    assert consent["details"]["notice_version"] == PRIVACY_NOTICE_VERSION
    drain("resume_analysis")
    assert _one("SELECT status FROM background_tasks WHERE kind = 'resume_analysis' AND subject_id = %s",
                (candidate_id,))[0] == "succeeded"

    duplicate = client.post("/api/resume/upload", data={
        "file": (_resume("Meera Iyer", email), "again.docx"),
        "job_id": str(flow["job_id"]), "name": "Meera Iyer", "email": email,
        "privacy_notice_version": PRIVACY_NOTICE_VERSION,
    }, content_type="multipart/form-data")
    assert duplicate.status_code == 409

    # Only hiring reviewers who may see the candidate's sector can schedule.
    in_ten_minutes = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    schedule_body = {"scheduled_time": in_ten_minutes, "time_zone": "Asia/Kolkata", "is_technical_role": False}
    for key in ("proctor", "admin", "recruiter_b"):
        refused = client.post(f"/api/interviewer/candidates/{candidate_id}/schedule",
                              headers=staff[key], json=schedule_body)
        assert refused.status_code == 403, key

    response = client.post(f"/api/interviewer/candidates/{candidate_id}/schedule",
                           headers=staff["interviewer"], json=schedule_body)
    assert response.status_code == 201, response.get_json()
    scheduled = response.get_json()["data"]
    access_token = scheduled["assessment_link"].split("#token=", 1)[1]
    schedule_id = scheduled["scheduled_assessment_id"]
    row = _one("SELECT status, access_token_hash, is_technical_role FROM scheduled_assessments WHERE id = %s",
               (schedule_id,))
    assert row["status"] == "scheduled" and row["is_technical_role"] is False
    assert access_token not in (row["access_token_hash"] or "")  # the link is never stored as is
    assert _one("SELECT status FROM email_logs WHERE recipient_email = %s AND email_type = 'assessment_invitation'",
                (email,))[0] == "sent"
    drain("assessment_questions")
    assert _one("SELECT questions_data IS NOT NULL FROM scheduled_assessments WHERE id = %s",
                (schedule_id,))[0]

    # The candidate now belongs to the interviewer who scheduled it.
    assert client.get(f"/api/interviewer/candidates/{candidate_id}", headers=staff["interviewer"]).status_code == 200
    for method, path in (
        ("get", f"/api/interviewer/candidates/{candidate_id}"),
        ("post", f"/api/interviewer/candidates/{candidate_id}/schedule"),
    ):
        refused = getattr(client, method)(path, headers=staff["other_interviewer"], json=schedule_body)
        assert refused.status_code == 403, path

    # One proctor claims the session; a second cannot take it over.
    claim = {"scheduled_assessment_id": schedule_id}
    assert client.post("/api/proctor/assign-assessment", headers=staff["proctor"], json=claim).status_code == 200
    assert client.post("/api/proctor/assign-assessment", headers=staff["other_proctor"], json=claim).status_code == 409
    assert client.post("/api/proctor/assign-assessment", headers=staff["interviewer"], json=claim).status_code == 403

    # Start: the link alone is the credential, and the rules must be accepted first.
    from assessment_db import ASSESSMENT_RULES_VERSION

    candidate_headers = {"X-Assessment-Token": access_token}
    start = "/api/interviewee/assessment/start"
    assert client.post(start, headers={"X-Assessment-Token": "not-a-real-link"},
                       json={"rules_version": ASSESSMENT_RULES_VERSION}).status_code == 404
    assert client.post(start, headers=candidate_headers, json={}).status_code == 400
    response = client.post(start, headers=candidate_headers, json={"rules_version": ASSESSMENT_RULES_VERSION})
    assert response.status_code == 200, response.get_json()
    started = response.get_json()["data"]
    assessment_id = started["assessment_id"]
    payload = response.get_data(as_text=True)
    for answer_key in ("correct_answer", "correct_index", "optimal_choice"):
        assert answer_key not in payload  # the candidate never receives the answers

    stored = _one("SELECT questions_data FROM assessments WHERE id = %s", (assessment_id,))[0]
    mcqs, scenarios = stored["mcq_questions"], stored["psychometric_scenarios"]
    assert mcqs and scenarios and not stored.get("coding_problem")

    # Answer: the first half of the questions right, the rest wrong; every scenario optimally.
    answers = f"/api/interviewee/assessment/{assessment_id}/submit-answer"
    right = len(mcqs) // 2
    for index, question in enumerate(mcqs):
        correct = question["options"].index(question["correct_answer"])
        chosen = correct if index < right else (correct + 1) % len(question["options"])
        response = client.post(answers, headers=candidate_headers, json={
            "type": "mcq", "questionId": question["id"], "answer": LETTERS[chosen], "timeSpent": 30,
        })
        assert response.status_code == 200, response.get_json()
    for scenario in scenarios:
        response = client.post(answers, headers=candidate_headers, json={
            "type": "psychometric", "questionId": scenario["id"], "selectedOption": int(scenario["optimal_choice"]),
        })
        assert response.status_code == 200, response.get_json()
    assert _one("SELECT COUNT(*) FROM mcq_responses WHERE assessment_id = %s", (assessment_id,))[0] == len(mcqs)
    # Another assessment's link is refused here.
    assert client.post(answers, headers={"X-Assessment-Token": "not-a-real-link"}, json={
        "type": "mcq", "questionId": mcqs[0]["id"], "answer": "A",
    }).status_code in (403, 404)

    # Complete: the scores follow from the answers.
    response = client.post(f"/api/interviewee/assessment/{assessment_id}/complete", headers=candidate_headers)
    assert response.status_code == 200, response.get_json()
    result = _one("SELECT status, technical_score, psychometric_score, overall_score "
                  "FROM assessments WHERE id = %s", (assessment_id,))
    assert result["status"] == "completed"
    assert float(result["technical_score"]) == pytest.approx(100 * right / len(mcqs))
    assert float(result["psychometric_score"]) == pytest.approx(100)
    assert float(result["overall_score"]) == pytest.approx(
        100 * right / len(mcqs) * 0.7 + 100 * 0.3
    )
    assert client.post(start, headers=candidate_headers,
                       json={"rules_version": ASSESSMENT_RULES_VERSION}).status_code == 400

    # The interviewer sees the result and the review; nobody else does.
    response = client.get(f"/api/interviewer/assessments/{candidate_id}", headers=staff["interviewer"])
    assert response.status_code == 200, response.get_json()
    review = f"/api/interviewer/assessments/{assessment_id}/review"
    assert client.get(review, headers=staff["interviewer"]).status_code == 200
    assert client.get(review, headers=staff["other_interviewer"]).status_code == 403

    # Only the assigned proctor records the session verdict; to others it does not exist.
    verdict = f"/api/proctor/assessments/{assessment_id}/verdict"
    assert client.put(verdict, headers=staff["other_proctor"], json={"verdict": "clear"}).status_code == 404
    assert client.put(verdict, headers=staff["proctor"], json={"verdict": "clear"}).status_code == 200

    # The decision: once, by the assigned interviewer, with one email.
    decision = f"/api/interviewer/assessments/{assessment_id}/final-decision"
    body = {"decision": "hire", "rationale": "Strong SQL and steady judgement."}
    assert client.post(decision, headers=staff["other_interviewer"], json=body).status_code == 403
    response = client.post(decision, headers=staff["interviewer"], json=body)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["email_sent"] is True
    assert _one("SELECT status FROM candidates WHERE id = %s", (candidate_id,))[0] == "hired"
    assert _one("SELECT final_decision FROM assessments WHERE id = %s", (assessment_id,))[0] == "Hire"
    assert client.post(decision, headers=staff["interviewer"],
                       json={"decision": "no-hire", "rationale": "Changed my mind."}).status_code == 409
    assert _one("SELECT COUNT(*) FROM email_logs WHERE recipient_email = %s AND email_type = 'final_decision'",
                (email,))[0] == 1
    # After the decision the verdict is settled too.
    assert client.put(verdict, headers=staff["proctor"],
                      json={"verdict": "review_needed", "notes": "Second look."}).status_code == 409


def test_an_applicant_can_leave_the_role_to_the_team(flow):
    client, drain = flow["client"], flow["drain"]
    email = f"open-{secrets.token_hex(3)}@{DOMAIN}"

    # The form is filled in from the resume first, and nothing is stored.
    read = client.post("/api/resume/read", data={
        "file": (_resume("Meera Iyer", email), "Meera_Iyer_Resume.docx"),
        "privacy_notice_version": PRIVACY_NOTICE_VERSION,
    }, content_type="multipart/form-data")
    assert read.status_code == 200, read.get_json()
    prefill = read.get_json()["data"]
    assert prefill["details"] == {"name": "Meera Iyer", "email": email, "phone": "+919876543210"}
    assert flow["job_id"] in [item["job_id"] for item in prefill["suggestions"]]
    assert _one("SELECT COUNT(*) FROM candidates WHERE email = %s", (email,))[0] == 0

    def apply():
        return client.post("/api/resume/upload", data={
            "file": (_resume("Meera Iyer", email), "Meera_Iyer_Resume.docx"),
            "job_id": "any", "name": "Meera Iyer", "email": email,
            "privacy_notice_version": PRIVACY_NOTICE_VERSION,
        }, content_type="multipart/form-data")

    response = apply()
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["selected_job"] is None
    candidate_id = response.get_json()["data"]["candidate_id"]
    again = apply()
    assert again.status_code == 409 and "choose a role" in again.get_json()["message"]

    # Past the route's own check, as in a race, the insert refuses a second one too.
    import candidate_db
    with pytest.raises(candidate_db.DuplicateApplicationError):
        candidate_db.insert_pending_application("Meera Iyer", email, "", "x.docx", None)

    # Once the resume is analysed, the team gets role suggestions without asking.
    drain("resume_analysis")
    drain("candidate_match")
    row = _one("SELECT applied_job_id, best_match_job_id, status FROM candidates WHERE id = %s", (candidate_id,))
    assert row["applied_job_id"] is None and row["status"] == "applied"
    assert row["best_match_job_id"] is not None
    assert _one("SELECT COUNT(*) FROM candidate_job_matches WHERE candidate_id = %s AND job_id = %s",
                (candidate_id, flow["job_id"]))[0] == 1
