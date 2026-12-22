"""Cancel, reschedule and resend for unstarted or missed assessments (issue #59)."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import assessment_db
import interviewer_routes
from assessment_settings import DEFAULT_SETTINGS

SCHEDULE_TIME = datetime(2026, 12, 20, 5, 0, tzinfo=timezone.utc)


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.executed = []
        self.rowcount = 1

    def execute(self, sql, params=None):
        self.executed.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


@pytest.fixture
def fake_db(monkeypatch):
    holder = {}

    def install(rows):
        cursor = Cursor(rows)
        connection = type("Connection", (), {
            "cursor": lambda self: cursor,
            "commit": lambda self: holder.__setitem__("committed", True),
        })()

        @contextmanager
        def fake_connection():
            yield connection

        monkeypatch.setattr(assessment_db, "db_connection", fake_connection)
        holder["cursor"] = cursor
        return cursor

    return install, holder


def test_reissue_rotates_the_link_moves_the_time_and_audits(fake_db):
    install, holder = fake_db
    new_time = SCHEDULE_TIME + timedelta(days=1)
    cursor = install([
        (11, SCHEDULE_TIME, True, "Asha", "asha@example.test", True, None, "Data Analyst", None, "Asia/Kolkata"),
        (new_time,),
    ])

    result = assessment_db.reissue_assessment_invitation(
        5, 7, "new-token", scheduled_time=new_time, ip_address="203.0.113.9"
    )

    lock_sql, lock_params = cursor.executed[0]
    assert "sa.status = 'scheduled'" in lock_sql and "FOR UPDATE OF sa, c" in lock_sql
    # A schedule without a job names the application's job in its emails.
    assert (
        "LEFT JOIN job_descriptions j ON j.id = COALESCE(sa.job_id, c.applied_job_id)"
        in lock_sql
    )
    assert lock_params == (assessment_db.START_WINDOW_MINUTES, 5, 7)
    update_sql, update_params = cursor.executed[1]
    assert update_sql.startswith("UPDATE scheduled_assessments SET scheduled_time = COALESCE")
    assert update_params == (new_time, None, assessment_db.hash_assessment_token("new-token"), 11)
    audit_sql, audit_params = cursor.executed[2]
    assert audit_sql.startswith("INSERT INTO audit_log")
    assert audit_params[2:5] == ("reschedule_assessment", "scheduled_assessment", 11)
    assert audit_params[6] == "203.0.113.9"
    assert holder["committed"] is True
    assert result["scheduled_time"] == new_time
    assert result["candidate_email"] == "asha@example.test"
    assert result["job_title"] == "Data Analyst"
    assert result["is_technical_role"] is True


def test_resend_without_a_new_time_needs_an_open_start_window(fake_db):
    install, holder = fake_db
    install([(11, SCHEDULE_TIME, True, "Asha", "asha@example.test", True, None, "Data Analyst", None, "Asia/Kolkata")])

    with pytest.raises(assessment_db.AssessmentStateError, match="start window has passed"):
        assessment_db.reissue_assessment_invitation(5, 7, "new-token")
    assert "committed" not in holder


def test_started_or_missing_schedules_cannot_be_changed(fake_db):
    install, _holder = fake_db
    install([None])
    with pytest.raises(assessment_db.AssessmentStateError, match="has not started"):
        assessment_db.cancel_scheduled_assessment(5, 7)


def test_cancel_invalidates_the_link_frees_the_candidate_and_audits(fake_db):
    install, holder = fake_db
    cursor = install([(11, SCHEDULE_TIME, False, "Asha", "asha@example.test", True, None, None, None, "Asia/Kolkata")])

    schedule = assessment_db.cancel_scheduled_assessment(5, 7, ip_address="203.0.113.9")

    statements = [sql for sql, _params in cursor.executed]
    assert "SET status = 'cancelled', access_token_hash = %s" in statements[1]
    assert len(cursor.executed[1][1][0]) == 64
    assert "SET status = 'applied'" in statements[2]
    assert statements[3].startswith("INSERT INTO audit_log")
    assert cursor.executed[3][1][2] == "cancel_assessment"
    assert holder["committed"] is True
    assert schedule["window_passed"] is False


def test_an_attempt_without_questions_is_voided_back_to_its_schedule(fake_db):
    install, holder = fake_db
    cursor = install([(5, 11), (False,)])

    assert assessment_db.void_unanswered_assessment(21) is True

    statements = [sql for sql, _params in cursor.executed]
    assert "questions_data IS NULL" in statements[0]
    assert "FOR UPDATE" in statements[0]
    assert statements[2] == "DELETE FROM assessments WHERE id = %s"
    assert "SET status = 'scheduled'" in statements[3]
    assert "WHERE id = %s AND status = 'in_progress'" in statements[3]
    assert cursor.executed[3][1] == (11,)
    assert cursor.executed[4][1][2] == "void_assessment"
    assert holder["committed"] is True


@pytest.mark.parametrize(
    "rows",
    [
        [],  # has questions, or is no longer active
        [(5, 11), (True,)],  # has answers
    ],
)
def test_attempts_with_questions_or_answers_are_never_voided(fake_db, rows):
    install, holder = fake_db
    cursor = install(rows)

    assert assessment_db.void_unanswered_assessment(21) is False
    assert not any(sql.startswith("DELETE") for sql, _params in cursor.executed)
    assert "committed" not in holder


def test_overdue_lookup_adds_the_grace_period_to_the_time_limit(monkeypatch):
    captured = {}

    def fetch_all(query, params):
        captured["query"] = " ".join(query.split())
        captured["params"] = params
        return [(3,), (8,)]

    monkeypatch.setattr(assessment_db, "_fetch_all", fetch_all)

    assert assessment_db.find_overdue_assessment_ids(grace_seconds=60) == [3, 8]
    assert "status IN ('started', 'in_progress')" in captured["query"]
    assert captured["params"] == (60, 100)


@pytest.fixture
def interviewer_app(monkeypatch):
    app = Flask(__name__)
    app.config.update(JWT_SECRET_KEY="test-secret-key-that-is-long-enough", TESTING=True)
    JWTManager(app)
    app.register_blueprint(interviewer_routes.interviewer_bp, url_prefix="/api/interviewer")
    monkeypatch.setattr(
        interviewer_routes, "_candidate_access_scope", lambda *_args: "assigned"
    )
    monkeypatch.setenv("FRONTEND_URL", "https://hiresense.example.test")
    monkeypatch.setattr(
        interviewer_routes, "_assessment_frontend_url", lambda: "https://hiresense.example.test"
    )
    return app


def _headers(app):
    with app.app_context():
        token = create_access_token(
            identity="7", additional_claims={"role": "interviewer", "name": "Riya"}
        )
    return {"Authorization": f"Bearer {token}"}


def test_reschedule_emails_a_new_link_for_the_new_time(monkeypatch, interviewer_app):
    calls = {}
    future = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)

    def reissue(candidate_id, interviewer_id, token, scheduled_time=None, ip_address=None,
                time_zone=None, candidate_email=None):
        calls["reissue"] = (candidate_id, interviewer_id, token, scheduled_time)
        return {
            "schedule_id": 11, "scheduled_time": scheduled_time, "window_passed": True,
            "candidate_name": "Asha", "candidate_email": "asha@example.test",
            "is_technical_role": False, "job_title": "Data Analyst",
            "settings": {**DEFAULT_SETTINGS, "duration_minutes": 90},
            "questions_data": {"mcq_questions": [{}] * 10, "psychometric_scenarios": [{}] * 3},
        }

    monkeypatch.setattr(interviewer_routes, "reissue_assessment_invitation", reissue)
    monkeypatch.setattr(
        interviewer_routes, "send_assessment_invitation",
        lambda **kwargs: calls.setdefault("email", kwargs) is not None,
    )

    # A browser in New York sends its local time with its offset.
    new_york = timezone(timedelta(hours=-5))
    response = interviewer_app.test_client().post(
        "/api/interviewer/candidates/5/schedule/reschedule",
        headers=_headers(interviewer_app),
        json={
            "scheduled_time": future.astimezone(new_york).isoformat(),
            "time_zone": "America/New_York",
        },
    )

    assert response.status_code == 200
    data = response.get_json()["data"]
    token = calls["reissue"][2]
    assert calls["reissue"][:2] == (5, 7) and calls["reissue"][3] == future
    assert data["assessment_link"] == f"https://hiresense.example.test/assessment#token={token}"
    assert data["scheduled_time"] == future.isoformat()
    email = calls["email"]
    assert email["assessment_link"] == data["assessment_link"]
    assert email["interviewer_name"] == "Riya"
    assert email["scheduled_time"] == future
    assert email["time_zone"] == "America/New_York"
    assert email["job_title"] == "Data Analyst"
    assert email["schedule_id"] == 11
    assert email["duration_minutes"] == 90
    assert email["sections"] == [
        {"key": "knowledge", "count": 10}, {"key": "workstyle", "count": 3},
    ]
    assert data["email_sent"] is True


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({}, "scheduled_time is required"),
        ({"scheduled_time": "not a date"}, "scheduled_time must be a valid ISO datetime string"),
        ({"scheduled_time": 1734238800}, "scheduled_time must be a valid ISO datetime string"),
        (
            {"scheduled_time": "2099-01-01T10:00:00"},
            "scheduled_time must include a UTC offset, such as 2026-12-15T05:00:00Z",
        ),
        ({"scheduled_time": "2020-01-01T10:00:00Z"}, "scheduled_time must be in the future"),
    ],
)
def test_reschedule_validates_the_new_time(monkeypatch, interviewer_app, body, message):
    monkeypatch.setattr(
        interviewer_routes, "reissue_assessment_invitation",
        lambda *_a, **_k: pytest.fail("must validate before changing the schedule"),
    )
    response = interviewer_app.test_client().post(
        "/api/interviewer/candidates/5/schedule/reschedule",
        headers=_headers(interviewer_app),
        json=body,
    )
    assert response.status_code == 400
    assert response.get_json()["message"] == message


def test_resend_keeps_the_time_and_returns_the_link_when_email_fails(monkeypatch, interviewer_app):
    def reissue(candidate_id, interviewer_id, token, scheduled_time=None, ip_address=None,
                time_zone=None, candidate_email=None):
        assert scheduled_time is None
        return {
            "schedule_id": 11, "scheduled_time": SCHEDULE_TIME, "window_passed": False,
            "candidate_name": "Asha", "candidate_email": "asha@example.test",
            "settings": DEFAULT_SETTINGS,
        }

    sent = {}
    monkeypatch.setattr(interviewer_routes, "reissue_assessment_invitation", reissue)

    def failing_email(**kwargs):
        sent.update(kwargs)
        raise RuntimeError("smtp down")

    monkeypatch.setattr(interviewer_routes, "send_assessment_invitation", failing_email)

    response = interviewer_app.test_client().post(
        "/api/interviewer/candidates/5/schedule/resend",
        headers=_headers(interviewer_app),
        json={"time_zone": "Europe/London"},
    )

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["email_sent"] is False
    assert data["assessment_link"].startswith("https://hiresense.example.test/assessment#token=")
    assert data["scheduled_time"] == "2026-12-20T05:00:00+00:00"
    # The email gets the stored instant and shows it in the interviewer's zone.
    assert sent["scheduled_time"] == SCHEDULE_TIME
    assert sent["time_zone"] == "Europe/London"
    assert sent["schedule_id"] == 11
    # Without a stored question set, the standard technical outline is described.
    assert [section["key"] for section in sent["sections"]] == ["knowledge", "coding", "workstyle"]


def test_resend_after_the_window_passed_asks_for_a_new_time(monkeypatch, interviewer_app):
    def reissue(*_args, **_kwargs):
        raise assessment_db.AssessmentStateError("The start window has passed; choose a new time")

    monkeypatch.setattr(interviewer_routes, "reissue_assessment_invitation", reissue)
    response = interviewer_app.test_client().post(
        "/api/interviewer/candidates/5/schedule/resend", headers=_headers(interviewer_app)
    )
    assert response.status_code == 409
    assert "choose a new time" in response.get_json()["message"]


@pytest.mark.parametrize(("window_passed", "expect_email"), [(False, True), (True, False)])
def test_cancel_notifies_only_candidates_whose_link_still_worked(
    monkeypatch, interviewer_app, window_passed, expect_email
):
    emails = []
    monkeypatch.setattr(
        interviewer_routes, "cancel_scheduled_assessment",
        lambda candidate_id, interviewer_id, ip_address=None: {
            "schedule_id": 11, "scheduled_time": SCHEDULE_TIME, "window_passed": window_passed,
            "candidate_name": "Asha", "candidate_email": "asha@example.test",
        },
    )
    monkeypatch.setattr(
        interviewer_routes, "send_assessment_cancellation",
        lambda **kwargs: emails.append(kwargs) or True,
    )

    response = interviewer_app.test_client().post(
        "/api/interviewer/candidates/5/schedule/cancel", headers=_headers(interviewer_app)
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["status"] == "applied"
    assert bool(emails) is expect_email
    assert response.get_json()["data"]["email_sent"] is expect_email


def test_resend_can_correct_the_address_first(monkeypatch, interviewer_app):
    corrected = []

    def reissue(*_args, candidate_email=None, **_kwargs):
        corrected.append(candidate_email)
        raise assessment_db.AssessmentStateError("stop here")

    monkeypatch.setattr(interviewer_routes, "reissue_assessment_invitation", reissue)
    client, headers = interviewer_app.test_client(), _headers(interviewer_app)
    path = "/api/interviewer/candidates/5/schedule/resend"

    for bad in ("", "no-at-sign", 7, "a@b.co\r\nBcc: x@y.co"):
        assert client.post(path, headers=headers, json={"email": bad}).status_code == 400
    assert client.post(path, headers=headers, json={"email": " Asha@Example.com "}).status_code == 409
    assert corrected == ["asha@example.com"]
