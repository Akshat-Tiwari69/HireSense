"""Every assessment gets a full, varied, shuffled question set (issues #63 and #56)."""

from concurrent.futures import ThreadPoolExecutor as RealThreadPoolExecutor
import collections
import random
import threading

import pytest

import assessment_questions
import questions_bank
from ai_question_generator import AIQuestionGenerator
from mcq_answers import resolve_correct_index


def _bank_mcqs(count, technical=True):
    return questions_bank.sample_mcqs(count, technical=technical, rng=random.Random(count))


def _offline_generator(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    generator = AIQuestionGenerator()
    monkeypatch.setattr(generator, "_get_custom_questions", lambda: [])
    monkeypatch.setattr(
        assessment_questions, "get_ai_question_generator", lambda: generator
    )
    return generator


def _assert_full_set(questions, *, technical):
    assert len(questions["mcq_questions"]) == assessment_questions.MCQ_COUNT
    assert [q["id"] for q in questions["mcq_questions"]] == list(range(1, 11))
    assert len({q["question"] for q in questions["mcq_questions"]}) == 10
    for question in questions["mcq_questions"]:
        index = resolve_correct_index(question)
        assert index == question["correct_index"]
        assert question["options"][index] == question["correct_answer"]
    scenarios = questions["psychometric_scenarios"]
    assert len(scenarios) == assessment_questions.PSYCHOMETRIC_COUNT
    assert [scenario["id"] for scenario in scenarios] == [1, 2, 3]
    for scenario in scenarios:
        assert 0 <= scenario["optimal_choice"] < len(scenario["options"])
    if technical:
        assert questions["coding_problem"]["test_cases"]
    else:
        assert questions["coding_problem"] is None


def test_question_generation_is_concurrent_and_bounded(monkeypatch):
    barrier = threading.Barrier(3)
    lock = threading.Lock()
    active = 0
    peak = 0

    def generate(result):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            barrier.wait(timeout=1)
            return result
        finally:
            with lock:
                active -= 1

    generated_mcqs = [
        {**question, "question": f"Generated question {question['id']}?"}
        for question in _bank_mcqs(10)
    ]
    generated_code = {"title": "Generated", "test_cases": [{"input": "1", "expected": "1"}]}
    generated_scenarios = questions_bank.sample_psychometric_scenarios(3, rng=random.Random(1))

    class Generator:
        def generate_mcq_questions(self, *_args, **kwargs):
            assert kwargs["is_technical"] is True
            return generate(generated_mcqs)

        def generate_coding_problem(self, *_args, **_kwargs):
            return generate(generated_code)

        def generate_psychometric_scenarios(self, *_args, **_kwargs):
            return generate(generated_scenarios)

    worker_limits = []

    def executor(*, max_workers, **kwargs):
        worker_limits.append(max_workers)
        return RealThreadPoolExecutor(max_workers=max_workers, **kwargs)

    monkeypatch.setattr(assessment_questions, "get_ai_question_generator", lambda: Generator())
    monkeypatch.setattr(assessment_questions, "ThreadPoolExecutor", executor)

    result = assessment_questions.generate_assessment_questions(
        candidate_skills=["Python"],
        job_skills=["PostgreSQL"],
        job_title="Platform Engineer",
        is_technical_role=True,
    )

    assert peak == 3
    assert worker_limits == [3]
    assert result["coding_problem"] == generated_code
    assert [q["question"] for q in result["mcq_questions"]] == [
        q["question"] for q in generated_mcqs
    ]
    assert [s["scenario"] for s in result["psychometric_scenarios"]] == [
        s["scenario"] for s in generated_scenarios
    ]
    _assert_full_set(result, technical=True)


def test_question_generation_failures_fall_back_independently(monkeypatch):
    class Generator:
        @staticmethod
        def generate_mcq_questions(*_args, **_kwargs):
            raise TimeoutError("provider timeout")

        @staticmethod
        def generate_coding_problem(*_args, **_kwargs):
            return {"title": "Generated", "test_cases": [{"input": "1", "expected": "1"}]}

        @staticmethod
        def generate_psychometric_scenarios(*_args, **_kwargs):
            return []

    monkeypatch.setattr(assessment_questions, "get_ai_question_generator", lambda: Generator())

    result = assessment_questions.generate_assessment_questions(
        candidate_skills=["Python"],
        job_skills=[],
        job_title="Engineer",
        is_technical_role=True,
    )

    assert result["coding_problem"]["title"] == "Generated"
    bank_questions = {q["question"] for q in questions_bank.TECHNICAL_MCQS}
    assert {q["question"] for q in result["mcq_questions"]} <= bank_questions
    bank_scenarios = {s["scenario"] for s in questions_bank.PSYCHOMETRIC_SCENARIOS}
    assert {s["scenario"] for s in result["psychometric_scenarios"]} <= bank_scenarios
    _assert_full_set(result, technical=True)


def test_short_generated_sets_are_filled_from_the_bank(monkeypatch):
    class Generator:
        @staticmethod
        def generate_mcq_questions(*_args, **_kwargs):
            return _bank_mcqs(4)

        @staticmethod
        def generate_coding_problem(*_args, **_kwargs):
            return {"title": "No tests", "test_cases": []}

        @staticmethod
        def generate_psychometric_scenarios(*_args, **_kwargs):
            return questions_bank.sample_psychometric_scenarios(1, rng=random.Random(2))

    monkeypatch.setattr(assessment_questions, "get_ai_question_generator", lambda: Generator())

    result = assessment_questions.generate_assessment_questions(
        candidate_skills=["Python"], job_skills=[], job_title="Engineer", is_technical_role=True
    )

    _assert_full_set(result, technical=True)
    assert result["coding_problem"]["title"] != "No tests"


def test_generator_outage_still_gives_a_full_set(monkeypatch):
    def broken():
        raise RuntimeError("generator unavailable")

    monkeypatch.setattr(assessment_questions, "get_ai_question_generator", broken)

    result = assessment_questions.generate_assessment_questions(
        candidate_skills=[], job_skills=[], job_title="", is_technical_role=False
    )

    _assert_full_set(result, technical=False)
    general = {q["question"] for q in questions_bank.GENERAL_MCQS}
    assert {q["question"] for q in result["mcq_questions"]} <= general


@pytest.mark.parametrize(
    ("skills", "job_title", "technical"),
    [
        ([], "", True),  # no skills to tailor to
        ([], "", False),
        (["Python"], "Backend Engineer", True),  # AI not configured
        (["Negotiation"], "Account Executive", False),
    ],
)
def test_offline_sets_are_full_for_every_candidate(monkeypatch, skills, job_title, technical):
    _offline_generator(monkeypatch)

    result = assessment_questions.generate_assessment_questions(
        candidate_skills=skills,
        job_skills=[],
        job_title=job_title,
        is_technical_role=technical,
    )

    _assert_full_set(result, technical=technical)
    track = questions_bank.TECHNICAL_MCQS if technical else questions_bank.GENERAL_MCQS
    assert {q["question"] for q in result["mcq_questions"]} <= {q["question"] for q in track}


def test_role_flag_picks_the_offline_track_over_the_title(monkeypatch):
    _offline_generator(monkeypatch)

    result = assessment_questions.generate_assessment_questions(
        candidate_skills=[], job_skills=[], job_title="Analyst", is_technical_role=True
    )

    technical = {q["question"] for q in questions_bank.TECHNICAL_MCQS}
    assert {q["question"] for q in result["mcq_questions"]} <= technical


def test_two_offline_candidates_get_different_questions_and_orders(monkeypatch):
    _offline_generator(monkeypatch)
    # Seeded so the test is repeatable; production randomness is never seeded.
    monkeypatch.setattr(questions_bank, "_RANDOM", random.Random(8))

    def offline_set():
        return assessment_questions.generate_assessment_questions(
            candidate_skills=[], job_skills=[], job_title="", is_technical_role=True
        )

    first, second = offline_set(), offline_set()

    assert [q["question"] for q in first["mcq_questions"]] != [
        q["question"] for q in second["mcq_questions"]
    ]
    assert [q["correct_index"] for q in first["mcq_questions"]] != [
        q["correct_index"] for q in second["mcq_questions"]
    ]


def test_shuffling_moves_the_answer_key_with_the_options():
    rng = random.Random(5)
    questions = questions_bank.sample_mcqs(10, technical=True, rng=rng)
    answers = {q["id"]: q["correct_answer"] for q in questions}

    shuffled = questions_bank.shuffle_mcq_options(questions, rng=rng)

    for question in shuffled:
        assert question["correct_answer"] == answers[question["id"]]
        assert question["options"][question["correct_index"]] == question["correct_answer"]
        assert resolve_correct_index(question) == question["correct_index"]
    # The sampled questions themselves are not changed.
    assert all(q["options"][q["correct_index"]] == q["correct_answer"] for q in questions)


def test_shuffling_keeps_options_that_refer_to_other_options_in_place():
    rng = random.Random(1)
    questions = [
        {"id": 1, "question": "Which are fruits?",
         "options": ["Apple", "Mango", "Carrot", "All of the above"],
         "correct_answer": "Apple"},
        {"id": 2, "question": "Which are prime?",
         "options": ["2", "3", "Both A and B", "4"], "correct_answer": "Both A and B"},
        {"id": 3, "question": "Unresolvable key", "options": ["w", "x", "y", "z"],
         "correct_answer": "q"},
    ]

    for _attempt in range(20):
        shuffled = questions_bank.shuffle_mcq_options(questions, rng=rng)
        assert shuffled[0]["options"][-1] == "All of the above"
        assert shuffled[1]["options"] == questions[1]["options"]
        assert shuffled[2] is questions[2]


def test_correct_positions_vary_across_assessments():
    rng = random.Random(11)
    mcq_positions = collections.Counter()
    scenario_positions = collections.Counter()
    for _assessment in range(200):
        questions = questions_bank.sample_mcqs(10, technical=False, rng=rng)
        mcq_positions.update(
            q["correct_index"] for q in questions_bank.shuffle_mcq_options(questions, rng=rng)
        )
        scenarios = questions_bank.sample_psychometric_scenarios(3, rng=rng)
        scenario_positions.update(
            s["optimal_choice"]
            for s in questions_bank.shuffle_scenario_options(scenarios, rng=rng)
        )

    for positions, total in ((mcq_positions, 2000), (scenario_positions, 600)):
        assert set(positions) == {0, 1, 2, 3}
        assert all(count > total * 0.2 for count in positions.values())


def test_shuffling_scenarios_moves_the_best_response_with_its_text():
    rng = random.Random(4)
    scenarios = questions_bank.sample_psychometric_scenarios(5, rng=rng)
    best = {s["id"]: s["options"][s["optimal_choice"]] for s in scenarios}

    for scenario in questions_bank.shuffle_scenario_options(scenarios, rng=rng):
        assert scenario["options"][scenario["optimal_choice"]] == best[scenario["id"]]
