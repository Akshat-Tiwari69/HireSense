"""How the background task runner treats outcomes, retries and its slots."""

from types import SimpleNamespace

import pytest

import background_tasks
from background_tasks import (
    PermanentTaskError,
    RetryableTaskError,
    Task,
    TaskCancelled,
    TaskRunner,
)


def _task(kind="text_enhance", attempts=1, max_attempts=3, priority=0, task_id=1):
    return Task(
        id=task_id, kind=kind, payload={}, attempts=attempts,
        max_attempts=max_attempts, priority=priority,
    )


@pytest.fixture
def outcomes(monkeypatch):
    """Record how execute() finishes tasks instead of writing to a database."""
    recorded = []
    for name in ("_succeed", "_cancel", "_retry_later"):
        monkeypatch.setattr(
            background_tasks, name,
            lambda task, worker, *args, _name=name: recorded.append((_name, task.id, args)) or True,
        )

    def fail(task, worker, message, permanent=False):
        recorded.append(("_fail", task.id, (message, permanent)))
        if permanent:
            background_tasks._clean_up(task)
        return True

    monkeypatch.setattr(background_tasks, "_fail", fail)
    return recorded


@pytest.fixture
def handlers(monkeypatch):
    registry = {}
    hooks = {}
    monkeypatch.setattr(background_tasks, "_handlers", registry)
    monkeypatch.setattr(background_tasks, "_cleanups", hooks)
    return registry, hooks


def test_backoff_grows_fourfold_and_stops_at_an_hour():
    assert [background_tasks.backoff_seconds(attempt) for attempt in range(1, 7)] == [
        30, 120, 480, 1920, 3600, 3600,
    ]


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, False),
        ({"SERVER_SOFTWARE": "gunicorn/23.0.0"}, True),
        ({"SERVER_SOFTWARE": "gunicorn/23.0.0", "BACKGROUND_TASKS_ENABLED": "false"}, False),
        ({"BACKGROUND_TASKS_ENABLED": "true"}, True),
    ],
)
def test_the_runner_starts_only_inside_the_gunicorn_worker_unless_told(environ, expected):
    assert background_tasks.tasks_should_run(environ) is expected


@pytest.mark.parametrize("value", ["0", "17", "many"])
def test_bad_concurrency_settings_stop_the_app_from_starting(value):
    with pytest.raises(RuntimeError, match="BACKGROUND_TASK_CONCURRENCY"):
        background_tasks.task_concurrency({"BACKGROUND_TASK_CONCURRENCY": value})


def test_start_runner_runs_as_a_socketio_background_task(monkeypatch):
    started = []
    monkeypatch.setattr(background_tasks.atexit, "register", lambda _function: None)

    class FakeSocketIO:
        def start_background_task(self, target, *args):
            started.append(target)

    monkeypatch.setattr(background_tasks, "_runner", None)
    assert background_tasks.start_runner(FakeSocketIO(), {}) is None
    assert started == []

    runner = background_tasks.start_runner(
        FakeSocketIO(), {"BACKGROUND_TASKS_ENABLED": "true", "BACKGROUND_TASK_CONCURRENCY": "3"}
    )

    assert runner.concurrency == 3 and runner.bulk_slots == 2
    assert started == [runner.run_forever]
    assert background_tasks._runner is runner
    monkeypatch.setattr(background_tasks, "_runner", None)


def test_a_finished_handler_records_its_result(handlers, outcomes):
    registry, _hooks = handlers
    registry["text_enhance"] = lambda task: {"done": task.id}

    assert background_tasks.execute(_task(), "worker") == "succeeded"
    assert outcomes == [("_succeed", 1, ({"done": 1},))]


def test_a_cancelled_task_records_why(handlers, outcomes):
    registry, _hooks = handlers

    def gone(_task):
        raise TaskCancelled("The application was deleted.")

    registry["text_enhance"] = gone

    assert background_tasks.execute(_task(), "worker") == "cancelled"
    assert outcomes == [("_cancel", 1, ("The application was deleted.",))]


def test_a_permanent_failure_fails_at_once_and_cleans_up(handlers, outcomes):
    registry, hooks = handlers
    cleaned = []

    def unreadable(_task):
        raise PermanentTaskError("The file could not be read.")

    registry["text_enhance"] = unreadable
    hooks["text_enhance"] = lambda task: cleaned.append(task.id)

    assert background_tasks.execute(_task(attempts=1), "worker") == "failed"
    assert outcomes == [("_fail", 1, ("The file could not be read.", True))]
    assert cleaned == [1]


def test_a_passing_problem_is_retried_with_backoff(handlers, outcomes):
    registry, hooks = handlers
    hooks["text_enhance"] = lambda _task: pytest.fail("cleaned up a task that will retry")

    def busy(_task):
        raise RetryableTaskError("The reader is busy.")

    registry["text_enhance"] = busy

    assert background_tasks.execute(_task(attempts=2), "worker") == "queued"
    assert outcomes == [("_retry_later", 1, (120, "The reader is busy."))]


def test_an_unexpected_error_is_retried_without_showing_its_details(handlers, outcomes):
    registry, _hooks = handlers

    def broken(_task):
        raise KeyError("private detail")

    registry["text_enhance"] = broken

    assert background_tasks.execute(_task(attempts=1), "worker") == "queued"
    ((name, _id, (delay, message)),) = outcomes
    assert (name, delay) == ("_retry_later", 30)
    assert message == "Unexpected error (KeyError). It is logged on the server."


def test_the_last_attempt_fails_but_keeps_its_files_for_a_retry(handlers, outcomes):
    registry, hooks = handlers
    hooks["text_enhance"] = lambda _task: pytest.fail("cleaned up a task an admin may retry")

    def broken(_task):
        raise RetryableTaskError("Still busy.")

    registry["text_enhance"] = broken

    assert background_tasks.execute(_task(attempts=3, max_attempts=3), "worker") == "failed"
    assert outcomes == [("_fail", 1, ("Still busy.", False))]


def test_a_failing_clean_up_never_hides_the_outcome(handlers, outcomes):
    registry, hooks = handlers

    def unreadable(_task):
        raise PermanentTaskError("Unreadable.")

    def clean_up(_task):
        raise OSError("disk gone")

    registry["text_enhance"] = unreadable
    hooks["text_enhance"] = clean_up

    assert background_tasks.execute(_task(), "worker") == "failed"


def test_a_kind_this_release_does_not_know_is_failed_but_can_be_retried(handlers, outcomes):
    assert background_tasks.execute(_task(kind="resume_import"), "worker") == "failed"
    assert outcomes == [("_fail", 1, ("No handler for resume_import tasks in this release.", False))]


@pytest.mark.parametrize(
    ("kind", "status", "result", "expected"),
    [
        ("resume_import", "failed", None, True),
        ("resume_import", "failed", {"permanent": True}, False),
        ("resume_import", "cancelled", None, False),
        ("resume_import", "succeeded", {"status": "success"}, False),
        ("resume_import", "queued", None, False),
        ("text_enhance", "failed", None, False),  # nobody reads a late enhancement
        ("send_newsletter", "failed", None, False),
    ],
)
def test_only_failures_a_retry_can_fix_offer_one(kind, status, result, expected):
    assert background_tasks.can_retry(kind, status, result) is expected


def test_enqueue_refuses_unknown_kinds():
    with pytest.raises(ValueError, match="Unknown background task kind"):
        background_tasks.enqueue("send_newsletter")


def test_enqueue_inside_a_transaction_leaves_commit_and_wake_to_the_caller(monkeypatch):
    class Cursor:
        def execute(self, query, params):
            self.query, self.params = " ".join(query.split()), params

        @staticmethod
        def fetchone():
            return (88,)

    cursor = Cursor()
    monkeypatch.setattr(
        background_tasks, "db_connection", lambda: pytest.fail("opened its own connection")
    )
    monkeypatch.setattr(background_tasks, "wake", lambda: pytest.fail("woke before the commit"))

    task_id = background_tasks.enqueue(
        "resume_analysis", payload={"fill_name": True}, subject=("candidate", 5),
        created_by=2, cursor=cursor,
    )

    assert task_id == 88
    assert cursor.query.startswith("INSERT INTO background_tasks")
    kind, priority, max_attempts, parent, subject_type, subject_id, payload, creator = cursor.params
    assert (kind, priority, max_attempts) == ("resume_analysis", 3, 3)
    assert (parent, subject_type, subject_id, creator) == (None, "candidate", 5, 2)
    assert payload.adapted == {"fill_name": True}


def test_the_runner_keeps_a_slot_free_for_work_someone_waits_on(monkeypatch):
    monkeypatch.setattr(background_tasks, "_handlers", {"resume_import": None, "text_enhance": None})
    queue = [
        _task("resume_import", priority=7, task_id=1),
        _task("resume_import", priority=7, task_id=2),
        _task("text_enhance", priority=0, task_id=3),
        _task("resume_import", priority=7, task_id=4),
    ]
    claims = []

    def claim_next(_worker, _kinds, max_priority):
        claims.append(max_priority)
        for index, task in enumerate(queue):
            if task.priority <= max_priority:
                return queue.pop(index)
        return None

    monkeypatch.setattr(background_tasks, "claim_next", claim_next)
    spawned = []
    runner = TaskRunner(concurrency=3, spawn=lambda _function, task: spawned.append(task.id))

    runner.fill_slots()

    # Two bulk slots out of three; the third slot only takes priority work.
    assert spawned == [1, 2, 3]
    assert claims == [9, 9, 6]
    assert runner.running_ids() == [1, 2, 3]
    assert queue[0].id == 4


def test_a_finished_task_frees_its_slot_and_wakes_the_runner(monkeypatch):
    monkeypatch.setattr(background_tasks, "execute", lambda task, worker: "succeeded")
    runner = TaskRunner(concurrency=2, spawn=lambda function, task: function(task))
    runner._running[5] = 0

    runner._run(_task(task_id=5))

    assert runner.running_ids() == []
    assert runner._wake.is_set()


def test_a_task_whose_outcome_cannot_be_recorded_is_left_for_the_stale_check(monkeypatch):
    def database_down(task, worker):
        raise ConnectionError("database unreachable")

    monkeypatch.setattr(background_tasks, "execute", database_down)
    runner = TaskRunner(concurrency=1, spawn=lambda function, task: function(task))
    runner._running[6] = 0

    runner._run(_task(task_id=6))

    assert runner.running_ids() == []


@pytest.mark.parametrize("boot_seconds", [5.0, 45.0, 86_400.0])
def test_a_runner_step_heartbeats_and_maintains_on_schedule(monkeypatch, boot_seconds):
    # time.monotonic() counts from boot, so a fresh machine starts near zero.
    clock = [boot_seconds]
    monkeypatch.setattr(background_tasks, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    calls = []
    monkeypatch.setattr(background_tasks, "heartbeat", lambda worker, ids: calls.append(("beat", ids)))
    monkeypatch.setattr(background_tasks, "run_maintenance", lambda: calls.append("maintenance"))
    monkeypatch.setattr(TaskRunner, "purge_expired_data", staticmethod(lambda: calls.append("retention")))
    monkeypatch.setattr(background_tasks, "claim_next", lambda *_args: None)
    runner = TaskRunner(concurrency=1, spawn=lambda *_args: None)
    runner._running[9] = 3

    for elapsed in (0, 1, 20, 39, 60, 3_600):
        clock[0] = boot_seconds + elapsed
        runner.step()
        calls.append(elapsed)

    assert calls == [
        ("beat", [9]), "maintenance", "retention", 0,
        1,
        ("beat", [9]), 20,
        39,
        ("beat", [9]), "maintenance", 60,
        ("beat", [9]), "maintenance", "retention", 3_600,
    ]


def test_a_failed_retention_purge_does_not_stop_the_runner(monkeypatch, caplog):
    import data_retention

    def database_down(**_kwargs):
        raise ConnectionError("database unreachable")

    monkeypatch.setattr(data_retention, "run_retention", database_down)
    TaskRunner.purge_expired_data()

    assert "Could not purge expired candidate data" in caplog.text


def test_a_stopping_runner_claims_nothing_more_and_hands_back_its_tasks(monkeypatch):
    released = []
    monkeypatch.setattr(background_tasks, "release_tasks", lambda worker: released.append(worker) or 2)
    monkeypatch.setattr(background_tasks, "claim_next", lambda *_args: pytest.fail("claimed while stopping"))
    runner = TaskRunner(concurrency=2, spawn=lambda *_args: None, worker="w1")
    runner._running[4] = 7

    runner.release()
    runner.fill_slots()

    assert released == ["w1"]


def test_an_idle_runner_stops_without_touching_the_database(monkeypatch):
    monkeypatch.setattr(background_tasks, "release_tasks", lambda worker: pytest.fail("no tasks to hand back"))
    TaskRunner(concurrency=1, spawn=lambda *_args: None).release()


def test_the_runner_hands_back_its_tasks_when_the_worker_exits(monkeypatch):
    registered = []
    monkeypatch.setattr(background_tasks.atexit, "register", registered.append)

    class FakeSocketIO:
        def start_background_task(self, target, *args):
            pass

    monkeypatch.setattr(background_tasks, "_runner", None)
    runner = background_tasks.start_runner(FakeSocketIO(), {"BACKGROUND_TASKS_ENABLED": "true"})

    assert registered == [runner.release]
    assert runner.concurrency == background_tasks.DEFAULT_CONCURRENCY == 8
    monkeypatch.setattr(background_tasks, "_runner", None)
