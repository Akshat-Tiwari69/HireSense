"""The backup job in deploy/backup: what it runs, what it records, and a real round trip."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
BACKUP_PATH = REPOSITORY_ROOT / "deploy" / "backup" / "hiresense_backup.py"
_spec = importlib.util.spec_from_file_location("hiresense_backup", BACKUP_PATH)
backup = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = backup  # dataclasses look the module up while loading
_spec.loader.exec_module(backup)

DATABASE_PASSWORD = "db-pass-1234"
DATABASE_URL = (
    f"postgresql://hiresense_app.project:{DATABASE_PASSWORD}@pooler.example.com:5432/postgres"
    "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/supabase.crt"
)
TOC = """;
; Archive created at 2026-12-15 02:15:03 UTC
;     dbname: postgres
;     Format: CUSTOM
;     Dumped from database version: 16.15 (Ubuntu 16.15-0ubuntu0.24.04.1)
;     Dumped by pg_dump version: 16.15 (Ubuntu 16.15-0ubuntu0.24.04.1)
;
6; 2615 2200 SCHEMA - public pg_database_owner
3455; 0 0 COMMENT - SCHEMA public pg_database_owner
215; 1259 16390 TABLE public candidates postgres
216; 1259 16400 TABLE public schema_migrations postgres
3400; 0 16390 TABLE DATA public candidates postgres
3401; 0 16400 TABLE DATA public schema_migrations postgres
3402; 0 0 SEQUENCE SET public candidates_id_seq postgres
3500; 2606 16500 CONSTRAINT public candidates candidates_pkey postgres
3504; 0 16390 ROW SECURITY public candidates postgres
3505; 3256 16510 POLICY public candidates hiresense_backend_access postgres
3506; 0 0 ACL - SCHEMA public pg_database_owner
3507; 0 0 DEFAULT ACL - DEFAULT PRIVILEGES FOR TABLES public postgres
3508; 0 0 ACL public TABLE candidates postgres
"""


def _environ(tmp_path, **overrides):
    uploads = tmp_path / "uploads"
    uploads.mkdir(exist_ok=True)
    environ = {
        "PATH": os.environ.get("PATH", ""),
        "RESTIC_REPOSITORY": "s3:https://s3.example.com/hiresense-backups",
        "RESTIC_PASSWORD": "restic-secret",
        "AWS_ACCESS_KEY_ID": "key-id",
        "AWS_SECRET_ACCESS_KEY": "storage-secret",
        "BACKUP_DATABASE_URL": DATABASE_URL,
        "BACKUP_UPLOADS_DIR": str(uploads),
        "BACKUP_STATE_DIR": str(tmp_path / "state"),
    }
    environ.update(overrides)
    return environ


class FakeTools:
    """Stands in for restic, pg_dump, pg_restore and psql, and records every call."""

    def __init__(self, *, version="0.16.4", gaps="", toc=TOC, backup_code=0, backup_stderr="",
                 failures=None, public_tables="0", restore_tree=None, server=16, client=16):
        self.version, self.gaps, self.toc = version, gaps, toc
        self.backup_code, self.backup_stderr = backup_code, backup_stderr
        # "program" or "program command" -> what it prints to stderr as it fails
        self.failures, self.public_tables, self.restore_tree = failures or {}, public_tables, restore_tree
        self.server, self.client = server, client
        self.calls, self.use_lists = [], []

    def commands(self):
        return [" ".join(args[:2]) for args, _env in self.calls]

    def __call__(self, args, env=None, **_kwargs):
        args = [str(arg) for arg in args]
        self.calls.append((args, dict(env or {})))
        done = lambda code=0, out="", err="": subprocess.CompletedProcess(args, code, out, err)  # noqa: E731
        program, command = args[0], args[1]
        failure = self.failures.get(f"{program} {command}", self.failures.get(program))
        if failure is not None:
            return done(1, err=failure)
        if program == "restic" and command == "version":
            return done(out=f"restic {self.version} compiled with go1.22.2 on linux/arm64\n")
        if program == "restic" and command == "backup":
            summary = {"message_type": "summary", "total_files_processed": 12, "total_bytes_processed": 3_456_789,
                       "data_added": 1_000, "snapshot_id": "1a2b3c4d5e6f7a8b9c0d"}
            return done(self.backup_code, json.dumps(summary) + "\n", self.backup_stderr)
        if program == "restic" and command == "snapshots":
            paths = list(self.restore_tree or {})
            return done(out=json.dumps([{"id": "1a2b3c4d5e6f", "short_id": "1a2b3c4d",
                                         "time": "2026-12-15T20:47:00Z", "paths": paths}]))
        if program == "restic" and command == "restore":
            target = Path(args[args.index("--target") + 1])
            for folder, files in (self.restore_tree or {}).items():
                for name, content in files.items():
                    path = target / folder.lstrip("/") / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
            return done()
        if program == "psql":
            if any(arg.startswith("--command=SELECT count(*)") for arg in args):
                return done(out=f"{self.public_tables}|{self.server}\n")
            return done(out=self.gaps)
        if program == "pg_dump":
            Path(next(arg for arg in args if arg.startswith("--file=")).split("=", 1)[1]).write_bytes(b"PGDMP" * 50)
            return done()
        if program == "pg_restore" and command == "--version":
            return done(out=f"pg_restore (PostgreSQL) {self.client}.2 (Ubuntu {self.client}.2-1)\n")
        if program == "pg_restore" and "--list" in args:
            return done(out=self.toc)
        if program == "pg_restore" and any(arg.startswith("--use-list=") for arg in args):
            listing = next(arg for arg in args if arg.startswith("--use-list=")).split("=", 1)[1]
            self.use_lists.append(Path(listing).read_text())
            return done()
        return done()


def _run(tmp_path, tools, **overrides):
    environ = _environ(tmp_path, **overrides)
    settings = backup.Settings.from_environ(environ)
    code = backup.backup(settings, environ, runner=tools, clock=lambda: 1_797_369_300.0)
    return code, settings, backup.load_status(settings.status_path)


# ------------------------------------------------------------------ the nightly run


def test_the_nightly_run_dumps_checks_stores_prunes_and_verifies(tmp_path, capsys):
    tools = FakeTools()
    code, settings, status = _run(tmp_path, tools)

    assert code == 0
    assert tools.commands() == [
        "restic version", "restic unlock", "psql --no-psqlrc", "pg_dump --format=custom",
        "pg_restore --list", "pg_restore --file=/dev/null", "restic backup", "restic forget", "restic check",
    ]
    calls = {" ".join(args[:2]): args for args, _env in tools.calls}
    dump = calls["pg_dump --format=custom"]
    assert "--schema=public" in dump and "--enable-row-security" in dump and "--no-password" in dump
    stored = calls["restic backup"]
    # The dump and the uploads go into one snapshot, so rows and files match.
    assert stored[-2:] == [str(settings.work_dir), str(settings.uploads_dir)]
    assert ["--host", "hiresense"] == stored[stored.index("--host"):stored.index("--host") + 2]
    assert "--retry-lock" in stored
    forget = calls["restic forget"]
    assert forget[forget.index("--keep-daily"):] == [
        "--keep-daily", "7", "--keep-weekly", "4", "--keep-monthly", "6"]
    assert calls["restic check"][-1] == "--read-data-subset=5%"

    success = status["last_success"]
    assert status["last_run"]["ok"] is True
    assert (success["snapshot"], success["files"], success["bytes"], success["tables"]) == (
        "1a2b3c4d", 12, 3_456_789, 2)
    assert oct(settings.status_path.stat().st_mode & 0o777) == "0o644"  # the monitor reads it
    assert oct(settings.work_dir.stat().st_mode & 0o777) == "0o700"
    assert not (settings.work_dir / backup.DUMP_NAME).exists()  # no plain copy stays behind
    assert "Backup 1a2b3c4d finished" in capsys.readouterr().out


def test_passwords_stay_off_command_lines_and_each_tool_gets_only_its_own_secrets(tmp_path):
    tools = FakeTools()
    _run(tmp_path, tools)

    for args, env in tools.calls:
        assert not any(DATABASE_PASSWORD in arg or "restic-secret" in arg for arg in args), args
        if args[0] in ("pg_dump", "psql"):
            assert env["PGPASSWORD"] == DATABASE_PASSWORD
            assert ("--dbname=postgresql://hiresense_app.project@pooler.example.com:5432/postgres"
                    "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/supabase.crt") in args
        if args[0] in ("pg_dump", "psql", "pg_restore"):
            assert not {"RESTIC_PASSWORD", "AWS_SECRET_ACCESS_KEY", "BACKUP_DATABASE_URL"} & set(env)
        if args[0] == "restic":
            assert env["RESTIC_PASSWORD"] == "restic-secret"
            assert not {"BACKUP_DATABASE_URL", "PGPASSWORD"} & set(env)


def test_rows_hidden_by_row_security_stop_the_backup_and_keep_the_last_success(tmp_path):
    _run(tmp_path, FakeTools())
    tools = FakeTools(gaps="audit_log\n")
    code, _settings, status = _run(tmp_path, tools)

    assert code == 1
    assert "pg_dump --format=custom" not in tools.commands()
    assert "restic backup" not in tools.commands()
    assert status["last_run"]["ok"] is False
    assert "audit_log" in status["last_run"]["error"]
    assert status["last_success"]["snapshot"] == "1a2b3c4d"


def test_unreadable_files_fail_the_night_and_the_status_file_leaves_their_names_out(tmp_path, capsys):
    uploads = tmp_path / "uploads"
    tools = FakeTools(backup_code=3, backup_stderr=(
        f"error: open {uploads}/9f1c_Priya_Sharma_Resume.pdf: permission denied\n"
        "Warning: at least one source file could not be read\n"))
    code, _settings, status = _run(tmp_path, tools)

    assert code == 1
    assert "incomplete" in status["last_run"]["error"]
    assert "Priya" not in status["last_run"]["error"]  # status.json is readable by other users
    assert f"{uploads}/..." in status["last_run"]["error"]
    assert "Priya_Sharma" in capsys.readouterr().out  # the protected journal keeps the detail
    assert "restic forget" not in tools.commands()


def test_a_dump_without_a_table_s_data_fails(tmp_path):
    toc = TOC.replace("3401; 0 16400 TABLE DATA public schema_migrations postgres\n", "")
    code, _settings, status = _run(tmp_path, FakeTools(toc=toc))
    assert code == 1
    assert "no data for schema_migrations" in status["last_run"]["error"]


def test_a_failed_dump_reports_why_without_the_password(tmp_path):
    tools = FakeTools(failures={"pg_dump": (
        "pg_dump: error: connection to server at \"pooler.example.com\" failed\n"
        f"FATAL: password authentication failed (postgresql://hiresense_app:{DATABASE_PASSWORD}@pooler)\n")})
    code, _settings, status = _run(tmp_path, tools)
    assert code == 1
    assert status["last_run"]["error"].startswith("Could not dump the database: ")
    assert "password authentication failed" in status["last_run"]["error"]
    assert DATABASE_PASSWORD not in json.dumps(status)


def test_a_new_bucket_is_pointed_at_init(tmp_path):
    tools = FakeTools(failures={"restic unlock": (
        "Fatal: unable to open config file: Stat: The specified key does not exist.\n"
        "Is there a repository at the following location?\ns3:https://s3.example.com/hiresense-backups\n")})
    code, _settings, status = _run(tmp_path, tools)
    assert code == 1
    assert "create the repository once with `init`" in status["last_run"]["error"]


def test_old_restic_is_refused_and_0_14_runs_without_lock_waiting(tmp_path):
    code, _settings, status = _run(tmp_path, FakeTools(version="0.12.1"))
    assert code == 1
    assert "restic 0.12.1 is too old" in status["last_run"]["error"]

    tools = FakeTools(version="0.14.0")
    assert _run(tmp_path, tools)[0] == 0
    assert not any("--retry-lock" in args for args, _env in tools.calls)


def test_retention_and_the_data_check_follow_the_settings(tmp_path):
    tools = FakeTools()
    _run(tmp_path, tools, BACKUP_KEEP_WEEKLY="0", BACKUP_KEEP_MONTHLY="12", BACKUP_CHECK_PERCENT="0")
    calls = {" ".join(args[:2]): args for args, _env in tools.calls}
    forget = calls["restic forget"]
    assert forget[forget.index("--keep-daily"):] == ["--keep-daily", "7", "--keep-monthly", "12"]
    assert not any(arg.startswith("--read-data-subset") for arg in calls["restic check"])


def test_a_missing_upload_folder_fails_before_anything_is_stored(tmp_path):
    tools = FakeTools()
    code, _settings, status = _run(tmp_path, tools, BACKUP_UPLOADS_DIR=str(tmp_path / "nowhere"))
    assert code == 1
    assert "does not exist" in status["last_run"]["error"]
    assert "pg_dump --format=custom" not in tools.commands()


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"RESTIC_REPOSITORY": ""}, "RESTIC_REPOSITORY is not set"),
        ({"RESTIC_PASSWORD": ""}, "RESTIC_PASSWORD is not set"),
        ({"BACKUP_DATABASE_URL": ""}, "BACKUP_DATABASE_URL is not set"),
        ({"BACKUP_DATABASE_URL": "mysql://x@y/z"}, "must start with postgresql://"),
        ({"BACKUP_DATABASE_URL": "postgresql://app:pw@db.example.com/postgres?sslmode=require"},
         "sslmode=verify-full"),
        ({"BACKUP_UPLOADS_DIR": "uploads"}, "BACKUP_UPLOADS_DIR must be an absolute path"),
        ({"BACKUP_KEEP_DAILY": "0", "BACKUP_KEEP_WEEKLY": "0", "BACKUP_KEEP_MONTHLY": "0"}, "Keep at least one"),
        ({"BACKUP_CHECK_PERCENT": "150"}, "BACKUP_CHECK_PERCENT must be between"),
        ({"BACKUP_HOST": "a b"}, "BACKUP_HOST may use only"),
    ],
)
def test_bad_settings_are_refused(tmp_path, overrides, message, capsys):
    environ = _environ(tmp_path, **overrides)
    assert backup.main(["run"], environ=environ) == 2
    assert message in capsys.readouterr().err


def test_local_databases_need_no_tls_and_passwords_are_moved_out_of_the_url():
    environ = {"RESTIC_REPOSITORY": "/srv/repo", "RESTIC_PASSWORD_FILE": "/etc/pw",
               "BACKUP_DATABASE_URL": "postgresql://hiresense_app:pw@/hiresense?host=/run/postgresql"}
    assert backup.Settings.from_environ(environ).database_url

    clean, password = backup.connection_parts("postgres://app:p%40ss%3Aword@localhost:5432/db?sslmode=disable")
    assert (clean, password) == ("postgresql://app@localhost:5432/db?sslmode=disable", "p@ss:word")
    clean, password = backup.connection_parts("postgresql://app@db.example.com/db?password=x&sslmode=verify-full")
    assert (clean, password) == ("postgresql://app@db.example.com/db?sslmode=verify-full", "x")


# ------------------------------------------------------------------ restoring


def test_a_restore_leaves_out_grants_access_rules_and_the_existing_public_schema():
    kept = [line for line in TOC.splitlines() if line and not line.startswith(";") and backup.restorable(line)]
    descriptions = [backup.toc_description(line) for line in kept]
    assert descriptions == [
        "TABLE public candidates postgres",
        "TABLE public schema_migrations postgres",
        "TABLE DATA public candidates postgres",
        "TABLE DATA public schema_migrations postgres",
        "SEQUENCE SET public candidates_id_seq postgres",
        "CONSTRAINT public candidates candidates_pkey postgres",
        "ROW SECURITY public candidates postgres",
    ]


def test_restore_database_loads_in_one_transaction_into_an_empty_database(tmp_path, capsys):
    dump = tmp_path / backup.DUMP_NAME
    dump.write_bytes(b"PGDMP")
    tools = FakeTools()
    environ = {"PATH": os.environ.get("PATH", ""),
               "DATABASE_ADMIN_URL": "postgresql://postgres:admin-pw@db.example.com/postgres?sslmode=verify-full"}

    assert backup.restore_database(dump, environ, runner=tools) == 0
    load = next(args for args, _env in tools.calls if any(a.startswith("--use-list=") for a in args))
    for flag in ("--single-transaction", "--exit-on-error", "--no-owner", "--no-privileges"):
        assert flag in load
    assert "POLICY" not in tools.use_lists[0] and "ACL" not in tools.use_lists[0]
    assert not any("admin-pw" in arg for args, _env in tools.calls for arg in args)
    assert "run_migration.py --upgrade" in capsys.readouterr().out


def test_restore_database_never_writes_into_a_database_that_has_tables(tmp_path, capsys):
    dump = tmp_path / backup.DUMP_NAME
    dump.write_bytes(b"PGDMP")
    tools = FakeTools(public_tables="17")
    environ = {"DATABASE_ADMIN_URL": "postgresql://postgres@/hiresense?host=/run/postgresql"}

    assert backup.restore_database(dump, environ, runner=tools) == 1
    assert tools.use_lists == []
    assert "already has 17 tables" in capsys.readouterr().out


def test_restore_database_refuses_a_database_older_than_the_backup(tmp_path, capsys):
    dump = tmp_path / backup.DUMP_NAME
    dump.write_bytes(b"PGDMP")
    tools = FakeTools(server=15)
    environ = {"DATABASE_ADMIN_URL": "postgresql://postgres@/hiresense?host=/run/postgresql"}

    assert backup.restore_database(dump, environ, runner=tools) == 1
    assert tools.use_lists == []
    assert "taken from PostgreSQL 16 and this database runs PostgreSQL 15" in capsys.readouterr().out


def test_a_newer_pg_restore_that_fails_says_which_client_tools_to_use(tmp_path, capsys):
    dump = tmp_path / backup.DUMP_NAME
    dump.write_bytes(b"PGDMP")
    refused = ('pg_restore: error: could not execute query: ERROR:  unrecognized configuration parameter '
               '"transaction_timeout"\nCommand was: SET transaction_timeout = 0;')
    tools = FakeTools(client=18, failures={"pg_restore --single-transaction": refused})
    environ = {"DATABASE_ADMIN_URL": "postgresql://postgres@/hiresense?host=/run/postgresql"}

    assert backup.restore_database(dump, environ, runner=tools) == 1
    out = capsys.readouterr().out
    assert "transaction_timeout" in out
    assert "Nothing was loaded: this pg_restore is from PostgreSQL 18 and the database runs PostgreSQL 16" in out
    assert "/usr/lib/postgresql/16/bin" in out

    # The same failure with matching tools is reported as it is.
    tools = FakeTools(failures={"pg_restore --single-transaction": "pg_restore: error: out of disk"})
    assert backup.restore_database(dump, environ, runner=tools) == 1
    assert "client tools" not in capsys.readouterr().out


# ------------------------------------------------------------------ the drill


def test_copy_fields_and_stored_paths_are_read_like_the_application_does():
    assert backup.copy_field("\\N") is None
    assert backup.copy_field("a\\tb\\\\c\\nd") == "a\tb\\c\nd"

    root = "/var/lib/hiresense/uploads"
    assert backup.upload_relative_path("/uploads/violations/v_1.jpg", root) == "violations/v_1.jpg"
    assert backup.upload_relative_path(f"{root}/abc_resume.pdf", root) == "abc_resume.pdf"
    assert backup.upload_relative_path("question_banks/q.txt", root) == "question_banks/q.txt"
    assert backup.upload_relative_path("/home/someone/elsewhere.pdf", root) is None
    assert backup.upload_relative_path("../../../etc/passwd", root) is None


def test_the_dump_s_rows_file_paths_and_schema_version_are_read():
    lines = [
        "SET statement_timeout = 0;\n",
        "COPY public.candidates (id, name, resume_path, email) FROM stdin;\n",
        "1\tAsha\t/var/lib/hiresense/uploads/a.pdf\tasha@example.com\n",
        "2\tRavi\t\\N\travi@example.com\n",
        "\\.\n",
        'COPY public.schema_migrations (version, name, checksum) FROM stdin;\n',
        "1\tbaseline\tabc\n", "5\tproctoring_verdicts\tdef\n",
        "\\.\n",
    ]
    rows, paths, version = backup.read_dump_data("unused", {}, stream=lambda *_a, **_k: iter(lines))
    assert rows == {"candidates": 2, "schema_migrations": 2}
    assert paths == [("candidates", "resume_path", "/var/lib/hiresense/uploads/a.pdf")]
    assert version == 5


def _drill(tmp_path, tree, copy_lines, capsys):
    tools = FakeTools(restore_tree=tree)
    environ = _environ(tmp_path)
    settings = backup.Settings.from_environ(environ, need_database=False)
    code = backup.drill(settings, environ, runner=tools, clock=lambda: 0.0,
                        stream=lambda *_a, **_k: iter(copy_lines))
    return code, capsys.readouterr().out


def test_the_drill_passes_when_every_file_the_database_names_was_restored(tmp_path, capsys):
    uploads = str(tmp_path / "uploads")
    work = str(tmp_path / "state" / "work")
    tree = {work: {backup.DUMP_NAME: b"PGDMP"}, uploads: {"a.pdf": b"%PDF", "violations/v.jpg": b"\xff\xd8"}}
    lines = [
        "COPY public.candidates (id, resume_path) FROM stdin;\n", f"1\t{uploads}/a.pdf\n", "\\.\n",
        "COPY public.proctoring_violations (id, screenshot_path) FROM stdin;\n", "1\t/uploads/violations/v.jpg\n",
        "2\t\\N\n", "\\.\n",
    ]
    code, out = _drill(tmp_path, tree, lines, capsys)
    assert code == 0, out
    assert "Files the database points at: 2 of 2 restored." in out
    assert "Uploads: 2 files" in out


def test_the_drill_fails_when_a_file_the_database_names_is_missing(tmp_path, capsys):
    uploads = str(tmp_path / "uploads")
    work = str(tmp_path / "state" / "work")
    tree = {work: {backup.DUMP_NAME: b"PGDMP"}, uploads: {"a.pdf": b"%PDF"}}
    lines = [
        "COPY public.candidates (id, resume_path) FROM stdin;\n",
        f"1\t{uploads}/a.pdf\n", f"2\t{uploads}/gone.pdf\n", "3\t/somewhere/else.pdf\n", "\\.\n",
    ]
    code, out = _drill(tmp_path, tree, lines, capsys)
    assert code == 1
    assert "1 of 2 restored (1 stored outside the upload folder, not checked)" in out
    assert "1 files the database points at are not in the backup: candidates.resume_path" in out


def test_the_drill_fails_without_a_database_dump(tmp_path, capsys):
    tree = {str(tmp_path / "uploads"): {"a.pdf": b"%PDF"}}
    code, out = _drill(tmp_path, tree, [], capsys)
    assert code == 1
    assert "The backup has no database dump" in out


def test_the_monitor_reads_what_the_backup_writes(tmp_path):
    """The two scripts are installed separately; their status format must agree."""
    monitor_path = REPOSITORY_ROOT / "deploy" / "monitor" / "hiresense_monitor.py"
    spec = importlib.util.spec_from_file_location("hiresense_monitor_for_backup", monitor_path)
    monitor = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = monitor
    spec.loader.exec_module(monitor)

    _code, settings, _status = _run(tmp_path, FakeTools())
    monitor_settings = monitor.Settings.from_environ({
        "MONITOR_STATE_DIR": str(tmp_path / "monitor"), "MONITOR_BACKUP_STATUS": str(settings.status_path)})
    result = monitor.check_backup(monitor_settings, now=1_797_369_300.0 + 3600)
    assert (result.status, result.detail) == (
        monitor.OK, "Last good backup 1a2b3c4d finished 16 Dec 2026, 02:45 IST: 12 files, 3.3 MB.")


# ------------------------------------------------------------------ real tools

TEST_DATABASE_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
TOOLS = ("restic", "pg_dump", "pg_restore", "psql")


def _with_database(url, name):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, ""))


def _sql(url, statement):
    import psycopg2

    connection = psycopg2.connect(url)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            cursor.execute(statement)
            return cursor.fetchall() if cursor.description else None
    finally:
        connection.close()


def _migrate(mode, admin_url, app_url):
    environ = {**os.environ, "APP_ENV": "test", "DATABASE_ADMIN_URL": admin_url}
    environ.pop("DATABASE_URL", None)
    if app_url:
        environ["DATABASE_URL"] = app_url
    completed = subprocess.run(
        [sys.executable, str(REPOSITORY_ROOT / "backend" / "scripts" / "run_migration.py"), mode],
        env=environ, capture_output=True, text=True, timeout=300, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.skipif(
    not TEST_DATABASE_URL or not all(shutil.which(tool) for tool in TOOLS),
    reason="needs HIRESENSE_TEST_DATABASE_URL, restic and the PostgreSQL client tools",
)
def test_a_real_backup_restores_into_a_new_database_with_every_row_and_file(tmp_path, capsys):
    database = urlsplit(TEST_DATABASE_URL).path.lstrip("/")
    if not database.endswith(("_ci", "_test")):
        pytest.skip("HIRESENSE_TEST_DATABASE_URL must name a *_ci or *_test database")
    source_name, target_name = f"{database}_backup_source", f"{database}_backup_target"
    source, target = _with_database(TEST_DATABASE_URL, source_name), _with_database(TEST_DATABASE_URL, target_name)
    app_url = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
    for name in (source_name, target_name):
        _sql(TEST_DATABASE_URL, f'DROP DATABASE IF EXISTS "{name}"')
        _sql(TEST_DATABASE_URL, f'CREATE DATABASE "{name}"')
    try:
        _migrate("--schema", source, _with_database(app_url, source_name) if app_url else "")
        uploads = tmp_path / "uploads"
        (uploads / "question_banks").mkdir(parents=True)
        (uploads / "r1_Asha_Resume.pdf").write_bytes(b"%PDF-1.4 resume")
        (uploads / "question_banks" / "bank.txt").write_text("Q1. What is 2 + 2?")
        _sql(source, "INSERT INTO candidates (name, email, phone, resume_path) VALUES "
                     f"('Asha', 'asha@example.com', '+911234567890', '{uploads}/r1_Asha_Resume.pdf')")
        _sql(source, "INSERT INTO custom_question_bank (original_filename, file_path, questions_text) "
                     "VALUES ('bank.txt', 'question_banks/bank.txt', 'Q1. What is 2 + 2?')")

        environ = {
            "PATH": os.environ.get("PATH", ""),
            "RESTIC_REPOSITORY": str(tmp_path / "repository"),
            "RESTIC_PASSWORD": "test-only-password",
            "RESTIC_CACHE_DIR": str(tmp_path / "cache"),
            "BACKUP_DATABASE_URL": _with_database(app_url, source_name) if app_url else source,
            "BACKUP_UPLOADS_DIR": str(uploads),
            "BACKUP_STATE_DIR": str(tmp_path / "state"),
        }
        assert backup.main(["init"], environ=environ) == 0
        assert backup.main(["run"], environ=environ) == 0
        assert backup.main(["drill"], environ=environ) == 0
        out = capsys.readouterr().out
        assert "Files the database points at: 2 of 2 restored." in out
        assert "schema version" in out

        restored = tmp_path / "restored"
        subprocess.run(["restic", "restore", "latest", "--target", str(restored)], check=True,
                       env={**environ}, capture_output=True, timeout=300)
        dump = restored / str(tmp_path / "state" / "work").lstrip("/") / backup.DUMP_NAME
        assert (restored / str(uploads).lstrip("/") / "r1_Asha_Resume.pdf").read_bytes() == b"%PDF-1.4 resume"
        assert backup.restore_database(dump, {**environ, "DATABASE_ADMIN_URL": target}) == 0
        assert backup.restore_database(dump, {**environ, "DATABASE_ADMIN_URL": target}) == 1  # never twice
        _migrate("--upgrade", target, _with_database(app_url, target_name) if app_url else "")

        def table_counts(url):
            tables = [row[0] for row in _sql(url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
            return {table: _sql(url, f'SELECT count(*) FROM "{table}"')[0][0] for table in tables}

        assert table_counts(target) == table_counts(source)
        assert _sql(target, "SELECT count(*) FROM pg_policies")[0][0] == \
            _sql(source, "SELECT count(*) FROM pg_policies")[0][0]
        # Sequences carry on: a new row never reuses an id.
        new_id = _sql(target, "INSERT INTO candidates (name, email, phone, resume_path) "
                              "VALUES ('New', 'new@example.com', '+911234567891', 'x.pdf') RETURNING id")[0][0]
        assert new_id > _sql(source, "SELECT max(id) FROM candidates")[0][0]

        # A row naming a file that is not in the upload folder fails the next drill.
        _sql(source, "INSERT INTO candidates (name, email, phone, resume_path) VALUES "
                     f"('Ravi', 'ravi@example.com', '+911234567892', '{uploads}/missing.pdf')")
        assert backup.main(["run"], environ=environ) == 0
        assert backup.main(["drill"], environ=environ) == 1
        assert "missing.pdf" in capsys.readouterr().out
    finally:
        for name in (source_name, target_name):
            _sql(TEST_DATABASE_URL, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
