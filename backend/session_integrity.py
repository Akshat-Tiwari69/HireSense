"""A session's integrity record, for the people who act on it (#66).

The hiring reviewer sees what was flagged while the candidate took the
assessment: counts by severity and type, a timeline, and the screenshots kept
as evidence. The proctor who watched the session records a verdict (clear,
review needed, or an integrity concern) with notes, which the reviewer sees
before deciding.

Integrity signals come from the candidate's browser and can be wrong, so they
are evidence for a person to weigh. Nothing here changes a score.
"""

from __future__ import annotations

from pathlib import Path

from psycopg2.extras import RealDictCursor

import audit_trail
from db_config import db_connection
from storage_config import get_upload_root, is_within_upload_root
from user_db import DatabaseError


VERDICTS = ("clear", "review_needed", "integrity_concern")
# A reviewer needs to know why a session needs a second look.
NOTES_REQUIRED = frozenset({"review_needed", "integrity_concern"})
MAX_NOTES_LENGTH = 2_000
SEVERITIES = ("critical", "high", "medium", "low")
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
# A browser can report many events; the timeline keeps the most severe ones.
TIMELINE_LIMIT = 200
SCREENSHOT_PREFIX = "/uploads/"
VERDICT_AUDIT_ACTION = "record_proctoring_verdict"


class VerdictRefused(Exception):
    """A verdict that cannot be recorded, with the status code to answer."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def parse_verdict(data):
    """Return ``(verdict, notes)`` from a request body, or raise VerdictRefused."""

    if not isinstance(data, dict):
        raise VerdictRefused("A JSON object is required")
    verdict = data.get("verdict")
    if verdict not in VERDICTS:
        raise VerdictRefused(f"verdict must be one of: {', '.join(VERDICTS)}")
    notes = data.get("notes")
    if notes is None:
        notes = ""
    if not isinstance(notes, str):
        raise VerdictRefused("notes must be text")
    notes = notes.strip()
    if len(notes) > MAX_NOTES_LENGTH:
        raise VerdictRefused(f"notes must be at most {MAX_NOTES_LENGTH:,} characters")
    if verdict in NOTES_REQUIRED and not notes:
        raise VerdictRefused("Say what the hiring reviewer should look at.")
    return verdict, notes or None


def violation_screenshot_file(storage_path):
    """The stored screenshot's file, or None when it is not a private upload."""

    if not isinstance(storage_path, str) or not storage_path.startswith(SCREENSHOT_PREFIX):
        return None
    file_path = (get_upload_root() / Path(storage_path.removeprefix(SCREENSHOT_PREFIX))).resolve()
    if not is_within_upload_root(file_path) or not file_path.is_file():
        return None
    return file_path


def _verdict_view(row):
    if row is None or row["verdict"] is None:
        return None
    return {
        "verdict": row["verdict"],
        "notes": row["notes"],
        "proctor_name": row["proctor_name"],
        "recorded_at": row["recorded_at"],
    }


def _load_verdict(cursor, assessment_id):
    cursor.execute(
        """
        SELECT pv.verdict, pv.notes, pv.updated_at AS recorded_at, u.name AS proctor_name
        FROM proctoring_verdicts pv
        LEFT JOIN users u ON u.id = pv.proctor_id
        WHERE pv.assessment_id = %s
        """,
        (assessment_id,),
    )
    return _verdict_view(cursor.fetchone())


def load_verdict(assessment_id):
    """The proctor's current verdict on an assessment, or None."""

    try:
        with db_connection() as conn:
            return _load_verdict(conn.cursor(cursor_factory=RealDictCursor), assessment_id)
    except Exception as exc:
        raise DatabaseError(f"Error loading the verdict of assessment {assessment_id}") from exc


def summarise_events(groups):
    """Counts by severity and by type from ``(type, severity, count)`` groups."""

    by_severity = dict.fromkeys(SEVERITIES, 0)
    by_type = {}
    for event_type, severity, count in groups:
        severity = severity if severity in SEVERITY_RANK else "medium"
        by_severity[severity] += count
        entry = by_type.setdefault(
            event_type, {"type": event_type, "count": 0, "highest_severity": "low"}
        )
        entry["count"] += count
        if SEVERITY_RANK[severity] > SEVERITY_RANK[entry["highest_severity"]]:
            entry["highest_severity"] = severity
    return {
        "events_total": sum(by_severity.values()),
        "by_severity": by_severity,
        "highest_severity": next((name for name in SEVERITIES if by_severity[name]), None),
        "by_type": sorted(
            by_type.values(),
            key=lambda entry: (
                -SEVERITY_RANK[entry["highest_severity"]], -entry["count"], entry["type"],
            ),
        ),
    }


def load_integrity(assessment_id, screenshot_url):
    """Counts, the event timeline and the proctor's verdict for one assessment.

    ``screenshot_url(violation_id)`` is the address that serves an event's
    image behind the caller's own assignment check.
    """

    try:
        with db_connection() as conn:
            cursor = conn.cursor(cursor_factory=RealDictCursor)
            cursor.execute(
                """
                SELECT violation_type, severity, COUNT(*) AS events,
                       COUNT(screenshot_path) AS screenshots
                FROM proctoring_violations
                WHERE assessment_id = %s
                GROUP BY violation_type, severity
                """,
                (assessment_id,),
            )
            groups = cursor.fetchall()
            cursor.execute(
                """
                SELECT id, violation_type, severity, description, timestamp,
                       screenshot_path IS NOT NULL AS has_screenshot
                FROM proctoring_violations
                WHERE assessment_id = %s
                ORDER BY CASE severity
                    WHEN 'critical' THEN 4 WHEN 'high' THEN 3
                    WHEN 'medium' THEN 2 ELSE 1 END DESC,
                    timestamp, id
                LIMIT %s
                """,
                (assessment_id, TIMELINE_LIMIT),
            )
            events = sorted(cursor.fetchall(), key=lambda row: (row["timestamp"], row["id"]))
            cursor.execute(
                """
                SELECT sa.proctor_id IS NOT NULL AS proctor_assigned
                FROM assessments a
                LEFT JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
                WHERE a.id = %s
                """,
                (assessment_id,),
            )
            assignment = cursor.fetchone()
            verdict = _load_verdict(cursor, assessment_id)
    except Exception as exc:
        raise DatabaseError(f"Error loading the integrity of assessment {assessment_id}") from exc

    summary = summarise_events(
        (group["violation_type"], group["severity"], group["events"]) for group in groups
    )
    summary.update({
        "screenshots": sum(group["screenshots"] for group in groups),
        "events": [
            {
                "id": event["id"],
                "type": event["violation_type"],
                "severity": event["severity"],
                "description": event["description"],
                "timestamp": event["timestamp"],
                "screenshot_url": screenshot_url(event["id"]) if event["has_screenshot"] else None,
            }
            for event in events
        ],
        "proctor_assigned": bool(assignment and assignment["proctor_assigned"]),
        "verdict": verdict,
    })
    return summary


def violation_evidence(violation_id):
    """Return ``(assessment_id, screenshot_path)`` of an integrity event, or None."""

    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT assessment_id, screenshot_path FROM proctoring_violations WHERE id = %s",
                (violation_id,),
            )
            row = cursor.fetchone()
    except Exception as exc:
        raise DatabaseError(f"Error loading integrity event {violation_id}") from exc
    return (row[0], row[1]) if row else None


def record_verdict(assessment_id, proctor_id, verdict, notes, ip_address=None):
    """Record the assigned proctor's verdict and audit the change.

    Returns ``(verdict_view, changed)``. Raises VerdictRefused when the
    assessment is not this proctor's, is still running, or already has its
    hiring decision: the reviewer decided on the verdict they saw.
    """

    try:
        with db_connection() as conn:
            cursor = conn.cursor(cursor_factory=RealDictCursor)
            # Locking the assessment orders this against the hiring decision.
            cursor.execute(
                """
                SELECT a.status, a.final_decision
                FROM assessments a
                JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
                WHERE a.id = %s AND sa.proctor_id = %s
                FOR UPDATE OF a
                """,
                (assessment_id, proctor_id),
            )
            assessment = cursor.fetchone()
            if assessment is None:
                raise VerdictRefused("Assessment not found or not assigned to this proctor", 404)
            if assessment["status"] != "completed":
                raise VerdictRefused("You can record a verdict once the session has ended.", 409)
            if assessment["final_decision"] is not None:
                raise VerdictRefused(
                    "The hiring decision has been recorded, so the verdict can no longer change.",
                    409,
                )
            cursor.execute(
                "SELECT verdict, notes FROM proctoring_verdicts WHERE assessment_id = %s",
                (assessment_id,),
            )
            previous = cursor.fetchone()
            changed = previous is None or (previous["verdict"], previous["notes"]) != (verdict, notes)
            if changed:
                cursor.execute(
                    """
                    INSERT INTO proctoring_verdicts (assessment_id, verdict, notes, proctor_id)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (assessment_id) DO UPDATE
                    SET verdict = EXCLUDED.verdict,
                        notes = EXCLUDED.notes,
                        proctor_id = EXCLUDED.proctor_id,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (assessment_id, verdict, notes, proctor_id),
                )
                audit_trail.record(
                    cursor,
                    VERDICT_AUDIT_ACTION,
                    entity_type="assessment",
                    entity_id=assessment_id,
                    actor_id=proctor_id,
                    changes=audit_trail.changes(
                        {
                            "verdict": previous["verdict"] if previous else None,
                            "notes": previous["notes"] if previous else None,
                        },
                        {"verdict": verdict, "notes": notes},
                    ),
                    ip_address=ip_address,
                )
            current = _load_verdict(cursor, assessment_id)
            conn.commit()
            return current, changed
    except VerdictRefused:
        raise
    except Exception as exc:
        raise DatabaseError(f"Error recording the verdict of assessment {assessment_id}") from exc
