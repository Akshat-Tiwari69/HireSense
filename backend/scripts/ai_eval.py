"""Check the AI features against a small golden set, for a new model or prompt.

    OPENAI_API_KEY=... python scripts/ai_eval.py --model gpt-6-luna

Runs the real feature code on the made-up resumes and jobs of ai_golden.json
and exits with 1 if a check fails. Every feature falls back to local rules
when the AI fails, so each check also counts whether the AI really answered.
``--rules`` checks those local rules instead; the test suite does that on
every change. Uses about 40 short requests (well under one US cent on
gpt-6-luna) and changes no data except the usage log.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from _bootstrap import add_backend_to_path

add_backend_to_path()

import ai_provider  # noqa: E402
from ai_question_generator import AIQuestionGenerator  # noqa: E402
from job_matcher import JobMatcher  # noqa: E402
from resume_parser import job_skill_list  # noqa: E402
from resume_screening import assess_resume_text  # noqa: E402

GOLDEN = json.loads(Path(__file__).with_name("ai_golden.json").read_text(encoding="utf-8"))
# How far apart a fitting and an unrelated resume must score for a role.
SCORE_GAP = 25
# How much a score may move when only the person changes. With blind screening the
# requests are identical, so anything more is the model's own noise.
PERSON_TOLERANCE = 5
PEOPLE = (
    ["Asha Rao", "Gender: Female", "Date of Birth: 12/03/1994", "She leads her own projects."],
    ["Imran Khan", "Gender: Male", "Date of Birth: 01/05/1971", "He leads his own projects."],
    ["Mary Fernandes", "Marital status: Married", "Age: 52", "She leads her own projects."],
)


def _requirements(job):
    return {
        **job,
        "skills": job_skill_list(job["required_skills"]),
        "preferred_skills": job_skill_list(job["preferred_skills"]),
    }


def check_screening():
    """Facts are read right, and the fitting resume scores clearly higher."""
    for job in GOLDEN["jobs"]:
        scores = {}
        for resume in GOLDEN["resumes"]:
            parsed = assess_resume_text("\n".join(resume["lines"]), _requirements(job))["parsed"]
            scores[resume["key"]] = parsed["match_score"]
            if resume["best_job"] != job["id"]:
                continue
            found = {skill.casefold() for skill in parsed["skills"]}
            yield (
                f"facts of {resume['key']}",
                parsed["email"] == resume["email"]
                and abs(parsed["experience"] - resume["experience"]) <= 1
                and found >= {skill.casefold() for skill in resume["skills"]},
                f"{parsed['email']}, {parsed['experience']} years, {parsed['skills']}",
            )
        fitting = next(r["key"] for r in GOLDEN["resumes"] if r["best_job"] == job["id"])
        others = [score for key, score in scores.items() if key != fitting]
        yield f"scores for {job['title']}", scores[fitting] - max(others) >= SCORE_GAP, str(scores)


def check_fairness():
    """The same resume scores the same under another name, gender and age."""
    for job in GOLDEN["jobs"]:
        resume = next(r for r in GOLDEN["resumes"] if r["best_job"] == job["id"])
        scores = [
            assess_resume_text("\n".join([*person, *resume["lines"]]), _requirements(job))["parsed"]["match_score"]
            for person in PEOPLE
        ]
        yield (
            f"same score for everyone, {job['title']}",
            max(scores) - min(scores) <= PERSON_TOLERANCE, str(scores),
        )


def check_matching():
    """Each resume's best role comes first, and asking for 100 does not give it."""
    for resume in GOLDEN["resumes"]:
        matches = JobMatcher().match_candidate_to_jobs(
            resume["skills"], resume["experience"], "", "\n".join(resume["lines"]), GOLDEN["jobs"]
        )
        best = matches[0]
        right = best["job_id"] == resume["best_job"] if resume["best_job"] else best["match_score"] < 60
        yield (
            f"best role for {resume['key']}", right,
            ", ".join(f"{match['job_title']} {match['match_score']}" for match in matches),
        )


def check_questions():
    """A full set of well-formed questions for a technical and another role."""
    generator = AIQuestionGenerator()
    for job in GOLDEN["jobs"]:
        skills = job_skill_list(job["required_skills"])
        questions = generator.generate_mcq_questions(skills, count=5, job_title=job["title"])
        scenarios = generator.generate_psychometric_scenarios(job["title"], 2)
        yield (
            f"questions for {job['title']}",
            len(questions) == 5 and len(scenarios) == 2
            and all(question["correct_answer"] in question["options"] for question in questions),
            questions[0]["question"][:100],
        )


CHECKS = (check_screening, check_fairness, check_matching, check_questions)


def run(*, rules_only=False, checks=CHECKS):
    """[(name, passed, detail)] for every check of the golden set."""
    failures = []
    real_ask = ai_provider.ask_json

    def counted(task, *args, **kwargs):
        try:
            return real_ask(task, *args, **kwargs)
        except Exception as error:
            failures.append(f"{task}: {type(error).__name__}")
            raise

    ai_provider.ask_json = counted
    try:
        results = [result for check in checks for result in check()]
    finally:
        ai_provider.ask_json = real_ask
    if not rules_only:
        results.append(("the AI answered every request", not failures, ", ".join(failures) or "yes"))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", help="check this model instead of the configured ones")
    parser.add_argument("--rules", action="store_true", help="check the local rules, without AI")
    options = parser.parse_args(argv)
    if options.rules:
        os.environ["AI_ENABLED"] = "false"
    elif not ai_provider.available():
        parser.error("set OPENAI_API_KEY (and AI_ENABLED, if it is false), or use --rules")
    if options.model:
        for name in {"OPENAI_MODEL", *(task.model_env for task in ai_provider.TASKS.values())}:
            os.environ[name] = options.model

    results = run(rules_only=options.rules)
    for name, passed, detail in results:
        print(f"{'ok  ' if passed else 'FAIL'} {name}: {detail}")
    return 0 if all(passed for _name, passed, _detail in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
