"""The offline question bank is large, well formed and sampled widely (issue #63)."""

import collections
import random

import pytest

import questions_bank


@pytest.mark.parametrize(
    "pool", [questions_bank.TECHNICAL_MCQS, questions_bank.GENERAL_MCQS],
    ids=["technical", "general"],
)
def test_each_mcq_track_is_large_and_well_formed(pool):
    assert len(pool) >= 40
    assert len({q["question"].casefold() for q in pool}) == len(pool)
    for question in pool:
        assert len(question["options"]) == 4
        assert len({option.casefold() for option in question["options"]}) == 4
        assert question["correct_answer"] in question["options"]
        assert question["difficulty"] in {"easy", "medium", "hard"}
        assert question["category"]
    # Enough categories that one assessment covers ten different ones.
    assert len({q["category"] for q in pool}) >= 6


def test_tracks_do_not_share_questions():
    technical = {q["question"].casefold() for q in questions_bank.TECHNICAL_MCQS}
    general = {q["question"].casefold() for q in questions_bank.GENERAL_MCQS}
    assert not technical & general


def test_scenario_bank_is_large_and_has_no_constant_best_position():
    scenarios = questions_bank.PSYCHOMETRIC_SCENARIOS
    assert len(scenarios) >= 15
    assert len({s["scenario"].casefold() for s in scenarios}) == len(scenarios)
    positions = collections.Counter(s["optimal_choice"] for s in scenarios)
    assert set(positions) == {0, 1, 2, 3}
    assert max(positions.values()) <= len(scenarios) // 2


def test_samples_cover_as_many_categories_as_possible():
    rng = random.Random(3)
    for technical in (True, False):
        pool = questions_bank.TECHNICAL_MCQS if technical else questions_bank.GENERAL_MCQS
        categories = {q["category"] for q in pool}
        questions = questions_bank.sample_mcqs(10, technical=technical, rng=rng)
        assert len({q["category"] for q in questions}) == min(10, len(categories))
        assert [q["id"] for q in questions] == list(range(1, 11))

    scenarios = questions_bank.sample_psychometric_scenarios(3, rng=rng)
    assert len({s["trait"] for s in scenarios}) == 3


def test_samples_skip_questions_already_in_the_assessment():
    first = questions_bank.sample_mcqs(30, technical=True, rng=random.Random(1))
    rest = questions_bank.sample_mcqs(
        40, technical=True, rng=random.Random(2), exclude=[q["question"] for q in first]
    )

    assert len(rest) == len(questions_bank.TECHNICAL_MCQS) - 30
    assert not {q["question"] for q in first} & {q["question"] for q in rest}


def test_samples_are_copies_of_the_bank():
    question = questions_bank.sample_mcqs(1, technical=True)[0]
    question["options"].append("changed")
    problem = questions_bank.pick_coding_problem("medium")
    problem["test_cases"].clear()

    assert all(len(q["options"]) == 4 for q in questions_bank.TECHNICAL_MCQS)
    assert all(p["test_cases"] for p in questions_bank.CODING_PROBLEMS)


def test_each_difficulty_has_several_coding_problems():
    by_difficulty = collections.Counter(p["difficulty"] for p in questions_bank.CODING_PROBLEMS)
    assert by_difficulty["easy"] >= 2
    assert by_difficulty["medium"] >= 2
    assert by_difficulty["hard"] >= 2
    assert len({p["id"] for p in questions_bank.CODING_PROBLEMS}) == len(
        questions_bank.CODING_PROBLEMS
    )
    for problem in questions_bank.CODING_PROBLEMS:
        assert set(questions_bank.normalize_starter_code(problem["starter_code"])) == {
            "python", "javascript",
        }
        assert any(not case["is_hidden"] for case in problem["test_cases"])
        assert any(case["is_hidden"] for case in problem["test_cases"])

    assert questions_bank.pick_coding_problem("unknown")["difficulty"] == "medium"
    picked = {questions_bank.pick_coding_problem("medium", rng=random.Random(seed))["title"]
              for seed in range(20)}
    assert len(picked) > 1
