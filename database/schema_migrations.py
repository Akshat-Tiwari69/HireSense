"""Ordered, checksummed schema migrations for HireSense.

Each file in ``database/migrations`` named ``NNNN_lowercase_name.sql`` is one
migration. They run in version order, and the database records each in the
``schema_migrations`` table with the file's SHA-256, so a migration runs at most
once and a file changed after it was applied is refused instead of silently
diverging from what production ran.

Version 1 (``0001_baseline.sql``) is the canonical schema of December 2026, when
tracking started. ``schema_postgres.sql`` is always the baseline plus every later
migration: a fresh install runs it and records every version, an existing
database runs only what it lacks, and ``validate_schema.py`` checks that both
paths build the same schema. ``backend/scripts/run_migration.py`` is the command.

Every function that takes a cursor works in the cursor's current schema and
leaves committing to the caller, so a whole run is one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path
import re


DATABASE_DIR = Path(__file__).resolve().parent
MIGRATIONS_DIR = DATABASE_DIR / "migrations"
CANONICAL_SCHEMA = DATABASE_DIR / "schema_postgres.sql"
HARDENING = DATABASE_DIR / "hardening.sql"
# Brings installations from before July 2026 to the canonical schema. It is not
# a numbered migration: it runs once, before a database's baseline is recorded.
LEGACY_RECONCILIATION = MIGRATIONS_DIR / "20260713_reconcile_canonical_schema.sql"

HISTORY_TABLE = "schema_migrations"
BASELINE_VERSION = 1
# Tables whose presence means HireSense is installed in a schema.
CORE_TABLES = frozenset({
    "assessments",
    "candidates",
    "job_descriptions",
    "scheduled_assessments",
    "users",
})

_FILE_NAME = re.compile(r"^(?P<version>\d{4})_(?P<name>[a-z0-9]+(?:_[a-z0-9]+)*)\.sql$")
_TRANSACTION_CONTROL = re.compile(
    r"^\s*(?:BEGIN(?:\s+(?:WORK|TRANSACTION))?\s*;"
    r"|START\s+TRANSACTION\b"
    r"|(?:COMMIT|ROLLBACK)(?:\s+(?:WORK|TRANSACTION))?\s*;"
    r"|SAVEPOINT\b|RELEASE\s+SAVEPOINT\b)",
    re.IGNORECASE | re.MULTILINE,
)
_CONCURRENTLY = re.compile(r"\bCONCURRENTLY\b", re.IGNORECASE)

HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    method TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT schema_migrations_version_check CHECK (version > 0),
    CONSTRAINT schema_migrations_checksum_check CHECK (checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT schema_migrations_method_check
        CHECK (method IN ('fresh_install', 'baseline', 'migration'))
);

COMMENT ON TABLE schema_migrations IS
    'Applied database migrations. Written only by backend/scripts/run_migration.py.';
"""

# The API may read the history (its readiness check compares versions) and
# nothing else. Hardening grants every table to hiresense_app, so this runs after it.
HISTORY_HARDENING = """
DO $$
DECLARE
    target_schema TEXT := current_schema();
    database_role TEXT;
BEGIN
    EXECUTE format(
        'ALTER TABLE %I.schema_migrations ENABLE ROW LEVEL SECURITY', target_schema
    );
    EXECUTE format(
        'REVOKE ALL PRIVILEGES ON TABLE %I.schema_migrations FROM PUBLIC',
        target_schema
    );
    FOR database_role IN
        SELECT rolname
        FROM pg_roles
        WHERE rolname = ANY (ARRAY['anon', 'authenticated', 'hiresense_app'])
    LOOP
        EXECUTE format(
            'REVOKE ALL PRIVILEGES ON TABLE %I.schema_migrations FROM %I',
            target_schema, database_role
        );
    END LOOP;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hiresense_app') THEN
        EXECUTE format(
            'GRANT SELECT ON TABLE %I.schema_migrations TO hiresense_app',
            target_schema
        );
        IF NOT EXISTS (
            SELECT 1
            FROM pg_policies
            WHERE schemaname = target_schema
              AND tablename = 'schema_migrations'
              AND policyname = 'hiresense_read_schema_version'
        ) THEN
            EXECUTE format(
                'CREATE POLICY hiresense_read_schema_version ON %I.schema_migrations '
                'FOR SELECT TO hiresense_app USING (true)',
                target_schema
            );
        END IF;
    END IF;
END
$$;
"""


class MigrationError(RuntimeError):
    """Raised when migrations cannot be applied safely."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    sql: str
    checksum: str

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


@dataclass(frozen=True)
class AppliedMigration:
    version: int
    name: str
    checksum: str
    method: str
    applied_at: datetime | None

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


def checksum(text: str) -> str:
    """SHA-256 of a migration's text, ignoring a byte-order mark and CRLF endings.

    A Windows checkout must not look like an edited file.
    """
    normalized = text.removeprefix("﻿").replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _without_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql)


def read_sql(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def strip_outer_transaction(sql: str) -> str:
    """Remove the legacy reconciliation file's own BEGIN/COMMIT.

    The runner owns the transaction, so it can check, apply, verify and roll
    everything back together.
    """
    without_begin, begin_count = re.subn(r"(?im)^\s*BEGIN;\s*", "", sql, count=1)
    without_commit, commit_count = re.subn(r"(?im)\s*COMMIT;\s*$", "", without_begin, count=1)
    if begin_count != 1 or commit_count != 1:
        raise ValueError("reconciliation SQL must have one outer BEGIN/COMMIT pair")
    return without_commit


def legacy_reconciliation_sql() -> str:
    return strip_outer_transaction(read_sql(LEGACY_RECONCILIATION))


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> tuple[Migration, ...]:
    """Every numbered migration, in order; refuses names, gaps and SQL it cannot run."""
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        if path.name == LEGACY_RECONCILIATION.name:
            continue
        match = _FILE_NAME.match(path.name)
        if match is None:
            raise MigrationError(
                f"{path.name}: name migrations NNNN_lowercase_name.sql, "
                "numbered after the newest one"
            )
        sql = read_sql(path)
        statements = _without_comments(sql)
        if _TRANSACTION_CONTROL.search(statements):
            raise MigrationError(
                f"{path.name}: remove BEGIN, COMMIT and savepoints; the migration "
                "command runs every pending migration in one transaction"
            )
        if _CONCURRENTLY.search(statements):
            raise MigrationError(
                f"{path.name}: CONCURRENTLY cannot run inside the migration transaction"
            )
        migrations.append(Migration(
            version=int(match.group("version")),
            name=match.group("name"),
            path=path,
            sql=sql,
            checksum=checksum(sql),
        ))

    versions = [migration.version for migration in migrations]
    duplicates = sorted({version for version in versions if versions.count(version) > 1})
    if duplicates:
        raise MigrationError(
            "two migrations share version "
            + ", ".join(f"{version:04d}" for version in duplicates)
            + "; renumber the newer one"
        )
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(
            "migrations must be numbered 0001, 0002, ... without gaps; found "
            + ", ".join(f"{version:04d}" for version in versions)
        )
    if not migrations:
        raise MigrationError(f"no migrations found in {directory}")
    return tuple(migrations)


def _database_message(error: Exception) -> str:
    """PostgreSQL's one-line reason, without the statement or row values."""
    primary = getattr(getattr(error, "diag", None), "message_primary", None)
    return primary or type(error).__name__


def _scalar(cursor, query: str, parameters: tuple = ()):
    cursor.execute(query, parameters)
    row = cursor.fetchone()
    return row[0] if row else None


def _history_table_exists(cursor) -> bool:
    return bool(_scalar(
        cursor,
        """
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_name = %s
        )
        """,
        (HISTORY_TABLE,),
    ))


def database_state(cursor) -> str:
    """``empty``, ``partial`` (some core tables), ``untracked`` or ``tracked``."""
    core_tables = _scalar(
        cursor,
        """
        SELECT COUNT(*)
        FROM information_schema.tables
        WHERE table_schema = current_schema()
          AND table_name = ANY(%s)
        """,
        (sorted(CORE_TABLES),),
    )
    if _history_table_exists(cursor) and _scalar(
        cursor, f"SELECT EXISTS (SELECT 1 FROM {HISTORY_TABLE})"
    ):
        return "tracked"
    if not core_tables:
        return "empty"
    if core_tables < len(CORE_TABLES):
        return "partial"
    return "untracked"


def ensure_history_table(cursor) -> None:
    cursor.execute(HISTORY_DDL)


def harden_history_table(cursor) -> None:
    cursor.execute(HISTORY_HARDENING)


def read_history(cursor) -> dict[int, AppliedMigration]:
    if not _history_table_exists(cursor):
        return {}
    cursor.execute(
        f"SELECT version, name, checksum, method, applied_at FROM {HISTORY_TABLE} "
        "ORDER BY version"
    )
    return {
        row[0]: AppliedMigration(
            version=row[0],
            name=row[1],
            checksum=row[2],
            method=row[3],
            applied_at=row[4],
        )
        for row in cursor.fetchall()
    }


def plan(
    history: dict[int, AppliedMigration],
    migrations: tuple[Migration, ...],
) -> tuple[Migration, ...]:
    """The migrations still to run, after checking the recorded history.

    Refuses a database that has migrations this checkout lacks, an applied
    file whose text changed, and a gap below an applied version.
    """
    by_version = {migration.version: migration for migration in migrations}
    unknown = [history[version] for version in sorted(set(history) - set(by_version))]
    if unknown:
        raise MigrationError(
            "the database has migrations this checkout does not have ("
            + ", ".join(applied.label for applied in unknown)
            + "); run the command from the release that added them"
        )

    changed = [
        by_version[version]
        for version, applied in sorted(history.items())
        if by_version[version].checksum != applied.checksum
    ]
    if changed:
        raise MigrationError(
            ", ".join(migration.path.name for migration in changed)
            + " changed after it was applied; restore the applied version from git "
            "and put the change in a new migration"
        )

    pending = tuple(migration for migration in migrations if migration.version not in history)
    if pending and history and pending[0].version < max(history):
        raise MigrationError(
            f"{pending[0].label} was never applied, but the later "
            f"{history[max(history)].label} was; apply migrations in order"
        )
    return pending


def record(cursor, migrations, method: str) -> None:
    for migration in migrations:
        cursor.execute(
            f"INSERT INTO {HISTORY_TABLE} (version, name, checksum, method) "
            "VALUES (%s, %s, %s, %s)",
            (migration.version, migration.name, migration.checksum, method),
        )


def apply(cursor, migration: Migration) -> None:
    cursor.execute(migration.sql)
    record(cursor, (migration,), "migration")


def install_fresh(cursor, migrations: tuple[Migration, ...], schema_sql: str) -> None:
    """Create the current schema in an empty schema and record every migration."""
    if database_state(cursor) != "empty":
        raise MigrationError(
            "fresh install refused because HireSense tables or migration history "
            "already exist; use --upgrade for an existing database"
        )
    cursor.execute(schema_sql)
    ensure_history_table(cursor)
    record(cursor, migrations, "fresh_install")
    harden_history_table(cursor)


@dataclass(frozen=True)
class UpgradeResult:
    started_tracking: bool
    applied: tuple[Migration, ...]
    version: int


def upgrade(
    cursor,
    migrations: tuple[Migration, ...],
    *,
    reconciliation_sql: str,
    hardening_sql: str,
) -> UpgradeResult:
    """Apply every pending migration to an installed database.

    A database installed before tracking is first reconciled with the canonical
    schema (safe on an up-to-date database, and it upgrades legacy ones), then
    recorded at the baseline. Hardening runs last on every upgrade, so new tables
    and a re-created runtime role always get their RLS policies and grants.
    """
    state = database_state(cursor)
    if state == "empty":
        raise MigrationError("this database is empty; install it with --schema")
    if state == "partial":
        raise MigrationError(
            "this database has only some HireSense tables; it is neither empty nor "
            "an installation this command can upgrade"
        )

    started_tracking = state == "untracked"
    if started_tracking:
        try:
            cursor.execute(reconciliation_sql)
        except Exception as error:
            raise MigrationError(
                f"reconciling with the baseline failed: {_database_message(error)}"
            ) from error
    ensure_history_table(cursor)
    if started_tracking:
        record(cursor, migrations[:BASELINE_VERSION], "baseline")

    pending = plan(read_history(cursor), migrations)
    for migration in pending:
        try:
            apply(cursor, migration)
        except Exception as error:
            raise MigrationError(
                f"{migration.path.name} failed: {_database_message(error)}"
            ) from error
    cursor.execute(hardening_sql)
    harden_history_table(cursor)
    return UpgradeResult(
        started_tracking=started_tracking,
        applied=pending,
        version=max(read_history(cursor)),
    )


def verify_history(cursor, migrations: tuple[Migration, ...]) -> None:
    """Check that every migration is recorded and the history is locked down."""
    history = read_history(cursor)
    if plan(history, migrations) or sorted(history) != [m.version for m in migrations]:
        raise MigrationError("verification failed; the migration history is incomplete")

    if not _scalar(
        cursor,
        """
        SELECT table_record.relrowsecurity
        FROM pg_class AS table_record
        WHERE table_record.oid = to_regclass(format('%%I.%%I', current_schema(), %s))
        """,
        (HISTORY_TABLE,),
    ):
        raise MigrationError("verification failed; RLS is disabled on schema_migrations")

    cursor.execute(
        """
        SELECT grantee, privilege_type
        FROM information_schema.role_table_grants
        WHERE table_schema = current_schema()
          AND table_name = %s
          AND grantee IN ('PUBLIC', 'anon', 'authenticated', 'hiresense_app')
        """,
        (HISTORY_TABLE,),
    )
    grants = set(cursor.fetchall())
    if grants - {("hiresense_app", "SELECT")}:
        raise MigrationError(
            "verification failed; schema_migrations is writable or exposed beyond "
            "the API's read access"
        )
    if _scalar(cursor, "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hiresense_app')"):
        if grants != {("hiresense_app", "SELECT")} or not _scalar(
            cursor,
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_policies
                WHERE schemaname = current_schema()
                  AND tablename = %s
                  AND policyname = 'hiresense_read_schema_version'
            )
            """,
            (HISTORY_TABLE,),
        ):
            raise MigrationError(
                "verification failed; hiresense_app cannot read schema_migrations"
            )
