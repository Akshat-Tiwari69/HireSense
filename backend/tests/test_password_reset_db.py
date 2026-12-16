"""Staff password reset and change on a real PostgreSQL (#69).

Skipped unless HIRESENSE_TEST_DATABASE_URL (an owner, for set-up and clean-up)
and HIRESENSE_TEST_APP_DATABASE_URL (the runtime role the app uses) name a
database with the current schema; CI points both at its disposable database.
The tests touch only rows they create, and the database's name must end in
_ci or _test. Emails are captured instead of sent, and the work that follows
a reset request runs before the request returns.
"""

import os
import re
import secrets
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
import pytest
from itsdangerous.timed import TimestampSigner
from werkzeug.security import generate_password_hash

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)

DOMAIN = "password-reset.invalid"
PASSWORD = "first-password-1"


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
    _sql("DELETE FROM email_logs WHERE recipient_email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))


@pytest.fixture
def world(monkeypatch):
    name = _sql("SELECT current_database() AS name")[0]["name"]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")

    monkeypatch.setenv("DATABASE_URL", APP_URL)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setenv("FRONTEND_URL", "https://hiresense.invalid")

    import app as app_module
    import db_config
    import password_reset
    import password_routes

    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    flask_app = app_module.app
    monkeypatch.setitem(flask_app.config, "JWT_SKIP_USER_VERSION_CHECK", False)
    for limiter in flask_app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)
    # What happens after the answer runs before it, so the test can see it.
    monkeypatch.setattr(password_routes, "_spawn", lambda function, *args, **kwargs: function(*args, **kwargs))
    emails = []
    monkeypatch.setattr(
        password_reset, "send_password_reset",
        lambda email, name, link, minutes: emails.append({"to": email, "link": link, "minutes": minutes}) or True,
    )

    first_entry = _sql("SELECT COALESCE(MAX(id), 0) + 1 AS next FROM audit_log")[0]["next"]
    _clean(first_entry)
    suffix = secrets.token_hex(3)
    email = f"staff-{suffix}@{DOMAIN}"
    user_id = _sql(
        "INSERT INTO users (email, password_hash, role, name) VALUES (%s, %s, 'interviewer', 'Rhea Rao') "
        "RETURNING id",
        (email, generate_password_hash(PASSWORD)),
    )[0]["id"]

    client = flask_app.test_client()

    def login(password, address=email):
        return client.post("/api/auth/login", json={"email": address, "password": password})

    def bearer(token):
        return {"Authorization": f"Bearer {token}"}

    yield {
        "client": client, "email": email, "user_id": user_id, "emails": emails, "login": login,
        "bearer": bearer, "first_entry": first_entry, "suffix": suffix,
    }

    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _clean(first_entry)


def _entries(world, action):
    return _sql(
        "SELECT user_id, user_email, entity_type, entity_id, details, ip_address "
        "FROM audit_log WHERE id >= %s AND action = %s ORDER BY id",
        (world["first_entry"], action),
    )


def _token(link):
    assert link.startswith("https://hiresense.invalid/reset-password#token=")
    return link.split("#token=", 1)[1]


def test_a_forgotten_password_is_reset_once_from_the_emailed_link(world):
    client, login, bearer = world["client"], world["login"], world["bearer"]
    old_session = login(PASSWORD).get_json()["data"]["access_token"]
    assert client.get("/api/auth/verify", headers=bearer(old_session)).status_code == 200

    asked = client.post("/api/auth/forgot-password", json={"email": world["email"].upper()},
                        environ_base={"REMOTE_ADDR": "203.0.113.7"})
    assert asked.status_code == 200
    ((email,),) = [world["emails"]]
    assert (email["to"], email["minutes"]) == (world["email"], 30)
    (request_entry,) = _entries(world, "request_password_reset")
    assert (request_entry["entity_type"], request_entry["entity_id"]) == ("user", world["user_id"])
    assert request_entry["user_id"] is None and request_entry["ip_address"] == "203.0.113.7"
    assert request_entry["details"]["actor"] == "visitor" and request_entry["details"]["delivered"] is True

    token = _token(email["link"])
    done = client.post("/api/auth/reset-password", json={"token": token, "password": "second-password-2"})
    assert done.status_code == 200, done.get_json()

    # The old password and every earlier session stop working; the new one works.
    assert client.get("/api/auth/verify", headers=bearer(old_session)).status_code == 401
    assert login(PASSWORD).status_code == 401
    assert login("second-password-2").status_code == 200
    (reset_entry,) = _entries(world, "reset_password")
    assert (reset_entry["user_id"], reset_entry["user_email"]) == (world["user_id"], world["email"])
    assert reset_entry["details"]["changes"] == {"password": "changed"}
    assert "second-password" not in str(reset_entry["details"])

    # The link works once.
    again = client.post("/api/auth/reset-password", json={"token": token, "password": "third-password-3"})
    assert again.status_code == 400
    assert again.get_json()["message"] == "This reset link is invalid or has expired. Ask for a new one."
    assert login("second-password-2").status_code == 200


def test_an_unknown_address_gets_the_same_answer_and_nothing_is_sent(world):
    client = world["client"]
    known = client.post("/api/auth/forgot-password", json={"email": world["email"]})
    unknown = client.post("/api/auth/forgot-password", json={"email": f"nobody-{world['suffix']}@{DOMAIN}"})

    assert (known.status_code, known.get_json()) == (unknown.status_code, unknown.get_json())
    assert [email["to"] for email in world["emails"]] == [world["email"]]
    assert len(_entries(world, "request_password_reset")) == 1


def test_a_link_ends_when_it_expires_or_the_account_changes(world, monkeypatch):
    client = world["client"]
    issued = 1_900_000_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _self: issued)
    client.post("/api/auth/forgot-password", json={"email": world["email"]})
    client.post("/api/auth/forgot-password", json={"email": world["email"]})
    first, second = (_token(email["link"]) for email in world["emails"])

    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _self: issued + 31 * 60)
    expired = client.post("/api/auth/reset-password", json={"token": first, "password": "second-password-2"})
    assert expired.status_code == 400

    # An admin's change to the account ends the links issued before it.
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _self: issued + 60)
    _sql("UPDATE users SET name = 'Rhea R.', updated_at = CURRENT_TIMESTAMP WHERE id = %s", (world["user_id"],))
    changed = client.post("/api/auth/reset-password", json={"token": second, "password": "second-password-2"})
    assert changed.status_code == 400
    assert world["login"](PASSWORD).status_code == 200
    assert _entries(world, "reset_password") == []


def test_signed_in_staff_change_their_password_and_other_sessions_end(world):
    client, login, bearer = world["client"], world["login"], world["bearer"]
    this_session = login(PASSWORD).get_json()["data"]["access_token"]
    other_session = login(PASSWORD).get_json()["data"]["access_token"]

    wrong = client.post("/api/auth/change-password", headers=bearer(this_session), json={
        "current_password": "not-my-password", "new_password": "second-password-2",
    })
    assert wrong.status_code == 400
    assert wrong.get_json()["message"] == "Your current password is not right."
    same = client.post("/api/auth/change-password", headers=bearer(this_session), json={
        "current_password": PASSWORD, "new_password": PASSWORD,
    })
    assert same.status_code == 400
    assert client.get("/api/auth/verify", headers=bearer(this_session)).status_code == 200

    changed = client.post("/api/auth/change-password", headers=bearer(this_session), json={
        "current_password": PASSWORD, "new_password": "second-password-2",
    })
    assert changed.status_code == 200, changed.get_json()
    new_session = changed.get_json()["data"]["access_token"]

    assert client.get("/api/auth/verify", headers=bearer(new_session)).status_code == 200
    assert client.get("/api/auth/verify", headers=bearer(this_session)).status_code == 401
    assert client.get("/api/auth/verify", headers=bearer(other_session)).status_code == 401
    assert login(PASSWORD).status_code == 401
    assert login("second-password-2").status_code == 200
    (entry,) = _entries(world, "change_password")
    assert (entry["user_id"], entry["entity_id"]) == (world["user_id"], world["user_id"])
    assert entry["details"]["changes"] == {"password": "changed"}


def test_visitors_cannot_change_a_shared_demo_accounts_password(world, monkeypatch):
    client = world["client"]
    demo_email = "demo.interviewer@hiresense.demo"
    existing = _sql("SELECT id FROM users WHERE lower(email) = %s", (demo_email,))
    if existing:
        pytest.skip("this database already has the demo accounts")
    _sql(
        "INSERT INTO users (email, password_hash, role, name) VALUES (%s, %s, 'interviewer', 'Demo')",
        (demo_email, generate_password_hash(PASSWORD)),
    )
    try:
        monkeypatch.setenv("DEMO_MODE", "true")
        session = client.post("/api/auth/demo-login", json={"role": "interviewer"}).get_json()["data"]
        refused = client.post("/api/auth/change-password", headers=world["bearer"](session["access_token"]), json={
            "current_password": PASSWORD, "new_password": "second-password-2",
        })
        assert refused.status_code == 403
        assert refused.get_json()["message"] == "The demo accounts' passwords cannot be changed."
        assert client.post("/api/auth/forgot-password", json={"email": demo_email}).status_code == 403
        assert world["emails"] == []
    finally:
        _sql("DELETE FROM users WHERE lower(email) = %s", (demo_email,))
