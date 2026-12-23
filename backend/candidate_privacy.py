"""Export or erase everything stored about one candidate (#81).

A candidate is a person, found by email: since #68 each application is its own
candidates row, so both actions cover every application from that address.

- export_person() builds a ZIP: data.json (applications, screening results,
  assessments with the candidate's answers and scores, integrity events,
  proctor verdicts, schedules, emails sent, consent records and the history of
  each application), the resume files and the screenshots. Question content and
  hidden test cases are left out, because they are reused in other assessments.
- erase_person() deletes the applications (their assessments, answers,
  schedules, matches and evidence go with them), the email log rows sent to the
  address, and the files. Bulk-upload results that named the person keep only
  their outcome. What stays is the audit trail, which never holds a name, email
  or phone number; the IP address and browser are cleared from the entries the
  candidate made (consent, accepting the rules), and the erase entry itself is
  the tombstone.

Both write one audit entry, in the same transaction as what they read or
delete. Files are removed only after the erase commits.
"""

from __future__ import annotations

import json
import tempfile
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal

from psycopg2.extras import RealDictCursor

import audit_trail
from db_config import db_connection
from demo_mode import shown_ip_address
from session_integrity import violation_screenshot_file
from storage_config import remove_stored_upload, stored_upload_file
from public_errors import InputError

EXPORT_FORMAT = "hiresense-candidate-export/1"
# What a bulk upload's results show for a file whose candidate was erased.
ERASED_FILENAME = "(erased)"
# A ZIP stays in memory up to this size, then moves to a temporary file.
SPOOL_BYTES = 16 * 1024 * 1024
# Audit actions a candidate makes, or that record what they agreed to.
CONSENT_ACTIONS = ("give_consent", "accept_assessment_rules")

README = """HireSense candidate data export
================================

data.json holds everything HireSense stores about the person with this email
address: each application and its screening results, assessments with their
answers and scores, integrity events, proctor verdicts, schedules, the emails
sent, consent records and the history of each application.

files/ holds the resume of each application and the screenshots taken during
proctored assessments. A file named in data.json but missing here was already
deleted under the retention policy.

Assessment questions are not included: the same questions are used for other
candidates. Staff are not named.
"""


class ConfirmationMismatch(InputError):
    """The email typed to confirm an erase is not the candidate's."""


def _plain(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _rows(cursor, query, params):
    cursor.execute(query, params)
    return [_plain(dict(row)) for row in cursor.fetchall()]


def _lines(text):
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def _skills(raw):
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def person_email(cursor, candidate_id, *, lock=False):
    """The normalized email of the candidate's applications, or None."""
    cursor.execute(
        f"SELECT lower(email) AS email FROM candidates WHERE id = %s{' FOR UPDATE' if lock else ''}",
        (candidate_id,),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return row["email"] if isinstance(row, dict) else row[0]


def _applications(cursor, email, *, lock=False):
    cursor.execute(
        f"""
        SELECT c.id, c.name, c.email, c.phone, c.status, c.resume_path,
               c.applied_job_id, j.title AS applied_job_title,
               c.screening_breakdown, c.match_score, c.shortlist_status, c.parsed_skills, c.years_experience,
               c.education, c.pros, c.cons, c.created_at, c.updated_at
        FROM candidates c
        LEFT JOIN job_descriptions j ON j.id = c.applied_job_id
        WHERE lower(c.email) = %s
        ORDER BY c.id
        {'FOR UPDATE OF c' if lock else ''}
        """,
        (email,),
    )
    return [dict(row) for row in cursor.fetchall()]


def summarize_person(candidate_id):
    """What an export or erase would cover, for the admin's confirmation; None if missing."""
    with db_connection() as conn:
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        email = person_email(cursor, candidate_id)
        if email is None:
            return None
        applications = _applications(cursor, email)
        ids = [app["id"] for app in applications]
        cursor.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM assessments WHERE candidate_id = ANY(%s)) AS assessments,
              (SELECT COUNT(*) FROM proctoring_violations pv
                 JOIN assessments a ON a.id = pv.assessment_id
                WHERE a.candidate_id = ANY(%s) AND pv.screenshot_path IS NOT NULL) AS screenshots,
              (SELECT COUNT(*) FROM email_logs WHERE lower(recipient_email) = %s) AS emails
            """,
            (ids, ids, email),
        )
        counts = dict(cursor.fetchone())
        consent = _rows(
            cursor,
            """
            SELECT details->>'notice_version' AS notice_version, created_at AS recorded_at
            FROM audit_log
            WHERE action = 'give_consent' AND entity_type = 'candidate' AND entity_id = ANY(%s)
            ORDER BY id
            """,
            (ids,),
        )
    return {
        "email": email,
        "applications": [
            _plain({
                "id": app["id"],
                "job_title": app["applied_job_title"],
                "status": app["status"],
                "created_at": app["created_at"],
                "has_resume": bool(app["resume_path"]),
            })
            for app in applications
        ],
        "assessments": counts["assessments"],
        "screenshots": counts["screenshots"],
        "emails": counts["emails"],
        "consent": consent,
    }


def _application_view(app, resume_file):
    return _plain({
        "id": app["id"],
        "name": app["name"],
        "email": app["email"],
        "phone": app["phone"] or None,
        "status": app["status"],
        "applied_job": {"id": app["applied_job_id"], "title": app["applied_job_title"]},
        "applied_at": app["created_at"],
        "last_changed_at": app["updated_at"],
        "screening": {
            "match_score": app["match_score"],
            "shortlist": app["shortlist_status"],
            "score_breakdown": app["screening_breakdown"],
            "skills": _skills(app["parsed_skills"]),
            "years_experience": app["years_experience"],
            "education": app["education"],
            "strengths": _lines(app["pros"]),
            "concerns": _lines(app["cons"]),
        },
        "resume_file": resume_file,
    })


def _assessments(cursor, ids):
    assessments = _rows(
        cursor,
        """
        SELECT a.id, a.candidate_id AS application_id, j.title AS job_title, a.status,
               a.started_at, a.completed_at, a.technical_score, a.psychometric_score,
               a.overall_score, a.automated_recommendation, a.automated_rationale,
               a.recommended_next_step, a.final_decision, a.final_rationale,
               a.proctoring_violations AS integrity_event_count
        FROM assessments a
        LEFT JOIN job_descriptions j ON j.id = a.job_id
        WHERE a.candidate_id = ANY(%s)
        ORDER BY a.id
        """,
        (ids,),
    )
    assessment_ids = [assessment["id"] for assessment in assessments]
    answers = {
        "multiple_choice": _rows(
            cursor,
            """
            SELECT assessment_id, question_id, selected_answer, is_correct, time_spent,
                   created_at AS answered_at
            FROM mcq_responses WHERE assessment_id = ANY(%s) ORDER BY id
            """,
            (assessment_ids,),
        ),
        "coding": _rows(
            cursor,
            """
            SELECT assessment_id, problem_id, language, code, test_cases_passed,
                   total_test_cases, submitted_at
            FROM coding_submissions WHERE assessment_id = ANY(%s) ORDER BY id
            """,
            (assessment_ids,),
        ),
        "coding_drafts": _rows(
            cursor,
            """
            SELECT assessment_id, problem_id, language, code, updated_at
            FROM coding_drafts WHERE assessment_id = ANY(%s) ORDER BY id
            """,
            (assessment_ids,),
        ),
        "work_style": _rows(
            cursor,
            """
            SELECT assessment_id, question_id, trait, score, scenario_response,
                   created_at AS answered_at
            FROM psychometric_responses WHERE assessment_id = ANY(%s) ORDER BY id
            """,
            (assessment_ids,),
        ),
    }
    events = _rows(
        cursor,
        """
        SELECT id, assessment_id, violation_type AS type, description, severity,
               timestamp AS recorded_at, screenshot_path
        FROM proctoring_violations WHERE assessment_id = ANY(%s) ORDER BY id
        """,
        (assessment_ids,),
    )
    verdicts = _rows(
        cursor,
        """
        SELECT assessment_id, verdict, notes, updated_at AS recorded_at
        FROM proctoring_verdicts WHERE assessment_id = ANY(%s)
        """,
        (assessment_ids,),
    )
    by_id = {assessment["id"]: assessment for assessment in assessments}
    for assessment in assessments:
        assessment["answers"] = {kind: [] for kind in answers}
        assessment["integrity_events"] = []
        assessment["proctor_verdict"] = None
    for kind, rows in answers.items():
        for row in rows:
            by_id[row.pop("assessment_id")]["answers"][kind].append(row)
    for verdict in verdicts:
        by_id[verdict.pop("assessment_id")]["proctor_verdict"] = verdict
    return assessments, events, by_id


def _history(cursor, ids, assessment_ids, schedule_ids):
    """Audit entries about the person's records, without the staff who made them."""
    rows = _rows(
        cursor,
        """
        SELECT action, entity_type, entity_id, details, created_at, ip_address
        FROM audit_log
        WHERE (entity_type = 'candidate' AND entity_id = ANY(%s))
           OR (entity_type = 'assessment' AND entity_id = ANY(%s))
           OR (entity_type = 'scheduled_assessment' AND entity_id = ANY(%s))
        ORDER BY id
        """,
        (ids, assessment_ids, schedule_ids),
    )
    consent, history = [], []
    for row in rows:
        details = dict(row.get("details") or {})
        details.pop("user_agent", None)
        if row["action"] in CONSENT_ACTIONS:
            consent.append({
                "action": row["action"],
                "record": f"{row['entity_type']} {row['entity_id']}",
                "notice_version": details.get("notice_version"),
                "rules_version": details.get("rules_version"),
                "purposes": details.get("purposes"),
                "recorded_at": row["created_at"],
                "ip_address": shown_ip_address(row["ip_address"]),
            })
        else:
            history.append({
                "action": row["action"],
                "record": f"{row['entity_type']} {row['entity_id']}",
                "at": row["created_at"],
                "changes": details.get("changes"),
            })
    return consent, history


def export_person(candidate_id, *, actor_id=None, ip_address=None):
    """(file, download name, summary) for the person's export, or None if missing.

    The file is a seekable temporary file holding the ZIP; the caller sends it.
    """
    with db_connection() as conn:
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        email = person_email(cursor, candidate_id)
        if email is None:
            return None
        applications = _applications(cursor, email)
        ids = [app["id"] for app in applications]
        assessments, events, by_id = _assessments(cursor, ids)
        schedules = _rows(
            cursor,
            """
            SELECT id, candidate_id AS application_id, scheduled_time, status,
                   is_technical_role, created_at, started_at
            FROM scheduled_assessments WHERE candidate_id = ANY(%s) ORDER BY id
            """,
            (ids,),
        )
        suggestions = _rows(
            cursor,
            """
            SELECT m.candidate_id AS application_id, j.title AS job_title, m.match_score,
                   m.skill_match_score, m.experience_match_score, m.ai_reasoning,
                   m.status, m.matched_at
            FROM candidate_job_matches m
            JOIN job_descriptions j ON j.id = m.job_id
            WHERE m.candidate_id = ANY(%s) ORDER BY m.id
            """,
            (ids,),
        )
        emails = _rows(
            cursor,
            """
            SELECT email_type AS type, subject, status, sent_at
            FROM email_logs WHERE lower(recipient_email) = %s ORDER BY id
            """,
            (email,),
        )
        consent, history = _history(
            cursor, ids, list(by_id), [schedule["id"] for schedule in schedules],
        )

        archive = tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES)
        files = 0
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            resumes = {}
            application_views = []
            for app in applications:
                name = None
                path = stored_upload_file(app["resume_path"]) if app["resume_path"] else None
                if path is not None:
                    name = resumes.get(path)
                    if name is None:
                        name = f"files/resume-{app['id']}{path.suffix.lower()}"
                        bundle.write(path, name)
                        resumes[path] = name
                        files += 1
                application_views.append(_application_view(app, name))
            for event in events:
                stored = event.pop("screenshot_path")
                path = violation_screenshot_file(stored) if stored else None
                event["screenshot_file"] = None
                if path is not None:
                    event["screenshot_file"] = f"files/screenshot-{event['id']}{path.suffix.lower()}"
                    bundle.write(path, event["screenshot_file"])
                    files += 1
                by_id[event.pop("assessment_id")]["integrity_events"].append(event)
            data = {
                "format": EXPORT_FORMAT,
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "email": email,
                "applications": application_views,
                "role_suggestions": suggestions,
                "scheduled_assessments": schedules,
                "assessments": assessments,
                "emails": emails,
                "consent": consent,
                "history": history,
            }
            bundle.writestr("data.json", json.dumps(data, indent=2, ensure_ascii=False))
            bundle.writestr("README.txt", README)

        summary = {"applications": len(ids), "assessments": len(assessments), "files": files}
        audit_trail.record(
            cursor, "export_candidate_data", entity_type="candidate", entity_id=candidate_id,
            actor_id=actor_id, details=summary, ip_address=ip_address,
        )
        conn.commit()
    archive.seek(0)
    return archive, f"hiresense-candidate-{candidate_id}-export.zip", summary


def erase_person(candidate_id, confirm_email, *, actor_id=None, ip_address=None):
    """Delete everything stored about the person; returns what went, or None if missing.

    Raises ConfirmationMismatch unless ``confirm_email`` is the person's email.
    """
    with db_connection() as conn:
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        email = person_email(cursor, candidate_id, lock=True)
        if email is None:
            return None
        if str(confirm_email or "").strip().lower() != email:
            raise ConfirmationMismatch("Type the candidate's email address to confirm.")
        applications = _applications(cursor, email, lock=True)
        ids = [app["id"] for app in applications]
        cursor.execute(
            """
            SELECT a.id, pv.screenshot_path
            FROM assessments a
            LEFT JOIN proctoring_violations pv
              ON pv.assessment_id = a.id AND pv.screenshot_path IS NOT NULL
            WHERE a.candidate_id = ANY(%s)
            """,
            (ids,),
        )
        rows = cursor.fetchall()
        assessments = {row["id"] for row in rows}
        screenshots = [row["screenshot_path"] for row in rows if row["screenshot_path"]]
        resume_paths = sorted({app["resume_path"] for app in applications if app["resume_path"]})

        # Queued work for these applications would only fail; stop it.
        cursor.execute(
            """
            UPDATE background_tasks
            SET status = 'cancelled', finished_at = CURRENT_TIMESTAMP,
                last_error = 'The candidate''s data was erased.', locked_by = NULL,
                heartbeat_at = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE status = 'queued' AND subject_type = 'candidate' AND subject_id = ANY(%s)
            """,
            (ids,),
        )
        cursor.execute("DELETE FROM candidates WHERE id = ANY(%s)", (ids,))
        cursor.execute("DELETE FROM email_logs WHERE lower(recipient_email) = %s", (email,))
        email_rows = cursor.rowcount
        cursor.execute(
            """
            SELECT path FROM unnest(%s::text[]) AS path
            WHERE NOT EXISTS (SELECT 1 FROM candidates WHERE resume_path = path)
            """,
            (resume_paths,),
        )
        unused_resumes = [row["path"] for row in cursor.fetchall()]
        # A bulk upload's results list who each file turned out to be; keep
        # only the outcome. Finished tasks are deleted after 30 days anyway.
        cursor.execute(
            """
            UPDATE background_tasks
            SET payload = payload || jsonb_build_object('filename', %s::text),
                result = result || jsonb_build_object('filename', %s::text, 'name', NULL, 'email', NULL),
                updated_at = CURRENT_TIMESTAMP
            WHERE kind = 'resume_import' AND result IS NOT NULL
              AND (lower(result->>'email') = %s OR result->>'candidate_id' = ANY(%s::text[]))
            """,
            (ERASED_FILENAME, ERASED_FILENAME, email, [str(i) for i in ids]),
        )
        import_results = cursor.rowcount
        audit_entries = audit_trail.forget_candidate_network_details(
            cursor, candidate_ids=ids, assessment_ids=sorted(assessments)
        )
        summary = {
            "application_ids": ids,
            "statuses": sorted({app["status"] for app in applications}),
            "assessments": len(assessments),
            "resume_files": len(unused_resumes),
            "screenshots": len(screenshots),
            "email_logs": email_rows,
            "import_results": import_results,
            "audit_entries_anonymized": audit_entries,
        }
        # The tombstone: who erased which records and when, without the person.
        audit_trail.record(
            cursor, "erase_candidate", entity_type="candidate", entity_id=candidate_id,
            actor_id=actor_id, details=summary, ip_address=ip_address,
        )
        conn.commit()
    for path in [*unused_resumes, *screenshots]:
        remove_stored_upload(path)
    return summary
