"""How an assessment is run and scored: the settings each job can change (#88).

A job keeps its settings in ``job_descriptions.assessment_settings``. Scheduling
copies them to ``scheduled_assessments`` and starting copies that copy to
``assessments``, so editing a job never changes an assessment that was already
scheduled, taken or scored. NULL means DEFAULT_SETTINGS: every row saved before
migration 0006, and every job that never changed them.

Weights are whole percentages. ``technical_weight`` is the technical score's
share of the overall score (work style gets the rest) and ``mcq_weight`` the
multiple-choice share of the technical score (coding gets the rest).
``bank_share`` is the share of the multiple-choice questions taken from the
question banks attached to the job; without one it changes nothing.
"""

import json
from public_errors import InputError

# Never change a setting that scoring or timing uses: NULL rows were run and
# scored with these.
DEFAULT_SETTINGS = {
    "duration_minutes": 60,
    "mcq_count": 10,
    "mcq_difficulty": "mixed",
    "bank_share": 100,
    "scenario_count": 3,
    "coding": "optional",
    "coding_difficulty": "medium",
    "technical_weight": 70,
    "mcq_weight": 60,
    "hire_threshold": 70,
    "review_threshold": 50,
    "proctoring": True,
}

_RANGES = {
    "duration_minutes": (10, 240),
    "mcq_count": (1, 30),
    "bank_share": (0, 100),
    "scenario_count": (0, 5),
    "technical_weight": (0, 100),
    "mcq_weight": (0, 100),
    "hire_threshold": (1, 100),
    "review_threshold": (0, 100),
}
_CHOICES = {
    "mcq_difficulty": ("mixed", "easy", "medium", "hard"),
    # "optional" leaves it to the person who schedules the assessment.
    "coding": ("optional", "always", "never"),
    "coding_difficulty": ("easy", "medium", "hard"),
}


def duration_seconds_sql(column):
    """SQL for the time limit, in seconds, of the settings in ``column``."""
    return (
        f"(COALESCE(({column}->>'duration_minutes')::INTEGER, "
        f"{DEFAULT_SETTINGS['duration_minutes']}) * 60)"
    )


def stored_settings(value):
    """Return the complete settings of a stored value; NULL means the defaults."""
    if isinstance(value, str):
        value = json.loads(value)
    return {**DEFAULT_SETTINGS, **(value or {})}


def duration_seconds(settings):
    return settings["duration_minutes"] * 60


def validate_settings(value, current=None):
    """Return complete settings from a request, or raise ValueError.

    Settings the request leaves out keep their ``current`` value.
    """
    if not isinstance(value, dict):
        raise InputError("assessment_settings must be an object")
    unknown = sorted(str(name) for name in set(value) - set(DEFAULT_SETTINGS))
    if unknown:
        raise InputError(f"Unknown assessment setting: {', '.join(unknown)[:200]}")
    settings = {**stored_settings(current), **value}
    for name, (lowest, highest) in _RANGES.items():
        number = settings[name]
        if isinstance(number, bool) or not isinstance(number, int):
            raise InputError(f"{name} must be a whole number")
        if not lowest <= number <= highest:
            raise InputError(f"{name} must be between {lowest} and {highest}")
    for name, choices in _CHOICES.items():
        if settings[name] not in choices:
            raise InputError(f"{name} must be one of: {', '.join(choices)}")
    if not isinstance(settings["proctoring"], bool):
        raise InputError("proctoring must be true or false")
    if settings["review_threshold"] >= settings["hire_threshold"]:
        raise InputError("review_threshold must be lower than hire_threshold")
    return settings


def bank_question_count(settings):
    """How many multiple-choice questions to take from the job's question banks."""
    return (settings["mcq_count"] * settings["bank_share"] + 50) // 100


def includes_coding(settings, requested):
    """Whether an assessment has a coding exercise; the job may decide it."""
    if settings["coding"] == "optional":
        return requested
    return settings["coding"] == "always"


def technical_score(settings, mcq_score, coding_score, is_technical_role):
    """Combine the 0-100 section scores; without coding, the MCQs are all of it."""
    if not is_technical_role:
        return mcq_score
    share = settings["mcq_weight"]
    return (mcq_score * share + coding_score * (100 - share)) / 100


def overall_score(settings, technical, psychometric):
    """Combine the two scores; without scenarios, the technical score is all of it."""
    if not settings["scenario_count"]:
        return technical
    share = settings["technical_weight"]
    return (technical * share + psychometric * (100 - share)) / 100


def recommendation(settings, overall):
    """The automated (recommendation, rationale, next step) for an overall score."""
    if overall >= settings["hire_threshold"]:
        return (
            "Recommend for Hire",
            "Strong technical and soft skills demonstrated.",
            "Proceed to HR discussion",
        )
    if overall >= settings["review_threshold"]:
        return (
            "Consider for Interview",
            "Moderate technical performance with decent soft skills.",
            "Conduct follow-up technical interview",
        )
    return (
        "Not Recommended",
        "Performance below acceptable threshold.",
        "Archive application",
    )
