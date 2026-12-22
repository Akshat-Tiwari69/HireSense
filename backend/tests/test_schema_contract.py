"""Contract tests for the one canonical PostgreSQL model."""

from pathlib import Path
import re
import sys


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT))

from database.schema_contract import (  # noqa: E402
    APP_TABLES,
    FORBIDDEN_COLUMNS,
    REQUIRED_CHECK_CONSTRAINTS,
    REQUIRED_FOREIGN_KEYS,
    REQUIRED_NOT_NULL_COLUMNS,
    REQUIRED_UNIQUE_INDEXES,
    TABLE_COLUMNS,
)


def test_contract_lists_only_runtime_tables():
    assert APP_TABLES == {
        "assessments",
        "audit_log",
        "background_tasks",
        "candidate_job_matches",
        "candidates",
        "coding_submissions",
        "custom_question_bank",
        "question_bank_links",
        "revoked_sessions",
        "coding_drafts",
        "ai_usage",
        "email_logs",
        "job_descriptions",
        "mcq_responses",
        "proctoring_verdicts",
        "proctoring_violations",
        "psychometric_responses",
        "scheduled_assessments",
        "sectors",
        "users",
    }


def test_contract_has_no_known_duplicate_or_dead_columns():
    dead_columns = {
        ("users", "permissions"),
        ("candidates", "parsed_skills_json"),
        ("scheduled_assessments", "assessment_id"),
        ("scheduled_assessments", "access_token"),
        ("scheduled_assessments", "is_streaming"),
        ("scheduled_assessments", "stream_started_at"),
        ("scheduled_assessments", "stream_ended_at"),
        ("coding_submissions", "execution_time"),
        ("coding_submissions", "error_message"),
        ("custom_question_bank", "filename"),
    }

    actual_columns = {
        (table_name, column_name)
        for table_name, columns in TABLE_COLUMNS.items()
        for column_name in columns
    }

    assert actual_columns.isdisjoint(dead_columns)


def test_every_runtime_table_has_a_complete_primary_key_contract():
    assert set(TABLE_COLUMNS) == APP_TABLES
    assert all("id" in columns for columns in TABLE_COLUMNS.values())


def test_canonical_sql_creates_exactly_the_runtime_tables():
    schema_sql = (
        REPOSITORY_ROOT / "database" / "schema_postgres.sql"
    ).read_text(encoding="utf-8")
    created_tables = {
        match.group(1).lower()
        for match in re.finditer(
            r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([a-z_]+)",
            schema_sql,
            re.IGNORECASE,
        )
    }

    assert created_tables == APP_TABLES


def test_canonical_sql_names_every_required_integrity_constraint():
    schema_sql = (
        REPOSITORY_ROOT / "database" / "schema_postgres.sql"
    ).read_text(encoding="utf-8").lower()

    for constraint_name in REQUIRED_CHECK_CONSTRAINTS:
        assert f"constraint {constraint_name.lower()} check" in schema_sql

    for index_name in REQUIRED_UNIQUE_INDEXES:
        assert f"unique index if not exists {index_name.lower()}" in schema_sql


def test_sector_scoped_staff_roles_require_a_sector_in_fresh_and_upgraded_schemas():
    schema_sql = (REPOSITORY_ROOT / "database" / "schema_postgres.sql").read_text(
        encoding="utf-8"
    ).lower()

    expression = "role not in ('sector_admin', 'recruiter') or sector_id is not null"
    assert "constraint users_sector_scope_check check" in schema_sql
    assert expression in schema_sql


def test_sector_deletion_is_restricted_while_staff_still_reference_it():
    schema_sql = (REPOSITORY_ROOT / "database" / "schema_postgres.sql").read_text(
        encoding="utf-8"
    ).lower()

    assert "sector_id integer references sectors(id) on delete restrict" in schema_sql
    assert ("users", "sector_id", "sectors", "r") in REQUIRED_FOREIGN_KEYS


def test_job_work_mode_replaces_the_misnamed_location_column_everywhere():
    schema_sql = (REPOSITORY_ROOT / "database" / "schema_postgres.sql").read_text(
        encoding="utf-8"
    )

    assert "work_mode" in TABLE_COLUMNS["job_descriptions"]
    assert "location" not in TABLE_COLUMNS["job_descriptions"]
    assert ("job_descriptions", "location") in FORBIDDEN_COLUMNS
    assert ("job_descriptions", "work_mode") in REQUIRED_NOT_NULL_COLUMNS
    assert "job_descriptions_work_mode_check" in REQUIRED_CHECK_CONSTRAINTS

    job_definition = schema_sql.split(
        "CREATE TABLE IF NOT EXISTS job_descriptions (", 1
    )[1].split("\n);", 1)[0]
    assert "work_mode TEXT NOT NULL DEFAULT 'On-Site'" in job_definition
    assert "location" not in job_definition
    assert "work_mode IN ('Remote', 'On-Site', 'Hybrid')" in job_definition









def test_canonical_sql_has_no_known_redundant_indexes():
    schema_sql = (
        REPOSITORY_ROOT / "database" / "schema_postgres.sql"
    ).read_text(encoding="utf-8").lower()

    for index_name in {
        "idx_users_email",
        "idx_candidates_email",
        "idx_candidate_job_matches_candidate",
        "idx_mcq_assessment",
        "idx_coding_assessment",
        "idx_psychometric_assessment",
        "idx_scheduled_assessments_token",
    }:
        assert f"index if not exists {index_name.lower()} " not in schema_sql


def test_sql_keeps_only_the_assessment_to_schedule_link():
    schema_sql = (
        REPOSITORY_ROOT / "database" / "schema_postgres.sql"
    ).read_text(encoding="utf-8")
    scheduled_definition = schema_sql.split(
        "CREATE TABLE IF NOT EXISTS scheduled_assessments (", 1
    )[1].split("\n);", 1)[0]

    assert "assessment_id" not in scheduled_definition
    assert "fk_sched_assessment" not in schema_sql


