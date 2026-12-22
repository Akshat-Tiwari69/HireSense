"""Request ids, structured logs, the monitor's facts and PII-free error tracking."""

import ast
import io
import json
import logging
import time
from pathlib import Path

import pytest
import sentry_sdk
from flask import Flask
from sentry_sdk.transport import Transport

import error_tracking
import log_setup
import ops_metrics
import ops_routes
from app import app
from request_logger import REQUEST_ID_HEADER, init_request_logging

BACKEND_DIR = Path(__file__).resolve().parents[1]
TOKEN = "Zq3_secretAssessmentToken_0123456789abcdefXYZ"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"
# Kept away from the lines that raise: Sentry sends a few source lines around
# each frame, and this file's source is not personal data.
EMAIL = "priya" + "@example.com"


# --------------------------------------------------------------- log format


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, "json"),
        ({"APP_ENV": "production"}, "json"),
        ({"APP_ENV": "development"}, "text"),
        ({"APP_ENV": "test"}, "text"),
        ({"APP_ENV": "production", "LOG_FORMAT": "text"}, "text"),
        ({"APP_ENV": "development", "LOG_FORMAT": " JSON "}, "json"),
    ],
)
def test_production_logs_are_json_unless_asked_otherwise(environ, expected):
    assert log_setup.log_format(environ) == expected


@pytest.mark.parametrize("environ", [{"LOG_FORMAT": "xml"}, {"LOG_LEVEL": "LOUD"}])
def test_bad_log_settings_stop_startup(environ):
    with pytest.raises(RuntimeError):
        log_setup.log_format(environ)
        log_setup.log_level(environ)


def _logged_lines(log_format, emit):
    """Run emit() inside a request of a small app; return what the handler wrote."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(log_setup.RequestIdFilter())
    handler.setFormatter(
        log_setup.JsonFormatter() if log_format == "json" else log_setup.TextFormatter()
    )
    test_logger = logging.getLogger("observability-test")
    test_logger.addHandler(handler)
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    small_app = Flask(__name__)
    init_request_logging(small_app)

    @small_app.get("/api/emit")
    def emit_route():
        emit(test_logger)
        return {"ok": True}

    try:
        response = small_app.test_client().get("/api/emit")
    finally:
        test_logger.removeHandler(handler)
    return response, stream.getvalue().splitlines()


def test_json_lines_carry_the_request_id_extra_fields_and_tracebacks():
    def emit(test_logger):
        test_logger.info("checked %s", "/api/interviewee/assessment/verify/" + TOKEN, extra={"http": {"status": 200}})
        try:
            raise ValueError("/api/interviewee/assessment/verify/" + TOKEN)
        except ValueError:
            test_logger.exception("failed")

    response, lines = _logged_lines("json", emit)
    first, second = (json.loads(line) for line in lines if line.startswith("{"))

    request_id = response.headers[REQUEST_ID_HEADER]
    assert first["request_id"] == second["request_id"] == request_id
    assert first["level"] == "INFO" and first["logger"] == "observability-test"
    assert first["http"] == {"status": 200}
    assert first["message"] == "checked /api/interviewee/assessment/verify/<redacted>"
    assert "ValueError" in second["exception"]
    assert first["time"].endswith("+00:00")
    assert TOKEN not in "\n".join(lines)


def test_text_lines_name_the_request_and_redact_tokens_in_tracebacks():
    def emit(test_logger):
        try:
            raise ValueError("/api/interviewee/assessment/start-by-token/" + TOKEN)
        except ValueError:
            test_logger.exception("failed")

    response, lines = _logged_lines("text", emit)
    text = "\n".join(lines)

    assert f"[request {response.headers[REQUEST_ID_HEADER]}]" in lines[0]
    assert "start-by-token/<redacted>" in text
    assert TOKEN not in text


def test_logging_setup_can_run_twice_without_doubling_lines():
    root = logging.getLogger()
    before = [handler for handler in root.handlers if not isinstance(handler, log_setup._HireSenseHandler)]
    stream = io.StringIO()
    try:
        log_setup.configure_logging({"LOG_FORMAT": "json"}, stream=stream)
        log_setup.configure_logging({"LOG_FORMAT": "json"}, stream=stream)
        ours = [handler for handler in root.handlers if isinstance(handler, log_setup._HireSenseHandler)]
        logging.getLogger("observability-test-root").warning("once")
        assert len(ours) == 1
        assert stream.getvalue().count('"once"') == 1
    finally:
        log_setup.configure_logging({"APP_ENV": "test"})
    assert [handler for handler in root.handlers if not isinstance(handler, log_setup._HireSenseHandler)] == before


# --------------------------------------------------------------- request ids


def test_every_response_names_its_own_request():
    client = app.test_client()
    first = client.get("/api/health").headers[REQUEST_ID_HEADER]
    second = client.get("/api/health").headers[REQUEST_ID_HEADER]

    assert len(first) == 16 and int(first, 16) >= 0
    assert first != second


def test_an_unhandled_error_answers_with_its_request_id(monkeypatch):
    def broken():
        raise RuntimeError("boom")

    monkeypatch.setitem(app.view_functions, "health_check", broken)
    response = app.test_client().get("/api/health")

    assert response.status_code == 500
    assert response.get_json()["message"] == "Internal server error"
    assert response.get_json()["request_id"] == response.headers[REQUEST_ID_HEADER]


def test_route_handlers_never_answer_500_without_logging_why():
    """A swallowed exception must reach the log, and so error tracking."""
    silent = []
    for path in sorted(BACKEND_DIR.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ExceptHandler):
                continue
            body = "\n".join(ast.unparse(statement) for statement in node.body)
            answers_500 = any(
                isinstance(child, ast.Return) and child.value is not None
                and "500" in ast.unparse(child.value)
                for child in ast.walk(node)
            )
            logged = any(
                call in body for call in ("logger.error", "logger.exception", "logger.critical")
            )
            if answers_500 and not logged:
                silent.append(f"{path.name}:{node.lineno}")
    assert silent == []


# --------------------------------------------------------------- the monitor's facts


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_rolling_count_forgets_events_older_than_its_window():
    clock = _Clock()
    count = ops_metrics.RollingCount(window=300, bucket=10, clock=clock)
    count.add()
    clock.now += 5
    count.add(2)
    clock.now += 200
    count.add()
    assert count.total() == 4
    clock.now += 101
    assert count.total() == 1
    clock.now += 300
    assert count.total() == 0


def test_server_errors_are_counted_but_health_checks_are_not(monkeypatch):
    monkeypatch.setattr(ops_metrics, "_recent_requests", ops_metrics.RollingCount())
    monkeypatch.setattr(ops_metrics, "_recent_server_errors", ops_metrics.RollingCount())
    monkeypatch.setattr(ops_metrics, "_totals", {"requests": 0, "server_errors": 0})

    ops_metrics.record_response("/api/jobs/postings", 200)
    ops_metrics.record_response("/api/admin/candidates", 500)
    ops_metrics.record_response("/api/interviewee/run-code", 503)
    ops_metrics.record_response("/api/health/ready", 503)

    assert ops_metrics.request_counts() == {
        "last_5_minutes": 3,
        "server_errors_last_5_minutes": 2,
        "total": 3,
        "server_errors_total": 2,
    }


class _FactsCursor:
    def __init__(self, fail=False):
        self.fail = fail
        self.queries = []

    def execute(self, query, params=None):
        if self.fail:
            raise RuntimeError("database down")
        self.queries.append((query, params))

    def fetchone(self):
        if "email_logs" in self.queries[-1][0]:
            return (2, None, "SMTP authentication failed")
        return (3, 812.6, 700.2, 1)


class _FactsConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.rolled_back = False

    def cursor(self):
        return self._cursor

    def rollback(self):
        self.rolled_back = True


def _use_connection(monkeypatch, connection):
    returned = []
    monkeypatch.setattr(ops_routes, "get_connection", lambda: connection)
    monkeypatch.setattr(ops_routes, "return_connection", returned.append)
    return returned


def test_metrics_report_email_and_task_trouble_to_the_host(monkeypatch):
    cursor = _FactsCursor()
    connection = _FactsConnection(cursor)
    returned = _use_connection(monkeypatch, connection)
    monkeypatch.setattr(ops_routes.background_tasks, "runner_started", lambda: True)

    response = app.test_client().get("/api/health/metrics")
    body = response.get_json()

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert body["database"] == "ok"
    assert body["email"] == {
        "window_minutes": 30,
        "delivery_failures": 2,
        "latest_failure_at": None,
        "latest_failure": "SMTP authentication failed",
    }
    assert body["tasks"] == {
        "runner": "on",
        "due": 3,
        "oldest_due_seconds": 812,
        "seconds_since_last_start": 700,
        "failed_last_hour": 1,
    }
    assert set(body["requests"]) == {
        "last_5_minutes", "server_errors_last_5_minutes", "total", "server_errors_total",
    }
    assert body["uptime_seconds"] >= 0 and body["started_at"]
    # Typed input mistakes are not delivery failures.
    email_query, email_params = cursor.queries[0]
    assert "invalid recipient email" in email_params[1]
    assert connection.rolled_back and returned == [connection]


def test_no_recent_failure_names_no_error():
    class Quiet:
        def execute(self, query, params=None):
            pass

        def fetchone(self):
            return (0, None, None)

    assert ops_metrics.email_facts(Quiet()) == {
        "window_minutes": 30,
        "delivery_failures": 0,
        "latest_failure_at": None,
        "latest_failure": None,
    }


def test_metrics_survive_a_database_outage(monkeypatch):
    connection = _FactsConnection(_FactsCursor(fail=True))
    _use_connection(monkeypatch, connection)

    body = app.test_client().get("/api/health/metrics").get_json()

    assert body["database"] == "unavailable"
    assert "email" not in body and "requests" in body


@pytest.mark.parametrize(
    "environ",
    [
        {"HTTP_X_FORWARDED_FOR": "203.0.113.9"},
        {"HTTP_X_FORWARDED_PROTO": "https"},
        {"HTTP_FORWARDED": "for=203.0.113.9"},
        {"REMOTE_ADDR": "203.0.113.9"},
        {"REMOTE_ADDR": "10.0.0.5"},
    ],
)
def test_metrics_are_hidden_from_everyone_but_the_host(monkeypatch, environ):
    _use_connection(monkeypatch, _FactsConnection(_FactsCursor()))

    response = app.test_client().get("/api/health/metrics", environ_overrides=environ)

    assert response.status_code == 404


# --------------------------------------------------------------- browser reports


def test_browser_errors_are_logged_without_personal_data(caplog):
    report = {
        "kind": "render",
        "name": "TypeError",
        "message": f"Cannot read name of undefined for priya@example.com {JWT}",
        "stack": "TypeError: x\n    at CandidateRow (https://hiresense.example/assets/index-a1.js:12:34)",
        "component_stack": "\n    at CandidateRow\n    at Dashboard",
        "path": f"/assessment?email=priya@example.com#token={TOKEN}",
        "secret": "ignored field",
    }
    with caplog.at_level(logging.WARNING, logger="ops_routes"):
        response = app.test_client().post(
            "/api/client-errors",
            json=report,
            headers={"User-Agent": "Mozilla/5.0 test"},
            environ_overrides={"REMOTE_ADDR": "198.51.100.7"},
        )

    assert response.status_code == 204
    record = next(r for r in caplog.records if r.name == "ops_routes")
    logged = record.client_error
    assert logged["path"] == "/assessment"
    assert logged["kind"] == "render"
    assert logged["user_agent"] == "Mozilla/5.0 test"
    assert logged["top_frame"].startswith("at CandidateRow")
    assert "secret" not in logged
    flat = json.dumps(logged) + record.getMessage()
    for leaked in ("priya@example.com", TOKEN, JWT):
        assert leaked not in flat


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"[1, 2]", 400),
        (b'{"name": "Error"}', 400),
        (b"not json", 400),
        (json.dumps({"message": "x" * 20_000}).encode(), 413),
    ],
)
def test_browser_reports_must_be_small_json_objects(body, status):
    response = app.test_client().post(
        "/api/client-errors",
        data=body,
        content_type="application/json",
        environ_overrides={"REMOTE_ADDR": "198.51.100.8"},
    )
    assert response.status_code == status


def test_browser_reports_are_rate_limited_per_address():
    client = app.test_client()
    statuses = [
        client.post(
            "/api/client-errors",
            json={"message": f"error {number}"},
            environ_overrides={"REMOTE_ADDR": "198.51.100.99"},
        ).status_code
        for number in range(12)
    ]
    assert statuses[:10] == [204] * 10
    assert statuses[10:] == [429, 429]


# --------------------------------------------------------------- scrubbing


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Key (lower(email::text))=(Priya.S@Example.co.in) already exists.",
         "Key (lower(email::text))=([email]) already exists."),
        (f"GET /api/interviewee/assessment/verify/{TOKEN} failed",
         "GET /api/interviewee/assessment/verify/<redacted> failed"),
        (f"Authorization: Bearer {JWT}", "Authorization: Bearer [jwt]"),
        ("Bearer sk_live_abcdefgh12345678", "Bearer [redacted]"),
        ("POST https://api.example.com/v1/x?email=a@b.co&key=1 failed",
         "POST https://api.example.com/v1/x failed"),
        ("password=hunter2!! api_key: sk-abcdef", "password=[redacted] api_key: [redacted]"),
        ("Call +91 98765 43210 or 9876543210", "Call [phone] or [phone]"),
        (f"value {TOKEN} leaked", "value [token] leaked"),
        ("Resend rejected request (HTTP 422)", "Resend rejected request (HTTP 422)"),
        ("Invalid token provided at 2026-12-15 16:28", "Invalid token provided at 2026-12-15 16:28"),
    ],
)
def test_scrubbing_removes_personal_data_and_secrets(text, expected):
    assert error_tracking.scrub_text(text) == expected


@pytest.mark.parametrize("piece", ["a", "%", "a.", "a@a.", "http://a"])
def test_scrubbing_one_long_run_is_quick(piece):
    started = time.perf_counter()
    error_tracking.scrub_text(piece * (200_000 // len(piece)))

    assert time.perf_counter() - started < 5


def test_scrubbed_events_keep_the_stack_and_route_but_not_the_person():
    event = {
        "request": {
            "url": f"https://hiresense.example/api/interviewee/assessment/verify/{TOKEN}?email=a@b.co",
            "method": "GET",
            "query_string": "email=a@b.co",
            "data": {"resume": "Priya's resume"},
            "cookies": {"session": "abc"},
            "env": {"REMOTE_ADDR": "203.0.113.9"},
            "headers": {
                "User-Agent": "Mozilla/5.0",
                "Authorization": f"Bearer {JWT}",
                "X-Assessment-Token": TOKEN,
                "X-Forwarded-For": "203.0.113.9",
                "Referer": f"https://hiresense.example/assessment#token={TOKEN}",
            },
        },
        "user": {"email": "a@b.co", "ip_address": "203.0.113.9"},
        "exception": {"values": [{
            "type": "IntegrityError",
            "value": "duplicate key (a@b.co)",
            "stacktrace": {"frames": [{"function": "save", "vars": {"email": "a@b.co"}}]},
        }]},
        "threads": {"values": [{"stacktrace": {"frames": [{"function": "run", "vars": {"x": 1}}]}}]},
        "logentry": {"message": "saving %s", "params": ["a@b.co"]},
        "extra": {"nested": {"contact": "call +91 98765 43210"}},
        "breadcrumbs": {"values": [
            {"category": "request_logger", "message": "GET / | IP: 203.0.113.9"},
            {"category": "subprocess", "message": "python -I reader.py /tmp/resume.pdf"},
            {"category": "httplib", "data": {"url": "https://api.resend.com/emails?x=a@b.co", "http.query": "x=a@b.co"}},
            {"category": "app", "message": "mailed a@b.co"},
        ]},
    }
    with app.test_request_context("/api/x"):
        from flask import g
        g.request_id = "0123456789abcdef"
        cleaned = error_tracking.scrub_event(event)

    assert cleaned["request"] == {
        "method": "GET",
        "url": "https://hiresense.example/api/interviewee/assessment/verify/<redacted>",
        "headers": {"User-Agent": "Mozilla/5.0"},
    }
    assert "user" not in cleaned
    assert cleaned["tags"]["request_id"] == "0123456789abcdef"
    assert cleaned["exception"]["values"][0]["value"] == "duplicate key ([email])"
    assert "vars" not in cleaned["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert "vars" not in cleaned["threads"]["values"][0]["stacktrace"]["frames"][0]
    assert cleaned["logentry"]["params"] == ["[email]"]
    assert cleaned["extra"]["nested"]["contact"] == "call [phone]"
    crumbs = cleaned["breadcrumbs"]["values"]
    assert [crumb["category"] for crumb in crumbs] == ["httplib", "app"]
    assert crumbs[0]["data"] == {"url": "https://api.resend.com/emails"}
    assert crumbs[1]["message"] == "mailed [email]"
    flat = json.dumps(cleaned)
    for leaked in ("a@b.co", TOKEN, JWT, "203.0.113.9", "resume", "98765"):
        assert leaked not in flat


def test_browser_stacks_become_frames_oldest_first():
    stack = "\n".join([
        "TypeError: x",
        "    at CandidateRow (https://h.example/assets/index-a1.js:12:34)",
        "    at https://h.example/assets/index-a1.js:40:10",
        "onClick@https://h.example/assets/index-a1.js:5:6",
        "@https://h.example/assets/index-a1.js?token=abc:7:8",
        "not a frame",
    ])
    frames = error_tracking.parse_js_stack(stack)

    assert [(frame["function"], frame["lineno"]) for frame in frames] == [
        ("?", 7), ("onClick", 5), ("?", 40), ("CandidateRow", 12),
    ]
    assert {frame["abs_path"] for frame in frames} == {"https://h.example/assets/index-a1.js"}
    assert frames[-1]["colno"] == 34
    assert all(frame["in_app"] for frame in frames)


# --------------------------------------------------------------- Sentry itself


def test_error_tracking_stays_off_without_a_dsn(monkeypatch):
    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **options: calls.append(options))
    assert error_tracking.init_error_tracking({}) is False
    assert error_tracking.init_error_tracking({"SENTRY_DSN": "  "}) is False
    assert calls == []


def test_error_tracking_collects_nothing_personal(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **options: calls.append(options))
    monkeypatch.setattr(error_tracking, "_enabled", False)
    release_file = tmp_path / ".release"
    release_file.write_text("a" * 40 + "\n")
    monkeypatch.setattr(error_tracking, "_RELEASE_FILE", release_file)

    assert error_tracking.init_error_tracking(
        {"SENTRY_DSN": "https://key@o1.ingest.example/1", "APP_ENV": "production"}
    ) is True
    options = calls[0]
    assert options["environment"] == "production"
    assert options["release"] == "a" * 40
    collection = options["data_collection"]
    assert collection["user_info"] is False
    assert collection["http_bodies"] == []
    assert collection["stack_frame_variables"] is False
    assert collection["cookies"] == {"mode": "off"}
    assert collection["url_query_params"] == {"mode": "off"}
    assert collection["http_headers"]["request"]["mode"] == "allowlist"
    assert collection["gen_ai"] == {"inputs": False, "outputs": False}
    assert options["before_send"] is error_tracking.scrub_event
    assert options["before_breadcrumb"] is error_tracking.scrub_breadcrumb
    assert options["auto_enabling_integrations"] is False
    assert options["trace_propagation_targets"] == []
    assert "traces_sample_rate" not in options
    logging_integration = next(
        integration for integration in options["integrations"]
        if integration.identifier == "logging"
    )
    # No Sentry Logs: every log line would carry IP addresses.
    assert logging_integration._logs_handler is None


class _CapturingTransport(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.events = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type == "event":
                self.events.append(item.payload.json)


@pytest.fixture
def sentry_events(monkeypatch):
    """Real Sentry SDK and app, with events kept in memory instead of sent."""
    transport = _CapturingTransport()
    real_init = sentry_sdk.init

    def init_with_transport(**options):
        return real_init(transport=transport, **options)

    monkeypatch.setattr(sentry_sdk, "init", init_with_transport)
    monkeypatch.setattr(error_tracking, "_enabled", False)
    monkeypatch.setattr(error_tracking, "_recent_fingerprints", {})
    monkeypatch.setattr(error_tracking, "_client_events", ops_metrics.RollingCount(window=3600, bucket=60))
    monkeypatch.setenv("SENTRY_AGENT_HINTS", "0")
    error_tracking.init_error_tracking(
        {"SENTRY_DSN": "https://public@ingest.example/1", "APP_ENV": "test"}
    )
    try:
        yield transport.events
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(None)


def test_a_thrown_exception_reaches_error_tracking_with_its_request_id_and_no_pii(
    monkeypatch, sentry_events
):
    def broken():
        raise RuntimeError(f"lookup failed for {EMAIL} with {JWT}")

    monkeypatch.setitem(app.view_functions, "health_check", broken)
    response = app.test_client().get(
        f"/api/health?email={EMAIL}",
        headers={
            "Authorization": f"Bearer {JWT}",
            "X-Assessment-Token": TOKEN,
            "Cookie": "session=abc",
            "User-Agent": "pytest-agent",
        },
        environ_overrides={"REMOTE_ADDR": "203.0.113.9"},
    )
    sentry_sdk.flush(2)

    assert response.status_code == 500
    request_id = response.headers[REQUEST_ID_HEADER]
    event = next(event for event in sentry_events if event.get("exception"))
    assert event["tags"]["request_id"] == request_id
    assert event["exception"]["values"][-1]["type"] == "RuntimeError"
    assert event["request"]["url"].endswith("/api/health")
    assert event["request"]["headers"] == {"User-Agent": "pytest-agent"}
    flat = json.dumps(event)
    for leaked in (EMAIL, JWT, TOKEN, "203.0.113.9", "session=abc"):
        assert leaked not in flat


def test_browser_errors_reach_error_tracking_once(sentry_events):
    report = {
        "name": "TypeError",
        "message": "Cannot read properties of undefined (reading 'name')",
        "stack": "TypeError: x\n    at CandidateRow (https://h.example/assets/index-a1.js:12:34)",
        "path": f"/assessment#token={TOKEN}",
        "kind": "render",
    }
    client = app.test_client()
    for _ in range(3):
        assert client.post(
            "/api/client-errors", json=report, environ_overrides={"REMOTE_ADDR": "198.51.100.20"}
        ).status_code == 204
    sentry_sdk.flush(2)

    browser_events = [event for event in sentry_events if event.get("logger") == "frontend"]
    assert len(browser_events) == 1
    event = browser_events[0]
    assert event["platform"] == "javascript"
    assert event["tags"]["source"] == "frontend"
    assert event["request"] == {"url": "/assessment"}
    assert event["exception"]["values"][0]["stacktrace"]["frames"][-1]["function"] == "CandidateRow"
    assert TOKEN not in json.dumps(event)
