"""The privacy notice's version, retention settings and the privacy routes (#81).

The database behaviour (purges, export, erase) is in test_candidate_privacy_db.py.
"""

import re
from pathlib import Path

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import admin_privacy
import data_retention
from privacy_routes import privacy_bp
from privacy_settings import (
    DEFAULT_EVIDENCE_DAYS,
    DEFAULT_RESUME_DAYS,
    PRIVACY_NOTICE_VERSION,
    retention_settings,
)

FRONTEND_PRIVACY = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "privacy.js"


def test_the_frontend_asks_consent_to_the_notice_version_the_server_records():
    match = re.search(r"PRIVACY_NOTICE_VERSION = '([^']+)'", FRONTEND_PRIVACY.read_text())
    assert match, "frontend/src/lib/privacy.js must export PRIVACY_NOTICE_VERSION"
    assert match.group(1) == PRIVACY_NOTICE_VERSION


def test_retention_defaults_and_settings():
    assert retention_settings({}).as_dict() == {
        "evidence_days": DEFAULT_EVIDENCE_DAYS, "resume_days": DEFAULT_RESUME_DAYS,
    }
    assert (DEFAULT_EVIDENCE_DAYS, DEFAULT_RESUME_DAYS) == (90, 365)
    settings = retention_settings({"RETENTION_EVIDENCE_DAYS": " 30 ", "RETENTION_RESUME_DAYS": "0"})
    assert settings.as_dict() == {"evidence_days": 30, "resume_days": 0}


@pytest.mark.parametrize("value", ["ninety", "-1", "3651", "1.5"])
def test_a_bad_retention_setting_is_refused_by_name(value):
    with pytest.raises(RuntimeError, match="RETENTION_RESUME_DAYS"):
        retention_settings({"RETENTION_RESUME_DAYS": value})


def test_a_period_of_zero_days_keeps_everything_without_a_query(monkeypatch):
    monkeypatch.setattr(data_retention, "db_connection", lambda: pytest.fail("queried the database"))

    assert data_retention.purge_expired_evidence(0) == 0
    assert data_retention.purge_expired_resumes(0) == 0


def test_the_public_notice_learns_the_version_and_periods(monkeypatch):
    monkeypatch.setenv("RETENTION_EVIDENCE_DAYS", "60")
    monkeypatch.delenv("RETENTION_RESUME_DAYS", raising=False)
    app = Flask(__name__)
    app.register_blueprint(privacy_bp, url_prefix="/api")

    response = app.test_client().get("/api/privacy")

    assert response.status_code == 200
    assert response.get_json()["data"] == {
        "notice_version": PRIVACY_NOTICE_VERSION,
        "retention": {"evidence_days": 60, "resume_days": 365},
    }


@pytest.fixture
def admin_client(monkeypatch):
    app = Flask(__name__)
    app.config["JWT_SECRET_KEY"] = "test-secret-key-with-at-least-32-bytes"
    JWTManager(app)
    app.register_blueprint(admin_privacy.admin_privacy_bp, url_prefix="/api/admin")
    with app.app_context():
        tokens = {
            role: {"Authorization": f"Bearer {create_access_token(identity='7', additional_claims={'role': role})}"}
            for role in ("admin", "interviewer")
        }
    return app.test_client(), tokens


def test_only_admins_reach_a_candidates_data(admin_client, monkeypatch):
    client, tokens = admin_client
    for name in ("summarize_person", "export_person", "erase_person"):
        monkeypatch.setattr(admin_privacy, name, lambda *_a, **_k: pytest.fail("reached the data"))

    for method, path in (
        ("get", "/api/admin/candidates/3/privacy"),
        ("get", "/api/admin/candidates/3/export"),
        ("post", "/api/admin/candidates/3/erase"),
    ):
        response = getattr(client, method)(path, headers=tokens["interviewer"], json={})
        assert response.status_code == 403, path


def test_an_erase_needs_the_candidates_email_and_a_known_candidate(admin_client, monkeypatch):
    client, tokens = admin_client
    calls = []

    def erase(candidate_id, confirm_email, **context):
        calls.append((candidate_id, confirm_email, context["actor_id"]))
        if candidate_id == 4:
            return None
        raise admin_privacy.ConfirmationMismatch("Type the candidate's email address to confirm.")

    monkeypatch.setattr(admin_privacy, "erase_person", erase)

    refused = client.post("/api/admin/candidates/3/erase", headers=tokens["admin"],
                          json={"confirm_email": "someone@example.test"})
    missing = client.post("/api/admin/candidates/4/erase", headers=tokens["admin"], json={})

    assert refused.status_code == 400
    assert refused.get_json()["message"] == "Type the candidate's email address to confirm."
    assert missing.status_code == 404
    assert calls == [(3, "someone@example.test", "7"), (4, None, "7")]
