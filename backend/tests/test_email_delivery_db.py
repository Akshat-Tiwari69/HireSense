"""Confirmations, reminders and bounced invitations on a real PostgreSQL (#89).

Skipped unless HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL
name a database with the current schema whose name ends in _ci or _test.
"""

import pytest

import background_tasks
import email_db
import task_handlers
from assessment_reminders import queue_due_reminders
from test_listing_db import _sql, pytestmark, world  # noqa: F401 - the shared fixture

KIND = "assessment_reminder"


@pytest.fixture
def emails(monkeypatch):
    sent = []
    for name in ("send_application_received", "send_assessment_reminder"):
        monkeypatch.setattr(
            task_handlers, name,
            lambda *args, _name=name, **details: sent.append((_name, args, details)) or True,
        )
    return sent


def _schedule(world, starts, invited="3 days"):  # noqa: F811
    schedule = world["session"](world["candidate"]("Reminded"), starts=starts)
    _sql(
        "UPDATE scheduled_assessments SET time_zone = 'Asia/Kolkata', "
        "updated_at = now() - %s::interval WHERE id = %s", (invited, schedule),
    )
    return schedule


def _made(schedule):
    return [row[0] for row in _sql(
        "SELECT (payload->>'hours')::int FROM background_tasks WHERE kind = %s AND subject_id = %s ORDER BY id",
        (KIND, schedule),
    )]


def _drain():
    background_tasks.run_pending_tasks(kinds=[KIND])


@pytest.fixture(autouse=True)
def no_old_tasks(world):  # noqa: F811
    _sql("DELETE FROM background_tasks WHERE kind = %s", (KIND,))
    yield
    _sql("DELETE FROM background_tasks WHERE kind = %s", (KIND,))


def test_reminders_go_out_once_a_day_and_an_hour_before(world, emails):  # noqa: F811
    tomorrow = _schedule(world, "23 hours 59 minutes")
    soon = _schedule(world, "59 minutes")
    later = _schedule(world, "25 hours")
    just_invited = _schedule(world, "23 hours", invited="0 minutes")
    after_an_outage = _schedule(world, "15 hours")
    started = _schedule(world, "59 minutes")
    _sql("UPDATE scheduled_assessments SET status = 'in_progress' WHERE id = %s", (started,))

    queue_due_reminders()
    queue_due_reminders()
    assert _made(tomorrow) == [24] and _made(soon) == [1]
    for schedule in (later, just_invited, after_an_outage, started):
        assert _made(schedule) == []

    _drain()
    assert [(args[1], args[3]) for _name, args, _details in emails] == [
        ("Reminded", "24 hours"), ("Reminded", "1 hour"),
    ]
    assert emails[0][2] == {
        "time_zone": "Asia/Kolkata", "job_title": "Listing Engineer", "duration_minutes": 60,
    }


def test_a_moved_or_cancelled_assessment_gets_no_old_reminder_but_new_ones(world, emails):  # noqa: F811
    moved, cancelled = _schedule(world, "59 minutes"), _schedule(world, "59 minutes")
    queue_due_reminders()
    _sql("UPDATE scheduled_assessments SET scheduled_time = now() + interval '3 days' WHERE id = %s", (moved,))
    _sql("UPDATE scheduled_assessments SET status = 'cancelled' WHERE id = %s", (cancelled,))
    _drain()
    assert emails == []

    _sql(
        "UPDATE scheduled_assessments SET scheduled_time = now() + interval '58 minutes', "
        "updated_at = now() - interval '2 days' WHERE id = %s", (moved,),
    )
    queue_due_reminders()
    assert _made(moved) == [1, 1]


def test_an_applicant_is_greeted_by_the_name_they_typed(world, emails):  # noqa: F811
    candidate = world["candidate"]("Asha Rao")
    for given in (True, False):
        background_tasks.enqueue(
            "application_email", payload={"name_given": given}, subject=("candidate", candidate),
        )
    background_tasks.run_pending_tasks(kinds=["application_email"])
    assert [args[1:] for _name, args, _details in emails] == [
        ("Asha Rao", "Listing Engineer"), (None, "Listing Engineer"),
    ]


def test_a_bounced_invitation_shows_until_a_new_one_goes_out(world):  # noqa: F811
    candidate = world["candidate"]("Bounced Person", status="under_review")
    world["session"](candidate)
    address = _sql("SELECT email FROM candidates WHERE id = %s", (candidate,))[0][0]

    def problem():
        [row] = world["rows"]("pipeline", q="bounced person")["data"]
        return row["invitation_problem"]

    def invite(to, message_id):
        email_db.log_email(to, "Bounced Person", "assessment_invitation", "Subject",
                           provider_message_id=message_id)

    invite(address, f"re_{address}")
    assert problem() is None
    assert email_db.record_delivery(f"re_{address}", "bounced", "No such user") is True
    # A late "delivered" does not undo a bounce.
    assert email_db.record_delivery(f"re_{address}", "delivered") is True
    assert problem() == "No such user"
    assert email_db.record_delivery("re_nobody", "bounced", "x") is False

    from assessment_db import AssessmentStateError, reissue_assessment_invitation

    interviewer = world["users"]["interviewer"]
    taken = _sql("SELECT email FROM candidates WHERE id = %s", (world["candidate"]("Other"),))[0][0]
    with pytest.raises(AssessmentStateError, match="already has an application"):
        reissue_assessment_invitation(candidate, interviewer, "token-a", candidate_email=taken)
    fixed = f"fixed-{address}"
    schedule = reissue_assessment_invitation(candidate, interviewer, "token-b", candidate_email=fixed)
    assert schedule["candidate_email"] == fixed
    assert _sql("SELECT email FROM candidates WHERE id = %s", (candidate,))[0][0] == fixed
    trail = _sql(
        "SELECT details::text FROM audit_log WHERE action = 'update_candidate' AND entity_id = %s", (candidate,),
    )[0][0]
    assert "email" in trail and address not in trail
    invite(fixed, f"re_{fixed}")
    assert email_db.record_delivery(f"re_{fixed}", "delivered") is True
    assert problem() is None
