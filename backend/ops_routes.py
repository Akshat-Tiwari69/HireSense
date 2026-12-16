"""Operations endpoints: the on-host monitor's facts and browser error reports."""

from __future__ import annotations

import ipaddress
import logging

from flask import Blueprint, jsonify, request

import background_tasks
from db_config import get_connection, return_connection
from error_tracking import capture_client_error, release_name, scrub_text
from log_setup import current_request_id
from ops_metrics import email_facts, process_facts, request_counts, task_facts

logger = logging.getLogger(__name__)

ops_bp = Blueprint("ops", __name__)

CLIENT_REPORT_MAX_BYTES = 16 * 1024
_CLIENT_FIELDS = {
    "kind": 20,
    "name": 100,
    "message": 1_000,
    "stack": 8_000,
    "component_stack": 4_000,
    "path": 300,
}
_CLIENT_KINDS = frozenset({"error", "unhandledrejection", "render"})


def _from_this_host() -> bool:
    """A direct loopback call, not one forwarded by Caddy (which always adds X-Forwarded-For)."""
    environ = request.environ
    if any(key.startswith("HTTP_X_FORWARDED_") for key in environ) or "HTTP_FORWARDED" in environ:
        return False
    try:
        return ipaddress.ip_address(environ.get("REMOTE_ADDR", "")).is_loopback
    except ValueError:
        return False


@ops_bp.route("/health/metrics", methods=["GET"])
def health_metrics():
    """Counts for deploy/monitor/hiresense_monitor.py, which runs on the same host.

    Answers only direct loopback requests; through the public site it is a 404.
    """
    if not _from_this_host():
        return jsonify({"status": "error", "message": "Not Found"}), 404

    facts = {
        **process_facts(),
        "release": release_name(),
        "requests": request_counts(),
        "database": "ok",
    }
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        facts["email"] = email_facts(cursor)
        facts["tasks"] = task_facts(cursor, background_tasks.runner_started())
        conn.rollback()
    except Exception:
        logger.warning("Monitor facts unavailable: database query failed", exc_info=True)
        facts["database"] = "unavailable"
    finally:
        if conn is not None:
            return_connection(conn)
    response = jsonify(facts)
    response.headers["Cache-Control"] = "no-store"
    return response


def _clean_report(payload: dict) -> dict:
    report = {}
    for field, limit in _CLIENT_FIELDS.items():
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            report[field] = scrub_text(value.strip()[:limit])
    if report.get("kind") not in _CLIENT_KINDS:
        report["kind"] = "error"
    # Only the path: the hash can hold an assessment token, the query an email.
    report["path"] = report.get("path", "").split("?", 1)[0].split("#", 1)[0] or "/"
    report["user_agent"] = str(request.headers.get("User-Agent", ""))[:300]
    return report


@ops_bp.route("/client-errors", methods=["POST"])
def report_client_error():
    """Record an error the browser hit; forward it to error tracking when on."""
    if request.content_length is None:
        return jsonify({"status": "error", "message": "Length Required"}), 411
    if request.content_length > CLIENT_REPORT_MAX_BYTES:
        return jsonify({"status": "error", "message": "Report too large"}), 413
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("message"), str):
        return jsonify({"status": "error", "message": "Invalid report"}), 400

    report = _clean_report(payload)
    first_frame = next(
        (line.strip() for line in report.get("stack", "").splitlines()[1:] if line.strip()),
        "",
    )
    logger.warning(
        "Browser error on %s: %s: %s",
        report["path"],
        report.get("name", "Error"),
        report.get("message", "")[:200],
        extra={"client_error": {**report, "top_frame": first_frame[:300]}},
    )
    try:
        capture_client_error(report, current_request_id())
    except Exception:
        logger.warning("Could not forward a browser error to error tracking", exc_info=True)
    return "", 204
