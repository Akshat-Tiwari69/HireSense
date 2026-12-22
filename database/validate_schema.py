"""Validate the canonical PostgreSQL schema and its migrations.

Static checks run without a database: the schema contract, the numbered
migrations in database/migrations, and the release's required schema version::

    python database/validate_schema.py

Pass a disposable PostgreSQL database to run the schema twice, check the
one-application-per-job rules, build the schema both ways a database can get
it (a fresh install, and the baseline plus every migration) and compare the
results, and check that a database with no migration history is refused::

    python database/validate_schema.py --database-url postgresql://...

The integration checks create and drop isolated temporary schemas. They never
create, change, or delete objects outside those schemas.
"""

from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import sys

try:
    from .schema_contract import (
        APP_TABLES,
        FORBIDDEN_COLUMNS,
        FORBIDDEN_INDEXES,
        FORBIDDEN_TABLES,
        REQUIRED_CHECK_CONSTRAINTS,
        REQUIRED_FOREIGN_KEYS,
        REQUIRED_INDEXES,
        REQUIRED_NOT_NULL_COLUMNS,
        REQUIRED_UNIQUE_INDEXES,
        TABLE_COLUMNS,
        TIMESTAMP_COLUMNS,
    )
    from . import schema_migrations as migrations
except ImportError:  # Direct execution: python database/validate_schema.py
    from schema_contract import (
        APP_TABLES,
        FORBIDDEN_COLUMNS,
        FORBIDDEN_INDEXES,
        FORBIDDEN_TABLES,
        REQUIRED_CHECK_CONSTRAINTS,
        REQUIRED_FOREIGN_KEYS,
        REQUIRED_INDEXES,
        REQUIRED_NOT_NULL_COLUMNS,
        REQUIRED_UNIQUE_INDEXES,
        TABLE_COLUMNS,
        TIMESTAMP_COLUMNS,
    )
    import schema_migrations as migrations


DATABASE_DIR = Path(__file__).resolve().parent
SCHEMA_VERSION_MODULE = DATABASE_DIR.parent / "backend" / "schema_version.py"
CANONICAL_SCHEMA = DATABASE_DIR / "schema_postgres.sql"

class ValidationError(RuntimeError):
    """Raised when the schema contract is incomplete or inconsistent."""


def _table_definition(sql: str, table_name: str) -> str:
    pattern = re.compile(
        rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+{re.escape(table_name)}\s*\((.*?)\n\);",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(sql)
    if match is None:
        raise ValidationError(f"canonical schema does not create {table_name}")
    return match.group(1)


def validate_static_contract() -> None:
    """Check canonical names and required definitions without PostgreSQL."""

    schema_sql = CANONICAL_SCHEMA.read_text(encoding="utf-8")

    if APP_TABLES & FORBIDDEN_TABLES:
        raise ValidationError("schema contract marks a runtime table as forbidden")
    contract_columns = {
        (table_name, column_name)
        for table_name, columns in TABLE_COLUMNS.items()
        for column_name in columns
    }
    if contract_columns & FORBIDDEN_COLUMNS:
        raise ValidationError("schema contract retains a forbidden legacy column")

    created_tables = {
        match.group(1).lower()
        for match in re.finditer(
            r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([a-z_]+)",
            schema_sql,
            re.IGNORECASE,
        )
    }
    if created_tables != APP_TABLES:
        raise ValidationError(
            "canonical table set differs from the contract; "
            f"missing={sorted(APP_TABLES - created_tables)}, "
            f"extra={sorted(created_tables - APP_TABLES)}"
        )

    column_pattern = re.compile(
        r"^\s*([a-z_][a-z0-9_]*)\s+"
        r"(?:SERIAL|TEXT|INTEGER|REAL|BOOLEAN|JSONB|VARCHAR|TIMESTAMPTZ|NUMERIC)\b",
        re.IGNORECASE | re.MULTILINE,
    )
    for table_name, expected_columns in TABLE_COLUMNS.items():
        definition = _table_definition(schema_sql, table_name)
        actual_columns = {
            match.group(1).lower() for match in column_pattern.finditer(definition)
        }
        if actual_columns != expected_columns:
            raise ValidationError(
                f"{table_name} columns differ from the contract; "
                f"missing={sorted(expected_columns - actual_columns)}, "
                f"extra={sorted(actual_columns - expected_columns)}"
            )

    if re.search(r"^\s*\w+\s+TIMESTAMP\b", schema_sql, re.IGNORECASE | re.MULTILINE):
        raise ValidationError("canonical timestamps must use TIMESTAMPTZ")

    for index_name in REQUIRED_INDEXES:
        if not re.search(
            rf"CREATE\s+(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+{re.escape(index_name)}\b",
            schema_sql,
            re.IGNORECASE,
        ):
            raise ValidationError(f"canonical schema is missing {index_name}")

    for index_name in REQUIRED_UNIQUE_INDEXES:
        if not re.search(
            rf"CREATE\s+UNIQUE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+{re.escape(index_name)}\b",
            schema_sql,
            re.IGNORECASE,
        ):
            raise ValidationError(f"canonical unique index is missing: {index_name}")

    for index_name in FORBIDDEN_INDEXES:
        if re.search(rf"\b{re.escape(index_name)}\b", schema_sql, re.IGNORECASE):
            raise ValidationError(f"canonical schema retains redundant index {index_name}")

    for constraint_name in REQUIRED_CHECK_CONSTRAINTS:
        if not re.search(
            rf"CONSTRAINT\s+{re.escape(constraint_name)}\s+CHECK\b",
            schema_sql,
            re.IGNORECASE,
        ):
            raise ValidationError(
                f"canonical schema is missing check constraint {constraint_name}"
            )


def _module_constant(path: Path, name: str):
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            return ast.literal_eval(node.value)
    raise ValidationError(f"{path.name} does not define {name}")


def _hardening_block(text: str) -> str:
    start = text.find("DO $$")
    if start < 0:
        raise ValidationError("hardening.sql has no DO block")
    return text[start:].strip()


def validate_migration_files() -> tuple:
    """Check the numbered migrations and what has to change along with them."""

    try:
        found = migrations.discover_migrations()
    except migrations.MigrationError as exc:
        raise ValidationError(str(exc)) from exc
    if found[0].name != "baseline":
        raise ValidationError("migration 0001 must be the baseline")

    newest = found[-1].version
    required = _module_constant(SCHEMA_VERSION_MODULE, "REQUIRED_SCHEMA_VERSION")
    if required != newest:
        raise ValidationError(
            f"backend/schema_version.py requires schema version {required}, but the "
            f"newest migration is {found[-1].label}; set REQUIRED_SCHEMA_VERSION = {newest}"
        )
    baseline = _module_constant(SCHEMA_VERSION_MODULE, "BASELINE_SCHEMA_VERSION")
    if baseline != migrations.BASELINE_VERSION:
        raise ValidationError("BASELINE_SCHEMA_VERSION must stay 1")

    hardening = _hardening_block(migrations.read_sql(migrations.HARDENING))
    if hardening not in migrations.read_sql(migrations.CANONICAL_SCHEMA):
        raise ValidationError(
            "database/hardening.sql must stay identical to the hardening block "
            "at the end of schema_postgres.sql"
        )
    table_list = re.search(r"FOREACH app_table IN ARRAY ARRAY\[(.*?)\]", hardening, re.DOTALL)
    hardened_tables = set(re.findall(r"'([a-z_]+)'", table_list.group(1) if table_list else ""))
    if hardened_tables != APP_TABLES:
        raise ValidationError(
            "hardening.sql must cover exactly the contract's tables; "
            f"missing={sorted(APP_TABLES - hardened_tables)}, "
            f"extra={sorted(hardened_tables - APP_TABLES)}"
        )
    return found


def _query_scalar(cursor, query: str, parameters: tuple = ()):
    cursor.execute(query, parameters)
    row = cursor.fetchone()
    return row[0] if row else None


def _validate_database_contract(cursor, schema_name: str) -> None:
    cursor.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = %s AND table_type = 'BASE TABLE'
        """,
        (schema_name,),
    )
    actual_tables = {row[0] for row in cursor.fetchall()} - {migrations.HISTORY_TABLE}
    if actual_tables != APP_TABLES:
        raise ValidationError(
            "database table set differs from the contract; "
            f"missing={sorted(APP_TABLES - actual_tables)}, "
            f"extra={sorted(actual_tables - APP_TABLES)}"
        )

    cursor.execute(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = ANY(%s)
        """,
        (schema_name, sorted(APP_TABLES)),
    )
    actual_columns = {table_name: set() for table_name in APP_TABLES}
    for table_name, column_name in cursor.fetchall():
        actual_columns[table_name].add(column_name)

    for table_name, expected_columns in TABLE_COLUMNS.items():
        if actual_columns[table_name] != expected_columns:
            raise ValidationError(
                f"database table {table_name} differs from the contract; "
                f"missing={sorted(expected_columns - actual_columns[table_name])}, "
                f"extra={sorted(actual_columns[table_name] - expected_columns)}"
            )

    cursor.execute(
        """
        SELECT indexname
        FROM pg_indexes
        WHERE schemaname = %s
        """,
        (schema_name,),
    )
    existing_indexes = {row[0] for row in cursor.fetchall()}
    missing_indexes = REQUIRED_INDEXES - existing_indexes
    if missing_indexes:
        raise ValidationError(
            f"database is missing indexes: {sorted(missing_indexes)}"
        )
    redundant_indexes = FORBIDDEN_INDEXES & existing_indexes
    if redundant_indexes:
        raise ValidationError(
            f"database retains redundant indexes: {sorted(redundant_indexes)}"
        )

    cursor.execute(
        """
        SELECT index_record.relname
        FROM pg_index AS index_metadata
        JOIN pg_class AS index_record ON index_record.oid = index_metadata.indexrelid
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = index_record.relnamespace
        WHERE namespace_record.nspname = %s
          AND index_metadata.indisunique
        """,
        (schema_name,),
    )
    actual_unique_indexes = {row[0] for row in cursor.fetchall()}
    missing_unique = REQUIRED_UNIQUE_INDEXES - actual_unique_indexes
    if missing_unique:
        raise ValidationError(
            f"database is missing unique indexes: {sorted(missing_unique)}"
        )

    cursor.execute(
        """
        SELECT constraint_record.conname, constraint_record.convalidated
        FROM pg_constraint AS constraint_record
        JOIN pg_class AS table_record
          ON table_record.oid = constraint_record.conrelid
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = table_record.relnamespace
        WHERE namespace_record.nspname = %s
          AND constraint_record.contype = 'c'
        """,
        (schema_name,),
    )
    checks = dict(cursor.fetchall())
    missing_checks = REQUIRED_CHECK_CONSTRAINTS - checks.keys()
    if missing_checks:
        raise ValidationError(
            f"database is missing check constraints: {sorted(missing_checks)}"
        )
    unvalidated_checks = {
        name for name in REQUIRED_CHECK_CONSTRAINTS if not checks[name]
    }
    if unvalidated_checks:
        raise ValidationError(
            f"database has unvalidated checks: {sorted(unvalidated_checks)}"
        )

    cursor.execute(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND is_nullable = 'NO'
        """,
        (schema_name,),
    )
    not_null_columns = set(cursor.fetchall())
    missing_not_null = REQUIRED_NOT_NULL_COLUMNS - not_null_columns
    if missing_not_null:
        raise ValidationError(
            "database columns unexpectedly allow NULL: "
            + ", ".join(".".join(column) for column in sorted(missing_not_null))
        )

    cursor.execute(
        """
        SELECT
            source_table.relname,
            source_column.attname,
            target_table.relname,
            constraint_record.confdeltype
        FROM pg_constraint AS constraint_record
        JOIN pg_class AS source_table
          ON source_table.oid = constraint_record.conrelid
        JOIN pg_namespace AS source_namespace
          ON source_namespace.oid = source_table.relnamespace
        JOIN pg_attribute AS source_column
          ON source_column.attrelid = source_table.oid
         AND source_column.attnum = ANY (constraint_record.conkey)
        JOIN pg_class AS target_table
          ON target_table.oid = constraint_record.confrelid
        WHERE source_namespace.nspname = %s
          AND constraint_record.contype = 'f'
        """,
        (schema_name,),
    )
    actual_foreign_keys = set(cursor.fetchall())
    missing_foreign_keys = REQUIRED_FOREIGN_KEYS - actual_foreign_keys
    if missing_foreign_keys:
        raise ValidationError(
            f"database is missing foreign keys: {sorted(missing_foreign_keys)}"
        )

    cursor.execute(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = %s
          AND data_type = 'timestamp with time zone'
        """,
        (schema_name,),
    )
    timezone_columns = set(cursor.fetchall())
    missing_timezone_columns = TIMESTAMP_COLUMNS - timezone_columns
    if missing_timezone_columns:
        raise ValidationError(
            "database timestamps are not timezone-aware: "
            + ", ".join(".".join(column) for column in sorted(missing_timezone_columns))
        )

    cursor.execute(
        """
        SELECT table_record.relname
        FROM pg_class AS table_record
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = table_record.relnamespace
        WHERE namespace_record.nspname = %s
          AND table_record.relname = ANY(%s)
          AND table_record.relkind IN ('r', 'p')
          AND NOT table_record.relrowsecurity
        """,
        (schema_name, sorted(APP_TABLES)),
    )
    tables_without_rls = {row[0] for row in cursor.fetchall()}
    if tables_without_rls:
        raise ValidationError(
            "database tables are missing RLS: " + ", ".join(sorted(tables_without_rls))
        )

    cursor.execute(
        """
        SELECT grantee, table_name, privilege_type
        FROM information_schema.role_table_grants
        WHERE table_schema = %s
          AND grantee IN ('anon', 'authenticated')
        """,
        (schema_name,),
    )
    exposed_grants = cursor.fetchall()
    if exposed_grants:
        raise ValidationError(
            "Supabase Data API roles retain table grants: "
            + ", ".join(".".join(row) for row in exposed_grants[:5])
        )

    cursor.execute(
        """
        SELECT role_record.rolname
        FROM pg_roles AS role_record
        WHERE role_record.rolname IN ('anon', 'authenticated')
          AND has_schema_privilege(
              role_record.rolname, %s, 'USAGE'
          )
        """,
        (schema_name,),
    )
    exposed_schema_roles = {row[0] for row in cursor.fetchall()}
    if exposed_schema_roles:
        raise ValidationError(
            "Supabase Data API roles retain schema access: "
            + ", ".join(sorted(exposed_schema_roles))
        )


def _validate_applications_per_job(cursor, unique_violation) -> None:
    """One application per person and job, and older releases' inserts keep their job."""

    cursor.execute(
        "INSERT INTO job_descriptions (title) VALUES ('First role'), ('Second role') "
        "RETURNING id"
    )
    first, second = (row[0] for row in cursor.fetchall())
    cursor.execute(
        """
        INSERT INTO candidates (
            name, email, phone, resume_path, applied_job_id, best_match_job_id
        ) VALUES
            ('Applicant', 'Applicant@Example.invalid', '0', '/dev/null', %s, %s),
            ('Applicant', 'applicant@example.invalid', '0', '/dev/null', %s, %s)
        """,
        (first, first, second, first),
    )
    try:
        cursor.execute(
            """
            INSERT INTO candidates (name, email, phone, resume_path, applied_job_id)
            VALUES ('Applicant', 'APPLICANT@example.invalid', '0', '/dev/null', %s)
            """,
            (first,),
        )
    except unique_violation:
        pass
    else:
        raise ValidationError(
            "a second application from the same email for the same job was accepted"
        )
    # Releases before migration 0002 name only the matched job.
    cursor.execute(
        """
        INSERT INTO candidates (name, email, phone, resume_path, best_match_job_id)
        VALUES ('Earlier release', 'earlier@example.invalid', '0', '/dev/null', %s)
        RETURNING applied_job_id
        """,
        (second,),
    )
    if cursor.fetchone()[0] != second:
        raise ValidationError(
            "an insert that names only best_match_job_id did not record it as the "
            "job applied to"
        )
    cursor.execute("DELETE FROM candidates; DELETE FROM job_descriptions")


def _validate_background_tasks(cursor, check_violation) -> None:
    """Task rows stay consistent, and a parent's tasks go with it (migration 0003)."""

    cursor.execute(
        "INSERT INTO background_tasks (kind) VALUES ('bulk_upload') "
        "RETURNING id, status, attempts, max_attempts"
    )
    parent, status, attempts, max_attempts = cursor.fetchone()
    if (status, attempts, max_attempts) != ("queued", 0, 3):
        raise ValidationError("a new background task is not queued with three attempts")
    cursor.execute(
        "INSERT INTO background_tasks (kind, parent_id, subject_type, subject_id) "
        "VALUES ('resume_import', %s, 'candidate', 1)",
        (parent,),
    )
    for statement, problem in (
        ("UPDATE background_tasks SET status = 'succeeded' WHERE id = %s",
         "a finished task without a finish time"),
        ("UPDATE background_tasks SET attempts = 4 WHERE id = %s",
         "more attempts than max_attempts"),
        ("UPDATE background_tasks SET subject_type = 'candidate' WHERE id = %s",
         "a subject type without a subject id"),
        ("UPDATE background_tasks SET kind = 'Bulk Upload' WHERE id = %s",
         "a malformed kind"),
    ):
        try:
            cursor.execute(statement, (parent,))
        except check_violation:
            continue
        raise ValidationError(f"background_tasks accepted {problem}")
    cursor.execute("DELETE FROM background_tasks WHERE id = %s", (parent,))
    if _query_scalar(cursor, "SELECT COUNT(*) FROM background_tasks") != 0:
        raise ValidationError("deleting a background task left its child tasks behind")


def _validate_coding_test_results(cursor, check_violation) -> None:
    """A code submission keeps its per-case results as one object (migration 0004)."""

    cursor.execute(
        "INSERT INTO candidates (name, email, phone, resume_path) "
        "VALUES ('Coder', 'coder@example.invalid', '0', '/dev/null') RETURNING id"
    )
    candidate = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO assessments (candidate_id) VALUES (%s) RETURNING id", (candidate,)
    )
    assessment = cursor.fetchone()[0]
    # The release before 0004 names no test results.
    cursor.execute(
        "INSERT INTO coding_submissions (assessment_id, problem_id, language, code) "
        "VALUES (%s, 1, 'python', 'pass') RETURNING test_results",
        (assessment,),
    )
    if cursor.fetchone()[0] is not None:
        raise ValidationError("a code submission without test results did not store NULL")
    cursor.execute(
        "UPDATE coding_submissions SET test_results = "
        "'{\"code_sha256\": \"0\", \"cases\": []}'::jsonb WHERE assessment_id = %s",
        (assessment,),
    )
    try:
        cursor.execute(
            "UPDATE coding_submissions SET test_results = '[]'::jsonb "
            "WHERE assessment_id = %s",
            (assessment,),
        )
    except check_violation:
        pass
    else:
        raise ValidationError("coding_submissions accepted test results that are not an object")
    cursor.execute("DELETE FROM candidates WHERE id = %s", (candidate,))
    if _query_scalar(cursor, "SELECT COUNT(*) FROM coding_submissions") != 0:
        raise ValidationError("deleting a candidate left its code submission behind")


def _validate_proctoring_verdicts(cursor, check_violation, unique_violation) -> None:
    """One known verdict per assessment, gone with its assessment (migration 0005)."""

    cursor.execute(
        "INSERT INTO users (email, password_hash, role, name) "
        "VALUES ('watcher@example.invalid', 'x', 'proctor', 'Watcher') RETURNING id"
    )
    proctor = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO candidates (name, email, phone, resume_path) "
        "VALUES ('Watched', 'watched@example.invalid', '0', '/dev/null') RETURNING id"
    )
    candidate = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO assessments (candidate_id) VALUES (%s) RETURNING id", (candidate,)
    )
    assessment = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO proctoring_verdicts (assessment_id, verdict, notes, proctor_id) "
        "VALUES (%s, 'clear', 'The second face was a poster.', %s)",
        (assessment, proctor),
    )
    for statement, error, problem in (
        ("INSERT INTO proctoring_verdicts (assessment_id, verdict) VALUES (%s, 'clear')",
         unique_violation, "a second verdict for one assessment"),
        ("UPDATE proctoring_verdicts SET verdict = 'suspicious' WHERE assessment_id = %s",
         check_violation, "an unknown verdict"),
        ("UPDATE proctoring_verdicts SET notes = '' WHERE assessment_id = %s",
         check_violation, "empty notes"),
    ):
        try:
            cursor.execute(statement, (assessment,))
        except error:
            continue
        raise ValidationError(f"proctoring_verdicts accepted {problem}")
    cursor.execute("DELETE FROM users WHERE id = %s", (proctor,))
    if _query_scalar(
        cursor,
        "SELECT COUNT(*) FROM proctoring_verdicts WHERE proctor_id IS NULL",
    ) != 1:
        raise ValidationError("deleting a proctor did not keep their verdict without a name")
    cursor.execute("DELETE FROM candidates WHERE id = %s", (candidate,))
    if _query_scalar(cursor, "SELECT COUNT(*) FROM proctoring_verdicts") != 0:
        raise ValidationError("deleting a candidate left its proctoring verdict behind")


def _validate_assessment_settings(cursor, check_violation) -> None:
    """Elapsed time stops at the assessment's own limit (migration 0006)."""

    cursor.execute(
        "INSERT INTO candidates (name, email, phone, resume_path) "
        "VALUES ('Timed', 'timed@example.invalid', '0', '/dev/null') RETURNING id"
    )
    candidate = cursor.fetchone()[0]
    for settings, limit in ((None, 3600), ('{"duration_minutes": 90}', 5400)):
        # The release before 0006 names no settings, which means 60 minutes.
        cursor.execute(
            "INSERT INTO assessments (candidate_id, assessment_settings, time_elapsed_seconds) "
            "VALUES (%s, %s, %s) RETURNING id",
            (candidate, settings, limit),
        )
        assessment = cursor.fetchone()[0]
        try:
            cursor.execute(
                "UPDATE assessments SET time_elapsed_seconds = %s WHERE id = %s",
                (limit + 1, assessment),
            )
        except check_violation:
            continue
        raise ValidationError(f"assessments accepted more than {limit} seconds")
    try:
        cursor.execute(
            "INSERT INTO assessments (candidate_id, assessment_settings) VALUES (%s, '[]')",
            (candidate,),
        )
    except check_violation:
        pass
    else:
        raise ValidationError("assessments accepted settings that are not an object")
    cursor.execute("DELETE FROM candidates WHERE id = %s", (candidate,))


def _validate_question_bank_links(cursor, check_violation, unique_violation) -> None:
    """A link names one job or one sector, once, and goes with either (migration 0007)."""

    cursor.execute("INSERT INTO sectors (name) VALUES ('Linked sector') RETURNING id")
    sector = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO job_descriptions (title, description, required_skills) "
        "VALUES ('Linked job', 'x', '[]') RETURNING id"
    )
    job = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO custom_question_bank (original_filename, file_path, questions_text) "
        "VALUES ('linked.pdf', '/dev/null', 'x') RETURNING id"
    )
    bank = cursor.fetchone()[0]
    insert = "INSERT INTO question_bank_links (bank_id, job_id, sector_id) VALUES (%s, %s, %s)"
    cursor.execute(insert, (bank, job, None))
    cursor.execute(insert, (bank, None, sector))
    for problem, target, error in (
        ("a link to nothing", (None, None), check_violation),
        ("a link to a job and a sector", (job, sector), check_violation),
        ("the same job twice", (job, None), unique_violation),
        ("the same sector twice", (None, sector), unique_violation),
    ):
        try:
            cursor.execute(insert, (bank, *target))
        except error:
            continue
        raise ValidationError(f"question_bank_links accepted {problem}")
    cursor.execute("DELETE FROM job_descriptions WHERE id = %s", (job,))
    cursor.execute("DELETE FROM sectors WHERE id = %s", (sector,))
    if _query_scalar(cursor, "SELECT COUNT(*) FROM question_bank_links") != 0:
        raise ValidationError("deleting a job or a sector left its question bank links behind")
    cursor.execute("DELETE FROM custom_question_bank WHERE id = %s", (bank,))


def _validate_revoked_sessions(cursor, unique_violation) -> None:
    """A signed-out session is recorded once (migration 0008)."""

    insert = "INSERT INTO revoked_sessions (session_id, expires_at) VALUES ('s', now())"
    cursor.execute(insert)
    try:
        cursor.execute(insert)
    except unique_violation:
        cursor.execute("DELETE FROM revoked_sessions")
        return
    raise ValidationError("revoked_sessions accepted the same session twice")


def _validate_coding_drafts(cursor, unique_violation, check_violation) -> None:
    """One draft per assessment and language, gone with its assessment (migration 0009)."""

    cursor.execute(
        "INSERT INTO candidates (name, email, phone, resume_path) "
        "VALUES ('Coder', 'coder@example.invalid', '0', '/dev/null') RETURNING id"
    )
    candidate = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO assessments (candidate_id) VALUES (%s) RETURNING id", (candidate,)
    )
    assessment = cursor.fetchone()[0]
    insert = (
        "INSERT INTO coding_drafts (assessment_id, problem_id, language, code) "
        "VALUES (%s, 1, %s, repeat('x', %s))"
    )
    cursor.execute(insert, (assessment, "python", 100_000))
    for language, length, error, problem in (
        ("python", 1, unique_violation, "a second draft in one language"),
        ("javascript", 100_001, check_violation, "code past the length limit"),
    ):
        try:
            cursor.execute(insert, (assessment, language, length))
        except error:
            continue
        raise ValidationError(f"coding_drafts accepted {problem}")
    cursor.execute("DELETE FROM candidates WHERE id = %s", (candidate,))
    if _query_scalar(cursor, "SELECT COUNT(*) FROM coding_drafts") != 0:
        raise ValidationError("deleting a candidate left its coding drafts behind")


def validate_against_postgres(database_url: str, found: tuple) -> None:
    """Run the schema on real PostgreSQL.

    schema_postgres.sql twice (idempotence), the contract, the
    one-application-per-job rules, the background task constraints, the
    shape of stored coding test results, the proctor verdict rules, the
    per-assessment time limit and the question bank links.
    """

    try:
        import psycopg2
        from psycopg2 import errors, sql
    except ImportError as exc:  # pragma: no cover - depends on local tooling
        raise ValidationError(
            "psycopg2 is required for --database-url validation"
        ) from exc

    schema_sql = migrations.read_sql(CANONICAL_SCHEMA)
    suffix = secrets.token_hex(6)
    schemas = {"fresh": f"hiresense_schema_fresh_{suffix}"}

    connection = psycopg2.connect(database_url)
    connection.autocommit = True
    cursor = connection.cursor()

    @contextmanager
    def inside(path: str):
        cursor.execute(
            sql.SQL("SET search_path TO {}, pg_catalog").format(
                sql.Identifier(schemas[path])
            )
        )
        yield
        cursor.execute("RESET search_path")

    try:
        for name in schemas.values():
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))

        with inside("fresh"):
            # Running the canonical schema twice proves fresh-install idempotence.
            cursor.execute(schema_sql)
            cursor.execute(schema_sql)
            _validate_database_contract(cursor, schemas["fresh"])
            _validate_applications_per_job(cursor, errors.UniqueViolation)
            _validate_background_tasks(cursor, errors.CheckViolation)
            _validate_coding_test_results(cursor, errors.CheckViolation)
            _validate_proctoring_verdicts(
                cursor, errors.CheckViolation, errors.UniqueViolation
            )
            _validate_assessment_settings(cursor, errors.CheckViolation)
            _validate_question_bank_links(
                cursor, errors.CheckViolation, errors.UniqueViolation
            )
            _validate_revoked_sessions(cursor, errors.UniqueViolation)
            _validate_coding_drafts(cursor, errors.UniqueViolation, errors.CheckViolation)

    finally:
        cursor.execute("RESET search_path")
        for name in schemas.values():
            cursor.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name))
            )
        cursor.close()
        connection.close()


_SNAPSHOT_QUERIES = {
    "relation": """
        SELECT
            relation.relname,
            relation.relkind,
            relation.relrowsecurity,
            relation.relforcerowsecurity,
            COALESCE(relation.relacl::text, ''),
            obj_description(relation.oid, 'pg_class')
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = relation.relnamespace
        WHERE namespace_record.nspname = %s
          AND relation.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
        """,
    "column": """
        SELECT
            relation.relname,
            attribute.attname,
            format_type(attribute.atttypid, attribute.atttypmod),
            attribute.attnotnull,
            pg_get_expr(column_default.adbin, column_default.adrelid),
            attribute.attidentity,
            attribute.attgenerated,
            col_description(relation.oid, attribute.attnum)
        FROM pg_attribute AS attribute
        JOIN pg_class AS relation ON relation.oid = attribute.attrelid
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = relation.relnamespace
        LEFT JOIN pg_attrdef AS column_default
          ON column_default.adrelid = attribute.attrelid
         AND column_default.adnum = attribute.attnum
        WHERE namespace_record.nspname = %s
          AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
          AND attribute.attnum > 0
          AND NOT attribute.attisdropped
        """,
    "constraint": """
        SELECT
            relation.relname,
            constraint_record.conname,
            pg_get_constraintdef(constraint_record.oid),
            constraint_record.convalidated
        FROM pg_constraint AS constraint_record
        JOIN pg_class AS relation ON relation.oid = constraint_record.conrelid
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = relation.relnamespace
        WHERE namespace_record.nspname = %s
        """,
    "index": """
        SELECT tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = %s
        """,
    "policy": """
        SELECT tablename, policyname, permissive, roles::text, cmd, qual, with_check
        FROM pg_policies
        WHERE schemaname = %s
        """,
    "trigger": """
        SELECT relation.relname, trigger_record.tgname, pg_get_triggerdef(trigger_record.oid)
        FROM pg_trigger AS trigger_record
        JOIN pg_class AS relation ON relation.oid = trigger_record.tgrelid
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = relation.relnamespace
        WHERE namespace_record.nspname = %s
          AND NOT trigger_record.tgisinternal
        """,
    "function": """
        SELECT
            function_record.proname,
            pg_get_function_identity_arguments(function_record.oid),
            pg_get_functiondef(function_record.oid)
        FROM pg_proc AS function_record
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = function_record.pronamespace
        WHERE namespace_record.nspname = %s
          AND function_record.prokind IN ('f', 'p')
        """,
    "sequence": """
        SELECT
            sequencename, data_type::text, start_value, min_value, max_value,
            increment_by, cycle
        FROM pg_sequences
        WHERE schemaname = %s
        """,
    "default_privileges": """
        SELECT
            pg_get_userbyid(default_acl.defaclrole),
            default_acl.defaclobjtype,
            default_acl.defaclacl::text
        FROM pg_default_acl AS default_acl
        JOIN pg_namespace AS namespace_record
          ON namespace_record.oid = default_acl.defaclnamespace
        WHERE namespace_record.nspname = %s
        """,
}


def _catalog_snapshot(cursor, schema_name: str) -> set:
    """Everything about a schema that two ways of building it must agree on."""

    def normalize(value):
        if isinstance(value, str):
            return value.replace(f'"{schema_name}".', "").replace(f"{schema_name}.", "")
        return value

    snapshot = set()
    for kind, query in _SNAPSHOT_QUERIES.items():
        cursor.execute(query, (schema_name,))
        snapshot.update(
            (kind, *(normalize(value) for value in row)) for row in cursor.fetchall()
        )
    return snapshot


def _compare_snapshots(expected: set, actual: set, description: str) -> None:
    if expected == actual:
        return
    missing = sorted(expected - actual, key=repr)[:5]
    extra = sorted(actual - expected, key=repr)[:5]
    raise ValidationError(
        f"{description} differs from a fresh install of schema_postgres.sql; "
        f"missing={missing}, extra={extra}"
    )


def _history_methods(cursor) -> list[tuple[int, str]]:
    return [
        (applied.version, applied.method)
        for applied in migrations.read_history(cursor).values()
    ]


def validate_migration_paths(database_url: str, found: tuple) -> None:
    """Build the schema each way a database can get it and compare the results.

    Fresh: schema_postgres.sql. Tracked: version 1 recorded, then --upgrade.
    A database with no migration history is refused.
    """

    try:
        import psycopg2
        from psycopg2 import sql
    except ImportError as exc:  # pragma: no cover - depends on local tooling
        raise ValidationError(
            "psycopg2 is required for --database-url validation"
        ) from exc

    schema_sql = migrations.read_sql(migrations.CANONICAL_SCHEMA)
    hardening_sql = migrations.read_sql(migrations.HARDENING)
    baseline, later = found[0], found[1:]
    suffix = secrets.token_hex(6)
    schemas = {
        path: f"hiresense_migration_{path}_{suffix}"
        for path in ("fresh", "untracked", "tracked")
    }

    connection = psycopg2.connect(database_url)
    connection.autocommit = True
    cursor = connection.cursor()

    @contextmanager
    def inside(path: str):
        cursor.execute(
            sql.SQL("SET search_path TO {}, pg_catalog").format(
                sql.Identifier(schemas[path])
            )
        )
        yield
        cursor.execute("RESET search_path")

    def upgrade():
        return migrations.upgrade(
            cursor,
            found,
            hardening_sql=hardening_sql,
        )

    try:
        for name in schemas.values():
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))

        with inside("fresh"):
            migrations.install_fresh(cursor, found, schema_sql)
            if _history_methods(cursor) != [(m.version, "fresh_install") for m in found]:
                raise ValidationError("a fresh install did not record every migration")

        with inside("untracked"):
            cursor.execute(baseline.sql)
            try:
                upgrade()
            except migrations.MigrationError as exc:
                if "before migrations were tracked" not in str(exc):
                    raise ValidationError(
                        f"an untracked database was refused for the wrong reason: {exc}"
                    ) from exc
            else:
                raise ValidationError("an untracked database was upgraded")

        with inside("tracked"):
            cursor.execute(baseline.sql)
            migrations.ensure_history_table(cursor)
            migrations.record(cursor, (baseline,), "migration")
            migrations.harden_history_table(cursor)
            result = upgrade()
            if result.applied != later:
                raise ValidationError("upgrading a tracked database skipped migrations")

        for path in ("fresh", "tracked"):
            name = schemas[path]
            with inside(path):
                _validate_database_contract(cursor, name)
                try:
                    migrations.verify_history(cursor, found)
                except migrations.MigrationError as exc:
                    raise ValidationError(f"{path} path: {exc}") from exc

        fresh = _catalog_snapshot(cursor, schemas["fresh"])
        _compare_snapshots(
            fresh,
            _catalog_snapshot(cursor, schemas["tracked"]),
            "a tracked database upgraded from version 1",
        )

        # The history protects itself: an edited file and a newer database
        # both stop an upgrade before it changes anything.
        with inside("tracked"):
            cursor.execute(
                "UPDATE schema_migrations SET checksum = repeat('0', 64) WHERE version = 1"
            )
            try:
                upgrade()
            except migrations.MigrationError as exc:
                if baseline.path.name not in str(exc):
                    raise ValidationError(f"drift was refused for the wrong reason: {exc}")
            else:
                raise ValidationError("an upgrade accepted a changed migration file")
            cursor.execute(
                "UPDATE schema_migrations SET checksum = %s WHERE version = 1",
                (baseline.checksum,),
            )
            newer = migrations.Migration(
                version=len(found) + 1,
                name="from_a_newer_release",
                path=baseline.path,
                sql="",
                checksum="f" * 64,
            )
            migrations.record(cursor, (newer,), "migration")
            try:
                upgrade()
            except migrations.MigrationError:
                pass
            else:
                raise ValidationError("an upgrade accepted a database newer than the checkout")
    finally:
        cursor.execute("RESET search_path")
        for name in schemas.values():
            cursor.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name))
            )
        cursor.close()
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("SCHEMA_TEST_DATABASE_URL"),
        help="Disposable PostgreSQL DSN (or set SCHEMA_TEST_DATABASE_URL)",
    )
    args = parser.parse_args()

    try:
        validate_static_contract()
        print("Static schema contract: OK")
        found = validate_migration_files()
        print(f"Migration files: OK (newest {found[-1].label})")
        if args.database_url:
            validate_against_postgres(args.database_url, found)
            print("PostgreSQL idempotence: OK")
            validate_migration_paths(args.database_url, found)
            print("Fresh install and upgrades build the same schema: OK")
        else:
            print("PostgreSQL integration check: skipped (no database URL supplied)")
    except ValidationError as exc:
        print(f"Schema validation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
