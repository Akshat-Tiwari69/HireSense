"""CI must run the browser tests and the coverage floors before it deploys (#79)."""

import json
import re
from pathlib import Path

from scripts.check_coverage import FLOORS, TOTAL_FLOOR, coverage_failures, main


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPOSITORY_ROOT / ".github" / "workflows" / "quality-and-deploy.yml"


def _report(total=90.0, **percent_by_file):
    files = {name: {"summary": {"percent_covered": 99.0}} for name in FLOORS}
    for name, percent in percent_by_file.items():
        if percent is None:
            files.pop(name)
        else:
            files[name] = {"summary": {"percent_covered": percent}}
    return {"files": files, "totals": {"percent_covered": total}}


def _job(workflow, name):
    """Return one job's lines from the workflow, up to the next job."""
    match = re.search(rf"^  {name}:\n(.*?)(?=^  [a-z0-9_-]+:\n|\Z)", workflow, re.M | re.S)
    assert match, f"no {name} job"
    return match.group(1)


def test_scoring_modules_pass_at_or_above_their_floors():
    lines, failures = coverage_failures(_report(**{name: floor for name, floor in FLOORS.items()}))

    assert failures == []
    assert len(lines) == len(FLOORS) + 1


def test_a_scoring_module_below_its_floor_fails():
    _, failures = coverage_failures(_report(**{"mcq_answers.py": FLOORS["mcq_answers.py"] - 0.1}))

    assert failures == [
        f"mcq_answers.py is {FLOORS['mcq_answers.py'] - 0.1:.1f}% covered, "
        f"under its {FLOORS['mcq_answers.py']}% floor"
    ]


def test_an_unmeasured_module_or_a_low_total_fails():
    _, failures = coverage_failures(
        _report(total=TOTAL_FLOOR - 1, **{"code_harness.py": None})
    )

    assert failures == [
        "code_harness.py was not measured: no test imported it",
        f"backend total is {TOTAL_FLOOR - 1:.1f}% covered, under its {TOTAL_FLOOR}% floor",
    ]


def test_the_command_exits_non_zero_when_coverage_falls(tmp_path, capsys):
    passing = tmp_path / "passing.json"
    passing.write_text(json.dumps(_report()))
    failing = tmp_path / "failing.json"
    failing.write_text(json.dumps(_report(**{"assessment_db.py": 10.0})))

    assert main([str(passing)]) == 0
    assert main([str(failing)]) == 1
    assert "assessment_db.py is 10.0% covered" in capsys.readouterr().err


def test_every_floor_names_a_backend_module():
    backend = REPOSITORY_ROOT / "backend"

    for name in FLOORS:
        assert (backend / name).is_file(), name


def test_ci_measures_backend_coverage_and_checks_the_floors():
    backend_job = _job(WORKFLOW.read_text(), "backend")
    dev_requirements = (REPOSITORY_ROOT / "backend" / "requirements-dev.txt").read_text()

    assert "pytest --cov --cov-report=json:coverage.json" in backend_job
    assert "python scripts/check_coverage.py coverage.json" in backend_job
    # The floors assume the database-backed tests ran.
    assert "HIRESENSE_TEST_DATABASE_URL" in backend_job
    assert re.search(r"^pytest-cov==\d", dev_requirements, re.M)


def test_ci_checks_frontend_coverage():
    frontend_job = _job(WORKFLOW.read_text(), "frontend")
    package = json.loads((REPOSITORY_ROOT / "frontend" / "package.json").read_text())
    vite_config = (REPOSITORY_ROOT / "frontend" / "vite.config.js").read_text()

    assert "npm run check" in frontend_job
    assert package["scripts"]["check"].startswith("npm run test:coverage ")
    for covered in (
        "src/pages/AssessmentPage.jsx",
        "src/components/assessment/**",
        "src/lib/assessment.js",
    ):
        assert f"'{covered}'" in vite_config


def test_ci_runs_the_browser_tests_on_every_pull_request_before_deploying():
    workflow = WORKFLOW.read_text()
    e2e_job = _job(workflow, "e2e")
    deploy_job = _job(workflow, "deploy")
    e2e_package = json.loads((REPOSITORY_ROOT / "e2e" / "package.json").read_text())

    assert re.search(r"^on:\n  pull_request:", workflow, re.M)
    assert "python e2e/prepare_database.py" in e2e_job
    assert "npx playwright test" in e2e_job
    assert "needs: [backend, frontend, e2e]" in deploy_job
    # An exact version, so the browser CI installs matches the test runner.
    assert re.fullmatch(r"\d+\.\d+\.\d+", e2e_package["devDependencies"]["@playwright/test"])


def test_every_workflow_action_is_pinned_to_a_commit():
    # A tag can be moved to other code, and the deploy job holds an SSH key.
    for workflow in WORKFLOW.parent.glob("*.yml"):
        uses = re.findall(r"uses:\s*(\S+)(.*)", workflow.read_text())
        assert uses, workflow.name
        for action, comment in uses:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action), f"{workflow.name}: {action}"
            assert re.match(r"\s+# v\d+\.\d+\.\d+$", comment), f"{workflow.name}: name {action}'s version"
