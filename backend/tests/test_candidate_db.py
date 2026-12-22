"""Candidate repository transaction and mapping tests."""

from contextlib import contextmanager
from pathlib import Path

import candidate_db
import psycopg2
import pytest
from candidate_db import DuplicateApplicationError


class FakeCursor:
    def __init__(self):
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))

    def fetchone(self):
        return (99,)

    def fetchall(self):
        return []


class FakeConnection:
    def __init__(self):
        self.cursor_instance = FakeCursor()
        self.committed = False

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.committed = True


def test_candidate_application_creates_candidate_and_match_atomically(monkeypatch):
    connection = FakeConnection()

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    candidate_id = candidate_db.insert_candidate_application(
        name="Candidate",
        email="candidate@example.com",
        phone="123",
        resume_path="uploads/resume.pdf",
        parsed_data={"skills": ["Python"], "experience": 3, "match_score": 82},
        job_id=12,
        ai_reasoning="Strong match",
    )

    assert candidate_id == 99
    assert len(connection.cursor_instance.calls) == 2
    insert_query = " ".join(connection.cursor_instance.calls[0][0].split())
    assert "FROM job_descriptions j" in insert_query
    # The application records its job; the first suggestion is the same job.
    assert "applied_job_id, best_match_job_id, sector_id)" in insert_query
    assert "j.id, j.id, j.sector_id" in insert_query
    assert connection.cursor_instance.calls[0][1][1] == "candidate@example.com"
    assert connection.cursor_instance.calls[0][1][-1] == 12
    assert connection.cursor_instance.calls[1][1] == (99, 12, 82, "Strong match")
    assert connection.committed is True


def test_candidate_application_normalizes_email_before_insert(monkeypatch):
    connection = FakeConnection()

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    candidate_db.insert_candidate_application(
        name="Candidate",
        email="  Candidate@Example.COM ",
        phone="123",
        resume_path="uploads/resume.pdf",
        parsed_data={"skills": [], "experience": 0, "match_score": 50},
        job_id=12,
    )

    inserted_values = connection.cursor_instance.calls[0][1]
    assert inserted_values[1] == "candidate@example.com"


def test_canonical_and_upgrade_sql_allow_one_application_per_email_and_job():
    project_root = Path(__file__).resolve().parents[2]
    canonical_sql = (project_root / "database" / "schema_postgres.sql").read_text()
    migration_sql = (
        project_root / "database" / "migrations" / "0002_applications_per_job.sql"
    ).read_text()

    expected = (
        "idx_candidates_email_job_unique\n"
        "    ON candidates(LOWER(email), applied_job_id);"
    )
    assert expected in canonical_sql
    assert expected in migration_sql
    # The old one-application-per-email index is gone for good.
    assert "idx_candidates_email_lower_unique" not in canonical_sql
    assert "DROP INDEX IF EXISTS idx_candidates_email_lower_unique;" in migration_sql


def test_candidate_application_maps_unique_race_to_duplicate_application(monkeypatch):
    class DuplicateCursor:
        def execute(self, _query, _params=None):
            raise psycopg2.errors.UniqueViolation("private duplicate detail")

    class DuplicateConnection:
        def cursor(self):
            return DuplicateCursor()

    @contextmanager
    def fake_db_connection():
        yield DuplicateConnection()

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    with pytest.raises(DuplicateApplicationError, match="already has an application"):
        candidate_db.insert_candidate_application(
            name="Candidate",
            email="candidate@example.test",
            phone="123",
            resume_path="uploads/resume.pdf",
            parsed_data={"skills": [], "experience": 0, "match_score": 50},
            job_id=12,
        )


def test_interviewer_candidate_query_only_returns_assignments_and_claimable_queue(
    monkeypatch,
):
    connection = FakeConnection()

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    assert candidate_db.get_interviewer_candidates(7) == []

    query, params = connection.cursor_instance.calls[0]
    compact_query = " ".join(query.split())
    assert params == (30, 7, 7)
    assert "assignment.assessment_id" in compact_query
    assert "own_assignment.interviewer_id = %s" in compact_query
    assert "c.status IN ('applied', 'pending', 'absence_of_details')" in compact_query
    assert "NOT EXISTS" in compact_query


def test_interviewer_candidate_query_applies_optional_sector_scope(monkeypatch):
    connection = FakeConnection()

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    assert candidate_db.get_interviewer_candidates(7, sector_id=2) == []

    query, params = connection.cursor_instance.calls[0]
    compact_query = " ".join(query.split())
    assert params == (30, 7, 7, 2)
    assert ") AND c.sector_id = %s" in compact_query


def test_interviewer_candidate_returns_assessment_status_separately(monkeypatch):
    connection = FakeConnection()
    results = iter([
        [(
            7, "Candidate", "candidate@example.com", "123", "resume.pdf",
            '["Python"]', 3, "BSc", 88, "Potential", None, None,
            "applied", None, None, 41, None, "in_progress", 12, "Backend Engineer",
            "running", None, None,
        )],
        [],
    ])
    connection.cursor_instance.fetchall = lambda: next(results)

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    candidate = candidate_db.get_interviewer_candidates(9)[0]

    query = " ".join(connection.cursor_instance.calls[0][0].split())
    assert "ELSE sa.status END AS assessment_status" in query
    # Unstarted schedules past the start window are reported as no-shows.
    assert "THEN 'expired'" in query
    assert "sa.scheduled_time < CURRENT_TIMESTAMP - make_interval(mins => %s)" in query
    assert candidate["status"] == "applied"
    assert candidate["assessment_status"] == "in_progress"
    # The resume analysis task is still running.
    assert "task.kind = 'resume_analysis'" in query
    assert candidate["analysis_status"] == "pending"
    assert candidate["analysis_error"] is None


def test_interviewer_candidates_name_their_job_and_the_person_s_other_applications(
    monkeypatch,
):
    connection = FakeConnection()
    results = iter([
        [
            (
                7, "Asha", "Asha@Example.com", "123", "resume.pdf", "[]", 3, "BSc",
                88, "High Match", None, None, "applied", None, None, None, None, None,
                12, "Backend Engineer", None, None, {"coding": "always"},
            ),
            (
                8, "Ravi", "ravi@example.com", "456", "ravi.pdf", "[]", 1, "BSc",
                40, "Reject", None, None, "applied", None, None, None, None, None,
                13, "Data Analyst", "failed", "The resume file is missing.",
                None,
            ),
        ],
        [
            (9, "asha@example.com", 14, "Frontend Engineer", "rejected", "2026-12-01"),
            (7, "asha@example.com", 12, "Backend Engineer", "applied", "2026-11-01"),
            (8, "ravi@example.com", 13, "Data Analyst", "applied", "2026-11-02"),
        ],
    ])
    connection.cursor_instance.fetchall = lambda: next(results)

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    asha, ravi = candidate_db.get_interviewer_candidates(9, sector_id=2)

    assert asha["applied_job_title"] == "Backend Engineer"
    assert asha["other_applications"] == [{
        "id": 9,
        "job_id": 14,
        "job_title": "Frontend Engineer",
        "status": "rejected",
        "applied_at": "2026-12-01",
    }]
    assert ravi["other_applications"] == []
    assert asha["analysis_status"] == "done"
    assert asha["assessment_settings"]["coding"] == "always"
    assert ravi["assessment_settings"]["coding"] == "optional"
    assert ravi["analysis_status"] == "failed"
    assert ravi["analysis_error"] == "The resume file is missing."
    others_query, others_params = connection.cursor_instance.calls[1]
    compact = " ".join(others_query.split())
    assert "WHERE LOWER(c.email) = ANY(%s) AND c.sector_id = %s" in compact
    assert others_params == (["asha@example.com", "ravi@example.com"], 2)


def test_application_lookup_is_per_email_and_job(monkeypatch):
    connection = FakeConnection()
    connection.cursor_instance.fetchone = lambda: None

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(candidate_db, "db_connection", fake_db_connection)

    assert candidate_db.get_application_for_job("Person@Example.com", 12) is None
    query, params = connection.cursor_instance.calls[0]
    assert "WHERE LOWER(email) = LOWER(%s) AND applied_job_id = %s" in " ".join(query.split())
    assert params == ("Person@Example.com", 12)
