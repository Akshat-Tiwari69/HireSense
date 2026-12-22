"""Optional error tracking with Sentry, or GlitchTip (which speaks Sentry's API).

Off unless SENTRY_DSN is set. Events carry the request id (X-Request-ID), the
route and a stack trace, never personal data: no request bodies, cookies,
query strings, users, IP addresses or local variables, and email addresses,
phone numbers, JWTs and assessment tokens are removed from every message.
Browser errors reach the same project through POST /api/client-errors, so the
frontend needs no DSN and the site's Content-Security-Policy stays as it is.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from pathlib import Path

from log_setup import current_request_id
from ops_metrics import RollingCount
from request_logger import redact_sensitive_path

logger = logging.getLogger(__name__)

_RELEASE_FILE = Path(__file__).resolve().parent.parent / ".release"
_KEPT_HEADERS = frozenset({"content-type", "content-length", "user-agent", "accept"})
_DROPPED_BREADCRUMBS = frozenset({"request_logger", "subprocess"})
# Browser reports forwarded to Sentry per hour, at most, whatever arrives.
CLIENT_EVENTS_PER_HOUR = 100
_REPEAT_SECONDS = 3600

# These run on text a visitor can choose, so one long run must not take quadratic
# time. An address has at most 64 characters before the @ and 63 between dots.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/-]{8,}=*")
_CREDENTIAL = re.compile(
    r"(?i)\b(token|password|passwd|secret|api[_-]?key|access[_-]?key)(\s*[=:]\s*)[^\s,;'\"&]{4,}"
)
# Random tokens (assessment links, API keys): long runs mixing letters and digits.
_LONG_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}"
)
_PHONE = re.compile(r"\+\d[\d\s().-]{7,}\d|(?<!\d)\d{10,13}(?!\d)")
_URL = re.compile(r"https?://[^\s'\"]+")
_URL_QUERY = re.compile(r"[?#].*")

_client_events = RollingCount(window=_REPEAT_SECONDS, bucket=60)
_recent_fingerprints: dict[str, float] = {}
_enabled = False


def scrub_text(value: str) -> str:
    """Remove personal data and credentials from free text."""
    if not isinstance(value, str) or not value:
        return value
    value = redact_sensitive_path(value)
    value = _URL.sub(lambda url: _URL_QUERY.sub("", url.group()), value)
    value = _JWT.sub("[jwt]", value)
    value = _EMAIL.sub("[email]", value)
    value = _BEARER.sub(r"\1[redacted]", value)
    value = _CREDENTIAL.sub(r"\1\2[redacted]", value)
    value = _LONG_TOKEN.sub("[token]", value)
    return _PHONE.sub("[phone]", value)


def _scrub_url(url):
    if not isinstance(url, str):
        return None
    return redact_sensitive_path(url.split("#", 1)[0].split("?", 1)[0])


def _scrub_values(value, depth=0):
    if isinstance(value, str):
        return scrub_text(value)
    if depth > 6:
        return None
    if isinstance(value, dict):
        return {key: _scrub_values(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_values(item, depth + 1) for item in value]
    return value


def _scrub_frames(container):
    for frame in ((container or {}).get("stacktrace") or {}).get("frames") or []:
        if isinstance(frame, dict):
            frame.pop("vars", None)


def scrub_breadcrumb(crumb, _hint=None):
    """Drop request log lines (they hold IP addresses); clean the rest."""
    if not isinstance(crumb, dict) or crumb.get("category") in _DROPPED_BREADCRUMBS:
        return None
    if isinstance(crumb.get("message"), str):
        crumb["message"] = scrub_text(crumb["message"])
    data = crumb.get("data")
    if isinstance(data, dict):
        data.pop("http.query", None)
        data.pop("http.fragment", None)
        if "url" in data:
            data["url"] = _scrub_url(data["url"])
        crumb["data"] = _scrub_values(data)
    return crumb


def scrub_event(event, _hint=None):
    """Keep what finds the bug (route, stack, request id); drop who it happened to."""
    tags = event.get("tags")
    if not isinstance(tags, dict):
        tags = {}
        event["tags"] = tags
    frontend = tags.get("source") == "frontend"

    request_info = event.get("request")
    if frontend:
        # The browser's page, not the POST that carried its report.
        page = (event.get("extra") or {}).get("page_url")
        event["request"] = {"url": _scrub_url(page)} if page else {}
    elif isinstance(request_info, dict):
        cleaned = {}
        if request_info.get("method"):
            cleaned["method"] = request_info["method"]
        if request_info.get("url"):
            cleaned["url"] = _scrub_url(request_info["url"])
        headers = request_info.get("headers")
        if isinstance(headers, dict):
            cleaned["headers"] = {
                name: value
                for name, value in headers.items()
                if isinstance(name, str) and name.lower() in _KEPT_HEADERS
            }
        event["request"] = cleaned
    event.pop("user", None)

    request_id = current_request_id()
    if request_id and not frontend:
        tags.setdefault("request_id", request_id)

    for exception in (event.get("exception") or {}).get("values") or []:
        if isinstance(exception, dict):
            if isinstance(exception.get("value"), str):
                exception["value"] = scrub_text(exception["value"])
            _scrub_frames(exception)
    for thread in (event.get("threads") or {}).get("values") or []:
        if isinstance(thread, dict):
            _scrub_frames(thread)
    if isinstance(event.get("message"), str):
        event["message"] = scrub_text(event["message"])
    if isinstance(event.get("logentry"), dict):
        event["logentry"] = _scrub_values(event["logentry"])
    if "extra" in event:
        event["extra"] = _scrub_values(event["extra"])

    breadcrumbs = event.get("breadcrumbs")
    if isinstance(breadcrumbs, dict) and isinstance(breadcrumbs.get("values"), list):
        breadcrumbs["values"] = [
            crumb for crumb in (scrub_breadcrumb(item) for item in breadcrumbs["values"]) if crumb
        ]
    return event


def release_name(environ=os.environ) -> str | None:
    """SENTRY_RELEASE, else the commit deploy-hiresense wrote to .release."""
    configured = str(environ.get("SENTRY_RELEASE", "")).strip()
    if configured:
        return configured
    try:
        return _RELEASE_FILE.read_text(encoding="utf-8").strip()[:64] or None
    except OSError:
        return None


# Everything Sentry could collect about a request or person is switched off.
DATA_COLLECTION = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {
        "request": {"mode": "allowlist", "terms": sorted(_KEPT_HEADERS)},
    },
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "stack_frame_variables": False,
}


def init_error_tracking(environ=os.environ) -> bool:
    """Start Sentry when SENTRY_DSN is set; return whether it started."""
    global _enabled
    dsn = str(environ.get("SENTRY_DSN", "")).strip()
    if not dsn:
        return False
    import sentry_sdk  # noqa: PLC0415 - only loaded when configured
    from sentry_sdk.integrations.flask import FlaskIntegration  # noqa: PLC0415
    from sentry_sdk.integrations.logging import LoggingIntegration  # noqa: PLC0415

    environment = (
        str(environ.get("SENTRY_ENVIRONMENT", "")).strip()
        or str(environ.get("APP_ENV", "production")).strip().lower()
        or "production"
    )
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release_name(environ),
        data_collection=DATA_COLLECTION,
        integrations=[
            FlaskIntegration(),
            # Errors logged with logger.error/exception become events; INFO and
            # up become breadcrumbs; nothing is sent as a Sentry log.
            LoggingIntegration(level=None, event_level=logging.ERROR, breadcrumb_level=logging.INFO),
        ],
        # No AI, database or HTTP client instrumentation beyond the defaults:
        # those can carry prompts, resumes or query values.
        auto_enabling_integrations=False,
        auto_session_tracking=False,
        trace_propagation_targets=[],
        before_send=scrub_event,
        before_breadcrumb=scrub_breadcrumb,
        max_breadcrumbs=30,
        send_client_reports=False,
    )
    _enabled = True
    logger.info("Error tracking is on (environment %s)", environment)
    return True


def error_tracking_enabled() -> bool:
    return _enabled


_JS_FRAME = re.compile(
    r"^\s*(?:at\s+)?(?:(?P<function>[^\s(@]*)\s*[@(]\s*)?"
    r"(?P<file>(?:https?|blob|webpack)://[^\s)]+?|/[^\s)]+?):(?P<line>\d+):(?P<column>\d+)\)?\s*$"
)


def parse_js_stack(stack: str) -> list[dict]:
    """Chrome and Firefox stack lines as Sentry frames, oldest call first."""
    frames = []
    for line in (stack or "").splitlines()[:50]:
        match = _JS_FRAME.match(line)
        if not match:
            continue
        frames.append({
            "function": match.group("function") or "?",
            "abs_path": _scrub_url(match.group("file")),
            "lineno": int(match.group("line")),
            "colno": int(match.group("column")),
            "in_app": "/assets/" in match.group("file") or "/src/" in match.group("file"),
        })
    frames.reverse()
    return frames


def _first_time(fingerprint: str, now: float) -> bool:
    for key, seen_at in list(_recent_fingerprints.items()):
        if now - seen_at > _REPEAT_SECONDS:
            del _recent_fingerprints[key]
    if fingerprint in _recent_fingerprints or len(_recent_fingerprints) >= 500:
        return False
    _recent_fingerprints[fingerprint] = now
    return True


def capture_client_error(report: dict, request_id: str | None) -> bool:
    """Forward one browser error report; return whether it went to Sentry.

    A repeat of the same error within an hour, or anything past
    CLIENT_EVENTS_PER_HOUR, stays in the server log only.
    """
    if not _enabled:
        return False
    frames = parse_js_stack(report.get("stack", ""))
    top = frames[-1] if frames else {}
    fingerprint = hashlib.sha256(
        "|".join(
            str(part) for part in (
                report.get("name"), report.get("message"), top.get("abs_path"), top.get("lineno"),
            )
        ).encode("utf-8")
    ).hexdigest()
    if _client_events.total() >= CLIENT_EVENTS_PER_HOUR or not _first_time(fingerprint, time.monotonic()):
        return False
    _client_events.add()

    import sentry_sdk  # noqa: PLC0415

    exception = {"type": report.get("name") or "Error", "value": report.get("message") or ""}
    if frames:
        exception["stacktrace"] = {"frames": frames}
    sentry_sdk.capture_event({
        "level": "error",
        "platform": "javascript",
        "logger": "frontend",
        "exception": {"values": [exception]},
        "tags": {
            "source": "frontend",
            "kind": report.get("kind") or "error",
            "report_request_id": request_id or "",
        },
        "extra": {
            "page_url": report.get("path") or "",
            "component_stack": report.get("component_stack") or "",
            "user_agent": report.get("user_agent") or "",
        },
    })
    return True
