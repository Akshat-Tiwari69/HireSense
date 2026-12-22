"""Candidate-management contract tests."""

import json
from contextlib import contextmanager, nullcontext

import admin_candidates
from flask_jwt_extended import create_access_token

from admin_candidates import _remove_resume_file
from app import app


class FakeCursor:
    rowcount = 1

    def __init__(self, rows=None, row=None):
        self.params = None
        self.executions = []
        self.rows = rows or []
        self.row = row

    def execute(self, query, params=None):
        self.executions.append((" ".join(str(query).split()), params))
        self.params = params

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows

    def executed(self, fragment):
        return [params for sql, params in self.executions if fragment in sql]


class FakeConnection:
    def __init__(self, rows=None, row=None):
        self.cursor_instance = FakeCursor(rows, row)
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def _admin_headers():
    with app.app_context():
        token = create_access_token(
            identity="1",
            additional_claims={"role": "admin", "name": "Admin"},
        )
    return {"Authorization": f"Bearer {token}"}


def test_status_update_does_not_overwrite_shortlist_status(monkeypatch):
    # name, email, phone, status, shortlist_status, match_score before the change
    connection = FakeConnection(
        row=("Private Candidate", "private@example.test", "", "applied", "Potential", 72)
    )
    monkeypatch.setattr("admin_candidates.get_connection", lambda: connection)

    response = app.test_client().put(
        "/api/admin/candidates/5",
        headers=_admin_headers(),
        json={"status": "Under Review", "email": "new@example.test"},
    )

    assert response.status_code == 200
    cursor = connection.cursor_instance
    assert cursor.executed("UPDATE candidates SET") == [["new@example.test", "under_review", 5]]
    # One audit entry in the same commit; contact details show only that they changed.
    ((audit,),) = [cursor.executed("INSERT INTO audit_log")]
    assert audit[:5] == (1, 1, "update_candidate", "candidate", 5)
    assert json.loads(audit[5])["changes"] == {
        "status": {"from": "applied", "to": "under_review"},
        "email": "changed",
    }
    assert "private@example.test" not in audit[5] and "new@example.test" not in audit[5]
    assert connection.committed is True
    assert connection.closed is True


def test_candidate_update_rejects_out_of_range_match_score():
    response = app.test_client().put(
        "/api/admin/candidates/5",
        headers=_admin_headers(),
        json={"match_score": 101},
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == "Match score must be between 0 and 100"


def test_resume_cleanup_cannot_delete_outside_upload_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_FOLDER", str(tmp_path / "uploads"))
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"candidate data")

    _remove_resume_file(str(outside))

    assert outside.exists()


def test_resume_cleanup_removes_owned_upload(tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setenv("UPLOAD_FOLDER", str(upload_dir))
    resume = upload_dir / "resume.pdf"
    resume.write_bytes(b"candidate data")

    _remove_resume_file(str(resume))

    assert not resume.exists()


def test_candidate_delete_removes_resume_and_proctoring_evidence(
    tmp_path, monkeypatch, caplog
):
    upload_dir = tmp_path / "uploads"
    evidence_dir = upload_dir / "violations"
    evidence_dir.mkdir(parents=True)
    resume = upload_dir / "resume.pdf"
    evidence = evidence_dir / "evidence.jpg"
    resume.write_bytes(b"resume")
    evidence.write_bytes(b"evidence")
    monkeypatch.setenv("UPLOAD_FOLDER", str(upload_dir))
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(upload_dir))

    monkeypatch.setattr(
        admin_candidates, "db_connection", _delete_connection(str(resume), shared=False)
    )
    response = app.test_client().delete(
        "/api/admin/candidates/5",
        headers=_admin_headers(),
    )

    assert response.status_code == 200
    assert not resume.exists()
    assert not evidence.exists()
    assert "Private Candidate" not in caplog.text
    assert "private@example.test" not in caplog.text


def _delete_connection(resume_path, shared):
    """A connection for deleting one application; shared: another one uses its resume."""

    class DeleteCursor:
        def __init__(self):
            self.queries = []

        def execute(self, query, _params=None):
            self.queries.append(" ".join(query.split()))

        def fetchone(self):
            if "SELECT EXISTS" in self.queries[-1]:
                return (shared,)
            # resume_path, status, applied_job_id
            return (resume_path, "applied", 4)

        def fetchall(self):
            return [("/uploads/violations/evidence.jpg",)]

    class DeleteConnection:
        def cursor(self):
            return DeleteCursor()

        def commit(self):
            pass

    @contextmanager
    def connection_factory():
        yield DeleteConnection()

    return connection_factory


def test_candidate_delete_keeps_a_resume_another_application_uses(tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    resume = upload_dir / "resume.pdf"
    resume.write_bytes(b"resume")
    monkeypatch.setenv("UPLOAD_FOLDER", str(upload_dir))
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(upload_dir))
    monkeypatch.setattr(
        admin_candidates, "db_connection", _delete_connection(str(resume), shared=True)
    )

    response = app.test_client().delete(
        "/api/admin/candidates/5",
        headers=_admin_headers(),
    )

    assert response.status_code == 200
    assert resume.exists()


def test_candidate_email_change_that_duplicates_an_application_is_a_conflict(monkeypatch):
    import psycopg2

    connection = FakeConnection()

    def duplicate(_query, _params=None):
        raise psycopg2.errors.UniqueViolation("duplicate key")

    connection.cursor_instance.execute = duplicate
    monkeypatch.setattr("admin_candidates.get_connection", lambda: connection)

    response = app.test_client().put(
        "/api/admin/candidates/5",
        headers=_admin_headers(),
        json={"email": "someone@example.com"},
    )

    assert response.status_code == 409
    assert response.get_json()["message"] == (
        "That email already has an application for this role"
    )
    assert connection.rolled_back is True
    assert connection.closed is True


def test_reset_uses_canonical_status_without_destroying_candidate_history(monkeypatch):
    executed = []

    class ResetCursor:
        def __init__(self):
            self.rows = iter([("Candidate", "rejected"), (False,)])

        def execute(self, query, params=None):
            executed.append((str(query), params))

        def fetchone(self):
            return next(self.rows)

        @staticmethod
        def fetchall():
            return [(9,)]  # the no-show schedule it cancelled

    class ResetConnection:
        def cursor(self):
            return ResetCursor()

        def commit(self):
            pass

    @contextmanager
    def connection_factory():
        yield ResetConnection()

    monkeypatch.setattr(admin_candidates, "db_connection", connection_factory)
    response = app.test_client().post(
        "/api/admin/reset-candidate-status/5",
        headers=_admin_headers(),
    )

    assert response.status_code == 200
    sql = "\n".join(query for query, _params in executed)
    assert "DELETE FROM assessments" not in sql
    assert "DELETE FROM scheduled_assessments" not in sql
    assert "status = 'applied'" in sql
    assert "shortlist_status" not in sql
    # A no-show schedule does not block the reset; it is cancelled with a fresh
    # token hash so the old link stops working.
    assert "scheduled_time >= CURRENT_TIMESTAMP - make_interval(mins => %s)" in " ".join(sql.split())
    cancel_query, cancel_params = next(
        (query, params) for query, params in executed if "SET status = 'cancelled'" in query
    )
    assert "WHERE candidate_id = %s AND status = 'scheduled'" in " ".join(cancel_query.split())
    assert len(cancel_params[0]) == 64 and cancel_params[1] == 5
    (audit,) = [params for query, params in executed if "INSERT INTO audit_log" in query]
    assert audit[2:5] == ("reset_candidate", "candidate", 5)
    assert json.loads(audit[5])["changes"] == {"status": {"from": "rejected", "to": "applied"}}
    assert json.loads(audit[5])["cancelled_scheduled_assessment_ids"] == [9]


def test_reset_rejects_candidate_with_active_schedule_or_assessment(monkeypatch):
    executed = []

    class ResetCursor:
        def __init__(self):
            self.rows = iter([("Candidate", "applied"), (True,)])

        def execute(self, query, params=None):
            executed.append((str(query), params))

        def fetchone(self):
            return next(self.rows)

    class ResetConnection:
        committed = False

        def cursor(self):
            return ResetCursor()

        def commit(self):
            self.committed = True

    connection = ResetConnection()

    @contextmanager
    def connection_factory():
        yield connection

    monkeypatch.setattr(admin_candidates, "db_connection", connection_factory)
    response = app.test_client().post(
        "/api/admin/reset-candidate-status/5",
        headers=_admin_headers(),
    )

    assert response.status_code == 409
    assert response.get_json()["message"] == (
        "Cancel or complete the active assessment before resetting this candidate"
    )
    assert connection.committed is False
    sql = "\n".join(query for query, _params in executed)
    assert "scheduled_assessments" in sql
    assert "assessments" in sql
    assert "status = 'applied'" not in sql


def test_blank_phone_is_optional_and_candidate_feed_hides_resume_path(monkeypatch):
    connection = FakeConnection([(
        5,
        "Candidate",
        "candidate@example.com",
        "",
        82,
        "absence_of_details",
        None,
        4,
        "Backend Engineer",
    )], row=(1,))
    monkeypatch.setattr(admin_candidates, "db_connection", lambda: nullcontext(connection))

    response = app.test_client().get(
        "/api/admin/absence-of-details",
        headers=_admin_headers(),
    )

    assert response.status_code == 200
    candidate = response.get_json()["data"][0]
    assert "phone" not in candidate["missing_fields"]
    assert "resume_path" not in candidate


def test_all_candidates_feed_hides_resume_path(monkeypatch):
    connection = FakeConnection([(
        5,
        "Candidate",
        "candidate@example.com",
        "",
        82,
        "Potential",
        "Strong API experience",
        "Limited domain experience",
        None,
        "under_review",
        12,
        "Backend Engineer",
        "failed",
        "The file could not be read as a valid PDF or DOCX document.",
    )], row=(1,))
    monkeypatch.setattr(admin_candidates, "db_connection", lambda: nullcontext(connection))

    response = app.test_client().get(
        "/api/admin/candidates",
        headers=_admin_headers(),
    )

    assert response.status_code == 200
    candidate = response.get_json()["data"][0]
    assert "resume_path" not in candidate
    # Each row is one application, so the directory names its role.
    assert candidate["applied_job_id"] == 12
    assert candidate["applied_job_title"] == "Backend Engineer"
    # Its newest resume analysis task failed, so the directory says why.
    assert candidate["analysis_status"] == "failed"
    assert candidate["analysis_error"].startswith("The file could not be read")
