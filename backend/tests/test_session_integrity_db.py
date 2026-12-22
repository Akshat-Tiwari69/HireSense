"""Integrity evidence for reviewers and proctor verdicts (#66) against a real PostgreSQL.

Skipped unless HIRESENSE_TEST_DATABASE_URL names a database with the current
schema; CI points it at its disposable database. The tests only touch rows they
create, but the database's name must still end in _ci or _test.
"""

import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime

import psycopg2
import psycopg2.extras
import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import assessment_db
import interviewer_routes
import proctor_routes
import session_integrity
from json_provider import IsoJSONProvider

DATABASE_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set HIRESENSE_TEST_DATABASE_URL to run the integrity tests"
)

DOMAIN = "integrity-tests.invalid"
QUESTIONS = {
    "mcq_questions": [
        {"id": 11, "question": "Which keyword defines a function in Python?",
         "options": ["func", "def", "lambda", "fn"], "correct_answer": "def", "correct_index": 1},
    ],
    "psychometric_scenarios": [],
    "coding_problem": None,
}
IMAGE = b"\xff\xd8\xff\xe0 not really a jpeg"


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
    _sql(
        "DELETE FROM audit_log WHERE user_id IN (SELECT id FROM users WHERE email LIKE %s)",
        (f"%@{DOMAIN}",),
    )
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM job_descriptions WHERE title LIKE 'Integrity tests %%'")
    _sql("DELETE FROM sectors WHERE name LIKE 'Integrity tests %%'")


@pytest.fixture
def world(monkeypatch, tmp_path):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    for module in (assessment_db, interviewer_routes, session_integrity):
        monkeypatch.setattr(module, "db_connection", _connect)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: psycopg2.connect(DATABASE_URL))
    monkeypatch.setattr(proctor_routes, "return_connection", lambda connection: connection.close())
    _clean()

    suffix = secrets.token_hex(4)
    sector_a, sector_b = (
        _sql(
            "INSERT INTO sectors (name) VALUES (%s) RETURNING id",
            (f"Integrity tests {label} {suffix}",),
        )[0][0]
        for label in ("A", "B")
    )
    job = _sql(
        "INSERT INTO job_descriptions (title, sector_id) VALUES (%s, %s) RETURNING id",
        (f"Integrity tests analyst {suffix}", sector_a),
    )[0][0]

    users = {}
    for key, role, sector in (
        ("interviewer", "interviewer", None),
        ("other_interviewer", "interviewer", None),
        ("recruiter", "recruiter", sector_a),
        ("recruiter_b", "recruiter", sector_b),
        ("sector_admin", "sector_admin", sector_a),
        ("proctor", "proctor", None),
        ("other_proctor", "proctor", None),
        ("admin", "admin", None),
    ):
        users[key] = _sql(
            "INSERT INTO users (email, password_hash, role, name, sector_id) "
            "VALUES (%s, 'x', %s, %s, %s) RETURNING id",
            (f"{key}-{suffix}@{DOMAIN}", role, key.replace("_", " ").title(), sector),
        )[0][0]

    app = Flask(__name__)
    app.config.update(
        JWT_SECRET_KEY="test-secret-key-that-is-long-enough",
        TESTING=True,
        UPLOAD_FOLDER=str(tmp_path),
    )
    app.json = IsoJSONProvider(app)
    JWTManager(app)
    app.register_blueprint(interviewer_routes.interviewer_bp, url_prefix="/api/interviewer")
    app.register_blueprint(proctor_routes.proctor_bp, url_prefix="/api/proctor")
    (tmp_path / "violations").mkdir()

    def headers(key):
        role, sector = _sql("SELECT role, sector_id FROM users WHERE id = %s", (users[key],))[0]
        claims = {"role": role, "name": key}
        if sector is not None:
            claims["sector_id"] = sector
        with app.app_context():
            token = create_access_token(identity=str(users[key]), additional_claims=claims)
        return {"Authorization": f"Bearer {token}"}

    def assessment(reviewer="interviewer", *, proctor="proctor", sector=sector_a):
        """A running assessment assigned to ``reviewer`` and watched by ``proctor``."""
        candidate = _sql(
            "INSERT INTO candidates (name, email, phone, resume_path, sector_id, applied_job_id, status) "
            "VALUES ('Mira Shah', %s, '0', '/dev/null', %s, %s, 'under_review') RETURNING id",
            (f"candidate-{secrets.token_hex(4)}@{DOMAIN}", sector, job),
        )[0][0]
        schedule = _sql(
            "INSERT INTO scheduled_assessments (candidate_id, interviewer_id, proctor_id, "
            "scheduled_time, status, access_token_hash, is_technical_role, job_id) "
            "VALUES (%s, %s, %s, CURRENT_TIMESTAMP - INTERVAL '30 minutes', 'in_progress', %s, "
            "FALSE, %s) RETURNING id",
            (
                candidate, users[reviewer], users[proctor] if proctor else None,
                secrets.token_hex(32), job,
            ),
        )[0][0]
        assessment_id = _sql(
            "INSERT INTO assessments (candidate_id, job_id, scheduled_assessment_id, status, "
            "started_at, questions_data) "
            "VALUES (%s, %s, %s, 'in_progress', CURRENT_TIMESTAMP - INTERVAL '20 minutes', %s) "
            "RETURNING id",
            (candidate, job, schedule, psycopg2.extras.Json(QUESTIONS)),
        )[0][0]
        return assessment_id, candidate

    def event(assessment_id, violation_type, severity, minute, *, image=False):
        """An integrity event ``minute`` minutes into the session."""
        path = None
        if image:
            filename = f"violation_{assessment_id}_{secrets.token_hex(8)}.jpg"
            (tmp_path / "violations" / filename).write_bytes(IMAGE)
            path = f"/uploads/violations/{filename}"
        return _sql(
            "INSERT INTO proctoring_violations (assessment_id, violation_type, description, "
            "severity, screenshot_path, timestamp) "
            "SELECT %s, %s, %s, %s, %s, started_at + %s * INTERVAL '1 minute' "
            "FROM assessments WHERE id = %s RETURNING id",
            (
                assessment_id, violation_type, f"{violation_type} at minute {minute}",
                severity, path, minute, assessment_id,
            ),
        )[0][0]

    yield {
        "client": app.test_client(),
        "headers": headers,
        "assessment": assessment,
        "event": event,
        "users": users,
    }
    _clean()


def _verdict(world, assessment_id, body, who="proctor"):
    return world["client"].put(
        f"/api/proctor/assessments/{assessment_id}/verdict", json=body, headers=world["headers"](who)
    )


def _details(world, candidate_id, who="interviewer"):
    return world["client"].get(
        f"/api/interviewer/assessments/{candidate_id}", headers=world["headers"](who)
    )


def _audit(assessment_id):
    return _sql(
        "SELECT user_id, details, ip_address FROM audit_log "
        "WHERE action = 'record_proctoring_verdict' AND entity_type = 'assessment' "
        "AND entity_id = %s ORDER BY id",
        (assessment_id,),
    )


def test_the_assigned_proctor_records_a_verdict_and_every_change_is_audited(world):
    assessment_id, _candidate = world["assessment"]()
    assessment_db.finalize_assessment(assessment_id)

    first = _verdict(world, assessment_id, {
        "verdict": "review_needed", "notes": "  The candidate read from a sheet of paper.  ",
    })
    assert first.status_code == 200
    body = first.get_json()
    assert body["changed"] is True
    assert body["data"]["verdict"] == "review_needed"
    assert body["data"]["notes"] == "The candidate read from a sheet of paper."
    assert body["data"]["proctor_name"] == "Proctor"
    assert body["data"]["recorded_at"]

    second = _verdict(world, assessment_id, {"verdict": "clear"})
    assert second.status_code == 200
    assert second.get_json()["data"]["notes"] is None
    # Saving the same verdict again changes nothing and adds no audit entry.
    again = _verdict(world, assessment_id, {"verdict": "clear", "notes": ""})
    assert again.status_code == 200
    assert again.get_json()["changed"] is False

    entries = _audit(assessment_id)
    notes = "The candidate read from a sheet of paper."
    assert [row["user_id"] for row in entries] == [world["users"]["proctor"]] * 2
    assert [row["details"]["changes"] for row in entries] == [
        {"verdict": {"from": None, "to": "review_needed"}, "notes": {"from": None, "to": notes}},
        {"verdict": {"from": "review_needed", "to": "clear"}, "notes": {"from": notes, "to": None}},
    ]
    assert all(row["ip_address"] and row["details"]["user_agent"] for row in entries)

    log = world["client"].get(
        f"/api/proctor/assessments/{assessment_id}/violations", headers=world["headers"]("proctor")
    ).get_json()
    assert (log["assessment_status"], log["decision_recorded"]) == ("completed", False)
    assert log["verdict"]["verdict"] == "clear"
    completed = world["client"].get(
        "/api/proctor/completed-assessments", headers=world["headers"]("proctor")
    ).get_json()
    assert [(row["id"], row["verdict"]) for row in completed["data"]] == [(assessment_id, "clear")]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"verdict": "fine"},
        {"verdict": "integrity_concern"},
        {"verdict": "review_needed", "notes": "   "},
        {"verdict": "clear", "notes": 5},
        {"verdict": "clear", "notes": "x" * 2001},
    ],
)
def test_a_verdict_needs_a_known_value_and_a_reason_unless_clear(world, body):
    assessment_id, _candidate = world["assessment"]()
    assessment_db.finalize_assessment(assessment_id)

    assert _verdict(world, assessment_id, body).status_code == 400
    assert _sql("SELECT COUNT(*) FROM proctoring_verdicts WHERE assessment_id = %s",
                (assessment_id,))[0][0] == 0


@pytest.mark.parametrize(
    ("who", "status"),
    [("other_proctor", 404), ("interviewer", 403), ("admin", 403)],
)
def test_only_the_assigned_proctor_may_record_a_verdict(world, who, status):
    assessment_id, _candidate = world["assessment"]()
    assessment_db.finalize_assessment(assessment_id)

    assert _verdict(world, assessment_id, {"verdict": "clear"}, who=who).status_code == status
    assert world["client"].put(
        f"/api/proctor/assessments/{assessment_id}/verdict", json={"verdict": "clear"}
    ).status_code == 401
    assert not _audit(assessment_id)


def test_a_verdict_waits_for_the_session_to_end_and_stops_at_the_decision(world):
    assessment_id, _candidate = world["assessment"]()

    running = _verdict(world, assessment_id, {"verdict": "clear"})
    assert running.status_code == 409
    assert "once the session has ended" in running.get_json()["message"]

    assessment_db.finalize_assessment(assessment_id)
    assert _verdict(world, assessment_id, {"verdict": "clear"}).status_code == 200
    assessment_db.record_final_decision(assessment_id, "hire", "Strong answers.")

    late = _verdict(world, assessment_id, {"verdict": "integrity_concern", "notes": "Second face."})
    assert late.status_code == 409
    assert "hiring decision has been recorded" in late.get_json()["message"]
    assert _sql("SELECT verdict FROM proctoring_verdicts WHERE assessment_id = %s",
                (assessment_id,))[0][0] == "clear"
    assert len(_audit(assessment_id)) == 1


def test_the_reviewer_sees_counts_the_timeline_and_the_proctors_verdict(world):
    assessment_id, candidate = world["assessment"]()
    event = world["event"]
    copied = event(assessment_id, "copy_paste", "low", 2)
    first_hidden = event(assessment_id, "tab_hidden", "medium", 5, image=True)
    faces = event(assessment_id, "multiple_faces", "high", 9, image=True)
    second_hidden = event(assessment_id, "tab_hidden", "medium", 14)
    assessment_db.finalize_assessment(assessment_id)
    _verdict(world, assessment_id, {
        "verdict": "integrity_concern", "notes": "A second person sat beside the candidate.",
    })

    response = _details(world, candidate)

    assert response.status_code == 200
    integrity = response.get_json()["data"]["integrity"]
    assert integrity["events_total"] == 4
    assert integrity["by_severity"] == {"critical": 0, "high": 1, "medium": 2, "low": 1}
    assert integrity["highest_severity"] == "high"
    assert integrity["by_type"] == [
        {"type": "multiple_faces", "count": 1, "highest_severity": "high"},
        {"type": "tab_hidden", "count": 2, "highest_severity": "medium"},
        {"type": "copy_paste", "count": 1, "highest_severity": "low"},
    ]
    assert integrity["screenshots"] == 2
    assert [entry["id"] for entry in integrity["events"]] == [
        copied, first_hidden, faces, second_hidden,
    ]
    assert [entry["screenshot_url"] for entry in integrity["events"]] == [
        None,
        f"/api/interviewer/violations/{first_hidden}/screenshot",
        f"/api/interviewer/violations/{faces}/screenshot",
        None,
    ]
    assert integrity["events"][2]["description"] == "multiple_faces at minute 9"
    assert integrity["proctor_assigned"] is True
    assert integrity["verdict"]["verdict"] == "integrity_concern"
    assert integrity["verdict"]["notes"] == "A second person sat beside the candidate."
    assert integrity["verdict"]["proctor_name"] == "Proctor"


def test_a_session_without_a_proctor_or_events_says_so(world):
    assessment_id, candidate = world["assessment"](proctor=None)
    assessment_db.finalize_assessment(assessment_id)

    integrity = _details(world, candidate).get_json()["data"]["integrity"]

    assert integrity["events_total"] == 0
    assert integrity["highest_severity"] is None
    assert integrity["events"] == []
    assert integrity["proctor_assigned"] is False
    assert integrity["verdict"] is None


def test_the_timeline_keeps_the_most_severe_events_when_there_are_many(world):
    assessment_id, candidate = world["assessment"]()
    _sql(
        "INSERT INTO proctoring_violations (assessment_id, violation_type, severity, timestamp) "
        "SELECT %s, 'focus_lost', 'low', CURRENT_TIMESTAMP - INTERVAL '1 hour' "
        "+ minute * INTERVAL '1 second' FROM generate_series(1, 205) AS minute",
        (assessment_id,),
    )
    late_faces = [world["event"](assessment_id, "no_face", "high", minute) for minute in (40, 41, 42)]
    assessment_db.finalize_assessment(assessment_id)

    integrity = _details(world, candidate).get_json()["data"]["integrity"]

    assert integrity["events_total"] == 208
    assert len(integrity["events"]) == session_integrity.TIMELINE_LIMIT
    assert [entry["id"] for entry in integrity["events"][-3:]] == late_faces
    timestamps = [datetime.fromisoformat(entry["timestamp"]) for entry in integrity["events"]]
    assert timestamps == sorted(timestamps)


@pytest.mark.parametrize(
    ("reviewer", "viewer", "status"),
    [
        ("interviewer", "interviewer", 200),
        ("interviewer", "other_interviewer", 404),
        ("interviewer", "recruiter", 404),
        ("interviewer", "proctor", 403),
        ("interviewer", "admin", 403),
        ("recruiter", "recruiter", 200),
        ("sector_admin", "sector_admin", 200),
        # Assigned, but the application is in another sector than the reviewer's.
        ("recruiter_b", "recruiter_b", 404),
    ],
)
def test_evidence_is_served_only_to_the_reviewer_of_the_assessment(world, reviewer, viewer, status):
    assessment_id, _candidate = world["assessment"](reviewer)
    violation = world["event"](assessment_id, "no_face", "high", 3, image=True)

    response = world["client"].get(
        f"/api/interviewer/violations/{violation}/screenshot", headers=world["headers"](viewer)
    )

    assert response.status_code == status
    if status == 200:
        assert response.data == IMAGE
        assert response.mimetype == "image/jpeg"


def test_evidence_needs_a_staff_sign_in_and_an_image(world):
    assessment_id, _candidate = world["assessment"]()
    with_image = world["event"](assessment_id, "no_face", "high", 3, image=True)
    without_image = world["event"](assessment_id, "tab_hidden", "medium", 4)
    client = world["client"]

    assert client.get(f"/api/interviewer/violations/{with_image}/screenshot").status_code == 401
    assert client.get(
        f"/api/interviewer/violations/{with_image}/screenshot",
        headers={"X-Assessment-Token": "the-candidates-link-token"},
    ).status_code == 401
    for violation in (without_image, with_image + 10_000):
        assert client.get(
            f"/api/interviewer/violations/{violation}/screenshot",
            headers=world["headers"]("interviewer"),
        ).status_code == 404
    # A stored path outside the upload folder is never served.
    _sql(
        "UPDATE proctoring_violations SET screenshot_path = '/uploads/../../etc/hosts' WHERE id = %s",
        (with_image,),
    )
    assert client.get(
        f"/api/interviewer/violations/{with_image}/screenshot",
        headers=world["headers"]("interviewer"),
    ).status_code == 404


def test_the_audit_details_are_json(world):
    """The admin audit trail shows the details as stored: a JSON object."""
    assessment_id, _candidate = world["assessment"]()
    assessment_db.finalize_assessment(assessment_id)
    _verdict(world, assessment_id, {"verdict": "clear", "notes": "Nothing to note."})

    raw = _sql(
        "SELECT details::text FROM audit_log WHERE action = 'record_proctoring_verdict' "
        "AND entity_id = %s",
        (assessment_id,),
    )[0][0]
    assert json.loads(raw)["changes"]["verdict"] == {"from": None, "to": "clear"}
