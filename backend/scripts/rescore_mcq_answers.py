"""Re-grade saved MCQ answers with the canonical answer-key resolver.

Before v1.0, grading treated a stored answer of "A"-"D" or "0"-"3" as a letter
or position even when it was the text of a different option (issue #56). This
script re-grades every saved MCQ answer and reports which assessments change.

Dry run (default) prints the report and changes nothing:

    python scripts/rescore_mcq_answers.py

--apply rewrites ``mcq_responses.is_correct`` and, for completed assessments,
moves the technical and overall scores and the automated recommendation by the
MCQ difference only. Coding and psychometric results, and any final decision a
reviewer already recorded, are left as they are.

On the production host, run it with the service's environment:

    sudo systemd-run --pipe --wait --quiet --uid=hiresense --gid=hiresense \\
        -p EnvironmentFile=/etc/hiresense/hiresense.env \\
        -p UnsetEnvironment=DATABASE_ADMIN_URL \\
        -p WorkingDirectory=/opt/hiresense/current/backend \\
        -E PYTHONDONTWRITEBYTECODE=1 \\
        /opt/hiresense/current/.venv/bin/python scripts/rescore_mcq_answers.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import assessment_settings  # noqa: E402
from mcq_answers import resolve_correct_letter  # noqa: E402


@dataclass
class RescorePlan:
    assessment_id: int
    status: str
    changed_question_ids: list[int] = field(default_factory=list)
    corrected: dict[int, bool] = field(default_factory=dict)
    mcq_before: float = 0.0
    mcq_after: float = 0.0
    technical_before: float | None = None
    technical_after: float | None = None
    overall_before: float | None = None
    overall_after: float | None = None
    recommendation_before: str | None = None
    recommendation: tuple[str, str, str] | None = None
    final_decision: str | None = None

    @property
    def changes_scores(self) -> bool:
        return self.overall_before is not None and self.overall_after is not None

    def describe(self) -> str:
        parts = [
            f"assessment {self.assessment_id} ({self.status}): "
            f"{len(self.changed_question_ids)} answer(s) re-graded, "
            f"MCQ {self.mcq_before:.1f}% -> {self.mcq_after:.1f}%"
        ]
        if self.changes_scores:
            parts.append(
                f"technical {self.technical_before:.1f} -> {self.technical_after:.1f}, "
                f"overall {self.overall_before:.1f} -> {self.overall_after:.1f}"
            )
            if self.recommendation and self.recommendation[0] != self.recommendation_before:
                parts.append(
                    f"recommendation {self.recommendation_before!r} -> "
                    f"{self.recommendation[0]!r}"
                )
        if self.final_decision:
            parts.append(f"final decision already recorded: {self.final_decision}")
        return "; ".join(parts)


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))


def _mcq_percent(correct: int, assigned: int) -> float:
    return 0.0 if not assigned else min(correct, assigned) / assigned * 100


def plan_rescore(
    assessment_id: int,
    status: str,
    questions_data: object,
    responses: list[tuple[int, str, bool]],
    *,
    is_technical_role: bool = True,
    technical_score: float | None = None,
    overall_score: float | None = None,
    recommendation: str | None = None,
    final_decision: str | None = None,
    settings: dict | None = None,
) -> RescorePlan | None:
    """Return what re-grading would change for one assessment, or None."""
    if isinstance(questions_data, str):
        questions_data = json.loads(questions_data)
    mcq_questions = (
        questions_data.get("mcq_questions") if isinstance(questions_data, dict) else None
    )
    if not isinstance(mcq_questions, list) or not mcq_questions:
        return None
    by_id = {}
    for question in mcq_questions:
        try:
            by_id[int(question.get("id"))] = question
        except (AttributeError, TypeError, ValueError):
            continue

    plan = RescorePlan(assessment_id=assessment_id, status=status)
    correct_before = correct_after = 0
    for question_id, selected, was_correct in responses:
        was_correct = bool(was_correct)
        letter = resolve_correct_letter(by_id.get(int(question_id)))
        # Leave answers alone when the key cannot be resolved at all.
        is_correct = was_correct if letter is None else str(selected).strip().upper() == letter
        correct_before += was_correct
        correct_after += is_correct
        if is_correct != was_correct:
            plan.changed_question_ids.append(int(question_id))
            plan.corrected[int(question_id)] = is_correct
    if not plan.changed_question_ids:
        return None

    plan.mcq_before = _mcq_percent(correct_before, len(mcq_questions))
    plan.mcq_after = _mcq_percent(correct_after, len(mcq_questions))
    plan.final_decision = final_decision
    if status == "completed" and technical_score is not None and overall_score is not None:
        # The scores move by the re-graded answers' share alone, with the
        # weights this assessment was scored with.
        scoring = assessment_settings.stored_settings(settings)
        plan.technical_before = float(technical_score)
        plan.technical_after = _clamp(
            plan.technical_before + assessment_settings.technical_score(
                scoring, plan.mcq_after - plan.mcq_before, 0.0, is_technical_role
            )
        )
        plan.overall_before = float(overall_score)
        plan.overall_after = _clamp(
            plan.overall_before
            + assessment_settings.overall_score(
                scoring, plan.technical_after - plan.technical_before, 0.0
            )
        )
        plan.recommendation_before = recommendation
        plan.recommendation = assessment_settings.recommendation(scoring, plan.overall_after)
    return plan


_ASSESSMENT_QUERY = """
    SELECT a.id, a.status, a.questions_data, COALESCE(sa.is_technical_role, TRUE),
           a.technical_score, a.overall_score, a.automated_recommendation,
           a.final_decision, a.assessment_settings
    FROM assessments a
    LEFT JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
    WHERE a.id = %s
"""


def _plan_for(cursor, assessment_id: int, *, lock: bool) -> RescorePlan | None:
    cursor.execute(_ASSESSMENT_QUERY + (" FOR UPDATE OF a" if lock else ""), (assessment_id,))
    row = cursor.fetchone()
    if not row:
        return None
    (
        _id, status, questions_data, is_technical, technical, overall,
        recommendation, final_decision, settings,
    ) = row
    cursor.execute(
        "SELECT question_id, selected_answer, is_correct FROM mcq_responses "
        "WHERE assessment_id = %s ORDER BY question_id",
        (assessment_id,),
    )
    return plan_rescore(
        assessment_id,
        status,
        questions_data,
        cursor.fetchall(),
        is_technical_role=bool(is_technical),
        technical_score=technical,
        overall_score=overall,
        recommendation=recommendation,
        final_decision=final_decision,
        settings=settings,
    )


def _apply(cursor, plan: RescorePlan) -> None:
    for question_id, is_correct in plan.corrected.items():
        cursor.execute(
            "UPDATE mcq_responses SET is_correct = %s "
            "WHERE assessment_id = %s AND question_id = %s",
            (is_correct, plan.assessment_id, question_id),
        )
    if plan.changes_scores:
        recommendation, rationale, next_step = plan.recommendation
        cursor.execute(
            """
            UPDATE assessments
            SET technical_score = %s, overall_score = %s,
                automated_recommendation = %s, automated_rationale = %s,
                recommended_next_step = %s
            WHERE id = %s
            """,
            (
                plan.technical_after,
                plan.overall_after,
                recommendation,
                rationale,
                next_step,
                plan.assessment_id,
            ),
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--apply", action="store_true", help="write the corrections (default: report only)"
    )
    args = parser.parse_args(argv)

    if "DATABASE_URL" not in os.environ:
        from dotenv import load_dotenv

        backend_dir = Path(__file__).resolve().parent.parent
        load_dotenv(backend_dir / "local.env") or load_dotenv(backend_dir / ".env")
    from db_config import db_connection

    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT assessment_id FROM mcq_responses ORDER BY assessment_id"
        )
        assessment_ids = [row[0] for row in cursor.fetchall()]
        conn.rollback()

        plans = []
        for assessment_id in assessment_ids:
            plan = _plan_for(cursor, assessment_id, lock=args.apply)
            if plan and args.apply:
                _apply(cursor, plan)
                conn.commit()
            else:
                conn.rollback()
            if plan:
                plans.append(plan)
                print(plan.describe())

    verb = "Updated" if args.apply else "Would update"
    print(
        f"\nChecked {len(assessment_ids)} assessment(s) with MCQ answers. "
        f"{verb} {len(plans)}."
    )
    if plans and not args.apply:
        print("Run again with --apply to write these corrections.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
