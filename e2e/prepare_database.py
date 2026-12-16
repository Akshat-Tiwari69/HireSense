"""Create the end-to-end test database: schema, migrations and staff accounts.

Usage (repository root, with backend/requirements.txt installed):

    E2E_DATABASE_ADMIN_URL=postgresql://postgres:postgres@localhost:5432/hiresense_e2e \\
    E2E_DATABASE_URL=postgresql://hiresense_app:e2e-only@localhost:5432/hiresense_e2e \\
    python e2e/prepare_database.py

The database is dropped and created again on every run, so every run starts
from the same empty state, and its name must end in ``_e2e``. The schema and
the numbered migrations are installed with ``backend/scripts/run_migration.py``,
exactly as on a new server. The staff accounts in ``e2e/staff.json`` get the
password in ``E2E_STAFF_PASSWORD`` (default ``hiresense-e2e-only``): this
database exists only for the tests.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn, parse_dsn
from werkzeug.security import generate_password_hash

E2E_DIR = Path(__file__).resolve().parent
ROOT = E2E_DIR.parent
DEFAULT_STAFF_PASSWORD = "hiresense-e2e-only"
# Roles Supabase provides; the schema's hardening revokes access from them.
SUPABASE_API_ROLES = ("anon", "authenticated")


class Refused(Exception):
    pass


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise Refused(f"Set {name}.")
    return value


def database_name(url: str) -> str:
    name = parse_dsn(url).get("dbname", "")
    if not name.endswith("_e2e"):
        raise Refused(
            f"Refusing to recreate {name or 'a database without a name'!r}: "
            "the end-to-end database's name must end in _e2e."
        )
    return name


def recreate_database(admin_url: str, name: str) -> None:
    maintenance = make_dsn(admin_url, dbname="postgres")
    connection = psycopg2.connect(maintenance)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            # FORCE ends sessions a backend left open from an earlier run.
            cursor.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            for role in SUPABASE_API_ROLES:
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if cursor.fetchone() is None:
                    cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    finally:
        connection.close()


def run_migrations(admin_url: str, app_url: str) -> None:
    environment = {
        **os.environ,
        "APP_ENV": "test",
        "DATABASE_ADMIN_URL": admin_url,
        "DATABASE_URL": app_url,
    }
    for mode in ("--schema", "--upgrade"):
        subprocess.run(
            [sys.executable, str(ROOT / "backend" / "scripts" / "run_migration.py"), mode],
            env=environment,
            check=True,
        )


def create_staff(admin_url: str, password: str) -> list[str]:
    staff = json.loads((E2E_DIR / "staff.json").read_text(encoding="utf-8"))
    password_hash = generate_password_hash(password)
    connection = psycopg2.connect(admin_url)
    try:
        with connection, connection.cursor() as cursor:
            for role, account in staff.items():
                cursor.execute(
                    "INSERT INTO users (email, password_hash, role, name) VALUES (%s, %s, %s, %s)",
                    (account["email"], password_hash, role, account["name"]),
                )
    finally:
        connection.close()
    return [f"{role} {account['email']}" for role, account in staff.items()]


def main() -> int:
    try:
        admin_url = _required("E2E_DATABASE_ADMIN_URL")
        app_url = _required("E2E_DATABASE_URL")
        name = database_name(admin_url)
        if database_name(app_url) != name:
            raise Refused("E2E_DATABASE_URL and E2E_DATABASE_ADMIN_URL must name the same database.")
        recreate_database(admin_url, name)
        run_migrations(admin_url, app_url)
        accounts = create_staff(admin_url, os.environ.get("E2E_STAFF_PASSWORD") or DEFAULT_STAFF_PASSWORD)
    except Refused as refused:
        print(refused, file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as failed:
        print(f"The migration command failed (exit {failed.returncode}).", file=sys.stderr)
        return 1
    print(f"Prepared {name}: schema, migrations and staff accounts ({', '.join(accounts)}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
