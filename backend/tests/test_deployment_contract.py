"""Static checks for production deployment invariants."""

import ast
import sys
from pathlib import Path

from code_runner_config import code_runner_endpoint


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def _directives(unit_text):
    """Return a systemd unit's directives as {name: [values]}."""
    directives = {}
    for line in unit_text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        name, _, value = line.partition("=")
        directives.setdefault(name, []).append(value)
    return directives


def test_production_service_leaves_the_code_runner_switch_to_the_environment_file():
    service = (REPOSITORY_ROOT / "deploy" / "hiresense.service").read_text()

    # CODE_RUNNER_ENABLED and CODE_RUNNER_URL come from /etc/hiresense/hiresense.env.
    assert "CODE_RUNNER_ENABLED" not in service
    assert "UnsetEnvironment=DATABASE_ADMIN_URL" in service


def test_code_runner_unit_confines_candidate_code():
    unit = _directives((REPOSITORY_ROOT / "deploy" / "hiresense-runner.service").read_text())

    assert unit["User"] == ["hiresense-runner"]
    assert unit["ExecStart"] == [
        "/usr/bin/python3 -I /usr/local/lib/hiresense-runner/hiresense_runner.py"
    ]
    # Only the uid switch to the slots; no other privilege, and none can be gained.
    assert unit["CapabilityBoundingSet"] == ["CAP_SETUID CAP_SETGID"]
    assert unit["AmbientCapabilities"] == ["CAP_SETUID CAP_SETGID"]
    assert unit["NoNewPrivileges"] == ["true"]
    # No network.
    assert unit["PrivateNetwork"] == ["true"]
    assert unit["RestrictAddressFamilies"] == ["AF_UNIX"]
    # No secrets, uploads or other homes; a read-only system.
    assert unit["ProtectSystem"] == ["strict"]
    assert unit["ProtectHome"] == ["true"]
    hidden = unit["InaccessiblePaths"][0].split()
    for path in ("-/etc/hiresense", "-/var/lib/hiresense", "-/opt/hiresense"):
        assert path in hidden
    assert all("noexec" in value for value in unit["TemporaryFileSystem"])
    assert unit["ProtectProc"] == ["invisible"]
    # Caps for everything it runs, so the API keeps CPU and memory.
    assert unit["CPUQuota"] == ["50%"]
    assert unit["MemorySwapMax"] == ["0"]
    assert "MemoryMax" in unit and "TasksMax" in unit
    # A host that fails the self-test is not restarted in a loop.
    assert unit["RestartPreventExitStatus"] == ["78"]


def test_code_runner_listens_only_on_the_loopback_port_the_backend_uses(monkeypatch):
    socket_unit = _directives(
        (REPOSITORY_ROOT / "deploy" / "hiresense-runner.socket").read_text()
    )
    readme = (REPOSITORY_ROOT / "deploy" / "README.md").read_text()
    monkeypatch.delenv("CODE_RUNNER_URL", raising=False)

    assert socket_unit["ListenStream"] == ["127.0.0.1:2000"]
    assert code_runner_endpoint() == "http://127.0.0.1:2000/api/v2/execute"
    assert "CODE_RUNNER_URL=http://127.0.0.1:2000/api/v2/execute" in readme


def test_code_runner_needs_only_the_system_python():
    for name in ("hiresense_runner.py", "runner_selftest.py"):
        tree = ast.parse((REPOSITORY_ROOT / "deploy" / "runner" / name).read_text())
        modules = {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            node.module.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0
        }
        assert modules <= sys.stdlib_module_names | {"__future__"}, (name, modules)


def test_abandoned_assessment_sweep_starts_in_the_worker():
    service = (REPOSITORY_ROOT / "deploy" / "hiresense.service").read_text()
    exec_start = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )

    # The sweep starts when the worker imports the app. --preload would import
    # the app in the gunicorn arbiter instead and start the sweep there.
    assert "--worker-class eventlet" in exec_start
    assert "--preload" not in exec_start


def test_example_environment_fails_closed_without_code_runner():
    example = (REPOSITORY_ROOT / "backend" / ".env.example").read_text()

    assert "CODE_RUNNER_ENABLED=false" in example
    assert "CODE_RUNNER_URL=\n" in example


def test_deployments_are_not_cancelled_mid_release():
    workflow = (
        REPOSITORY_ROOT / ".github" / "workflows" / "quality-and-deploy.yml"
    ).read_text()

    assert "cancel-in-progress: false" in workflow


def test_deploy_supports_prepare_before_activation_for_explicit_migrations():
    deploy = (REPOSITORY_ROOT / "deploy" / "deploy-hiresense").read_text()

    preparation = deploy.index('if [[ "$prepare_only" == "1" ]]')
    activation = deploy.index('ln -sfn "$release_dir"')

    assert "--prepare-only" in deploy
    assert preparation < activation
    assert '"${SUDO_USER:-root}" == "hiresense-deploy"' in deploy
    assert '! -user root -o \\( ! -type l -a -perm /022 \\)' in deploy


def test_github_deploy_key_is_restricted_to_a_validated_sha():
    workflow = (
        REPOSITORY_ROOT / ".github" / "workflows" / "quality-and-deploy.yml"
    ).read_text()
    forced_command = (
        REPOSITORY_ROOT / "deploy" / "hiresense-deploy-ssh"
    ).read_text()

    assert '"deploy $GITHUB_SHA"' in workflow
    assert "SSH_ORIGINAL_COMMAND" in forced_command
    assert "^[0-9a-f]{40}$" in forced_command
    assert 'exec sudo /usr/local/sbin/deploy-hiresense "$release_sha"' in forced_command


def test_ci_fails_on_known_vulnerable_dependencies():
    workflow = (
        REPOSITORY_ROOT / ".github" / "workflows" / "quality-and-deploy.yml"
    ).read_text()
    dev_requirements = (REPOSITORY_ROOT / "backend" / "requirements-dev.txt").read_text()

    assert "pip-audit -r backend/requirements.txt" in workflow
    assert "npm audit --omit=dev --audit-level=high" in workflow
    assert "pip-audit==" in dev_requirements


def test_monitor_runs_every_minute_with_no_privileges_or_app_secrets():
    unit = _directives((REPOSITORY_ROOT / "deploy" / "hiresense-monitor.service").read_text())
    timer = _directives((REPOSITORY_ROOT / "deploy" / "hiresense-monitor.timer").read_text())

    assert unit["Type"] == ["oneshot"]
    assert unit["DynamicUser"] == ["true"]
    assert unit["CapabilityBoundingSet"] == [""]
    assert unit["NoNewPrivileges"] == ["true"]
    assert unit["ProtectSystem"] == ["strict"]
    # Its own settings only; the application's secrets stay out of reach.
    assert unit["EnvironmentFile"] == ["-/etc/hiresense/monitor.env"]
    assert "-/etc/hiresense/hiresense.env" in unit["InaccessiblePaths"][0].split()
    assert unit["ExecStart"] == [
        "/usr/bin/python3 -I /usr/local/lib/hiresense-monitor/hiresense_monitor.py"
    ]
    # Finishes well inside the minute, so runs never queue up.
    assert unit["TimeoutStartSec"] == ["50s"]
    assert timer["OnUnitActiveSec"] == ["1min"]


def test_journald_keeps_a_bounded_month_of_logs():
    journald = _directives((REPOSITORY_ROOT / "deploy" / "journald-hiresense.conf").read_text())

    assert journald["MaxRetentionSec"] == ["30day"]
    assert journald["SystemMaxUse"] == ["1G"]


def test_monitor_install_steps_match_the_unit():
    readme = (REPOSITORY_ROOT / "deploy" / "README.md").read_text()
    runbook = (REPOSITORY_ROOT / "deploy" / "RUNBOOK.md").read_text()

    assert "/usr/local/lib/hiresense-monitor/hiresense_monitor.py" in readme
    assert "deploy/monitor/monitor.env.example" in readme
    assert "/etc/systemd/journald.conf.d/hiresense.conf" in readme
    assert "--test-alert" in readme
    # Alerts point at the runbook; it covers every check the monitor runs.
    for heading in ("Backend", "Code runner", "Server errors", "Email delivery",
                    "Background tasks", "Disk space", "Failed timer job", "Heartbeat"):
        assert f"## {heading}" in runbook, heading
