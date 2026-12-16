"""The background task queue and its routes against a real PostgreSQL.

Skipped unless HIRESENSE_TEST_DATABASE_URL names a database with the current
schema; CI points it at its disposable database. The tests delete every
background task there, so the database's name must end in _ci or _test.
"""

import os
import re
import threading
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
import pytest
from flask_jwt_extended import create_access_token

import background_tasks
import task_routes
from app import app
from background_tasks import PermanentTaskError, RetryableTaskError

DATABASE_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set HIRESENSE_TEST_DATABASE_URL to run the queue against PostgreSQL"
)

WORKER = "test-worker"
TEST_EMAIL = "background-tasks@tests.invalid"


@contextmanager
def _connect():
    connection = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.DictCursor)
    try:
        yield connection
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _sql(query, params=()):
    with _connect() as connection:
        cursor = connection.cursor()
        cursor.execute(query, params)
        rows = cursor.fetchall() if cursor.description else None
        connection.commit()
    return rows


def _clean():
    _sql("DELETE FROM background_tasks")
    _sql("DELETE FROM users WHERE email = %s", (TEST_EMAIL,))


@pytest.fixture
def queue(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to empty background_tasks in {name!r}; use a *_ci or *_test database")
    monkeypatch.setattr(background_tasks, "db_connection", _connect)
    monkeypatch.setattr(task_routes, "db_connection", _connect)
    monkeypatch.setattr(background_tasks, "_runner", None)
    monkeypatch.setattr(background_tasks, "_handlers", {})
    monkeypatch.setattr(background_tasks, "_cleanups", {})
    _clean()
    yield
    _clean()


def _row(task_id):
    return tuple(_sql(
        "SELECT status, attempts, last_error, result, locked_by, finished_at, "
        "run_after > CURRENT_TIMESTAMP AS later FROM background_tasks WHERE id = %s",
        (task_id,),
    )[0])


def _claim(kinds=("resume_import", "text_enhance", "bulk_upload"), max_priority=9):
    return background_tasks.claim_next(WORKER, kinds, max_priority)


def test_claims_follow_priority_then_age_and_skip_tasks_waiting_for_a_retry(queue):
    bulk = background_tasks.enqueue("resume_import", payload={"filename": "a.pdf"})
    urgent = background_tasks.enqueue("text_enhance", payload={"title": "Engineer"})
    later = background_tasks.enqueue("bulk_upload")
    _sql("UPDATE background_tasks SET run_after = CURRENT_TIMESTAMP + interval '1 hour' WHERE id = %s", (later,))

    assert _claim(max_priority=6).id == urgent
    assert _claim(max_priority=6) is None  # the resume import is bulk work
    claimed = _claim()
    assert claimed.id == bulk and claimed.attempts == 1 and claimed.payload == {"filename": "a.pdf"}
    assert _claim() is None
    status, attempts, _error, _result, locked_by, _finished, _later = _row(bulk)
    assert (status, attempts, locked_by) == ("running", 1, WORKER)


def test_two_workers_never_claim_the_same_task(queue):
    first = background_tasks.enqueue("resume_import")
    second = background_tasks.enqueue("resume_import")
    locked, release = threading.Event(), threading.Event()

    def hold_first_row():
        with _connect() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT id FROM background_tasks WHERE id = %s FOR UPDATE", (first,))
            locked.set()
            release.wait(10)
            connection.rollback()

    holder = threading.Thread(target=hold_first_row)
    holder.start()
    try:
        assert locked.wait(10)
        assert _claim().id == second  # the locked row is skipped, not waited for
    finally:
        release.set()
        holder.join()
    assert _claim().id == first


def test_a_passing_problem_is_queued_again_with_backoff(queue):
    background_tasks._handlers["resume_import"] = lambda task: (_ for _ in ()).throw(
        RetryableTaskError("Too many files are being read right now.")
    )
    task_id = background_tasks.enqueue("resume_import")

    assert background_tasks.execute(_claim(), WORKER) == "queued"

    status, attempts, error, result, locked_by, finished, later = _row(task_id)
    assert (status, attempts, locked_by, finished, result) == ("queued", 1, None, None, None)
    assert error == "Too many files are being read right now."
    assert later  # 30 seconds from now
    assert _claim() is None


def test_a_permanent_failure_is_cleaned_up_and_cannot_be_retried(queue):
    cleaned = []
    background_tasks._handlers["resume_import"] = lambda task: (_ for _ in ()).throw(
        PermanentTaskError("The file is password protected.")
    )
    background_tasks._cleanups["resume_import"] = lambda task: cleaned.append(task.id)
    task_id = background_tasks.enqueue("resume_import")

    assert background_tasks.execute(_claim(), WORKER) == "failed"

    status, _attempts, error, result, _locked, finished, _later = _row(task_id)
    assert (status, error, result) == ("failed", "The file is password protected.", {"permanent": True})
    assert finished is not None and cleaned == [task_id]
    assert background_tasks.retry_task(task_id) is False


def test_an_exhausted_task_keeps_its_files_and_an_admin_can_retry_it(queue):
    background_tasks._handlers["resume_import"] = lambda task: (_ for _ in ()).throw(
        RetryableTaskError("The reader stopped.")
    )
    background_tasks._cleanups["resume_import"] = lambda task: pytest.fail("cleaned up a retryable task")
    task_id = background_tasks.enqueue("resume_import")
    _sql("UPDATE background_tasks SET attempts = 2 WHERE id = %s", (task_id,))

    assert background_tasks.execute(_claim(), WORKER) == "failed"
    assert _row(task_id)[:2] == ("failed", 3)

    assert background_tasks.retry_task(task_id) is True
    status, attempts, _error, result, _locked, finished, later = _row(task_id)
    assert (status, attempts, result, finished, later) == ("queued", 0, None, None, False)
    assert background_tasks.retry_task(task_id) is False  # already queued


def test_a_late_text_enhancement_is_never_retried(queue):
    task_id = background_tasks.enqueue("text_enhance")
    _sql(
        "UPDATE background_tasks SET status = 'failed', attempts = 1, "
        "finished_at = CURRENT_TIMESTAMP WHERE id = %s",
        (task_id,),
    )
    assert background_tasks.retry_task(task_id) is False


def test_a_worker_cannot_finish_a_task_it_no_longer_owns(queue):
    task_id = background_tasks.enqueue("resume_import")
    task = _claim()
    _sql("UPDATE background_tasks SET locked_by = 'another-worker' WHERE id = %s", (task_id,))

    assert background_tasks._succeed(task, WORKER, {"status": "success"}) is False
    assert _row(task_id)[0] == "running"


def test_tasks_of_a_stopped_worker_are_queued_again_or_failed_without_clean_up(queue):
    background_tasks._cleanups["resume_import"] = lambda task: pytest.fail("cleaned up a retryable task")
    again = background_tasks.enqueue("resume_import")
    spent = background_tasks.enqueue("resume_import")
    fresh = background_tasks.enqueue("resume_import")
    for _ in range(3):
        _claim()
    _sql("UPDATE background_tasks SET attempts = max_attempts WHERE id = %s", (spent,))
    _sql(
        "UPDATE background_tasks SET heartbeat_at = CURRENT_TIMESTAMP - interval '10 minutes' "
        "WHERE id = ANY(%s)",
        ([again, spent],),
    )

    assert background_tasks.requeue_stale_tasks() == 2

    assert _row(again)[:3] == ("queued", 1, "The server restarted while this task was running.")
    status, _attempts, _error, _result, locked_by, finished, _later = _row(spent)
    assert (status, locked_by) == ("failed", None) and finished is not None
    assert _row(fresh)[0] == "running"
    assert background_tasks.retry_task(spent) is True


def test_a_stopping_worker_hands_its_tasks_back_without_using_an_attempt(queue):
    mine = background_tasks.enqueue("resume_import")
    theirs = background_tasks.enqueue("resume_import")
    _claim()
    background_tasks.claim_next("other-worker", ["resume_import"])

    assert background_tasks.release_tasks(WORKER) == 1

    status, attempts, _error, _result, locked_by, _finished, later = _row(mine)
    assert (status, attempts, locked_by, later) == ("queued", 0, None, False)
    assert _row(theirs)[0] == "running"
    assert _claim().id == mine


def test_old_finished_tasks_are_deleted_with_their_children_and_failed_files_cleaned(queue):
    cleaned = []
    background_tasks._cleanups["bulk_upload"] = lambda task: cleaned.append(("archive", task.id))
    background_tasks._cleanups["resume_import"] = lambda task: cleaned.append(("resume", task.id))
    old_upload = background_tasks.enqueue("bulk_upload", payload={"archive": "old.zip"})
    failed_resume = background_tasks.enqueue("resume_import", parent_id=old_upload)
    stored_resume = background_tasks.enqueue("resume_import", parent_id=old_upload)
    recent_failure = background_tasks.enqueue("bulk_upload")
    busy_upload = background_tasks.enqueue("bulk_upload")
    busy_child = background_tasks.enqueue("resume_import", parent_id=busy_upload)

    def finish(task_id, status, days_ago):
        _sql(
            "UPDATE background_tasks SET status = %s, attempts = 1, "
            "finished_at = CURRENT_TIMESTAMP - make_interval(days => %s) WHERE id = %s",
            (status, days_ago, task_id),
        )

    finish(old_upload, "failed", 40)
    finish(failed_resume, "failed", 40)
    finish(stored_resume, "succeeded", 40)
    finish(recent_failure, "failed", 2)
    finish(busy_upload, "succeeded", 40)  # one of its resumes is still queued

    assert background_tasks.purge_finished_tasks() == 1

    remaining = {row[0] for row in _sql("SELECT id FROM background_tasks")}
    assert remaining == {recent_failure, busy_upload, busy_child}
    assert cleaned == [("resume", failed_resume), ("archive", old_upload)]  # children first
    assert background_tasks.purge_finished_tasks() == 0


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


@pytest.fixture
def client(queue):
    return app.test_client(), app


def _headers(app, user_id, role):
    with app.app_context():
        token = create_access_token(identity=str(user_id), additional_claims={"role": role, "name": "T"})
    return {"Authorization": f"Bearer {token}"}


def _test_user():
    return _sql(
        "INSERT INTO users (email, password_hash, role, name) VALUES (%s, 'x', 'admin', 'Asha') RETURNING id",
        (TEST_EMAIL,),
    )[0][0]


def test_a_bulk_upload_reports_progress_and_each_file_to_its_creator(client):
    test_client, app = client
    user_id = _test_user()
    upload = background_tasks.enqueue(
        "bulk_upload", payload={"upload_name": "march.zip"}, created_by=user_id
    )
    imported = background_tasks.enqueue(
        "resume_import", payload={"filename": "a.pdf"}, parent_id=upload, created_by=user_id
    )
    duplicate = background_tasks.enqueue(
        "resume_import", payload={"filename": "b.pdf"}, parent_id=upload, created_by=user_id
    )
    broken = background_tasks.enqueue(
        "resume_import", payload={"filename": "c.pdf"}, parent_id=upload, created_by=user_id
    )
    background_tasks.enqueue("resume_import", payload={"filename": "d.pdf"}, parent_id=upload, created_by=user_id)
    for task_id, status, result in (
        (upload, "succeeded", {"total": 4, "job": {"id": 1, "title": "Engineer"}}),
        (imported, "succeeded", {"status": "success", "candidate_id": 9}),
        (duplicate, "succeeded", {"status": "duplicate"}),
        (broken, "failed", None),
    ):
        _sql(
            "UPDATE background_tasks SET status = %s, attempts = 1, result = %s, "
            "finished_at = CURRENT_TIMESTAMP WHERE id = %s",
            (status, psycopg2.extras.Json(result) if result else None, task_id),
        )

    response = test_client.get(f"/api/tasks/{upload}", headers=_headers(app, user_id, "recruiter"))

    assert response.status_code == 200
    task = response.get_json()["data"]
    assert (task["state"], task["label"], task["created_by"]["name"]) == ("succeeded", "march.zip", "Asha")
    assert task["progress"] == {
        "total": 4, "done": 3, "finished": False,
        "queued": 1, "running": 0, "success": 1, "duplicates": 1, "errors": 1,
    }
    assert [item["filename"] for item in task["items"]] == ["a.pdf", "b.pdf", "c.pdf", "d.pdf"]
    assert [item["can_retry"] for item in task["items"]] == [False, False, True, False]
    assert task["items"][0]["result"]["candidate_id"] == 9


def test_only_the_creator_or_an_admin_can_read_a_task(client):
    test_client, app = client
    user_id = _test_user()
    task_id = background_tasks.enqueue("text_enhance", payload={"title": "Engineer"}, created_by=user_id)

    other = test_client.get(f"/api/tasks/{task_id}", headers=_headers(app, user_id + 1, "interviewer"))
    admin = test_client.get(f"/api/tasks/{task_id}", headers=_headers(app, user_id + 1, "admin"))
    missing = test_client.get("/api/tasks/987654321", headers=_headers(app, user_id, "admin"))

    assert other.status_code == 404
    assert admin.status_code == 200 and admin.get_json()["data"]["result"] is None
    assert missing.status_code == 404


def test_admins_list_tasks_with_counts_and_retry_failures(client):
    test_client, app = client
    user_id = _test_user()
    admin = _headers(app, user_id, "admin")
    ids = [background_tasks.enqueue("resume_analysis", subject=None) for _ in range(3)]
    _sql(
        "UPDATE background_tasks SET status = 'failed', attempts = 3, last_error = 'Busy', "
        "finished_at = CURRENT_TIMESTAMP WHERE id = %s",
        (ids[0],),
    )

    page = test_client.get("/api/admin/tasks?limit=2", headers=admin).get_json()["data"]
    assert [task["id"] for task in page["tasks"]] == [ids[2], ids[1]]
    assert page["next_before"] == ids[1]
    assert page["counts"]["queued"] == 2 and page["counts"]["failed"] == 1
    rest = test_client.get(f"/api/admin/tasks?before={ids[1]}", headers=admin).get_json()["data"]
    assert [task["id"] for task in rest["tasks"]] == [ids[0]]
    failed = test_client.get("/api/admin/tasks?state=failed", headers=admin).get_json()["data"]
    assert [(task["id"], task["message"], task["can_retry"]) for task in failed["tasks"]] == [
        (ids[0], "Busy", True)
    ]
    assert test_client.get("/api/admin/tasks?state=lost", headers=admin).status_code == 400
    assert test_client.get(
        "/api/admin/tasks", headers=_headers(app, user_id, "interviewer")
    ).status_code == 403

    retried = test_client.post(f"/api/admin/tasks/{ids[0]}/retry", headers=admin)
    assert retried.status_code == 200 and retried.get_json()["data"]["state"] == "queued"
    assert test_client.post(f"/api/admin/tasks/{ids[0]}/retry", headers=admin).status_code == 409
