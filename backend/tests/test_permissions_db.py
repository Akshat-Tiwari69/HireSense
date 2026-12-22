"""The last super admin cannot be removed, on a real PostgreSQL (#84).

Skipped unless HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL
name a database with the current schema whose name ends in _ci or _test.
"""

import os
import re
import secrets
import threading

import psycopg2
import pytest
from flask_jwt_extended import create_access_token

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)
DOMAIN = "permissions-test.invalid"


def _sql(query, params=()):
    connection = psycopg2.connect(OWNER_URL)
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall() if cursor.description else None
    finally:
        connection.close()


def _clean():
    _sql("DELETE FROM audit_log WHERE user_email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))


@pytest.fixture
def staff(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    monkeypatch.setenv("DATABASE_URL", APP_URL)
    monkeypatch.setenv("DEMO_MODE", "false")

    import app as app_module
    import db_config

    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    # The tokens below are made by hand, so they carry no account version.
    monkeypatch.setitem(app_module.app.config, "JWT_SKIP_USER_VERSION_CHECK", True)
    for limiter in app_module.app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)
    _clean()
    assert _sql("SELECT COUNT(*) FROM users WHERE role = 'super_admin'")[0][0] == 0

    def create(role):
        user_id = _sql(
            "INSERT INTO users (email, password_hash, role, name) VALUES (%s, 'x', %s, 'Staff') "
            "RETURNING id",
            (f"{secrets.token_hex(4)}@{DOMAIN}", role),
        )[0][0]
        with app_module.app.app_context():
            token = create_access_token(identity=str(user_id), additional_claims={"role": role})

        def call(method, target, **options):
            return app_module.app.test_client().open(
                f"/api/admin/users/{target}", method=method,
                headers={"Authorization": f"Bearer {token}"}, **options,
            )
        return user_id, call

    yield create
    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _clean()


def _super_admins():
    return {row[0] for row in _sql("SELECT id FROM users WHERE role = 'super_admin'")}


def test_the_last_super_admin_cannot_step_down(staff):
    only, call = staff("super_admin")

    response = call("PUT", only, json={"role": "admin"})
    assert response.status_code == 409
    assert "last super admin" in response.get_json()["message"]
    assert _super_admins() == {only}
    # Changes that keep the role are fine.
    assert call("PUT", only, json={"name": "Renamed", "role": "super_admin"}).status_code == 200

    spare, _ = staff("super_admin")
    assert call("PUT", only, json={"role": "admin"}).status_code == 200
    assert _super_admins() == {spare}


def test_the_last_super_admin_cannot_be_deleted(staff):
    only, _ = staff("super_admin")
    # A super admin demoted after signing in still holds a token in this request.
    demoted, call = staff("super_admin")
    _sql("UPDATE users SET role = 'admin' WHERE id = %s", (demoted,))

    assert call("DELETE", only).status_code == 409
    assert _super_admins() == {only}


def test_two_super_admins_cannot_remove_each_other_at_once(staff):
    first, first_call = staff("super_admin")
    second, second_call = staff("super_admin")
    codes = []
    start = threading.Barrier(2)

    def demote(call, target):
        start.wait()
        codes.append(call("PUT", target, json={"role": "admin"}).status_code)

    threads = [
        threading.Thread(target=demote, args=(first_call, second)),
        threading.Thread(target=demote, args=(second_call, first)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(codes) == [200, 409]
    assert len(_super_admins()) == 1
