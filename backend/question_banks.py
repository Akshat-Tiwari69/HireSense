"""Uploaded question banks: checking, attaching, sampling and statistics (#87).

A bank (``custom_question_bank``) holds the questions read from a document. An
administrator corrects them and attaches the bank to roles or whole sectors
(``question_bank_links``) before activating it. A new assessment then takes a
random sample from the active banks attached to its role, and the role's
``bank_share`` setting says how many of the questions that is.

An assessment keeps its own copy of the questions it was given, marked with
``bank_id`` and ``bank_key``, so editing a bank never changes how an assessment
is graded. The key is made from what the question says: correcting a question
starts its statistics again, because the old answers were to another question.
"""

import hashlib
import json

from db_config import db_connection
from mcq_answers import resolve_correct_index
from questions_bank import shuffled
from public_errors import InputError

MAX_QUESTIONS = 200
MAX_LINKS = 500
OPTION_COUNT = 4
_TEXT_LIMITS = {"question": 2_000, "correct_answer": 500, "category": 100}
_OPTION_LIMIT = 500
_DIFFICULTIES = ("easy", "medium", "hard")


def stored_questions(value):
    """The questions in a ``parsed_questions`` value, whatever an old row holds."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if not isinstance(value, list):
        return []
    return [
        item for item in value
        if isinstance(item, dict) and isinstance(item.get("question"), str)
    ]


def question_problem(question):
    """Why a question cannot be used in an assessment, or None when it can."""
    if not question["question"].strip():
        return "Write the question."
    options = question.get("options")
    if not isinstance(options, list) or len(options) != OPTION_COUNT:
        return "Give it four options."
    texts = [str(option).strip().casefold() for option in options]
    if not all(texts):
        return "Fill in all four options."
    if len(set(texts)) != OPTION_COUNT:
        return "Two options are the same."
    if resolve_correct_index(question) is None:
        return "Choose the correct answer."
    return None


def incomplete_count(questions):
    return sum(question_problem(question) is not None for question in questions)


def question_key(question):
    """Identify a complete question by its text, options and answer, in any option order."""
    options = [str(option).strip() for option in question["options"]]
    content = [question["question"].strip(), sorted(options), options[resolve_correct_index(question)]]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()[:16]


def _text(item, name, number):
    value = item.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InputError(f"Question {number}: {name} must be text")
    value = value.replace("\x00", "").strip()
    if len(value) > _TEXT_LIMITS[name]:
        raise InputError(
            f"Question {number}: {name} must be at most {_TEXT_LIMITS[name]:,} characters"
        )
    return value


def validate_questions(value):
    """Return the questions of a request, or raise ValueError.

    Unfinished questions are kept: only an active bank needs all of them complete.
    """
    if not isinstance(value, list):
        raise InputError("questions must be a list")
    if len(value) > MAX_QUESTIONS:
        raise InputError(f"A question bank holds at most {MAX_QUESTIONS} questions")
    questions = []
    for number, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise InputError(f"Question {number} must be an object")
        options = item.get("options")
        if options is not None:
            if not isinstance(options, list) or len(options) > 20 or not all(
                isinstance(option, str) and len(option) <= _OPTION_LIMIT for option in options
            ):
                raise InputError(
                    f"Question {number}: options must be a list of texts "
                    f"of at most {_OPTION_LIMIT} characters"
                )
            options = [option.replace("\x00", "").strip() for option in options]
        difficulty = item.get("difficulty") or "medium"
        if difficulty not in _DIFFICULTIES:
            raise InputError(
                f"Question {number}: difficulty must be one of: {', '.join(_DIFFICULTIES)}"
            )
        questions.append({
            "question": _text(item, "question", number),
            "options": options,
            "correct_answer": _text(item, "correct_answer", number) or None,
            "category": _text(item, "category", number) or "custom",
            "difficulty": difficulty,
        })
    return questions


def validate_ids(value, name):
    if not isinstance(value, list) or len(value) > MAX_LINKS or not all(
        isinstance(item, int) and not isinstance(item, bool) and 0 < item < 2**31
        for item in value
    ):
        raise InputError(f"{name} must be a list of ids")
    return sorted(set(value))


def activation_problem(questions):
    """Why a bank cannot go live, or None when it can."""
    if not questions:
        return "This bank has no questions."
    if count := incomplete_count(questions):
        return (
            f"{count} {'question needs' if count == 1 else 'questions need'} "
            "a fix before this bank can be active."
        )
    return None


def bank_links(cursor, bank_ids):
    """The roles and sectors each bank is attached to, by bank id."""
    links = {bank_id: {"jobs": [], "sectors": []} for bank_id in bank_ids}
    cursor.execute(
        """
        SELECT link.bank_id, link.job_id, link.sector_id, COALESCE(job.title, sector.name)
        FROM question_bank_links link
        LEFT JOIN job_descriptions job ON job.id = link.job_id
        LEFT JOIN sectors sector ON sector.id = link.sector_id
        WHERE link.bank_id = ANY(%s)
        ORDER BY 4, link.id
        """,
        (list(bank_ids),),
    )
    for bank_id, job_id, sector_id, name in cursor.fetchall():
        kind = "jobs" if job_id is not None else "sectors"
        links[bank_id][kind].append({"id": job_id or sector_id, "name": name})
    return links


def replace_links(cursor, bank_id, job_ids, sector_ids):
    """Attach the bank to exactly these roles and sectors; raise ValueError if one is gone."""
    for ids, table, name in (
        (job_ids, "job_descriptions", "role"), (sector_ids, "sectors", "sector"),
    ):
        # The locks keep a role or sector from being deleted before the links are saved.
        cursor.execute(f"SELECT id FROM {table} WHERE id = ANY(%s) FOR KEY SHARE", (ids,))
        if len(cursor.fetchall()) != len(ids):
            raise InputError(f"A chosen {name} no longer exists. Reload and try again.")
    cursor.execute("DELETE FROM question_bank_links WHERE bank_id = %s", (bank_id,))
    cursor.execute(
        """
        INSERT INTO question_bank_links (bank_id, job_id, sector_id)
        SELECT %s, job_id, NULL::INTEGER FROM unnest(%s::INTEGER[]) AS job_id
        UNION ALL
        SELECT %s, NULL::INTEGER, sector_id FROM unnest(%s::INTEGER[]) AS sector_id
        """,
        (bank_id, job_ids, bank_id, sector_ids),
    )


def question_statistics(cursor, bank_id):
    """How candidates answered the bank's questions, by question key."""
    cursor.execute(
        """
        SELECT item->>'bank_key', COUNT(*), COUNT(answer.id),
               COUNT(*) FILTER (WHERE answer.is_correct),
               ROUND(AVG(NULLIF(answer.time_spent, 0)))::INTEGER
        FROM assessments assessment
        CROSS JOIN LATERAL jsonb_array_elements(
            assessment.questions_data->'mcq_questions'
        ) AS item
        LEFT JOIN mcq_responses answer
          ON answer.assessment_id = assessment.id
         AND answer.question_id = (item->>'id')::INTEGER
        WHERE assessment.questions_data @> %s::jsonb AND item->>'bank_id' = %s
        GROUP BY 1
        """,
        (json.dumps({"mcq_questions": [{"bank_id": bank_id}]}), str(bank_id)),
    )
    return {
        key: {
            "served": served,
            "answered": answered,
            "correct_percent": round(100 * correct / answered) if answered else None,
            "average_seconds": seconds,
        }
        for key, served, answered, correct, seconds in cursor.fetchall()
    }


def sample_questions(job_id, count, *, rng=None):
    """Up to ``count`` random questions, none twice, from the banks attached to a role."""
    if job_id is None or count < 1:
        return []
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT bank.id, bank.parsed_questions
            FROM custom_question_bank bank
            WHERE bank.is_active AND EXISTS (
                SELECT 1
                FROM question_bank_links link
                JOIN job_descriptions job
                  ON job.id = link.job_id OR job.sector_id = link.sector_id
                WHERE link.bank_id = bank.id AND job.id = %s
            )
            ORDER BY bank.id
            """,
            (job_id,),
        )
        rows = cursor.fetchall()
    pool = {}
    for bank_id, questions in rows:
        for question in stored_questions(questions):
            if question_problem(question) is None:
                pool.setdefault(question["question"].strip().casefold(), (bank_id, question))
    sample = []
    for bank_id, question in shuffled(pool.values(), rng=rng)[:count]:
        options = [str(option).strip() for option in question["options"]]
        index = resolve_correct_index(question)
        sample.append({
            "question": question["question"].strip(),
            "options": options,
            "correct_answer": options[index],
            "correct_index": index,
            "category": question.get("category") or "custom",
            "difficulty": question.get("difficulty") or "medium",
            "time_limit": 60,
            "bank_id": bank_id,
            "bank_key": question_key(question),
        })
    return sample
