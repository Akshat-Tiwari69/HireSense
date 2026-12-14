"""Application-level smoke and health-contract tests."""

import pytest

import app as app_module
from app import app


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
    class Cursor:
        def execute(self, query):
            assert query == "SELECT 1"

        def fetchone(self):
            return (1,)

    class Connection:
        closed = False

        def cursor(self):
            return Cursor()

        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(app_module, "get_connection", lambda: connection)
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "false")
    monkeypatch.delenv("CODE_RUNNER_URL", raising=False)

    response = app.test_client().get("/api/health/ready")

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "ready",
        "database": "ok",
        "code_runner": "disabled",
    }
    assert connection.closed is True


@pytest.mark.parametrize("runner_status", ["enabled", "unavailable", "checking"])
def test_readiness_reports_the_runner_probe_without_failing_on_it(monkeypatch, runner_status):
    class Cursor:
        def execute(self, query):
            assert query == "SELECT 1"

        def fetchone(self):
            return (1,)

    class Connection:
        def cursor(self):
            return Cursor()

        def close(self):
            pass

    monkeypatch.setattr(app_module, "get_connection", Connection)
    monkeypatch.setattr(app_module, "code_runner_status", lambda: runner_status)

    response = app.test_client().get("/api/health/ready")

    # A broken runner only blocks coding; the deploy must not roll back for it.
    assert response.status_code == 200
    assert response.get_json() == {
        "status": "ready",
        "database": "ok",
        "code_runner": runner_status,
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
        "code_runner": "disabled",
    }


def test_staff_token_is_revoked_when_role_changes(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "get_user_by_id",
        lambda _user_id: {
            "role": "interviewer",
            "updated_at": "2026-07-13T04:00:00+00:00",
        },
    )

    assert app_module._is_staff_token_revoked({
        "sub": "7",
        "role": "admin",
        "user_auth_version": "2026-07-13T04:00:00+00:00",
    }) is True


def test_staff_token_is_revoked_after_user_update(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "get_user_by_id",
        lambda _user_id: {
            "role": "admin",
            "updated_at": "2026-07-13T05:00:00+00:00",
        },
    )

    assert app_module._is_staff_token_revoked({
        "sub": "7",
        "role": "admin",
        "user_auth_version": "2026-07-13T04:00:00+00:00",
    }) is True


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
