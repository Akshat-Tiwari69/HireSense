"""Static checks for production deployment invariants."""

import ast
import re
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
    # The only privileged step is this fixed command: the dynamic user cannot
    # reach systemd's bus, so root records the units' states for it first.
    assert unit["ExecStartPre"] == [
        "-+/usr/bin/python3 -I /usr/local/lib/hiresense-monitor/hiresense_monitor.py --save-unit-states"
    ]
    assert unit["RuntimeDirectory"] == ["hiresense-monitor"]
    assert "MONITOR_UNIT_STATES_FILE=/run/hiresense-monitor/unit-states.json" in unit["Environment"]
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


def test_backups_run_nightly_with_their_own_account_and_only_the_access_they_need():
    unit = _directives((REPOSITORY_ROOT / "deploy" / "hiresense-backup.service").read_text())
    timer = _directives((REPOSITORY_ROOT / "deploy" / "hiresense-backup.timer").read_text())

    assert unit["Type"] == ["oneshot"]
    assert unit["User"] == ["hiresense-backup"]
    # Missing settings fail the unit, and a failed unit alerts.
    assert unit["EnvironmentFile"] == ["/etc/hiresense/backup.env"]
    assert unit["ExecStart"] == [
        "/usr/bin/python3 -I /usr/local/lib/hiresense-backup/hiresense_backup.py run"
    ]
    # It reads uploads the API wrote as 0600, and can do nothing else as root could.
    assert unit["AmbientCapabilities"] == unit["CapabilityBoundingSet"] == ["CAP_DAC_READ_SEARCH"]
    assert unit["NoNewPrivileges"] == ["true"]
    assert unit["ProtectSystem"] == ["strict"]
    hidden = unit["InaccessiblePaths"][0].split()
    for secret in ("-/etc/hiresense/hiresense.env", "-/etc/hiresense/monitor.env", "-/etc/shadow"):
        assert secret in hidden
    # The monitor (another account) reads status.json there.
    assert unit["StateDirectoryMode"] == ["0755"]
    assert timer["OnCalendar"] == ["*-*-* 02:15:00 Asia/Kolkata"]
    assert timer["Persistent"] == ["true"]


def test_the_quarterly_restore_drill_never_touches_live_data():
    unit = _directives((REPOSITORY_ROOT / "deploy" / "hiresense-backup-drill.service").read_text())
    timer = _directives((REPOSITORY_ROOT / "deploy" / "hiresense-backup-drill.timer").read_text())

    assert unit["ExecStart"] == [
        "/usr/bin/python3 -I /usr/local/lib/hiresense-backup/hiresense_backup.py drill"
    ]
    assert unit["CapabilityBoundingSet"] == [""]
    assert unit["PrivateTmp"] == ["true"]  # the restored copy is deleted with the unit's /tmp
    assert "-/var/lib/hiresense" in unit["InaccessiblePaths"][0].split()
    assert timer["OnCalendar"] == ["*-01,04,07,10-08 04:15:00 Asia/Kolkata"]


def test_backup_install_and_restore_steps_match_the_units():
    readme = (REPOSITORY_ROOT / "deploy" / "README.md").read_text()
    restore = (REPOSITORY_ROOT / "deploy" / "RESTORE.md").read_text()
    runbook = (REPOSITORY_ROOT / "deploy" / "RUNBOOK.md").read_text()

    assert "/usr/local/lib/hiresense-backup/hiresense_backup.py" in readme
    assert "deploy/backup/backup.env.example" in readme
    assert "useradd --system" in readme and "hiresense-backup" in readme
    assert "restore-database" in restore and "run_migration.py --upgrade" in restore
    assert "password manager" in restore
    assert "## Backups" in runbook


def test_deploys_check_the_caddy_site_file_before_activation_and_smoke_test_after():
    deploy = (REPOSITORY_ROOT / "deploy" / "deploy-hiresense").read_text()
    order = [
        'find "$dist" ! -type f ! -type d -print -quit',          # plain files only, also for --prepare-only
        'if [[ "$prepare_only" == "1" ]]',
        'python3 -I "$CADDY_POLICY" check --installed "$CADDY_SITE" --candidate "$candidate_site"',
        'ln -sfn "$release_dir" "$APP_ROOT/current.next"',          # activation
        'curl --fail-with-body',                                    # readiness
        'install -m 0644 -o root -g root -- "$candidate_site" "$CADDY_SITE.next"',
        'systemctl reload caddy',
        '--after-deploy',                                           # the public smoke test
        'find "$RELEASES" -mindepth 1',                             # pruning, once it all passed
    ]
    position = deploy.index("readonly DEPLOY_STATE")
    for marker in order:  # each step comes after the one before it
        position = deploy.index(marker, position)

    # The policy is the root's own copy, never the release's.
    assert "readonly CADDY_POLICY=/usr/local/lib/hiresense-deploy/caddy_site_policy.py" in deploy
    assert "readonly CADDY_SITE=/etc/caddy/sites.d/hiresense.caddy" in deploy
    # Every failure after activation restores the Caddy file and the release.
    assert "trap 'echo \"The deploy failed during activation.\" >&2; rollback' ERR" in deploy
    # A failed start, readiness check, Caddy reload or smoke test.
    assert len(re.findall(r"\n\s+rollback\n\s+exit 1\n", deploy)) == 4
    assert 'runuser -u "$SERVICE_USER" -- python3 -I "$checker" --after-deploy' in deploy
    assert "sudo hiresense-db-upgrade $release_sha" in deploy


def test_deploy_state_is_never_the_deploy_accounts_home():
    """The deploy makes its state folder root:root 0700. Before 1.0.0 that folder
    was /var/lib/hiresense-deploy, the deploy account's home, so the first deploy
    that changed the Caddy site file locked the account out of SSH."""
    deploy = (REPOSITORY_ROOT / "deploy" / "deploy-hiresense").read_text()
    readme = (REPOSITORY_ROOT / "deploy" / "README.md").read_text()

    assert "readonly DEPLOY_STATE=/var/lib/hiresense-deploy-state" in deploy
    assert "readonly DEPLOY_STATE=/var/lib/hiresense-deploy\n" not in deploy
    # Refused before anything changes: ahead of the lock, the build and activation.
    guard = deploy.index('getent passwd | awk -F: -v dir="$DEPLOY_STATE"')
    assert guard < deploy.index("exec 9>/run/lock/hiresense-deploy.lock")
    assert guard < deploy.index('ln -sfn "$release_dir"')
    assert deploy.index('install -d -m 0700 -o root -g root "$DEPLOY_STATE"') > guard
    # The README names the same folder and how to give a taken-over home back.
    assert "/var/lib/hiresense-deploy-state/hiresense.caddy.previous" in readme
    assert "sudo chown hiresense-deploy: /var/lib/hiresense-deploy" in readme


def test_deploy_tools_install_steps_match_their_paths():
    readme = (REPOSITORY_ROOT / "deploy" / "README.md").read_text()
    deploy = (REPOSITORY_ROOT / "deploy" / "deploy-hiresense").read_text()
    upgrade = (REPOSITORY_ROOT / "deploy" / "hiresense-db-upgrade").read_text()

    assert '"$release/deploy/caddy_site_policy.py" \\\n  /usr/local/lib/hiresense-deploy/caddy_site_policy.py' in readme
    assert '"$release/deploy/deploy-hiresense" /usr/local/sbin/deploy-hiresense' in readme
    assert '"$release/deploy/hiresense-db-upgrade" /usr/local/sbin/hiresense-db-upgrade' in readme
    assert 'DEPLOY = "/usr/local/sbin/deploy-hiresense"' in upgrade
    assert '"--prepare-only", "--allow-non-main"' in upgrade
    # Only an administrator may prepare a commit that is not on main.
    assert '"${SUDO_USER:-root}" == "hiresense-deploy"' in deploy


def test_the_outside_check_compares_headers_with_the_caddy_site_file():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "production-health.yml").read_text()

    assert "deploy/Caddyfile.hiresense" in workflow.split("sparse-checkout:")[1].split("sparse-checkout-cone-mode")[0]
    assert '--expect-headers-from deploy/Caddyfile.hiresense "$SITE_URL"' in workflow


def test_ci_tests_the_site_policy_with_a_pinned_caddy():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "quality-and-deploy.yml").read_text()

    assert re.search(
        r'echo "[0-9a-f]{64}  /tmp/caddy_2\.11\.9_linux_amd64\.tar\.gz" \| sha256sum -c -', workflow
    )
