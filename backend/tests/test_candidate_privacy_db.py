"""Retention, consent, export and erase on a real PostgreSQL (#81).

Skipped unless HIRESENSE_TEST_DATABASE_URL (an owner, for set-up and clean-up)
and HIRESENSE_TEST_APP_DATABASE_URL (the runtime role the app uses) name a
database with the current schema; CI points both at its disposable database.
The tests touch only rows they create, and the database's name must end in
_ci or _test. Retention runs with the clock frozen at the test's start, and
the rows it should keep are a day on the safe side of each period.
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

from privacy_settings import PRIVACY_NOTICE_VERSION

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)

DOMAIN = "candidate-privacy.invalid"
PASSWORD = "candidate-privacy-test-password"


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
        "DELETE FROM background_tasks WHERE subject_type = 'candidate' AND subject_id IN "
        "(SELECT id FROM candidates WHERE email LIKE %s)",
        (f"%@{DOMAIN}",),
    )
    _sql("DELETE FROM email_logs WHERE recipient_email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM job_descriptions WHERE title LIKE 'Privacy %%'")
    _sql("DELETE FROM sectors WHERE name LIKE 'Privacy %%'")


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
    monkeypatch.setenv("DEMO_MODE", "true")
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
    sector = _sql("INSERT INTO sectors (name) VALUES (%s) RETURNING id", (f"Privacy {suffix}",))[0]["id"]
    jobs = [
        _sql(
            "INSERT INTO job_descriptions (title, sector_id, required_skills, status) "
            "VALUES (%s, %s, %s, 'active') RETURNING id",
            (f"Privacy {title} {suffix}", sector, json.dumps(["SQL"])),
        )[0]["id"]
        for title in ("analyst", "engineer")
    ]
    users = {}
    password_hash = generate_password_hash(PASSWORD)
    for key, role in (("admin", "admin"), ("interviewer", "interviewer")):
        users[key] = _sql(
            "INSERT INTO users (email, password_hash, role, name) VALUES (%s, %s, %s, %s) RETURNING id",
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

    def upload(relative, content=b"file"):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def candidate(email, *, status="applied", changed_days_ago=0, resume=None, job=0, now=None):
        moment = (now or datetime.now(timezone.utc)) - timedelta(days=changed_days_ago)
        return _sql(
            "INSERT INTO candidates (name, email, phone, resume_path, sector_id, applied_job_id, "
            "status, created_at, updated_at) VALUES ('Mira Shah', %s, '+91 90000 00000', %s, %s, %s, "
            "%s, %s, %s) RETURNING id",
            (email, str(resume) if resume else "", sector, jobs[job], status, moment, moment),
        )[0]["id"]

    def assessment(candidate_id, screenshots=1):
        """A completed assessment with integrity events, ``screenshots`` of them with an image."""
        assessment_id = _sql(
            "INSERT INTO assessments (candidate_id, job_id, status, technical_score, "
            "psychometric_score, overall_score, completed_at) "
            "VALUES (%s, %s, 'completed', 80, 70, 76, CURRENT_TIMESTAMP) RETURNING id",
            (candidate_id, jobs[0]),
        )[0]["id"]
        files = []
        for index in range(screenshots + 1):
            stored = None
            if index < screenshots:
                filename = f"violation_{assessment_id}_{secrets.token_hex(4)}.jpg"
                files.append(upload(f"violations/{filename}", b"\xff\xd8 screenshot"))
                stored = f"/uploads/violations/{filename}"
            _sql(
                "INSERT INTO proctoring_violations (assessment_id, violation_type, description, "
                "severity, screenshot_path) VALUES (%s, 'tab_switch', 'Left the tab', 'medium', %s)",
                (assessment_id, stored),
            )
        return assessment_id, files

    yield {
        "client": client,
        "headers": headers,
        "users": users,
        "suffix": suffix,
        "jobs": jobs,
        "candidate": candidate,
        "assessment": assessment,
        "upload": upload,
        "first_entry": first_entry,
    }

    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _clean(first_entry)


def _entries(world, action):
    return _sql(
        "SELECT user_id, user_email, entity_type, entity_id, details, details::text AS raw "
        "FROM audit_log WHERE id >= %s AND action = %s ORDER BY id",
        (world["first_entry"], action),
    )


def _email(world, name):
    return f"{name}-{world['suffix']}@{DOMAIN}"


def test_screenshots_go_ninety_days_after_the_application_closed(world):
    from data_retention import purge_expired_evidence

    now = datetime.now(timezone.utc)
    expired = world["candidate"](_email(world, "hired"), status="hired", changed_days_ago=91, now=now)
    recent = world["candidate"](_email(world, "rejected"), status="rejected", changed_days_ago=89, now=now)
    undecided = world["candidate"](_email(world, "waiting"), status="completed", changed_days_ago=400, now=now)
    expired_assessment, expired_files = world["assessment"](expired, screenshots=2)
    _, recent_files = world["assessment"](recent)
    _, undecided_files = world["assessment"](undecided)

    # One screenshot per batch, so the purge loops and writes an entry per batch.
    assert purge_expired_evidence(90, now=now, batch_size=1) == 2

    assert [path.exists() for path in expired_files] == [False, False]
    assert all(path.exists() for path in recent_files + undecided_files)
    events = _sql(
        "SELECT COUNT(*) AS events, COUNT(screenshot_path) AS images FROM proctoring_violations "
        "WHERE assessment_id = %s",
        (expired_assessment,),
    )[0]
    assert events == {"events": 3, "images": 0}  # the events stay, without their images
    entries = _entries(world, "purge_evidence")
    assert [entry["details"]["assessment_ids"] for entry in entries] == [[expired_assessment]] * 2
    assert all(entry["user_id"] is None and entry["details"]["retention_days"] == 90 for entry in entries)
    # A second run finds nothing more, and 0 days keeps everything.
    assert purge_expired_evidence(90, now=now) == 0
    assert purge_expired_evidence(0, now=now + timedelta(days=9999)) == 0


def test_resumes_go_a_year_after_the_application_last_changed(world):
    from data_retention import purge_expired_resumes

    now = datetime.now(timezone.utc)
    alone = world["upload"]("resumes/alone.pdf")
    shared = world["upload"]("resumes/shared.pdf")
    kept = world["upload"]("resumes/kept.pdf")
    old = world["candidate"](_email(world, "old"), changed_days_ago=366, resume=alone, now=now)
    old_match = world["candidate"](_email(world, "matched"), changed_days_ago=366, resume=shared, now=now)
    active_match = world["candidate"](_email(world, "matched"), changed_days_ago=10, resume=shared,
                                      job=1, now=now)
    recent = world["candidate"](_email(world, "recent"), changed_days_ago=364, resume=kept, now=now)

    assert purge_expired_resumes(365, now=now) == 2

    paths = {row["id"]: row["resume_path"] for row in _sql(
        "SELECT id, resume_path FROM candidates WHERE id = ANY(%s)", ([old, old_match, active_match, recent],),
    )}
    assert paths == {old: "", old_match: "", active_match: str(shared), recent: str(kept)}
    # A file another, newer application still uses stays until that one expires.
    assert (alone.exists(), shared.exists(), kept.exists()) == (False, True, True)
    (entry,) = _entries(world, "purge_resumes")
    assert entry["details"] == {"retention_days": 365, "files": 1, "candidate_ids": [old, old_match]}
    # Purging is not activity: the applications' clocks did not restart.
    changed = _sql("SELECT updated_at FROM candidates WHERE id = %s", (old,))[0]["updated_at"]
    assert changed < now - timedelta(days=365)


def test_run_retention_uses_the_configured_periods(world, monkeypatch):
    from data_retention import run_retention

    now = datetime.now(timezone.utc)
    resume = world["upload"]("resumes/configured.pdf")
    world["candidate"](_email(world, "configured"), status="rejected", changed_days_ago=40,
                       resume=resume, now=now)
    monkeypatch.setenv("RETENTION_EVIDENCE_DAYS", "0")
    monkeypatch.setenv("RETENTION_RESUME_DAYS", "30")

    assert run_retention(now=now) == {"screenshots": 0, "resumes": 1}
    assert not resume.exists()


def _apply(world, email, job):
    response = world["client"].post("/api/resume/upload", data={
        "file": (io.BytesIO(_docx("Mira Shah", email, "Skills: SQL")), "Mira_Shah_CV.docx"),
        "job_id": str(world["jobs"][job]), "name": "Mira Shah", "email": email,
        "privacy_notice_version": PRIVACY_NOTICE_VERSION,
    }, content_type="multipart/form-data")
    assert response.status_code == 200, response.get_json()
    return response.get_json()["data"]["candidate_id"]


def test_an_admin_exports_and_then_erases_everything_about_one_person(world):
    client, admin = world["client"], world["headers"]("admin")
    email = _email(world, "mira")
    first = _apply(world, email, 0)
    second = _apply(world, email.upper(), 1)  # the same person, whatever the case
    assessment_id, screenshots = world["assessment"](first)
    _sql(
        "INSERT INTO mcq_responses (assessment_id, question_id, selected_answer, is_correct) "
        "VALUES (%s, 11, 'def', true)",
        (assessment_id,),
    )
    _sql(
        "INSERT INTO email_logs (recipient_email, recipient_name, email_type, subject) "
        "VALUES (%s, 'Mira Shah', 'assessment_invitation', 'Your assessment')",
        (email,),
    )
    other = _apply(world, _email(world, "someone-else"), 0)
    # A bulk upload's results name the person a file turned out to be.
    imported = _sql(
        "INSERT INTO background_tasks (kind, status, payload, result, finished_at) "
        "VALUES ('resume_import', 'succeeded', %s, %s, CURRENT_TIMESTAMP) RETURNING id",
        (json.dumps({"filename": "mira_shah_cv.pdf"}),
         json.dumps({"filename": "mira_shah_cv.pdf", "status": "duplicate", "name": "Mira Shah",
                     "email": email, "candidate_id": first, "match_score": 0})),
    )[0]["id"]
    resumes = {
        row["id"]: row["resume_path"]
        for row in _sql("SELECT id, resume_path FROM candidates WHERE id = ANY(%s)", ([first, second, other],))
    }

    summary = client.get(f"/api/admin/candidates/{second}/privacy", headers=admin)
    assert summary.status_code == 200, summary.get_json()
    data = summary.get_json()["data"]
    assert data["email"] == email
    assert [app["id"] for app in data["applications"]] == [first, second]
    assert (data["assessments"], data["screenshots"], data["emails"]) == (1, 1, 1)
    assert [record["notice_version"] for record in data["consent"]] == [PRIVACY_NOTICE_VERSION] * 2

    exported = client.get(f"/api/admin/candidates/{first}/export", headers=admin)
    assert exported.status_code == 200
    assert exported.headers["Content-Type"] == "application/zip"
    assert exported.headers["Cache-Control"] == "no-store"
    bundle = zipfile.ZipFile(io.BytesIO(exported.data))
    names = set(bundle.namelist())
    payload = json.loads(bundle.read("data.json"))
    assert [app["id"] for app in payload["applications"]] == [first, second]
    assert {app["resume_file"] for app in payload["applications"]} <= names
    (assessment,) = payload["assessments"]
    assert assessment["answers"]["multiple_choice"][0]["selected_answer"] == "def"
    event_files = [event["screenshot_file"] for event in assessment["integrity_events"]]
    assert event_files[0] in names and event_files[1] is None
    assert payload["emails"] == [{
        "type": "assessment_invitation", "subject": "Your assessment", "status": "sent",
        "sent_at": payload["emails"][0]["sent_at"],
    }]
    assert [record["notice_version"] for record in payload["consent"]] == [PRIVACY_NOTICE_VERSION] * 2
    assert "README.txt" in names
    everything = json.dumps(payload)
    assert _email(world, "someone-else") not in everything
    assert "admin-" not in everything  # staff are not named
    (export_entry,) = _entries(world, "export_candidate_data")
    assert (export_entry["entity_id"], export_entry["user_id"]) == (first, world["users"]["admin"])
    assert export_entry["details"].pop("user_agent").startswith("Werkzeug/")
    assert export_entry["details"] == {"applications": 2, "assessments": 1, "files": 3}

    # Erasing needs the person's email typed back, and only an admin may do it.
    assert client.post(f"/api/admin/candidates/{first}/erase", headers=world["headers"]("interviewer"),
                       json={"confirm_email": email}).status_code == 403
    refused = client.post(f"/api/admin/candidates/{first}/erase", headers=admin,
                          json={"confirm_email": _email(world, "someone-else")})
    assert refused.status_code == 400
    assert refused.get_json()["message"] == "Type the candidate's email address to confirm."
    assert _sql("SELECT COUNT(*) AS n FROM candidates WHERE id = ANY(%s)", ([first, second],))[0]["n"] == 2

    erased = client.post(f"/api/admin/candidates/{first}/erase", headers=admin,
                         json={"confirm_email": f"  {email.upper()} "})
    assert erased.status_code == 200, erased.get_json()
    assert erased.get_json()["data"] == {
        "application_ids": [first, second], "statuses": ["applied"], "assessments": 1,
        "resume_files": 2, "screenshots": 1, "email_logs": 1,
        "import_results": 1, "audit_entries_anonymized": 2,
    }
    assert _sql("SELECT id FROM candidates WHERE id = ANY(%s)", ([first, second, other],)) == [{"id": other}]
    assert _sql("SELECT COUNT(*) AS n FROM assessments WHERE id = %s", (assessment_id,))[0]["n"] == 0
    assert _sql("SELECT COUNT(*) AS n FROM email_logs WHERE lower(recipient_email) = %s",
                (email,))[0]["n"] == 0
    assert not os.path.exists(resumes[first]) and not os.path.exists(resumes[second])
    assert os.path.exists(resumes[other])
    assert not any(path.exists() for path in screenshots)
    # The tombstone says who erased which records, without the person.
    (tombstone,) = _entries(world, "erase_candidate")
    assert (tombstone["entity_id"], tombstone["user_id"]) == (first, world["users"]["admin"])
    assert email not in tombstone["raw"].lower() and "Mira" not in tombstone["raw"]
    # Consent records stay as proof of what was agreed; they never named the
    # person, and no longer say where they agreed from.
    consents = _sql("SELECT ip_address, details FROM audit_log WHERE id >= %s "
                    "AND action = 'give_consent' AND entity_id = ANY(%s) ORDER BY id",
                    (world["first_entry"], [first, second]))
    assert [row["ip_address"] for row in consents] == [None, None]
    assert [row["details"] for row in consents] == [{
        "actor": "candidate", "notice_version": PRIVACY_NOTICE_VERSION,
        "purposes": ["application_review", "ai_assisted_screening", "proctored_assessment", "hiring_emails"],
    }] * 2
    # The other applicant's consent keeps its address; staff entries are untouched.
    (kept,) = _sql("SELECT ip_address FROM audit_log WHERE id >= %s AND action = 'give_consent' "
                   "AND entity_id = %s", (world["first_entry"], other))
    assert kept["ip_address"] == "127.0.0.1"
    assert _entries(world, "export_candidate_data")[0]["details"]["user_agent"].startswith("Werkzeug/")
    (task,) = _sql("SELECT payload, result FROM background_tasks WHERE id = %s", (imported,))
    assert task["payload"] == {"filename": "(erased)"}
    assert task["result"] == {"filename": "(erased)", "status": "duplicate", "name": None,
                              "email": None, "candidate_id": first, "match_score": 0}
    _sql("DELETE FROM background_tasks WHERE id = %s", (imported,))
    assert client.get(f"/api/admin/candidates/{first}/privacy", headers=admin).status_code == 404
    assert client.post(f"/api/admin/candidates/{first}/erase", headers=admin,
                       json={"confirm_email": email}).status_code == 404
