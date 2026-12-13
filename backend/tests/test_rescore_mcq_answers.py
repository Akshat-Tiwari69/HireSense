"""Planning logic for the one-off MCQ re-grading script (issue #56)."""

import pytest

from scripts.rescore_mcq_answers import plan_rescore

QUESTIONS = {
    "mcq_questions": [
        {"id": 1, "options": ["Python", "C", "Ruby", "PHP"], "correct_answer": "C"},
        {"id": 2, "options": ["2", "3", "4", "Error"], "correct_answer": "3"},
        {"id": 3, "options": ["Queue", "Stack", "Heap", "Tree"], "correct_answer": "Stack"},
        {"id": 4, "options": ["a", "b", "c", "d"], "correct_answer": "zzz"},
    ]
}


def test_plan_regrades_misread_answers_and_moves_scores_by_the_mcq_delta():
    # The old grader marked B wrong on Q1/Q2 and accepted C/D instead.
    responses = [(1, "B", False), (2, "D", True), (3, "B", True), (4, "A", True)]

    plan = plan_rescore(
        11, "completed", QUESTIONS, responses,
        is_technical_role=True, technical_score=40.0, overall_score=45.0,
        recommendation="Not Recommended", final_decision="rejected",
    )

    assert plan.changed_question_ids == [1, 2]
    assert plan.corrected == {1: True, 2: False}
    # Q4's key cannot be resolved, so its saved result is kept as is.
    assert plan.mcq_before == pytest.approx(75.0)
    assert plan.mcq_after == pytest.approx(75.0)
    assert plan.technical_after == pytest.approx(40.0)
    assert plan.overall_after == pytest.approx(45.0)
    assert "final decision already recorded: rejected" in plan.describe()


def test_plan_raises_a_technical_candidate_who_was_marked_down():
    responses = [(1, "B", False), (2, "B", False), (3, "B", True)]

    plan = plan_rescore(
        12, "completed", QUESTIONS, responses,
        is_technical_role=True, technical_score=30.0, overall_score=48.0,
        recommendation="Not Recommended",
    )

    # 1/4 -> 3/4 correct: MCQ +50 points, technical +30 (0.6 weight), overall +21 (0.7).
    assert plan.mcq_after - plan.mcq_before == pytest.approx(50.0)
    assert plan.technical_after == pytest.approx(60.0)
    assert plan.overall_after == pytest.approx(69.0)
    assert plan.recommendation[0] == "Consider for Interview"
    assert "recommendation 'Not Recommended' -> 'Consider for Interview'" in plan.describe()


def test_non_technical_roles_use_the_full_mcq_delta_and_scores_are_clamped():
    plan = plan_rescore(
        13, "completed", QUESTIONS, [(1, "B", False)],
        is_technical_role=False, technical_score=90.0, overall_score=95.0,
    )

    assert plan.technical_after == pytest.approx(100.0)
    assert plan.overall_after == pytest.approx(100.0)


def test_in_progress_assessments_only_regrade_answers():
    plan = plan_rescore(14, "in_progress", QUESTIONS, [(2, "B", False)])

    assert plan.corrected == {2: True}
    assert not plan.changes_scores
    assert "technical" not in plan.describe()


def test_nothing_to_do_returns_none():
    assert plan_rescore(15, "completed", QUESTIONS, [(3, "B", True)]) is None
    assert plan_rescore(16, "completed", {"mcq_questions": []}, [(1, "A", True)]) is None
    assert plan_rescore(17, "completed", '{"mcq_questions": null}', []) is None
