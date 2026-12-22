"""Staff password reset and change (#69): tokens, answers and the email.

The database flow is in test_password_reset_db.py.
"""

from datetime import datetime, timedelta, timezone

import pytest
from itsdangerous.timed import TimestampSigner
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import email_service
import password_reset
import password_routes
from app import app
from auth import hash_password
from rate_limiter import init_rate_limiting

SECRET = "unit-test-signing-key-0123456789-abcdefghij"
USER = {
    "id": 7,
    "email": "staff@example.com",
    "name": "Staff Member",
    "role": "interviewer",
    "sector_id": None,
    "password_hash": hash_password("old-password-1"),
    "updated_at": datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc),
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    for limiter in app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)
    return app.test_client()


@pytest.mark.parametrize(
    ("password", "usable"),
    [("1234567", False), ("12345678", True), ("x" * 128, True), ("x" * 129, False), (None, False), (12345678, False)],
)
def test_a_new_password_has_8_to_128_characters(password, usable):
    assert (password_reset.password_problem(password) is None) is usable


def test_a_link_names_its_account_until_the_account_changes():
    token = password_reset.issue_reset_token(SECRET, USER)
    user_id, fingerprint = password_reset._token_claims(SECRET, token)

    assert user_id == 7
    assert fingerprint == password_reset._fingerprint(SECRET, USER)
    # A new password, or any later change to the account, gives another fingerprint.
    assert fingerprint != password_reset._fingerprint(SECRET, {**USER, "password_hash": hash_password("x" * 8)})
    assert fingerprint != password_reset._fingerprint(
        SECRET, {**USER, "updated_at": USER["updated_at"] + timedelta(microseconds=1)}
    )
    # The token says which account, never anything about its password.
    assert USER["password_hash"] not in token and "old-password" not in token


@pytest.mark.parametrize(
    "token",
    [None, "", "x" * 513, "not-a-token", 12],
)
def test_a_malformed_link_is_refused(token):
    with pytest.raises(password_reset.PasswordChangeRefused, match="invalid or has expired"):
        password_reset._token_claims(SECRET, token)


def test_a_link_signed_with_another_key_or_changed_is_refused():
    token = password_reset.issue_reset_token(SECRET, USER)
    with pytest.raises(password_reset.PasswordChangeRefused):
        password_reset._token_claims("another-key-0123456789-abcdefghijklmnop", token)
    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(password_reset.PasswordChangeRefused):
        password_reset._token_claims(SECRET, tampered)
    # Another signed value (here, a JWT made with the same key) is not a reset link.
    jwt_app = Flask(__name__)
    jwt_app.config["JWT_SECRET_KEY"] = SECRET
    JWTManager(jwt_app)
    with jwt_app.app_context():
        session_token = create_access_token(identity="7")
    with pytest.raises(password_reset.PasswordChangeRefused):
        password_reset._token_claims(SECRET, session_token)


def test_a_link_expires_after_30_minutes(monkeypatch):
    issued = 1_800_000_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _self: issued)
    token = password_reset.issue_reset_token(SECRET, USER)

    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _self: issued + 30 * 60)
    assert password_reset._token_claims(SECRET, token)[0] == 7
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _self: issued + 30 * 60 + 1)
    with pytest.raises(password_reset.PasswordChangeRefused, match="expired"):
        password_reset._token_claims(SECRET, token)


def test_asking_for_a_link_answers_the_same_whoever_asks(client, monkeypatch):
    spawned = []
    monkeypatch.setattr(password_routes, "_spawn", lambda function, *args, **kwargs: spawned.append(
        (function, args, kwargs)
    ))
    # The request itself never looks the account up.
    monkeypatch.setattr(password_reset, "db_connection", lambda: pytest.fail("looked up during the request"))

    answers = [
        client.post("/api/auth/forgot-password", json={"email": email},
                    headers={"User-Agent": "Browser/1.0"}, environ_base={"REMOTE_ADDR": "203.0.113.9"})
        for email in ("Staff@Example.com ", "nobody@example.com")
    ]

    assert [answer.status_code for answer in answers] == [200, 200]
    assert answers[0].get_json() == answers[1].get_json() == {
        "status": "success",
        "message": "If a staff account uses that address, we sent it a link to choose a new password. "
                   "The link works for 30 minutes.",
    }
    assert [args for _function, args, _kwargs in spawned] == [("staff@example.com",), ("nobody@example.com",)]
    function, _args, kwargs = spawned[0]
    assert function is password_reset.send_reset_link
    assert kwargs == {
        "secret": app.config["JWT_SECRET_KEY"], "ip_address": "203.0.113.9", "user_agent": "Browser/1.0",
    }


@pytest.mark.parametrize("payload", [None, {}, {"email": "not-an-email"}, {"email": 5}, {"email": "a@" + "b" * 260 + ".com"}])
def test_asking_for_a_link_needs_an_email_address(client, monkeypatch, payload):
    monkeypatch.setattr(password_routes, "_spawn", lambda *args, **kwargs: pytest.fail("spawned"))

    response = client.post("/api/auth/forgot-password", json=payload)

    assert response.status_code == 400
    assert response.get_json()["message"] == "Enter a valid email address."


def test_reset_is_off_in_the_demo(client, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setattr(password_routes, "_spawn", lambda *args, **kwargs: pytest.fail("spawned"))

    for path, payload in (
        ("/api/auth/forgot-password", {"email": "staff@example.com"}),
        ("/api/auth/reset-password", {"token": "x", "password": "new-password-1"}),
    ):
        response = client.post(path, json=payload)
        assert response.status_code == 403
        assert response.get_json()["message"] == (
            "Password reset is off in the demo, because the demo sends no email."
        )


def test_reset_answers_what_went_wrong(client, monkeypatch):
    calls = []

    def refuse(token, password, *, secret):
        calls.append((token, password, secret))
        raise password_reset.PasswordChangeRefused(password_reset.INVALID_LINK)

    monkeypatch.setattr(password_routes, "reset_with_token", refuse)

    short = client.post("/api/auth/reset-password", json={"token": "abc", "password": "short"})
    assert short.status_code == 400
    assert short.get_json()["message"] == "Use a password of 8 to 128 characters."
    assert calls == []

    refused = client.post("/api/auth/reset-password", json={"token": "abc", "password": "new-password-1"})
    assert refused.status_code == 400
    assert refused.get_json()["message"] == "This reset link is invalid or has expired. Ask for a new one."
    assert calls == [("abc", "new-password-1", app.config["JWT_SECRET_KEY"])]

    monkeypatch.setattr(password_routes, "reset_with_token", lambda *args, **kwargs: 7)
    done = client.post("/api/auth/reset-password", json={"token": "abc", "password": "new-password-1"})
    assert done.status_code == 200
    assert done.get_json()["message"] == "Your password was changed. Sign in with the new one."


def _staff_headers(user_id=7, role="interviewer"):
    with app.app_context():
        token = create_access_token(identity=str(user_id), additional_claims={"role": role})
    return {"Authorization": f"Bearer {token}"}


def test_changing_a_password_needs_a_session(client):
    response = client.post("/api/auth/change-password", json={
        "current_password": "old-password-1", "new_password": "new-password-1",
    })
    assert response.status_code == 401


def test_a_wrong_current_password_does_not_end_the_session(client, monkeypatch):
    def refuse(*_args):
        raise password_reset.PasswordChangeRefused(password_reset.WRONG_PASSWORD)

    monkeypatch.setattr(password_routes, "change_own_password", refuse)

    response = client.post("/api/auth/change-password", headers=_staff_headers(), json={
        "current_password": "guess-1234", "new_password": "new-password-1",
    })

    # 401 would make the browser sign the person out.
    assert response.status_code == 400
    assert response.get_json()["message"] == "Your current password is not right."


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"new_password": "new-password-1"}, "Enter your current password."),
        ({"current_password": "", "new_password": "new-password-1"}, "Enter your current password."),
        ({"current_password": "old-password-1", "new_password": "short"}, "Use a password of 8 to 128 characters."),
    ],
)
def test_changing_a_password_checks_both_fields(client, monkeypatch, payload, message):
    monkeypatch.setattr(password_routes, "change_own_password", lambda *args: pytest.fail("changed"))

    response = client.post("/api/auth/change-password", headers=_staff_headers(), json=payload)

    assert response.status_code == 400
    assert response.get_json()["message"] == message


def test_a_changed_password_comes_with_a_new_session(client, monkeypatch):
    changed = {**USER, "updated_at": USER["updated_at"] + timedelta(minutes=5)}
    seen = []
    monkeypatch.setattr(password_routes, "change_own_password", lambda *args: seen.append(args) or changed)

    response = client.post("/api/auth/change-password", headers=_staff_headers(), json={
        "current_password": "old-password-1", "new_password": "new-password-1",
    })

    assert response.status_code == 200
    body = response.get_json()
    assert body["message"] == "Password changed. Your other sessions were signed out."
    assert body["data"]["user"] == {
        "id": 7, "email": "staff@example.com", "role": "interviewer", "name": "Staff Member", "sector_id": None,
    }
    assert body["data"]["access_token"]
    assert seen == [(7, "old-password-1", "new-password-1")]


def test_the_demo_accounts_keep_their_passwords(client, monkeypatch):
    def refuse(*_args):
        raise password_reset.DemoAccountRefused(password_reset.DEMO_ACCOUNT)

    monkeypatch.setattr(password_routes, "change_own_password", refuse)

    response = client.post("/api/auth/change-password", headers=_staff_headers(), json={
        "current_password": "old-password-1", "new_password": "new-password-1",
    })

    assert response.status_code == 403
    assert response.get_json()["message"] == "The demo accounts' passwords cannot be changed."


def test_shared_demo_accounts_are_recognised_only_in_demo_mode(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    assert password_reset.is_shared_demo_account(" Demo.Admin@hiresense.demo")
    assert not password_reset.is_shared_demo_account("staff@example.com")
    monkeypatch.setenv("DEMO_MODE", "false")
    assert not password_reset.is_shared_demo_account("demo.admin@hiresense.demo")


def test_the_reset_email_carries_the_link_and_the_log_only_its_subject(monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    sent, logged = [], []
    service = email_service.EmailService(provider="smtp")
    monkeypatch.setattr(service, "_send_via_smtp", lambda *args, **kwargs: sent.append((args, kwargs)) or True)
    monkeypatch.setattr(service, "_smtp_is_configured", lambda: True)
    monkeypatch.setattr(email_service, "log_email", lambda **row: logged.append(row))
    link = "https://hiring.example/reset-password#token=abc.def.ghi"

    assert service.send_password_reset("staff@example.com", "Staff <Member>", link, 30) is True

    ((args, _kwargs),) = sent
    recipient, name, subject, html_body, text_body = args[:5]
    assert (recipient, name, subject) == ("staff@example.com", "Staff <Member>", "Reset your HireSense password")
    assert 'href="https://hiring.example/reset-password#token=abc.def.ghi"' in html_body
    assert "Staff &lt;Member&gt;" in html_body and "within 30 minutes" in html_body
    assert link in text_body
    assert logged == [{
        "recipient_email": "staff@example.com", "recipient_name": "Staff <Member>",
        "email_type": "password_reset", "subject": "Reset your HireSense password",
        "status": "sent", "error_message": None, "provider_message_id": None,
    }]
    assert link not in repr(logged)


def test_a_bad_reset_link_is_never_sent(monkeypatch):
    logged = []
    service = email_service.EmailService(provider="smtp")
    monkeypatch.setattr(service, "_send_email", lambda **kwargs: pytest.fail("sent"))
    monkeypatch.setattr(email_service, "log_email", lambda **row: logged.append(row))

    assert service.send_password_reset("staff@example.com", "Staff", "javascript:alert(1)", 30) is False
    assert logged[0]["status"] == "failed" and logged[0]["error_message"] == "invalid reset link"


def test_reset_links_point_at_the_configured_site_whatever_the_request_says(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("FRONTEND_URL", "https://hiring.example/")
    emails = []
    monkeypatch.setattr(password_reset, "send_password_reset", lambda *args: emails.append(args) or True)

    class _Cursor:
        def __init__(self):
            self.rowcount = 0

        def execute(self, *_args):
            pass

        def fetchone(self):
            return dict(USER)

    class _Connection:
        def cursor(self, **_kwargs):
            return _Cursor()

        def commit(self):
            pass

    class _Managed:
        def __enter__(self):
            return _Connection()

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(password_reset, "db_connection", _Managed)
    with Flask(__name__).test_request_context(headers={"Origin": "https://attacker.example"}):
        assert password_reset.send_reset_link("staff@example.com", secret=SECRET) is True

    ((email, name, link, minutes),) = emails
    assert (email, name, minutes) == ("staff@example.com", "Staff Member", 30)
    assert link.startswith("https://hiring.example/reset-password#token=")
    token = link.split("#token=", 1)[1]
    assert password_reset._token_claims(SECRET, token)[0] == 7


def test_password_endpoints_are_rate_limited(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    test_app = Flask(__name__)
    test_app.add_url_rule(
        "/forgot", endpoint="password.forgot_password", view_func=lambda: {"status": "ok"}, methods=["POST"],
    )
    init_rate_limiting(test_app)
    client = test_app.test_client()

    # One address: 3 requests in 15 minutes, whoever sends them.
    statuses = [
        client.post("/forgot", json={"email": "Staff@Example.com"},
                    environ_base={"REMOTE_ADDR": f"198.51.100.{index}"}).status_code
        for index in range(4)
    ]
    assert statuses == [200, 200, 200, 429]
    assert client.post("/forgot", json={"email": "other@example.com"},
                       environ_base={"REMOTE_ADDR": "198.51.100.9"}).status_code == 200
    # One address sending to many: 5 a minute.
    many = [
        client.post("/forgot", json={"email": f"person{index}@example.com"},
                    environ_base={"REMOTE_ADDR": "203.0.113.5"}).status_code
        for index in range(6)
    ]
    assert many == [200] * 5 + [429]
