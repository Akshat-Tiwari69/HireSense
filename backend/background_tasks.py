"""Run slow work outside requests (issue #73).

A request that needs a document read or an AI call records a background task
with ``enqueue`` and answers at once; whoever waits for the outcome polls the
task (task_routes.py). Handlers live in task_handlers.py.

The runner claims due tasks with ``FOR UPDATE SKIP LOCKED``, so two workers
never run the same task, and it runs inside the gunicorn worker like the
assessment sweep, so it ships with ordinary deploys. Do not start gunicorn with
``--preload``: the app would then be imported in the arbiter. Running tasks in
the web worker is safe because documents are read in a limited child process
(document_text) and AI calls wait on the network, which eventlet multiplexes,
so a task never holds the event loop for long.

A task that raises is retried with backoff until it runs out of attempts.
An admin can then queue it again (``retry_task``), so its files are kept until
the task is deleted. ``PermanentTaskError`` fails it at once and for good: its
files are cleaned up then, and it cannot be retried. ``TaskCancelled`` ends a
task when there is nothing left to do. A running task's heartbeat is
refreshed while it runs. A worker that stops normally (a deploy restarts it)
hands its running tasks back as it exits; if it dies instead, they are queued
again once their heartbeat is older than ``STALE_AFTER_SECONDS``. Either way
handlers must be safe to run again. Finished tasks are deleted after
``RETENTION_DAYS``.
"""

from __future__ import annotations

import atexit
import importlib
import logging
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from psycopg2.extras import Json

import audit_trail
from db_config import db_connection

logger = logging.getLogger(__name__)

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"
STATUSES = (QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED)
FINISHED = (SUCCEEDED, FAILED, CANCELLED)

# How often an idle runner looks for due tasks queued by other processes.
# Tasks queued in this process wake it at once.
POLL_SECONDS = 5
HEARTBEAT_SECONDS = 20
STALE_AFTER_SECONDS = 120
MAINTENANCE_SECONDS = 60
# How often expired candidate data is purged (data_retention.py, #81).
RETENTION_SWEEP_SECONDS = 3600
RETENTION_DAYS = 30
BACKOFF_BASE_SECONDS = 30
BACKOFF_MAX_SECONDS = 3600
# Tasks at or above this priority are bulk work. One runner slot always stays
# free for the rest, so a large upload never delays work someone waits on.
BULK_PRIORITY = 7
MAX_PRIORITY = 9
MAX_MESSAGE_CHARS = 500
# Tasks mostly wait on the AI provider, which costs the event loop nothing, and
# documents are read in at most DOCUMENT_PARSE_MAX_CONCURRENT child processes
# whatever this is. Eight matches the throughput of the old in-request bulk upload.
DEFAULT_CONCURRENCY = 8
MAX_CONCURRENCY = 16

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class TaskKind:
    priority: int
    max_attempts: int
    # False when nobody would read the outcome of a late run.
    admin_retry: bool = True


# Lower priority runs first. Work someone is waiting on comes before bulk work.
TASK_KINDS = {
    "text_enhance": TaskKind(priority=0, max_attempts=1, admin_retry=False),
    "candidate_match": TaskKind(priority=1, max_attempts=3),
    "question_bank": TaskKind(priority=2, max_attempts=3),
    "assessment_questions": TaskKind(priority=2, max_attempts=3),
    "application_email": TaskKind(priority=3, max_attempts=3),
    "assessment_reminder": TaskKind(priority=3, max_attempts=3, admin_retry=False),
    "resume_analysis": TaskKind(priority=3, max_attempts=3),
    "bulk_upload": TaskKind(priority=4, max_attempts=3),
    "resume_import": TaskKind(priority=BULK_PRIORITY, max_attempts=3),
}


class PermanentTaskError(Exception):
    """Retrying cannot help. The task fails for good and shows this message."""


class RetryableTaskError(Exception):
    """A passing problem, described for people. The task is retried later."""


class TaskCancelled(Exception):
    """There is nothing left to do, for example because the record was deleted."""


@dataclass(frozen=True)
class Task:
    id: int
    kind: str
    payload: dict
    attempts: int
    max_attempts: int
    priority: int
    subject_type: Optional[str] = None
    subject_id: Optional[int] = None
    parent_id: Optional[int] = None
    created_by: Optional[int] = None


def _row_task(row) -> Task:
    """A Task from id, kind, payload, attempts, max_attempts, priority,
    subject_type, subject_id, parent_id and created_by columns."""
    return Task(
        id=row[0],
        kind=row[1],
        payload=row[2] if isinstance(row[2], dict) else {},
        attempts=row[3],
        max_attempts=row[4],
        priority=row[5],
        subject_type=row[6],
        subject_id=row[7],
        parent_id=row[8],
        created_by=row[9],
    )


Handler = Callable[[Task], Optional[dict]]
_handlers: dict[str, Handler] = {}
_cleanups: dict[str, Callable[[Task], None]] = {}
_runner: Optional["TaskRunner"] = None


def handler(kind: str, *, cleanup: Optional[Callable[[Task], None]] = None):
    """Register the function that runs tasks of ``kind``.

    ``cleanup`` deletes what a failed task left behind, such as its upload, once
    nobody can use it: when the task fails for good (PermanentTaskError), or
    when a failed task is deleted after the retention period. It must be safe
    to run twice.
    """
    if kind not in TASK_KINDS:
        raise ValueError(f"Unknown background task kind: {kind}")

    def register(function: Handler) -> Handler:
        _handlers[kind] = function
        if cleanup is not None:
            _cleanups[kind] = cleanup
        return function

    return register


def can_retry(kind: str, status: str, result) -> bool:
    """Whether an admin may queue a finished task again."""
    spec = TASK_KINDS.get(kind)
    return (
        spec is not None
        and spec.admin_retry
        and status == FAILED
        and not (isinstance(result, dict) and result.get("permanent"))
    )


def load_handlers() -> None:
    """Import the task handlers so the runner knows every kind it may claim."""
    importlib.import_module("task_handlers")


def backoff_seconds(attempt: int) -> int:
    """30 s after the first failure, then four times longer each time, capped at an hour."""
    return min(BACKOFF_BASE_SECONDS * 4 ** max(attempt - 1, 0), BACKOFF_MAX_SECONDS)


def task_concurrency(environ=os.environ) -> int:
    raw = str(environ.get("BACKGROUND_TASK_CONCURRENCY", DEFAULT_CONCURRENCY)).strip()
    try:
        value = int(raw)
    except ValueError as error:
        raise RuntimeError("BACKGROUND_TASK_CONCURRENCY must be an integer") from error
    if not 1 <= value <= MAX_CONCURRENCY:
        raise RuntimeError(f"BACKGROUND_TASK_CONCURRENCY must be between 1 and {MAX_CONCURRENCY}")
    return value


def tasks_should_run(environ=os.environ) -> bool:
    """Run inside the gunicorn worker unless BACKGROUND_TASKS_ENABLED says otherwise.

    Tests, maintenance scripts and the demo seeder import the app without
    gunicorn, so they never start a runner unless they opt in. Scripts drain the
    queue themselves with run_pending_tasks().
    """
    flag = str(environ.get("BACKGROUND_TASKS_ENABLED", "")).strip().lower()
    if flag in _FALSE:
        return False
    if flag in _TRUE:
        return True
    return str(environ.get("SERVER_SOFTWARE", "")).startswith("gunicorn/")


def _short(message: object) -> str:
    text = " ".join(str(message).split())
    return text[:MAX_MESSAGE_CHARS]


# --------------------------------------------------------------------------
# Queue operations
# --------------------------------------------------------------------------

_INSERT_SQL = """
    INSERT INTO background_tasks (
        kind, priority, max_attempts, parent_id, subject_type, subject_id,
        payload, created_by
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    RETURNING id
"""


def enqueue(
    kind: str,
    *,
    payload: Optional[dict] = None,
    subject: Optional[tuple[str, int]] = None,
    parent_id: Optional[int] = None,
    created_by: Optional[int] = None,
    cursor=None,
) -> int:
    """Queue a task and return its id.

    With ``cursor`` the task joins the caller's transaction: it becomes visible
    when the caller commits, after which the caller should call ``wake()``.
    """
    spec = TASK_KINDS.get(kind)
    if spec is None:
        raise ValueError(f"Unknown background task kind: {kind}")
    subject_type, subject_id = subject if subject else (None, None)
    params = (
        kind,
        spec.priority,
        spec.max_attempts,
        parent_id,
        subject_type,
        subject_id,
        Json(payload or {}),
        created_by,
    )
    if cursor is not None:
        cursor.execute(_INSERT_SQL, params)
        return cursor.fetchone()[0]
    with db_connection() as conn:
        own_cursor = conn.cursor()
        own_cursor.execute(_INSERT_SQL, params)
        task_id = own_cursor.fetchone()[0]
        conn.commit()
    wake()
    return task_id


def wake() -> None:
    """Tell this process's runner, if it has one, that a task is due."""
    if _runner is not None:
        _runner.wake()


def runner_started() -> bool:
    """Whether this process runs queued tasks (the monitor expects progress then)."""
    return _runner is not None


_CLAIM_SQL = """
    UPDATE background_tasks AS task
    SET status = 'running',
        attempts = task.attempts + 1,
        locked_by = %(worker)s,
        heartbeat_at = CURRENT_TIMESTAMP,
        started_at = CURRENT_TIMESTAMP,
        updated_at = CURRENT_TIMESTAMP
    WHERE task.id = (
        SELECT due.id
        FROM background_tasks AS due
        WHERE due.status = 'queued'
          AND due.run_after <= CURRENT_TIMESTAMP
          AND due.kind = ANY(%(kinds)s)
          AND due.priority <= %(max_priority)s
        ORDER BY due.priority, due.run_after, due.id
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING task.id, task.kind, task.payload, task.attempts, task.max_attempts,
              task.priority, task.subject_type, task.subject_id, task.parent_id,
              task.created_by
"""


def claim_next(worker: str, kinds, max_priority: int = MAX_PRIORITY) -> Optional[Task]:
    """Mark the most urgent due task as running for ``worker`` and return it."""
    kinds = sorted(kinds)
    if not kinds:
        return None
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            _CLAIM_SQL, {"worker": worker, "kinds": kinds, "max_priority": max_priority}
        )
        row = cursor.fetchone()
        conn.commit()
    return None if row is None else _row_task(row)


def _update_owned(task: Task, worker: str, assignments: str, params: tuple) -> bool:
    """Change a task this worker still owns; False when it was taken back."""
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            UPDATE background_tasks
            SET {assignments},
                locked_by = NULL,
                heartbeat_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s AND status = 'running' AND locked_by = %s
            """,  # noqa: S608 - fixed assignment lists below
            (*params, task.id, worker),
        )
        owned = cursor.rowcount == 1
        conn.commit()
    if not owned:
        logger.warning(
            "[TASKS] Task %s (%s) was taken back from %s before it finished",
            task.id,
            task.kind,
            worker,
        )
    return owned


def _succeed(task: Task, worker: str, result: Optional[dict]) -> bool:
    return _update_owned(
        task,
        worker,
        "status = 'succeeded', result = %s, last_error = NULL, "
        "finished_at = CURRENT_TIMESTAMP",
        (Json(result) if result is not None else None,),
    )


def _cancel(task: Task, worker: str, reason: str) -> bool:
    return _update_owned(
        task,
        worker,
        "status = 'cancelled', last_error = %s, finished_at = CURRENT_TIMESTAMP",
        (_short(reason),),
    )


def _retry_later(task: Task, worker: str, delay_seconds: int, message: str) -> bool:
    return _update_owned(
        task,
        worker,
        "status = 'queued', last_error = %s, "
        "run_after = CURRENT_TIMESTAMP + make_interval(secs => %s)",
        (_short(message), delay_seconds),
    )


def _fail(task: Task, worker: str, message: str, *, permanent: bool = False) -> bool:
    """Record a failure. A permanent one cannot be retried, so it is cleaned up now."""
    failed = _update_owned(
        task,
        worker,
        "status = 'failed', last_error = %s, result = %s, finished_at = CURRENT_TIMESTAMP",
        (_short(message), Json({"permanent": True}) if permanent else None),
    )
    if failed and permanent:
        _clean_up(task)
    return failed


def _clean_up(task: Task) -> None:
    cleanup = _cleanups.get(task.kind)
    if cleanup is None:
        return
    try:
        cleanup(task)
    except Exception:
        logger.exception("[TASKS] Clean-up after task %s (%s) failed", task.id, task.kind)


def _unexpected_message(error: Exception) -> str:
    return f"Unexpected error ({type(error).__name__}). It is logged on the server."


def execute(task: Task, worker: str) -> str:
    """Run one claimed task and record its outcome; return the new status."""
    run = _handlers.get(task.kind)
    if run is None:
        _fail(task, worker, f"No handler for {task.kind} tasks in this release.")
        return FAILED
    try:
        result = run(task)
    except TaskCancelled as reason:
        _cancel(task, worker, str(reason))
        logger.info("[TASKS] Task %s (%s) cancelled: %s", task.id, task.kind, reason)
        return CANCELLED
    except PermanentTaskError as error:
        logger.warning("[TASKS] Task %s (%s) failed: %s", task.id, task.kind, error)
        _fail(task, worker, str(error), permanent=True)
        return FAILED
    except Exception as error:
        if isinstance(error, RetryableTaskError):
            message = str(error)
            logger.warning(
                "[TASKS] Task %s (%s) attempt %s/%s: %s",
                task.id, task.kind, task.attempts, task.max_attempts, message,
            )
        else:
            message = _unexpected_message(error)
            logger.exception(
                "[TASKS] Task %s (%s) attempt %s/%s raised",
                task.id, task.kind, task.attempts, task.max_attempts,
            )
        if task.attempts < task.max_attempts:
            _retry_later(task, worker, backoff_seconds(task.attempts), message)
            return QUEUED
        _fail(task, worker, message)
        return FAILED
    _succeed(task, worker, result)
    return SUCCEEDED


def heartbeat(worker: str, task_ids) -> None:
    task_ids = sorted(task_ids)
    if not task_ids:
        return
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE background_tasks
            SET heartbeat_at = CURRENT_TIMESTAMP
            WHERE id = ANY(%s) AND status = 'running' AND locked_by = %s
            """,
            (task_ids, worker),
        )
        conn.commit()


def requeue_stale_tasks(stale_after_seconds: int = STALE_AFTER_SECONDS) -> int:
    """Queue again (or fail, when out of attempts) tasks whose runner stopped.

    A task failed here keeps its files, so an admin can retry it.
    """
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE background_tasks
            SET status = CASE WHEN attempts < max_attempts THEN 'queued' ELSE 'failed' END,
                finished_at = CASE
                    WHEN attempts < max_attempts THEN NULL ELSE CURRENT_TIMESTAMP
                END,
                run_after = CURRENT_TIMESTAMP,
                last_error = 'The server restarted while this task was running.',
                locked_by = NULL,
                heartbeat_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE status = 'running'
              AND heartbeat_at < CURRENT_TIMESTAMP - make_interval(secs => %s)
            RETURNING id, kind, payload, attempts, max_attempts, priority,
                      subject_type, subject_id, parent_id, created_by, status
            """,
            (stale_after_seconds,),
        )
        rows = cursor.fetchall()
        conn.commit()
    for row in rows:
        logger.warning("[TASKS] Task %s (%s) lost its runner; now %s", row[0], row[1], row[10])
    return len(rows)


_TASK_ROW = """id, kind, payload, attempts, max_attempts, priority, subject_type,
               subject_id, parent_id, created_by"""


def purge_finished_tasks(retention_days: int = RETENTION_DAYS) -> int:
    """Delete finished tasks older than the retention period, with their children.

    Failed tasks kept their files for a retry; those are cleaned up now.
    """
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            WITH expired AS (
                SELECT task.id
                FROM background_tasks AS task
                WHERE task.parent_id IS NULL
                  AND task.status IN ('succeeded', 'failed', 'cancelled')
                  AND task.finished_at < CURRENT_TIMESTAMP - make_interval(days => %s)
                  AND NOT EXISTS (
                      SELECT 1 FROM background_tasks AS child
                      WHERE child.parent_id = task.id
                        AND child.status IN ('queued', 'running')
                  )
            ),
            failed AS (
                SELECT {_TASK_ROW}
                FROM background_tasks
                WHERE status = 'failed'
                  AND kind = ANY(%s)
                  AND (id IN (SELECT id FROM expired) OR parent_id IN (SELECT id FROM expired))
            ),
            deleted AS (
                DELETE FROM background_tasks
                WHERE id IN (SELECT id FROM expired)
                RETURNING id
            )
            SELECT (SELECT COUNT(*) FROM deleted), failed.*
            FROM (SELECT 1) AS one
            LEFT JOIN failed ON true
            """,  # noqa: S608 - fixed column list
            (retention_days, sorted(_cleanups)),
        )
        rows = cursor.fetchall()
        conn.commit()
    deleted = rows[0][0] if rows else 0
    # Children of a failed parent go first: a bulk upload's clean-up removes
    # the folder its resumes were unpacked into.
    leftovers = sorted((row[1:] for row in rows if row[1] is not None), key=lambda row: row[8] is None)
    for row in leftovers:
        _clean_up(_row_task(row))
    if deleted:
        logger.info("[TASKS] Deleted %s finished task(s) older than %s days", deleted, retention_days)
    return deleted


def run_maintenance() -> None:
    requeue_stale_tasks()
    purge_finished_tasks()


def release_tasks(worker: str) -> int:
    """Hand a stopping worker's running tasks back to the queue.

    The interrupted attempt does not count, so a deploy never uses one up.
    Anything the task already did is safe to do again (handlers are idempotent).
    """
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE background_tasks
            SET status = 'queued', attempts = GREATEST(attempts - 1, 0),
                run_after = CURRENT_TIMESTAMP, locked_by = NULL,
                heartbeat_at = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE status = 'running' AND locked_by = %s
            """,
            (worker,),
        )
        released = cursor.rowcount
        conn.commit()
    return released


def retry_task(task_id: int, actor_id: Optional[int] = None) -> bool:
    """Queue a failed task again with a fresh set of attempts (see can_retry).

    The retry is written to the audit trail as ``retry_task`` by ``actor_id``.
    """
    kinds = sorted(kind for kind, spec in TASK_KINDS.items() if spec.admin_retry)
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE background_tasks
            SET status = 'queued', attempts = 0, run_after = CURRENT_TIMESTAMP,
                finished_at = NULL, result = NULL, locked_by = NULL,
                heartbeat_at = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
              AND status = 'failed'
              AND kind = ANY(%s)
              AND COALESCE(result->>'permanent', 'false') <> 'true'
            """,
            (task_id, kinds),
        )
        retried = cursor.rowcount == 1
        if retried:
            audit_trail.record(
                cursor, "retry_task", entity_type="background_task", entity_id=task_id,
                actor_id=actor_id,
            )
        conn.commit()
    if retried:
        wake()
    return retried


def run_pending_tasks(*, kinds=None, limit: Optional[int] = None) -> int:
    """Run due tasks in this thread until none is left; return how many ran.

    For scripts and tests, which have no runner. Tasks waiting for a retry are
    left for later.
    """
    load_handlers()
    worker = f"inline:{socket.gethostname()}:{os.getpid()}"
    ran = 0
    while limit is None or ran < limit:
        task = claim_next(worker, kinds or _handlers.keys())
        if task is None:
            break
        execute(task, worker)
        ran += 1
    return ran


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------


def _spawn_thread(function, *args):
    threading.Thread(target=function, args=args, daemon=True).start()


class TaskRunner:
    """Claims due tasks and runs up to ``concurrency`` of them at a time."""

    def __init__(self, *, concurrency: Optional[int] = None, spawn=None, worker: Optional[str] = None):
        self.concurrency = concurrency or task_concurrency()
        self.bulk_slots = max(1, self.concurrency - 1)
        self.worker = worker or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._spawn = spawn or _spawn_thread
        self._running: dict[int, int] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = False
        # The first step always does both. time.monotonic() counts from boot,
        # so it can be smaller than either interval on a fresh machine.
        self._last_heartbeat = float("-inf")
        self._last_maintenance = float("-inf")
        self._last_retention = float("-inf")

    def wake(self) -> None:
        self._wake.set()

    def running_ids(self) -> list[int]:
        with self._lock:
            return list(self._running)

    def step(self) -> None:
        """Heartbeat and maintenance when due, then fill the free slots."""
        now = time.monotonic()
        if now - self._last_heartbeat >= HEARTBEAT_SECONDS:
            self._last_heartbeat = now
            heartbeat(self.worker, self.running_ids())
        if now - self._last_maintenance >= MAINTENANCE_SECONDS:
            self._last_maintenance = now
            run_maintenance()
            self.queue_reminders()
        if now - self._last_retention >= RETENTION_SWEEP_SECONDS:
            self._last_retention = now
            self.purge_expired_data()
        self.fill_slots()

    @staticmethod
    def queue_reminders() -> None:
        """Queue the assessment reminders that are due (assessment_reminders.py)."""
        from assessment_reminders import queue_due_reminders

        try:
            queue_due_reminders()
        except Exception:
            # Tried again in a minute; queued work must not wait for it.
            logger.exception("[REMINDERS] Could not queue assessment reminders")

    @staticmethod
    def purge_expired_data() -> None:
        """Delete candidate data past its retention period (data_retention.py)."""
        from data_retention import run_retention

        try:
            run_retention()
        except Exception:
            # The next sweep tries again; queued work must not wait for it.
            logger.exception("[RETENTION] Could not purge expired candidate data")

    def fill_slots(self) -> None:
        while not self._stopping:
            with self._lock:
                running = len(self._running)
                bulk = sum(1 for priority in self._running.values() if priority >= BULK_PRIORITY)
            if running >= self.concurrency:
                return
            max_priority = MAX_PRIORITY if bulk < self.bulk_slots else BULK_PRIORITY - 1
            task = claim_next(self.worker, _handlers.keys(), max_priority)
            if task is None:
                return
            with self._lock:
                self._running[task.id] = task.priority
            self._spawn(self._run, task)

    def _run(self, task: Task) -> None:
        try:
            execute(task, self.worker)
        except Exception:
            # Recording the outcome failed (the database is unreachable). The
            # heartbeat stops, so the task is queued again once it goes stale.
            logger.exception("[TASKS] Could not record the outcome of task %s", task.id)
        finally:
            with self._lock:
                self._running.pop(task.id, None)
            self._wake.set()

    def release(self) -> None:
        """Stop claiming and hand running tasks back (the worker is exiting)."""
        self._stopping = True
        if not self.running_ids():
            return
        try:
            released = release_tasks(self.worker)
        except Exception:
            logger.exception("[TASKS] Could not hand back running tasks; they resume after %ss", STALE_AFTER_SECONDS)
            return
        if released:
            logger.info("[TASKS] Handed %s running task(s) back to the queue at shutdown", released)

    def run_forever(self) -> None:
        load_handlers()
        logger.info(
            "[TASKS] Background task runner %s started with %s slot(s)",
            self.worker,
            self.concurrency,
        )
        while True:
            self._wake.clear()
            try:
                self.step()
            except Exception:
                logger.exception("[TASKS] Background task runner step failed")
            self._wake.wait(POLL_SECONDS)


def start_runner(sio, environ=os.environ) -> Optional[TaskRunner]:
    """Start the runner as a Socket.IO background task when it should run."""
    global _runner
    if not tasks_should_run(environ):
        return None
    runner = TaskRunner(concurrency=task_concurrency(environ), spawn=sio.start_background_task)
    _runner = runner
    # gunicorn's worker exits normally after a SIGTERM (a deploy or restart).
    atexit.register(runner.release)
    sio.start_background_task(runner.run_forever)
    return runner
