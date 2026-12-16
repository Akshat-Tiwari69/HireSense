"""deploy/hiresense-db-upgrade: the administrator's logged migration step."""

import importlib.machinery
import importlib.util
import io
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_loader = importlib.machinery.SourceFileLoader(
    "hiresense_db_upgrade", str(REPOSITORY_ROOT / "deploy" / "hiresense-db-upgrade")
)
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
tool = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = tool
_loader.exec_module(tool)

SHA = "0123456789abcdef0123456789abcdef01234567"
RUNTIME = (
    "postgresql://hiresense_app.abcdefgh:app-secret@aws-1-ap-south-1.pooler.supabase.com:6543/postgres"
    "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/supabase-prod-ca-2021.crt"
)
PASSWORD = "p@ss:w/rd#1"


def test_the_environment_file_is_read_like_systemd_does(tmp_path):
    env = tmp_path / "hiresense.env"
    env.write_text(
        "# comment\n; also a comment\n\nDATABASE_URL=\"postgresql://u:p@h/db?a=b\"\n"
        "SMTP_USER='x@example.com'\nEMPTY=\nBROKEN LINE\n"
    )
    assert tool.read_env_file(env) == {
        "DATABASE_URL": "postgresql://u:p@h/db?a=b", "SMTP_USER": "x@example.com", "EMPTY": "",
    }


def test_the_admin_url_reuses_the_runtime_address_with_the_postgres_login():
    url, who = tool.admin_url(RUNTIME, PASSWORD)
    assert url == (
        "postgresql://postgres.abcdefgh:p%40ss%3Aw%2Frd%231@aws-1-ap-south-1.pooler.supabase.com:5432/postgres"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/supabase-prod-ca-2021.crt"
    )
    assert who == "postgres.abcdefgh at aws-1-ap-south-1.pooler.supabase.com:5432"
    assert PASSWORD not in who

    url, who = tool.admin_url("postgresql://hiresense_app:x@db.internal/hiresense", "pw")
    assert url == "postgresql://postgres:pw@db.internal:5432/hiresense"


@pytest.mark.parametrize("runtime", ["", "mysql://u:p@h/db", "postgresql:///db", "postgresql://h/db"])
def test_a_runtime_url_it_cannot_use_stops_it(runtime):
    with pytest.raises(tool.Stop, match="not a postgresql:// URL"):
        tool.admin_url(runtime, "pw")


def test_the_migration_runs_as_a_throwaway_user_without_secrets_in_its_command():
    command = tool.migration_command("/opt/hiresense/releases/" + SHA, "upgrade")
    joined = " ".join(command)

    assert command[:5] == ["systemd-run", "--quiet", "--pipe", "--wait", "--collect"]
    assert "DynamicUser=yes" in command and "SupplementaryGroups=hiresense" in command
    assert "Environment=APP_ENV=production" in command
    assert command[-2:] == [f"/opt/hiresense/releases/{SHA}/backend/scripts/run_migration.py", "--upgrade"]
    assert f"/opt/hiresense/releases/{SHA}/.venv/bin/python" in command
    assert "DATABASE" not in joined.replace("os.environ['DATABASE_URL']", "").replace(
        "os.environ['DATABASE_ADMIN_URL']", "")


def test_the_bootstrap_hands_the_urls_from_stdin_to_the_command(tmp_path):
    script = tmp_path / "show.py"
    script.write_text(
        "import os, sys\n"
        "print(os.environ['DATABASE_URL'], os.environ['DATABASE_ADMIN_URL'], sys.argv[0] == __file__, sys.argv[1:])\n"
        "sys.exit(3)\n"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", tool.BOOTSTRAP, str(script), "--status"],
        input="runtime-url\nadmin-url\n", capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 3
    assert completed.stdout.strip() == "runtime-url admin-url True ['--status']"


def test_the_bootstrap_runs_the_real_migration_command():
    # The same path --check takes on the server, minus systemd-run.
    completed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", tool.BOOTSTRAP,
         str(REPOSITORY_ROOT / "backend" / "scripts" / "run_migration.py"), "--help"],
        input="\n\n", capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--upgrade" in completed.stdout


class _Journal:
    def __init__(self):
        self.lines, self.notes = [], []

    def line(self, text=""):
        self.lines.append(text)

    def note(self, text):
        self.lines.append(text)
        self.notes.append(text)


PENDING = "  0005 runner turns  pending\n1 pending. Apply them with --upgrade."
CURRENT = "  0005 runner turns  applied 2026-12-16 01:00\nUp to date at version 5."


def _fake_database(*answers):
    calls = []
    answers = iter(answers)

    def run(command, **kwargs):
        calls.append((command[-1], kwargs["input"]))
        code, output = next(answers)
        return subprocess.CompletedProcess(command, code, output, "")

    return run, calls


def _upgrade(tmp_path, run, **options):
    env = tmp_path / "hiresense.env"
    env.write_text(f"DATABASE_URL={RUNTIME}\n")
    journal = _Journal()
    try:
        code = tool.upgrade(
            SHA, journal, env_file=env, password_source=lambda: PASSWORD, run=run,
            prepare_release=lambda sha, journal: f"/opt/hiresense/releases/{sha}", **options,
        )
    except tool.Stop as stop:
        code = str(stop)
    return code, journal


def test_an_up_to_date_database_is_left_alone(tmp_path):
    run, calls = _fake_database((0, CURRENT))
    code, journal = _upgrade(tmp_path, run)
    assert code == 0
    assert [mode for mode, _ in calls] == ["--status"]
    assert "Nothing to do" in journal.notes[-1]


def test_pending_migrations_are_applied_and_checked(tmp_path):
    run, calls = _fake_database((1, PENDING), (0, "Applied 0005 runner turns.\nCommitted."), (0, CURRENT))
    code, journal = _upgrade(tmp_path, run)

    assert code == 0
    assert [mode for mode, _ in calls] == ["--status", "--upgrade", "--status"]
    runtime, admin = calls[0][1].splitlines()
    assert runtime == RUNTIME and admin.startswith("postgresql://postgres.abcdefgh:p%40ss")
    assert journal.notes[0] == (
        f"Migrating for release {SHA} as postgres.abcdefgh at aws-1-ap-south-1.pooler.supabase.com:5432."
    )
    assert "Applied 0005 runner turns." in journal.lines
    assert not any(PASSWORD in line or "p%40ss" in line or "app-secret" in line for line in journal.lines)


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ([(1, "Status check failed: password authentication failed")], "needs a person"),
        ([(1, "The database is empty. Install it with --schema.")], "needs a person"),
        ([(1, PENDING), (1, "Migration failed: deadlock detected")], "transaction was rolled back"),
        ([(1, PENDING), (0, "Committed."), (1, "Cannot upgrade: history differs")], "status afterwards"),
    ],
)
def test_anything_unexpected_stops_it(tmp_path, answers, reason):
    run, _ = _fake_database(*answers)
    code, journal = _upgrade(tmp_path, run)
    assert reason in code
    if "authentication" in answers[0][1]:
        assert any("check the password" in line for line in journal.lines)


def test_no_password_changes_nothing():
    class Pipe(io.StringIO):
        def isatty(self):
            return False

    with pytest.raises(tool.Stop, match="No password given"):
        tool.ask_password(stdin=Pipe("\n"))
    assert tool.ask_password(stdin=Pipe("from-a-pipe\n")) == "from-a-pipe"


def test_check_runs_the_migration_commands_help_without_the_database():
    run, calls = _fake_database((0, "usage: run_migration.py [-h] (--schema | --upgrade | --status)"))
    journal = _Journal()
    assert tool.check(SHA, journal, run=run, prepare_release=lambda sha, journal: "/r") == 0
    assert calls == [("--help", "\n\n")]
    assert journal.notes[-1].startswith("Check passed")


def test_main_needs_a_sha_and_root(monkeypatch, capsys):
    assert tool.main([]) == 64
    assert tool.main(["--check", "main"]) == 64
    assert "usage: sudo hiresense-db-upgrade" in capsys.readouterr().err
    monkeypatch.setattr(tool.os, "geteuid", lambda: 1000)
    assert tool.main([SHA]) == 77


def test_main_reports_a_stop_and_fails(monkeypatch):
    monkeypatch.setattr(tool.os, "geteuid", lambda: 0)

    def refuse(sha, journal):
        raise tool.Stop("deploy-hiresense could not prepare it.")

    monkeypatch.setattr(tool, "upgrade", refuse)
    journal = _Journal()
    assert tool.main([SHA], journal=journal) == 1
    assert journal.lines[0].endswith(f"hiresense-db-upgrade {SHA}")
    assert journal.notes == ["Stopped: deploy-hiresense could not prepare it."]


def test_the_log_is_private_and_appended(tmp_path):
    log = tmp_path / "db-upgrade.log"
    logged = []
    for text in ("first", "second"):
        journal = tool.Journal(log, out=io.StringIO(), run=lambda command, **kw: logged.append(command))
        journal.note(text)
        journal.file.close()
    assert log.read_text() == "first\nsecond\n"
    assert stat.S_IMODE(os.stat(log).st_mode) == 0o600
    assert logged == [["logger", "-t", "hiresense-db-upgrade", "first"],
                      ["logger", "-t", "hiresense-db-upgrade", "second"]]
