"""Interviewee session contract tests."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask

import assessment_db
import interviewee_session
from assessment_settings import DEFAULT_SETTINGS


class _Cursor:
    def __init__(self, row):
        self.row = row
        self.executed = None

    def execute(self, sql, params):
        self.executed = (sql, params)

    def fetchone(self):
        return self.row


class _Connection:
    def __init__(self, row):
        self.cursor_instance = _Cursor(row)

    def cursor(self):
        return self.cursor_instance


def _session_app():
    app = Flask(__name__)
    app.register_blueprint(
        interviewee_session.interviewee_session_bp,
        url_prefix="/api/interviewee",
    )
    return app


def test_verify_token_is_read_from_header_not_request_path(monkeypatch):
    captured = []
    monkeypatch.setattr(
        interviewee_session,
        "get_assessment_by_token",
        lambda token: captured.append(token) or None,
    )
    client = _session_app().test_client()

    missing = client.get("/api/interviewee/assessment/verify")
    supplied = client.get(
        "/api/interviewee/assessment/verify",
        headers={"X-Assessment-Token": "secret-assessment-token"},
    )
    legacy_path = client.get(
        "/api/interviewee/assessment/verify/secret-assessment-token"
    )

    assert missing.status_code == 403
    assert supplied.status_code == 404
    assert legacy_path.status_code == 404
    assert captured == ["secret-assessment-token"]


def test_relational_role_overrides_legacy_question_json(monkeypatch):
    payload = {
        "mcq_questions": [],
        "coding_problem": {"title": "Legacy coding question"},
        "is_technical_role": True,
    }
    connection = _Connection((json.dumps(payload), False, {"duration_minutes": 90}))
    returned = []
    monkeypatch.setattr(interviewee_session, "get_connection", lambda: connection)
    monkeypatch.setattr(
        interviewee_session, "return_connection", lambda conn: returned.append(conn)
    )

    questions, is_technical, settings = interviewee_session._load_scheduled_configuration(17)

    assert questions == payload
    assert is_technical is False
    assert settings == {**DEFAULT_SETTINGS, "duration_minutes": 90}
    assert connection.cursor_instance.executed[1] == (17,)
    assert returned == [connection]


def test_missing_schedule_uses_safe_default_and_releases_connection(monkeypatch):
    connection = _Connection(None)
    returned = []
    monkeypatch.setattr(interviewee_session, "get_connection", lambda: connection)
    monkeypatch.setattr(
        interviewee_session, "return_connection", lambda conn: returned.append(conn)
    )

    questions, is_technical, settings = interviewee_session._load_scheduled_configuration(404)

    assert questions is None
    assert is_technical is True
    assert settings == DEFAULT_SETTINGS
    assert returned == [connection]


def _schedule(status="scheduled", minutes_from_now=10):
    return {
        "id": 7,
        "candidate_id": 3,
        "assessment_id": 99 if status == "in_progress" else None,
        "status": status,
        "scheduled_time": datetime.now(timezone.utc) + timedelta(minutes=minutes_from_now),
        "candidate_name": "Ada Candidate",
        "proctoring_enabled": True,
        "duration_seconds": 3_600,
        "deadline_reached": False,
    }


@pytest.fixture
def session_client(monkeypatch):
    def install(schedule, stored_questions=None, is_technical_role=True):
        monkeypatch.setattr(interviewee_session, "get_assessment_by_token", lambda token: schedule)
        monkeypatch.setattr(
            interviewee_session,
            "_load_scheduled_configuration",
            lambda schedule_id: (stored_questions, is_technical_role, DEFAULT_SETTINGS),
        )
        return _session_app().test_client()

    return install


def _verify(client):
    response = client.get(
        "/api/interviewee/assessment/verify",
        headers={"X-Assessment-Token": "candidate-token"},
    )
    assert response.status_code == 200
    return response.get_json()["data"]


def test_verify_describes_the_assessment_for_the_lobby(session_client):
    stored = {
        "mcq_questions": [{"id": index} for index in range(1, 11)],
        "coding_problem": {"title": "Two Sum"},
        "psychometric_scenarios": [{"id": 1}, {"id": 2}, {"id": 3}],
    }
    data = _verify(session_client(_schedule(minutes_from_now=10), stored))

    assert data["can_start"] is True
    assert data["already_started"] is False
    assert data["duration_minutes"] == 60
    assert data["rules_version"] == assessment_db.ASSESSMENT_RULES_VERSION
    assert data["sections"] == [
        {"key": "knowledge", "count": 10},
        {"key": "coding", "count": 1},
        {"key": "workstyle", "count": 3},
    ]
    # The window opened 20 minutes ago and closes 40 minutes from now.
    assert data["start_window"]["opens_in_seconds"] == 0
    assert 39 * 60 < data["start_window"]["closes_in_seconds"] <= 40 * 60
    assert datetime.fromisoformat(data["scheduled_time"]).tzinfo is not None


def test_verify_counts_a_generated_set_when_none_is_stored(session_client):
    data = _verify(session_client(_schedule(), None, is_technical_role=False))

    assert data["sections"] == [
        {"key": "knowledge", "count": 10},
        {"key": "workstyle", "count": 3},
    ]


def test_verify_says_when_the_start_window_opens(session_client):
    data = _verify(session_client(_schedule(minutes_from_now=45)))

    assert data["can_start"] is False
    assert 14 * 60 < data["start_window"]["opens_in_seconds"] <= 15 * 60
    assert data["start_window"]["closes_in_seconds"] > 74 * 60


def test_verify_skips_the_outline_when_resuming(session_client):
    data = _verify(session_client(_schedule(status="in_progress", minutes_from_now=-5)))

    assert data["already_started"] is True
    assert "sections" not in data


def _start(client, payload=None):
    return client.post(
        "/api/interviewee/assessment/start",
        headers={"X-Assessment-Token": "candidate-token"},
        json=payload,
    )


def _record_start_calls(monkeypatch, result=None, error=None):
    calls = []

    def start(token, rules_version=None):
        calls.append(rules_version)
        if error:
            raise error
        return result

    monkeypatch.setattr(interviewee_session, "start_assessment_by_token", start)
    return calls


def test_opening_the_link_never_starts_the_assessment(monkeypatch, session_client):
    calls = _record_start_calls(monkeypatch)
    response = _start(session_client(_schedule()))

    assert response.status_code == 400
    assert response.get_json()["data"]["rules_required"] is True
    assert calls == []


def test_start_passes_on_the_accepted_rules_version(monkeypatch, session_client):
    calls = _record_start_calls(monkeypatch)
    response = _start(
        session_client(_schedule()),
        {"rules_version": assessment_db.ASSESSMENT_RULES_VERSION},
    )

    # The fake start creates nothing, so the route reports it could not start.
    assert response.status_code == 409
    assert calls == [assessment_db.ASSESSMENT_RULES_VERSION]


@pytest.mark.parametrize("version", ["2020-01-01", 20261214, ""])
def test_rules_from_an_older_page_ask_for_a_reload(monkeypatch, session_client, version):
    calls = _record_start_calls(monkeypatch)
    response = _start(session_client(_schedule()), {"rules_version": version})

    assert response.status_code == 409
    body = response.get_json()
    assert "Reload this page" in body["message"]
    assert body["data"]["rules_version"] == assessment_db.ASSESSMENT_RULES_VERSION
    assert calls == []


def test_resuming_needs_no_rules(monkeypatch, session_client):
    calls = _record_start_calls(monkeypatch)
    response = _start(session_client(_schedule(status="in_progress", minutes_from_now=-5)))

    assert response.status_code == 409
    assert calls == [None]


def test_a_start_that_would_skip_the_rules_asks_for_them(monkeypatch, session_client):
    calls = _record_start_calls(
        monkeypatch, error=assessment_db.AssessmentRulesNotAccepted("rules required"),
    )
    response = _start(session_client(_schedule(status="in_progress", minutes_from_now=-5)))

    assert response.status_code == 400
    assert response.get_json()["data"]["rules_required"] is True
    assert calls == [None]


def test_the_start_window_is_checked_before_the_rules(monkeypatch, session_client):
    calls = _record_start_calls(monkeypatch)
    response = _start(session_client(_schedule(minutes_from_now=45)))

    assert response.status_code == 403
    assert "within" in response.get_json()["message"]
    assert calls == []


def test_a_start_that_lost_the_race_serves_the_set_stored_first(monkeypatch, session_client):
    """Two tabs starting at once: the second must show the first tab's questions."""
    stored_first = {
        "mcq_questions": [{"id": 11, "question": "Stored?", "options": ["a", "b", "c", "d"]}],
        "psychometric_scenarios": [],
    }
    drawn_here = {
        "mcq_questions": [{"id": 22, "question": "Drawn?", "options": ["a", "b", "c", "d"]}],
        "coding_problem": None,
        "psychometric_scenarios": [],
    }
    _record_start_calls(monkeypatch, result={"assessment_id": 99, "is_resume": True})
    monkeypatch.setattr(interviewee_session, "get_assessment_time_elapsed", lambda _id: 5)
    monkeypatch.setattr(interviewee_session, "get_assessment_questions", lambda _id: None)
    monkeypatch.setattr(interviewee_session, "get_candidate_by_id", lambda _id: None)
    monkeypatch.setattr(interviewee_session, "_fetch_job_for_candidate", lambda *_a: ("", []))
    monkeypatch.setattr(
        interviewee_session, "generate_assessment_questions", lambda **_kw: drawn_here
    )
    monkeypatch.setattr(
        interviewee_session, "save_assessment_questions", lambda _id, _questions: stored_first
    )
    for name in ("get_saved_mcq_answers", "get_saved_psychometric_answers"):
        monkeypatch.setattr(interviewee_session, name, lambda _id: {})
    monkeypatch.setattr(interviewee_session, "get_saved_coding_submission", lambda _id: None)

    response = _start(
        session_client(_schedule(status="in_progress", minutes_from_now=-5), is_technical_role=False)
    )

    assert response.status_code == 200
    assert [q["id"] for q in response.get_json()["data"]["mcq_questions"]] == [11]
