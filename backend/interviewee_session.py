"""
Interviewee session routes — verifying access, starting, and resuming assessments.
"""

import logging
import contextlib
import json
import math
from datetime import datetime, timezone
from flask import Blueprint, request, jsonify

from db_config import get_connection, return_connection
from datetime_utils import parse_client_datetime

from candidate_db import get_candidate_by_id
from assessment_db import (
    START_WINDOW_MINUTES,
    ASSESSMENT_DURATION_SECONDS,
    ASSESSMENT_RULES_VERSION,
    AssessmentRulesNotAccepted,
    AssessmentStateError,
    finalize_assessment,
    get_assessment_by_id,
    get_assessment_by_token,
    start_assessment_by_token,
    save_assessment_questions,
    get_assessment_questions,
    get_assessment_time_elapsed,
    get_saved_mcq_answers,
    get_saved_psychometric_answers,
    get_saved_coding_submission,
    verify_assessment_access_token,
)
from assessment_questions import (
    MCQ_COUNT,
    PSYCHOMETRIC_COUNT,
    generate_assessment_questions,
)
from questions_bank import normalize_starter_code


def _check_assessment_token(assessment_id: int, *, allow_expired: bool = False):
    token = request.headers.get('X-Assessment-Token', '')
    if not verify_assessment_access_token(
        token,
        assessment_id,
        allow_expired=allow_expired,
    ):
        return jsonify({'status': 'error', 'message': 'Invalid or missing assessment token'}), 403
    return None

logger = logging.getLogger(__name__)

interviewee_session_bp = Blueprint('interviewee_session', __name__)


def _load_scheduled_configuration(scheduled_assessment_id):
    """Load cached questions while keeping the relational role authoritative."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT questions_data, is_technical_role "
            "FROM scheduled_assessments WHERE id = %s",
            (scheduled_assessment_id,),
        )
        row = cur.fetchone()
        if not row:
            return None, True

        questions_data = row[0]
        if isinstance(questions_data, str):
            questions_data = json.loads(questions_data)
        if not isinstance(questions_data, dict):
            questions_data = None

        is_technical_role = row[1] if row[1] is not None else True
        return questions_data, bool(is_technical_role)
    finally:
        return_connection(conn)

@interviewee_session_bp.route('/assessment/<int:assessment_id>/remaining-time', methods=['GET'])
def get_remaining_time(assessment_id):
    """
    Return server-authoritative remaining time for an active assessment.
    Calculated from started_at so the client cannot inflate it.
    """
    try:
        err = _check_assessment_token(assessment_id, allow_expired=True)
        if err:
            return err

        assessment = get_assessment_by_id(assessment_id)
        if not assessment:
            return jsonify({'status': 'error', 'message': 'Assessment not found'}), 404
        if assessment.get('status') not in ('started', 'in_progress'):
            return jsonify({'status': 'error', 'message': 'Assessment is not active'}), 400

        elapsed = get_assessment_time_elapsed(assessment_id)
        remaining = max(0, ASSESSMENT_DURATION_SECONDS - elapsed)
        return jsonify({
            'status': 'success',
            'data': {
                'elapsed_seconds': elapsed,
                'remaining_seconds': remaining,
                'total_seconds': ASSESSMENT_DURATION_SECONDS,
            }
        }), 200
    except Exception:
        return jsonify({'status': 'error', 'message': 'Failed to fetch remaining time'}), 500


@interviewee_session_bp.route('/assessment/verify', methods=['GET'])
def verify_assessment_token():
    token = request.headers.get('X-Assessment-Token', '').strip()
    if not token:
        return jsonify({'status': 'error', 'message': 'Assessment token required'}), 403
    try:
        assessment = get_assessment_by_token(token)
        if not assessment:
            return jsonify({'status': 'error',
                            'message': 'Invalid assessment link. Please check your email for the correct link.'}), 404

        if assessment['status'] == 'completed':
            return jsonify({'status': 'error', 'message': 'This assessment has already been completed.'}), 400
        if assessment['status'] == 'cancelled':
            return jsonify({'status': 'error',
                            'message': 'This assessment has been cancelled. Please contact your recruiter.'}), 400
        if assessment.get('deadline_reached'):
            return jsonify({
                'status': 'error',
                'message': 'This assessment has reached its time limit.',
                'data': {'can_start': False, 'assessment_status': assessment['status']},
            }), 409

        scheduled_dt = parse_client_datetime(assessment['scheduled_time'])
        current_dt = datetime.now(timezone.utc)
        seconds_until = (scheduled_dt - current_dt).total_seconds()
        minutes_until = int(seconds_until / 60)
        # Allow starting from 30 min before to 30 min after scheduled time
        can_start = -START_WINDOW_MINUTES <= minutes_until <= START_WINDOW_MINUTES
        window_passed = (
            assessment['status'] == 'scheduled' and minutes_until < -START_WINDOW_MINUTES
        )
        already_started = assessment['status'] == 'in_progress'

        data = {
            'candidate_name': assessment['candidate_name'],
            'scheduled_time': _isoformat(assessment['scheduled_time']),
            'minutes_until_start': minutes_until,
            'can_start': can_start,
            'proctoring_enabled': assessment['proctoring_enabled'],
            'assessment_status': 'expired' if window_passed else assessment['status'],
            'already_started': already_started,
            'duration_minutes': ASSESSMENT_DURATION_SECONDS // 60,
            'start_window': _start_window(seconds_until),
            'rules_version': ASSESSMENT_RULES_VERSION,
        }
        if not already_started and not window_passed:
            # The lobby shows what the assessment holds before the candidate starts.
            data['sections'] = _section_outline(assessment['id'])
        return jsonify({'status': 'success', 'data': data}), 200
    except Exception:
        logger.exception("Failed to verify the supplied assessment token")
        return jsonify({'status': 'error', 'message': 'Failed to verify assessment'}), 500


def _isoformat(value):
    return value.isoformat() if hasattr(value, 'isoformat') else str(value)


def _start_window(seconds_until_start):
    """Seconds until the start window opens and until it closes, never negative."""
    window = START_WINDOW_MINUTES * 60
    return {
        'opens_in_seconds': max(0, math.ceil(seconds_until_start - window)),
        'closes_in_seconds': max(0, math.floor(seconds_until_start + window)),
    }


def _section_outline(scheduled_assessment_id):
    """The sections the candidate will see once started, with each one's item count.

    Mirrors how starting picks the questions: the schedule's stored set when it
    has one, otherwise a freshly generated set of the standard size.
    """
    questions, is_technical_role = _load_scheduled_configuration(scheduled_assessment_id)
    if questions:
        counts = {
            'knowledge': _list_length(questions.get('mcq_questions')),
            'coding': int(bool(is_technical_role and questions.get('coding_problem'))),
            'workstyle': _list_length(questions.get('psychometric_scenarios')),
        }
    else:
        counts = {
            'knowledge': MCQ_COUNT,
            'coding': int(is_technical_role),
            'workstyle': PSYCHOMETRIC_COUNT,
        }
    return [{'key': key, 'count': count} for key, count in counts.items() if count]


def _list_length(value):
    return len(value) if isinstance(value, list) else 0


_RULES_REQUIRED_MESSAGE = 'Review and accept the assessment rules before you start.'


def _rules_required(status_code, message=_RULES_REQUIRED_MESSAGE):
    return jsonify({
        'status': 'error',
        'message': message,
        'data': {'rules_required': True, 'rules_version': ASSESSMENT_RULES_VERSION},
    }), status_code


@interviewee_session_bp.route('/assessment/start', methods=['POST'])
def start_assessment_with_token():
    token = request.headers.get('X-Assessment-Token', '').strip()
    if not token:
        return jsonify({'status': 'error', 'message': 'Assessment token required'}), 403
    payload = request.get_json(silent=True)
    # The version of the rules the candidate accepted in the lobby. Resuming
    # sends none: the acceptance was recorded when the assessment started.
    rules_version = payload.get('rules_version') if isinstance(payload, dict) else None
    assessment = None
    try:
        assessment = get_assessment_by_token(token)
        if not assessment:
            return jsonify({'status': 'error', 'message': 'Invalid assessment link.'}), 404

        if assessment['status'] == 'completed':
            return jsonify({'status': 'error', 'message': 'This assessment has already been completed.'}), 400
        if assessment['status'] == 'cancelled':
            return jsonify({'status': 'error',
                            'message': 'This assessment has been cancelled. Please contact your recruiter.'}), 400
        if assessment.get('deadline_reached'):
            assessment_id = assessment.get('assessment_id')
            if assessment_id:
                finalize_assessment(assessment_id)
            return jsonify({
                'status': 'error',
                'message': 'This assessment has reached its time limit and was completed.',
            }), 409

        scheduled_dt = parse_client_datetime(assessment['scheduled_time'])
        current_dt = datetime.now(timezone.utc)
        minutes_diff = int((current_dt - scheduled_dt).total_seconds() / 60)

        if minutes_diff > START_WINDOW_MINUTES and assessment['status'] != 'in_progress':
            return jsonify({
                'status': 'error',
                'message': (
                    'The time to start this assessment has passed. '
                    'Please contact your recruiter to reschedule.'
                ),
                'data': {
                    'scheduled_time': str(assessment['scheduled_time']),
                    'minutes_away': abs(minutes_diff),
                    'expired': True,
                },
            }), 403
        if abs(minutes_diff) > START_WINDOW_MINUTES and assessment['status'] != 'in_progress':
            return jsonify({
                'status': 'error',
                'message': f'Assessment can only be started within ±30 minutes of scheduled time. Currently {abs(minutes_diff)} minutes away.',
                'data': {'scheduled_time': str(assessment['scheduled_time']), 'minutes_away': abs(minutes_diff)}
            }), 403

        if rules_version is not None and rules_version != ASSESSMENT_RULES_VERSION:
            return _rules_required(
                409,
                'The assessment rules have been updated. '
                'Reload this page to review them before you start.',
            )
        if rules_version is None and assessment['status'] == 'scheduled':
            return _rules_required(400)

        start_result = start_assessment_by_token(token, rules_version=rules_version)
        if not start_result:
            return jsonify({
                'status': 'error',
                'message': 'Assessment cannot be started. It may have been cancelled or already completed.'
            }), 409

        assessment_id = start_result['assessment_id']
        is_resume = start_result['is_resume']
        time_elapsed = 0
        stored_questions = None
        questions_loaded_from_assessment = False
        is_technical_role = True

        if is_resume:
            time_elapsed = get_assessment_time_elapsed(assessment_id)
            stored_questions = get_assessment_questions(assessment_id)
            if stored_questions:
                questions_loaded_from_assessment = True
                mcq_questions = stored_questions.get('mcq_questions', [])
                coding_problem = stored_questions.get('coding_problem', {})
                psychometric_scenarios = stored_questions.get('psychometric_scenarios', [])

        try:
            pre_generated, is_technical_role = _load_scheduled_configuration(
                assessment['id']
            )
            if not stored_questions and pre_generated:
                mcq_questions = pre_generated.get('mcq_questions', [])
                coding_problem = pre_generated.get('coding_problem')
                psychometric_scenarios = pre_generated.get(
                    'psychometric_scenarios', []
                )
                stored_questions = pre_generated
        except Exception as pre_err:
            logger.warning(f"Could not load pre-generated questions: {pre_err}")

        if not is_technical_role:
            coding_problem = None

        if stored_questions and not questions_loaded_from_assessment:
            save_assessment_questions(assessment_id, stored_questions)

        if not stored_questions:
            candidate = get_candidate_by_id(assessment['candidate_id'])
            candidate_skills = _extract_candidate_skills(candidate)
            applied_job_title, job_required_skills = _fetch_job_for_candidate(
                assessment['candidate_id'], start_result.get('job_id')
            )
            generated = generate_assessment_questions(
                candidate_skills=candidate_skills,
                job_skills=job_required_skills,
                job_title=applied_job_title,
                is_technical_role=is_technical_role,
            )
            mcq_questions = generated['mcq_questions']
            coding_problem = generated['coding_problem']
            psychometric_scenarios = generated['psychometric_scenarios']
            save_assessment_questions(assessment_id, generated)
            logger.info(f"Stored questions for assessment {assessment_id}")

        mcq_for_frontend = _strip_answers(mcq_questions)
        psychometric_scenarios = _strip_optimal_choice(psychometric_scenarios)
        remaining_seconds = max(0, ASSESSMENT_DURATION_SECONDS - time_elapsed)

        saved_mcq_answers, saved_psychometric_answers, saved_coding = {}, {}, None
        if is_resume:
            try:
                saved_mcq_answers = get_saved_mcq_answers(assessment_id)
                saved_psychometric_answers = get_saved_psychometric_answers(assessment_id)
                saved_coding = get_saved_coding_submission(assessment_id)
            except Exception as e:
                logger.warning(f"Failed to load saved answers: {str(e)}")

        return jsonify({'status': 'success',
                        'message': 'Assessment resumed successfully' if is_resume else 'Assessment started successfully',
                        'data': {
                            'assessment_id': assessment_id,
                            'candidate_id': assessment['candidate_id'],
                            'candidate_name': assessment['candidate_name'],
                            'proctoring_enabled': assessment['proctoring_enabled'],
                            'mcq_questions': mcq_for_frontend,
                            'coding_problem': _format_coding_problem(coding_problem),
                            'psychometric_scenarios': psychometric_scenarios,
                            'is_technical_role': is_technical_role,
                            'duration_minutes': ASSESSMENT_DURATION_SECONDS // 60,
                            'remaining_seconds': remaining_seconds,
                            'is_resume': is_resume,
                            'ai_generated': bool(not is_resume or not stored_questions),
                            'saved_mcq_answers': saved_mcq_answers,
                            'saved_psychometric_answers': saved_psychometric_answers,
                            'saved_coding': saved_coding
                        }}), 200

    except AssessmentRulesNotAccepted:
        return _rules_required(400)
    except AssessmentStateError as exc:
        if (
            'time limit' in str(exc).lower()
            and assessment
            and assessment.get('assessment_id')
        ):
            try:
                finalize_assessment(assessment['assessment_id'])
            except Exception:
                logger.exception(
                    "Failed to finalize expired assessment %s",
                    assessment['assessment_id'],
                )
        return jsonify({'status': 'error', 'message': str(exc)}), 409
    except Exception:
        logger.exception("Failed to start assessment for the supplied token")
        return jsonify({'status': 'error', 'message': 'Failed to start assessment'}), 500


# ============================================================================
#                             SHARED HELPERS
# ============================================================================

def _extract_candidate_skills(candidate):
    if not candidate:
        return []
    if candidate.get('skills') and isinstance(candidate['skills'], list):
        return [s.strip() for s in candidate['skills'] if isinstance(s, str) and s.strip()]
    skills_raw = candidate.get('parsed_skills')
    if not skills_raw:
        return []
    if isinstance(skills_raw, str):
        try:
            import json as _json
            parsed = _json.loads(skills_raw)
            if isinstance(parsed, list):
                return [s.strip() for s in parsed if isinstance(s, str) and s.strip()]
            return [s.strip() for s in skills_raw.replace('\n', ',').split(',') if s.strip()]
        except Exception:
            return [s.strip() for s in skills_raw.replace('\n', ',').split(',') if s.strip()]
    if isinstance(skills_raw, list):
        return [s.strip() for s in skills_raw if isinstance(s, str) and s.strip()]
    return []


def _fetch_job_for_candidate(candidate_id, job_id=None):
    applied_job_title, job_required_skills = "", []
    jconn = None
    try:
        jconn = get_connection()
        jcur = jconn.cursor()
        jcur.execute(
            """SELECT jd.title, jd.required_skills
               FROM candidates c
               JOIN job_descriptions jd
                 ON jd.id = COALESCE(%s, c.best_match_job_id)
               WHERE c.id = %s""",
            (job_id, candidate_id),
        )
        jrow = jcur.fetchone()
        if jrow:
            applied_job_title = jrow[0] or ""
            raw_skills = jrow[1]
            if isinstance(raw_skills, list):
                job_required_skills = [
                    str(skill).strip() for skill in raw_skills if str(skill).strip()
                ]
            elif raw_skills:
                import json as _json
                try:
                    parsed = _json.loads(raw_skills)
                except (TypeError, _json.JSONDecodeError):
                    parsed = None
                if isinstance(parsed, list):
                    job_required_skills = [
                        str(skill).strip() for skill in parsed if str(skill).strip()
                    ]
                else:
                    job_required_skills = [
                        skill.strip()
                        for skill in str(raw_skills).replace('\n', ',').split(',')
                        if skill.strip()
                    ]
    except Exception as e:
        logger.warning(f"Could not fetch applied job details: {e}")
    finally:
        if jconn:
            with contextlib.suppress(Exception):
                return_connection(jconn)
    return applied_job_title, job_required_skills


def _strip_optimal_choice(scenarios):
    return [{k: v for k, v in s.items() if k != 'optimal_choice'} for s in (scenarios or [])]


def _strip_answers(mcq_questions):
    return [{
        "id": q["id"], "question": q["question"], "options": q["options"],
        "time_limit": q.get("time_limit", 60),
        "category": q.get("category", "general"),
        "difficulty": q.get("difficulty", "medium")
    } for q in mcq_questions]


def _format_coding_problem(coding_problem):
    if not coding_problem:
        return None
    return {
        'id': coding_problem['id'], 'title': coding_problem['title'],
        'description': coding_problem['description'],
        'example': coding_problem.get('example', ''),
        'difficulty': coding_problem['difficulty'],
        'constraints': coding_problem.get('constraints', []),
        'hints': coding_problem.get('hints', []),
        'starter_code': normalize_starter_code(coding_problem.get('starter_code')),
        'test_cases': [tc for tc in coding_problem.get('test_cases', []) if not tc.get('is_hidden', False)]
    }
