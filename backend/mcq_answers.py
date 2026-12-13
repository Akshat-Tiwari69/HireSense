"""Canonical answer keys for multiple-choice questions.

Every MCQ stores its correct option as text (``correct_answer``). New questions
also store the option's position (``correct_index``), and grading always goes
through :func:`resolve_correct_index`, so an option whose text happens to be
"C" or "3" can never be mistaken for a letter or a position.
"""

from __future__ import annotations

OPTION_LETTERS = ("A", "B", "C", "D")


def _option_texts(question: dict) -> list[str] | None:
    options = question.get("options")
    if not isinstance(options, list) or not options:
        return None
    return [str(option).strip() for option in options[: len(OPTION_LETTERS)]]


def resolve_correct_index(question: object) -> int | None:
    """Return the 0-based position of the correct option, or None if unknown.

    Resolution order:
    1. an explicit integer ``correct_index``;
    2. ``correct_answer`` matching an option's text exactly, then ignoring case;
    3. legacy keys only: a letter (``"B"``) or a 0-based position (``"1"``),
       used when the stored answer matches no option text.
    """
    if not isinstance(question, dict):
        return None
    texts = _option_texts(question)
    if not texts:
        return None

    explicit = question.get("correct_index")
    if (
        isinstance(explicit, int)
        and not isinstance(explicit, bool)
        and 0 <= explicit < len(texts)
    ):
        return explicit

    answer = question.get("correct_answer")
    if isinstance(answer, (int, float)) and not isinstance(answer, bool):
        answer = str(answer)
    if not isinstance(answer, str) or not answer.strip():
        return None
    answer = answer.strip()

    if answer in texts:
        return texts.index(answer)
    folded = [text.casefold() for text in texts]
    if answer.casefold() in folded:
        return folded.index(answer.casefold())

    letter = answer.upper()
    if letter in OPTION_LETTERS[: len(texts)]:
        return OPTION_LETTERS.index(letter)
    if answer.isdigit() and int(answer) < len(texts):
        return int(answer)
    return None


def resolve_correct_letter(question: object) -> str | None:
    """Return the correct option's letter (A-D), or None if unknown."""
    index = resolve_correct_index(question)
    return None if index is None else OPTION_LETTERS[index]


def with_correct_indexes(questions: object) -> object:
    """Return MCQs with ``correct_index`` filled in wherever it can be resolved.

    Non-list input and malformed entries are returned unchanged so callers can
    keep their own validation.
    """
    if not isinstance(questions, list):
        return questions
    keyed = []
    for question in questions:
        if isinstance(question, dict) and "correct_index" not in question:
            index = resolve_correct_index(question)
            if index is not None:
                question = {**question, "correct_index": index}
        keyed.append(question)
    return keyed


def with_canonical_mcq_keys(questions_data: object) -> object:
    """Apply :func:`with_correct_indexes` to an assessment's question snapshot."""
    if not isinstance(questions_data, dict):
        return questions_data
    mcq_questions = questions_data.get("mcq_questions")
    if not isinstance(mcq_questions, list):
        return questions_data
    return {**questions_data, "mcq_questions": with_correct_indexes(mcq_questions)}
