"""Abandoned assessments are closed by the background sweep (issue #59)."""

import pytest

import assessment_sweeper
from assessment_db import AssessmentStateError


@pytest.fixture(autouse=True)
def reset_unscorable():
    assessment_sweeper._unscorable.clear()
    yield
    assessment_sweeper._unscorable.clear()


def test_sweep_finalizes_each_overdue_assessment_and_survives_failures(monkeypatch):
    finalized = []

    def finalize(assessment_id):
        if assessment_id == 2:
            raise RuntimeError("database hiccup")
        if assessment_id == 3:
            raise AssessmentStateError("Assessment 3 has no assigned questions")
        finalized.append(assessment_id)

    monkeypatch.setattr(assessment_sweeper, "find_overdue_assessment_ids", lambda **_: [1, 2, 3, 4])
    monkeypatch.setattr(assessment_sweeper, "finalize_assessment", finalize)
    monkeypatch.setattr(assessment_sweeper, "void_unanswered_assessment", lambda _id: False)

    assert assessment_sweeper.sweep_overdue_assessments() == 2
    assert finalized == [1, 4]

    # Unscorable data is not retried every minute; transient failures are.
    finalized.clear()
    assert assessment_sweeper.sweep_overdue_assessments() == 2
    assert 3 in assessment_sweeper._unscorable
    assert 2 not in assessment_sweeper._unscorable


def test_sweep_voids_an_attempt_that_never_received_questions(monkeypatch):
    voided = []

    def finalize(assessment_id):
        raise AssessmentStateError(f"Assessment {assessment_id} has no assigned questions")

    def void(assessment_id):
        voided.append(assessment_id)
        return True

    monkeypatch.setattr(assessment_sweeper, "find_overdue_assessment_ids", lambda **_: [5])
    monkeypatch.setattr(assessment_sweeper, "finalize_assessment", finalize)
    monkeypatch.setattr(assessment_sweeper, "void_unanswered_assessment", void)

    assert assessment_sweeper.sweep_overdue_assessments() == 1
    assert voided == [5]
    assert 5 not in assessment_sweeper._unscorable


def test_sweep_waits_for_the_grace_period(monkeypatch):
    seen = {}

    def find(**kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr(assessment_sweeper, "find_overdue_assessment_ids", find)
    assert assessment_sweeper.sweep_overdue_assessments() == 0
    assert seen == {"grace_seconds": assessment_sweeper.GRACE_SECONDS}


def test_run_forever_keeps_going_after_a_failed_sweep(monkeypatch):
    calls = []

    def sweep():
        calls.append("sweep")
        if len(calls) == 1:
            raise RuntimeError("boom")
        return 0

    class Stop(Exception):
        pass

    def sleep(seconds):
        assert seconds == assessment_sweeper.SWEEP_INTERVAL_SECONDS
        if len(calls) == 2:
            raise Stop

    monkeypatch.setattr(assessment_sweeper, "sweep_overdue_assessments", sweep)
    with pytest.raises(Stop):
        assessment_sweeper.run_forever(sleep)
    assert calls == ["sweep", "sweep"]


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"SERVER_SOFTWARE": "gunicorn/25.3.0"}, True),
        ({}, False),
        ({"SERVER_SOFTWARE": "Werkzeug/3.1"}, False),
        ({"SERVER_SOFTWARE": "gunicorn/25.3.0", "ASSESSMENT_SWEEPER_ENABLED": "false"}, False),
        ({"ASSESSMENT_SWEEPER_ENABLED": "true"}, True),
        ({"ASSESSMENT_SWEEPER_ENABLED": ""}, False),
    ],
)
def test_sweeper_runs_only_in_the_server_worker_by_default(environ, expected):
    assert assessment_sweeper.sweeper_should_run(environ) is expected


def test_start_sweeper_uses_a_socketio_background_task():
    started = []

    class FakeSocketIO:
        @staticmethod
        def sleep(_seconds):
            return None

        def start_background_task(self, target, *args):
            started.append((target, args))

    sio = FakeSocketIO()
    assert assessment_sweeper.start_sweeper(sio, {"SERVER_SOFTWARE": "gunicorn/25"}) is True
    assert started == [(assessment_sweeper.run_forever, (sio.sleep,))]
    assert assessment_sweeper.start_sweeper(sio, {}) is False


def test_importing_the_app_in_tests_does_not_start_a_sweep(monkeypatch):
    import app  # noqa: F401  (import must not spawn background work)

    assert not assessment_sweeper.sweeper_should_run()
