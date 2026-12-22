"""Remind candidates of a scheduled assessment, a day and an hour before it (#89).

The task runner calls ``queue_due_reminders`` once a minute. Each reminder is a
background task that names the schedule, the time it had and which reminder it is,
and that task is also the record that the reminder was made: a second one is never
queued, while an assessment moved to another time gets new ones.
"""

from __future__ import annotations

import logging

from background_tasks import TASK_KINDS, wake
from db_config import db_connection

logger = logging.getLogger(__name__)

KIND = "assessment_reminder"
# Hours before the start: how many hours must still be left, and the wording. After
# an outage a late "in 24 hours" is dropped rather than sent just before the start.
REMINDERS = {24: (20, "24 hours"), 1: (0, "1 hour")}

# updated_at: someone who was invited, moved or sent a new link less than a day
# before the start just got an email, so the day-before reminder is left out.
_QUEUE_SQL = """
    INSERT INTO background_tasks (kind, priority, max_attempts, subject_type, subject_id, payload)
    SELECT %s, %s, %s, 'scheduled_assessment', sa.id,
           jsonb_build_object('hours', %s, 'scheduled_time', sa.scheduled_time)
    FROM scheduled_assessments sa
    WHERE sa.status = 'scheduled'
      AND sa.scheduled_time <= CURRENT_TIMESTAMP + make_interval(hours => %s)
      AND sa.scheduled_time > CURRENT_TIMESTAMP + make_interval(hours => %s)
      AND sa.updated_at <= sa.scheduled_time - make_interval(hours => %s)
      AND NOT EXISTS (
          SELECT 1 FROM background_tasks made
          WHERE made.subject_type = 'scheduled_assessment'
            AND made.subject_id = sa.id
            AND made.kind = %s
            AND (made.payload->>'hours')::INTEGER = %s
            AND (made.payload->>'scheduled_time')::TIMESTAMPTZ = sa.scheduled_time
      )
"""


def queue_due_reminders() -> int:
    """Queue every reminder that is due and not made yet; return how many."""
    spec = TASK_KINDS[KIND]
    queued = 0
    with db_connection() as conn:
        cursor = conn.cursor()
        # Two workers (a deploy overlaps them) must not both find one missing.
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('hiresense.assessment_reminders'))")
        for hours, (at_least, _wording) in REMINDERS.items():
            cursor.execute(
                _QUEUE_SQL,
                (KIND, spec.priority, spec.max_attempts, hours, hours, at_least, hours, KIND, hours),
            )
            queued += cursor.rowcount
        conn.commit()
    if queued:
        logger.info("[REMINDERS] Queued %s assessment reminder(s)", queued)
        wake()
    return queued


def reminder_details(schedule_id: int, scheduled_time: str):
    """What the reminder says, or None when the assessment started, moved or was cancelled."""
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT c.email, c.name, sa.scheduled_time, sa.time_zone, j.title, sa.assessment_settings
            FROM scheduled_assessments sa
            JOIN candidates c ON c.id = sa.candidate_id
            LEFT JOIN job_descriptions j ON j.id = COALESCE(sa.job_id, c.applied_job_id)
            WHERE sa.id = %s AND sa.status = 'scheduled'
              AND sa.scheduled_time = %s::TIMESTAMPTZ AND sa.scheduled_time > CURRENT_TIMESTAMP
            """,
            (schedule_id, scheduled_time),
        )
        return cursor.fetchone()
