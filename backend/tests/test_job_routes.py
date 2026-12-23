"""Authorization, validation, and transaction tests for job routes."""

from contextlib import contextmanager
from types import SimpleNamespace

import psycopg2
import pytest
from flask_jwt_extended import create_access_token

import job_matcher
import job_routes
from app import app


class ScriptedCursor:
    def __init__(self, steps):
        self.steps = list(steps)
        self.executions = []
        self.current = {}
        self.rowcount = 0

    def execute(self, query, params=None):
        assert self.steps, f"Unexpected query: {query}"
        step = self.steps.pop(0)
        sql = " ".join(str(query).split())
        assert step["contains"] in sql
        self.executions.append((sql, params))
        self.current = step
        self.rowcount = step.get("rowcount", 1)

    def fetchone(self):
        return self.current.get("fetchone")

    def fetchall(self):
        return self.current.get("fetchall", [])


class FakeConnection:
    def __init__(self, steps):
        self.cursor_instance = ScriptedCursor(steps)
        self.commits = 0

    def cursor(self, *args, **kwargs):
        return self.cursor_instance

    def commit(self):
        self.commits += 1


def install_connections(monkeypatch, *step_sets):
    connections = [FakeConnection(steps) for steps in step_sets]
    pending = list(connections)

    @contextmanager
    def fake_db_connection():
        assert pending, "Unexpected database connection"
        yield pending.pop(0)

    monkeypatch.setattr(job_routes, "db_connection", fake_db_connection)
    return connections


def auth_headers(role, sector_id=None, identity="5"):
    claims = {"role": role, "name": "Test User"}
    if sector_id is not None:
        claims["sector_id"] = sector_id
    with app.app_context():
        token = create_access_token(identity=identity, additional_claims=claims)
    return {"Authorization": f"Bearer {token}"}


def valid_job_payload(**overrides):
    payload = {
        "title": "Backend Engineer",
        "required_skills": ["Python", "PostgreSQL"],
        "preferred_skills": ["Docker"],
        "min_experience": 2,
        "max_experience": 5,
        "status": "active",
        "employment_type": "full-time",
        "experience_level": "mid",
        "sector_id": 2,
    }
    payload.update(overrides)
    return payload


def test_job_mutations_reject_interviewer_role_before_database_access():
    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers("interviewer"),
        json=valid_job_payload(),
    )

    assert response.status_code == 403


def test_sector_recruiter_cannot_create_job_in_another_sector():
    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers("recruiter", sector_id=2),
        json=valid_job_payload(sector_id=3),
    )

    assert response.status_code == 403
    assert "own sector" in response.get_json()["message"]


def test_delete_sector_reports_conflict_when_the_sector_is_in_use(monkeypatch):
    class ConflictCursor:
        @staticmethod
        def execute(_query, _params=None):
            raise psycopg2.IntegrityError("sector is referenced")

    class ConflictConnection:
        @staticmethod
        def cursor():
            return ConflictCursor()

    @contextmanager
    def conflicting_connection():
        yield ConflictConnection()

    monkeypatch.setattr(job_routes, "db_connection", conflicting_connection)

    response = app.test_client().delete(
        "/api/jobs/sectors/2",
        headers=auth_headers("super_admin"),
    )

    assert response.status_code == 409
    assert response.get_json()["message"] == (
        "This sector still has staff, roles or candidates, so it cannot be deleted. "
        "Move them to another sector first."
    )


class _SectorCursor:
    def __init__(self, name, jobs, candidates):
        self.sector = (name, jobs, candidates)
        self.deleted = False

    def execute(self, query, _params=None):
        self.deleted = self.deleted or query.startswith("DELETE FROM sectors")

    def fetchone(self):
        return self.sector


@pytest.mark.parametrize(
    ("demo", "name", "jobs", "candidates", "status"),
    [
        (False, "Support", 0, 0, 200),
        (False, "Support", 1, 0, 409),
        (False, "Support", 0, 2, 409),
        (False, "Engineering", 0, 0, 200),
        (True, "Engineering", 0, 0, 403),
        (True, "Added by a visitor", 0, 0, 200),
    ],
)
def test_delete_sector_keeps_sectors_in_use_and_the_demos_own(
    monkeypatch, demo, name, jobs, candidates, status
):
    cursor = _SectorCursor(name, jobs, candidates)

    @contextmanager
    def connection():
        yield SimpleNamespace(cursor=lambda: cursor, commit=lambda: None)

    monkeypatch.setattr(job_routes, "db_connection", connection)
    monkeypatch.setattr(job_routes.audit_trail, "record", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("DEMO_MODE", "true" if demo else "false")

    response = app.test_client().delete("/api/jobs/sectors/2", headers=auth_headers("super_admin"))

    assert response.status_code == status
    assert cursor.deleted is (status == 200)


def test_active_job_rejects_past_closing_time_before_database_access():
    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers("super_admin"),
        json=valid_job_payload(closes_at="2020-01-01T00:00:00Z"),
    )

    assert response.status_code == 400
    assert "future closes_at" in response.get_json()["message"]


def test_create_job_accepts_skill_arrays_and_audits_in_same_commit(monkeypatch):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "SELECT 1 FROM sectors", "fetchone": (1,)},
            {"contains": "INSERT INTO job_descriptions", "fetchone": (11,)},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers("recruiter", sector_id=2),
        json=valid_job_payload(work_mode="remote"),
    )

    assert response.status_code == 201
    insert_sql = connection.cursor_instance.executions[1][0]
    insert_params = connection.cursor_instance.executions[1][1]
    assert "work_mode" in insert_sql
    assert "location" not in insert_sql
    assert insert_params[2] == '["Python", "PostgreSQL"]'
    assert insert_params[3] == '["Docker"]'
    assert insert_params[7] == "Remote"
    assert connection.commits == 1
    assert not connection.cursor_instance.steps


def test_create_job_defaults_work_mode_to_on_site(monkeypatch):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "SELECT 1 FROM sectors", "fetchone": (1,)},
            {"contains": "INSERT INTO job_descriptions", "fetchone": (11,)},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers("recruiter", sector_id=2),
        json=valid_job_payload(),
    )

    assert response.status_code == 201
    assert connection.cursor_instance.executions[1][1][7] == "On-Site"


def test_job_mutation_rejects_legacy_location_field():
    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers("super_admin"),
        json=valid_job_payload(location="Remote"),
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == (
        "location is no longer supported; use work_mode"
    )


def test_job_mutation_rejects_unknown_work_mode():
    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers("super_admin"),
        json=valid_job_payload(work_mode="Bengaluru"),
    )

    assert response.status_code == 400
    assert "Remote, On-Site, Hybrid" in response.get_json()["message"]


def test_public_job_detail_hides_non_active_postings(monkeypatch):
    install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT j.*, s.name as sector_name",
                "fetchone": {"id": 4, "status": "draft", "sector_id": 2},
            }
        ],
    )

    response = app.test_client().get("/api/jobs/postings/4")

    assert response.status_code == 404


def test_sector_scoped_listing_rejects_cross_sector_filter():
    response = app.test_client().get(
        "/api/jobs/postings?sector_id=3",
        headers=auth_headers("recruiter", sector_id=2),
    )

    assert response.status_code == 403


def test_update_cannot_move_job_outside_recruiter_sector(monkeypatch):
    install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT * FROM job_descriptions",
                "fetchone": {
                    "id": 4,
                    "sector_id": 2,
                    "min_experience": 2,
                    "max_experience": 5,
                },
            }
        ],
    )

    response = app.test_client().put(
        "/api/jobs/postings/4",
        headers=auth_headers("recruiter", sector_id=2),
        json={"sector_id": 3},
    )

    assert response.status_code == 403


def test_delete_archives_referenced_job_instead_of_destroying_history(monkeypatch):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT id, title, sector_id, status",
                "fetchone": {
                    "id": 4,
                    "title": "Backend Engineer",
                    "sector_id": 2,
                    "status": "active",
                },
            },
            {"contains": "SELECT EXISTS", "fetchone": {"is_referenced": True}},
            {"contains": "UPDATE job_descriptions SET status = 'closed'"},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().delete(
        "/api/jobs/postings/4",
        headers=auth_headers("recruiter", sector_id=2),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["action"] == "archived"
    statements = [sql for sql, _params in connection.cursor_instance.executions]
    assert not any("DELETE FROM job_descriptions" in sql for sql in statements)
    assert not any("closes_at =" in sql for sql in statements)
    assert connection.commits == 1
    assert not connection.cursor_instance.steps


def test_delete_archives_unreferenced_non_draft_job(monkeypatch):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT id, title, sector_id, status",
                "fetchone": {
                    "id": 4,
                    "title": "Backend Engineer",
                    "sector_id": 2,
                    "status": "paused",
                },
            },
            {"contains": "SELECT EXISTS", "fetchone": {"is_referenced": False}},
            {"contains": "UPDATE job_descriptions SET status = 'closed'"},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().delete(
        "/api/jobs/postings/4",
        headers=auth_headers("recruiter", sector_id=2),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["action"] == "archived"
    assert connection.commits == 1
    assert not connection.cursor_instance.steps


def test_delete_physically_removes_only_unreferenced_draft(monkeypatch):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT id, title, sector_id, status",
                "fetchone": {
                    "id": 4,
                    "title": "Backend Engineer",
                    "sector_id": 2,
                    "status": "draft",
                },
            },
            {"contains": "SELECT EXISTS", "fetchone": {"is_referenced": False}},
            {"contains": "DELETE FROM job_descriptions"},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().delete(
        "/api/jobs/postings/4",
        headers=auth_headers("recruiter", sector_id=2),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["action"] == "deleted"
    assert connection.commits == 1
    assert not connection.cursor_instance.steps


def test_matching_request_queues_a_sector_scoped_task(monkeypatch):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT id, sector_id FROM candidates WHERE id = %s",
                "fetchone": {"id": 7, "sector_id": 2},
            },
            {
                "contains": "AND sector_id = %s) AS any_open",
                "fetchone": {"any_open": True},
            },
        ],
    )
    queued = []
    monkeypatch.setattr(
        job_routes,
        "enqueue_task",
        lambda kind, **kwargs: queued.append((kind, kwargs)) or 31,
    )

    response = app.test_client().post(
        "/api/jobs/match-candidate",
        headers=auth_headers("recruiter", sector_id=2),
        json={"candidate_id": 7},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )

    # Matching reads the resume and asks the AI provider, so it is queued.
    assert response.status_code == 202
    assert response.get_json()["data"]["task"] == {
        "id": 31, "kind": "candidate_match", "state": "queued",
    }
    assert connection.cursor_instance.executions[1][1] == [2]
    assert queued == [(
        "candidate_match",
        {
            "payload": {"sector_id": 2, "ip": "203.0.113.9"},
            "subject": ("candidate", 7),
            "created_by": 5,
        },
    )]


@pytest.mark.parametrize(
    ("steps", "status"),
    [
        (
            [{"contains": "FROM candidates WHERE id = %s", "fetchone": {"id": 7, "sector_id": 3}}],
            403,
        ),
        (
            [
                {"contains": "FROM candidates WHERE id = %s", "fetchone": {"id": 7, "sector_id": 2}},
                {"contains": "AS any_open", "fetchone": {"any_open": False}},
            ],
            404,
        ),
        (
            [
                {"contains": "FROM candidates WHERE id = %s", "fetchone": None},
                {"contains": "AS any_open", "fetchone": {"any_open": True}},
            ],
            404,
        ),
    ],
)
def test_matching_request_queues_nothing_it_may_not_or_cannot_match(monkeypatch, steps, status):
    install_connections(monkeypatch, steps)
    monkeypatch.setattr(
        job_routes, "enqueue_task", lambda *_a, **_k: pytest.fail("queued a match")
    )

    response = app.test_client().post(
        "/api/jobs/match-candidate",
        headers=auth_headers("recruiter", sector_id=2),
        json={"candidate_id": 7},
    )

    assert response.status_code == status


def test_matching_task_is_sector_scoped_and_refreshes_stale_automatic_rows(monkeypatch):
    first, second = install_connections(
        monkeypatch,
        [
            {
                "contains": "FROM candidates WHERE id = %s",
                "fetchone": {
                    "id": 7,
                    "parsed_skills": '["Python"]',
                    "years_experience": 3,
                    "education": "BSc",
                    "resume_path": "",
                    "sector_id": 2,
                },
            },
            {
                "contains": "AND sector_id = %s ORDER BY id",
                "fetchall": [{"id": 10, "title": "Engineer", "sector_id": 2}],
            },
        ],
        [
            {"contains": "SELECT sector_id, updated_at FROM candidates", "fetchone": {"sector_id": 2}},
            {
                "contains": "SELECT id, updated_at FROM job_descriptions",
                "fetchall": [{"id": 10, "updated_at": None}],
            },
            {"contains": "DELETE FROM candidate_job_matches"},
            {"contains": "INSERT INTO candidate_job_matches"},
            {
                "contains": "SELECT job_id, match_score",
                "fetchone": {"job_id": 10, "match_score": 88},
            },
            {"contains": "UPDATE candidates"},
            {"contains": "INSERT INTO audit_log"},
        ],
    )
    monkeypatch.setattr(
        job_matcher,
        "match_candidate_to_jobs",
        lambda *args, **_kwargs: [
            {
                "job_id": 10,
                "match_score": 88,
                "skill_match_score": 90,
                "experience_match_score": 80,
                "ai_reasoning": "Strong fit",
            }
        ],
    )
    monkeypatch.setattr(job_routes, "_extract_resume_text", lambda *args: "")

    matches = job_routes.run_candidate_match(7, 2, 5, "203.0.113.9")

    assert matches[0]["job_title"] == "Engineer"
    assert "parsed_skills_json" not in first.cursor_instance.executions[0][0]
    assert first.cursor_instance.executions[1][1] == [2]
    assert "DELETE FROM candidate_job_matches" in second.cursor_instance.executions[2][0]
    # Matches are suggestions: only the pointer to the best one changes.
    update_sql, update_params = second.cursor_instance.executions[5]
    assert "match_score" not in update_sql
    assert update_params == (10, 7)
    # The audit entry names the recruiter who asked, from the task.
    audit_params = second.cursor_instance.executions[6][1]
    assert audit_params[0] == 5 and audit_params[-1] == "203.0.113.9"
    assert audit_params[2:5] == ("match_candidate", "candidate", 7)
    assert second.commits == 1


def test_matching_task_refuses_an_application_moved_to_another_sector(monkeypatch):
    install_connections(
        monkeypatch,
        [
            {
                "contains": "FROM candidates WHERE id = %s",
                "fetchone": {"id": 7, "sector_id": 3, "parsed_skills": "[]"},
            },
        ],
    )

    with pytest.raises(PermissionError):
        job_routes.run_candidate_match(7, 2, 5)


def test_candidate_match_read_rejects_cross_sector_access(monkeypatch):
    install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT sector_id FROM candidates",
                "fetchone": {"sector_id": 3},
            }
        ],
    )

    response = app.test_client().get(
        "/api/jobs/matches/7",
        headers=auth_headers("recruiter", sector_id=2),
    )

    assert response.status_code == 403


def _match_row(**overrides):
    row = {
        "match_score": 91,
        "status": "auto_matched",
        "sector_id": 2,
        "best_match_job_id": None,
        "job_status": "active",
        "closes_at": None,
        "job_sector_id": 2,
    }
    row.update(overrides)
    return row


def test_confirming_a_suggestion_adds_the_person_to_that_job_as_a_new_application(
    monkeypatch,
):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "FROM candidate_job_matches m", "fetchone": _match_row()},
            {"contains": "UPDATE candidate_job_matches"},
            {"contains": "INSERT INTO candidates", "fetchone": {"id": 42}},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().patch(
        "/api/jobs/matches/7/10",
        headers=auth_headers("recruiter", sector_id=2),
        json={"status": "confirmed"},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["message"] == "Match confirmed and added to this role's pipeline"
    assert body["data"]["application_id"] == 42
    assert body["data"]["application_created"] is True
    review_params = connection.cursor_instance.executions[1][1]
    assert review_params == ("confirmed", 5, 7, 10)
    insert_sql, insert_params = connection.cursor_instance.executions[2]
    # A copy of the person for job 10, in that job's sector; application 7 keeps its job.
    assert "ON CONFLICT DO NOTHING" in insert_sql
    assert "'applied'" in insert_sql
    assert insert_params == (91, "High Match", 10, 10, 2, 7)
    assert not any(
        "UPDATE candidates" in sql for sql, _params in connection.cursor_instance.executions
    )
    assert connection.commits == 1


def test_confirming_a_job_the_person_already_applied_for_keeps_that_application(
    monkeypatch,
):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "FROM candidate_job_matches m", "fetchone": _match_row()},
            {"contains": "UPDATE candidate_job_matches"},
            {"contains": "INSERT INTO candidates", "fetchone": None},
            {"contains": "JOIN candidates existing", "fetchone": {"id": 31}},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().patch(
        "/api/jobs/matches/7/10",
        headers=auth_headers("recruiter", sector_id=2),
        json={"status": "confirmed"},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["data"]["application_id"] == 31
    assert body["data"]["application_created"] is False
    assert body["message"] == "Match confirmed; this person already applied for this role"
    assert connection.cursor_instance.executions[3][1] == (10, 7)
    assert connection.commits == 1


def test_confirming_for_a_legacy_unscoped_candidate_creates_a_scoped_application(
    monkeypatch,
):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "FROM candidate_job_matches m",
                "fetchone": _match_row(sector_id=None),
            },
            {"contains": "UPDATE candidate_job_matches"},
            {"contains": "INSERT INTO candidates", "fetchone": {"id": 42}},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().patch(
        "/api/jobs/matches/7/10",
        headers=auth_headers("recruiter", sector_id=2),
        json={"status": "confirmed"},
    )

    assert response.status_code == 200
    _insert_sql, insert_params = connection.cursor_instance.executions[2]
    assert insert_params == (91, "High Match", 10, 10, 2, 7)


def test_rejecting_the_top_suggestion_moves_it_on_without_touching_the_application(
    monkeypatch,
):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "FROM candidate_job_matches m",
                "fetchone": _match_row(status="confirmed", best_match_job_id=10),
            },
            {"contains": "UPDATE candidate_job_matches"},
            {"contains": "SELECT m.job_id FROM candidate_job_matches m", "fetchone": {"job_id": 11}},
            {"contains": "UPDATE candidates"},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().patch(
        "/api/jobs/matches/7/10",
        headers=auth_headers("recruiter", sector_id=2),
        json={"status": "rejected"},
    )

    assert response.status_code == 200
    assert response.get_json()["message"] == "Match rejected"
    replacement_sql, replacement_params = connection.cursor_instance.executions[2]
    assert "AND j.sector_id = %s" in replacement_sql
    assert replacement_params == (7, 2)
    update_sql, update_params = connection.cursor_instance.executions[3]
    assert "SET best_match_job_id = %s, updated_at = CURRENT_TIMESTAMP" in " ".join(
        update_sql.split()
    )
    # The application's own score and sector stay as they were.
    assert "match_score" not in update_sql
    assert "sector_id" not in update_sql
    assert update_params == (11, 7)


def test_audit_log_limit_is_bounded_before_database_access():
    response = app.test_client().get(
        "/api/jobs/audit-log?limit=0",
        headers=auth_headers("super_admin"),
    )

    assert response.status_code == 400


def test_matching_reads_an_uploaded_resume_through_the_limited_reader(monkeypatch, tmp_path):
    from docx import Document

    document = Document()
    for paragraph in ("Asha   Verma", "", "Python\tand PostgreSQL"):
        document.add_paragraph(paragraph)
    resume = tmp_path / "resume.docx"
    document.save(resume)
    monkeypatch.setattr(job_routes, "get_upload_root", lambda: tmp_path)

    assert job_routes._extract_resume_text(str(resume), 7) == "Asha Verma Python and PostgreSQL"


def test_matching_continues_without_text_when_the_reader_gives_up(monkeypatch, tmp_path):
    from document_text import DocumentTextError

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.7 fixture")
    monkeypatch.setattr(job_routes, "get_upload_root", lambda: tmp_path)

    def give_up(*_args, **_kwargs):
        raise DocumentTextError("too_slow")

    monkeypatch.setattr(job_routes, "read_document", give_up)

    assert job_routes._extract_resume_text(str(resume), 7) == ""


def test_matching_never_reads_a_file_outside_the_upload_folder(monkeypatch, tmp_path):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    outside = tmp_path / "secret.docx"
    outside.write_bytes(b"PK")
    monkeypatch.setattr(job_routes, "get_upload_root", lambda: uploads)
    monkeypatch.setattr(
        job_routes, "read_document", lambda *_a, **_k: pytest.fail("read outside uploads")
    )

    assert job_routes._extract_resume_text(str(outside), 7) == ""


# Recruiters and sector admins manage their own sector's jobs (#70).
SECTOR_STAFF = ("recruiter", "sector_admin")


@pytest.mark.parametrize("role", SECTOR_STAFF)
def test_sector_staff_list_every_status_of_their_own_sector_only(monkeypatch, role):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "SELECT COUNT(*) FROM job_descriptions j", "fetchone": {"count": 1}},
            {"contains": "LIMIT %s OFFSET %s", "fetchall": [{"id": 4}]},
            {"contains": "WHERE j.id = ANY(%s::int[])", "fetchall": [{"id": 4, "status": "draft"}]},
        ],
    )

    response = app.test_client().get(
        "/api/jobs/postings?status=all", headers=auth_headers(role, sector_id=2),
    )

    assert response.status_code == 200
    sql, params = connection.cursor_instance.executions[0]
    assert "j.sector_id = %s" in sql
    assert "j.status = %s" not in sql
    assert params == (2,)
    assert response.get_json()["data"][0]["id"] == 4


@pytest.mark.parametrize("role", SECTOR_STAFF)
def test_sector_staff_create_jobs_in_their_sector_without_naming_it(monkeypatch, role):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "SELECT 1 FROM sectors", "fetchone": (1,)},
            {"contains": "INSERT INTO job_descriptions", "fetchone": (11,)},
            {"contains": "INSERT INTO audit_log"},
        ],
    )
    payload = valid_job_payload()
    del payload["sector_id"]

    response = app.test_client().post(
        "/api/jobs/postings", headers=auth_headers(role, sector_id=2), json=payload,
    )

    assert response.status_code == 201
    assert connection.cursor_instance.executions[0][1] == (2,)
    assert connection.cursor_instance.executions[1][1][8] == 2


@pytest.mark.parametrize("role", SECTOR_STAFF)
def test_sector_staff_cannot_create_a_job_in_another_sector(role):
    response = app.test_client().post(
        "/api/jobs/postings",
        headers=auth_headers(role, sector_id=2),
        json=valid_job_payload(sector_id=3),
    )

    assert response.status_code == 403


@pytest.mark.parametrize("role", SECTOR_STAFF)
def test_sector_staff_pause_their_own_job(monkeypatch, role):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT * FROM job_descriptions",
                "fetchone": {
                    "id": 4, "sector_id": 2, "status": "active", "closes_at": None,
                    "min_experience": 2, "max_experience": 5,
                },
            },
            {"contains": "UPDATE job_descriptions SET", "fetchone": {"id": 4}},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().put(
        "/api/jobs/postings/4",
        headers=auth_headers(role, sector_id=2),
        json={"status": "paused"},
    )

    assert response.status_code == 200
    sql, params = connection.cursor_instance.executions[1]
    assert "Identifier('status')" in sql
    assert params == ["paused", 4]
    assert connection.commits == 1


@pytest.mark.parametrize("role", SECTOR_STAFF)
def test_sector_staff_close_their_own_job_and_keep_its_history(monkeypatch, role):
    (connection,) = install_connections(
        monkeypatch,
        [
            {
                "contains": "SELECT id, title, sector_id, status FROM job_descriptions",
                "fetchone": {"id": 4, "title": "Backend Engineer", "sector_id": 2, "status": "active"},
            },
            {"contains": "SELECT EXISTS", "fetchone": {"is_referenced": True}},
            {"contains": "SET status = 'closed'"},
            {"contains": "INSERT INTO audit_log"},
        ],
    )

    response = app.test_client().delete(
        "/api/jobs/postings/4", headers=auth_headers(role, sector_id=2),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["action"] == "archived"
    assert connection.commits == 1


@pytest.mark.parametrize("role", SECTOR_STAFF)
@pytest.mark.parametrize(
    ("method", "path", "lookup"),
    [
        ("put", "/api/jobs/postings/4", "SELECT * FROM job_descriptions"),
        ("delete", "/api/jobs/postings/4", "SELECT id, title, sector_id, status FROM job_descriptions"),
        ("get", "/api/jobs/postings/4/candidates", "SELECT sector_id FROM job_descriptions"),
    ],
)
def test_sector_staff_cannot_change_or_inspect_another_sectors_job(
    monkeypatch, role, method, path, lookup,
):
    (connection,) = install_connections(
        monkeypatch,
        [{
            "contains": lookup,
            "fetchone": {"id": 4, "title": "Analyst", "sector_id": 3, "status": "active",
                         "min_experience": 0, "max_experience": None},
        }],
    )
    kwargs = {"json": {"status": "paused"}} if method == "put" else {}

    response = getattr(app.test_client(), method)(
        path, headers=auth_headers(role, sector_id=2), **kwargs,
    )

    assert response.status_code == 403
    assert "own sector" in response.get_json()["message"]
    assert len(connection.cursor_instance.executions) == 1
    assert connection.commits == 0


@pytest.mark.parametrize("role", SECTOR_STAFF)
def test_sector_staff_see_only_their_sectors_roles_among_a_candidates_matches(monkeypatch, role):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "SELECT sector_id FROM candidates", "fetchone": {"sector_id": 2}},
            {"contains": "FROM candidate_job_matches m", "fetchall": []},
        ],
    )

    response = app.test_client().get(
        "/api/jobs/matches/7", headers=auth_headers(role, sector_id=2),
    )

    assert response.status_code == 200
    sql, params = connection.cursor_instance.executions[1]
    assert "(%s IS NULL OR j.sector_id = %s)" in sql
    assert params == (7, 2, 2)


@pytest.mark.parametrize("role", SECTOR_STAFF)
def test_sector_staff_see_only_their_sectors_people_among_a_jobs_matches(monkeypatch, role):
    (connection,) = install_connections(
        monkeypatch,
        [
            {"contains": "SELECT sector_id FROM job_descriptions", "fetchone": {"sector_id": 2}},
            {"contains": "FROM candidate_job_matches m", "fetchall": []},
        ],
    )

    response = app.test_client().get(
        "/api/jobs/postings/10/candidates", headers=auth_headers(role, sector_id=2),
    )

    assert response.status_code == 200
    sql, params = connection.cursor_instance.executions[1]
    # Unassigned people stay visible: sector staff may confirm their suggestions.
    assert "(%s IS NULL OR c.sector_id = %s OR c.sector_id IS NULL)" in sql
    assert params == (10, 2, 2)


def test_admins_see_every_sector_in_match_lists(monkeypatch):
    first, second = install_connections(
        monkeypatch,
        [
            {"contains": "SELECT sector_id FROM candidates", "fetchone": {"sector_id": 3}},
            {"contains": "FROM candidate_job_matches m", "fetchall": []},
        ],
        [
            {"contains": "SELECT sector_id FROM job_descriptions", "fetchone": {"sector_id": 3}},
            {"contains": "FROM candidate_job_matches m", "fetchall": []},
        ],
    )
    client = app.test_client()

    assert client.get("/api/jobs/matches/7", headers=auth_headers("admin")).status_code == 200
    assert client.get(
        "/api/jobs/postings/10/candidates", headers=auth_headers("super_admin"),
    ).status_code == 200
    assert first.cursor_instance.executions[1][1] == (7, None, None)
    assert second.cursor_instance.executions[1][1] == (10, None, None)


@pytest.mark.parametrize("role", SECTOR_STAFF)
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/jobs/postings?status=all"),
        ("get", "/api/jobs/matches/7"),
        ("get", "/api/jobs/postings/10/candidates"),
    ],
)
def test_sector_staff_without_a_sector_are_refused(role, method, path):
    response = getattr(app.test_client(), method)(path, headers=auth_headers(role))

    assert response.status_code == 403
    assert response.get_json()["message"] == "No sector assigned to your account"


def test_interviewers_cannot_manage_jobs_or_matches():
    client = app.test_client()
    headers = auth_headers("interviewer")

    assert client.post("/api/jobs/postings", headers=headers, json=valid_job_payload()).status_code == 403
    assert client.put("/api/jobs/postings/4", headers=headers, json={"status": "paused"}).status_code == 403
    assert client.delete("/api/jobs/postings/4", headers=headers).status_code == 403
    assert client.get("/api/jobs/postings/4/candidates", headers=headers).status_code == 403
    assert client.post("/api/jobs/match-candidate", headers=headers, json={"candidate_id": 7}).status_code == 403
