"""The on-host monitor in deploy/monitor: checks, alert timing and delivery."""

import ast
import importlib.util
import json
import smtplib
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
MONITOR_PATH = REPOSITORY_ROOT / "deploy" / "monitor" / "hiresense_monitor.py"
_spec = importlib.util.spec_from_file_location("hiresense_monitor", MONITOR_PATH)
monitor = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = monitor  # dataclasses look the module up while loading
_spec.loader.exec_module(monitor)

OK, PROBLEM, UNKNOWN = monitor.OK, monitor.PROBLEM, monitor.UNKNOWN
READY = (200, {"status": "ready", "database": "ok", "schema": "current", "code_runner": "enabled"}, None)
DOWN = (None, None, "connection refused")


def _settings(tmp_path, **environ):
    environ.setdefault("MONITOR_STATE_DIR", str(tmp_path / "state"))
    return monitor.Settings.from_environ(environ)


def _metrics(server_errors=0, email_failures=0, tasks=None, database="ok"):
    return {
        "database": database,
        "requests": {"last_5_minutes": 40, "server_errors_last_5_minutes": server_errors},
        "email": {"window_minutes": 30, "delivery_failures": email_failures,
                  "latest_failure": "SMTP authentication failed" if email_failures else None},
        "tasks": tasks or {"runner": "on", "due": 0, "oldest_due_seconds": None,
                           "seconds_since_last_start": 30, "failed_last_hour": 0},
    }


def _host(ready=READY, metrics=None, units=None, disk=(40.0, 20 * 1024**3, 1), backup=None, now=0.0):
    """Fakes for run_checks: the backend's answers, systemd, the disk and the backup's status."""
    metrics = _metrics() if metrics is None else metrics
    units = units or {}

    def fetch(url):
        if url.endswith("/api/health/ready"):
            return ready
        return (200, metrics, None) if ready is not DOWN else DOWN

    def unit_state(unit):
        return units.get(unit, {"LoadState": "not-found", "ActiveState": "inactive"})

    def usage(_path):
        if isinstance(disk, Exception):
            raise disk
        return disk

    return {"fetch": fetch, "units": unit_state, "usage": usage, "clock": lambda: now,
            "backup_status": lambda _path: backup}


class _Recorder:
    """Stands in for the alert channels."""

    def __init__(self, fail=False):
        self.messages = []
        self.fail = fail

    def __call__(self, _settings, subject, text):
        if self.fail:
            raise OSError("network unreachable")
        self.messages.append((subject, text))


def _run(settings, now, recorder, **host):
    checks = monitor.run_checks(settings, **_host(now=now, **host))
    log = []
    code = monitor.run_once(
        settings, checks=checks, now=now, senders={"telegram": recorder, "email": recorder},
        log=log.append, heartbeat=lambda *_: None,
    )
    return code, log


TELEGRAM = {"MONITOR_TELEGRAM_BOT_TOKEN": "123:abc", "MONITOR_TELEGRAM_CHAT_ID": "42"}


# ---------------------------------------------------------------- acceptance


def test_stopping_the_backend_alerts_within_five_minutes_and_recovery_is_announced(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    alerts = _Recorder()
    stopped_at = 1_000.0

    _run(settings, stopped_at - 30, alerts)  # healthy
    alert_time = None
    for minute in range(5):
        now = stopped_at + 30 + 60 * minute  # the timer's runs after the stop
        _run(settings, now, alerts, ready=DOWN)
        if alerts.messages and alert_time is None:
            alert_time = now
    assert alert_time is not None and alert_time - stopped_at <= 5 * 60
    assert len(alerts.messages) == 1  # once, not every minute
    subject, text = alerts.messages[0]
    assert subject == "[HireSense] PROBLEM: Backend"
    assert "not answering on this server (connection refused)" in text
    assert "deploy/RUNBOOK.md" in text

    _run(settings, stopped_at + 400, alerts)
    assert alerts.messages[-1][0] == "[HireSense] RECOVERED: Backend"


def test_one_failed_check_during_a_restart_does_not_alert(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    alerts = _Recorder()
    _run(settings, 0, alerts)
    _run(settings, 60, alerts, ready=DOWN)
    _run(settings, 120, alerts)
    _run(settings, 180, alerts, ready=DOWN)
    assert alerts.messages == []


def test_a_lasting_problem_is_repeated_every_few_hours(tmp_path):
    settings = _settings(tmp_path, MONITOR_REMIND_HOURS="3", **TELEGRAM)
    alerts = _Recorder()
    for minute in range(0, 3 * 60 + 2):
        _run(settings, minute * 60.0, alerts, metrics=_metrics(email_failures=2))
    subjects = [subject for subject, _ in alerts.messages]
    assert subjects == ["[HireSense] PROBLEM: Email delivery", "[HireSense] STILL FAILING: Email delivery"]
    assert "(since " in alerts.messages[1][1]


def test_an_alert_that_could_not_be_sent_is_tried_again(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    broken, working = _Recorder(fail=True), _Recorder()
    code, log = _run(settings, 0, broken, metrics=_metrics(server_errors=9))
    assert code == 1
    assert any("Could not send the alert by telegram" in line for line in log)
    _run(settings, 60, working, metrics=_metrics(server_errors=9))
    assert [subject for subject, _ in working.messages] == ["[HireSense] PROBLEM: Server errors"]
    _run(settings, 120, working, metrics=_metrics(server_errors=9))
    assert len(working.messages) == 1


def test_without_a_channel_alerts_go_to_the_journal(tmp_path):
    settings = _settings(tmp_path)
    code, log = _run(settings, 0, _Recorder(), metrics=_metrics(server_errors=9))
    assert code == 0
    assert any("No alert channel is configured" in line and "Server errors" in line for line in log)
    code, log = _run(settings, 60, _Recorder(), metrics=_metrics(server_errors=9))
    assert log == []  # already reported


def test_several_changes_in_one_run_make_one_message(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    alerts = _Recorder()
    _run(settings, 0, alerts, metrics=_metrics(server_errors=7), disk=(91.0, 1024**3, 1))
    assert len(alerts.messages) == 1
    subject, text = alerts.messages[0]
    assert subject == "[HireSense] 2 problems"
    assert "PROBLEM  Server errors" in text and "PROBLEM  Disk space (/)" in text
    assert "/ is 91% full (1.0 GB free)." in text

    _run(settings, 60, alerts, disk=(91.0, 1024**3, 1))
    assert alerts.messages[-1][0] == "[HireSense] RECOVERED: Server errors"


# ---------------------------------------------------------------- the checks


def _by_check(results):
    return {result.check: result for result in results}


def test_a_healthy_host_passes_every_check(tmp_path):
    results = _by_check(monitor.run_checks(_settings(tmp_path), **_host()))
    assert {check: result.status for check, result in results.items()} == {
        "ready": OK,
        "code_runner": OK,
        "server_errors": OK,
        "email": OK,
        "tasks": OK,
        "disk:/": OK,
        "backup": OK,
        "unit:hiresense-demo-reset.service": OK,
        "unit:hiresense-backup.service": OK,
        "unit:hiresense-backup-drill.service": OK,
        "unit:hiresense-runner.service": OK,
        "unit:hiresense-runner.socket": OK,
    }


def test_a_database_outage_is_reported_as_not_ready(tmp_path):
    ready = (503, {"status": "not_ready", "database": "unavailable", "schema": "unknown",
                   "code_runner": "enabled"}, None)
    results = _by_check(monitor.run_checks(
        _settings(tmp_path),
        **_host(ready=ready, metrics=_metrics(database="unavailable"),
                units={"hiresense.service": {"LoadState": "loaded", "ActiveState": "active"}}),
    ))
    assert results["ready"].status == PROBLEM
    assert results["ready"].detail == (
        "HireSense is not ready (HTTP 503): database unavailable, schema unknown."
    )
    assert results["email"].status == UNKNOWN and results["tasks"].status == UNKNOWN
    assert results["server_errors"].status == OK


def test_a_stopped_service_is_named(tmp_path):
    results = _by_check(monitor.run_checks(
        _settings(tmp_path),
        **_host(ready=DOWN, units={"hiresense.service": {"LoadState": "loaded", "ActiveState": "failed"}}),
    ))
    assert results["ready"].detail == (
        "HireSense is not answering on this server (connection refused). hiresense.service is failed."
    )
    assert results["code_runner"].status == UNKNOWN


def test_the_nightly_demo_reset_is_not_an_outage(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    alerts = _Recorder()
    resetting = {"hiresense-demo-reset.service": {"LoadState": "loaded", "ActiveState": "activating"}}
    for minute in range(4):
        _run(settings, minute * 60.0, alerts, ready=DOWN, units=resetting)
    assert alerts.messages == []


def test_a_broken_code_runner_alerts_after_two_runs(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    alerts = _Recorder()
    ready = (200, {**READY[1], "code_runner": "unavailable"}, None)
    _run(settings, 0, alerts, ready=ready)
    assert alerts.messages == []
    _run(settings, 60, alerts, ready=ready)
    assert alerts.messages[0][0] == "[HireSense] PROBLEM: Code runner"


def test_a_switched_off_code_runner_is_fine(tmp_path):
    ready = (200, {**READY[1], "code_runner": "disabled"}, None)
    results = _by_check(monitor.run_checks(_settings(tmp_path), **_host(ready=ready)))
    assert results["code_runner"].status == OK


@pytest.mark.parametrize(
    ("tasks", "status"),
    [
        ({"runner": "on", "due": 4, "oldest_due_seconds": 900, "seconds_since_last_start": 800}, PROBLEM),
        ({"runner": "on", "due": 4, "oldest_due_seconds": 900, "seconds_since_last_start": None}, PROBLEM),
        # A long queue that is moving (a big bulk upload) is fine.
        ({"runner": "on", "due": 40, "oldest_due_seconds": 900, "seconds_since_last_start": 5}, OK),
        ({"runner": "on", "due": 1, "oldest_due_seconds": 120, "seconds_since_last_start": 900}, OK),
        ({"runner": "off", "due": 9, "oldest_due_seconds": 9_000, "seconds_since_last_start": None}, OK),
    ],
)
def test_stuck_background_work_is_a_problem(tmp_path, tasks, status):
    result = monitor.check_tasks({"tasks": tasks}, _settings(tmp_path))
    assert result.status == status


def test_email_failures_name_the_latest_reason(tmp_path):
    result = monitor.check_email(_metrics(email_failures=3), _settings(tmp_path))
    assert result.status == PROBLEM
    assert result.detail.startswith(
        "3 emails failed to send in the last 30 minutes (latest: SMTP authentication failed)."
    )


def test_disk_paths_on_one_file_system_are_checked_once(tmp_path):
    settings = _settings(tmp_path, MONITOR_DISK_PATHS="/ /var/lib", MONITOR_DISK_PERCENT="85")
    results = monitor.check_disks(settings, lambda path: (86.0, 5 * 1024**3, 7))
    assert [(result.check, result.status) for result in results] == [("disk:/", PROBLEM)]
    unreadable = monitor.check_disks(settings, lambda path: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))
    assert {result.status for result in unreadable} == {UNKNOWN}


def test_failed_units_alert_and_missing_ones_are_skipped():
    results = _by_check(monitor.check_units({
        "hiresense-demo-reset.service": {"LoadState": "loaded", "ActiveState": "failed", "Result": "exit-code"},
        "hiresense-backup.service": {"LoadState": "not-found", "ActiveState": "inactive"},
        "hiresense-runner.service": {"LoadState": "loaded", "ActiveState": "active", "SubState": "running"},
        "hiresense-runner.socket": None,
    }))
    assert results["unit:hiresense-demo-reset.service"].status == PROBLEM
    assert "journalctl -u hiresense-demo-reset.service" in results["unit:hiresense-demo-reset.service"].detail
    assert results["unit:hiresense-backup.service"].status == OK
    assert results["unit:hiresense-runner.service"].status == OK
    assert results["unit:hiresense-runner.socket"].status == UNKNOWN


def test_a_broken_check_does_not_stop_the_others(tmp_path):
    host = _host()
    host["usage"] = lambda path: 1 / 0
    results = _by_check(monitor.run_checks(_settings(tmp_path), **host))
    assert results["disk"].status == UNKNOWN
    assert results["ready"].status == OK


def test_systemctl_output_is_read_as_properties():
    class Completed:
        returncode = 0
        stdout = "LoadState=loaded\nActiveState=failed\nSubState=failed\nResult=exit-code\n"

    calls = []

    def run(command, **options):
        calls.append(command)
        return Completed()

    state = monitor.unit_state("hiresense-backup.service", run=run)
    if state is None:  # no systemctl on this machine
        pytest.skip("systemctl is not installed")
    assert state == {"LoadState": "loaded", "ActiveState": "failed", "SubState": "failed", "Result": "exit-code"}
    assert calls[0][1:3] == ["show", "hiresense-backup.service"]


def test_the_root_step_records_unit_states_for_the_unprivileged_run(tmp_path):
    path = tmp_path / "unit-states.json"
    states = {
        "hiresense.service": {"LoadState": "loaded", "ActiveState": "active", "SubState": "running"},
        "hiresense-backup.service": {"LoadState": "loaded", "ActiveState": "failed", "Result": "exit-code"},
    }
    monitor.save_unit_states(path, monitor.watched_units(["hiresense-backup.service"]),
                             state=states.get, clock=lambda: 1_000.0)

    assert path.stat().st_mode & 0o777 == 0o644  # the dynamic user only reads it
    assert list(tmp_path.iterdir()) == [path]
    lookup = monitor.saved_unit_states(path, clock=lambda: 1_030.0)
    assert lookup("hiresense-backup.service")["ActiveState"] == "failed"
    assert lookup("hiresense-demo-reset.service") is None  # systemd could not be asked
    assert lookup("never-recorded.service") is None
    # A stale, missing or damaged file is ignored.
    assert monitor.saved_unit_states(path, clock=lambda: 1_000.0 + monitor.UNIT_STATES_MAX_AGE + 1) is None
    assert monitor.saved_unit_states(tmp_path / "missing.json") is None
    (tmp_path / "damaged.json").write_text("{not json")
    assert monitor.saved_unit_states(tmp_path / "damaged.json") is None


def test_a_failed_unit_alerts_although_the_run_itself_cannot_ask_systemd(tmp_path, monkeypatch):
    path = tmp_path / "unit-states.json"
    environ = {"MONITOR_STATE_DIR": str(tmp_path / "state"), "MONITOR_UNIT_STATES_FILE": str(path),
               "MONITOR_UNITS": "hiresense-backup.service"}

    def as_root(unit, run=None):
        if unit == "hiresense-backup.service":
            return {"LoadState": "loaded", "ActiveState": "failed", "SubState": "failed", "Result": "exit-code"}
        return {"LoadState": "loaded", "ActiveState": "active", "SubState": "running"}

    monkeypatch.setattr(monitor, "unit_state", as_root)
    assert monitor.main(["--save-unit-states"], environ=environ) == 0

    # The unprivileged run: systemctl fails there ("Transport endpoint is not connected").
    monkeypatch.setattr(monitor, "unit_state", lambda unit, run=None: None)
    settings = _settings(tmp_path, **environ)
    host = _host()
    host["units"] = monitor.unit_lookup(settings)
    results = _by_check(monitor.run_checks(settings, **host))
    assert results["unit:hiresense-backup.service"].status == PROBLEM

    # Without the file (say, --status run by hand), it asks systemd directly.
    path.unlink()
    assert monitor.unit_lookup(settings) is monitor.unit_state


def test_saving_unit_states_needs_only_its_own_setting(tmp_path):
    # A mistake elsewhere in monitor.env must not stop the root step.
    broken = {"MONITOR_BACKEND_URL": "http://example.com", "MONITOR_UNITS": "hiresense-runner.socket"}
    assert monitor.main(["--save-unit-states"], environ=broken) == 2
    broken["MONITOR_UNIT_STATES_FILE"] = str(tmp_path / "unit-states.json")
    assert monitor.main(["--save-unit-states"], environ=broken) == 0
    saved = json.loads((tmp_path / "unit-states.json").read_text())
    assert set(saved["units"]) == {"hiresense.service", "hiresense-demo-reset.service", "hiresense-runner.socket"}


# ---------------------------------------------------------------- state and settings


def test_a_damaged_state_file_starts_fresh(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "state.json").write_text("{not json")
    alerts = _Recorder()
    _run(settings, 0, alerts, metrics=_metrics(server_errors=9))
    assert len(alerts.messages) == 1
    saved = json.loads((tmp_path / "state" / "state.json").read_text())
    assert saved["checks"]["server_errors"]["notified"] == PROBLEM


def test_checks_no_longer_configured_are_forgotten(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    _run(settings, 0, _Recorder())
    fewer = _settings(tmp_path, MONITOR_UNITS="hiresense-runner.service", **TELEGRAM)
    _run(fewer, 60, _Recorder())
    saved = json.loads((tmp_path / "state" / "state.json").read_text())
    assert "unit:hiresense-backup.service" not in saved["checks"]
    assert "unit:hiresense-runner.service" in saved["checks"]


@pytest.mark.parametrize(
    "environ",
    [
        {"MONITOR_BACKEND_URL": "https://hiresense.example"},
        {"MONITOR_HEARTBEAT_URL": "http://hc-ping.com/abc"},
        {"MONITOR_DISK_PERCENT": "120"},
        {"MONITOR_READY_FAILURES": "two"},
        {"MONITOR_REMIND_HOURS": "0"},
        {"MONITOR_BACKUP_MAX_AGE_HOURS": "1"},
    ],
)
def test_bad_settings_stop_the_monitor(environ, capsys):
    assert monitor.main([], environ) == 2
    assert "Configuration error" in capsys.readouterr().err


def test_channels_need_every_setting(tmp_path):
    assert _settings(tmp_path).channels() == []
    assert _settings(tmp_path, MONITOR_TELEGRAM_BOT_TOKEN="1:a").channels() == []
    assert _settings(tmp_path, **TELEGRAM).channels() == ["telegram"]
    email = {"MONITOR_EMAIL_TO": "ops@example.com, me@example.com", "MONITOR_EMAIL_FROM": "alerts@example.com"}
    assert _settings(tmp_path, **email).channels() == []
    assert _settings(tmp_path, MONITOR_SMTP_HOST="smtp.example.com", **email).channels() == ["email"]
    both = _settings(tmp_path, MONITOR_RESEND_API_KEY="re_x", **email, **TELEGRAM)
    assert both.channels() == ["telegram", "email"]
    assert both.email_to == ("ops@example.com", "me@example.com")


def test_test_alert_needs_a_channel(tmp_path, capsys):
    assert monitor.main(["--test-alert"], {"MONITOR_STATE_DIR": str(tmp_path)}) == 1
    assert "No alert channel is configured" in capsys.readouterr().out


def test_alert_times_are_shown_in_the_configured_zone(tmp_path):
    settings = _settings(tmp_path)
    result = monitor.Result("ready", "Backend", PROBLEM, "down")
    _subject, text = monitor.compose([monitor.Event("problem", result, 0)], settings, 0, host="vps")
    assert "Server vps, 01 Jan 1970, 05:30 IST." in text


# ---------------------------------------------------------------- delivery


class _Capture(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).requests.append((self.path, dict(self.headers), body))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *_args):
        pass


@pytest.fixture
def capture_server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    _Capture.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Capture)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", _Capture.requests
    finally:
        server.shutdown()
        server.server_close()


def test_telegram_messages_are_plain_text_to_the_chat(tmp_path, capture_server):
    base, requests = capture_server
    settings = _settings(tmp_path, MONITOR_TELEGRAM_API=base, **TELEGRAM)
    monitor.send_telegram(settings, "subject", "line one\nline two")
    path, _headers, body = requests[0]
    assert path == "/bot123:abc/sendMessage"
    assert json.loads(body) == {"chat_id": "42", "text": "line one\nline two", "disable_web_page_preview": True}


def test_email_through_resend(tmp_path, capture_server):
    base, requests = capture_server
    settings = _settings(
        tmp_path, MONITOR_RESEND_API=f"{base}/emails", MONITOR_RESEND_API_KEY="re_secret",
        MONITOR_EMAIL_TO="ops@example.com", MONITOR_EMAIL_FROM="alerts@example.com",
    )
    monitor.send_email(settings, "[HireSense] PROBLEM: Backend", "details")
    _path, headers, body = requests[0]
    assert headers["Authorization"] == "Bearer re_secret"
    assert json.loads(body) == {
        "from": "alerts@example.com", "to": ["ops@example.com"],
        "subject": "[HireSense] PROBLEM: Backend", "text": "details",
    }


def test_email_through_smtp_uses_starttls_and_logs_in(tmp_path, monkeypatch):
    sent = {}

    class FakeSMTP:
        esmtp_features = {"auth": "LOGIN"}

        def __init__(self, host, port, timeout):
            sent["server"] = (host, port, timeout)

        def ehlo_or_helo_if_needed(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def starttls(self, context):
            sent["tls"] = True

        def login(self, user, password):
            sent["login"] = (user, password)

        def send_message(self, message):
            sent["message"] = message

    monkeypatch.setattr(monitor.smtplib, "SMTP", FakeSMTP)
    settings = _settings(
        tmp_path, MONITOR_SMTP_HOST="smtp.example.com", MONITOR_SMTP_USER="alerts",
        MONITOR_SMTP_PASSWORD="pw", MONITOR_EMAIL_TO="ops@example.com", MONITOR_EMAIL_FROM="alerts@example.com",
    )
    monitor.send_email(settings, "subject", "body")
    assert sent["server"] == ("smtp.example.com", 587, 20)
    assert sent["tls"] and sent["login"] == ("alerts", "pw")
    assert sent["message"]["To"] == "ops@example.com"


def test_a_refused_mail_login_reads_as_one_not_as_a_dropped_connection(gmail_like_smtp):
    # Gmail hangs up after refusing a login; smtplib's own login() would then
    # retry on the closed socket and report SMTPServerDisconnected instead.
    server = smtplib.SMTP(gmail_like_smtp.host, gmail_like_smtp.port, timeout=5)
    with pytest.raises(smtplib.SMTPAuthenticationError) as refused:
        monitor.smtp_login(server, "alerts@example.com", "wrong-password")
    assert refused.value.smtp_code == 535
    assert b"BadCredentials" in refused.value.smtp_error
    server.close()

    with smtplib.SMTP(gmail_like_smtp.host, gmail_like_smtp.port, timeout=5) as server:
        monitor.smtp_login(server, "alerts@example.com", "right-password")


def test_mail_login_without_plain_uses_the_server_s_other_method(gmail_like_smtp):
    gmail_like_smtp.handler.mechanisms = "LOGIN"
    with smtplib.SMTP(gmail_like_smtp.host, gmail_like_smtp.port, timeout=5) as server:
        monitor.smtp_login(server, "alerts@example.com", "right-password")


def test_every_run_pings_the_heartbeat(tmp_path, capture_server):
    base, requests = capture_server
    settings = _settings(tmp_path, MONITOR_HEARTBEAT_URL="https://placeholder.example/ping")
    object.__setattr__(settings, "heartbeat_url", f"{base}/ping/abc")
    failing = [monitor.Result("disk:/", "Disk space (/)", PROBLEM, "full")]
    monitor.ping_heartbeat(settings, failing)
    monitor.ping_heartbeat(settings, [])
    assert [(path, body) for path, _headers, body in requests] == [
        ("/ping/abc", b"Failing: Disk space (/)"),
        ("/ping/abc", b"All checks pass."),
    ]


def test_the_monitor_needs_only_the_system_python():
    tree = ast.parse(MONITOR_PATH.read_text())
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
    assert modules <= sys.stdlib_module_names | {"__future__"}, modules


# ---------------------------------------------------------------- backups

BACKUP_AT = datetime(2026, 12, 15, 20, 47, tzinfo=timezone.utc).timestamp()  # 02:17 in India


def _backup_status(finished_at, *, failed=None):
    status = {"last_success": {"finished_at": finished_at, "snapshot": "1a2b3c4d", "files": 120,
                               "bytes": 50 * 1024**2}}
    status["last_run"] = ({"ok": False, "error": failed} if failed
                          else {"ok": True, "finished_at": finished_at})
    return status


def test_backups_that_stop_succeeding_alert_with_the_reason_and_recover(tmp_path):
    settings = _settings(tmp_path, **TELEGRAM)
    alerts = _Recorder()
    good = _backup_status("2026-12-15T20:47:00+00:00")
    failed = _backup_status("2026-12-15T20:47:00+00:00",
                            failed="Could not store the backup: connection refused")

    _run(settings, BACKUP_AT + 3600, alerts, backup=good)
    _run(settings, BACKUP_AT + 29 * 3600, alerts, backup=failed)  # the failed unit alerts for that night
    assert alerts.messages == []

    _run(settings, BACKUP_AT + 31 * 3600, alerts, backup=failed)
    subject, text = alerts.messages[0]
    assert subject == "[HireSense] PROBLEM: Backups"
    assert ("The last good backup finished 31 hours ago (16 Dec 2026, 02:17 IST). "
            "The last run failed: Could not store the backup: connection refused.") in text

    _run(settings, BACKUP_AT + 32 * 3600, alerts, backup=_backup_status("2026-12-17T03:47:00+00:00"))
    assert alerts.messages[-1][0] == "[HireSense] RECOVERED: Backups"


def test_a_server_without_backups_is_not_nagged_but_a_first_failed_backup_is(tmp_path):
    settings = _settings(tmp_path)
    result = monitor.check_backup(settings, 0.0, read=lambda _path: None)
    assert (result.status, result.detail) == (OK, "Not set up on this server.")

    first = {"last_run": {"ok": False, "error": "Could not dump the database: password authentication failed"}}
    result = monitor.check_backup(settings, 0.0, read=lambda _path: first)
    assert (result.status, result.detail) == (PROBLEM, (
        "No backup has succeeded yet. The last run failed: Could not dump the database: "
        "password authentication failed."))


def test_the_backup_status_file_is_read_from_disk(tmp_path):
    status_path = tmp_path / "status.json"
    settings = _settings(tmp_path, MONITOR_BACKUP_STATUS=str(status_path))
    assert monitor.check_backup(settings, 0.0).detail == "Not set up on this server."

    status_path.write_text("{not json")
    assert monitor.check_backup(settings, 0.0).status == UNKNOWN

    status_path.write_text(json.dumps(_backup_status("2026-12-15T20:47:00+00:00")))
    result = monitor.check_backup(settings, BACKUP_AT + 2 * 3600)
    assert (result.status, result.detail) == (
        OK, "Last good backup 1a2b3c4d finished 16 Dec 2026, 02:17 IST: 120 files, 50.0 MB.")


def test_the_quarterly_restore_drill_is_watched_by_default(tmp_path):
    assert "hiresense-backup-drill.service" in _settings(tmp_path).units
