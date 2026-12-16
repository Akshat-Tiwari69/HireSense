"""Fail when tests stop covering the code that grades and scores assessments.

CI runs the backend tests with coverage, including the database-backed ones,
and then this check:

    pytest --cov --cov-report=json:coverage.json
    python scripts/check_coverage.py coverage.json

Each module below must keep at least its floor (the percent of its statements
that the tests run), and so must the backend as a whole. The floors sit a few
points under the measured values, so ordinary changes pass while losing the
tests of grading or scoring fails. Raise a floor when coverage rises.

Without HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL the
database-backed tests are skipped, and the numbers here are not meaningful.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

FLOORS = {
    # Which option is the right one, however the answer key is written (#56).
    "mcq_answers.py": 95,
    # Comparing a program's output with the expected answer (#57).
    "code_harness.py": 80,
    # Saving and grading each answer, and running candidate code.
    "interviewee_answers.py": 78,
    # Section, technical and overall scores, and the final decision.
    "assessment_db.py": 70,
    # The reviewer's question-by-question breakdown (#65).
    "assessment_review.py": 82,
    # The integrity summary and proctor verdicts beside the scores (#66).
    "session_integrity.py": 90,
}
TOTAL_FLOOR = 74


def coverage_failures(report: dict) -> tuple[list[str], list[str]]:
    """Return (lines to print, failures) for a coverage.py JSON report."""
    files = report.get("files", {})
    lines = []
    failures = []

    def check(label: str, covered: float, floor: float) -> None:
        verdict = "ok" if covered >= floor else "below its floor"
        lines.append(f"{label:24} {covered:5.1f}%  (floor {floor}%)  {verdict}")
        if covered < floor:
            failures.append(f"{label} is {covered:.1f}% covered, under its {floor}% floor")

    for name, floor in FLOORS.items():
        summary = files.get(name, {}).get("summary")
        if summary is None:
            lines.append(f"{name:24} not measured")
            failures.append(f"{name} was not measured: no test imported it")
            continue
        check(name, summary["percent_covered"], floor)
    check("backend total", report["totals"]["percent_covered"], TOTAL_FLOOR)
    return lines, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "report",
        nargs="?",
        default="coverage.json",
        help="coverage.py JSON report (default: coverage.json)",
    )
    args = parser.parse_args(argv)

    report = json.loads(Path(args.report).read_text())
    lines, failures = coverage_failures(report)
    print("\n".join(lines))
    if failures:
        print("\nCoverage fell:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
