"""Staff must see the section scores behind the official result (issue #64)."""

import pytest

import assessment_db
import interviewee_answers
from code_harness import RESULT_MARKER


def _sections(**overrides):
    counts = {
        "is_technical_role": True,
        "mcq_assigned": 10,
        "mcq_answered": 10,
        "mcq_correct": 10,
        "coding_cases": 10,
        "coding_submissions": 1,
        "coding_passed": 10,
    }
    counts.update(overrides)
    return assessment_db.section_scores(**counts)


def test_unanswered_questions_count_against_the_mcq_score():
    sections = _sections(mcq_answered=2, mcq_correct=2)

    assert sections["mcq_score"] == 20.0
    assert sections["mcq_correct"] == 2
    assert sections["mcq_answered"] == 2
    assert sections["mcq_total"] == 10


def test_unsubmitted_code_scores_zero_over_the_assigned_tests():
    sections = _sections(coding_submissions=0, coding_passed=0)

    assert sections["coding_score"] == 0.0
    assert sections["coding_submitted"] is False
    assert sections["coding_tests_passed"] == 0
    assert sections["coding_tests_total"] == 10


def test_coding_counts_only_the_test_cases_that_evaluation_runs():
    sections = _sections(coding_cases=12, coding_passed=10)

    assert sections["coding_tests_total"] == assessment_db.MAX_SCORED_TEST_CASES
    assert sections["coding_score"] == 100.0


def test_evaluation_runs_at_most_the_scored_test_cases(monkeypatch):
    ran = []

    def run_one(wrapper, language):
        ran.append(wrapper)
        return {"stdout": f"{RESULT_MARKER}4\n", "stderr": "", "code": 0,
                "signal": None, "status": None}

    monkeypatch.setattr(interviewee_answers, "_call_runner", run_one)
    cases = [{"input": "2, 2", "expected": "4"} for _index in range(12)]

    passed, total, _cases = interviewee_answers._evaluate_server_side(
        "def add(a, b):\n    return a + b\n",
        "python",
        cases,
        {"python": "def add(a, b):\n    pass\n"},
    )

    assert total == assessment_db.MAX_SCORED_TEST_CASES
    assert len(ran) == assessment_db.MAX_SCORED_TEST_CASES
    assert passed == total


def test_sections_that_were_not_assigned_have_no_score():
    sections = _sections(
        is_technical_role=False,
        mcq_assigned=0,
        mcq_answered=0,
        mcq_correct=0,
    )

    assert sections["mcq_score"] is None
    assert sections["mcq_total"] == 0
    assert sections["coding_score"] is None
    assert sections["coding_tests_passed"] is None
    assert sections["coding_tests_total"] is None
    assert sections["coding_submitted"] is None


def test_a_technical_problem_without_test_cases_is_not_scored():
    sections = _sections(coding_cases=0, coding_submissions=0, coding_passed=0)

    assert sections["coding_score"] is None


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            {"mcq_answered": 14, "mcq_correct": 12, "coding_passed": 15},
            (100.0, 10, 10, 100.0, 10),
        ),
        (
            {"mcq_answered": None, "mcq_correct": -3, "coding_passed": None},
            (0.0, 0, 0, 0.0, 0),
        ),
    ],
)
def test_counts_stay_within_what_was_assigned(overrides, expected):
    sections = _sections(**overrides)

    assert (
        sections["mcq_score"],
        sections["mcq_correct"],
        sections["mcq_answered"],
        sections["coding_score"],
        sections["coding_tests_passed"],
    ) == expected


def test_display_rounds_scores_to_two_places():
    sections = assessment_db.section_scores_for_display({
        "is_technical_role": True,
        "mcq_assigned": 3,
        "mcq_answered": 3,
        "mcq_correct": 2,
        "coding_cases": 3,
        "coding_submissions": 1,
        "coding_passed": 1,
    })

    assert sections["mcq_score"] == 66.67
    assert sections["coding_score"] == 33.33


def test_every_staff_view_reads_the_shared_section_counts():
    import proctor_routes

    assert assessment_db.SECTION_COUNT_COLUMNS in proctor_routes.COMPLETED_ASSESSMENTS_SQL
    assert assessment_db.SECTION_COUNT_JOINS in proctor_routes.COMPLETED_ASSESSMENTS_SQL
    for field in assessment_db.SECTION_COUNT_FIELDS:
        assert f" AS {field}" in assessment_db.SECTION_COUNT_COLUMNS
