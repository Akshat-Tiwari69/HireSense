"""
Candidate database helpers.

Each candidates row is one application: a person, identified by email, applying
to one job (applied_job_id). A person may apply to several jobs, once each.
"""

import json
from collections import defaultdict

import psycopg2

from assessment_db import START_WINDOW_MINUTES
from assessment_settings import stored_settings
from db_config import db_connection
from listing import ListSpec, page_ids, positive_id
from user_db import DatabaseError


class DuplicateApplicationError(DatabaseError):
    """The person already has an application for this job."""


def _parse_json_list(raw):
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _serialize_lines(value):
    if not value:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "\n".join(str(item).strip() for item in value if str(item).strip()) or None
    return str(value)


def _normalize_candidate_email(email):
    if not isinstance(email, str) or not email.strip():
        raise ValueError("Candidate email must be a non-empty string")
    return email.strip().lower()


def shortlist_for_score(score):
    """Bucket a 0-100 match score; thresholds mirror the dashboard's score colors.

    A low score never rejects anyone: it asks a person to look (#96).
    """
    if score >= 70:
        return 'High Match'
    return 'Potential' if score >= 40 else 'Needs Review'


def _candidate_values(name, email, phone, resume_path, parsed_data, pros, cons, status):
    skills = parsed_data.get('skills', [])
    match_score = parsed_data.get('match_score', 0)
    return (
        name,
        _normalize_candidate_email(email),
        phone,
        resume_path,
        json.dumps(skills),
        parsed_data.get('experience', 0),
        parsed_data.get('education', ''),
        match_score,
        parsed_data.get('shortlist_status', shortlist_for_score(match_score or 0)),
        _serialize_lines(pros),
        _serialize_lines(cons),
        status,
        _json_or_null(parsed_data.get('screening_breakdown')),
    )


def _json_or_null(value):
    return None if value is None else json.dumps(value)


def get_application_for_job(email, job_id):
    """The person's existing application for this job (None: for any role), or None."""
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, name, email, status, created_at
                FROM candidates
                WHERE LOWER(email) = LOWER(%s) AND applied_job_id IS NOT DISTINCT FROM %s
            """, (email, job_id))
            row = cursor.fetchone()

        if row:
            return {
                'id': row[0],
                'name': row[1],
                'email': row[2],
                'status': row[3],
                'created_at': row[4]
            }
        return None

    except Exception as e:
        raise DatabaseError(f"Error checking for an existing application: {str(e)}") from e


def insert_candidate_application(
    name, email, phone, resume_path, parsed_data, job_id,
    ai_reasoning='', pros=None, cons=None, status='applied'
):
    """Store an application for one job, and its match, in one transaction.

    Raises DuplicateApplicationError when this email already applied for the job.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            values = _candidate_values(
                name, email, phone, resume_path, parsed_data, pros, cons, status
            )
            cursor.execute("""
                INSERT INTO candidates
                (name, email, phone, resume_path, parsed_skills, years_experience,
                 education, match_score, shortlist_status, pros, cons, status,
                 screening_breakdown, applied_job_id, best_match_job_id, sector_id)
                SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                       j.id, j.id, j.sector_id
                FROM job_descriptions j
                WHERE j.id = %s
                RETURNING id
            """, (*values, job_id))
            inserted = cursor.fetchone()
            if not inserted:
                raise DatabaseError("Selected job does not exist")
            candidate_id = inserted[0]
            match_score = parsed_data.get('match_score', 0)
            cursor.execute("""
                INSERT INTO candidate_job_matches
                    (candidate_id, job_id, match_score, ai_reasoning)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (candidate_id, job_id) DO UPDATE
                SET match_score = EXCLUDED.match_score,
                    ai_reasoning = EXCLUDED.ai_reasoning,
                    matched_at = CURRENT_TIMESTAMP
            """, (candidate_id, job_id, match_score, ai_reasoning))
            conn.commit()
            return candidate_id
    except psycopg2.errors.UniqueViolation as e:
        raise DuplicateApplicationError(
            "This email already has an application for this job"
        ) from e
    except DatabaseError:
        raise
    except psycopg2.IntegrityError as e:
        raise DatabaseError(f"Integrity error: {str(e)}") from e
    except Exception as e:
        raise DatabaseError(f"Error inserting candidate application: {str(e)}") from e


def insert_pending_application(name, email, phone, resume_path, job_id, *, on_created=None):
    """Store an application whose resume has not been analysed yet.

    Its scores stay empty until the resume_analysis background task records
    them (record_application_analysis). ``on_created(cursor, candidate_id)``
    runs inside the same transaction, so the task is queued exactly when the
    application is stored.

    ``job_id`` None leaves the role to the hiring team.

    Raises DuplicateApplicationError when this email already applied for the job.
    """
    email = _normalize_candidate_email(email)
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            if job_id is None:
                # The unique index allows any number of applications without a job,
                # so the person's own lock keeps a double click from storing two.
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('open_application'), hashtext(%s))", (email,)
                )
                cursor.execute("""
                    INSERT INTO candidates (name, email, phone, resume_path, status)
                    SELECT %s, %s, %s, %s, 'applied'
                    WHERE NOT EXISTS (
                        SELECT 1 FROM candidates
                        WHERE LOWER(email) = %s AND applied_job_id IS NULL
                    )
                    RETURNING id
                """, (name, email, phone, resume_path, email))
            else:
                cursor.execute("""
                    INSERT INTO candidates
                    (name, email, phone, resume_path, status,
                     applied_job_id, best_match_job_id, sector_id)
                    SELECT %s, %s, %s, %s, 'applied', j.id, j.id, j.sector_id
                    FROM job_descriptions j
                    WHERE j.id = %s
                    RETURNING id
                """, (name, email, phone, resume_path, job_id))
            inserted = cursor.fetchone()
            if not inserted and job_id is None:
                raise DuplicateApplicationError("This email already has an application for any role")
            if not inserted:
                raise DatabaseError("Selected job does not exist")
            candidate_id = inserted[0]
            if on_created is not None:
                on_created(cursor, candidate_id)
            conn.commit()
            return candidate_id
    except psycopg2.errors.UniqueViolation as e:
        raise DuplicateApplicationError(
            "This email already has an application for this job"
        ) from e
    except DatabaseError:
        raise
    except psycopg2.IntegrityError as e:
        raise DatabaseError(f"Integrity error: {str(e)}") from e
    except Exception as e:
        raise DatabaseError(f"Error inserting candidate application: {str(e)}") from e


def record_application_analysis(
    candidate_id, parsed_data, ai_reasoning='', pros=None, cons=None,
    *, fill_name=False,
):
    """Save a finished resume analysis on its application and the application's match.

    The application's status, email and any phone number already given stay as
    they are; ``fill_name`` replaces a name made up from the email address.
    Returns False when the application no longer exists.
    """
    match_score = parsed_data.get('match_score', 0) or 0
    found_name = str(parsed_data.get('name') or '').strip()[:200]
    found_phone = str(parsed_data.get('phone') or '').strip()[:32]
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE candidates
                SET parsed_skills = %s,
                    years_experience = %s,
                    education = %s,
                    match_score = %s,
                    shortlist_status = %s,
                    pros = %s,
                    cons = %s,
                    screening_breakdown = %s,
                    name = CASE WHEN %s AND %s <> '' THEN %s ELSE name END,
                    phone = CASE WHEN phone = '' THEN %s ELSE phone END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING applied_job_id
            """, (
                json.dumps(parsed_data.get('skills', [])),
                parsed_data.get('experience', 0),
                parsed_data.get('education', ''),
                match_score,
                shortlist_for_score(match_score),
                _serialize_lines(pros),
                _serialize_lines(cons),
                _json_or_null(parsed_data.get('screening_breakdown')),
                bool(fill_name), found_name, found_name,
                found_phone,
                candidate_id,
            ))
            row = cursor.fetchone()
            if not row:
                return False
            if row[0] is not None:
                cursor.execute("""
                    INSERT INTO candidate_job_matches
                        (candidate_id, job_id, match_score, ai_reasoning)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (candidate_id, job_id) DO UPDATE
                    SET match_score = EXCLUDED.match_score,
                        ai_reasoning = EXCLUDED.ai_reasoning,
                        matched_at = CURRENT_TIMESTAMP
                """, (candidate_id, row[0], match_score, ai_reasoning))
            conn.commit()
            return True
    except Exception as e:
        raise DatabaseError(f"Error saving the resume analysis: {str(e)}") from e


def find_application_by_resume(resume_path):
    """The application stored with this resume file, or None."""
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, name, email, match_score, status
                FROM candidates WHERE resume_path = %s
                ORDER BY id LIMIT 1
            """, (resume_path,))
            row = cursor.fetchone()
        if not row:
            return None
        return {
            'id': row[0], 'name': row[1], 'email': row[2],
            'match_score': row[3], 'status': row[4],
        }
    except Exception as e:
        raise DatabaseError(f"Error finding the application for a resume: {str(e)}") from e


# The newest resume analysis task of each application: shows "analysing" while
# it is queued or running and its error when it failed. Applications stored
# before analysis moved to background tasks have none.
ANALYSIS_JOIN = """
    LEFT JOIN LATERAL (
        SELECT task.status AS analysis_task_status,
               task.last_error AS analysis_task_error
        FROM background_tasks task
        WHERE task.subject_type = 'candidate'
          AND task.subject_id = c.id
          AND task.kind = 'resume_analysis'
        ORDER BY task.id DESC
        LIMIT 1
    ) analysis ON TRUE
"""


def analysis_state(task_status, task_error):
    """(analysis_status, analysis_error) for an application's newest analysis task."""
    if task_status in ('queued', 'running'):
        return 'pending', None
    if task_status == 'failed':
        return 'failed', task_error
    return 'done', None


def get_application_job_title(candidate_id):
    """The title of the job an application is for, or None (for candidate emails)."""
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT jd.title
                FROM candidates c
                JOIN job_descriptions jd ON jd.id = c.applied_job_id
                WHERE c.id = %s
            """, (candidate_id,))
            row = cursor.fetchone()
        return row[0] if row else None
    except Exception as e:
        raise DatabaseError(f"Error reading the application's job: {str(e)}") from e


# Whether a role's blind review still hides who applied (#96): until an assessment
# is scheduled or the application is decided. Needs c and applied_job.
PERSON_HIDDEN = """(
        COALESCE(applied_job.blind_review, FALSE)
        AND c.status IN ('applied', 'pending', 'absence_of_details')
        AND NOT EXISTS (
            SELECT 1 FROM scheduled_assessments shown WHERE shown.candidate_id = c.id
        )
    )"""


def hide_person(application):
    """Take out who the application is from."""
    # A stored file name can hold the person's name too.
    application.update(
        name=f"Candidate #{application['id']}", email=None, phone=None, resume_path=None,
    )
    return application


def _attach_other_applications(cursor, applications, sector_id=None):
    """Give each application the person's other applications (same email).

    Sector-scoped reviewers see only the other applications in their sector.
    Applications under blind review are left out: naming them here would tell
    who they are from.
    """
    emails = sorted({
        application['email'].lower()
        for application in applications
        if application.get('email')
    })
    others_by_email = defaultdict(list)
    if emails:
        sector_clause = " AND c.sector_id = %s" if sector_id is not None else ""
        params = (emails, sector_id) if sector_id is not None else (emails,)
        cursor.execute(
            f"""
            SELECT c.id, LOWER(c.email), c.applied_job_id, applied_job.title,
                   c.status, c.created_at
            FROM candidates c
            LEFT JOIN job_descriptions applied_job ON applied_job.id = c.applied_job_id
            WHERE LOWER(c.email) = ANY(%s){sector_clause}
              AND NOT {PERSON_HIDDEN}
            ORDER BY c.created_at DESC, c.id DESC
            """,
            params,
        )
        for row in cursor.fetchall():
            others_by_email[row[1]].append({
                'id': row[0],
                'job_id': row[2],
                'job_title': row[3],
                'status': row[4],
                'applied_at': row[5],
            })
    for application in applications:
        application['other_applications'] = [
            other
            for other in others_by_email.get((application.get('email') or '').lower(), [])
            if other['id'] != application['id']
        ]
    return applications


def attach_other_applications(applications, sector_id=None):
    """Public form of _attach_other_applications with its own connection."""
    try:
        with db_connection() as conn:
            return _attach_other_applications(conn.cursor(), applications, sector_id)
    except Exception as e:
        raise DatabaseError(f"Error retrieving other applications: {str(e)}") from e


def get_candidate_by_id(candidate_id):
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT c.id, c.name, c.email, c.phone, c.resume_path, c.parsed_skills,
                       c.years_experience, c.education, c.match_score,
                       c.shortlist_status, c.created_at, c.updated_at,
                       c.pros, c.cons, c.status, c.best_match_job_id, c.sector_id,
                       c.applied_job_id, applied_job.title,
                       analysis.analysis_task_status, analysis.analysis_task_error,
                       c.screening_breakdown, {PERSON_HIDDEN}
                FROM candidates c
                LEFT JOIN job_descriptions applied_job
                  ON applied_job.id = c.applied_job_id
                {ANALYSIS_JOIN}
                WHERE c.id = %s
            """.format(ANALYSIS_JOIN=ANALYSIS_JOIN, PERSON_HIDDEN=PERSON_HIDDEN), (candidate_id,))
            row = cursor.fetchone()

        if not row:
            return None

        raw_skills = row[5]
        analysis_status, analysis_error = analysis_state(row[19], row[20])

        return {
            'id': row[0],
            'name': row[1],
            'email': row[2],
            'phone': row[3],
            'resume_path': row[4],
            'skills': _parse_json_list(raw_skills),
            'parsed_skills': raw_skills,
            'years_experience': row[6],
            'education': row[7],
            'match_score': row[8],
            'shortlist_status': row[9],
            'created_at': row[10],
            'updated_at': row[11],
            'pros': _serialize_lines(row[12]),
            'cons': _serialize_lines(row[13]),
            'status': row[14],
            'best_match_job_id': row[15],
            'sector_id': row[16],
            'applied_job_id': row[17],
            'applied_job_title': row[18],
            'analysis_status': analysis_status,
            'analysis_error': analysis_error,
            'screening_breakdown': row[21],
            # The role's blind review: routes for reviewers must not show the person.
            'person_hidden': bool(row[22]),
        }

    except Exception as e:
        raise DatabaseError(f"Error retrieving candidate: {str(e)}") from e


# The status the dashboard shows: the assessment's progress, until the application
# has its outcome. frontend/src/lib/assessment.js resolves it the same way.
_PIPELINE_STATUS = """
    CASE
        WHEN LOWER(c.status) IN ('hired', 'rejected') THEN LOWER(c.status)
        WHEN assignment.assessment_status IN ('scheduled', 'expired', 'in_progress', 'completed')
            THEN assignment.assessment_status
        ELSE COALESCE(LOWER(c.status), 'pending')
    END
"""

# The caller's own latest assessment of the candidate. Takes START_WINDOW_MINUTES
# and the interviewer's id.
_OWN_ASSIGNMENT_JOIN = """
    LEFT JOIN LATERAL (
        SELECT a.id AS assessment_id, sa.scheduled_time,
               CASE
                   -- A no-show: never started and the start window passed.
                   WHEN sa.status = 'scheduled'
                        AND a.id IS NULL
                        AND sa.scheduled_time
                            < CURRENT_TIMESTAMP - make_interval(mins => %s)
                   THEN 'expired'
                   ELSE sa.status
               END AS assessment_status
        FROM scheduled_assessments sa
        LEFT JOIN assessments a
          ON a.scheduled_assessment_id = sa.id
        WHERE sa.candidate_id = c.id
          AND sa.interviewer_id = %s
        ORDER BY sa.created_at DESC, a.created_at DESC NULLS LAST
        LIMIT 1
    ) assignment ON TRUE
"""

INTERVIEWER_CANDIDATES = ListSpec(
    key='c.id',
    source=f"""(
        SELECT c.id,
               -- Searching or sorting by name must not tell who is hidden either.
               CASE WHEN {PERSON_HIDDEN} THEN 'Candidate #' || c.id ELSE c.name END AS name,
               CASE WHEN {PERSON_HIDDEN} THEN NULL ELSE c.email END AS email,
               c.match_score, c.created_at, c.sector_id,
               c.applied_job_id, applied_job.title AS job_title,
               {_PIPELINE_STATUS} AS pipeline_status
        FROM candidates c
        LEFT JOIN job_descriptions applied_job ON applied_job.id = c.applied_job_id
        {_OWN_ASSIGNMENT_JOIN}
        WHERE EXISTS (
                SELECT 1
                FROM scheduled_assessments own_assignment
                WHERE own_assignment.candidate_id = c.id
                  AND own_assignment.interviewer_id = %s
            )
            OR (
                c.status IN ('applied', 'pending', 'absence_of_details')
                AND NOT EXISTS (
                    SELECT 1
                    FROM scheduled_assessments any_assignment
                    WHERE any_assignment.candidate_id = c.id
                )
            )
    ) c""",
    search=('c.name', 'c.email', 'c.job_title'),
    sorts={'date': 'c.created_at', 'name': 'LOWER(c.name)', 'match_score': 'c.match_score'},
    default_sort='date',
    filters={
        'status': {
            status: f"c.pipeline_status = '{status}'"
            for status in (
                'applied', 'pending', 'absence_of_details', 'scheduled', 'expired',
                'in_progress', 'completed', 'under_review', 'rejected', 'hired',
            )
        },
        # The bands the dashboard colours scores by; no score counts as 0.
        'score': {
            'high': 'COALESCE(c.match_score, 0) >= 85',
            'medium': 'COALESCE(c.match_score, 0) BETWEEN 70 AND 84',
            'low': 'COALESCE(c.match_score, 0) < 70',
        },
        'job_id': (positive_id, 'c.applied_job_id = %s'),
    },
)


def list_interviewer_candidates(interviewer_id, query, sector_id=None):
    """(one page of candidates, how many match, counts over everyone the caller sees)."""
    source_params = (START_WINDOW_MINUTES, interviewer_id, interviewer_id)
    scope = ('c.sector_id = %s',) if sector_id is not None else ()
    scope_params = (sector_id,) if sector_id is not None else ()
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"""
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE c.match_score >= 85),
                       COUNT(*) FILTER (WHERE c.pipeline_status = 'scheduled'),
                       COUNT(*) FILTER (WHERE c.pipeline_status = 'completed'),
                       COUNT(*) FILTER (WHERE c.pipeline_status = 'hired')
                FROM {INTERVIEWER_CANDIDATES.source}
                {'WHERE ' + scope[0] if scope else ''}
                """,
                (*source_params, *scope_params),
            )
            summary = dict(zip(
                ('total', 'high_match', 'scheduled', 'completed', 'hired'), cursor.fetchone()
            ))
            ids, total = page_ids(
                cursor, INTERVIEWER_CANDIDATES, query,
                scope=scope, scope_params=scope_params, source_params=source_params,
            )
            cursor.execute(
                f"""
                SELECT c.id, c.name, c.email, c.phone, c.resume_path,
                       c.parsed_skills, c.years_experience, c.education,
                       c.match_score, c.shortlist_status, c.pros, c.cons,
                       c.status, c.created_at, c.updated_at,
                       assignment.assessment_id, assignment.scheduled_time,
                       assignment.assessment_status,
                       c.applied_job_id, applied_job.title,
                       analysis.analysis_task_status, analysis.analysis_task_error,
                       applied_job.assessment_settings, c.screening_breakdown,
                       {PERSON_HIDDEN}, invitation.status, invitation.error_message
                FROM candidates c
                LEFT JOIN job_descriptions applied_job
                  ON applied_job.id = c.applied_job_id
                {ANALYSIS_JOIN}
                {_OWN_ASSIGNMENT_JOIN}
                LEFT JOIN LATERAL (
                    SELECT log.status, log.error_message
                    FROM email_logs log
                    WHERE log.recipient_email = c.email
                      AND log.email_type = 'assessment_invitation'
                    ORDER BY log.id DESC
                    LIMIT 1
                ) invitation ON assignment.assessment_status = 'scheduled'
                WHERE c.id = ANY(%s::int[])
                ORDER BY array_position(%s::int[], c.id)
                """,
                (START_WINDOW_MINUTES, interviewer_id, ids, ids),
            )
            candidates = [_interviewer_candidate(row) for row in cursor.fetchall()]
            return _attach_other_applications(cursor, candidates, sector_id), total, summary

    except Exception as e:
        raise DatabaseError(f"Error retrieving candidates: {str(e)}") from e


def _parse_pros_cons(raw):
    """Handle pros/cons as plain newline-text (new) or legacy JSON-encoded string."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, str):
            return [p.strip() for p in parsed.split('\n') if p.strip()]
        if isinstance(parsed, list):
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass
    return [p.strip() for p in raw.split('\n') if p.strip()]


def _interviewer_candidate(row):
    analysis_status, analysis_error = analysis_state(row[20], row[21])
    candidate = {
        'id': row[0],
        'name': row[1],
        'email': row[2],
        'phone': row[3],
        'resume_path': row[4],
        'skills': _parse_json_list(row[5]),
        'years_experience': row[6],
        'education': row[7],
        'match_score': row[8],
        # Saved by the release before migration 0011's.
        'shortlist_status': 'Needs Review' if row[9] == 'Reject' else row[9],
        'pros': _parse_pros_cons(row[10]),
        'cons': _parse_pros_cons(row[11]),
        'status': row[12],
        'created_at': row[13],
        'updated_at': row[14],
        'assessment_id': row[15],
        'assessment_date': row[16],
        'assessment_status': row[17],
        'applied_job_id': row[18],
        'applied_job_title': row[19],
        # The schedule dialog shows what the job's assessment holds.
        'assessment_settings': stored_settings(row[22]),
        'analysis_status': analysis_status,
        'analysis_error': analysis_error,
        'screening_breakdown': row[23],
        'person_hidden': bool(row[24]),
        # Why the invitation to a coming assessment did not arrive, if it did not.
        'invitation_problem': (
            (row[26] or 'The invitation was not delivered')
            if row[25] in ('failed', 'bounced') else None
        ),
    }
    return hide_person(candidate) if candidate['person_hidden'] else candidate
