"""
Interviewee answer routes — submitting responses and completing assessments.
"""

import http.client
import logging
import json as _json
import math
import re
import time
import urllib.error
import urllib.request
from flask import Blueprint, request, jsonify

from assessment_db import (
    MAX_SCORED_TEST_CASES,
    AssessmentStateError,
    finalize_assessment,
    get_assessment_by_id,
    get_assessment_questions,
    save_code_draft,
    save_mcq_response,
    save_coding_submission,
    save_psychometric_response,
    verify_assessment_access_token,
    get_assessment_by_token,
)
from code_harness import build_wrapper, outputs_match, split_output
from code_runner_config import code_runner_enabled, code_runner_endpoint
from code_runner_turns import RunnerTurnBusy, runner_turn
from demo_mode import demo_mode_enabled
from mcq_answers import resolve_correct_letter
from questions_bank import get_starter_function_name, normalize_starter_code
from public_errors import InputError, public_message
from websocket_server import announce_assessment_ended


def _check_assessment_token(
    assessment_id: int,
    *,
    allow_expired: bool = False,
    allow_completed: bool = False,
):
    """Return a 403 response if the X-Assessment-Token header is missing or invalid, else None."""
    token = request.headers.get('X-Assessment-Token', '')
    if not verify_assessment_access_token(
        token,
        assessment_id,
        allow_expired=allow_expired,
        allow_completed=allow_completed,
    ):
        return jsonify({'status': 'error', 'message': 'Invalid or missing assessment token'}), 403
    return None

logger = logging.getLogger(__name__)
_monotonic = time.monotonic  # replaced in tests

interviewee_answers_bp = Blueprint('interviewee_answers', __name__)


class CodeEvaluationUnavailable(RuntimeError):
    """Raised when a coding answer cannot be scored reliably."""


def _positive_integer(value, field_name):
    if isinstance(value, bool):
        raise InputError(f"{field_name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise InputError(f"{field_name} must be an integer") from exc
    if parsed <= 0:
        raise InputError(f"{field_name} must be greater than zero")
    return parsed


def _non_negative_integer(value, field_name):
    if isinstance(value, bool):
        raise InputError(f"{field_name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise InputError(f"{field_name} must be an integer") from exc
    if parsed < 0:
        raise InputError(f"{field_name} cannot be negative")
    return parsed


def _find_question(question_id, questions):
    for question in questions or []:
        try:
            stored_id = int(question.get('id'))
        except (AttributeError, TypeError, ValueError):
            continue
        if stored_id == question_id:
            return question
    return None


def _psychometric_option_score(selected_option, optimal_choice):
    """Score categorical options without inventing meaning from their order."""
    try:
        optimal_index = int(optimal_choice)
    except (TypeError, ValueError) as exc:
        raise InputError("Psychometric scoring data is invalid") from exc
    # psychometric_responses.score is constrained to the 1-10 scale; 0 is rejected.
    return 10 if selected_option == optimal_index else 1


@interviewee_answers_bp.route('/assessment/<int:assessment_id>/submit-answer', methods=['POST'])
def submit_answer(assessment_id):
    try:
        err = _check_assessment_token(assessment_id)
        if err:
            return err

        # Guard: assessment must exist and be active
        assessment = get_assessment_by_id(assessment_id)
        if not assessment:
            return jsonify({'status': 'error', 'message': 'Assessment not found'}), 404
        if assessment.get('status') not in ('started', 'in_progress'):
            return jsonify({'status': 'error', 'message': 'Assessment is not active'}), 400

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'status': 'error', 'message': 'A JSON request body is required'}), 400
        answer_type = data.get('type')

        if answer_type == 'mcq':
            question_id = _positive_integer(data.get('questionId'), 'questionId')
            selected = str(data.get('answer', '')).strip().upper()
            if selected not in ('A', 'B', 'C', 'D'):
                return jsonify({
                    'status': 'error',
                    'message': 'answer must be one of A, B, C, or D'
                }), 400
            time_spent = _non_negative_integer(data.get('timeSpent', 0), 'timeSpent')

            stored_questions = get_assessment_questions(assessment_id)
            questions = stored_questions.get('mcq_questions', []) if stored_questions else []
            if not questions:
                return jsonify({
                    'status': 'error',
                    'message': 'Assessment questions are unavailable; please reload the assessment'
                }), 409

            correct_answer = _resolve_correct_answer(question_id, questions)
            if correct_answer is None:
                return jsonify({'status': 'error', 'message': 'Unknown MCQ question'}), 400
            is_correct = selected == correct_answer

            save_mcq_response(
                assessment_id=assessment_id, question_id=question_id,
                selected_answer=selected, is_correct=is_correct, time_spent=time_spent
            )
            return jsonify({'status': 'success', 'message': 'MCQ answer saved'}), 200

        elif answer_type == 'coding':
            if not code_runner_enabled():
                return jsonify({
                    'status': 'error',
                    'message': 'Coding assessments are temporarily unavailable.',
                }), 503
            submitted_code = data.get('code', '')
            language = str(data.get('language', 'python')).strip().lower()
            if language not in _LANG_RUNTIME:
                return jsonify({'status': 'error', 'message': 'Unsupported coding language'}), 400
            if not isinstance(submitted_code, str) or not submitted_code.strip():
                return jsonify({'status': 'error', 'message': 'code is required'}), 400
            if len(submitted_code) > 100_000:
                return jsonify({'status': 'error', 'message': 'code exceeds 100,000 characters'}), 413

            # Look up stored problem to get server-authoritative test cases and
            # starter code (needed to extract the function name for the harness).
            stored_q = get_assessment_questions(assessment_id)
            coding_problem = stored_q.get('coding_problem') if stored_q else None
            if not coding_problem:
                return jsonify({'status': 'error', 'message': 'No coding problem is assigned'}), 400
            problem_id = _positive_integer(data.get('questionId'), 'questionId')
            expected_problem_id = _positive_integer(coding_problem.get('id'), 'coding problem id')
            if problem_id != expected_problem_id:
                return jsonify({'status': 'error', 'message': 'Unknown coding problem'}), 400
            test_cases = coding_problem.get('test_cases', []) if coding_problem else []
            starter_map = normalize_starter_code(coding_problem.get('starter_code'))
            if language not in starter_map:
                return jsonify({
                    'status': 'error',
                    'message': 'Language is not available for this coding problem',
                }), 400
            if not isinstance(test_cases, list) or not test_cases:
                return jsonify({
                    'status': 'error',
                    'message': 'Coding test cases are unavailable; please contact support',
                }), 409

            received_at = _monotonic()
            try:
                with runner_turn(
                    _runner_turn_keys(assessment_id),
                    wait_seconds=SUBMISSION_TURN_WAIT_SECONDS,
                ):
                    tests_passed, total_tests, case_results = _evaluate_server_side(
                        submitted_code, language, test_cases, starter_map
                    )
            except RunnerTurnBusy:
                return jsonify({
                    'status': 'error',
                    'message': (
                        'Your previous code is still running. '
                        'Your solution was not saved; please retry in a moment.'
                    ),
                }), 429
            except Exception as eval_err:
                logger.warning(
                    "[CODE EVAL] Submission was not scored (%s)",
                    type(eval_err).__name__,
                )
                return jsonify({
                    'status': 'error',
                    'message': (
                        'Coding evaluation is temporarily unavailable. '
                        'Your solution was not saved; please retry.'
                    ),
                }), 503

            save_coding_submission(
                assessment_id=assessment_id,
                problem_id=problem_id,
                language=language,
                code=submitted_code,
                test_cases_passed=tests_passed,
                total_test_cases=total_tests,
                test_results=case_results,
                # A solution sent before the time limit still counts when
                # scoring it ends after the limit.
                scoring_seconds=math.ceil(_monotonic() - received_at),
            )
            return jsonify({'status': 'success', 'message': 'Coding solution saved'}), 200

        elif answer_type == 'psychometric':
            selected_option = _non_negative_integer(
                data.get('selectedOption'), 'selectedOption'
            )
            question_id = _positive_integer(data.get('questionId'), 'questionId')
            scenario_response = str(selected_option)

            # Calculate score server-side from stored scenarios (never trust client score)
            trait = None
            score = None
            stored_q = get_assessment_questions(assessment_id)
            scenarios = stored_q.get('psychometric_scenarios', []) if stored_q else []
            scenario = _find_question(question_id, scenarios)
            if not scenario:
                return jsonify({'status': 'error', 'message': 'Unknown psychometric question'}), 400
            options = scenario.get('options') or []
            if selected_option >= len(options):
                return jsonify({'status': 'error', 'message': 'selectedOption is out of range'}), 400
            trait = str(scenario.get('trait') or 'general').strip()
            optimal = scenario.get('optimal_choice')
            if optimal is None:
                return jsonify({
                    'status': 'error',
                    'message': 'Psychometric scoring data is unavailable'
                }), 409
            score = _psychometric_option_score(selected_option, optimal)

            save_psychometric_response(
                assessment_id=assessment_id,
                question_id=question_id,
                trait=trait,
                score=score,
                scenario_response=scenario_response
            )
            return jsonify({'status': 'success', 'message': 'Psychometric response saved'}), 200

        return jsonify({'status': 'error', 'message': 'Invalid answer type'}), 400

    except AssessmentStateError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 409
    except (TypeError, ValueError) as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 400
    except Exception:
        logger.exception("Failed to save answer for assessment %s", assessment_id)
        return jsonify({'status': 'error', 'message': 'Failed to save answer'}), 500


@interviewee_answers_bp.route('/assessment/<int:assessment_id>/code-draft', methods=['PUT'])
def keep_code_draft(assessment_id):
    """Keep unsaved code so the candidate can go on from another device. Never scored."""
    try:
        err = _check_assessment_token(assessment_id)
        if err:
            return err
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'status': 'error', 'message': 'A JSON request body is required'}), 400
        code, language = data.get('code'), data.get('language')
        if not isinstance(code, str) or '\x00' in code:
            return jsonify({'status': 'error', 'message': 'code must be text'}), 400
        if len(code) > 100_000:
            return jsonify({'status': 'error', 'message': 'code exceeds 100,000 characters'}), 413
        problem_id = _positive_integer(data.get('problem_id'), 'problem_id')

        stored = get_assessment_questions(assessment_id)
        coding_problem = stored.get('coding_problem') if stored else None
        if not coding_problem:
            return jsonify({'status': 'error', 'message': 'No coding problem is assigned'}), 400
        if problem_id != _positive_integer(coding_problem.get('id'), 'coding problem id'):
            return jsonify({'status': 'error', 'message': 'Unknown coding problem'}), 400
        if (
            not isinstance(language, str)
            or language not in _LANG_RUNTIME
            or language not in normalize_starter_code(coding_problem.get('starter_code'))
        ):
            return jsonify({
                'status': 'error',
                'message': 'Language is not available for this coding problem',
            }), 400

        save_code_draft(assessment_id, problem_id, language, code)
        return jsonify({'status': 'success'}), 200
    except AssessmentStateError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 409
    except ValueError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 400
    except Exception:
        logger.exception("Failed to keep a coding draft for assessment %s", assessment_id)
        return jsonify({'status': 'error', 'message': 'Failed to keep the draft'}), 500


@interviewee_answers_bp.route('/assessment/<int:assessment_id>/complete', methods=['POST'])
def complete_assessment(assessment_id):
    try:
        err = _check_assessment_token(
            assessment_id,
            allow_expired=True,
            allow_completed=True,
        )
        if err:
            return err

        result = finalize_assessment(assessment_id)
        announce_assessment_ended(assessment_id)
        logger.info(
            "Assessment %s completed with overall score %.2f",
            assessment_id,
            result['scores']['overall'],
        )

        return jsonify({
            'status': 'success',
            'message': 'Assessment completed successfully',
            'data': {
                'assessment_id': result['assessment_id'],
                'status': 'completed',
            },
        }), 200

    except AssessmentStateError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 409
    except Exception as e:
        logger.error(f"Assessment {assessment_id}: FAILED to complete — {str(e)}", exc_info=True)
        return jsonify({'status': 'error', 'message': 'Failed to complete assessment'}), 500


@interviewee_answers_bp.route('/run-code', methods=['POST'])
def run_code():
    """
    Run one visible example from the candidate's assigned coding problem.

    The server supplies the test input and wrapper. This prevents the endpoint
    from becoming an unrelated general-purpose execution proxy and ensures a
    hidden test can never be selected by index.
    """
    token = request.headers.get('X-Assessment-Token', '')
    if not token:
        return jsonify({'status': 'error', 'message': 'Assessment token required'}), 403
    assessment_record = get_assessment_by_token(token)
    if not assessment_record or assessment_record.get('status') not in ('in_progress',):
        return jsonify({'status': 'error', 'message': 'Invalid or inactive assessment token'}), 403
    if assessment_record.get('deadline_reached'):
        return jsonify({
            'status': 'error',
            'message': (
                'Assessment time limit has expired after '
                f'{assessment_record["duration_seconds"] // 60} minutes'
            ),
        }), 409
    if not code_runner_enabled():
        return jsonify({
            'status': 'error',
            'message': 'Coding assessments are temporarily unavailable.',
        }), 503

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'status': 'error', 'message': 'A JSON object is required'}), 400
    language = data.get('language')
    code = data.get('code', '')

    if not isinstance(language, str) or language not in _LANG_RUNTIME:
        return jsonify({'status': 'error', 'message': 'Unsupported language'}), 400
    if not isinstance(code, str) or not code.strip():
        return jsonify({'status': 'error', 'message': 'language and code are required'}), 400
    if len(code) > 100_000:
        return jsonify({'status': 'error', 'message': 'Code exceeds the 100 KB limit'}), 400

    try:
        problem_id = _positive_integer(data.get('problem_id'), 'problem_id')
        test_case_index = _non_negative_integer(
            data.get('test_case_index'), 'test_case_index'
        )
    except ValueError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 400

    assessment_id = assessment_record.get('assessment_id')
    stored_questions = get_assessment_questions(assessment_id) if assessment_id else None
    coding_problem = stored_questions.get('coding_problem') if stored_questions else None
    if not coding_problem:
        return jsonify({'status': 'error', 'message': 'No coding problem is assigned'}), 400
    try:
        assigned_problem_id = _positive_integer(
            coding_problem.get('id'), 'assigned coding problem id'
        )
    except ValueError:
        return jsonify({'status': 'error', 'message': 'Assigned coding problem is invalid'}), 409
    if problem_id != assigned_problem_id:
        return jsonify({'status': 'error', 'message': 'Unknown coding problem'}), 400

    visible_cases = [
        test_case for test_case in coding_problem.get('test_cases', [])
        if isinstance(test_case, dict) and not test_case.get('is_hidden', False)
    ]
    if test_case_index >= len(visible_cases):
        return jsonify({'status': 'error', 'message': 'Unknown visible test case'}), 400
    test_case = visible_cases[test_case_index]
    starter_map = normalize_starter_code(coding_problem.get('starter_code'))
    func_name = get_starter_function_name(starter_map.get(language, ''), language)
    if not func_name:
        return jsonify({
            'status': 'error',
            'message': 'This problem cannot be previewed in the selected language',
        }), 400
    wrapped_code = build_wrapper(
        code,
        language,
        str(test_case.get('input', '')),
        func_name,
    )
    if not wrapped_code or len(wrapped_code) > 120_000:
        return jsonify({'status': 'error', 'message': 'Unable to prepare code preview'}), 400

    try:
        with runner_turn(_runner_turn_keys(assessment_id)):
            run = _call_runner(wrapped_code, language)
    except RunnerTurnBusy:
        return jsonify({
            'status': 'error',
            'message': 'Your previous run is still going. Try again when it finishes.',
        }), 429
    except CodeRunnerBusy:
        logger.warning("[CODE EXEC] The code runner had no free slot")
        return jsonify({
            'status': 'error',
            'message': 'The code runner is busy. Please try again in a moment.',
        }), 503
    except Exception:
        logger.warning("[CODE EXEC] Code runner request failed", exc_info=True)
        return jsonify({'status': 'error', 'message': 'Code execution service unavailable'}), 503

    printed, returned = split_output(str(run.get('stdout') or ''))
    stderr = str(run.get('stderr') or '').strip()
    exit_code = run.get('code')
    expected = str(test_case.get('expected', '')).strip()
    passed = (
        exit_code == 0
        and not _stopped_at_limit(run)
        and outputs_match(returned, expected)
    )
    logger.info("[CODE EXEC] assessment=%s lang=%s exit=%s", assessment_id, language, exit_code)
    return jsonify({
        'status': 'success',
        'data': {
            # What the candidate printed, without the harness's result line.
            'stdout': printed,
            # The function's return value as JSON, or None if it never returned.
            'output': returned,
            'stderr': stderr,
            'exit_code': exit_code,
            # Why the runner stopped the program (for example a time limit), if it did.
            'message': _limit_message(run),
            'expected': expected,
            'passed': passed,
        },
    }), 200


# ============================================================================
#                     SERVER-SIDE CODE EVALUATION
# ============================================================================

_PISTON_URL = code_runner_endpoint()

_LANG_RUNTIME = {
    'python': ('python', '*'),
    'javascript': ('javascript', '*'),
}

_LANG_FILE_EXTENSIONS = {
    'python': 'py',
    'javascript': 'js',
}

# The runner waits up to 15 s for a free slot and then runs a program for at
# most 3 s, so a request is only abandoned when the runner is truly stuck.
RUNNER_REQUEST_TIMEOUT_SECONDS = 20
# Scoring runs the test cases one after another. Ten cases that each hit the
# 3 s limit take about 35 s; the budget leaves room for waiting on a slot.
EVALUATION_BUDGET_SECONDS = 90
# A submission waits for the candidate's own run or earlier save to finish.
SUBMISSION_TURN_WAIT_SECONDS = 30
_MAX_RUNNER_RESPONSE_BYTES = 1_000_000
# Each stream of a test's output (returned value, printed text, errors) is cut
# to this many characters before it is stored for reviewers (#65).
REVIEW_OUTPUT_CHARS = 2_000
# Piston statuses for a program stopped at a limit: time, stdout or stderr
# length, or a signal. These are the candidate's failures, not outages.
_CANDIDATE_LIMIT_STATUSES = {'TO', 'OL', 'EL', 'SG'}


class CodeRunnerBusy(CodeEvaluationUnavailable):
    """The runner had no free slot in time (it answered 503)."""


def _runner_turn_keys(assessment_id):
    """One runner call at a time per candidate, and per visitor in the public demo.

    Demo visitors can create assessments of their own, so there the turn also
    follows the client address. Real candidates can share an address (a
    campus or office network), so production uses the assessment alone.
    """
    keys = [('assessment', int(assessment_id))]
    if demo_mode_enabled():
        keys.append(('client', request.remote_addr or 'unknown'))
    return keys


def _call_runner(wrapped_code: str, language: str) -> dict:
    """Run one program on the code runner and return Piston's ``run`` object."""
    runtime, version = _LANG_RUNTIME[language]
    payload = _json.dumps({
        'language': runtime,
        'version': version,
        'files': [{
            'name': f'main.{_LANG_FILE_EXTENSIONS[language]}',
            'content': wrapped_code,
        }],
        'compile_timeout': 10_000,
        'run_timeout': 3_000,
        'compile_cpu_time': 10_000,
        'run_cpu_time': 3_000,
        'compile_memory_limit': 256 * 1024 * 1024,
        'run_memory_limit': 256 * 1024 * 1024,
    }).encode('utf-8')
    req = urllib.request.Request(
        _PISTON_URL, data=payload,
        headers={'Content-Type': 'application/json'}, method='POST'
    )
    try:
        with urllib.request.urlopen(req, timeout=RUNNER_REQUEST_TIMEOUT_SECONDS) as resp:
            response_body = resp.read(_MAX_RUNNER_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 503:
            raise CodeRunnerBusy('The code runner is busy') from exc
        raise CodeEvaluationUnavailable('Coding evaluation service is unavailable') from exc
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException) as exc:
        raise CodeEvaluationUnavailable('Coding evaluation service is unavailable') from exc
    if len(response_body) > _MAX_RUNNER_RESPONSE_BYTES:
        # Only a program printing without end makes a response this large.
        return {
            'stdout': '', 'stderr': '', 'code': None, 'signal': None,
            'status': 'OL', 'message': 'Output limit exceeded',
        }
    try:
        result = _json.loads(response_body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise CodeEvaluationUnavailable('Coding evaluation service is unavailable') from exc
    run = result.get('run') if isinstance(result, dict) else None
    if not isinstance(run, dict) or run.get('status') == 'XX':
        raise CodeEvaluationUnavailable('Coding evaluation service is unavailable')
    return run


def _stopped_at_limit(run: dict) -> bool:
    """Return whether the runner stopped the program at a time, memory or output limit."""
    if run.get('status') in _CANDIDATE_LIMIT_STATUSES:
        return True
    # Piston reports a program it killed with a signal and no exit code.
    signal_name = run.get('signal')
    return run.get('code') is None and isinstance(signal_name, str) and bool(signal_name)


def _limit_message(run: dict) -> str | None:
    """Return the runner's explanation of how a program ended, if it gave one."""
    message = run.get('message')
    if isinstance(message, str) and message.strip():
        return message.strip()[:200]
    if _stopped_at_limit(run):
        signal_name = run.get('signal')
        if isinstance(signal_name, str) and signal_name:
            return f'Stopped by {signal_name[:20]} (a time or memory limit)'
        return 'Stopped at a time or output limit'
    return None


def _run_case(wrapped_code: str, language: str) -> dict:
    """Run one test case, distinguishing outages from candidate failures.

    Returns how the program ended: ``finished`` is true when it exited with
    code 0 within every limit, and ``stdout``, ``stderr``, ``exit_code`` and
    ``message`` (the runner's reason for stopping it) describe the run. Raises
    CodeEvaluationUnavailable when the runner cannot give a trustworthy answer.
    """
    if (
        not isinstance(wrapped_code, str)
        or len(wrapped_code) > 120_000
        or language not in _LANG_RUNTIME
    ):
        return _unrun_case('The test could not be prepared for this code')
    run = _call_runner(wrapped_code, language)
    stdout = run.get('stdout')
    stderr = run.get('stderr') if isinstance(run.get('stderr'), str) else ''
    exit_code = run.get('code') if isinstance(run.get('code'), int) else None
    if _stopped_at_limit(run):
        finished = False
    elif exit_code is None:
        raise CodeEvaluationUnavailable('Coding evaluation service is unavailable')
    elif exit_code != 0:
        finished = False
    elif not isinstance(stdout, str):
        raise CodeEvaluationUnavailable('Coding evaluation service is unavailable')
    else:
        finished = True
    return {
        'finished': finished,
        'stdout': stdout.strip() if isinstance(stdout, str) else '',
        'stderr': stderr.strip(),
        'exit_code': exit_code,
        'message': _limit_message(run),
    }


def _unrun_case(message: str) -> dict:
    return {'finished': False, 'stdout': '', 'stderr': '', 'exit_code': None, 'message': message}


# The runner's working directory in tracebacks and stack traces, before the
# program's file name: "/tmp/hiresense-runner-x/1f2e/main.py" reads "main.py".
# The candidate's code chooses this text, so each step takes one pass over it.
_PATH_TEXT = re.compile(r'[^\s"\'():]+')
_PROGRAM_FILE = re.compile(r'/main\.(?:py|js)\b')


def _without_folder(match: re.Match) -> str:
    text = match.group()
    folder_start = text.find('/')
    program_start = max((found.start() for found in _PROGRAM_FILE.finditer(text)), default=-1)
    if program_start < folder_start + 2:
        return text
    return text[:folder_start] + text[program_start + 1:]


def _tidy_errors(stderr: str) -> str:
    return _PATH_TEXT.sub(_without_folder, stderr)


def _clip_output(text) -> str:
    """Cut one stream of a test's output to what is kept for reviewers."""
    text = str(text or '')
    if len(text) <= REVIEW_OUTPUT_CHARS:
        return text
    return f'{text[:REVIEW_OUTPUT_CHARS]}\n[Cut at {REVIEW_OUTPUT_CHARS:,} characters]'


def _score_case(code: str, language: str, test_case: object, func_name: str) -> dict:
    """Run one stored test case and describe its result for reviewers."""
    hidden = isinstance(test_case, dict) and bool(test_case.get('is_hidden', False))
    if not isinstance(test_case, dict):
        run = _unrun_case('This test case is not valid')
    else:
        wrapper = build_wrapper(code, language, test_case.get('input', ''), func_name)
        run = _run_case(wrapper, language) if wrapper else _unrun_case(
            'The test could not be prepared for this code'
        )
    printed, returned = split_output(run['stdout'])
    expected = test_case.get('expected', '') if isinstance(test_case, dict) else ''
    passed = run['finished'] and outputs_match(returned, expected)
    return {
        'passed': bool(passed),
        'hidden': hidden,
        # The function's return value as JSON, or None if it never returned.
        'output': None if returned is None else _clip_output(returned),
        # What the code printed, without the harness's result line.
        'stdout': _clip_output(printed),
        'stderr': _clip_output(_tidy_errors(run['stderr'])),
        'exit_code': run['exit_code'],
        'message': run['message'],
    }


def _evaluate_server_side(code: str, language: str, test_cases: list, starter_map: dict):
    """
    Run code against ALL stored test cases (visible + hidden) on the runner.
    Hidden cases are stripped from API responses to the frontend but must be
    included in scoring so candidates cannot hard-code visible examples.
    Cases run one at a time, so one candidate never holds more than one of
    the runner's slots.
    Returns (tests_passed, total_cases, case_results), where case_results
    describes each scored case in order, for reviewers.
    Raises when evaluation infrastructure cannot produce a trustworthy score.
    """
    all_cases = test_cases[:MAX_SCORED_TEST_CASES] if isinstance(test_cases, list) else []
    if not all_cases:
        return 0, 0, []

    normalized_starters = normalize_starter_code(starter_map)
    func_name = get_starter_function_name(normalized_starters.get(language, ''), language)
    if not func_name:
        raise CodeEvaluationUnavailable(
            f'Coding evaluation configuration is unavailable for {language!r}'
        )

    deadline = _monotonic() + EVALUATION_BUDGET_SECONDS
    case_results = []
    for test_case in all_cases:
        if _monotonic() >= deadline:
            logger.warning("[CODE EVAL] Timed out before every test case completed")
            raise CodeEvaluationUnavailable('Coding evaluation service timed out')
        case_results.append(_score_case(code, language, test_case, func_name))

    passed = sum(1 for result in case_results if result['passed'])
    logger.info(f"[CODE EVAL] Server-side result: {passed}/{len(all_cases)}")
    return passed, len(all_cases), case_results


def _resolve_correct_answer(question_id_int, questions):
    """Return the correct option letter (A-D) for a stored MCQ, or None."""
    return resolve_correct_letter(_find_question(question_id_int, questions))
