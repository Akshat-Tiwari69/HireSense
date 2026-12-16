#!/usr/bin/env python3
"""HireSense monitor: checks this host every minute and alerts when things change.

hiresense-monitor.timer runs it as an unprivileged dynamic user. It needs only
the system Python (3.10 or newer) and reads its settings from the environment
(/etc/hiresense/monitor.env; see monitor.env.example). Checks:

  ready         the backend answers /api/health/ready (two failed runs in a row)
  code_runner   coding questions can run, when the code runner is switched on
  server_errors HTTP 5xx answers in the last 5 minutes
  email         emails that failed to send in the last 30 minutes
  tasks         due background work (resume screening, AI help) that has not started
  disk:<path>   used space
  backup        the last good backup is recent (once backups are set up)
  unit:<name>   a timer job (demo reset, backup, restore drill) or the code runner
                that failed

It alerts by Telegram and/or email when a check starts failing, again every
MONITOR_REMIND_HOURS while it still fails, and when it recovers. Every run also
pings MONITOR_HEARTBEAT_URL (Healthchecks.io or similar), which alerts when the
pings stop: the host is down, or this timer is.

  hiresense_monitor.py               run the checks once (what the timer does)
  hiresense_monitor.py --status      print every check; send nothing, change nothing
  hiresense_monitor.py --test-alert  send a test message through every channel

The unit's dynamic user cannot reach systemd's bus, so before each run a root
step (hiresense_monitor.py --save-unit-states) records the watched units'
states in MONITOR_UNIT_STATES_FILE. Run --status as root to ask systemd directly.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import smtplib
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - Python 3.8
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception

OK, PROBLEM, UNKNOWN = "ok", "problem", "unknown"
DEFAULT_UNITS = (
    "hiresense-demo-reset.service hiresense-backup.service hiresense-backup-drill.service "
    "hiresense-runner.service hiresense-runner.socket"
)
DEFAULT_BACKUP_STATUS = "/var/lib/hiresense-backup/status.json"
# Unit states recorded by the unit's root step are trusted for this long.
UNIT_STATES_MAX_AGE = 120
RUNBOOK = "deploy/RUNBOOK.md"
# A deploy or restart takes the backend down for a few seconds, so these alert
# only after MONITOR_READY_FAILURES runs in a row.
CONFIRMED_CHECKS = frozenset({"ready", "code_runner"})
USER_AGENT = "hiresense-monitor/1"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Result:
    check: str
    title: str
    status: str
    detail: str


@dataclass(frozen=True)
class Event:
    kind: str  # problem, still, recovered
    result: Result
    since: str | None = None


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


@dataclass(frozen=True)
class Settings:
    name: str
    backend_url: str
    ready_failures: int
    server_error_threshold: int
    email_failure_threshold: int
    task_wait_minutes: int
    disk_paths: tuple
    disk_percent: float
    units: tuple
    backup_status: Path
    backup_max_age_hours: float
    remind_seconds: int
    time_zone: str
    state_dir: Path
    telegram_token: str
    telegram_chat: str
    telegram_api: str
    email_to: tuple
    email_from: str
    resend_key: str
    resend_api: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_ssl: bool
    heartbeat_url: str
    unit_states_file: str

    @classmethod
    def from_environ(cls, environ=os.environ):
        state_dir = (
            environ.get("MONITOR_STATE_DIR")
            or str(environ.get("STATE_DIRECTORY", "")).split(":")[0]
            or "/var/lib/hiresense-monitor"
        )
        backend_url = str(environ.get("MONITOR_BACKEND_URL", "http://127.0.0.1:5000")).strip().rstrip("/")
        if not backend_url.startswith(("http://127.", "http://localhost", "http://[::1]")):
            raise ConfigError("MONITOR_BACKEND_URL must be a loopback http:// URL")
        heartbeat_url = str(environ.get("MONITOR_HEARTBEAT_URL", "")).strip()
        if heartbeat_url and not heartbeat_url.startswith("https://"):
            raise ConfigError("MONITOR_HEARTBEAT_URL must be an https:// URL")
        smtp_ssl = str(environ.get("MONITOR_SMTP_SSL", "")).strip().lower() in {"1", "true", "yes"}
        return cls(
            name=str(environ.get("MONITOR_NAME", "HireSense")).strip() or "HireSense",
            backend_url=backend_url,
            ready_failures=_number(environ, "MONITOR_READY_FAILURES", 2, 1, 10),
            server_error_threshold=_number(environ, "MONITOR_5XX_THRESHOLD", 5, 1, 10_000),
            email_failure_threshold=_number(environ, "MONITOR_EMAIL_FAILURES", 1, 1, 10_000),
            task_wait_minutes=_number(environ, "MONITOR_TASK_WAIT_MINUTES", 10, 2, 1_440),
            disk_paths=tuple(str(environ.get("MONITOR_DISK_PATHS", "/")).split()) or ("/",),
            disk_percent=_number(environ, "MONITOR_DISK_PERCENT", 80.0, 10.0, 99.0, float),
            units=tuple(str(environ.get("MONITOR_UNITS", DEFAULT_UNITS)).split()),
            backup_status=Path(str(environ.get("MONITOR_BACKUP_STATUS", "")).strip() or DEFAULT_BACKUP_STATUS),
            backup_max_age_hours=_number(environ, "MONITOR_BACKUP_MAX_AGE_HOURS", 30.0, 2.0, 720.0, float),
            remind_seconds=int(_number(environ, "MONITOR_REMIND_HOURS", 3.0, 0.25, 168.0, float) * 3600),
            time_zone=str(environ.get("MONITOR_TIME_ZONE", "Asia/Kolkata")).strip() or "UTC",
            state_dir=Path(state_dir),
            telegram_token=str(environ.get("MONITOR_TELEGRAM_BOT_TOKEN", "")).strip(),
            telegram_chat=str(environ.get("MONITOR_TELEGRAM_CHAT_ID", "")).strip(),
            telegram_api=str(environ.get("MONITOR_TELEGRAM_API", "https://api.telegram.org")).rstrip("/"),
            email_to=tuple(str(environ.get("MONITOR_EMAIL_TO", "")).replace(",", " ").split()),
            email_from=str(environ.get("MONITOR_EMAIL_FROM", "")).strip(),
            resend_key=str(environ.get("MONITOR_RESEND_API_KEY", "")).strip(),
            resend_api=str(environ.get("MONITOR_RESEND_API", "https://api.resend.com/emails")).strip(),
            smtp_host=str(environ.get("MONITOR_SMTP_HOST", "")).strip(),
            smtp_port=_number(environ, "MONITOR_SMTP_PORT", 465 if smtp_ssl else 587, 1, 65_535),
            smtp_user=str(environ.get("MONITOR_SMTP_USER", "")).strip(),
            smtp_password=str(environ.get("MONITOR_SMTP_PASSWORD", "")),
            smtp_ssl=smtp_ssl,
            heartbeat_url=heartbeat_url,
            unit_states_file=str(environ.get("MONITOR_UNIT_STATES_FILE", "")).strip(),
        )

    def channels(self):
        found = []
        if self.telegram_token and self.telegram_chat:
            found.append("telegram")
        if self.email_to and self.email_from and (self.resend_key or self.smtp_host):
            found.append("email")
        return found


# --------------------------------------------------------------------------
# Looking at the host
# --------------------------------------------------------------------------

_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_json(url, timeout=10.0):
    """Return (HTTP status, parsed JSON body or None, error text or None)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with _LOCAL.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(65_536)
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read(65_536)
    except (OSError, ValueError) as error:
        reason = getattr(error, "reason", error)
        text = getattr(reason, "strerror", None) or str(reason) or type(error).__name__
        return None, None, text.lower() if isinstance(reason, ConnectionError) else text
    try:
        return status, json.loads(raw or b"null"), None
    except ValueError:
        return status, None, None


def watched_units(units):
    """Every unit a run looks at: the backend and the demo reset, plus MONITOR_UNITS."""
    return tuple(dict.fromkeys(("hiresense.service", "hiresense-demo-reset.service") + tuple(units)))


def unit_state(unit, run=subprocess.run):
    """systemd's view of one unit: {'LoadState': ..., 'ActiveState': ..., 'Result': ...}."""
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return None
    try:
        completed = run(
            [systemctl, "show", unit, "--no-pager",
             "--property=LoadState,ActiveState,SubState,Result"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return dict(
        line.split("=", 1) for line in completed.stdout.splitlines() if "=" in line
    )


def save_unit_states(path, units, *, state=None, clock=time.time):
    """Record systemd's view of the units for the unprivileged checks.

    hiresense-monitor.service runs this as root (ExecStartPre=-+) before every
    check, because its dynamic user cannot reach systemd's bus: there,
    `systemctl show` fails with "Transport endpoint is not connected".
    """
    state = state or unit_state
    target = Path(path)
    payload = {"saved_at": clock(), "units": {unit: state(unit) for unit in units}}
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".unit-states.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def saved_unit_states(path, *, clock=time.time, max_age=UNIT_STATES_MAX_AGE):
    """A unit lookup backed by save_unit_states' file, or None when it is missing or stale."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    saved_at, units = payload.get("saved_at"), payload.get("units")
    if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)) or not isinstance(units, dict):
        return None
    if not 0 <= clock() - saved_at <= max_age:
        return None

    def lookup(unit):
        state = units.get(unit)
        return state if isinstance(state, dict) else None

    return lookup


def unit_lookup(settings):
    """Where this run learns unit states: the root step's file when fresh, else systemctl."""
    if settings.unit_states_file:
        saved = saved_unit_states(settings.unit_states_file)
        if saved is not None:
            return saved
    return unit_state


def disk_usage(path):
    stats = os.statvfs(path)
    used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
    usable = used + stats.f_bavail * stats.f_frsize
    percent = 100.0 * used / usable if usable else 0.0
    return percent, stats.f_bavail * stats.f_frsize, os.stat(path).st_dev


def _size(free_bytes):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if free_bytes < 1024 or unit == "TB":
            return f"{free_bytes:.1f} {unit}" if unit != "B" else f"{free_bytes} B"
        free_bytes /= 1024
    return f"{free_bytes:.1f} TB"  # pragma: no cover


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------


def check_ready(ready, service_state, demo_reset_running):
    status, body, error = ready
    title = "Backend"
    if demo_reset_running:
        return Result("ready", title, UNKNOWN, "The nightly demo reset is running; the API is paused.")
    if status == 200 and isinstance(body, dict) and body.get("status") == "ready":
        return Result("ready", title, OK, f"Ready: database {body.get('database')}, schema {body.get('schema')}.")
    service = ""
    if service_state and service_state.get("ActiveState") not in (None, "active"):
        service = f" hiresense.service is {service_state.get('ActiveState')}."
    if error:
        return Result("ready", title, PROBLEM, f"HireSense is not answering on this server ({error}).{service}")
    if isinstance(body, dict):
        return Result(
            "ready", title, PROBLEM,
            f"HireSense is not ready (HTTP {status}): database {body.get('database')}, "
            f"schema {body.get('schema')}.{service}",
        )
    return Result("ready", title, PROBLEM, f"HireSense answered HTTP {status} to its readiness check.{service}")


def check_code_runner(ready):
    _status, body, _error = ready
    title = "Code runner"
    state = body.get("code_runner") if isinstance(body, dict) else None
    if state in ("enabled", "disabled"):
        return Result("code_runner", title, OK, "Coding questions can run." if state == "enabled"
                      else "Switched off (CODE_RUNNER_ENABLED=false).")
    if state == "unavailable":
        return Result("code_runner", title, PROBLEM,
                      "The code runner is switched on but not running programs, so coding questions fail.")
    return Result("code_runner", title, UNKNOWN, "Not known while the backend is down.")


def check_server_errors(metrics, settings):
    title = "Server errors"
    if not isinstance(metrics, dict) or not isinstance(metrics.get("requests"), dict):
        return Result("server_errors", title, UNKNOWN, "No figures while the backend is down.")
    requests = metrics["requests"]
    errors = int(requests.get("server_errors_last_5_minutes") or 0)
    total = int(requests.get("last_5_minutes") or 0)
    if errors >= settings.server_error_threshold:
        return Result("server_errors", title, PROBLEM,
                      f"{errors} of {total} requests failed with a server error (HTTP 5xx) "
                      "in the last 5 minutes.")
    return Result("server_errors", title, OK, f"{errors} server errors in the last 5 minutes.")


def check_email(metrics, settings):
    title = "Email delivery"
    email = metrics.get("email") if isinstance(metrics, dict) else None
    if not isinstance(email, dict):
        return Result("email", title, UNKNOWN, "No figures while the database is unavailable.")
    failures = int(email.get("delivery_failures") or 0)
    window = email.get("window_minutes", 30)
    if failures >= settings.email_failure_threshold:
        latest = email.get("latest_failure") or "delivery failed"
        noun = "email" if failures == 1 else "emails"
        return Result("email", title, PROBLEM,
                      f"{failures} {noun} failed to send in the last {window} minutes (latest: {latest}). "
                      "The admin Email activity log lists them.")
    return Result("email", title, OK, f"No email failed to send in the last {window} minutes.")


def check_tasks(metrics, settings):
    title = "Background tasks"
    tasks = metrics.get("tasks") if isinstance(metrics, dict) else None
    if not isinstance(tasks, dict):
        return Result("tasks", title, UNKNOWN, "No figures while the database is unavailable.")
    if tasks.get("runner") != "on":
        return Result("tasks", title, OK, "The task runner is switched off on this server.")
    limit = settings.task_wait_minutes * 60
    oldest = tasks.get("oldest_due_seconds")
    since_start = tasks.get("seconds_since_last_start")
    if tasks.get("due") and oldest is not None and oldest >= limit and (
        since_start is None or since_start >= limit
    ):
        waiting = "1 background task is" if tasks["due"] == 1 else f"{tasks['due']} background tasks are"
        return Result("tasks", title, PROBLEM,
                      f"{waiting} waiting, the oldest for {oldest // 60} minutes, and no task has "
                      f"started for {settings.task_wait_minutes} minutes. Resume screening and AI help "
                      "are stuck.")
    return Result("tasks", title, OK, f"{tasks.get('due', 0)} due; work is moving.")


def check_disks(settings, usage=disk_usage):
    results, seen = [], set()
    for path in settings.disk_paths:
        check = f"disk:{path}"
        title = f"Disk space ({path})"
        try:
            percent, free, device = usage(path)
        except OSError as error:
            results.append(Result(check, title, UNKNOWN, f"Cannot read {path}: {error.strerror or error}."))
            continue
        if device in seen:
            continue
        seen.add(device)
        detail = f"{path} is {percent:.0f}% full ({_size(free)} free)."
        status = PROBLEM if percent >= settings.disk_percent else OK
        results.append(Result(check, title, status, detail))
    return results


def read_backup_status(path):
    """The backup job's status.json, or None where backups are not set up."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return json.loads(text)


def _timestamp(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def check_backup(settings, now, read=read_backup_status):
    """A failed night alerts through its unit; this alerts when good backups stop."""
    title = "Backups"
    try:
        status = read(settings.backup_status)
    except (OSError, ValueError) as error:
        reason = getattr(error, "strerror", None) or error
        return Result("backup", title, UNKNOWN, f"Cannot read {settings.backup_status}: {reason}.")
    if status is None:
        return Result("backup", title, OK, "Not set up on this server.")
    if not isinstance(status, dict):
        return Result("backup", title, UNKNOWN, f"{settings.backup_status} is not the backup job's status.")
    success = status.get("last_success") if isinstance(status.get("last_success"), dict) else {}
    last_run = status.get("last_run") if isinstance(status.get("last_run"), dict) else {}
    failed = ""
    if last_run.get("ok") is False:
        failed = " The last run failed: " + str(last_run.get("error") or "no reason recorded").rstrip(".") + "."
    finished = _timestamp(success.get("finished_at"))
    if finished is None:
        return Result("backup", title, PROBLEM, "No backup has succeeded yet." + failed)
    hours = max(0.0, (now - finished) / 3600)
    if hours >= settings.backup_max_age_hours:
        return Result("backup", title, PROBLEM,
                      f"The last good backup finished {hours:.0f} hours ago "
                      f"({_clock(finished, settings.time_zone)}).{failed}")
    return Result("backup", title, OK,
                  f"Last good backup {success.get('snapshot') or ''} finished "
                  f"{_clock(finished, settings.time_zone)}: "
                  f"{success.get('files', 0)} files, {_size(int(success.get('bytes') or 0))}.")


def check_units(states):
    results = []
    for unit, state in states.items():
        check, title = f"unit:{unit}", unit
        if state is None:
            results.append(Result(check, title, UNKNOWN, "systemd could not be asked."))
        elif state.get("LoadState") != "loaded":
            results.append(Result(check, title, OK, "Not installed."))
        elif state.get("ActiveState") == "failed":
            results.append(Result(check, title, PROBLEM,
                                  f"{unit} failed ({state.get('Result') or 'unknown reason'}). "
                                  f"See: journalctl -u {unit} -n 50"))
        else:
            results.append(Result(check, title, OK, f"{state.get('ActiveState')} ({state.get('SubState')})."))
    return results


def _guarded(check, title, function, *args):
    """Run one check; a bug in it makes that check unknown, not the whole run fail."""
    try:
        result = function(*args)
    except Exception as error:  # noqa: BLE001
        return [Result(check, title, UNKNOWN, f"The check itself failed: {type(error).__name__}: {error}")]
    return result if isinstance(result, list) else [result]


def run_checks(settings, *, fetch=get_json, units=unit_state, usage=disk_usage, clock=time.time,
               backup_status=read_backup_status):
    states = {unit: units(unit) for unit in watched_units(settings.units)}
    demo_reset = states.get("hiresense-demo-reset.service") or {}
    demo_reset_running = demo_reset.get("ActiveState") in ("activating", "deactivating")

    ready = fetch(f"{settings.backend_url}/api/health/ready")
    _status, metrics, _error = fetch(f"{settings.backend_url}/api/health/metrics")
    if isinstance(metrics, dict) and metrics.get("database") != "ok":
        metrics = {"requests": metrics.get("requests")}

    return [
        *_guarded("ready", "Backend", check_ready, ready, states.get("hiresense.service"), demo_reset_running),
        *_guarded("code_runner", "Code runner", check_code_runner, ready),
        *_guarded("server_errors", "Server errors", check_server_errors, metrics, settings),
        *_guarded("email", "Email delivery", check_email, metrics, settings),
        *_guarded("tasks", "Background tasks", check_tasks, metrics, settings),
        *_guarded("disk", "Disk space", check_disks, settings, usage),
        *_guarded("backup", "Backups", check_backup, settings, clock(), backup_status),
        *_guarded("units", "systemd units", check_units, {unit: states[unit] for unit in settings.units}),
    ]


# --------------------------------------------------------------------------
# State and alerts
# --------------------------------------------------------------------------


def load_state(path):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"checks": {}}
    if not isinstance(state, dict) or not isinstance(state.get("checks"), dict):
        return {"checks": {}}
    return state


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def evaluate(results, state, settings, now):
    """Update the state with this run's results; return the events to send."""
    checks = state.setdefault("checks", {})
    events = []
    current = set()
    for result in results:
        current.add(result.check)
        entry = checks.setdefault(result.check, {"status": OK, "notified": OK, "failures": 0})
        status = result.status
        if result.check in CONFIRMED_CHECKS:
            if status == PROBLEM:
                entry["failures"] = entry.get("failures", 0) + 1
                if entry["failures"] < settings.ready_failures:
                    status = UNKNOWN  # one miss can be a restart; wait for the next run
            elif status == OK:
                entry["failures"] = 0
        if status == UNKNOWN:
            continue
        if status == PROBLEM:
            if entry.get("status") != PROBLEM:
                entry["since"] = now
            if entry.get("notified") != PROBLEM:
                events.append(Event("problem", result, entry.get("since")))
            elif now - entry.get("notified_at", 0) >= settings.remind_seconds:
                events.append(Event("still", result, entry.get("since")))
        elif entry.get("notified") == PROBLEM:
            events.append(Event("recovered", result, entry.get("since")))
        entry.update(status=status, title=result.title, detail=result.detail)
    for check in [name for name in checks if name not in current]:
        del checks[check]  # no longer configured
    return events


def mark_notified(events, state, now):
    for event in events:
        entry = state["checks"].get(event.result.check)
        if entry is not None:
            entry["notified"] = OK if event.kind == "recovered" else PROBLEM
            entry["notified_at"] = now


def _clock(timestamp, zone_name):
    zone = timezone.utc
    if ZoneInfo is not None:
        try:
            zone = ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError, ValueError):
            zone = timezone.utc
    return datetime.fromtimestamp(timestamp, zone).strftime("%d %b %Y, %H:%M %Z")


LABELS = {"problem": "PROBLEM", "still": "STILL FAILING", "recovered": "RECOVERED"}


def compose(events, settings, now, host=None):
    """Return (subject, text) for one message covering every event of this run."""
    problems = sum(event.kind != "recovered" for event in events)
    recovered = len(events) - problems
    if len(events) == 1:
        event = events[0]
        subject = f"[{settings.name}] {LABELS[event.kind]}: {event.result.title}"
    else:
        parts = []
        if problems:
            parts.append(f"{problems} problem{'s' if problems != 1 else ''}")
        if recovered:
            parts.append(f"{recovered} recovered")
        subject = f"[{settings.name}] {', '.join(parts)}"
    lines = [subject, ""]
    for event in sorted(events, key=lambda item: item.kind == "recovered"):
        heading = f"{LABELS[event.kind]}  {event.result.title}"
        if event.kind == "still" and event.since is not None:
            heading += f" (since {_clock(event.since, settings.time_zone)})"
        lines += [heading, event.result.detail, ""]
    lines.append(f"Server {host or socket.gethostname()}, {_clock(now, settings.time_zone)}.")
    lines.append(f"What to do: {RUNBOOK} in the HireSense repository.")
    return subject, "\n".join(lines)


def _post_json(url, payload, headers=None, timeout=20.0):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if not 200 <= response.status < 300:
            raise OSError(f"HTTP {response.status}")


def send_telegram(settings, subject, text):
    _post_json(
        f"{settings.telegram_api}/bot{settings.telegram_token}/sendMessage",
        {"chat_id": settings.telegram_chat, "text": text[:4000], "disable_web_page_preview": True},
    )


def send_email(settings, subject, text):
    if settings.resend_key:
        _post_json(
            settings.resend_api,
            {"from": settings.email_from, "to": list(settings.email_to), "subject": subject, "text": text},
            headers={"Authorization": f"Bearer {settings.resend_key}"},
        )
        return
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.email_from
    message["To"] = ", ".join(settings.email_to)
    message.set_content(text)
    context = ssl.create_default_context()
    if settings.smtp_ssl:
        server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
    with server:
        if not settings.smtp_ssl:
            server.starttls(context=context)
        if settings.smtp_user:
            smtp_login(server, settings.smtp_user, settings.smtp_password)
        server.send_message(message)


def smtp_login(server, user, password):
    """Sign in with one method, so a refused password reads as one.

    After refusing a login, Gmail closes the connection. smtplib's login() then
    retries with the next method on the closed socket and raises
    SMTPServerDisconnected, which hides the real SMTPAuthenticationError.
    """
    server.ehlo_or_helo_if_needed()
    if "PLAIN" in server.esmtp_features.get("auth", "").upper().split():
        server.user, server.password = user, password
        server.auth("PLAIN", server.auth_plain)
    else:
        server.login(user, password)


SENDERS = {"telegram": send_telegram, "email": send_email}


def deliver(settings, subject, text, senders=None, log=print):
    """Send through every configured channel; True if at least one worked."""
    senders = senders or SENDERS
    channels = settings.channels()
    if not channels:
        log("No alert channel is configured (see monitor.env.example). The alert was:\n" + text)
        return True
    delivered = False
    for channel in channels:
        try:
            senders[channel](settings, subject, text)
        except Exception as error:  # noqa: BLE001 - report and try the next channel
            reason = getattr(error, "reason", None) or error
            log(f"Could not send the alert by {channel}: {type(error).__name__}: {reason}")
        else:
            delivered = True
    return delivered


def ping_heartbeat(settings, results, log=print):
    """Tell the heartbeat service this host and timer are alive."""
    if not settings.heartbeat_url:
        return
    failing = [result.title for result in results if result.status == PROBLEM]
    body = ("Failing: " + ", ".join(failing)) if failing else "All checks pass."
    request = urllib.request.Request(
        settings.heartbeat_url, data=body.encode("utf-8"),
        headers={"User-Agent": USER_AGENT, "Content-Type": "text/plain"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read(1024)
    except (OSError, ValueError) as error:
        log(f"Heartbeat ping failed: {getattr(error, 'reason', error)}")


# --------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------


def run_once(settings, *, checks=None, now=None, senders=None, log=print, heartbeat=ping_heartbeat):
    now = time.time() if now is None else now
    results = checks if checks is not None else run_checks(settings)
    state_path = settings.state_dir / "state.json"
    state = load_state(state_path)
    events = evaluate(results, state, settings, now)
    delivered = True
    if events:
        for event in events:
            log(f"{LABELS[event.kind]}: {event.result.check}: {event.result.detail}")
        subject, text = compose(events, settings, now)
        delivered = deliver(settings, subject, text, senders, log)
        if delivered:
            mark_notified(events, state, now)
    save_state(state_path, state)
    heartbeat(settings, results, log)
    return 0 if delivered else 1


def main(argv=None, environ=os.environ):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="print every check without alerting")
    group.add_argument("--test-alert", action="store_true", help="send a test message through every channel")
    group.add_argument("--save-unit-states", action="store_true",
                       help="as root: record the watched units' states in MONITOR_UNIT_STATES_FILE")
    args = parser.parse_args(argv)
    if args.save_unit_states:
        # Needs only these two settings, so a mistake elsewhere in monitor.env
        # cannot stop it; the checks themselves report that.
        path = str(environ.get("MONITOR_UNIT_STATES_FILE", "")).strip()
        if not path:
            print("Set MONITOR_UNIT_STATES_FILE first.", file=sys.stderr)
            return 2
        save_unit_states(path, watched_units(str(environ.get("MONITOR_UNITS", DEFAULT_UNITS)).split()))
        return 0
    try:
        settings = Settings.from_environ(environ)
    except ConfigError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return 2

    if args.test_alert:
        channels = settings.channels()
        if not channels:
            print("No alert channel is configured; set MONITOR_TELEGRAM_* or MONITOR_EMAIL_* first.")
            return 1
        subject = f"[{settings.name}] Test alert"
        text = (f"{subject}\n\nAlerts from {socket.gethostname()} reach you here. "
                f"Sent {_clock(time.time(), settings.time_zone)}.")
        failed = 0
        for channel in channels:
            try:
                SENDERS[channel](settings, subject, text)
                print(f"{channel}: sent")
            except Exception as error:  # noqa: BLE001
                failed += 1
                print(f"{channel}: FAILED ({type(error).__name__}: {getattr(error, 'reason', None) or error})")
        return 1 if failed else 0

    results = run_checks(settings, units=unit_lookup(settings))
    if args.status:
        for result in results:
            print(f"{result.status.upper():8} {result.title}: {result.detail}")
        return 0

    return run_once(settings, checks=results)


if __name__ == "__main__":
    sys.exit(main())
