"""Question banks: what makes a question usable, and how sets use them (#87)."""

import random

import pytest

import assessment_questions
import question_banks
from assessment_settings import DEFAULT_SETTINGS, bank_question_count


def _question(number=1, **changes):
    return {
        "question": f"Bank question {number}?",
        "options": ["one", "two", "three", "four"],
        "correct_answer": "two",
        "category": "custom",
        "difficulty": "medium",
        **changes,
    }


@pytest.mark.parametrize(("changes", "problem"), [
    ({}, None),
    ({"correct_answer": "B"}, None),  # a letter from a document
    ({"question": " "}, "Write the question."),
    ({"options": None}, "Give it four options."),
    ({"options": ["one", "two"]}, "Give it four options."),
    ({"options": ["one", "two", "", "four"]}, "Fill in all four options."),
    ({"options": ["one", "One ", "three", "four"]}, "Two options are the same."),
    ({"correct_answer": None}, "Choose the correct answer."),
    ({"correct_answer": "five"}, "Choose the correct answer."),
])
def test_a_question_needs_four_options_and_an_answer(changes, problem):
    assert question_banks.question_problem(_question(**changes)) == problem


def test_the_key_follows_what_the_question_says():
    key = question_banks.question_key(_question())

    assert question_banks.question_key(
        _question(options=["four", "two", "one", "three"], category="other")
    ) == key
    assert question_banks.question_key(_question(correct_answer="one")) != key
    assert question_banks.question_key(_question(options=["one", "two", "three", "4"])) != key
    # An option named like a letter is that option, not a position.
    assert question_banks.question_key(
        _question(options=["B", "x", "y", "z"], correct_answer="B")
    ) != question_banks.question_key(_question(options=["B", "x", "y", "z"], correct_answer="x"))


def test_unfinished_questions_can_be_saved_but_not_activated():
    questions = question_banks.validate_questions([
        _question(question="  Spaces?\x00 "), {"question": "Free form?"},
    ])

    assert questions[0]["question"] == "Spaces?"
    assert questions[1] == {
        "question": "Free form?", "options": None, "correct_answer": None,
        "category": "custom", "difficulty": "medium",
    }
    assert question_banks.activation_problem(questions).startswith("1 question needs a fix")
    assert question_banks.activation_problem(questions[:1]) is None
    assert question_banks.activation_problem([]) == "This bank has no questions."


@pytest.mark.parametrize("value", [
    "text", [1], [_question()] * 201, [_question(question="x" * 2001)], [_question(question=5)],
    [_question(options="abcd")], [_question(options=[1, 2, 3, 4])],
    [_question(options=["x" * 501] * 4)], [_question(difficulty="impossible")],
])
def test_malformed_questions_are_refused(value):
    with pytest.raises(ValueError):
        question_banks.validate_questions(value)


@pytest.mark.parametrize("value", [None, "1", [True], ["1"], [0], [2**31]])
def test_malformed_ids_are_refused(value):
    with pytest.raises(ValueError):
        question_banks.validate_ids(value, "job_ids")


def test_old_rows_never_break_reading():
    assert question_banks.stored_questions("not json") == []
    assert question_banks.stored_questions(None) == []
    assert question_banks.stored_questions([1, {"question": None}, _question()]) == [_question()]


@pytest.mark.parametrize(("count", "share", "expected"), [
    (10, 60, 6), (10, 100, 10), (10, 0, 0), (5, 50, 3), (1, 49, 0),
])
def test_the_share_becomes_a_number_of_questions(count, share, expected):
    settings = {**DEFAULT_SETTINGS, "mcq_count": count, "bank_share": share}
    assert bank_question_count(settings) == expected


class _Generator:
    def __init__(self):
        self.counts = []

    def generate_mcq_questions(self, _skills, count, **_options):
        self.counts.append(count)
        # The first repeats a bank question; the offline bank replaces it.
        return [_question(1)] + [
            _question(number, question=f"Written {number}?") for number in range(2, count + 1)
        ]

    def generate_psychometric_scenarios(self, **_options):
        return []


def _generate(monkeypatch, available, **settings):
    generator = _Generator()
    asked = []

    def sample(job_id, count):
        asked.append((job_id, count))
        return [
            {**_question(number), "correct_index": 1, "bank_id": 4, "bank_key": f"key-{number}"}
            for number in range(1, min(count, available) + 1)
        ]

    monkeypatch.setattr(assessment_questions, "get_ai_question_generator", lambda: generator)
    monkeypatch.setattr(assessment_questions, "sample_questions", sample)
    questions = assessment_questions.generate_assessment_questions(
        ["Sales"], ["Sales"], "Sales lead", False, settings=settings, job_id=12,
    )["mcq_questions"]
    return questions, generator.counts, asked


def test_a_set_mixes_bank_and_written_questions(monkeypatch):
    questions, written, asked = _generate(monkeypatch, 50, mcq_count=10, bank_share=60)

    assert asked == [(12, 6)]
    assert written == [4]
    assert [item["id"] for item in questions] == list(range(1, 11))
    assert sum("bank_id" in item for item in questions) == 6
    assert len({item["question"] for item in questions}) == 10
    for item in questions:
        assert item["options"][item["correct_index"]] == item["correct_answer"]


def test_a_full_bank_needs_no_written_questions_and_a_short_one_is_filled(monkeypatch):
    questions, written, _ = _generate(monkeypatch, 50, mcq_count=10)
    assert written == []
    assert all(item["bank_id"] == 4 for item in questions)

    questions, written, _ = _generate(monkeypatch, 3, mcq_count=10)
    assert written == [7]
    assert len(questions) == 10


def test_sampling_never_repeats_a_question(monkeypatch):
    class Cursor:
        def execute(self, _query, params):
            assert params == (12,)

        def fetchall(self):
            shared = [_question(number) for number in range(20)]
            return [(1, shared + [_question(99, options=None)]), (2, shared)]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return False

        def cursor(self):
            return Cursor()

    monkeypatch.setattr(question_banks, "db_connection", Connection)
    first = question_banks.sample_questions(12, 10, rng=random.Random(1))
    second = question_banks.sample_questions(12, 10, rng=random.Random(2))

    assert len({item["question"] for item in first}) == 10
    assert {item["question"] for item in first} != {item["question"] for item in second}
    assert len(question_banks.sample_questions(12, 50)) == 20
    assert question_banks.sample_questions(None, 10) == []
