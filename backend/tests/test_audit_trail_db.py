"""Every privileged action writes exactly one audit entry, on a real PostgreSQL (#71).

Skipped unless HIRESENSE_TEST_DATABASE_URL (an owner, for set-up and clean-up)
and HIRESENSE_TEST_APP_DATABASE_URL (the runtime role the app uses) name a
database with the current schema; CI points both at its disposable database.
The tests touch only rows they create, and the database's name must end in
_ci or _test.

Each action goes through the HTTP API as a signed-in staff member, and the
test reads the audit_log rows it added: exactly one, naming the actor, the
action and the entity, with what changed and never a password or a link token.
"""

import io
import json
import os
import re
import secrets
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg2
import psycopg2.extras
import pytest
from docx import Document
from werkzeug.security import generate_password_hash

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)

DOMAIN = "audit-trail.invalid"
PASSWORD = "audit-trail-test-password"
QUESTIONS = {
    "mcq_questions": [
        {"id": 11, "question": "Which keyword defines a function in Python?",
         "options": ["func", "def", "lambda", "fn"], "correct_answer": "def", "correct_index": 1},
    ],
    "psychometric_scenarios": [],
    "coding_problem": None,
}


@contextmanager
def _connect():
    connection = psycopg2.connect(OWNER_URL, cursor_factory=psycopg2.extras.RealDictCursor)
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


def _clean(first_entry):
    _sql("DELETE FROM audit_log WHERE id >= %s", (first_entry,))
    _sql(
        "DELETE FROM background_tasks WHERE created_by IN "
        "(SELECT id FROM users WHERE email LIKE %s)",
        (f"%@{DOMAIN}",),
    )
    _sql("DELETE FROM custom_question_bank WHERE original_filename LIKE 'audit-trail-%%'")
    _sql("DELETE FROM email_logs WHERE recipient_email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM job_descriptions WHERE title LIKE 'Audit trail %%'")
    _sql("DELETE FROM sectors WHERE name LIKE 'Audit trail %%'")


def _docx(*lines):
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def world(monkeypatch, tmp_path):
    name = _sql("SELECT current_database() AS name")[0]["name"]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")

    monkeypatch.setenv("DATABASE_URL", APP_URL)
    monkeypatch.setenv("DEMO_MODE", "true")  # email is recorded in email_logs, never sent
    monkeypatch.setenv("FRONTEND_URL", "https://hiresense.invalid")
    monkeypatch.setenv("UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    import app as app_module
    import db_config

    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    flask_app = app_module.app
    monkeypatch.setitem(flask_app.config, "UPLOAD_FOLDER", str(tmp_path))
    monkeypatch.setitem(flask_app.config, "JWT_SKIP_USER_VERSION_CHECK", False)
    for limiter in flask_app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)

    first_entry = _sql("SELECT COALESCE(MAX(id), 0) + 1 AS next FROM audit_log")[0]["next"]
    _clean(first_entry)
    suffix = secrets.token_hex(3)
    sector = _sql(
        "INSERT INTO sectors (name) VALUES (%s) RETURNING id", (f"Audit trail {suffix}",)
    )[0]["id"]
    job = _sql(
        "INSERT INTO job_descriptions (title, sector_id, required_skills, status) "
        "VALUES (%s, %s, %s, 'active') RETURNING id",
        (f"Audit trail analyst {suffix}", sector, json.dumps(["SQL", "Python"])),
    )[0]["id"]
    users = {}
    password_hash = generate_password_hash(PASSWORD)
    for key, role in (("admin", "admin"), ("interviewer", "interviewer"), ("proctor", "proctor")):
        users[key] = _sql(
            "INSERT INTO users (email, password_hash, role, name) VALUES (%s, %s, %s, %s) "
            "RETURNING id",
            (f"{key}-{suffix}@{DOMAIN}", password_hash, role, key.title()),
        )[0]["id"]

    client = flask_app.test_client()
    tokens = {}

    def headers(key):
        if key not in tokens:
            response = client.post(
                "/api/auth/login", json={"email": f"{key}-{suffix}@{DOMAIN}", "password": PASSWORD}
            )
            assert response.status_code == 200, response.get_json()
            tokens[key] = {"Authorization": f"Bearer {response.get_json()['data']['access_token']}"}
        return tokens[key]

    last_seen = [first_entry - 1]

    def new_entries():
        """The audit entries added since the previous call."""
        rows = _sql(
            "SELECT id, user_id, user_email, action, entity_type, entity_id, details, ip_address, "
            "details::text AS raw FROM audit_log WHERE id > %s ORDER BY id",
            (last_seen[0],),
        )
        if rows:
            last_seen[0] = rows[-1]["id"]
        return rows

    def only_entry(action, entity_type, entity_id, actor):
        """The one entry the last step added, after checking what it names."""
        entries = new_entries()
        assert [entry["action"] for entry in entries] == [action], entries
        (entry,) = entries
        assert (entry["entity_type"], entry["entity_id"]) == (entity_type, entity_id)
        assert entry["user_id"] == users[actor]
        assert entry["user_email"] == f"{actor}-{suffix}@{DOMAIN}"
        assert entry["ip_address"] == "127.0.0.1"
        assert entry["details"]["user_agent"].startswith("Werkzeug/")
        assert PASSWORD not in entry["raw"]
        return entry

    def candidate(status="applied"):
        return _sql(
            "INSERT INTO candidates (name, email, phone, resume_path, sector_id, applied_job_id, "
            "status) VALUES ('Mira Shah', %s, '+91 90000 00000', '/dev/null', %s, %s, %s) "
            "RETURNING id",
            (f"mira-{secrets.token_hex(4)}@{DOMAIN}", sector, job, status),
        )[0]["id"]

    yield {
        "client": client,
        "headers": headers,
        "users": users,
        "suffix": suffix,
        "sector": sector,
        "job": job,
        "new_entries": new_entries,
        "only_entry": only_entry,
        "candidate": candidate,
    }

    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _clean(first_entry)


def test_staff_account_changes_are_audited_once_each(world, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")  # staff accounts are read-only in the demo
    client, admin, entry = world["client"], world["headers"]("admin"), world["only_entry"]
    email = f"new-reviewer-{world['suffix']}@{DOMAIN}"

    response = client.post("/api/admin/users", headers=admin, json={
        "name": "New Reviewer", "email": email, "password": PASSWORD, "role": "interviewer",
    })
    assert response.status_code == 201, response.get_json()
    user_id = response.get_json()["data"]["id"]
    created = entry("create_user", "user", user_id, "admin")
    assert created["details"]["email"] == email and created["details"]["role"] == "interviewer"

    assert client.put(f"/api/admin/users/{user_id}", headers=admin,
                      json={"name": "Renamed Reviewer"}).status_code == 200
    assert entry("update_user", "user", user_id, "admin")["details"]["changes"] == {
        "name": {"from": "New Reviewer", "to": "Renamed Reviewer"},
    }

    assert client.put(f"/api/admin/users/{user_id}", headers=admin,
                      json={"role": "recruiter", "sector_id": world["sector"]}).status_code == 200
    assert entry("change_user_role", "user", user_id, "admin")["details"]["changes"] == {
        "role": {"from": "interviewer", "to": "recruiter"},
        "sector_id": {"from": None, "to": world["sector"]},
    }

    new_password = "a-different-password-123"
    assert client.put(f"/api/admin/users/{user_id}", headers=admin,
                      json={"password": new_password}).status_code == 200
    changed = entry("update_user", "user", user_id, "admin")
    assert changed["details"]["changes"] == {"password": "changed"}
    assert new_password not in changed["raw"]

    # Saving the same name again changes nothing and adds no entry.
    assert client.put(f"/api/admin/users/{user_id}", headers=admin,
                      json={"name": "Renamed Reviewer"}).status_code == 200
    assert world["new_entries"]() == []

    assert client.delete(f"/api/admin/users/{user_id}", headers=admin).status_code == 200
    deleted = entry("delete_user", "user", user_id, "admin")
    assert deleted["details"]["email"] == email


def test_a_deleted_staff_members_entries_stay_with_their_email(world, monkeypatch):
    client, entry = world["client"], world["only_entry"]
    applicant = world["candidate"]()
    assert client.post(f"/api/interviewer/candidates/{applicant}/reject",
                       headers=world["headers"]("interviewer"), json={}).status_code == 200
    rejection = entry("reject_candidate", "candidate", applicant, "interviewer")

    monkeypatch.setenv("DEMO_MODE", "false")
    interviewer = world["users"]["interviewer"]
    assert client.delete(f"/api/admin/users/{interviewer}",
                         headers=world["headers"]("admin")).status_code == 200
    kept = _sql("SELECT user_id, user_email, action FROM audit_log WHERE id = %s",
                (rejection["id"],))[0]
    assert kept == {
        "user_id": None, "user_email": rejection["user_email"], "action": "reject_candidate",
    }


def test_candidate_changes_are_audited_once_each_without_contact_details(world):
    client, admin, entry = world["client"], world["headers"]("admin"), world["only_entry"]
    candidate_id = world["candidate"]()

    assert client.put(f"/api/admin/candidates/{candidate_id}", headers=admin, json={
        "status": "under_review", "phone": "+91 91111 11111",
    }).status_code == 200
    updated = entry("update_candidate", "candidate", candidate_id, "admin")
    assert updated["details"]["changes"] == {
        "status": {"from": "applied", "to": "under_review"}, "phone": "changed",
    }
    assert "91111" not in updated["raw"] and "90000" not in updated["raw"]

    assert client.post(f"/api/admin/reset-candidate-status/{candidate_id}",
                       headers=admin).status_code == 200
    assert entry("reset_candidate", "candidate", candidate_id, "admin")["details"]["changes"] == {
        "status": {"from": "under_review", "to": "applied"},
    }

    assert client.delete(f"/api/admin/candidates/{candidate_id}", headers=admin).status_code == 200
    deleted = entry("delete_candidate", "candidate", candidate_id, "admin")
    assert deleted["details"]["applied_job_id"] == world["job"]
    assert "Mira" not in deleted["raw"] and DOMAIN not in deleted["raw"]


def test_uploads_and_question_banks_are_audited_once_each(world):
    client, admin, entry = world["client"], world["headers"]("admin"), world["only_entry"]

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("kabir.docx", _docx("Kabir Rao", f"kabir@{DOMAIN}", "Skills: SQL"))
    archive.seek(0)
    response = client.post("/api/admin/bulk-upload", headers=admin, data={
        "job_id": str(world["job"]), "file": (archive, "audit-trail-batch.zip"),
    }, content_type="multipart/form-data")
    assert response.status_code == 202, response.get_json()
    task_id = response.get_json()["data"]["task"]["id"]
    bulk = entry("bulk_upload", "background_task", task_id, "admin")
    assert (bulk["details"]["job_id"], bulk["details"]["resume_files"]) == (world["job"], 1)

    response = client.post("/api/admin/question-bank/upload", headers=admin, data={
        "file": (io.BytesIO(_docx("1. What is SQL?")), "audit-trail-questions.docx"),
    }, content_type="multipart/form-data")
    assert response.status_code == 202, response.get_json()
    task_id = response.get_json()["data"]["task"]["id"]
    assert entry("upload_question_bank", "background_task", task_id, "admin")["details"][
        "filename"] == "audit-trail-questions.docx"

    bank = _sql(
        "INSERT INTO custom_question_bank (original_filename, file_path, questions_text, "
        "parsed_questions, uploaded_by) VALUES ('audit-trail-bank.pdf', '/dev/null', 'Q', %s, %s) "
        "RETURNING id",
        (psycopg2.extras.Json([{"question": "Q"}]), world["users"]["admin"]),
    )[0]["id"]
    assert client.patch(f"/api/admin/question-bank/{bank}/toggle", headers=admin).status_code == 200
    assert entry("toggle_question_bank", "question_bank", bank, "admin")["details"]["changes"] == {
        "is_active": {"from": True, "to": False},
    }
    assert client.delete(f"/api/admin/question-bank/{bank}", headers=admin).status_code == 200
    deleted = entry("delete_question_bank", "question_bank", bank, "admin")
    assert (deleted["details"]["filename"], deleted["details"]["questions"]) == (
        "audit-trail-bank.pdf", 1,
    )


def test_hiring_steps_are_audited_once_each(world):
    import assessment_db

    client, entry = world["client"], world["only_entry"]
    interviewer, proctor = world["headers"]("interviewer"), world["headers"]("proctor")

    # Scheduling: one entry, and the link's token never reaches the trail.
    candidate_id = world["candidate"]()
    when = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    response = client.post(f"/api/interviewer/candidates/{candidate_id}/schedule",
                           headers=interviewer,
                           json={"scheduled_time": when, "is_technical_role": False})
    assert response.status_code == 201, response.get_json()
    schedule_id = response.get_json()["data"]["scheduled_assessment_id"]
    token = response.get_json()["data"]["assessment_link"].split("#token=", 1)[1]
    scheduled = entry("schedule_assessment", "scheduled_assessment", schedule_id, "interviewer")
    assert scheduled["details"]["candidate_id"] == candidate_id
    assert scheduled["details"]["changes"] == {
        "candidate_status": {"from": "applied", "to": "under_review"},
    }
    assert token not in scheduled["raw"]

    # The proctor's claim, once: claiming it again changes nothing.
    claim = {"scheduled_assessment_id": schedule_id}
    assert client.post("/api/proctor/assign-assessment", headers=proctor, json=claim).status_code == 200
    assert entry("claim_assessment", "scheduled_assessment", schedule_id, "proctor")["details"][
        "changes"] == {"proctor_id": {"from": None, "to": world["users"]["proctor"]}}
    assert client.post("/api/proctor/assign-assessment", headers=proctor, json=claim).status_code == 200
    assert world["new_entries"]() == []

    # A completed session: the proctor's verdict, then the hiring decision.
    _sql("UPDATE scheduled_assessments SET status = 'in_progress' WHERE id = %s", (schedule_id,))
    assessment_id = _sql(
        "INSERT INTO assessments (candidate_id, job_id, scheduled_assessment_id, status, "
        "started_at, questions_data) VALUES (%s, %s, %s, 'in_progress', "
        "CURRENT_TIMESTAMP - INTERVAL '20 minutes', %s) RETURNING id",
        (candidate_id, world["job"], schedule_id, psycopg2.extras.Json(QUESTIONS)),
    )[0]["id"]
    assessment_db.finalize_assessment(assessment_id)
    world["new_entries"]()  # finishing is the candidate's doing, not a staff action

    verdict = f"/api/proctor/assessments/{assessment_id}/verdict"
    assert client.put(verdict, headers=proctor, json={"verdict": "clear"}).status_code == 200
    entry("record_proctoring_verdict", "assessment", assessment_id, "proctor")

    decision = f"/api/interviewer/assessments/{assessment_id}/final-decision"
    body = {"decision": "hire", "rationale": "Clear and correct answers."}
    assert client.post(decision, headers=interviewer, json=body).status_code == 200
    decided = entry("final_decision", "assessment", assessment_id, "interviewer")
    assert decided["details"]["changes"]["final_decision"] == {"from": None, "to": "Hire"}
    assert decided["details"]["changes"]["candidate_status"]["to"] == "hired"
    # The same decision again is a retry: nothing changes, nothing is added.
    assert client.post(decision, headers=interviewer, json=body).status_code == 200
    assert world["new_entries"]() == []

    # Rejecting an applicant at resume review.
    applicant = world["candidate"]()
    assert client.post(f"/api/interviewer/candidates/{applicant}/reject",
                       headers=interviewer, json={"reason": "Not a fit"}).status_code == 200
    assert entry("reject_candidate", "candidate", applicant, "interviewer")["details"][
        "changes"] == {"status": {"from": "applied", "to": "rejected"}}


def test_jobs_sectors_and_task_retries_are_audited_once_each(world):
    client, admin, entry = world["client"], world["headers"]("admin"), world["only_entry"]

    response = client.post("/api/jobs/sectors", headers=admin,
                           json={"name": f"Audit trail sales {world['suffix']}"})
    assert response.status_code == 201
    sector_id = response.get_json()["data"]["id"]
    entry("create_sector", "sector", sector_id, "admin")
    assert client.put(f"/api/jobs/sectors/{sector_id}", headers=admin,
                      json={"description": "Field sales"}).status_code == 200
    assert entry("update_sector", "sector", sector_id, "admin")["details"]["changes"] == {
        "description": "changed",
    }

    assert client.put(f"/api/jobs/postings/{world['job']}", headers=admin,
                      json={"status": "paused"}).status_code == 200
    assert entry("update_job_posting", "job_posting", world["job"], "admin")["details"][
        "changes"] == {"status": {"from": "active", "to": "paused"}}

    task = _sql(
        "INSERT INTO background_tasks (kind, priority, max_attempts, status, attempts, payload, "
        "created_by, result, finished_at) VALUES ('resume_analysis', 3, 3, 'failed', 3, "
        "'{}'::jsonb, %s, '{\"error\": \"provider down\"}'::jsonb, CURRENT_TIMESTAMP) "
        "RETURNING id",
        (world["users"]["admin"],),
    )[0]["id"]
    assert client.post(f"/api/admin/tasks/{task}/retry", headers=admin).status_code == 200
    entry("retry_task", "background_task", task, "admin")


def test_the_trail_cannot_be_changed_through_the_api(world):
    client, admin = world["client"], world["headers"]("admin")
    client.post("/api/jobs/sectors", headers=admin,
                json={"name": f"Audit trail ops {world['suffix']}"})
    (entry,) = world["new_entries"]()

    for method in ("post", "put", "patch", "delete"):
        for path in ("/api/admin/audit-log", f"/api/admin/audit-log/{entry['id']}",
                     "/api/jobs/audit-log"):
            response = getattr(client, method)(path, headers=admin, json={"action": "edited"})
            assert response.status_code in (404, 405), (method, path, response.status_code)
    stored = _sql("SELECT action, details::text AS raw FROM audit_log WHERE id = %s",
                  (entry["id"],))[0]
    assert stored == {"action": "create_sector", "raw": entry["raw"]}
    assert world["new_entries"]() == []


def test_admins_filter_and_page_the_trail(world, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")  # the demo hides who acted and from where
    client, admin = world["client"], world["headers"]("admin")
    names = [f"Audit trail page {index} {world['suffix']}" for index in range(3)]
    for name in names:
        assert client.post("/api/jobs/sectors", headers=admin, json={"name": name}).status_code == 201
    created = world["new_entries"]()
    actor = f"admin-{world['suffix']}"

    def trail(**params):
        response = client.get("/api/admin/audit-log", headers=admin, query_string=params)
        assert response.status_code == 200, response.get_json()
        return response.get_json()["data"]

    first = trail(action="create_sector", actor=actor, limit=2)
    assert [item["details"]["name"] for item in first["entries"]] == names[:0:-1]
    assert first["next_before"] == first["entries"][-1]["id"]
    assert "create_sector" in first["actions"] and "sector" in first["entity_types"]
    assert first["entries"][0]["user_agent"].startswith("Werkzeug/")
    assert "user_agent" not in first["entries"][0]["details"]
    second = trail(action="create_sector", actor=actor, limit=2, before=first["next_before"])
    assert [item["details"]["name"] for item in second["entries"]] == names[:1]
    assert second["next_before"] is None

    one = trail(entity_type="sector", entity_id=created[1]["entity_id"])
    assert [item["id"] for item in one["entries"]] == [created[1]["id"]]
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert trail(actor=actor, since=future)["entries"] == []
    assert len(trail(actor=actor, until=future)["entries"]) == 3

    for bad in ({"limit": "0"}, {"before": "x"}, {"since": "2026-12-16T00:00:00"}):
        assert client.get("/api/admin/audit-log", headers=admin,
                          query_string=bad).status_code == 400, bad
    assert client.get("/api/admin/audit-log",
                      headers=world["headers"]("interviewer")).status_code == 403

    # A demo visitor cannot find out a hidden email by searching for it either.
    monkeypatch.setenv("DEMO_MODE", "true")
    assert trail(action="create_sector", actor=actor)["entries"] == []
    assert trail(action="create_sector", limit=1)["entries"][0]["user_email"] == "Hidden in the demo"
