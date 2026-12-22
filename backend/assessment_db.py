"""
Assessment database helpers — assessments, responses, scoring, scheduling, and token access.
"""

import hashlib
import json
import secrets

import psycopg2

import assessment_settings
import audit_trail
from db_config import db_connection
from mcq_answers import with_canonical_mcq_keys
from user_db import DatabaseError
from public_errors import InputError, PublicError


ACTIVE_ASSESSMENT_STATUSES = ('started', 'in_progress')
SCHEDULING_BLOCKED_CANDIDATE_STATUSES = {
    'assessment_completed',
    'assessment_scheduled',
    'completed',
    'hired',
    'in_progress',
    'rejected',
    'scheduled',
    'under_review',
}
# Applicant states an interviewer may reject when no assessment is scheduled.
REJECTABLE_APPLICANT_STATUSES = {'applied', 'pending', 'absence_of_details'}
# Candidates may start from 30 minutes before to 30 minutes after the scheduled
# time. A schedule still unstarted after that is a no-show (reported as expired).
START_WINDOW_MINUTES = 30
# Evaluation runs at most this many of a coding problem's test cases, so a
# coding score never counts more than this many either.
MAX_SCORED_TEST_CASES = 10
# The candidate accepts this version of the assessment rules before starting.
# The rules are worded in frontend/src/components/assessment/AssessmentLobby.jsx:
# change this version whenever that wording changes, so each recorded acceptance
# names the text the candidate saw.
ASSESSMENT_RULES_VERSION = '2026-12-19'
RULES_ACCEPTANCE_ACTION = 'accept_assessment_rules'
# The time limit of an assessments row, from the settings it was started with.
_TIME_LIMIT = assessment_settings.duration_seconds_sql('assessment_settings')
_A_TIME_LIMIT = assessment_settings.duration_seconds_sql('a.assessment_settings')


class AssessmentStateError(PublicError, DatabaseError):
    """Raised when an assessment operation is invalid for its current state."""


class AssessmentRulesNotAccepted(AssessmentStateError):
    """Raised when an assessment would start without the candidate accepting its rules."""


def hash_assessment_token(token):
    """Return the irreversible lookup value stored for a candidate capability."""
    if not isinstance(token, str) or not token:
        raise ValueError("assessment access token is required")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalise_score(value, field_name):
    """Return a finite score in the inclusive 0-100 range."""
    try:
        score = float(value)
    except (TypeError, ValueError) as exc:
        raise InputError(f"{field_name} must be a number") from exc
    if not 0 <= score <= 100:
        raise InputError(f"{field_name} must be between 0 and 100")
    return score


def _lock_active_assessment(cursor, assessment_id, grace_seconds=0):
    """Serialize response writes and reject inactive or expired assessments.

    ``grace_seconds`` extends the time limit by how long the request has been
    running, so an answer that arrived in time is not rejected because it took
    a while to score.
    """
    cursor.execute(
        f"""
        SELECT status,
               GREATEST(
                   COALESCE(time_elapsed_seconds, 0),
                   CASE
                       WHEN started_at IS NULL THEN 0
                       ELSE EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - started_at))::INTEGER
                   END
               ) >= {_TIME_LIMIT} + %s AS deadline_reached
        FROM assessments
        WHERE id = %s
        FOR UPDATE
        """,
        (max(int(grace_seconds), 0), assessment_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AssessmentStateError(f"Assessment {assessment_id} does not exist")
    if row[0] not in ACTIVE_ASSESSMENT_STATUSES:
        raise AssessmentStateError(f"Assessment {assessment_id} is not active")
    if row[1]:
        raise AssessmentStateError(
            f"Assessment {assessment_id} has reached its time limit"
        )


def _fetch_one(query, params=()):
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        return cursor.fetchone()


def _fetch_all(query, params=()):
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        return cursor.fetchall()


# ============================================================================
#                            ASSESSMENT CORE
# ============================================================================

def record_final_decision(assessment_id, decision, rationale=None, actor_id=None):
    """Atomically persist a human decision and the matching candidate status.

    The assessment and candidate rows are locked together so a retry or a failure
    cannot leave a completed assessment saying "Hire" while the candidate still
    has a non-final status (or the inverse). A change is written to the audit
    trail as ``final_decision`` by ``actor_id``; a retry that changes nothing
    writes nothing.
    """
    decision_label = "Hire" if decision == "hire" else "No-Hire"
    candidate_status = "hired" if decision == "hire" else "rejected"

    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT a.candidate_id, a.technical_score, a.psychometric_score,
                       a.final_rationale, a.status, a.final_decision,
                       c.name, c.email, c.status, a.assessment_settings
                FROM assessments a
                JOIN candidates c ON c.id = a.candidate_id
                WHERE a.id = %s
                FOR UPDATE OF a, c
                """,
                (assessment_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            if row[4] != "completed":
                raise AssessmentStateError(
                    "The assessment must be completed before a final decision"
                )
            if row[5] in {"Hire", "No-Hire"} and row[5] != decision_label:
                raise AssessmentStateError(
                    "A final decision has already been recorded for this assessment"
                )

            technical_score = _normalise_score(row[1] or 0, "technical_score")
            psychometric_score = _normalise_score(
                row[2] or 0, "psychometric_score"
            )
            settings = assessment_settings.stored_settings(row[9])
            overall_score = assessment_settings.overall_score(
                settings,
                technical_score,
                psychometric_score,
            )
            final_rationale = (
                rationale
                or row[3]
                or "Decision made after assessment review"
            )
            should_notify = (
                row[5] != decision_label or row[8] != candidate_status
            )

            cursor.execute(
                """
                UPDATE assessments
                SET overall_score = CAST(%s AS NUMERIC),
                    final_decision = %s,
                    final_rationale = %s
                WHERE id = %s AND status = 'completed'
                """,
                (overall_score, decision_label, final_rationale, assessment_id),
            )
            if cursor.rowcount != 1:
                raise AssessmentStateError(
                    f"Assessment {assessment_id} cannot accept a final decision"
                )

            cursor.execute(
                """
                UPDATE candidates
                SET status = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (candidate_status, row[0]),
            )
            if cursor.rowcount != 1:
                raise AssessmentStateError(
                    f"Candidate {row[0]} could not be updated"
                )

            decision_changes = audit_trail.changes(
                {
                    "final_decision": row[5],
                    "final_rationale": row[3],
                    "candidate_status": row[8],
                },
                {
                    "final_decision": decision_label,
                    "final_rationale": final_rationale,
                    "candidate_status": candidate_status,
                },
                hidden=("final_rationale",),
            )
            if decision_changes:
                audit_trail.record(
                    cursor, "final_decision",
                    entity_type="assessment", entity_id=assessment_id,
                    actor_id=actor_id,
                    details={"candidate_id": row[0], "decision": decision_label},
                    changes=decision_changes,
                )
            conn.commit()
            return {
                "assessment_id": assessment_id,
                "candidate_id": row[0],
                "candidate_name": row[6],
                "candidate_email": row[7],
                "final_decision": decision_label,
                "status": candidate_status,
                "technical_score": technical_score,
                # None when the assessment had no work style scenarios.
                "psychometric_score": (
                    psychometric_score if settings["scenario_count"] else None
                ),
                "overall_score": overall_score,
                "final_rationale": final_rationale,
                "should_notify": should_notify,
            }
    except Exception as e:
        if isinstance(e, (AssessmentStateError, ValueError)):
            raise
        raise DatabaseError(f"Error recording final decision: {str(e)}") from e


def get_assessment_by_id(assessment_id):
    try:
        row = _fetch_one("""
            SELECT id, candidate_id, job_id, technical_score, psychometric_score,
                   overall_score, automated_recommendation, automated_rationale,
                   final_decision, final_rationale, proctoring_violations, status,
                   started_at, completed_at, scheduled_assessment_id,
                   recommended_next_step, assessment_settings
            FROM assessments WHERE id = %s
        """, (assessment_id,))

        if not row:
            return None

        return {
            'id': row[0],
            'candidate_id': row[1],
            'job_id': row[2],
            'technical_score': row[3],
            'psychometric_score': row[4],
            'overall_score': row[5],
            'automated_recommendation': row[6],
            'automated_rationale': row[7],
            'final_decision': row[8],
            'final_rationale': row[9],
            'proctoring_violations': row[10],
            'status': row[11],
            'started_at': row[12],
            'completed_at': row[13],
            'scheduled_assessment_id': row[14],
            'recommended_next_step': row[15],
            'duration_seconds': assessment_settings.duration_seconds(
                assessment_settings.stored_settings(row[16])
            ),
        }

    except Exception as e:
        raise DatabaseError(f"Error retrieving assessment: {str(e)}") from e


_COMPLETED_RESULT_FIELDS = (
    'id',
    'candidate_id',
    'job_id',
    'technical_score',
    'psychometric_score',
    'overall_score',
    'automated_recommendation',
    'automated_rationale',
    'final_decision',
    'final_rationale',
    'proctoring_violations',
    'status',
    'started_at',
    'completed_at',
    'scheduled_assessment_id',
    'recommended_next_step',
    'assessment_settings',
    'rules_accepted_at',
    'rules_version',
)


def get_latest_completed_assessment_by_candidate_id(candidate_id):
    try:
        row = _fetch_one(f"""
            SELECT a.id, a.candidate_id, a.job_id, a.technical_score, a.psychometric_score,
                   a.overall_score, a.automated_recommendation,
                   a.automated_rationale, a.final_decision, a.final_rationale,
                   a.proctoring_violations, a.status,
                   a.started_at, a.completed_at,
                   a.scheduled_assessment_id, a.recommended_next_step,
                   a.assessment_settings,
                   {RULES_ACCEPTANCE_COLUMNS},
                   {SECTION_COUNT_COLUMNS}
            FROM assessments a
            LEFT JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
            {SECTION_COUNT_JOINS}
            {RULES_ACCEPTANCE_JOIN}
            WHERE a.candidate_id = %s
              AND a.status = 'completed'
            ORDER BY a.completed_at DESC NULLS LAST, a.created_at DESC
            LIMIT 1
        """, (candidate_id,))

        if not row:
            return None

        split = len(_COMPLETED_RESULT_FIELDS)
        result = dict(zip(_COMPLETED_RESULT_FIELDS, row[:split]))
        counts = dict(zip(SECTION_COUNT_FIELDS, row[split:]))
        for name in ('technical_score', 'psychometric_score', 'overall_score'):
            if result[name] is None:
                result[name] = 0
        result['is_technical_role'] = bool(counts['is_technical_role'])
        result['assessment_settings'] = assessment_settings.stored_settings(
            result['assessment_settings']
        )
        result.update(section_scores_for_display(counts))
        result['rules_acceptance'] = rules_acceptance(
            result.pop('rules_accepted_at'), result.pop('rules_version')
        )
        return result

    except Exception as e:
        raise DatabaseError(
            f"Error retrieving completed assessment for candidate {candidate_id}: {str(e)}"
        ) from e


# ============================================================================
#                           RESPONSE TRACKING — MCQ
# ============================================================================

def save_mcq_response(assessment_id, question_id, selected_answer, is_correct, time_spent):
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            _lock_active_assessment(cursor, assessment_id)
            cursor.execute(
                """
                INSERT INTO mcq_responses (
                    assessment_id, question_id, selected_answer, is_correct, time_spent
                )
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (assessment_id, question_id) DO UPDATE
                SET selected_answer = EXCLUDED.selected_answer,
                    is_correct = EXCLUDED.is_correct,
                    time_spent = EXCLUDED.time_spent
                """,
                (assessment_id, question_id, selected_answer, is_correct, time_spent),
            )
            conn.commit()

    except Exception as e:
        if isinstance(e, AssessmentStateError):
            raise
        raise DatabaseError(f"Error saving MCQ response: {str(e)}") from e


def get_saved_mcq_answers(assessment_id):
    try:
        rows = _fetch_all(
            """
            SELECT DISTINCT ON (question_id) question_id, selected_answer
            FROM mcq_responses
            WHERE assessment_id = %s
            ORDER BY question_id, id DESC
            """,
            (assessment_id,)
        )

        return {row[0]: row[1] for row in rows}

    except Exception as e:
        raise DatabaseError(f"Error getting saved MCQ answers: {str(e)}") from e


# ============================================================================
#                       RESPONSE TRACKING — PSYCHOMETRIC
# ============================================================================

def save_psychometric_response(assessment_id, question_id, trait, score, scenario_response=None):
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            _lock_active_assessment(cursor, assessment_id)
            cursor.execute(
                """
                INSERT INTO psychometric_responses (
                    assessment_id, question_id, trait, score, scenario_response
                )
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (assessment_id, question_id) DO UPDATE
                SET trait = EXCLUDED.trait,
                    score = EXCLUDED.score,
                    scenario_response = EXCLUDED.scenario_response
                """,
                (assessment_id, question_id, trait, score, scenario_response),
            )
            conn.commit()

    except Exception as e:
        if isinstance(e, AssessmentStateError):
            raise
        raise DatabaseError(f"Error saving psychometric response: {str(e)}") from e


def get_saved_psychometric_answers(assessment_id):
    try:
        rows = _fetch_all(
            """
            SELECT DISTINCT ON (question_id) question_id, score, scenario_response
            FROM psychometric_responses
            WHERE assessment_id = %s
            ORDER BY question_id, id DESC
            """,
            (assessment_id,)
        )

        result = {}
        for row in rows:
            q_id = row[0]
            scenario_response = row[2]
            if scenario_response is not None and scenario_response.isdigit():
                result[q_id] = int(scenario_response)
            else:
                result[q_id] = max(0, int(row[1]) - 1) if row[1] else 0
        return result

    except Exception as e:
        raise DatabaseError(f"Error getting saved psychometric answers: {str(e)}") from e


# ============================================================================
#                        RESPONSE TRACKING — CODING
# ============================================================================

def _code_digest(code):
    return hashlib.sha256(code.encode('utf-8')).hexdigest()


def coding_results_document(code, case_results):
    """What coding_submissions.test_results stores: each case's result, tied to the code."""
    return {'code_sha256': _code_digest(code), 'cases': list(case_results)}


def trusted_test_results(document, code, tests_passed, total_tests):
    """Return the stored per-case results, or None when they do not describe this row.

    A row saved before results were kept has none. One whose code or score
    changed without its results (an older release saving over it) would
    describe another solution, so it is not trusted either.
    """
    if not isinstance(document, dict) or not isinstance(code, str):
        return None
    cases = document.get('cases')
    if document.get('code_sha256') != _code_digest(code):
        return None
    if not isinstance(cases, list) or len(cases) != total_tests:
        return None
    if not all(isinstance(case, dict) for case in cases):
        return None
    if sum(1 for case in cases if case.get('passed') is True) != tests_passed:
        return None
    return cases


def save_coding_submission(
    assessment_id, problem_id, language, code, test_cases_passed, total_test_cases,
    test_results=None, scoring_seconds=0,
):
    """Save a scored solution; ``scoring_seconds`` is how long scoring took.

    ``test_results`` lists each scored case's result, in order, for reviewers.
    """
    results_json = (
        None if test_results is None
        else json.dumps(coding_results_document(code, test_results))
    )
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            _lock_active_assessment(cursor, assessment_id, grace_seconds=scoring_seconds)
            cursor.execute(
                """
                INSERT INTO coding_submissions (
                    assessment_id, problem_id, language, code,
                    test_cases_passed, total_test_cases, test_results
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (assessment_id, problem_id) DO UPDATE
                SET language = EXCLUDED.language,
                    code = EXCLUDED.code,
                    test_cases_passed = EXCLUDED.test_cases_passed,
                    total_test_cases = EXCLUDED.total_test_cases,
                    test_results = EXCLUDED.test_results,
                    submitted_at = CURRENT_TIMESTAMP
                """,
                (
                    assessment_id,
                    problem_id,
                    language,
                    code,
                    test_cases_passed,
                    total_test_cases,
                    results_json,
                ),
            )
            conn.commit()

    except Exception as e:
        if isinstance(e, AssessmentStateError):
            raise
        raise DatabaseError(f"Error saving coding submission: {str(e)}") from e


def get_saved_coding_submission(assessment_id):
    try:
        row = _fetch_one(
            """
            SELECT problem_id, language, code, test_cases_passed, total_test_cases
            FROM coding_submissions
            WHERE assessment_id = %s
            ORDER BY submitted_at DESC
            LIMIT 1
            """,
            (assessment_id,)
        )

        if row:
            return {
                'problem_id': row[0],
                'language': row[1],
                'code': row[2],
                'test_cases_passed': row[3],
                'total_test_cases': row[4]
            }
        return None

    except Exception as e:
        raise DatabaseError(f"Error getting saved coding submission: {str(e)}") from e


def save_code_draft(assessment_id, problem_id, language, code):
    """Keep the code a candidate has typed so far (#106). It is never scored."""
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            # The lock keeps a late draft from landing after the assessment is finished.
            _lock_active_assessment(cursor, assessment_id)
            cursor.execute(
                """
                INSERT INTO coding_drafts (assessment_id, problem_id, language, code)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (assessment_id, language) DO UPDATE
                SET problem_id = EXCLUDED.problem_id,
                    code = EXCLUDED.code,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (assessment_id, problem_id, language, code),
            )
            conn.commit()
    except AssessmentStateError:
        raise
    except Exception as e:
        raise DatabaseError(f"Error saving coding draft: {str(e)}") from e


def get_code_drafts(assessment_id):
    """Each language's draft, newest first, without those a later saved solution replaced.

    ``age_seconds`` lets a browser compare a draft with its own copy even when
    its clock is wrong.
    """
    try:
        rows = _fetch_all(
            """
            SELECT draft.problem_id, draft.language, draft.code,
                   GREATEST(0, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - draft.updated_at)))
            FROM coding_drafts draft
            WHERE draft.assessment_id = %s
              AND NOT EXISTS (
                  SELECT 1 FROM coding_submissions saved
                  WHERE saved.assessment_id = draft.assessment_id
                    AND saved.problem_id = draft.problem_id
                    AND saved.submitted_at >= draft.updated_at
              )
            ORDER BY draft.updated_at DESC, draft.id DESC
            """,
            (assessment_id,),
        )
        return [
            {'problem_id': row[0], 'language': row[1], 'code': row[2], 'age_seconds': float(row[3])}
            for row in rows
        ]
    except Exception as e:
        raise DatabaseError(f"Error getting coding drafts: {str(e)}") from e


# ============================================================================
#                          SCORE CALCULATION
# ============================================================================

# Columns that section_scores() reads for one assessment. A query that selects
# them must alias assessments as a and scheduled_assessments as sa, and put
# SECTION_COUNT_JOINS in its FROM clause.
SECTION_COUNT_FIELDS = (
    'is_technical_role',
    'mcq_assigned',
    'mcq_answered',
    'mcq_correct',
    'coding_cases',
    'coding_submissions',
    'coding_passed',
)
SECTION_COUNT_COLUMNS = """
    COALESCE(sa.is_technical_role, TRUE) AS is_technical_role,
    CASE WHEN jsonb_typeof(a.questions_data -> 'mcq_questions') = 'array'
         THEN jsonb_array_length(a.questions_data -> 'mcq_questions')
         ELSE 0
    END AS mcq_assigned,
    mcq_counts.answered AS mcq_answered,
    mcq_counts.correct AS mcq_correct,
    CASE WHEN jsonb_typeof(a.questions_data #> '{coding_problem,test_cases}') = 'array'
         THEN jsonb_array_length(a.questions_data #> '{coding_problem,test_cases}')
         ELSE 0
    END AS coding_cases,
    coding_counts.submissions AS coding_submissions,
    coding_counts.passed AS coding_passed
"""
SECTION_COUNT_JOINS = """
    CROSS JOIN LATERAL (
        SELECT COUNT(*) AS answered,
               COUNT(*) FILTER (WHERE r.is_correct = TRUE) AS correct
        FROM mcq_responses r
        WHERE r.assessment_id = a.id
    ) mcq_counts
    CROSS JOIN LATERAL (
        SELECT COUNT(*) AS submissions,
               COALESCE(SUM(s.test_cases_passed), 0) AS passed
        FROM coding_submissions s
        WHERE s.assessment_id = a.id
    ) coding_counts
"""

# The latest rules acceptance recorded when an assessment started; both columns
# are NULL for an assessment started before acceptance was recorded. A query
# that selects RULES_ACCEPTANCE_COLUMNS must alias assessments as a and put
# RULES_ACCEPTANCE_JOIN in its FROM clause.
RULES_ACCEPTANCE_COLUMNS = """
    rules.accepted_at AS rules_accepted_at,
    rules.rules_version AS rules_version
"""
RULES_ACCEPTANCE_JOIN = f"""
    LEFT JOIN LATERAL (
        SELECT al.created_at AS accepted_at,
               al.details ->> 'rules_version' AS rules_version
        FROM audit_log al
        WHERE al.entity_type = 'assessment'
          AND al.entity_id = a.id
          AND al.action = '{RULES_ACCEPTANCE_ACTION}'
        ORDER BY al.created_at DESC, al.id DESC
        LIMIT 1
    ) rules ON TRUE
"""


def rules_acceptance(accepted_at, rules_version):
    """When and under which rules version the candidate accepted, or None."""
    if accepted_at is None:
        return None
    return {'accepted_at': accepted_at, 'rules_version': rules_version}


def _count(value, limit=None):
    count = max(0, int(value or 0))
    return count if limit is None else min(count, limit)


def section_scores(
    *,
    is_technical_role,
    mcq_assigned,
    mcq_answered,
    mcq_correct,
    coding_cases,
    coding_submissions,
    coding_passed,
):
    """Score the MCQ and coding sections the one way the official result does.

    Each section divides by what was assigned, so an unanswered question, or
    code that was never submitted, counts as zero. finalize_assessment() and
    every view of a result score sections here, so staff always see the
    section scores behind the stored technical score. A section that was not
    assigned scores None.
    """
    mcq_total = _count(mcq_assigned)
    mcq_right = _count(mcq_correct, mcq_total)
    coding_total = (
        _count(coding_cases, MAX_SCORED_TEST_CASES) if is_technical_role else 0
    )
    coding_right = _count(coding_passed, coding_total)
    has_coding = coding_total > 0
    return {
        'mcq_score': mcq_right / mcq_total * 100 if mcq_total else None,
        'mcq_correct': mcq_right,
        'mcq_answered': _count(mcq_answered, mcq_total),
        'mcq_total': mcq_total,
        'coding_score': coding_right / coding_total * 100 if has_coding else None,
        'coding_tests_passed': coding_right if has_coding else None,
        'coding_tests_total': coding_total if has_coding else None,
        'coding_submitted': _count(coding_submissions) > 0 if has_coding else None,
    }


def section_scores_for_display(row):
    """Return section_scores() for a row that selected SECTION_COUNT_COLUMNS."""
    sections = section_scores(**{name: row[name] for name in SECTION_COUNT_FIELDS})
    for name in ('mcq_score', 'coding_score'):
        if sections[name] is not None:
            sections[name] = round(sections[name], 2)
    return sections


def _question_snapshot(raw_questions, assessment_id):
    """Return the immutable assigned-question snapshot used for fair scoring."""
    if isinstance(raw_questions, str):
        try:
            raw_questions = json.loads(raw_questions)
        except json.JSONDecodeError as exc:
            raise AssessmentStateError(
                f"Assessment {assessment_id} has invalid questions data"
            ) from exc
    if not isinstance(raw_questions, dict):
        raise AssessmentStateError(
            f"Assessment {assessment_id} has no assigned questions"
        )
    return raw_questions


def _assigned_psychometric_inventory(scenarios, assessment_id):
    """Map assigned scenario IDs to traits and count every trait denominator."""
    if not isinstance(scenarios, list):
        raise AssessmentStateError(
            f"Assessment {assessment_id} has invalid psychometric questions"
        )
    assigned_traits = {}
    trait_counts = {}
    for scenario in scenarios:
        if not isinstance(scenario, dict):
            raise AssessmentStateError(
                f"Assessment {assessment_id} has invalid psychometric questions"
            )
        try:
            question_id = int(scenario.get('id'))
        except (TypeError, ValueError) as exc:
            raise AssessmentStateError(
                f"Assessment {assessment_id} has invalid psychometric question IDs"
            ) from exc
        trait = str(scenario.get('trait') or 'general').strip() or 'general'
        if question_id in assigned_traits:
            raise AssessmentStateError(
                f"Assessment {assessment_id} has duplicate psychometric question IDs"
            )
        assigned_traits[question_id] = trait
        trait_counts[trait] = trait_counts.get(trait, 0) + 1
    return assigned_traits, trait_counts


def _psychometric_breakdown_from_snapshot(scenarios, response_rows, assessment_id):
    """Average each assigned trait, counting unanswered scenarios as zero."""
    assigned_traits, trait_counts = _assigned_psychometric_inventory(
        scenarios,
        assessment_id,
    )
    trait_totals = {trait: 0.0 for trait in trait_counts}
    for question_id, score in response_rows:
        try:
            trait = assigned_traits.get(int(question_id))
        except (TypeError, ValueError):
            trait = None
        if trait is not None:
            trait_totals[trait] += max(0.0, min(10.0, float(score)))
    return {
        trait: round(trait_totals[trait] / count, 2)
        for trait, count in trait_counts.items()
    }


def finalize_assessment(assessment_id):
    """Score and complete an assessment as one serialized transaction.

    Answer writes lock the same assessment row, so completion cannot race a final
    autosave. Repeated completion requests are idempotent and return the persisted
    result while repairing schedule/candidate status links if necessary.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT a.candidate_id, a.scheduled_assessment_id, a.status,
                       a.technical_score, a.psychometric_score, a.overall_score,
                       a.automated_recommendation, a.automated_rationale,
                       a.recommended_next_step,
                       COALESCE(sa.is_technical_role, TRUE), a.job_id,
                       a.questions_data,
                       GREATEST(
                           COALESCE(a.time_elapsed_seconds, 0),
                           CASE
                               WHEN a.started_at IS NULL THEN 0
                               ELSE EXTRACT(
                                   EPOCH FROM (CURRENT_TIMESTAMP - a.started_at)
                               )::INTEGER
                           END
                       ) AS elapsed_seconds,
                       a.assessment_settings
                FROM assessments a
                LEFT JOIN scheduled_assessments sa
                  ON sa.id = a.scheduled_assessment_id
                WHERE a.id = %s
                FOR UPDATE OF a
                """,
                (assessment_id,),
            )
            assessment = cursor.fetchone()
            if not assessment:
                raise AssessmentStateError(f"Assessment {assessment_id} does not exist")

            (
                candidate_id,
                scheduled_assessment_id,
                assessment_status,
                persisted_technical,
                persisted_psychometric,
                persisted_overall,
                persisted_automated_recommendation,
                persisted_automated_rationale,
                persisted_next_step,
                is_technical_role,
                assessment_job_id,
                raw_questions,
                elapsed_seconds,
                raw_settings,
            ) = assessment
            settings = assessment_settings.stored_settings(raw_settings)

            finalized_elapsed_seconds = min(
                assessment_settings.duration_seconds(settings),
                max(0, int(elapsed_seconds or 0)),
            )

            if assessment_status not in (*ACTIVE_ASSESSMENT_STATUSES, 'completed'):
                raise AssessmentStateError(
                    f"Assessment {assessment_id} cannot be completed from {assessment_status}"
                )

            questions = _question_snapshot(raw_questions, assessment_id)
            mcq_questions = questions.get('mcq_questions') or []
            if not isinstance(mcq_questions, list):
                raise AssessmentStateError(
                    f"Assessment {assessment_id} has invalid MCQ questions"
                )
            coding_problem = questions.get('coding_problem') or {}
            assigned_test_cases = coding_problem.get('test_cases') or []
            if not isinstance(assigned_test_cases, list):
                raise AssessmentStateError(
                    f"Assessment {assessment_id} has invalid coding test cases"
                )
            psychometric_scenarios = questions.get('psychometric_scenarios') or []

            cursor.execute(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(CASE WHEN is_correct = TRUE THEN 1 ELSE 0 END), 0)
                FROM mcq_responses
                WHERE assessment_id = %s
                """,
                (assessment_id,),
            )
            mcq_answered, mcq_correct = cursor.fetchone()
            cursor.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(test_cases_passed), 0)
                FROM coding_submissions
                WHERE assessment_id = %s
                """,
                (assessment_id,),
            )
            coding_submissions, coding_passed = cursor.fetchone()
            sections = section_scores(
                is_technical_role=is_technical_role,
                mcq_assigned=len(mcq_questions),
                mcq_answered=mcq_answered,
                mcq_correct=mcq_correct,
                coding_cases=len(assigned_test_cases),
                coding_submissions=coding_submissions,
                coding_passed=coding_passed,
            )
            # A section that was not assigned adds nothing to the technical score.
            mcq_score = sections['mcq_score'] or 0.0
            coding_score = sections['coding_score'] or 0.0

            cursor.execute(
                """
                SELECT question_id, score
                FROM psychometric_responses
                WHERE assessment_id = %s
                """,
                (assessment_id,),
            )
            psychometric_breakdown = _psychometric_breakdown_from_snapshot(
                psychometric_scenarios,
                cursor.fetchall(),
                assessment_id,
            )
            average_trait_score = (
                sum(psychometric_breakdown.values()) / len(psychometric_breakdown)
                if psychometric_breakdown
                else 0.0
            )

            if assessment_status == 'completed' and all(
                value is not None
                for value in (persisted_technical, persisted_psychometric, persisted_overall)
            ):
                technical_score = float(persisted_technical)
                psychometric_score = float(persisted_psychometric)
                overall_score = float(persisted_overall)
                automated_recommendation = persisted_automated_recommendation
                automated_rationale = persisted_automated_rationale
                recommended_next_step = persisted_next_step
                if not all((
                    automated_recommendation,
                    automated_rationale,
                    recommended_next_step,
                )):
                    defaults = assessment_settings.recommendation(settings, overall_score)
                    automated_recommendation = (
                        automated_recommendation or defaults[0]
                    )
                    automated_rationale = automated_rationale or defaults[1]
                    recommended_next_step = recommended_next_step or defaults[2]
                    cursor.execute(
                        """
                        UPDATE assessments
                        SET automated_recommendation = COALESCE(
                                automated_recommendation, %s
                            ),
                            automated_rationale = COALESCE(
                                automated_rationale, %s
                            ),
                            recommended_next_step = COALESCE(
                                recommended_next_step, %s
                            )
                        WHERE id = %s
                        """,
                        (
                            automated_recommendation,
                            automated_rationale,
                            recommended_next_step,
                            assessment_id,
                        ),
                    )
            else:
                technical_score = assessment_settings.technical_score(
                    settings, mcq_score, coding_score, is_technical_role
                )
                psychometric_score = average_trait_score * 10
                overall_score = assessment_settings.overall_score(
                    settings, technical_score, psychometric_score
                )

                (
                    automated_recommendation,
                    automated_rationale,
                    recommended_next_step,
                ) = assessment_settings.recommendation(settings, overall_score)

                cursor.execute(
                    """
                    UPDATE assessments
                    SET technical_score = %s, psychometric_score = %s,
                        overall_score = %s, automated_recommendation = %s,
                        automated_rationale = %s, recommended_next_step = %s,
                        status = 'completed',
                        time_elapsed_seconds = GREATEST(
                            COALESCE(time_elapsed_seconds, 0), %s
                        ),
                        completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP)
                    WHERE id = %s
                    """,
                    (
                        technical_score,
                        psychometric_score,
                        overall_score,
                        automated_recommendation,
                        automated_rationale,
                        recommended_next_step,
                        finalized_elapsed_seconds,
                        assessment_id,
                    ),
                )

            cursor.execute(
                "DELETE FROM coding_drafts WHERE assessment_id = %s", (assessment_id,)
            )
            if scheduled_assessment_id is not None:
                cursor.execute(
                    """
                    UPDATE scheduled_assessments
                    SET status = 'completed', updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                      AND status IN ('scheduled', 'in_progress', 'completed')
                    """,
                    (scheduled_assessment_id,),
                )
                if cursor.rowcount == 0:
                    raise AssessmentStateError(
                        f"Schedule {scheduled_assessment_id} is inconsistent with "
                        f"assessment {assessment_id}"
                    )

            cursor.execute(
                """
                UPDATE candidates
                SET status = CASE
                        WHEN status IN ('hired', 'rejected') THEN status
                        ELSE 'completed'
                    END,
                    updated_at = CASE
                        WHEN status IN ('hired', 'rejected') THEN updated_at
                        ELSE CURRENT_TIMESTAMP
                    END
                WHERE id = %s
                """,
                (candidate_id,),
            )
            if cursor.rowcount == 0:
                raise AssessmentStateError(
                    f"Candidate {candidate_id} for assessment {assessment_id} does not exist"
                )

            conn.commit()
            return {
                'assessment_id': assessment_id,
                'candidate_id': candidate_id,
                'scheduled_assessment_id': scheduled_assessment_id,
                'job_id': assessment_job_id,
                'scores': {
                    'mcq': round(mcq_score, 2),
                    'coding': round(coding_score, 2),
                    'technical': round(technical_score, 2),
                    'psychometric': round(psychometric_score, 2),
                    'overall': round(overall_score, 2),
                },
                'psychometric_breakdown': psychometric_breakdown,
                'automated_recommendation': automated_recommendation,
                'automated_rationale': automated_rationale,
                'recommended_next_step': recommended_next_step,
                'is_technical_role': bool(is_technical_role),
                'time_elapsed_seconds': finalized_elapsed_seconds,
            }
    except Exception as e:
        if isinstance(e, AssessmentStateError):
            raise
        raise DatabaseError(f"Error finalizing assessment: {str(e)}") from e


# ============================================================================
#                         ASSESSMENT SCHEDULING
# ============================================================================

def create_scheduled_assessment(
    candidate_id,
    interviewer_id,
    scheduled_time,
    is_technical_role=True,
    questions_data=None,
    job_id=None,
    reviewer_sector_id=None,
    access_token=None,
    on_created=None,
    settings=None,
    time_zone=None,
):
    """Schedule an assessment and move the candidate to under_review.

    ``on_created(cursor, schedule_id)`` runs inside the same transaction, for
    example to queue the task that prepares the questions. ``settings`` are the
    job's assessment settings, copied so that later edits leave this one alone.
    ``time_zone`` is the zone the candidate is told the time in.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT status, sector_id, best_match_job_id, applied_job_id
                FROM candidates
                WHERE id = %s
                FOR UPDATE
                """,
                (candidate_id,),
            )
            candidate = cursor.fetchone()
            if not candidate:
                raise AssessmentStateError(f"Candidate {candidate_id} does not exist")

            candidate_status = str(candidate[0] or '').strip().lower()
            candidate_sector_id = candidate[1]
            candidate_best_job_id = candidate[2]
            candidate_applied_job_id = candidate[3]
            if candidate_status in SCHEDULING_BLOCKED_CANDIDATE_STATUSES:
                raise AssessmentStateError(
                    f"Candidate {candidate_id} cannot be scheduled from {candidate_status}"
                )

            if job_id is not None:
                # An application is assessed for its own job, also after the job
                # stops taking applications. Only an application from before
                # applications had a job may use its best or another matched job.
                cursor.execute(
                    """
                    SELECT jd.id
                    FROM job_descriptions jd
                    WHERE jd.id = %s
                      AND jd.status = 'active'
                      AND (%s IS NULL OR jd.sector_id = %s)
                      AND (
                            jd.id = %s
                            OR (
                                %s IS NULL
                                AND (jd.closes_at IS NULL OR jd.closes_at > CURRENT_TIMESTAMP)
                                AND (
                                    jd.id = %s
                                    OR EXISTS (
                                        SELECT 1
                                        FROM candidate_job_matches cjm
                                        WHERE cjm.candidate_id = %s
                                          AND cjm.job_id = jd.id
                                    )
                                )
                            )
                          )
                    FOR SHARE OF jd
                    """,
                    (
                        job_id,
                        reviewer_sector_id,
                        reviewer_sector_id,
                        candidate_applied_job_id,
                        candidate_applied_job_id,
                        candidate_best_job_id,
                        candidate_id,
                    ),
                )
                if not cursor.fetchone():
                    raise AssessmentStateError(
                        f"Job {job_id} is not open or authorized for candidate {candidate_id}"
                    )
                if (
                    reviewer_sector_id is not None
                    and candidate_sector_id != reviewer_sector_id
                ):
                    raise AssessmentStateError(
                        f"Job {job_id} is not open or authorized for candidate {candidate_id}"
                    )

            cursor.execute(
                """
                SELECT id
                FROM scheduled_assessments
                WHERE candidate_id = %s
                  AND status IN ('scheduled', 'in_progress')
                LIMIT 1
                """,
                (candidate_id,),
            )
            if cursor.fetchone():
                raise AssessmentStateError(
                    f"Candidate {candidate_id} already has an active assessment"
                )

            cursor.execute(
                """
                INSERT INTO scheduled_assessments (
                    candidate_id, interviewer_id, job_id, scheduled_time, status,
                    is_technical_role, questions_data, access_token_hash,
                    assessment_settings, time_zone
                )
                VALUES (%s, %s, %s, %s, 'scheduled', %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    candidate_id,
                    interviewer_id,
                    job_id,
                    scheduled_time,
                    is_technical_role,
                    (
                        json.dumps(with_canonical_mcq_keys(questions_data))
                        if questions_data
                        else None
                    ),
                    hash_assessment_token(access_token),
                    json.dumps(assessment_settings.stored_settings(settings)),
                    time_zone,
                ),
            )
            result = cursor.fetchone()
            if not result:
                raise DatabaseError("Scheduled assessment insert returned no id")
            cursor.execute(
                """
                UPDATE candidates
                SET status = 'under_review', updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (candidate_id,),
            )
            if cursor.rowcount == 0:
                raise AssessmentStateError(
                    f"Candidate {candidate_id} does not exist"
                )
            audit_trail.record(
                cursor, 'schedule_assessment',
                entity_type='scheduled_assessment', entity_id=result[0],
                actor_id=interviewer_id,
                details={
                    'candidate_id': candidate_id,
                    'job_id': job_id,
                    'scheduled_time': scheduled_time,
                    'is_technical_role': bool(is_technical_role),
                },
                changes=audit_trail.changes(
                    {'candidate_status': candidate_status},
                    {'candidate_status': 'under_review'},
                ),
            )
            if on_created is not None:
                on_created(cursor, result[0])
            conn.commit()
            return result[0]

    except Exception as e:
        if (
            getattr(getattr(e, 'diag', None), 'constraint_name', None)
            == 'idx_scheduled_assessments_candidate_active_unique'
        ):
            raise AssessmentStateError(
                f"Candidate {candidate_id} already has an active assessment"
            ) from e
        if isinstance(e, DatabaseError):
            raise
        raise DatabaseError(f"Error creating scheduled assessment: {str(e)}") from e


def _cancel_pre_start_schedule(cursor, schedule_id, candidate_id):
    """Cancel an unstarted schedule, invalidate its link and free the candidate."""
    cursor.execute(
        """
        UPDATE scheduled_assessments
        SET status = 'cancelled', access_token_hash = %s,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = %s AND status = 'scheduled'
        """,
        (hash_assessment_token(generate_assessment_token()), schedule_id),
    )
    if cursor.rowcount != 1:
        raise AssessmentStateError(f"Schedule {schedule_id} could not be cancelled")

    cursor.execute(
        """
        UPDATE candidates
        SET status = 'applied', updated_at = CURRENT_TIMESTAMP
        WHERE id = %s AND status = 'under_review'
        """,
        (candidate_id,),
    )
    if cursor.rowcount != 1:
        raise AssessmentStateError(
            f"Candidate {candidate_id} could not be made reschedulable"
        )


def cancel_schedule_after_invitation_failure(schedule_id, interviewer_id):
    """Cancel an undelivered pre-start schedule and invalidate its token."""

    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT sa.candidate_id, sa.status, a.id
                FROM scheduled_assessments sa
                LEFT JOIN assessments a ON a.scheduled_assessment_id = sa.id
                WHERE sa.id = %s AND sa.interviewer_id = %s
                FOR UPDATE OF sa
                """,
                (schedule_id, interviewer_id),
            )
            row = cursor.fetchone()
            if not row or row[1] != 'scheduled' or row[2] is not None:
                return False

            _cancel_pre_start_schedule(cursor, schedule_id, row[0])
            # The trail already holds the schedule, so it records why it was undone.
            audit_trail.record(
                cursor, 'cancel_assessment',
                entity_type='scheduled_assessment', entity_id=schedule_id,
                actor_id=interviewer_id,
                details={'candidate_id': row[0], 'reason': 'invitation_not_delivered'},
                changes={'candidate_status': {'from': 'under_review', 'to': 'applied'}},
            )
            conn.commit()
            return True
    except DatabaseError:
        raise
    except Exception as error:
        raise DatabaseError(
            f"Error cancelling undelivered schedule: {str(error)}"
        ) from error


def _lock_pre_start_schedule(cursor, candidate_id, interviewer_id):
    """Lock the interviewer's unstarted schedule for a candidate, or raise."""
    cursor.execute(
        """
        SELECT sa.id, sa.scheduled_time,
               sa.scheduled_time < CURRENT_TIMESTAMP - make_interval(mins => %s),
               c.name, c.email, sa.is_technical_role, sa.questions_data, j.title,
               sa.assessment_settings, sa.time_zone
        FROM scheduled_assessments sa
        JOIN candidates c ON c.id = sa.candidate_id
        LEFT JOIN job_descriptions j ON j.id = COALESCE(sa.job_id, c.applied_job_id)
        WHERE sa.candidate_id = %s
          AND sa.interviewer_id = %s
          AND sa.status = 'scheduled'
          AND NOT EXISTS (
              SELECT 1 FROM assessments a WHERE a.scheduled_assessment_id = sa.id
          )
        ORDER BY sa.created_at DESC, sa.id DESC
        LIMIT 1
        FOR UPDATE OF sa, c
        """,
        (START_WINDOW_MINUTES, candidate_id, interviewer_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AssessmentStateError(
            "Only an assessment that has not started can be changed"
        )
    (schedule_id, scheduled_time, window_passed, name, email,
     is_technical_role, questions_data, job_title, settings, time_zone) = row
    return {
        'schedule_id': schedule_id,
        'scheduled_time': scheduled_time,
        'window_passed': bool(window_passed),
        'candidate_name': name,
        'candidate_email': email,
        'is_technical_role': is_technical_role,
        'questions_data': questions_data,
        'job_title': job_title,
        'settings': assessment_settings.stored_settings(settings),
        'time_zone': time_zone,
    }


def cancel_scheduled_assessment(candidate_id, interviewer_id, ip_address=None):
    """Cancel an interviewer's unstarted assessment; the candidate can be rescheduled."""
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            schedule = _lock_pre_start_schedule(cursor, candidate_id, interviewer_id)
            _cancel_pre_start_schedule(cursor, schedule['schedule_id'], candidate_id)
            audit_trail.record(
                cursor, 'cancel_assessment',
                entity_type='scheduled_assessment', entity_id=schedule['schedule_id'],
                actor_id=interviewer_id,
                details={'candidate_id': candidate_id, 'no_show': schedule['window_passed']},
                ip_address=ip_address,
            )
            conn.commit()
            return schedule
    except (AssessmentStateError, DatabaseError):
        raise
    except Exception as error:
        raise DatabaseError(f"Error cancelling assessment: {str(error)}") from error


def reissue_assessment_invitation(
    candidate_id,
    interviewer_id,
    access_token,
    scheduled_time=None,
    ip_address=None,
    time_zone=None,
    candidate_email=None,
):
    """Give an unstarted schedule a new link, and optionally a new time.

    The previous link stops working immediately. Without a new time the
    schedule keeps its time, which must still be inside the start window.
    ``candidate_email`` corrects the application's address first.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            schedule = _lock_pre_start_schedule(cursor, candidate_id, interviewer_id)
            if scheduled_time is None and schedule['window_passed']:
                raise AssessmentStateError(
                    "The start window has passed; choose a new time"
                )
            cursor.execute(
                """
                UPDATE scheduled_assessments
                SET scheduled_time = COALESCE(%s, scheduled_time),
                    time_zone = COALESCE(%s, time_zone),
                    access_token_hash = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s AND status = 'scheduled'
                RETURNING scheduled_time
                """,
                (
                    scheduled_time,
                    time_zone,
                    hash_assessment_token(access_token),
                    schedule['schedule_id'],
                ),
            )
            updated = cursor.fetchone()
            if not updated:
                raise AssessmentStateError("The assessment could not be updated")
            if candidate_email and candidate_email != schedule['candidate_email']:
                cursor.execute(
                    "UPDATE candidates SET email = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                    (candidate_email, candidate_id),
                )
                audit_trail.record(
                    cursor, 'update_candidate', entity_type='candidate', entity_id=candidate_id,
                    actor_id=interviewer_id, ip_address=ip_address,
                    changes=audit_trail.changes(
                        {'email': schedule['candidate_email']}, {'email': candidate_email},
                        hidden=('email',),
                    ),
                )
                schedule['candidate_email'] = candidate_email
            audit_trail.record(
                cursor,
                'reschedule_assessment' if scheduled_time is not None else 'resend_invitation',
                entity_type='scheduled_assessment', entity_id=schedule['schedule_id'],
                actor_id=interviewer_id,
                details={'candidate_id': candidate_id},
                changes=audit_trail.changes(
                    {'scheduled_time': schedule['scheduled_time']},
                    {'scheduled_time': updated[0]},
                ),
                ip_address=ip_address,
            )
            conn.commit()
            return {**schedule, 'scheduled_time': updated[0]}
    except (AssessmentStateError, DatabaseError):
        raise
    except psycopg2.errors.UniqueViolation as error:
        raise AssessmentStateError(
            "That email already has an application for this role"
        ) from error
    except Exception as error:
        raise DatabaseError(f"Error updating assessment invitation: {str(error)}") from error


def void_unanswered_assessment(assessment_id):
    """Undo an abandoned start that never received its questions.

    Starting creates the assessment row before questions are assigned, so a
    failure in between leaves an attempt that cannot be scored. Such an attempt
    has no answers: it is removed and its schedule returns to 'scheduled', where
    the passed start window shows it as expired so the interviewer can
    reschedule. Returns False, changing nothing, unless the assessment is still
    active with no questions and no answers.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT candidate_id, scheduled_assessment_id
                FROM assessments
                WHERE id = %s
                  AND status IN ('started', 'in_progress')
                  AND questions_data IS NULL
                FOR UPDATE
                """,
                (assessment_id,),
            )
            row = cursor.fetchone()
            if not row:
                return False
            candidate_id, schedule_id = row
            cursor.execute(
                """
                SELECT EXISTS (SELECT 1 FROM mcq_responses WHERE assessment_id = %s)
                    OR EXISTS (SELECT 1 FROM coding_submissions WHERE assessment_id = %s)
                    OR EXISTS (SELECT 1 FROM psychometric_responses WHERE assessment_id = %s)
                """,
                (assessment_id, assessment_id, assessment_id),
            )
            if cursor.fetchone()[0]:
                return False

            cursor.execute("DELETE FROM assessments WHERE id = %s", (assessment_id,))
            if schedule_id is not None:
                cursor.execute(
                    """
                    UPDATE scheduled_assessments
                    SET status = 'scheduled', updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s AND status = 'in_progress'
                    """,
                    (schedule_id,),
                )
            audit_trail.record(
                cursor, 'void_assessment', entity_type='assessment', entity_id=assessment_id,
                details={
                    'candidate_id': candidate_id,
                    'scheduled_assessment_id': schedule_id,
                    'reason': 'no questions were assigned before it was abandoned',
                },
            )
            conn.commit()
            return True
    except Exception as error:
        raise DatabaseError(f"Error voiding assessment: {str(error)}") from error


def find_overdue_assessment_ids(grace_seconds=60, limit=100):
    """Return active assessments whose time limit passed (abandoned mid-way)."""
    try:
        rows = _fetch_all(
            f"""
            SELECT id
            FROM assessments
            WHERE status IN ('started', 'in_progress')
              AND GREATEST(
                  COALESCE(time_elapsed_seconds, 0),
                  CASE
                      WHEN started_at IS NULL THEN 0
                      ELSE EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - started_at))::INTEGER
                  END
              ) >= {_TIME_LIMIT} + %s
            ORDER BY id
            LIMIT %s
            """,
            (int(grace_seconds), int(limit)),
        )
        return [row[0] for row in rows]
    except Exception as error:
        raise DatabaseError(f"Error finding overdue assessments: {str(error)}") from error


def _audit_rejection(cursor, candidate_id, interviewer_id, previous_status, schedule_id=None):
    audit_trail.record(
        cursor, 'reject_candidate', entity_type='candidate', entity_id=candidate_id,
        actor_id=interviewer_id,
        details={'cancelled_scheduled_assessment_id': schedule_id} if schedule_id else None,
        changes=audit_trail.changes({'status': previous_status}, {'status': 'rejected'}),
    )


def reject_scheduled_candidate(candidate_id, interviewer_id):
    """Cancel an assigned pre-start schedule and reject its candidate atomically."""

    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT c.name, c.email, c.status, sa.id, sa.status
                FROM candidates c
                JOIN scheduled_assessments sa ON sa.candidate_id = c.id
                WHERE c.id = %s
                  AND sa.interviewer_id = %s
                ORDER BY (sa.status IN ('scheduled', 'in_progress')) DESC,
                         sa.created_at DESC, sa.id DESC
                LIMIT 1
                FOR UPDATE OF c, sa
                """,
                (candidate_id, interviewer_id),
            )
            row = cursor.fetchone()
            if row is None:
                # Resume screening: reject an applicant nobody has scheduled yet.
                cursor.execute(
                    """
                    WITH previous AS (
                        SELECT id, status FROM candidates WHERE id = %s FOR UPDATE
                    )
                    UPDATE candidates c
                    SET status = 'rejected', updated_at = CURRENT_TIMESTAMP
                    FROM previous
                    WHERE c.id = previous.id
                      AND c.status IN ('applied', 'pending', 'absence_of_details')
                      AND NOT EXISTS (
                          SELECT 1 FROM scheduled_assessments sa
                          WHERE sa.candidate_id = c.id
                      )
                    RETURNING c.name, c.email, previous.status
                    """,
                    (candidate_id,),
                )
                unclaimed = cursor.fetchone()
                if unclaimed is None:
                    return None
                _audit_rejection(cursor, candidate_id, interviewer_id, unclaimed[2])
                conn.commit()
                return {
                    'candidate_id': candidate_id,
                    'candidate_name': unclaimed[0],
                    'candidate_email': unclaimed[1],
                    'should_notify': True,
                }

            candidate_name, candidate_email, candidate_status, schedule_id, schedule_status = row
            if candidate_status == 'rejected' and schedule_status == 'cancelled':
                return {
                    'candidate_id': candidate_id,
                    'candidate_name': candidate_name,
                    'candidate_email': candidate_email,
                    'should_notify': False,
                }
            if (
                schedule_status not in {'scheduled', 'in_progress'}
                and candidate_status in REJECTABLE_APPLICANT_STATUSES
            ):
                # Nothing is scheduled any more (the schedule was cancelled, or an
                # admin reset the candidate), so this is an ordinary applicant again.
                cursor.execute(
                    """
                    UPDATE candidates c
                    SET status = 'rejected', updated_at = CURRENT_TIMESTAMP
                    WHERE c.id = %s
                      AND c.status IN ('applied', 'pending', 'absence_of_details')
                      AND NOT EXISTS (
                          SELECT 1 FROM scheduled_assessments sa
                          WHERE sa.candidate_id = c.id
                            AND sa.status IN ('scheduled', 'in_progress')
                      )
                    """,
                    (candidate_id,),
                )
                if cursor.rowcount != 1:
                    raise AssessmentStateError(
                        'A candidate can only be rejected before their assessment starts'
                    )
                _audit_rejection(cursor, candidate_id, interviewer_id, candidate_status)
                conn.commit()
                return {
                    'candidate_id': candidate_id,
                    'candidate_name': candidate_name,
                    'candidate_email': candidate_email,
                    'should_notify': True,
                }
            if schedule_status != 'scheduled' or candidate_status in {
                'completed',
                'hired',
                'rejected',
            }:
                raise AssessmentStateError(
                    'A candidate can only be rejected before their assessment starts'
                )

            cursor.execute(
                """
                UPDATE scheduled_assessments
                SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP
                WHERE id = %s AND status = 'scheduled'
                """,
                (schedule_id,),
            )
            if cursor.rowcount != 1:
                raise AssessmentStateError(
                    'A candidate can only be rejected before their assessment starts'
                )
            cursor.execute(
                """
                UPDATE candidates
                SET status = 'rejected', updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (candidate_id,),
            )
            if cursor.rowcount != 1:
                raise AssessmentStateError('Candidate no longer exists')
            _audit_rejection(
                cursor, candidate_id, interviewer_id, candidate_status, schedule_id
            )
            conn.commit()
            return {
                'candidate_id': candidate_id,
                'candidate_name': candidate_name,
                'candidate_email': candidate_email,
                'should_notify': True,
            }
    except (AssessmentStateError, DatabaseError):
        raise
    except Exception as error:
        raise DatabaseError('Error rejecting scheduled candidate') from error


def get_scheduled_assessment_by_id(scheduled_assessment_id):
    try:
        row = _fetch_one(
            """SELECT sa.id, sa.candidate_id, sa.interviewer_id,
                      sa.scheduled_time, sa.status, a.id,
                      sa.is_technical_role, sa.questions_data,
                      sa.created_at, sa.updated_at, sa.job_id
               FROM scheduled_assessments sa
               LEFT JOIN assessments a ON a.scheduled_assessment_id = sa.id
               WHERE sa.id = %s""",
            (scheduled_assessment_id,)
        )
        if not row:
            return None
        scheduled_time_raw = row[3]
        if hasattr(scheduled_time_raw, 'isoformat'):
            scheduled_time = scheduled_time_raw.isoformat()
        elif isinstance(scheduled_time_raw, str):
            scheduled_time = scheduled_time_raw.replace(' ', 'T')
        else:
            scheduled_time = None
        questions_data = row[7]
        if isinstance(questions_data, str):
            try:
                questions_data = json.loads(questions_data)
            except Exception:
                questions_data = None
        return {
            'id': row[0], 'candidate_id': row[1], 'interviewer_id': row[2],
            'scheduled_time': scheduled_time, 'status': row[4], 'assessment_id': row[5],
            'is_technical_role': row[6] if row[6] is not None else True,
            'questions_data': questions_data, 'created_at': row[8], 'updated_at': row[9],
            'job_id': row[10],
        }
    except Exception as e:
        raise DatabaseError(f"Error retrieving scheduled assessment by id: {str(e)}") from e


# ============================================================================
#                       TOKEN-BASED ASSESSMENT ACCESS
# ============================================================================

def generate_assessment_token():
    return secrets.token_urlsafe(32)


def get_assessment_by_token(token):
    if not isinstance(token, str) or not token:
        return None
    try:
        token_hash = hash_assessment_token(token)
        row = _fetch_one(
            f"""SELECT sa.id, sa.candidate_id, sa.interviewer_id, sa.scheduled_time,
                      sa.status, a.id, sa.started_at,
                      c.name as candidate_name, c.email as candidate_email,
                      sa.job_id,
                      CASE
                          WHEN a.id IS NULL THEN FALSE
                          ELSE GREATEST(
                              COALESCE(a.time_elapsed_seconds, 0),
                              CASE
                                  WHEN a.started_at IS NULL THEN 0
                                  ELSE EXTRACT(
                                      EPOCH FROM (CURRENT_TIMESTAMP - a.started_at)
                                  )::INTEGER
                              END
                          ) >= {_A_TIME_LIMIT}
                      END AS deadline_reached,
                      CASE
                          WHEN a.id IS NULL THEN sa.assessment_settings
                          ELSE a.assessment_settings
                      END AS assessment_settings
               FROM scheduled_assessments sa
               JOIN candidates c ON sa.candidate_id = c.id
               LEFT JOIN assessments a
                 ON a.scheduled_assessment_id = sa.id
               WHERE sa.access_token_hash = %s""",
            (token_hash,)
        )

        if row:
            settings = assessment_settings.stored_settings(row[11])
            return {
                'id': row[0],
                'candidate_id': row[1],
                'interviewer_id': row[2],
                'scheduled_time': row[3],
                'status': row[4],
                'assessment_id': row[5],
                'started_at': row[6],
                'proctoring_enabled': settings['proctoring'],
                'duration_seconds': assessment_settings.duration_seconds(settings),
                'candidate_name': row[7],
                'candidate_email': row[8],
                'job_id': row[9],
                'deadline_reached': bool(row[10]),
            }
        return None

    except Exception as e:
        raise DatabaseError(f"Error retrieving assessment by token: {str(e)}") from e


def start_assessment_by_token(token, rules_version=None):
    """Atomically create/link an assessment for a schedule, or resume its existing one.

    Locking the scheduled row prevents two concurrent start requests from creating
    separate assessments. The schedule job is copied to the assessment in the same
    transaction, so downstream analytics always retain the job selected at schedule
    time even if the candidate's best match changes later.

    A new assessment needs the version of the rules the candidate accepted; the
    acceptance is recorded in the same transaction, so no assessment starts
    without one. Resuming needs none.
    """
    if not isinstance(token, str) or not token:
        return None
    try:
        token_hash = hash_assessment_token(token)
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, candidate_id, job_id, status, assessment_settings
                FROM scheduled_assessments
                WHERE access_token_hash = %s
                FOR UPDATE
                """,
                (token_hash,),
            )
            schedule = cursor.fetchone()
            if not schedule:
                return None

            schedule_id, candidate_id, job_id, schedule_status, settings = schedule
            if schedule_status not in ('scheduled', 'in_progress'):
                return None

            cursor.execute(
                f"""
                SELECT id, status,
                       GREATEST(
                           COALESCE(time_elapsed_seconds, 0),
                           CASE
                               WHEN started_at IS NULL THEN 0
                               ELSE EXTRACT(
                                   EPOCH FROM (CURRENT_TIMESTAMP - started_at)
                               )::INTEGER
                           END
                       ) >= {_TIME_LIMIT} AS deadline_reached
                FROM assessments
                WHERE scheduled_assessment_id = %s
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (schedule_id,),
            )
            existing = cursor.fetchone()
            was_resume = schedule_status == 'in_progress' or existing is not None

            if existing:
                assessment_id, assessment_status, deadline_reached = existing
                if assessment_status not in ACTIVE_ASSESSMENT_STATUSES:
                    raise AssessmentStateError(
                        f"Assessment {assessment_id} is already {assessment_status}"
                    )
                if deadline_reached:
                    raise AssessmentStateError(
                        f"Assessment {assessment_id} has reached its time limit"
                    )
                cursor.execute(
                    """
                    UPDATE assessments
                    SET job_id = COALESCE(job_id, %s)
                    WHERE id = %s
                    """,
                    (job_id, assessment_id),
                )
            else:
                if not rules_version:
                    raise AssessmentRulesNotAccepted(
                        "The assessment rules must be accepted before it starts"
                    )
                cursor.execute(
                    """
                    INSERT INTO assessments (
                        candidate_id, job_id, scheduled_assessment_id,
                        status, started_at, assessment_settings
                    )
                    VALUES (%s, %s, %s, 'in_progress', CURRENT_TIMESTAMP, %s)
                    RETURNING id
                    """,
                    (
                        candidate_id, job_id, schedule_id,
                        json.dumps(assessment_settings.stored_settings(settings)),
                    ),
                )
                assessment_id = cursor.fetchone()[0]
                # The candidate is not a staff user, so the row has no user_id;
                # 'actor' tells the audit trail who accepted.
                audit_trail.record(
                    cursor, RULES_ACCEPTANCE_ACTION,
                    entity_type='assessment', entity_id=assessment_id,
                    details={
                        'actor': 'candidate',
                        'candidate_id': candidate_id,
                        'scheduled_assessment_id': schedule_id,
                        'rules_version': rules_version,
                    },
                )

            cursor.execute(
                """
                UPDATE scheduled_assessments
                SET status = 'in_progress',
                    started_at = COALESCE(started_at, CURRENT_TIMESTAMP),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (schedule_id,),
            )
            conn.commit()
            return {
                'assessment_id': assessment_id,
                'scheduled_assessment_id': schedule_id,
                'candidate_id': candidate_id,
                'job_id': job_id,
                'is_resume': was_resume,
            }

    except Exception as e:
        if isinstance(e, AssessmentStateError):
            raise
        raise DatabaseError(f"Error starting assessment: {str(e)}") from e


def verify_assessment_access_token(
    token: str,
    assessment_id: int,
    *,
    allow_expired: bool = False,
    allow_completed: bool = False,
) -> bool:
    """Return whether a token may access an assessment in its current state."""
    if not token:
        return False
    try:
        token_hash = hash_assessment_token(token)
        result = _fetch_one(
            f"""SELECT sa.status, a.status,
                      GREATEST(
                          COALESCE(a.time_elapsed_seconds, 0),
                          CASE
                              WHEN a.started_at IS NULL THEN 0
                              ELSE EXTRACT(
                                  EPOCH FROM (CURRENT_TIMESTAMP - a.started_at)
                              )::INTEGER
                          END
               ) >= {_A_TIME_LIMIT} AS deadline_reached
               FROM scheduled_assessments sa
               JOIN assessments a ON a.scheduled_assessment_id = sa.id
               WHERE sa.access_token_hash = %s AND a.id = %s
                  AND sa.status IN ('in_progress', 'completed')
                  AND a.status IN ('started', 'in_progress', 'completed')""",
            (token_hash, assessment_id)
        )
        if not result:
            return False
        schedule_status, assessment_status, deadline_reached = result
        if schedule_status == 'completed' or assessment_status == 'completed':
            return allow_completed
        return allow_expired or not deadline_reached
    except Exception:
        return False


# ============================================================================
#                        ASSESSMENT QUESTIONS & TIME
# ============================================================================

def store_prepared_questions(schedule_id, questions_data):
    """Give a schedule its question set unless it already has one or has started.

    The assessment_questions task calls this after generating the set. A
    candidate who starts first gets a set from the offline bank instead, and
    the late set is dropped. Returns whether the set was stored.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE scheduled_assessments
                SET questions_data = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND status = 'scheduled'
                  AND questions_data IS NULL
                """,
                (json.dumps(with_canonical_mcq_keys(questions_data)), schedule_id),
            )
            stored = cursor.rowcount == 1
            conn.commit()
            return stored
    except Exception as e:
        raise DatabaseError(f"Error storing prepared questions: {str(e)}") from e


def schedule_question_state(schedule_id):
    """(status, has_questions) for a schedule, or None when it does not exist."""
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT status, questions_data IS NOT NULL
                FROM scheduled_assessments WHERE id = %s
                """,
                (schedule_id,),
            )
            row = cursor.fetchone()
        return (row[0], bool(row[1])) if row else None
    except Exception as e:
        raise DatabaseError(f"Error reading a schedule: {str(e)}") from e


def save_assessment_questions(assessment_id, questions_data):
    """Store the question set unless one is stored already; return the stored set.

    Two start requests for the same assessment (two tabs, a double click) may
    each draw their own random set. The first one saved is kept and every
    request serves it, so answers are always scored against the set shown.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            _lock_active_assessment(cursor, assessment_id)
            stored = with_canonical_mcq_keys(questions_data)
            cursor.execute(
                """UPDATE assessments
                   SET questions_data = %s
                   WHERE id = %s AND questions_data IS NULL""",
                (json.dumps(stored), assessment_id),
            )
            if cursor.rowcount == 0:
                cursor.execute(
                    "SELECT questions_data FROM assessments WHERE id = %s",
                    (assessment_id,),
                )
                stored = cursor.fetchone()[0]
                if isinstance(stored, str):
                    stored = json.loads(stored)
            conn.commit()
            return stored

    except Exception as e:
        if isinstance(e, AssessmentStateError):
            raise
        raise DatabaseError(f"Error saving assessment questions: {str(e)}") from e


def get_assessment_questions(assessment_id):
    try:
        row = _fetch_one(
            """SELECT questions_data FROM assessments WHERE id = %s""",
            (assessment_id,)
        )

        questions_data = row[0] if row and row[0] else None
        if isinstance(questions_data, str):
            try:
                return json.loads(questions_data)
            except json.JSONDecodeError as exc:
                raise DatabaseError(
                    f"Assessment {assessment_id} has invalid questions JSON"
                ) from exc
        return questions_data

    except Exception as e:
        raise DatabaseError(f"Error retrieving assessment questions: {str(e)}") from e


def update_assessment_time_elapsed(assessment_id, time_elapsed_seconds):
    try:
        time_elapsed_seconds = int(time_elapsed_seconds)
        if time_elapsed_seconds < 0:
            raise InputError("time_elapsed_seconds cannot be negative")
        with db_connection() as conn:
            cursor = conn.cursor()
            _lock_active_assessment(cursor, assessment_id)
            cursor.execute(
                f"""UPDATE assessments
                   SET time_elapsed_seconds = GREATEST(
                       time_elapsed_seconds, LEAST(%s, {_TIME_LIMIT})
                   )
                   WHERE id = %s""",
                (time_elapsed_seconds, assessment_id),
            )
            conn.commit()

    except Exception as e:
        if isinstance(e, (AssessmentStateError, ValueError)):
            raise
        raise DatabaseError(f"Error updating assessment time: {str(e)}") from e


def get_assessment_time_elapsed(assessment_id):
    try:
        row = _fetch_one(
            """
            SELECT
                GREATEST(
                    COALESCE(time_elapsed_seconds, 0),
                    EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - started_at))::INTEGER
                ) AS elapsed_seconds
            FROM assessments
            WHERE id = %s AND started_at IS NOT NULL
            """,
            (assessment_id,)
        )
        return max(0, row[0]) if row and row[0] is not None else 0

    except Exception as e:
        raise DatabaseError(f"Error getting assessment time: {str(e)}") from e
