"""Delete candidate data whose retention period has passed (#81).

Two rules, set in privacy_settings.py:

- Proctoring screenshots go RETENTION_EVIDENCE_DAYS after their application
  closed (hired or rejected). The integrity events stay, without images.
- Resume files go RETENTION_RESUME_DAYS after their application last changed.
  The application stays, with an empty resume_path; a file another,
  newer application still uses stays until that one expires too.

Every purge is one audit_log entry per batch (purge_evidence, purge_resumes),
naming the records it touched. Database rows change first, and files are
deleted once that commit succeeds, so a failure never leaves a row pointing
at a file that is gone. Purging never touches updated_at, so it does not
restart either clock.

The background task runner calls run_retention() every hour. Pass ``now``
to run it as of another moment (tests freeze the clock this way).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import audit_trail
from db_config import db_connection
from privacy_settings import retention_settings
from storage_config import remove_stored_upload

logger = logging.getLogger(__name__)

BATCH_SIZE = 200
RETENTION_SWEEP_SECONDS = 3600


def _now(now):
    return now if now is not None else datetime.now(timezone.utc)


def purge_expired_evidence(days: int, *, now=None, batch_size: int = BATCH_SIZE) -> int:
    """Delete the screenshots of applications closed more than ``days`` ago."""
    if days <= 0:
        return 0
    cutoff = _now(now) - timedelta(days=days)
    purged = 0
    while True:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT pv.id, pv.assessment_id, pv.screenshot_path
                FROM proctoring_violations pv
                JOIN assessments a ON a.id = pv.assessment_id
                JOIN candidates c ON c.id = a.candidate_id
                WHERE pv.screenshot_path IS NOT NULL
                  AND c.status IN ('hired', 'rejected')
                  AND c.updated_at < %s
                ORDER BY pv.id
                LIMIT %s
                FOR UPDATE OF pv SKIP LOCKED
                """,
                (cutoff, batch_size),
            )
            rows = cursor.fetchall()
            if not rows:
                return purged
            cursor.execute(
                "UPDATE proctoring_violations SET screenshot_path = NULL WHERE id = ANY(%s)",
                ([row[0] for row in rows],),
            )
            audit_trail.record(
                cursor, "purge_evidence",
                details={
                    "retention_days": days,
                    "screenshots": len(rows),
                    "assessment_ids": sorted({row[1] for row in rows}),
                },
            )
            conn.commit()
        for row in rows:
            remove_stored_upload(row[2])
        purged += len(rows)
        if len(rows) < batch_size:
            return purged


def purge_expired_resumes(days: int, *, now=None, batch_size: int = BATCH_SIZE) -> int:
    """Delete the resume files of applications unchanged for more than ``days``."""
    if days <= 0:
        return 0
    cutoff = _now(now) - timedelta(days=days)
    purged = 0
    while True:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, resume_path
                FROM candidates
                WHERE resume_path <> '' AND updated_at < %s
                ORDER BY id
                LIMIT %s
                FOR UPDATE SKIP LOCKED
                """,
                (cutoff, batch_size),
            )
            rows = cursor.fetchall()
            if not rows:
                return purged
            ids = [row[0] for row in rows]
            cursor.execute("UPDATE candidates SET resume_path = '' WHERE id = ANY(%s)", (ids,))
            # An application made from a confirmed match shares its resume file.
            cursor.execute(
                """
                SELECT path FROM unnest(%s::text[]) AS path
                WHERE NOT EXISTS (SELECT 1 FROM candidates WHERE resume_path = path)
                """,
                (sorted({row[1] for row in rows}),),
            )
            unused = [row[0] for row in cursor.fetchall()]
            audit_trail.record(
                cursor, "purge_resumes",
                details={"retention_days": days, "files": len(unused), "candidate_ids": ids},
            )
            conn.commit()
        for path in unused:
            remove_stored_upload(path)
        purged += len(rows)
        if len(rows) < batch_size:
            return purged


def run_retention(*, now=None, environ=os.environ) -> dict:
    """Apply both rules and drop old AI usage rows; returns how many screenshots and resumes were purged."""
    settings = retention_settings(environ)
    moment = _now(now)
    result = {
        "screenshots": purge_expired_evidence(settings.evidence_days, now=moment),
        "resumes": purge_expired_resumes(settings.resume_days, now=moment),
    }
    with db_connection() as conn:
        # A year of AI costs to compare with, and the month being counted.
        conn.cursor().execute(
            "DELETE FROM ai_usage WHERE created_at < %s", (moment - timedelta(days=396),)
        )
        conn.commit()
    if result["screenshots"] or result["resumes"]:
        logger.info(
            "[RETENTION] Purged %s screenshot(s) and %s resume(s) past their retention period",
            result["screenshots"], result["resumes"],
        )
    return result
