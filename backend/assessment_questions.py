"""Assemble the questions for one assessment.

Every assessment gets the same number of questions on every path: written for
the role by the AI generator when it is configured and the candidate or job
has skills to work from, sampled from the offline bank (questions_bank.py)
otherwise, and filled from the bank for any part that generation fails to
produce. Each set then gets its own option order, with the answer key moved
to match, so two candidates never share an answer pattern.

The set is stored once and never reshuffled, so saved answers always point at
the options the candidate saw. Scheduling queues a background task that
generates it (task_handlers.py); a candidate who starts before that task has
finished gets a set from the bank, without waiting for the AI provider.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor

from ai_question_generator import get_ai_question_generator
from questions_bank import (
    pick_coding_problem,
    sample_mcqs,
    sample_psychometric_scenarios,
    shuffle_mcq_options,
    shuffle_scenario_options,
)

logger = logging.getLogger(__name__)

MCQ_COUNT = 10
PSYCHOMETRIC_COUNT = 3
CODING_DIFFICULTY = "medium"


class _BankOnly(Exception):
    """Skip the AI generator and take every question from the bank."""


def _complete(items, count, sample, text_field):
    """Return exactly ``count`` items: valid generated ones first, then bank ones."""
    kept = [
        item for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict) and isinstance(item.get(text_field), str)
    ][:count]
    if len(kept) < count:
        kept += sample(count - len(kept), exclude=[item[text_field] for item in kept])
    return [{**item, "id": index} for index, item in enumerate(kept, start=1)]


def generate_assessment_questions(
    candidate_skills, job_skills, job_title, is_technical_role, *, use_ai=True
):
    """Return the stored question set for a new assessment.

    MCQs, coding and psychometric scenarios are generated concurrently, and
    each falls back to the bank on its own. ``use_ai=False`` takes the whole
    set from the bank at once, for a candidate who is waiting.
    """
    generated = {}
    try:
        if not use_ai:
            raise _BankOnly
        generator = get_ai_question_generator()
        tasks = {
            "mcq_questions": lambda: generator.generate_mcq_questions(
                candidate_skills,
                count=MCQ_COUNT,
                difficulty="mixed",
                job_title=job_title,
                job_skills=job_skills,
                is_technical=is_technical_role,
            ),
            "psychometric_scenarios": lambda: generator.generate_psychometric_scenarios(
                job_role=job_title or "Professional",
                count=PSYCHOMETRIC_COUNT,
            ),
        }
        if is_technical_role:
            tasks["coding_problem"] = lambda: generator.generate_coding_problem(
                candidate_skills,
                difficulty=CODING_DIFFICULTY,
                job_title=job_title,
                is_technical=True,
                job_skills=job_skills,
            )
        with ThreadPoolExecutor(
            max_workers=len(tasks),
            thread_name_prefix="assessment-questions",
        ) as executor:
            futures = {name: executor.submit(task) for name, task in tasks.items()}
            for name, future in futures.items():
                try:
                    generated[name] = future.result()
                except Exception as exc:
                    logger.warning("%s generation failed (%s)", name, type(exc).__name__)
    except _BankOnly:
        pass
    except Exception as exc:
        logger.warning("Question generation failed (%s)", type(exc).__name__)

    mcq_questions = _complete(
        generated.get("mcq_questions"),
        MCQ_COUNT,
        lambda count, exclude: sample_mcqs(
            count, technical=bool(is_technical_role), exclude=exclude
        ),
        "question",
    )
    psychometric_scenarios = _complete(
        generated.get("psychometric_scenarios"),
        PSYCHOMETRIC_COUNT,
        lambda count, exclude: sample_psychometric_scenarios(count, exclude=exclude),
        "scenario",
    )
    coding_problem = None
    if is_technical_role:
        coding_problem = generated.get("coding_problem")
        if not isinstance(coding_problem, dict) or not coding_problem.get("test_cases"):
            coding_problem = pick_coding_problem(CODING_DIFFICULTY)

    return {
        "mcq_questions": shuffle_mcq_options(mcq_questions),
        "coding_problem": coding_problem,
        "psychometric_scenarios": shuffle_scenario_options(psychometric_scenarios),
    }


def _list_length(value):
    return len(value) if isinstance(value, list) else 0


def section_outline(questions_data, is_technical_role):
    """The sections a candidate will see, each with its item count; empty ones are left out.

    Mirrors how starting picks the questions: the schedule's stored set when it
    has one, otherwise a freshly generated set of the standard size.
    """
    technical = True if is_technical_role is None else bool(is_technical_role)
    if isinstance(questions_data, str):
        try:
            questions_data = json.loads(questions_data)
        except ValueError:
            questions_data = None
    if isinstance(questions_data, dict) and questions_data:
        counts = {
            "knowledge": _list_length(questions_data.get("mcq_questions")),
            "coding": int(bool(technical and questions_data.get("coding_problem"))),
            "workstyle": _list_length(questions_data.get("psychometric_scenarios")),
        }
    else:
        counts = {
            "knowledge": MCQ_COUNT,
            "coding": int(technical),
            "workstyle": PSYCHOMETRIC_COUNT,
        }
    return [{"key": key, "count": count} for key, count in counts.items() if count]
