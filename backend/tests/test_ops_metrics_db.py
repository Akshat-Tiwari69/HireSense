"""The monitor's email and task facts, queried from a real PostgreSQL.

Skipped unless HIRESENSE_TEST_DATABASE_URL names a database with the current
schema; CI points it at its disposable database. The tests delete every
background task there, so the database's name must end in _ci or _test.
"""

import os
import re
from contextlib import contextmanager

import psycopg2
import pytest

import ops_metrics

DATABASE_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set HIRESENSE_TEST_DATABASE_URL to run the queries against PostgreSQL"
)

RECIPIENT_DOMAIN = "@ops-metrics.tests.invalid"


@contextmanager
def _cursor():
    connection = psycopg2.connect(DATABASE_URL)
    try:
        yield connection.cursor()
        connection.commit()
    finally:
        connection.close()


def _clean(cursor):
    cursor.execute("DELETE FROM email_logs WHERE recipient_email LIKE %s", (f"%{RECIPIENT_DOMAIN}",))
    cursor.execute("DELETE FROM background_tasks")


@pytest.fixture
def database():
    with _cursor() as cursor:
        cursor.execute("SELECT current_database()")
        name = cursor.fetchone()[0]
        if not re.search(r"_(ci|test)$", name):
            pytest.fail(f"Refusing to empty background_tasks in {name!r}; use a *_ci or *_test database")
        _clean(cursor)
    yield
    with _cursor() as cursor:
        _clean(cursor)


def _email(cursor, status, error, minutes_ago, number):
    cursor.execute(
        """INSERT INTO email_logs (recipient_email, recipient_name, email_type, subject,
                                   status, error_message, sent_at)
           VALUES (%s, 'Test', 'assessment_invitation', 'Invitation', %s, %s,
                   NOW() - make_interval(mins => %s))""",
        (f"person{number}{RECIPIENT_DOMAIN}", status, error, minutes_ago),
    )


def test_only_recent_delivery_failures_count(database):
    with _cursor() as cursor:
        before = ops_metrics.email_facts(cursor)["delivery_failures"]
        _email(cursor, "failed", "SMTP authentication failed", 20, 1)
        _email(cursor, "failed", "Resend rejected request (HTTP 500)", 5, 2)
        _email(cursor, "failed", "invalid recipient email", 1, 3)  # a typo, not a delivery problem
        _email(cursor, "failed", "SMTP connection or delivery failed", 45, 4)  # too old
        _email(cursor, "sent", None, 1, 5)
    with _cursor() as cursor:
        facts = ops_metrics.email_facts(cursor)

    assert facts["delivery_failures"] - before == 2
    assert facts["latest_failure"] == "Resend rejected request (HTTP 500)"
    assert facts["latest_failure_at"] is not None


def _task(cursor, status, *, run_after_minutes_ago=0, started_minutes_ago=None, finished_minutes_ago=None):
    cursor.execute(
        """INSERT INTO background_tasks (kind, status, run_after, started_at, finished_at)
           VALUES ('resume_analysis', %s,
                   NOW() - make_interval(mins => %s),
                   CASE WHEN %s::int IS NULL THEN NULL ELSE NOW() - make_interval(mins => %s::int) END,
                   CASE WHEN %s::int IS NULL THEN NULL ELSE NOW() - make_interval(mins => %s::int) END)""",
        (
            status, run_after_minutes_ago,
            started_minutes_ago, started_minutes_ago,
            finished_minutes_ago, finished_minutes_ago,
        ),
    )


def test_task_facts_show_how_long_due_work_has_waited(database):
    with _cursor() as cursor:
        _task(cursor, "queued", run_after_minutes_ago=15)
        _task(cursor, "queued", run_after_minutes_ago=2)
        _task(cursor, "queued", run_after_minutes_ago=-10)  # retry later: not due yet
        _task(cursor, "succeeded", run_after_minutes_ago=30, started_minutes_ago=25, finished_minutes_ago=24)
        _task(cursor, "failed", run_after_minutes_ago=30, started_minutes_ago=20, finished_minutes_ago=20)
        _task(cursor, "failed", run_after_minutes_ago=200, started_minutes_ago=190, finished_minutes_ago=180)
    with _cursor() as cursor:
        facts = ops_metrics.task_facts(cursor, runner_on=True)

    assert facts["runner"] == "on"
    assert facts["due"] == 2
    assert 14 * 60 <= facts["oldest_due_seconds"] <= 16 * 60
    assert 19 * 60 <= facts["seconds_since_last_start"] <= 21 * 60
    assert facts["failed_last_hour"] == 1


def test_an_empty_queue_has_nothing_waiting(database):
    with _cursor() as cursor:
        facts = ops_metrics.task_facts(cursor, runner_on=False)

    assert facts == {
        "runner": "off",
        "due": 0,
        "oldest_due_seconds": None,
        "seconds_since_last_start": None,
        "failed_last_hour": 0,
    }
