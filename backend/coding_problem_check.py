"""Check an AI-written coding problem by running it before a candidate sees it.

A model can write a wrong expected answer, or starter code that does not even
load. Either one fails a correct solution. The generator therefore asks for a
reference solution too, and this module runs that solution on the same runner
and through the same harness that score candidates. Only test cases the
solution agrees with are kept. The solution is never stored or sent anywhere.
"""

from __future__ import annotations

import logging

from code_runner_config import code_runner_enabled
from questions_bank import get_starter_function_name

logger = logging.getLogger(__name__)

MIN_TEST_CASES = 3


class ProblemRejected(ValueError):
    """The problem's own solution and test cases do not hold together."""


def _passing_cases(language, starter, solution, test_cases):
    """Indexes of the cases the solution passes, or None if the language is unusable."""
    from interviewee_answers import _evaluate_server_side, _score_case

    name = get_starter_function_name(starter, language)
    if not name or get_starter_function_name(solution, language) != name:
        return None
    # An unfinished starter returns nothing, but it must load and accept the input.
    if _score_case(starter, language, test_cases[0], name)["exit_code"] != 0:
        return None
    _passed, _total, results = _evaluate_server_side(
        solution, language, test_cases, {language: starter}
    )
    passing = {index for index, result in enumerate(results) if result["passed"]}
    # A solution that fails most cases is itself the likelier mistake.
    return passing if len(passing) * 2 > len(test_cases) else None


def verified_problem(problem: dict, solutions: object) -> dict:
    """Return the problem with only proven test cases and languages.

    Raises ProblemRejected when too little is left, and
    CodeEvaluationUnavailable when the runner cannot answer. Where code
    execution is switched off nothing can be checked (and coding assessments
    cannot be scheduled), so the problem is returned as it is.
    """
    if not code_runner_enabled():
        return problem
    solutions = solutions if isinstance(solutions, dict) else {}
    test_cases = problem["test_cases"]
    passing = {}
    for language, starter in problem["starter_code"].items():
        solution = solutions.get(language)
        if isinstance(solution, str) and solution.strip():
            cases = _passing_cases(language, starter, solution, test_cases)
            if cases is not None:
                passing[language] = cases
    if not passing:
        raise ProblemRejected("no reference solution passes the test cases")

    agreed = set.intersection(*passing.values())
    kept = [case for index, case in enumerate(test_cases) if index in agreed]
    hidden = sum(case["is_hidden"] for case in kept)
    if len(kept) < MIN_TEST_CASES or not 0 < hidden < len(kept):
        raise ProblemRejected("too few test cases match the reference solution")
    if len(kept) < len(test_cases):
        logger.info("Dropped %s unproven coding test cases", len(test_cases) - len(kept))
    return {
        **problem,
        "starter_code": {
            language: source
            for language, source in problem["starter_code"].items()
            if language in passing
        },
        "test_cases": kept,
    }
