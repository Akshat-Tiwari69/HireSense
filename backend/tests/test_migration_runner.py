"""Unit tests for the database migration command and the numbered migrations."""

import pytest

import schema_version
from scripts import run_migration

# run_migration puts the repository root on the import path.
from database import validate_schema
from database.schema_migrations import (
    LEGACY_RECONCILIATION,
    AppliedMigration,
    MigrationError,
    checksum,
    discover_migrations,
    plan,
)


def test_migration_artifacts_are_canonical_and_present():
    schema = run_migration.SQL_ARTIFACTS["schema"]
    reconcile = run_migration.SQL_ARTIFACTS["reconcile"]

    assert schema.name == "schema_postgres.sql"
    assert schema.is_file()
    assert reconcile.name == "20260713_reconcile_canonical_schema.sql"
    assert reconcile.is_file()


def test_strip_outer_transaction_preserves_migration_body():
    sql = "-- reconciliation\nBEGIN;\nSELECT 1;\nCOMMIT;\n"

    stripped = run_migration._strip_outer_transaction(sql)

    assert stripped.startswith("-- reconciliation")
    assert "SELECT 1;" in stripped
    assert "BEGIN;" not in stripped
    assert "COMMIT;" not in stripped


def test_missing_database_url_fails_before_connecting(monkeypatch):
    monkeypatch.setattr(run_migration, "_load_environment", lambda: None)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_ADMIN_URL", raising=False)

    assert run_migration.main(["--schema"]) == 2


def test_legacy_postgres_url_is_normalized(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@host/database")

    assert run_migration._database_url().startswith("postgresql://")


def test_migration_verifier_rejects_removed_reverse_assessment_link():
    assert (
        "scheduled_assessments",
        "assessment_id",
    ) in run_migration.FORBIDDEN_COLUMNS


def test_production_migration_requires_separate_administrator_url(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("DATABASE_ADMIN_URL", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://hiresense_app@database.example/hiresense"
        "?sslmode=verify-full",
    )

    with pytest.raises(RuntimeError, match="DATABASE_ADMIN_URL"):
        run_migration._database_url()


def test_production_migration_rejects_insecure_administrator_transport(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv(
        "DATABASE_ADMIN_URL",
        "postgresql://postgres@database.example/hiresense?sslmode=prefer",
    )

    with pytest.raises(RuntimeError, match="sslmode"):
        run_migration._database_url()


@pytest.mark.parametrize("sslmode", ["require", "verify-ca"])
def test_production_migration_requires_full_administrator_certificate_verification(
    monkeypatch, sslmode
):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv(
        "DATABASE_ADMIN_URL",
        "postgresql://postgres@database.example/hiresense"
        f"?sslmode={sslmode}",
    )

    with pytest.raises(RuntimeError, match="verify-full"):
        run_migration._database_url()


def test_production_runtime_credentials_require_hiresense_role(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://postgres:unit-test-value@database.example/hiresense"
        "?sslmode=verify-full",
    )

    with pytest.raises(RuntimeError, match="hiresense_app"):
        run_migration._runtime_database_password()


class RoleProvisionCursor:
    def __init__(self, role_attributes):
        self.role_attributes = role_attributes
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((str(query), params))

    def fetchone(self):
        return self.role_attributes

    def fetchall(self):
        return []


def test_runtime_role_is_provisioned_without_administrative_attributes():
    cursor = RoleProvisionCursor(role_attributes=None)

    run_migration._provision_runtime_role(cursor, "unit-test-value")

    create_sql, params = cursor.calls[1]
    assert "CREATE ROLE hiresense_app" in create_sql
    assert "VALID UNTIL 'infinity'" in create_sql
    assert "CONNECTION LIMIT -1" in create_sql
    assert params == ("unit-test-value",)
    assert "NOSUPERUSER" not in create_sql
    assert "NOREPLICATION" not in create_sql
    assert "NOBYPASSRLS" not in create_sql
    assert any("RESET ALL" in query for query, _params in cursor.calls)


def test_existing_runtime_role_does_not_reapply_superuser_only_attributes():
    cursor = RoleProvisionCursor(role_attributes=(False, False, False))

    run_migration._provision_runtime_role(cursor, "unit-test-value")

    alter_sql, params = cursor.calls[1]
    assert "ALTER ROLE hiresense_app" in alter_sql
    assert "NOSUPERUSER" not in alter_sql
    assert "NOREPLICATION" not in alter_sql
    assert "NOBYPASSRLS" not in alter_sql
    assert params == ("unit-test-value",)


def test_privileged_runtime_role_is_rejected_before_alter():
    cursor = RoleProvisionCursor(role_attributes=(True, False, False))

    with pytest.raises(RuntimeError, match="privileged attributes"):
        run_migration._provision_runtime_role(cursor, "unit-test-value")

    assert len(cursor.calls) == 1


# --- Numbered, checksummed migrations (#67) ---------------------------------

def write_migrations(directory, files):
    for name, sql in files.items():
        (directory / name).write_text(sql, encoding="utf-8")
    return directory


def applied(migration, recorded_checksum=None):
    return AppliedMigration(
        version=migration.version,
        name=migration.name,
        checksum=recorded_checksum or migration.checksum,
        method="migration",
        applied_at=None,
    )


def test_migrations_are_discovered_in_order_without_the_legacy_reconciliation(tmp_path):
    write_migrations(tmp_path, {
        "0002_add_reviewer_note.sql": "ALTER TABLE candidates ADD COLUMN reviewer_note TEXT;\n",
        "0001_baseline.sql": "CREATE TABLE IF NOT EXISTS sectors (id SERIAL PRIMARY KEY);\n",
        LEGACY_RECONCILIATION.name: "BEGIN;\nSELECT 1;\nCOMMIT;\n",
        "README.txt": "not a migration",
    })

    migrations = discover_migrations(tmp_path)

    assert [migration.label for migration in migrations] == [
        "0001_baseline",
        "0002_add_reviewer_note",
    ]
    assert migrations[1].checksum == checksum(migrations[1].sql)


@pytest.mark.parametrize("name", ["2_add_note.sql", "0002-add-note.sql", "0002_Add_Note.sql", "add_note.sql"])
def test_badly_named_migration_files_are_refused(tmp_path, name):
    write_migrations(tmp_path, {"0001_baseline.sql": "SELECT 1;\n", name: "SELECT 1;\n"})

    with pytest.raises(MigrationError, match="NNNN_lowercase_name.sql"):
        discover_migrations(tmp_path)


def test_gaps_and_duplicate_versions_are_refused(tmp_path):
    write_migrations(tmp_path, {"0001_baseline.sql": "SELECT 1;\n", "0003_late.sql": "SELECT 1;\n"})
    with pytest.raises(MigrationError, match="without gaps"):
        discover_migrations(tmp_path)

    write_migrations(tmp_path, {"0002_first.sql": "SELECT 1;\n", "0002_second.sql": "SELECT 1;\n"})
    (tmp_path / "0003_late.sql").unlink()
    with pytest.raises(MigrationError, match="share version 0002"):
        discover_migrations(tmp_path)


@pytest.mark.parametrize("sql", [
    "BEGIN;\nALTER TABLE users ADD COLUMN nickname TEXT;\nCOMMIT;\n",
    "ALTER TABLE users ADD COLUMN nickname TEXT;\nCOMMIT;\n",
    "START TRANSACTION;\nSELECT 1;\n",
    "SAVEPOINT before_change;\nSELECT 1;\n",
    "CREATE INDEX CONCURRENTLY idx_users_name ON users(name);\n",
])
def test_statements_that_break_the_single_transaction_are_refused(tmp_path, sql):
    write_migrations(tmp_path, {"0001_baseline.sql": "SELECT 1;\n", "0002_change.sql": sql})

    with pytest.raises(MigrationError, match="0002_change.sql"):
        discover_migrations(tmp_path)


def test_plpgsql_blocks_and_comments_are_not_mistaken_for_transaction_control(tmp_path):
    write_migrations(tmp_path, {
        "0001_baseline.sql": "SELECT 1;\n",
        "0002_backfill.sql": (
            "-- Do not add COMMIT; the runner owns the transaction.\n"
            "DO $$\nBEGIN\n    BEGIN\n        UPDATE users SET name = name;\n"
            "    EXCEPTION WHEN others THEN NULL;\n    END;\nEND\n$$;\n"
        ),
    })

    assert len(discover_migrations(tmp_path)) == 2


def test_checksum_ignores_windows_line_endings_and_a_byte_order_mark():
    sql = "ALTER TABLE users ADD COLUMN nickname TEXT;\nSELECT 1;\n"

    assert checksum("﻿" + sql.replace("\n", "\r\n")) == checksum(sql)
    assert checksum(sql + "-- edited\n") != checksum(sql)


def three_migrations(tmp_path):
    return discover_migrations(write_migrations(tmp_path, {
        "0001_baseline.sql": "SELECT 1;\n",
        "0002_add_note.sql": "SELECT 2;\n",
        "0003_add_index.sql": "SELECT 3;\n",
    }))


def test_plan_runs_only_what_the_database_lacks(tmp_path):
    migrations = three_migrations(tmp_path)

    assert plan({}, migrations) == migrations
    assert plan({1: applied(migrations[0])}, migrations) == migrations[1:]
    assert plan({m.version: applied(m) for m in migrations}, migrations) == ()


def test_plan_refuses_a_migration_changed_after_it_was_applied(tmp_path):
    migrations = three_migrations(tmp_path)
    history = {1: applied(migrations[0]), 2: applied(migrations[1], "0" * 64)}

    with pytest.raises(MigrationError, match="0002_add_note.sql changed after it was applied"):
        plan(history, migrations)


def test_plan_refuses_a_database_newer_than_the_checkout(tmp_path):
    migrations = three_migrations(tmp_path)
    history = {m.version: applied(m) for m in migrations}
    history[4] = AppliedMigration(4, "from_a_newer_release", "f" * 64, "migration", None)

    with pytest.raises(MigrationError, match="0004_from_a_newer_release"):
        plan(history, migrations)


def test_plan_refuses_a_gap_below_an_applied_migration(tmp_path):
    migrations = three_migrations(tmp_path)
    history = {1: applied(migrations[0]), 3: applied(migrations[2])}

    with pytest.raises(MigrationError, match="0002_add_note was never applied"):
        plan(history, migrations)


def test_release_requires_the_newest_migration_in_the_repository():
    migrations = discover_migrations()

    assert migrations[0].label == "0001_baseline"
    assert schema_version.REQUIRED_SCHEMA_VERSION == migrations[-1].version


def test_repository_migrations_pass_the_static_checks():
    assert validate_schema.validate_migration_files() == discover_migrations()


def test_reconcile_is_the_old_name_for_upgrade():
    parser = run_migration._build_parser()

    assert parser.parse_args(["--reconcile"]).mode == "upgrade"
    assert parser.parse_args(["--upgrade"]).mode == "upgrade"


def test_status_never_provisions_the_runtime_role(monkeypatch):
    def refuse_provisioning():
        raise AssertionError("--status must not read the runtime password")

    shown = []
    monkeypatch.setattr(run_migration, "_load_environment", lambda: None)
    monkeypatch.setattr(run_migration, "_database_url", lambda: "postgresql://localhost/test")
    monkeypatch.setattr(run_migration, "_runtime_database_password", refuse_provisioning)
    monkeypatch.setattr(
        run_migration, "_show_status", lambda url, migrations: shown.append(migrations) or 0
    )

    assert run_migration.main(["--status"]) == 0
    assert shown == [discover_migrations()]
