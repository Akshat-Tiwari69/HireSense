"""Renewing and ending staff sessions, on a real PostgreSQL (#83).

Skipped unless HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL
name a database with the current schema whose name ends in _ci or _test.
"""

import os
import re
import secrets
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest
from flask_jwt_extended import create_access_token, decode_token
from werkzeug.security import generate_password_hash

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)
DOMAIN = "staff-session-test.invalid"
PASSWORD = "staff-session-password"


def _sql(query, params=()):
    connection = psycopg2.connect(OWNER_URL)
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall() if cursor.description else None
    finally:
        connection.close()


@pytest.fixture
def account(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    monkeypatch.setenv("DATABASE_URL", APP_URL)

    import app as app_module
    import db_config

    app = app_module.app
    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    monkeypatch.setitem(app.config, "JWT_SKIP_USER_VERSION_CHECK", False)
    for limiter in app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)

    email = f"{secrets.token_hex(4)}@{DOMAIN}"
    user_id = _sql(
        "INSERT INTO users (email, password_hash, role, name) VALUES (%s, %s, 'admin', 'Asha') "
        "RETURNING id",
        (email, generate_password_hash(PASSWORD)),
    )[0][0]
    client = app.test_client()

    def call(method, path, token=None, **options):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return client.open(f"/api/auth/{path}", method=method, headers=headers, **options)

    def sign_in():
        response = call("POST", "login", json={"email": email, "password": PASSWORD})
        assert response.status_code == 200, response.get_json()
        return response.get_json()["data"]

    yield {"app": app, "id": user_id, "call": call, "sign_in": sign_in}

    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM revoked_sessions")


def test_a_session_is_renewed_and_signing_out_ends_all_its_tokens(account):
    call = account["call"]
    session = account["sign_in"]()
    other = account["sign_in"]()
    assert session["expires_in"] == 3600
    assert session["session_ends_in"] == pytest.approx(12 * 3600, abs=2)

    response = call("POST", "refresh", session["access_token"])
    assert response.status_code == 200, response.get_json()
    renewed = response.get_json()["data"]
    assert renewed["user"] == session["user"]
    with account["app"].app_context():
        before, after = decode_token(session["access_token"]), decode_token(renewed["access_token"])
    assert (before["sid"], before["auth_time"]) == (after["sid"], after["auth_time"])
    assert before["jti"] != after["jti"]

    _sql("INSERT INTO revoked_sessions (session_id, expires_at) "
         "VALUES ('long-gone', now() - interval '1 day')")
    assert call("POST", "logout", renewed["access_token"]).status_code == 200
    for token in (session["access_token"], renewed["access_token"]):
        for method, path in (("GET", "verify"), ("POST", "refresh")):
            refused = call(method, path, token)
            assert (refused.status_code, refused.get_json()["code"]) == (401, "session_ended")
    # The same person's other session goes on, and old entries are dropped.
    assert call("GET", "verify", other["access_token"]).status_code == 200
    assert _sql("SELECT session_id FROM revoked_sessions") == [(before["sid"],)]


def test_a_live_video_sign_in_is_refused_after_signing_out(account):
    import websocket_server

    token = account["sign_in"]()["access_token"]
    assert websocket_server._verify_interviewer_jwt(token) == (account["id"], "admin")
    account["call"]("POST", "logout", token)
    assert websocket_server._verify_interviewer_jwt(token) is None


def test_renewing_stops_at_the_session_limit(account):
    with account["app"].app_context():
        claims = decode_token(account["sign_in"]()["access_token"])
        nearly_over = datetime.now(timezone.utc) - timedelta(hours=11, minutes=50)
        claims["auth_time"] = int(nearly_over.timestamp())
        token = create_access_token(identity=str(account["id"]), additional_claims={
            key: claims[key] for key in ("role", "user_auth_version", "sid", "auth_time")
        })

    session = account["call"]("POST", "refresh", token).get_json()["data"]

    assert session["expires_in"] == session["session_ends_in"]
    assert 590 <= session["expires_in"] <= 600


def test_a_token_from_before_sessions_can_be_renewed_and_signed_out(account):
    with account["app"].app_context():
        claims = decode_token(account["sign_in"]()["access_token"])
        old = create_access_token(identity=str(account["id"]), additional_claims={
            key: claims[key] for key in ("role", "user_auth_version")
        })
    call = account["call"]

    assert call("POST", "refresh", old).status_code == 200
    assert call("POST", "logout", old).status_code == 200
    assert call("GET", "verify", old).status_code == 401


def test_a_new_password_ends_a_renewed_session(account):
    token = account["sign_in"]()["access_token"]
    renewed = account["call"]("POST", "refresh", token).get_json()["data"]["access_token"]

    response = account["call"](
        "POST", "change-password", renewed,
        json={"current_password": PASSWORD, "new_password": "another-long-password"},
    )

    assert response.status_code == 200, response.get_json()
    assert account["call"]("POST", "refresh", renewed).status_code == 401
    fresh = response.get_json()["data"]["access_token"]
    assert account["call"]("GET", "verify", fresh).status_code == 200
