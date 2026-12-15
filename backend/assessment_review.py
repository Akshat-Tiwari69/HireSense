"""Everything a reviewer reads before deciding on a finished assessment (#65).

Every multiple-choice question with the candidate's answer and the answer key,
every scenario with the candidate's choice and the best response, and the
submitted code with each test's result. It reveals the answer key and the
hidden tests, so only the hiring reviewer assigned to the assessment may read
it (see interviewer_routes), and never a candidate.

The section scores come from section_scores(), like every other view of a
result, so the review always agrees with the official score.
"""

import json

from psycopg2.extras import RealDictCursor

from assessment_db import (
    MAX_SCORED_TEST_CASES,
    SECTION_COUNT_COLUMNS,
    SECTION_COUNT_JOINS,
    section_scores_for_display,
    trusted_test_results,
)
from db_config import db_connection
from mcq_answers import OPTION_LETTERS, resolve_correct_index
from user_db import DatabaseError


class AssessmentNotFinished(Exception):
    """The candidate is still taking the assessment, so its answers are not final."""


def _snapshot(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _as_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_list(value):
    return value if isinstance(value, list) else []


def _shown(value):
    """A stored test input or expected value, as reviewers read it."""
    return value if isinstance(value, str) else json.dumps(value)


def _selected_option(selected, options):
    """The position of a stored MCQ answer: its letter, or, in old rows, its text."""
    if not isinstance(selected, str):
        return None
    answer = selected.strip()
    if answer.upper() in OPTION_LETTERS[: len(options)]:
        return OPTION_LETTERS.index(answer.upper())
    return options.index(answer) if answer in options else None


def _mcq_review(questions, responses):
    items = []
    for number, question in enumerate(_as_list(questions), start=1):
        if not isinstance(question, dict):
            continue
        question_id = _as_int(question.get('id'))
        options = [str(option) for option in _as_list(question.get('options'))[: len(OPTION_LETTERS)]]
        response = responses.get(question_id)
        items.append({
            'id': question_id,
            'number': number,
            'question': str(question.get('question') or ''),
            'options': options,
            'category': question.get('category'),
            'difficulty': question.get('difficulty'),
            'correct_option': resolve_correct_index(question),
            'answered': response is not None,
            'selected_option': (
                _selected_option(response['selected_answer'], options) if response else None
            ),
            # As graded when the answer was saved (and by any later re-grade).
            'is_correct': bool(response and response['is_correct'] is True),
            'time_spent_seconds': response['time_spent'] if response else None,
        })
    return items


def _scenario_review(scenarios, responses):
    items = []
    for number, scenario in enumerate(_as_list(scenarios), start=1):
        if not isinstance(scenario, dict):
            continue
        question_id = _as_int(scenario.get('id'))
        options = [str(option) for option in _as_list(scenario.get('options'))]
        response = responses.get(question_id)
        selected = _as_int(response['scenario_response']) if response else None
        if selected is not None and not 0 <= selected < len(options):
            selected = None
        items.append({
            'id': question_id,
            'number': number,
            'trait': str(scenario.get('trait') or 'general'),
            'scenario': str(scenario.get('scenario') or ''),
            'options': options,
            'best_option': _as_int(scenario.get('optimal_choice')),
            'answered': response is not None,
            'selected_option': selected,
            'score': response['score'] if response else None,
        })
    return items


def _tally(tests, hidden, recorded):
    group = [test for test in tests if test['hidden'] == hidden]
    return {
        'passed': sum(1 for test in group if test['passed']) if recorded else None,
        'total': len(group),
    }


def _coding_review(problem, submission):
    cases = _as_list(problem.get('test_cases'))[:MAX_SCORED_TEST_CASES]
    results = None
    if submission:
        results = trusted_test_results(
            submission['test_results'],
            submission['code'],
            submission['test_cases_passed'],
            submission['total_test_cases'],
        )
        if results is not None and len(results) != len(cases):
            results = None
    recorded = results is not None
    tests = []
    for index, case in enumerate(cases):
        case = case if isinstance(case, dict) else {}
        result = results[index] if recorded else {}
        tests.append({
            'number': index + 1,
            'hidden': bool(case.get('is_hidden', False)),
            'input': _shown(case.get('input', '')),
            'expected': _shown(case.get('expected', '')),
            'passed': (result.get('passed') is True) if recorded else None,
            'output': result.get('output'),
            'stdout': result.get('stdout'),
            'stderr': result.get('stderr'),
            'exit_code': result.get('exit_code'),
            'message': result.get('message'),
        })
    return {
        'problem': {
            'id': _as_int(problem.get('id')),
            'title': str(problem.get('title') or 'Coding problem'),
            'description': str(problem.get('description') or ''),
            'difficulty': problem.get('difficulty'),
        },
        'submitted': submission is not None,
        'language': submission['language'] if submission else None,
        'code': submission['code'] if submission else None,
        'submitted_at': submission['submitted_at'] if submission else None,
        # False for code saved before each test's result was kept.
        'results_recorded': recorded,
        'examples': _tally(tests, False, recorded),
        'hidden_tests': _tally(tests, True, recorded),
        'tests': tests,
    }


def load_assessment_review(assessment_id):
    """Return the review of a finished assessment, or None when it does not exist.

    Raises AssessmentNotFinished while the candidate is still taking it.
    """
    try:
        with db_connection() as conn:
            cursor = conn.cursor(cursor_factory=RealDictCursor)
            cursor.execute(
                f"""
                SELECT a.id, a.candidate_id, a.status, a.started_at, a.completed_at,
                       a.technical_score, a.psychometric_score, a.overall_score,
                       a.questions_data,
                       {SECTION_COUNT_COLUMNS}
                FROM assessments a
                LEFT JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
                {SECTION_COUNT_JOINS}
                WHERE a.id = %s
                """,
                (assessment_id,),
            )
            assessment = cursor.fetchone()
            if assessment is None:
                return None
            if assessment['status'] != 'completed':
                raise AssessmentNotFinished(assessment_id)

            cursor.execute(
                """
                SELECT question_id, selected_answer, is_correct, time_spent
                FROM mcq_responses WHERE assessment_id = %s
                """,
                (assessment_id,),
            )
            mcq_responses = {row['question_id']: row for row in cursor.fetchall()}
            cursor.execute(
                """
                SELECT question_id, score, scenario_response
                FROM psychometric_responses WHERE assessment_id = %s
                """,
                (assessment_id,),
            )
            scenario_responses = {row['question_id']: row for row in cursor.fetchall()}

            questions = _snapshot(assessment['questions_data'])
            problem = questions.get('coding_problem')
            is_technical_role = bool(assessment['is_technical_role'])
            coding = None
            if is_technical_role and isinstance(problem, dict):
                cursor.execute(
                    """
                    SELECT language, code, test_cases_passed, total_test_cases,
                           submitted_at, test_results
                    FROM coding_submissions
                    WHERE assessment_id = %s
                    ORDER BY (problem_id = %s) DESC, submitted_at DESC, id DESC
                    LIMIT 1
                    """,
                    (assessment_id, _as_int(problem.get('id'))),
                )
                coding = _coding_review(problem, cursor.fetchone())
    except AssessmentNotFinished:
        raise
    except Exception as exc:
        raise DatabaseError(f"Error loading the review of assessment {assessment_id}") from exc

    return {
        'assessment_id': assessment['id'],
        'candidate_id': assessment['candidate_id'],
        'status': assessment['status'],
        'started_at': assessment['started_at'],
        'completed_at': assessment['completed_at'],
        'is_technical_role': is_technical_role,
        'technical_score': assessment['technical_score'],
        'psychometric_score': assessment['psychometric_score'],
        'overall_score': assessment['overall_score'],
        'sections': section_scores_for_display(assessment),
        'mcq': _mcq_review(questions.get('mcq_questions'), mcq_responses),
        'psychometric': _scenario_review(questions.get('psychometric_scenarios'), scenario_responses),
        'coding': coding,
    }
