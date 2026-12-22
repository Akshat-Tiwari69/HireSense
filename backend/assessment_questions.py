"""Assemble the questions for one assessment.

Every assessment gets the number of questions its job asks for on every path.
Multiple-choice questions come first from the question banks attached to the job
(question_banks.py), as many as its settings say. The rest are written for the
role by the AI generator when it is configured and the candidate or job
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
from assessment_settings import DEFAULT_SETTINGS, bank_question_count, stored_settings
from question_banks import sample_questions
from questions_bank import (
    pick_coding_problem,
    sample_mcqs,
    sample_psychometric_scenarios,
    shuffle_mcq_options,
    shuffle_scenario_options,
    shuffled,
)

logger = logging.getLogger(__name__)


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


def _without_repeats(questions, used):
    """The generated questions that do not repeat one in ``used``."""
    seen = {item["question"].casefold() for item in used}
    return [
        item for item in (questions if isinstance(questions, list) else [])
        if isinstance(item, dict)
        and str(item.get("question")).strip().casefold() not in seen
    ]


def generate_assessment_questions(
    candidate_skills, job_skills, job_title, is_technical_role, *, use_ai=True, settings=None,
    job_id=None,
):
    """Return the stored question set for a new assessment.

    MCQs, coding and psychometric scenarios are generated concurrently, and
    each falls back to the bank on its own. ``use_ai=False`` takes the whole
    set from the bank at once, for a candidate who is waiting. ``settings`` are
    the schedule's assessment settings: how many of each, and how hard.
    ``job_id`` names the job whose question banks to sample.
    """
    settings = stored_settings(settings)
    mcq_count = settings["mcq_count"]
    scenario_count = settings["scenario_count"]
    coding_difficulty = settings["coding_difficulty"]
    bank_questions = sample_questions(job_id, bank_question_count(settings))
    written_count = mcq_count - len(bank_questions)
    generated = {}
    try:
        if not use_ai:
            raise _BankOnly
        generator = get_ai_question_generator()
        tasks = {}
        if written_count:
            tasks["mcq_questions"] = lambda: generator.generate_mcq_questions(
                candidate_skills,
                count=written_count,
                difficulty=settings["mcq_difficulty"],
                job_title=job_title,
                job_skills=job_skills,
                is_technical=is_technical_role,
            )
        if scenario_count:
            tasks["psychometric_scenarios"] = lambda: generator.generate_psychometric_scenarios(
                job_role=job_title or "Professional",
                count=scenario_count,
            )
        if is_technical_role:
            tasks["coding_problem"] = lambda: generator.generate_coding_problem(
                candidate_skills,
                difficulty=coding_difficulty,
                job_title=job_title,
                is_technical=True,
                job_skills=job_skills,
            )
        with ThreadPoolExecutor(
            max_workers=max(1, len(tasks)),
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
        bank_questions + _without_repeats(generated.get("mcq_questions"), bank_questions),
        mcq_count,
        lambda count, exclude: sample_mcqs(
            count, technical=bool(is_technical_role), exclude=exclude
        ),
        "question",
    )
    if bank_questions:
        # Mixed, so the bank's questions are not always the first ones.
        mcq_questions = [
            {**item, "id": index}
            for index, item in enumerate(shuffled(mcq_questions), start=1)
        ]
    psychometric_scenarios = _complete(
        generated.get("psychometric_scenarios"),
        scenario_count,
        lambda count, exclude: sample_psychometric_scenarios(count, exclude=exclude),
        "scenario",
    )
    coding_problem = None
    if is_technical_role:
        coding_problem = generated.get("coding_problem")
        if not isinstance(coding_problem, dict) or not coding_problem.get("test_cases"):
            coding_problem = pick_coding_problem(coding_difficulty)

    return {
        "mcq_questions": shuffle_mcq_options(mcq_questions),
        "coding_problem": coding_problem,
        "psychometric_scenarios": shuffle_scenario_options(psychometric_scenarios),
    }


def _list_length(value):
    return len(value) if isinstance(value, list) else 0


def section_outline(questions_data, is_technical_role, settings=DEFAULT_SETTINGS):
    """The sections a candidate will see, each with its item count; empty ones are left out.

    Mirrors how starting picks the questions: the schedule's stored set when it
    has one, otherwise a freshly generated set of the size its settings ask for.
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
            "knowledge": settings["mcq_count"],
            "coding": int(technical),
            "workstyle": settings["scenario_count"],
        }
    return [{"key": key, "count": count} for key, count in counts.items() if count]
