"""Application-level smoke and health-contract tests."""

import logging
from datetime import timedelta

import pytest
from flask_jwt_extended import create_access_token

import app as app_module
import schema_version
from app import app


class ReadinessCursor:
    """Answers the readiness queries: SELECT 1, then the schema version."""

    def __init__(self, *, history_table=True, version=None, schema_error=None):
        self.history_table = history_table
        # By default the database has exactly the migration this release needs.
        self.version = schema_version.REQUIRED_SCHEMA_VERSION if version is None else version
        self.schema_error = schema_error
        self.queries = []

    def execute(self, query, params=None):
        self.queries.append(query)
        if self.schema_error and "schema_migrations" in query:
            raise self.schema_error

    def fetchone(self):
        query = self.queries[-1]
        if query == "SELECT 1":
            return (1,)
        if "to_regclass('schema_migrations')" in query:
            return (self.history_table,)
        if "MAX(version)" in query and "schema_migrations" in query:
            return (self.version,)
        raise AssertionError(f"unexpected readiness query: {query}")


class ReadinessConnection:
    def __init__(self, cursor=None):
        self.readiness_cursor = cursor or ReadinessCursor()
        self.closed = False

    def cursor(self):
        return self.readiness_cursor

    def close(self):
        self.closed = True


def readiness_with(monkeypatch, cursor=None):
    connection = ReadinessConnection(cursor)
    monkeypatch.setattr(app_module, "get_connection", lambda: connection)
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "false")
    monkeypatch.delenv("CODE_RUNNER_URL", raising=False)
    return app.test_client().get("/api/health/ready"), connection


def test_root_describes_service():
    response = app.test_client().get("/")

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "success",
        "service": "HireSense API",
        "version": "1.0.0",
        "health": "/api/health",
    }


def test_generic_uploaded_file_route_is_not_registered():
    response = app.test_client().get("/uploads/private-resume.pdf")

    assert response.status_code == 404


def test_health_endpoint():
    response = app.test_client().get("/api/health")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "demo_mode": False}


def test_removed_legacy_assessment_route_is_not_registered():
    response = app.test_client().post("/api/assessment/start")

    assert response.status_code == 404


def test_guessable_candidate_assessment_routes_are_not_registered():
    client = app.test_client()

    assert client.get("/api/interviewee/my-assessment/7").status_code == 404
    assert client.post("/api/interviewee/assessment/start/7").status_code == 404


def test_http_errors_use_json_contract():
    response = app.test_client().get("/definitely-not-a-route")

    assert response.status_code == 404
    assert response.get_json()["status"] == "error"


def test_readiness_reports_database_success_and_disabled_code_runner(monkeypatch):
    response, connection = readiness_with(monkeypatch)

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "ready",
        "database": "ok",
        "schema": "current",
        "code_runner": "disabled",
        "video_relay": "off",
    }
    assert connection.closed is True


@pytest.mark.parametrize("runner_status", ["enabled", "unavailable", "checking"])
def test_readiness_reports_the_runner_probe_without_failing_on_it(monkeypatch, runner_status):
    monkeypatch.setattr(app_module, "get_connection", ReadinessConnection)
    monkeypatch.setattr(app_module, "code_runner_status", lambda: runner_status)

    response = app.test_client().get("/api/health/ready")

    # A broken runner only blocks coding; the deploy must not roll back for it.
    assert response.status_code == 200
    assert response.get_json() == {
        "status": "ready",
        "database": "ok",
        "schema": "current",
        "code_runner": runner_status,
        "video_relay": "off",
    }


def test_readiness_reports_database_failure(monkeypatch):
    def unavailable():
        raise RuntimeError("database offline")

    monkeypatch.setattr(app_module, "get_connection", unavailable)
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "false")
    response = app.test_client().get("/api/health/ready")

    assert response.status_code == 503
    assert response.get_json() == {
        "status": "not_ready",
        "database": "unavailable",
        "schema": "unknown",
        "code_runner": "disabled",
        "video_relay": "off",
    }


def test_database_installed_before_migrations_were_tracked_is_at_the_baseline(monkeypatch):
    monkeypatch.setattr(
        schema_version, "REQUIRED_SCHEMA_VERSION", schema_version.BASELINE_SCHEMA_VERSION
    )
    cursor = ReadinessCursor(history_table=False)

    response, _connection = readiness_with(monkeypatch, cursor)

    assert response.status_code == 200
    assert response.get_json()["schema"] == "current"
    assert not any("MAX(version)" in query for query in cursor.queries)


@pytest.mark.parametrize("history_table", [True, False])
def test_release_needing_an_unapplied_migration_is_not_ready(monkeypatch, caplog, history_table):
    monkeypatch.setattr(schema_version, "REQUIRED_SCHEMA_VERSION", 2)
    caplog.set_level(logging.WARNING, logger="schema_version")

    response, _connection = readiness_with(
        monkeypatch, ReadinessCursor(history_table=history_table, version=1)
    )

    # The deploy script rolls the release back instead of serving the old schema.
    assert response.status_code == 503
    assert response.get_json() == {
        "status": "not_ready",
        "database": "ok",
        "schema": "behind",
        "code_runner": "disabled",
        "video_relay": "off",
    }
    assert "run backend/scripts/run_migration.py --upgrade" in caplog.text


def test_database_ahead_of_the_release_stays_ready_so_rollbacks_work(monkeypatch):
    response, _connection = readiness_with(
        monkeypatch,
        ReadinessCursor(version=schema_version.REQUIRED_SCHEMA_VERSION + 1),
    )

    assert response.status_code == 200
    assert response.get_json()["schema"] == "ahead"


@pytest.mark.parametrize("required, status_code", [(1, 200), (2, 503)])
def test_unreadable_schema_version_only_blocks_a_release_that_needs_a_migration(
    monkeypatch, required, status_code
):
    monkeypatch.setattr(schema_version, "REQUIRED_SCHEMA_VERSION", required)
    cursor = ReadinessCursor(schema_error=RuntimeError("permission denied"))

    response, _connection = readiness_with(monkeypatch, cursor)

    assert response.status_code == status_code
    assert response.get_json()["database"] == "ok"
    assert response.get_json()["schema"] == "unknown"


def test_staff_token_is_revoked_when_role_changes(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "get_session_user",
        lambda _user_id, _session_id: {
            "role": "interviewer",
            "updated_at": "2026-07-13T04:00:00+00:00",
        },
    )

    assert app_module._is_staff_token_revoked({
        "sub": "7",
        "jti": "session",
        "role": "admin",
        "user_auth_version": "2026-07-13T04:00:00+00:00",
    }) is True


def test_staff_token_is_revoked_after_user_update(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "get_session_user",
        lambda _user_id, _session_id: {
            "role": "admin",
            "updated_at": "2026-07-13T05:00:00+00:00",
        },
    )

    assert app_module._is_staff_token_revoked({
        "sub": "7",
        "jti": "session",
        "role": "admin",
        "user_auth_version": "2026-07-13T04:00:00+00:00",
    }) is True


def test_a_database_outage_does_not_look_like_an_ended_session(monkeypatch):
    def unreachable(_user_id, _session_id):
        raise app_module.DatabaseError("connection refused")

    monkeypatch.setattr(app_module, "get_session_user", unreachable)
    monkeypatch.setitem(app.config, "JWT_SKIP_USER_VERSION_CHECK", False)
    with app.app_context():
        token = create_access_token(identity="7", additional_claims={"role": "admin"})

    response = app.test_client().get(
        "/api/auth/verify", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 503


@pytest.mark.parametrize("header, code", [
    ({}, "token_missing"),
    ({"Authorization": "Bearer not.a.token"}, "token_invalid"),
    ({"Authorization": "Bearer nonsense"}, "token_invalid"),
    ({"Authorization": "Basic abc"}, "token_missing"),
])
def test_every_bad_token_answers_401_in_one_shape(header, code):
    response = app.test_client().get("/api/auth/verify", headers=header)

    assert response.status_code == 401
    body = response.get_json()
    assert (body["status"], body["code"]) == ("error", code)
    assert body["message"]


def test_an_expired_token_answers_401_with_its_own_code():
    with app.app_context():
        token = create_access_token(
            identity="7", expires_delta=timedelta(seconds=-5), additional_claims={"role": "admin"}
        )

    response = app.test_client().get(
        "/api/auth/verify", headers={"Authorization": f"Bearer {token}"}
    )

    assert (response.status_code, response.get_json()["code"]) == (401, "token_expired")


def test_api_dates_are_iso_8601():
    from datetime import date, datetime, timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    with app.app_context():
        body = app.json.dumps({
            "aware": datetime(2026, 12, 15, 10, 30, tzinfo=ist),
            "naive": datetime(2026, 12, 15, 5, 0),
            "day": date(2026, 12, 15),
        })

    assert app.json.loads(body) == {
        "aware": "2026-12-15T10:30:00+05:30",
        "naive": "2026-12-15T05:00:00+00:00",
        "day": "2026-12-15",
    }
