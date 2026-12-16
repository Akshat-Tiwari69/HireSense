#!/usr/bin/env python3
"""HireSense backups: the database and the uploaded files, encrypted, off this server.

hiresense-backup.timer runs `run` every night as the hiresense-backup user. It
dumps the database with pg_dump (as the application's own login), checks that
the dump is complete and readable, then stores it together with the upload
folder in one restic snapshot, usually in an S3-compatible bucket, so the rows
and the files they point at come from the same night. restic encrypts
everything with RESTIC_PASSWORD before it leaves the server. It then keeps
BACKUP_KEEP_DAILY, _WEEKLY and _MONTHLY snapshots, reads part of the stored
data back to check it, and writes status.json, which the monitor reads.
hiresense-backup-drill.timer runs `drill` every quarter.

It needs the system Python (3.10 or newer), restic 0.14 or newer, and the
PostgreSQL client tools (pg_dump, pg_restore and psql, at least the database
server's major version). Settings come from the environment
(/etc/hiresense/backup.env; see backup.env.example).

  hiresense_backup.py init        create the repository (once)
  hiresense_backup.py run         back up now (what the nightly timer does)
  hiresense_backup.py snapshots   list the backups that are kept
  hiresense_backup.py drill       restore the latest backup into a temporary
                                  folder and check it (the quarterly timer)
  hiresense_backup.py restore-database DUMP
                                  load a dump into a new, empty database
                                  (DATABASE_ADMIN_URL); see deploy/RESTORE.md
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

DUMP_NAME = "hiresense-database.dump"
TAG = "hiresense"
MIN_RESTIC = (0, 14)
APP_NAME = "hiresense-backup"
# Columns that name files in the upload folder (database/seed_demo.py reads the
# same three). Screenshots are stored as /uploads/<path inside the folder>.
FILE_COLUMNS = {
    "candidates": "resume_path",
    "proctoring_violations": "screenshot_path",
    "custom_question_bank": "file_path",
}
LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})
# Secrets each kind of child process never needs: restic gets no database
# credentials, and the PostgreSQL tools get none of the storage's.
DATABASE_URLS = ("BACKUP_DATABASE_URL", "DATABASE_ADMIN_URL", "DATABASE_URL")
DATABASE_SECRETS = (*DATABASE_URLS, "PGPASSWORD")
STORAGE_SECRET_PREFIXES = ("RESTIC_", "AWS_", "B2_", "AZURE_", "GOOGLE_")

# A table with row security whose rows the dumping login may not all see. pg_dump
# runs with row security on (the application's login cannot bypass it), so rows
# hidden from it would be missing from the dump without any error.
ROW_SECURITY_GAPS_SQL = """
SELECT c.relname
  FROM pg_catalog.pg_class AS c
  JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public'
   AND c.relkind IN ('r', 'p')
   AND c.relrowsecurity
   AND NOT (SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = current_user)
   AND NOT (pg_catalog.pg_has_role(current_user, c.relowner, 'USAGE') AND NOT c.relforcerowsecurity)
   AND (
        NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_policy AS p
             WHERE p.polrelid = c.oid
               AND p.polpermissive
               AND p.polcmd IN ('r', '*')
               AND pg_catalog.pg_get_expr(p.polqual, p.polrelid) = 'true'
               AND EXISTS (SELECT 1 FROM unnest(p.polroles) AS r(role_id)
                            WHERE CASE WHEN r.role_id = 0 THEN true
                                       ELSE pg_catalog.pg_has_role(current_user, r.role_id, 'USAGE')
                                  END))
     OR EXISTS (
            SELECT 1 FROM pg_catalog.pg_policy AS p
             WHERE p.polrelid = c.oid
               AND NOT p.polpermissive
               AND p.polcmd IN ('r', '*')
               AND coalesce(pg_catalog.pg_get_expr(p.polqual, p.polrelid), 'true') <> 'true'
               AND EXISTS (SELECT 1 FROM unnest(p.polroles) AS r(role_id)
                            WHERE CASE WHEN r.role_id = 0 THEN true
                                       ELSE pg_catalog.pg_has_role(current_user, r.role_id, 'USAGE')
                                  END))
   )
 ORDER BY 1
"""
RESTORE_TARGET_SQL = (
    "SELECT count(*), current_setting('server_version_num')::int / 10000 "
    "FROM pg_catalog.pg_tables WHERE schemaname = 'public'"
)
_DUMPED_FROM = re.compile(r";\s+Dumped from database version: (\d+)")
_CLIENT_VERSION = re.compile(r"\(PostgreSQL\)\s+(\d+)")


class ConfigError(ValueError):
    """A setting is missing or invalid."""


class BackupError(RuntimeError):
    """A step failed; the message says which one and why."""


def say(message):
    print(message, flush=True)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


def _number(environ, name, default, minimum, maximum, kind=int):
    raw = str(environ.get(name, "")).strip()
    if not raw:
        return default
    try:
        value = kind(raw)
    except ValueError as error:
        raise ConfigError(f"{name} must be a number") from error
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}")
    return value


def connection_parts(url, name="the database URL"):
    """Split a postgresql:// URL into (the URL without its password, the password).

    Child processes get the password in PGPASSWORD, which only this user can
    read, never on a command line, which every user on the host can see.
    """
    parts = urlsplit(str(url).strip())
    if parts.scheme not in ("postgresql", "postgres"):
        raise ConfigError(f"{name} must start with postgresql://")
    netloc, password = parts.netloc, None
    if "@" in netloc:
        userinfo, hostport = netloc.rsplit("@", 1)
        if ":" in userinfo:
            userinfo, raw_password = userinfo.split(":", 1)
            password = unquote(raw_password)
        netloc = f"{userinfo}@{hostport}"
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "password":
            password = value
        else:
            query.append((key, value))
    clean = urlunsplit(("postgresql", netloc, parts.path, urlencode(query, safe="/:"), ""))
    return clean, password


def check_database_url(url, name):
    """Remote databases must prove who they are, as the application requires."""
    clean, _password = connection_parts(url, name)
    parts = urlsplit(clean)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    host = query.get("host") or parts.hostname or ""
    if host not in LOCAL_HOSTS and not host.startswith("/") and query.get("sslmode") != "verify-full":
        raise ConfigError(f"{name} must use sslmode=verify-full for a database on another host")


@dataclass(frozen=True)
class Settings:
    database_url: str
    uploads_dir: Path
    state_dir: Path
    host: str
    keep_daily: int
    keep_weekly: int
    keep_monthly: int
    check_percent: float

    @property
    def work_dir(self):
        return self.state_dir / "work"

    @property
    def status_path(self):
        return self.state_dir / "status.json"

    @classmethod
    def from_environ(cls, environ=os.environ, *, need_database=True):
        if not any(str(environ.get(name, "")).strip() for name in ("RESTIC_REPOSITORY", "RESTIC_REPOSITORY_FILE")):
            raise ConfigError("RESTIC_REPOSITORY is not set")
        if not any(
            str(environ.get(name, "")).strip()
            for name in ("RESTIC_PASSWORD", "RESTIC_PASSWORD_FILE", "RESTIC_PASSWORD_COMMAND")
        ):
            raise ConfigError("RESTIC_PASSWORD is not set")
        database_url = str(environ.get("BACKUP_DATABASE_URL", "")).strip()
        if need_database:
            if not database_url:
                raise ConfigError("BACKUP_DATABASE_URL is not set")
            check_database_url(database_url, "BACKUP_DATABASE_URL")
        uploads_dir = Path(str(environ.get("BACKUP_UPLOADS_DIR", "/var/lib/hiresense/uploads")).strip())
        if not uploads_dir.is_absolute():
            raise ConfigError("BACKUP_UPLOADS_DIR must be an absolute path")
        state_dir = Path(
            str(environ.get("BACKUP_STATE_DIR", "")).strip()
            or str(environ.get("STATE_DIRECTORY", "")).split(":")[0]
            or "/var/lib/hiresense-backup"
        )
        if not state_dir.is_absolute():
            raise ConfigError("BACKUP_STATE_DIR must be an absolute path")
        host = str(environ.get("BACKUP_HOST", "hiresense")).strip() or "hiresense"
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", host):
            raise ConfigError("BACKUP_HOST may use only letters, digits, dots, dashes and underscores")
        keep = {
            period: _number(environ, f"BACKUP_KEEP_{period.upper()}", default, 0, 1000)
            for period, default in (("daily", 7), ("weekly", 4), ("monthly", 6))
        }
        if not any(keep.values()):
            raise ConfigError("Keep at least one daily, weekly or monthly backup")
        return cls(
            database_url=database_url,
            uploads_dir=uploads_dir,
            state_dir=state_dir,
            host=host,
            keep_daily=keep["daily"],
            keep_weekly=keep["weekly"],
            keep_monthly=keep["monthly"],
            check_percent=_number(environ, "BACKUP_CHECK_PERCENT", 5.0, 0.0, 100.0, float),
        )


# --------------------------------------------------------------------------
# Running the tools
# --------------------------------------------------------------------------

_URL_PASSWORD = re.compile(r"(postgres(?:ql)?://[^:/@\s]*):[^@\s]*@")


def scrub(text):
    return _URL_PASSWORD.sub(r"\1:[redacted]@", str(text))


def last_lines(text, count=3):
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return scrub(" | ".join(lines[-count:]))[:600] or "no error output"


def storage_environ(environ):
    """What restic needs: everything except the database credentials."""
    return {key: value for key, value in environ.items() if key not in DATABASE_SECRETS}


def tools_environ(environ):
    """What the PostgreSQL tools may see: no storage keys and no other database URLs."""
    return {
        key: value
        for key, value in environ.items()
        if key not in DATABASE_URLS and not key.startswith(STORAGE_SECRET_PREFIXES)
    }


def database_environ(url, environ, name="the database URL"):
    """(URL without its password, environment for the PostgreSQL tools)."""
    clean, password = connection_parts(url, name)
    env = tools_environ(environ)
    env["PGAPPNAME"] = APP_NAME
    env.setdefault("PGCONNECT_TIMEOUT", "20")
    if password is not None:
        env["PGPASSWORD"] = password
    return clean, env


def run_command(args, *, env, timeout, what, runner=subprocess.run, ok_codes=(0,)):
    try:
        completed = runner(args, env=env, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as error:
        raise BackupError(f"{args[0]} is not installed, so this server cannot {what}") from error
    except subprocess.TimeoutExpired as error:
        raise BackupError(f"Could not {what}: it took longer than {timeout // 60} minutes") from error
    if completed.returncode not in ok_codes:
        raise BackupError(f"Could not {what}: {last_lines(completed.stderr or completed.stdout)}")
    return completed


def stream_lines(args, *, env, timeout, what):
    """Yield a command's output line by line (pg_restore's data can be large)."""
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(
                args, env=env, stdout=subprocess.PIPE, stderr=errors, text=True,
                encoding="utf-8", errors="replace",
            )
        except FileNotFoundError as error:
            raise BackupError(f"{args[0]} is not installed, so this server cannot {what}") from error
        expired = threading.Event()

        def stop():
            expired.set()
            process.kill()

        watchdog = threading.Timer(timeout, stop)
        watchdog.daemon = True
        watchdog.start()
        try:
            yield from process.stdout
            code = process.wait()
        finally:
            watchdog.cancel()
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
        if expired.is_set():
            raise BackupError(f"Could not {what}: it took longer than {timeout // 60} minutes")
        if code != 0:
            errors.seek(0)
            raise BackupError(f"Could not {what}: {last_lines(errors.read().decode('utf-8', 'replace'))}")


def restic_version(env, runner=subprocess.run):
    completed = run_command(["restic", "version"], env=env, timeout=60, what="run restic", runner=runner)
    match = re.search(r"restic (\d+)\.(\d+)\.(\d+)", completed.stdout)
    if not match:
        raise BackupError("Could not read restic's version")
    version = tuple(int(part) for part in match.groups())
    if version[:2] < MIN_RESTIC:
        raise BackupError(
            f"restic {'.'.join(map(str, version))} is too old; install 0.16 or newer (deploy/README.md, Backups)"
        )
    return version


def lock_wait(version):
    """restic 0.16 and newer wait for a lock another run holds instead of failing."""
    return ["--retry-lock", "30m"] if version[:2] >= (0, 16) else []


def _repository_hint(error):
    text = str(error)
    if "Is there a repository" in text or "unable to open config file" in text:
        return BackupError(f"{text}. If this is a new bucket, create the repository once with `init`.")
    return error


# --------------------------------------------------------------------------
# The database dump
# --------------------------------------------------------------------------


def toc_description(line):
    """'217; 1259 16390 TABLE public candidates postgres' -> 'TABLE public candidates postgres'."""
    _dump_id, _, rest = line.partition(";")
    fields = rest.split(None, 2)
    return fields[2] if len(fields) == 3 else ""


def _toc_lines(dump_path, env, runner):
    completed = run_command(
        ["pg_restore", "--list", str(dump_path)], env=env, timeout=600,
        what="read the database dump's table of contents", runner=runner,
    )
    return completed.stdout.splitlines()


def read_toc(dump_path, env, runner=subprocess.run):
    return [line for line in _toc_lines(dump_path, env, runner) if line.strip() and not line.startswith(";")]


def dump_source_major(dump_path, env, runner=subprocess.run):
    """The PostgreSQL major version the dump was taken from, from its header."""
    for line in _toc_lines(dump_path, env, runner):
        match = _DUMPED_FROM.match(line)
        if match:
            return int(match.group(1))
    return None


def client_major(program, env, runner=subprocess.run):
    completed = run_command([program, "--version"], env=env, timeout=60, what=f"run {program}", runner=runner)
    match = _CLIENT_VERSION.search(completed.stdout)
    return int(match.group(1)) if match else None


def verify_dump(dump_path, env, runner=subprocess.run):
    """Every table has its data, and every byte of the dump reads back. Returns the tables."""
    tables, with_data = set(), set()
    for line in read_toc(dump_path, env, runner):
        words = toc_description(line).split()
        if words[:2] == ["TABLE", "public"] and len(words) >= 3:
            tables.add(words[2])
        elif words[:3] == ["TABLE", "DATA", "public"] and len(words) >= 4:
            with_data.add(words[3])
    if not tables:
        raise BackupError("The database dump has no tables")
    missing = sorted(tables - with_data)
    if missing:
        raise BackupError(f"The database dump has no data for {', '.join(missing)}")
    # Decompress every block now, so a damaged dump fails tonight and not during a restore.
    run_command(
        ["pg_restore", "--file=/dev/null", str(dump_path)], env=env, timeout=3600,
        what="read the database dump back", runner=runner,
    )
    return sorted(tables)


def row_security_gaps(settings, environ, runner=subprocess.run):
    clean, env = database_environ(settings.database_url, environ, "BACKUP_DATABASE_URL")
    completed = run_command(
        ["psql", "--no-psqlrc", "--no-password", "--quiet", "--tuples-only", "--no-align",
         "--set=ON_ERROR_STOP=1", f"--dbname={clean}", f"--command={ROW_SECURITY_GAPS_SQL}"],
        env=env, timeout=120, what="connect to the database", runner=runner,
    )
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def dump_database(settings, dump_path, environ, runner=subprocess.run):
    gaps = row_security_gaps(settings, environ, runner)
    if gaps:
        raise BackupError(
            "Row security would hide rows of " + ", ".join(gaps) + " from the backup's database "
            "login, so the dump would be incomplete. Use the hiresense_app login, and run "
            "run_migration.py --upgrade to restore its access rules."
        )
    clean, env = database_environ(settings.database_url, environ, "BACKUP_DATABASE_URL")
    run_command(
        ["pg_dump", "--format=custom", "--schema=public", "--enable-row-security", "--no-password",
         "--lock-wait-timeout=120s", f"--file={dump_path}", f"--dbname={clean}"],
        env=env, timeout=3600, what="dump the database", runner=runner,
    )
    return verify_dump(dump_path, env, runner)


# --------------------------------------------------------------------------
# Status, read by the monitor
# --------------------------------------------------------------------------


def _now_iso(clock):
    return datetime.fromtimestamp(clock(), timezone.utc).isoformat(timespec="seconds")


def load_status(path):
    try:
        status = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return status if isinstance(status, dict) else {}


def save_status(path, status):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    # Counts and times only; the monitor runs as another user and must read it.
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


def public_reason(message, uploads_dir):
    """The failure as status.json shows it: file names in the upload folder left out."""
    folder = re.escape(str(uploads_dir).rstrip("/"))
    return re.sub(folder + r"/[^\s:'\"]+", str(uploads_dir).rstrip("/") + "/...", message)


def _size(count):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1024 or unit == "TB":
            return f"{count:.1f} {unit}" if unit != "B" else f"{int(count)} B"
        count /= 1024
    return f"{count:.1f} TB"  # pragma: no cover


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def backup(settings, environ=os.environ, *, runner=subprocess.run, clock=time.time):
    """The nightly run. Returns the process exit code."""
    started = clock()
    status = load_status(settings.status_path)
    run = {"started_at": _now_iso(clock)}
    dump_path = settings.work_dir / DUMP_NAME
    restic_env = storage_environ(environ)
    try:
        wait = lock_wait(restic_version(restic_env, runner))
        # Clears locks left by a run that was killed; locks of a live run stay.
        try:
            run_command(["restic", "unlock"], env=restic_env, timeout=600,
                        what="open the backup repository", runner=runner)
        except BackupError as error:
            raise _repository_hint(error) from None
        if not settings.uploads_dir.is_dir():
            raise BackupError(f"The upload folder {settings.uploads_dir} does not exist")
        settings.work_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(settings.work_dir, 0o700)
        dump_path.unlink(missing_ok=True)

        say("Dumping the database ...")
        tables = dump_database(settings, dump_path, environ, runner)
        database_bytes = dump_path.stat().st_size
        say(f"Database: {len(tables)} tables, {_size(database_bytes)} dump, read back in full.")

        say(f"Storing the dump and {settings.uploads_dir} ...")
        completed = run_command(
            ["restic", "backup", *wait, "--json", "--quiet", "--host", settings.host, "--tag", TAG,
             str(settings.work_dir), str(settings.uploads_dir)],
            env=restic_env, timeout=4 * 3600, what="store the backup", runner=runner, ok_codes=(0, 3),
        )
        summary = {}
        for line in completed.stdout.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("message_type") == "summary":
                summary = message
        snapshot = str(summary.get("snapshot_id") or "")[:8]
        if completed.returncode == 3:
            raise BackupError(
                f"Some files could not be read, so backup {snapshot or '(unknown)'} is incomplete: "
                f"{last_lines(completed.stderr)}"
            )
        if not snapshot:
            raise BackupError("restic did not report the backup it stored")
        files = int(summary.get("total_files_processed") or 0)
        total_bytes = int(summary.get("total_bytes_processed") or 0)
        say(f"Stored backup {snapshot}: {files} files, {_size(total_bytes)} "
            f"({_size(int(summary.get('data_added') or 0))} of it new).")

        keep = []
        for period, count in (("daily", settings.keep_daily), ("weekly", settings.keep_weekly),
                              ("monthly", settings.keep_monthly)):
            if count:
                keep += [f"--keep-{period}", str(count)]
        run_command(
            ["restic", "forget", *wait, "--prune", "--host", settings.host, "--tag", TAG, *keep],
            env=restic_env, timeout=2 * 3600, what="remove backups past the retention rules",
            runner=runner,
        )
        say(f"Removed old backups: up to {settings.keep_daily} daily, {settings.keep_weekly} "
            f"weekly and {settings.keep_monthly} monthly ones are kept.")

        check = ["restic", "check", *wait]
        if settings.check_percent > 0:
            check.append(f"--read-data-subset={settings.check_percent:g}%")
        run_command(check, env=restic_env, timeout=2 * 3600,
                    what="check the backup repository", runner=runner)
        say("Repository check passed" + (
            f" ({settings.check_percent:g}% of the stored data read back)." if settings.check_percent > 0
            else "."))
    except BackupError as error:
        message = str(error)
        run.update(ok=False, finished_at=_now_iso(clock), error=public_reason(message, settings.uploads_dir))
        status["last_run"] = run
        save_status(settings.status_path, status)
        say(f"Backup FAILED: {message}")
        return 1
    finally:
        dump_path.unlink(missing_ok=True)

    duration = round(clock() - started, 1)
    run.update(ok=True, finished_at=_now_iso(clock))
    status["last_run"] = run
    status["last_success"] = {
        "finished_at": run["finished_at"],
        "snapshot": snapshot,
        "files": files,
        "bytes": total_bytes,
        "database_bytes": database_bytes,
        "tables": len(tables),
        "duration_seconds": duration,
    }
    save_status(settings.status_path, status)
    say(f"Backup {snapshot} finished in {duration:g} s.")
    return 0


def init_repository(environ=os.environ, *, runner=subprocess.run):
    env = storage_environ(environ)
    restic_version(env, runner)
    run_command(["restic", "init"], env=env, timeout=600, what="create the repository", runner=runner)
    say("Created the repository. Store RESTIC_PASSWORD and the bucket's keys in your password "
        "manager now: without the password nobody, you included, can read these backups.")
    return 0


def list_snapshots(settings, environ=os.environ, *, runner=subprocess.run):
    completed = run_command(
        ["restic", "snapshots", "--host", settings.host, "--tag", TAG],
        env=storage_environ(environ), timeout=600, what="list the backups", runner=runner,
    )
    sys.stdout.write(completed.stdout)
    return 0


def latest_snapshot(settings, env, runner=subprocess.run):
    completed = run_command(
        ["restic", "snapshots", "--json", "--host", settings.host, "--tag", TAG, "--latest", "1"],
        env=env, timeout=600, what="list the backups", runner=runner,
    )
    try:
        snapshots = json.loads(completed.stdout or "[]")
    except ValueError as error:
        raise BackupError("restic listed the backups in a form this script does not understand") from error
    snapshots = [item for item in snapshots or [] if isinstance(item, dict) and item.get("id")]
    return max(snapshots, key=lambda item: str(item.get("time"))) if snapshots else None


def copy_field(raw):
    """One field of COPY's text format: \\N is NULL, backslash escapes as pg_dump writes them."""
    if raw == "\\N":
        return None
    if "\\" not in raw:
        return raw
    escapes = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
    out, index = [], 0
    while index < len(raw):
        char = raw[index]
        if char == "\\" and index + 1 < len(raw):
            following = raw[index + 1]
            out.append(escapes.get(following, following))
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


_COPY = re.compile(r'^COPY (?:"?[\w$]+"?\.)?"?([\w$]+)"? \((.*)\) FROM stdin;$')


def read_dump_data(dump_path, env, stream=stream_lines):
    """Rows per table, every stored file path, and the schema version, from the dump's data."""
    rows, paths, versions = {}, [], []
    table = column_index = None
    for line in stream(["pg_restore", "--data-only", "--file=-", str(dump_path)],
                       env=env, timeout=3600, what="read the database dump's data"):
        line = line.rstrip("\n")
        if table is None:
            match = _COPY.match(line)
            if match:
                table = match.group(1)
                columns = [name.strip().strip('"') for name in match.group(2).split(",")]
                wanted = FILE_COLUMNS.get(table)
                column_index = columns.index(wanted) if wanted in columns else None
                rows.setdefault(table, 0)
            continue
        if line == "\\.":
            table = column_index = None
            continue
        rows[table] += 1
        if table == "schema_migrations":
            version = line.split("\t", 1)[0]
            if version.isdigit():
                versions.append(int(version))
        if column_index is not None:
            fields = line.split("\t")
            if column_index < len(fields):
                value = copy_field(fields[column_index])
                if value:
                    paths.append((table, FILE_COLUMNS[table], value))
    return rows, paths, max(versions, default=None)


def upload_relative_path(stored, uploads_root):
    """The path inside the upload folder that a stored value names, or None if it is elsewhere."""
    value = str(stored).strip()
    if not value:
        return None
    if value.startswith("/uploads/"):
        value = value[len("/uploads/"):]
    root = posixpath.normpath(str(uploads_root))
    path = posixpath.normpath(value if posixpath.isabs(value) else posixpath.join(root, value))
    if not path.startswith(root.rstrip("/") + "/"):
        return None
    return posixpath.relpath(path, root)


def drill(settings, environ=os.environ, *, runner=subprocess.run, clock=time.time, stream=stream_lines):
    """Restore the latest backup into a private temporary folder and check it."""
    started = clock()
    restic_env = storage_environ(environ)
    try:
        wait = lock_wait(restic_version(restic_env, runner))
        snapshot = latest_snapshot(settings, restic_env, runner)
        if snapshot is None:
            raise BackupError("There is no backup to restore yet")
        short_id = str(snapshot.get("short_id") or snapshot["id"])[:8]
        taken = str(snapshot.get("time", ""))[:16].replace("T", " ")
        say(f"Restore drill of backup {short_id} from {taken} UTC ...")
        paths = [str(path) for path in snapshot.get("paths") or []]
        with tempfile.TemporaryDirectory(prefix="hiresense-drill-") as target:
            run_command(["restic", "restore", *wait, str(snapshot["id"]), "--target", target],
                        env=restic_env, timeout=4 * 3600, what="restore the backup", runner=runner)
            dump_dirs = [path for path in paths if Path(target, path.lstrip("/"), DUMP_NAME).is_file()]
            if not dump_dirs:
                raise BackupError("The backup has no database dump")
            dump = Path(target, dump_dirs[0].lstrip("/"), DUMP_NAME)
            others = [path for path in paths if path not in dump_dirs]
            uploads_root = str(settings.uploads_dir) if str(settings.uploads_dir) in others else (
                others[0] if others else str(settings.uploads_dir))
            uploads = Path(target, uploads_root.lstrip("/"))

            pg_env = tools_environ(environ)
            tables = verify_dump(dump, pg_env, runner)
            rows, stored_paths, version = read_dump_data(dump, pg_env, stream)
            schema = f", schema version {version}" if version is not None else ""
            say(f"Database dump: {len(tables)} tables, {sum(rows.values())} rows{schema}, "
                "readable from start to end.")

            files = [path for path in uploads.rglob("*") if path.is_file()] if uploads.is_dir() else []
            say(f"Uploads: {len(files)} files, {_size(sum(path.stat().st_size for path in files))}.")

            missing, outside, checked = [], 0, 0
            for table, column, stored in stored_paths:
                relative = upload_relative_path(stored, uploads_root)
                if relative is None:
                    outside += 1
                    continue
                checked += 1
                if not (uploads / relative).is_file():
                    missing.append(f"{table}.{column} {stored}")
            note = f" ({outside} stored outside the upload folder, not checked)" if outside else ""
            say(f"Files the database points at: {checked - len(missing)} of {checked} restored{note}.")
            if missing:
                shown = "; ".join(missing[:10]) + ("; ..." if len(missing) > 10 else "")
                raise BackupError(
                    f"{len(missing)} files the database points at are not in the backup: {shown}"
                )
    except BackupError as error:
        say(f"Restore drill FAILED: {error}")
        return 1
    say(f"Restore drill passed in {round(clock() - started, 1):g} s; the restored copy was deleted.")
    return 0


def restorable(line):
    """Whether pg_restore should load a dump entry into a new database.

    Grants and access rules are left out: run_migration.py --upgrade creates the
    hiresense_app login and installs them, exactly as on a fresh install. The
    public schema itself already exists in every new database.
    """
    description = toc_description(line)
    if description.startswith(("ACL ", "DEFAULT ACL ", "POLICY ")):
        return False
    return not description.startswith(("SCHEMA - public ", "COMMENT - SCHEMA public "))


def restore_database(dump_path, environ=os.environ, *, runner=subprocess.run):
    """Load a dump into an empty database, in one transaction."""
    url = str(environ.get("DATABASE_ADMIN_URL", "")).strip()
    if not url:
        raise ConfigError("DATABASE_ADMIN_URL is not set (the new database's administrator URL)")
    check_database_url(url, "DATABASE_ADMIN_URL")
    dump_path = Path(dump_path)
    if not dump_path.is_file():
        raise ConfigError(f"{dump_path} is not a file")
    clean, env = database_environ(url, environ, "DATABASE_ADMIN_URL")
    try:
        completed = run_command(
            ["psql", "--no-psqlrc", "--no-password", "--quiet", "--tuples-only", "--no-align",
             "--set=ON_ERROR_STOP=1", f"--dbname={clean}", f"--command={RESTORE_TARGET_SQL}"],
            env=env, timeout=120, what="connect to the database", runner=runner,
        )
        existing, _, server = (completed.stdout.strip().splitlines() or ["0|"])[-1].partition("|")
        existing, server = int(existing or 0), int(server) if server.strip().isdigit() else None
        if existing:
            raise BackupError(
                f"That database already has {existing} tables. A restore goes only into a new, empty "
                "database; this never overwrites one."
            )
        source = dump_source_major(dump_path, env, runner)
        if source and server and server < source:
            raise BackupError(
                f"The backup was taken from PostgreSQL {source} and this database runs PostgreSQL "
                f"{server}. Restore it into a database running PostgreSQL {source} or newer."
            )
        restorer = client_major("pg_restore", env, runner)
        tables = verify_dump(dump_path, env, runner)
        entries = [line for line in read_toc(dump_path, env, runner) if restorable(line)]
        with tempfile.TemporaryDirectory(prefix="hiresense-restore-") as scratch:
            listing = Path(scratch, "entries.list")
            listing.write_text("\n".join(entries) + "\n", encoding="utf-8")
            say(f"Loading {len(tables)} tables in one transaction ...")
            try:
                run_command(
                    ["pg_restore", "--single-transaction", "--exit-on-error", "--no-owner",
                     "--no-privileges", f"--use-list={listing}", f"--dbname={clean}", str(dump_path)],
                    env=env, timeout=4 * 3600, what="load the dump", runner=runner,
                )
            except BackupError as error:
                if restorer and server and restorer > server:
                    # A newer pg_restore sends settings an older server does not know.
                    raise BackupError(
                        f"{str(error).rstrip('.; ')}. Nothing was loaded: this pg_restore is from "
                        f"PostgreSQL {restorer} and the database runs PostgreSQL {server}. Run the "
                        f"restore with PostgreSQL {server}'s client tools (on Ubuntu, put "
                        f"/usr/lib/postgresql/{server}/bin first on PATH)."
                    ) from error
                raise
    except BackupError as error:
        say(f"Restore FAILED: {error}")
        return 1
    say(f"Loaded {len(tables)} tables. Next, run backend/scripts/run_migration.py --upgrade with "
        "DATABASE_ADMIN_URL and DATABASE_URL set: it creates the hiresense_app login, its access "
        "rules and grants, and applies any newer migrations (deploy/RESTORE.md).")
    return 0


def main(argv=None, environ=None):
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create the repository (once)")
    commands.add_parser("run", help="back up now")
    commands.add_parser("snapshots", help="list the backups that are kept")
    commands.add_parser("drill", help="restore the latest backup into a temporary folder and check it")
    restore = commands.add_parser("restore-database", help="load a dump into a new, empty database")
    restore.add_argument("dump", help=f"the {DUMP_NAME} file from a restored backup")
    args = parser.parse_args(argv)

    try:
        if args.command == "restore-database":
            return restore_database(args.dump, environ)
        if args.command == "init":
            Settings.from_environ(environ, need_database=False)
            return init_repository(environ)
        settings = Settings.from_environ(environ, need_database=args.command == "run")
    except ConfigError as error:
        print(f"Backup configuration is invalid: {error}", file=sys.stderr)
        return 2
    except BackupError as error:
        print(f"Backup FAILED: {error}", file=sys.stderr)
        return 1
    if args.command == "run":
        return backup(settings, environ)
    if args.command == "drill":
        return drill(settings, environ)
    try:
        return list_snapshots(settings, environ)
    except BackupError as error:
        print(f"Backup FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # The dump, restic's cache and any restored copy hold personal data: keep
    # them private to this account however the tool is started.
    os.umask(0o077)
    raise SystemExit(main())
