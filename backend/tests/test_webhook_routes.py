"""Resend's signed delivery reports (#89)."""

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask

import webhook_routes

KEY = b"0123456789abcdef01234567"
SECRET = "whsec_" + base64.b64encode(KEY).decode()


@pytest.fixture
def report(monkeypatch):
    """Post a report; ``saved`` keeps what was recorded."""
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", SECRET)
    app = Flask(__name__)
    app.register_blueprint(webhook_routes.webhook_bp, url_prefix="/api/webhooks")
    saved = []

    def record(message_id, status, reason):
        saved.append((message_id, status, reason))
        return message_id != "unknown"

    monkeypatch.setattr(webhook_routes, "record_delivery", record)

    def post(event, *, key=KEY, timestamp=None, signature=None, body=None):
        body = json.dumps(event).encode() if body is None else body
        timestamp = str(int(time.time()) if timestamp is None else timestamp)
        digest = hmac.new(key, f"msg_1.{timestamp}.".encode() + body, hashlib.sha256).digest()
        return app.test_client().post("/api/webhooks/resend", data=body, headers={
            "svix-id": "msg_1", "svix-timestamp": timestamp,
            "svix-signature": signature or f"v1,{base64.b64encode(digest).decode()}",
        })

    post.saved = saved
    return post


def _event(kind="email.bounced", message_id="re_1", age_seconds=600, **data):
    created = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return {"type": kind, "created_at": created.isoformat(), "data": {"email_id": message_id, **data}}


def test_the_published_example_of_the_signature_scheme_is_accepted():
    # The values Svix documents for checking an implementation.
    headers = {
        "svix-id": "msg_p5jXN8AQM9LWM0D4loKWxJek", "svix-timestamp": "1614265330",
        "svix-signature": "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=",
    }
    key = base64.b64decode("MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")
    body = b'{"test": 2432232314}'
    assert webhook_routes.signature_is_valid(key, headers, body, 1614265330)
    assert not webhook_routes.signature_is_valid(key, headers, body + b" ", 1614265330)


def test_delivery_and_bounces_are_saved(report):
    assert report(_event("email.delivered")).status_code == 200
    assert report(_event(bounce={"message": "No such\n user", "type": "Permanent"})).status_code == 200
    assert report(_event("email.suppressed")).status_code == 200
    assert report(_event("email.opened")).status_code == 200
    assert report.saved == [
        ("re_1", "delivered", None),
        ("re_1", "bounced", "The address did not accept the email: No such user"),
        ("re_1", "bounced", webhook_routes._NOT_DELIVERED["email.suppressed"]),
    ]


@pytest.mark.parametrize("options", [
    {"key": b"another key"}, {"signature": "v1,"}, {"signature": "v2,abc"}, {"signature": "v1,é"},
    {"timestamp": 1614265330}, {"timestamp": "9" * 11}, {"timestamp": "²"}, {"timestamp": ""},
])
def test_an_unsigned_old_or_forged_report_changes_nothing(report, options):
    if isinstance(options.get("timestamp"), str) and not options["timestamp"].isascii():
        assert not webhook_routes.signature_is_valid(
            KEY, {"svix-id": "m", "svix-timestamp": options["timestamp"], "svix-signature": "v1,a"}, b"", 0)
        return
    if "é" in options.get("signature", ""):
        assert not webhook_routes.signature_is_valid(
            KEY, {"svix-id": "m", "svix-timestamp": "0", "svix-signature": options["signature"]}, b"", 0)
        return
    assert report(_event(), **options).status_code == 401
    assert report.saved == []


def test_a_second_signature_is_accepted_while_the_secret_is_replaced(report):
    event = _event()
    body = json.dumps(event).encode()
    now = str(int(time.time()))
    digest = base64.b64encode(hmac.new(KEY, f"msg_1.{now}.".encode() + body, hashlib.sha256).digest()).decode()
    assert report(event, body=body, timestamp=now, signature=f"v1,b2xk v1,{digest}").status_code == 200


def test_a_report_that_overtakes_the_log_is_asked_for_again(report):
    assert report(_event(message_id="unknown", age_seconds=3)).status_code == 404
    # Later it is someone else's email from the same Resend account.
    assert report(_event(message_id="unknown")).status_code == 200


@pytest.mark.parametrize("body", [b"nonsense", b"[]", b'{"type": "email.bounced"}', b'{"type": 1, "data": {"email_id": "x"}}'])
def test_a_signed_report_that_makes_no_sense_is_refused(report, body):
    assert report(None, body=body).status_code == 400


def test_a_database_problem_makes_resend_try_again(report, monkeypatch):
    def fail(*_args):
        raise RuntimeError("down")

    monkeypatch.setattr(webhook_routes, "record_delivery", fail)
    assert report(_event()).status_code == 500


@pytest.mark.parametrize("secret", ["", "whsec_not base64!"])
def test_without_a_usable_secret_reports_are_refused(report, monkeypatch, secret):
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", secret)
    assert report(_event()).status_code == 503
    assert report.saved == []
