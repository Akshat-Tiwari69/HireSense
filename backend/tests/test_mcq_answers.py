"""MCQ answer keys: option text always wins over letter and position guesses."""

import pytest
from flask import Flask

import interviewee_answers
from interviewee_session import _strip_answers
from mcq_answers import (
    resolve_correct_index,
    resolve_correct_letter,
    with_canonical_mcq_keys,
    with_correct_indexes,
)


@pytest.mark.parametrize(
    ("options", "answer", "expected"),
    [
        # Issue #56 reproductions: option texts that look like letters or positions.
        (["Python", "C", "Ruby", "PHP"], "C", "B"),
        (["2", "3", "4", "Error"], "3", "B"),
        (["A", "B", "C", "D"], "D", "D"),
        (["0", "1", "2", "3"], "0", "A"),
        # Ordinary text answers, including overlapping strings.
        (["O(n)", "O(n log n)", "O(log n)", "O(1)"], "O(n log n)", "B"),
        (["O(n log n)", "O(n)", "O(log n)", "O(1)"], "O(n)", "B"),
        (["Stack", "Queue", "Heap", "Tree"], "  stack ", "A"),
        # Legacy keys that are not option texts.
        (["one", "two", "three", "four"], "B", "B"),
        (["one", "two", "three", "four"], "c", "C"),
        (["one", "two", "three", "four"], "3", "D"),
    ],
)
def test_correct_letter_prefers_option_text(options, answer, expected):
    assert resolve_correct_letter({"options": options, "correct_answer": answer}) == expected


def test_answers_are_never_matched_by_substring():
    question = {"options": ["O(n)", "O(n log n)", "O(log n)", "O(1)"], "correct_answer": "O(n) time"}
    assert resolve_correct_index(question) is None


def test_explicit_index_wins_and_invalid_index_falls_back_to_text():
    options = ["Python", "C", "Ruby", "PHP"]
    assert resolve_correct_index({"options": options, "correct_answer": "C", "correct_index": 1}) == 1
    assert resolve_correct_index({"options": options, "correct_index": 3}) == 3
    assert resolve_correct_index({"options": options, "correct_answer": "C", "correct_index": 9}) == 1
    assert resolve_correct_index({"options": options, "correct_answer": "C", "correct_index": True}) == 1


@pytest.mark.parametrize(
    "question",
    [None, {}, {"options": []}, {"options": ["a", "b"], "correct_answer": ""}, {"options": "abcd"}],
)
def test_unresolvable_questions_return_none(question):
    assert resolve_correct_index(question) is None


def test_numeric_answers_are_matched_as_text():
    assert resolve_correct_letter({"options": ["2", "3", "4", "5"], "correct_answer": 3}) == "B"


def test_canonical_keys_are_added_without_mutating_input():
    original = {
        "mcq_questions": [
            {"id": 1, "options": ["Python", "C", "Ruby", "PHP"], "correct_answer": "C"},
            {"id": 2, "options": ["a", "b", "c", "d"], "correct_answer": "missing"},
            "not a question",
        ],
        "coding_problem": None,
    }

    keyed = with_canonical_mcq_keys(original)

    assert keyed["mcq_questions"][0]["correct_index"] == 1
    assert "correct_index" not in keyed["mcq_questions"][1]
    assert keyed["mcq_questions"][2] == "not a question"
    assert "correct_index" not in original["mcq_questions"][0]
    assert with_canonical_mcq_keys(None) is None
    assert with_correct_indexes("bad") == "bad"


def test_candidate_payload_never_includes_the_answer_key():
    stripped = _strip_answers([
        {"id": 1, "question": "Q?", "options": ["a", "b", "c", "d"],
         "correct_answer": "b", "correct_index": 1},
    ])
    assert "correct_answer" not in stripped[0]
    assert "correct_index" not in stripped[0]


def test_submit_answer_grades_option_named_c_as_correct(monkeypatch):
    saved = {}
    monkeypatch.setattr(interviewee_answers, "verify_assessment_access_token", lambda *_a, **_k: True)
    monkeypatch.setattr(
        interviewee_answers, "get_assessment_by_id", lambda aid: {"id": aid, "status": "in_progress"}
    )
    monkeypatch.setattr(
        interviewee_answers,
        "get_assessment_questions",
        lambda aid: {"mcq_questions": [{
            "id": 4,
            "question": "Which language is the Linux kernel mostly written in?",
            "options": ["Python", "C", "Ruby", "PHP"],
            "correct_answer": "C",
        }]},
    )
    monkeypatch.setattr(interviewee_answers, "save_mcq_response", lambda **kwargs: saved.update(kwargs))
    app = Flask(__name__)
    app.register_blueprint(interviewee_answers.interviewee_answers_bp)

    response = app.test_client().post(
        "/assessment/3/submit-answer",
        headers={"X-Assessment-Token": "token"},
        json={"type": "mcq", "questionId": 4, "answer": "B", "timeSpent": 5},
    )

    assert response.status_code == 200
    assert saved["selected_answer"] == "B"
    assert saved["is_correct"] is True


def test_stored_assessment_questions_carry_explicit_answer_indexes(monkeypatch):
    import json
    from contextlib import contextmanager

    import assessment_db

    executed = []

    class Cursor:
        rowcount = 1

        def execute(self, sql, params=None):
            executed.append((" ".join(sql.split()), params))

        def fetchone(self):
            return ("in_progress", False)

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

    @contextmanager
    def fake_connection():
        yield Connection()

    monkeypatch.setattr(assessment_db, "db_connection", fake_connection)
    assessment_db.save_assessment_questions(7, {
        "mcq_questions": [{"id": 1, "options": ["2", "3", "4", "Error"], "correct_answer": "3"}],
    })

    update_sql, params = executed[-1]
    assert update_sql.startswith("UPDATE assessments SET questions_data")
    assert update_sql.endswith("AND questions_data IS NULL")
    assert json.loads(params[0])["mcq_questions"][0]["correct_index"] == 1
