"""Authenticated proctor dashboard, assignment, and violation reporting routes."""

from __future__ import annotations

import contextlib
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps

import psycopg2
from flask import Blueprint, jsonify, request, send_file
from flask_jwt_extended import get_jwt_identity
from psycopg2.extras import RealDictCursor

import audit_trail
from assessment_db import (
    RULES_ACCEPTANCE_COLUMNS,
    RULES_ACCEPTANCE_JOIN,
    SECTION_COUNT_COLUMNS,
    SECTION_COUNT_FIELDS,
    SECTION_COUNT_JOINS,
    START_WINDOW_MINUTES,
    rules_acceptance,
    section_scores_for_display,
)
from assessment_settings import duration_seconds_sql
from datetime_utils import day_bounds
from db_config import get_connection, return_connection
from listing import ListQueryError, ListSpec, list_response, page_ids, parse_list_query
from permissions import require_permission
from session_integrity import (
    VerdictRefused,
    load_verdict,
    parse_verdict,
    record_verdict,
    violation_screenshot_file,
)
from public_errors import public_message


# Sessions whose job turned proctoring off need no proctor and are not offered.
PROCTORED = "COALESCE((sa.assessment_settings->>'proctoring')::BOOLEAN, TRUE)"
TIME_LIMIT = duration_seconds_sql("a.assessment_settings")

logger = logging.getLogger(__name__)
proctor_bp = Blueprint("proctor", __name__)


class RequestError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def get_db():
    """Return a transactional database connection (kept for compatibility)."""

    return get_connection()


@contextmanager
def _db_cursor(*, write=False):
    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        yield cursor
        if write:
            conn.commit()
    except Exception:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.rollback()
        raise
    finally:
        if cursor is not None:
            with contextlib.suppress(Exception):
                cursor.close()
        if conn is not None:
            return_connection(conn)


def get_current_user_id():
    """Return the numeric user ID stored as the JWT identity."""

    identity = get_jwt_identity()
    try:
        user_id = int(identity)
    except (TypeError, ValueError) as exc:
        raise RequestError("Invalid user identity", 401) from exc
    if user_id <= 0:
        raise RequestError("Invalid user identity", 401)
    return user_id


def database_endpoint(function):
    """Translate route failures without leaking SQL or infrastructure details."""

    @wraps(function)
    def decorated_function(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except RequestError as exc:
            return jsonify({"status": "error", "message": exc.message}), exc.status_code
        except ListQueryError as exc:
            return jsonify({"status": "error", "message": public_message(exc)}), 400
        except (psycopg2.Error, RuntimeError):
            logger.exception("Database unavailable in proctor endpoint %s", function.__name__)
            return jsonify({"status": "error", "message": "Proctoring data is temporarily unavailable"}), 503
        except Exception:
            logger.exception("Unexpected failure in proctor endpoint %s", function.__name__)
            return jsonify({"status": "error", "message": "Internal server error"}), 500

    return decorated_function


def _integer_query(name, default, minimum, maximum):
    raw_value = request.args.get(name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise RequestError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise RequestError(f"{name} must be between {minimum} and {maximum}")
    return value


def _rows(cursor):
    return [dict(row) for row in cursor.fetchall()]


def _private_screenshot_routes(rows):
    """Replace storage paths with assignment-checked API URLs."""
    for row in rows:
        if row.get("screenshot_url"):
            row["screenshot_url"] = (
                f"/api/proctor/violations/{row['id']}/screenshot"
            )
    return rows


# What search and sorting need of a session; `sa` and `a` are joined first.
_PEOPLE = " JOIN candidates c ON c.id = sa.candidate_id"
_SESSION_JOINS = (
    f" JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id{_PEOPLE}"
    " LEFT JOIN job_descriptions jd ON jd.id = COALESCE(a.job_id, sa.job_id)"
)
_SESSION_SEARCH = ("c.name", "c.email", "jd.title")
_MINE_OR_UNASSIGNED = "(sa.proctor_id = %s OR sa.proctor_id IS NULL)"

ACTIVE_SESSIONS = ListSpec(
    key="a.id",
    source=f"assessments a{_SESSION_JOINS}",
    search=_SESSION_SEARCH,
    sorts={"started_at": "a.started_at", "name": "LOWER(c.name)"},
    default_sort="started_at",
    default_order="asc",
)
SCHEDULED_SESSIONS = ListSpec(
    key="sa.id",
    source=(
        f"scheduled_assessments sa{_PEOPLE} LEFT JOIN job_descriptions jd ON jd.id = sa.job_id"
    ),
    search=_SESSION_SEARCH,
    sorts={"scheduled_time": "sa.scheduled_time", "name": "LOWER(c.name)"},
    default_sort="scheduled_time",
    default_order="asc",
)
COMPLETED_SESSIONS = ListSpec(
    key="a.id",
    source=ACTIVE_SESSIONS.source,
    search=_SESSION_SEARCH,
    sorts={"completed_at": "a.completed_at", "name": "LOWER(c.name)"},
    default_sort="completed_at",
)
FLAGGED_VIOLATIONS = ListSpec(
    key="pv.id",
    source=(
        f"proctoring_violations pv JOIN assessments a ON a.id = pv.assessment_id{_SESSION_JOINS}"
    ),
    search=_SESSION_SEARCH,
    sorts={
        "severity": (
            "CASE pv.severity WHEN 'critical' THEN 4 WHEN 'high' THEN 3 "
            "WHEN 'medium' THEN 2 ELSE 1 END"
        ),
        "timestamp": "pv.timestamp",
    },
    default_sort="severity",
)


def _list_page(spec, sql, scope, scope_params):
    """(rows, total, query) of one page; ``sql`` selects the columns of its rows."""
    query = parse_list_query(request.args, spec)
    with _db_cursor() as cursor:
        ids, total = page_ids(cursor, spec, query, scope=scope, scope_params=scope_params)
        cursor.execute(
            f"{sql} WHERE {spec.key} = ANY(%s::int[]) ORDER BY array_position(%s::int[], {spec.key})",
            (ids, ids),
        )
        return _rows(cursor), total, query


COMPLETED_ASSESSMENTS_SQL = f"""
    SELECT
        a.id,
        c.name AS candidate_name,
        c.email AS candidate_email,
        jd.title AS job_title,
        a.technical_score,
        a.psychometric_score,
        a.overall_score,
        {SECTION_COUNT_COLUMNS},
        COALESCE(violations.violation_count, 0) AS violation_count,
        COALESCE(violations.violation_count, 0) AS proctoring_violations,
        verdicts.verdict,
        a.final_decision IS NOT NULL AS decision_recorded,
        sa.proctor_id,
        a.completed_at
    FROM assessments a
    JOIN candidates c ON a.candidate_id = c.id
    LEFT JOIN scheduled_assessments sa ON a.scheduled_assessment_id = sa.id
    LEFT JOIN job_descriptions jd ON jd.id = COALESCE(a.job_id, sa.job_id)
    LEFT JOIN proctoring_verdicts verdicts ON verdicts.assessment_id = a.id
    {SECTION_COUNT_JOINS}
    LEFT JOIN LATERAL (
        SELECT COUNT(*) AS violation_count
        FROM proctoring_violations pv
        WHERE pv.assessment_id = a.id
    ) violations ON TRUE
"""


def _with_section_scores(row):
    """Replace a row's raw section counts with the official section scores."""
    counts = {name: row.pop(name) for name in SECTION_COUNT_FIELDS}
    row["is_technical_role"] = bool(counts["is_technical_role"])
    row.update(section_scores_for_display(counts))
    return row


@proctor_bp.route("/dashboard-stats", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_dashboard_stats():
    """Return a consistent dashboard snapshot from canonical sources."""

    user_id = get_current_user_id()
    today = day_bounds(request.args.get("time_zone"))
    with _db_cursor() as cursor:
        cursor.execute(f"""
            SELECT
                (SELECT COUNT(*)
                 FROM assessments a
                 JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
                 WHERE a.status = 'in_progress'
                   AND {PROCTORED}
                   AND (sa.proctor_id = %s OR sa.proctor_id IS NULL)) AS active_assessments,
                (SELECT COUNT(*)
                 FROM scheduled_assessments sa
                 WHERE sa.scheduled_time >= %s
                   AND sa.scheduled_time < %s
                   AND sa.status = 'scheduled'
                   AND {PROCTORED}
                   -- A no-show whose start window has passed is no longer upcoming.
                   AND sa.scheduled_time >= NOW() - make_interval(mins => %s)
                   AND (sa.proctor_id = %s OR sa.proctor_id IS NULL)) AS scheduled_today,
                (SELECT COUNT(*)
                 FROM assessments a
                 JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
                 WHERE a.completed_at >= %s
                   AND a.completed_at < %s
                   AND a.status = 'completed'
                   AND sa.proctor_id = %s) AS completed_today,
                (SELECT COUNT(*)
                 FROM proctoring_violations pv
                 JOIN assessments a ON a.id = pv.assessment_id
                 JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
                 WHERE pv.timestamp >= %s
                   AND pv.timestamp < %s
                   AND sa.proctor_id = %s) AS violations_today
        """, (
            user_id,
            *today, START_WINDOW_MINUTES, user_id,
            *today, user_id,
            *today, user_id,
        ))
        return jsonify(dict(cursor.fetchone()))


@proctor_bp.route("/active-assessments", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_active_assessments():
    rows, total, query = _list_page(ACTIVE_SESSIONS, f"""
            SELECT
                a.id AS assessment_id,
                sa.id AS scheduled_assessment_id,
                c.name AS candidate_name,
                c.email AS candidate_email,
                jd.title AS job_title,
                a.started_at,
                COALESCE(v.violation_count, 0) AS violation_count,
                COALESCE(v.violation_count, 0) AS proctoring_violations,
                sa.proctor_id,
                CASE
                    WHEN EXTRACT(EPOCH FROM (NOW() - a.started_at)) > {TIME_LIMIT} THEN 'overdue'
                    WHEN EXTRACT(EPOCH FROM (NOW() - a.started_at)) > {TIME_LIMIT} * 0.75 THEN 'near_end'
                    ELSE 'in_progress'
                END AS time_status
            FROM assessments a
            JOIN scheduled_assessments sa ON a.scheduled_assessment_id = sa.id
            JOIN candidates c ON a.candidate_id = c.id
            LEFT JOIN job_descriptions jd ON jd.id = COALESCE(a.job_id, sa.job_id)
            LEFT JOIN LATERAL (
                SELECT COUNT(*) AS violation_count
                FROM proctoring_violations pv
                WHERE pv.assessment_id = a.id
            ) v ON TRUE
        """, ("a.status = 'in_progress'", PROCTORED, _MINE_OR_UNASSIGNED), (get_current_user_id(),))
    return jsonify(list_response(rows, total, query))


@proctor_bp.route("/scheduled-assessments", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_scheduled_assessments():
    days_ahead = _integer_query("days", 7, 1, 90)
    rows, total, query = _list_page(SCHEDULED_SESSIONS, """
            SELECT
                sa.id,
                c.name AS candidate_name,
                c.email AS candidate_email,
                jd.title AS job_title,
                sa.scheduled_time,
                ROUND(EXTRACT(EPOCH FROM (sa.scheduled_time - NOW())) / 60) AS minutes_until_start,
                sa.status,
                sa.proctor_id
            FROM scheduled_assessments sa
            JOIN candidates c ON sa.candidate_id = c.id
            LEFT JOIN job_descriptions jd ON sa.job_id = jd.id
        """, (
            "sa.status = 'scheduled'", PROCTORED, _MINE_OR_UNASSIGNED,
            "sa.scheduled_time > NOW()",
            "sa.scheduled_time <= NOW() + make_interval(days => %s)",
        ), (get_current_user_id(), days_ahead))
    return jsonify(list_response(rows, total, query))


@proctor_bp.route("/completed-assessments", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_completed_assessments():
    days = _integer_query("days", 7, 1, 365)
    rows, total, query = _list_page(
        COMPLETED_SESSIONS, COMPLETED_ASSESSMENTS_SQL,
        ("sa.proctor_id = %s", "a.status = 'completed'",
         "a.completed_at >= NOW() - make_interval(days => %s)"),
        (get_current_user_id(), days),
    )
    return jsonify(list_response([_with_section_scores(row) for row in rows], total, query))


@proctor_bp.route("/assessments/<int:assessment_id>/violations", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_assessment_violations(assessment_id):
    user_id = get_current_user_id()
    with _db_cursor() as cursor:
        cursor.execute(f"""
            SELECT a.status, a.final_decision IS NOT NULL AS decision_recorded,
                   {RULES_ACCEPTANCE_COLUMNS}
            FROM assessments a
            JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
            {RULES_ACCEPTANCE_JOIN}
            WHERE a.id = %s AND sa.proctor_id = %s
        """, (assessment_id, user_id))
        assessment = cursor.fetchone()
        if assessment is None:
            raise RequestError("Assessment not found or not assigned to this proctor", 404)
        cursor.execute("""
            SELECT id, assessment_id, violation_type, description, severity,
                   screenshot_path AS screenshot_url, timestamp
            FROM proctoring_violations
            WHERE assessment_id = %s
            ORDER BY timestamp DESC, id DESC
        """, (assessment_id,))
        violations = _private_screenshot_routes(_rows(cursor))
    return jsonify({
        "status": "success",
        "data": violations,
        "rules_acceptance": rules_acceptance(
            assessment["rules_accepted_at"], assessment["rules_version"]
        ),
        "assessment_status": assessment["status"],
        "decision_recorded": assessment["decision_recorded"],
        "verdict": load_verdict(assessment_id),
    })


@proctor_bp.route("/assessments/<int:assessment_id>/verdict", methods=["PUT"])
@require_permission('proctoring:record')
@database_endpoint
def put_assessment_verdict(assessment_id):
    """Record the session verdict that the hiring reviewer sees (#66).

    Body: ``verdict`` (clear, review_needed or integrity_concern) and
    ``notes``, required unless the session was clear. Only the assigned
    proctor may record it, once the session has ended and until the hiring
    decision is recorded. Every change is written to the audit log.
    """
    try:
        verdict, notes = parse_verdict(request.get_json(silent=True))
        current, changed = record_verdict(
            assessment_id,
            get_current_user_id(),
            verdict,
            notes,
            ip_address=request.remote_addr,
        )
    except VerdictRefused as exc:
        raise RequestError(exc.message, exc.status_code) from exc
    if changed:
        logger.info("Proctor verdict for assessment %s: %s", assessment_id, verdict)
    return jsonify({"status": "success", "data": current, "changed": changed})


@proctor_bp.route("/violations/<int:violation_id>/screenshot", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_violation_screenshot(violation_id):
    user_id = get_current_user_id()
    with _db_cursor() as cursor:
        cursor.execute(
            """
            SELECT pv.screenshot_path
            FROM proctoring_violations pv
            JOIN assessments a ON a.id = pv.assessment_id
            JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
            WHERE pv.id = %s AND sa.proctor_id = %s
            """,
            (violation_id, user_id),
        )
        row = cursor.fetchone()

    file_path = violation_screenshot_file(row["screenshot_path"]) if row else None
    if file_path is None:
        raise RequestError("Screenshot not found", 404)
    return send_file(file_path, conditional=True, max_age=0)


@proctor_bp.route("/violations/flagged", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_flagged_violations():
    rows, total, query = _list_page(FLAGGED_VIOLATIONS, """
            SELECT
                pv.id,
                pv.assessment_id,
                c.name AS candidate_name,
                c.email AS candidate_email,
                jd.title AS job_title,
                pv.violation_type,
                pv.severity,
                pv.description,
                pv.screenshot_path AS screenshot_url,
                pv.timestamp,
                (SELECT COUNT(*) FROM proctoring_violations peer
                 WHERE peer.assessment_id = pv.assessment_id) AS total_violations_in_assessment
            FROM proctoring_violations pv
            JOIN assessments a ON pv.assessment_id = a.id
            JOIN candidates c ON a.candidate_id = c.id
            LEFT JOIN scheduled_assessments sa ON a.scheduled_assessment_id = sa.id
            LEFT JOIN job_descriptions jd ON jd.id = COALESCE(a.job_id, sa.job_id)
        """, (
            "sa.proctor_id = %s",
            """(
                pv.severity IN ('high', 'critical')
                OR (SELECT COUNT(*) FROM proctoring_violations peer
                    WHERE peer.assessment_id = pv.assessment_id) > 3
            )""",
        ), (get_current_user_id(),))
    return jsonify(list_response(_private_screenshot_routes(rows), total, query))


@proctor_bp.route("/anomaly-detection", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def detect_anomalies():
    user_id = get_current_user_id()
    with _db_cursor() as cursor:
        cursor.execute("""
            SELECT
                a.id,
                c.name AS candidate_name,
                c.email AS candidate_email,
                jd.title AS job_title,
                COUNT(pv.id) AS violation_count,
                STRING_AGG(DISTINCT pv.violation_type, ',') AS violation_types,
                a.overall_score,
                CASE
                    WHEN COUNT(pv.id) > 5 THEN 'critical'
                    WHEN COUNT(pv.id) > 3 THEN 'high'
                    WHEN COUNT(pv.id) > 1 THEN 'medium'
                    ELSE 'low'
                END AS suspicion_level
            FROM assessments a
            JOIN candidates c ON a.candidate_id = c.id
            JOIN scheduled_assessments sa ON a.scheduled_assessment_id = sa.id
            LEFT JOIN job_descriptions jd ON jd.id = COALESCE(a.job_id, sa.job_id)
            LEFT JOIN proctoring_violations pv ON a.id = pv.assessment_id
            WHERE a.status = 'completed'
              AND a.completed_at >= NOW() - INTERVAL '7 days'
              AND sa.proctor_id = %s
            GROUP BY a.id, c.name, c.email, jd.title, a.overall_score
            HAVING COUNT(pv.id) > 1
            ORDER BY COUNT(pv.id) DESC
        """, (user_id,))
        suspicious = _rows(cursor)
    return jsonify({
        "suspicious_assessments": suspicious,
        "detection_timestamp": datetime.now(timezone.utc).isoformat(),
    })


@proctor_bp.route("/quality-metrics", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_quality_metrics():
    user_id = get_current_user_id()
    requested_id = _integer_query("proctor_id", user_id, 1, 2_147_483_647)
    if requested_id != user_id:
        raise RequestError("Proctors may only view their own quality metrics", 403)

    with _db_cursor() as cursor:
        cursor.execute("""
            WITH scoped AS (
                SELECT a.id, a.status
                FROM scheduled_assessments sa
                JOIN assessments a ON sa.id = a.scheduled_assessment_id
                WHERE sa.proctor_id = %s
            ), violation_counts AS (
                SELECT pv.assessment_id,
                       COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE pv.severity = 'critical') AS critical
                FROM proctoring_violations pv
                JOIN scoped s ON s.id = pv.assessment_id
                GROUP BY pv.assessment_id
            )
            SELECT
                COUNT(s.id) AS total_proctored,
                COUNT(*) FILTER (WHERE s.status = 'completed') AS completed,
                COUNT(*) FILTER (WHERE COALESCE(v.total, 0) > 0) AS flagged_assessments,
                COALESCE(AVG(COALESCE(v.total, 0)), 0) AS avg_violations_per_assessment,
                COALESCE(SUM(v.total), 0) AS total_violations,
                COALESCE(SUM(v.critical), 0) AS critical_violations
            FROM scoped s
            LEFT JOIN violation_counts v ON v.assessment_id = s.id
        """, (user_id,))
        return jsonify(dict(cursor.fetchone()))


@proctor_bp.route("/job-performance", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_job_performance_metrics():
    user_id = get_current_user_id()
    with _db_cursor() as cursor:
        cursor.execute("""
            WITH recent AS (
                SELECT a.id, COALESCE(a.job_id, sa.job_id) AS job_id, a.overall_score
                FROM assessments a
                JOIN scheduled_assessments sa ON a.scheduled_assessment_id = sa.id
                WHERE a.completed_at >= NOW() - INTERVAL '30 days'
                  AND sa.proctor_id = %s
            ), violation_counts AS (
                SELECT assessment_id, COUNT(*) AS total
                FROM proctoring_violations
                GROUP BY assessment_id
            )
            SELECT
                jd.id,
                jd.title AS job_title,
                COUNT(r.id) AS total_assessments,
                AVG(r.overall_score) AS avg_score,
                COALESCE(AVG(COALESCE(v.total, 0)), 0) AS avg_violations,
                COUNT(*) FILTER (WHERE COALESCE(v.total, 0) > 3) AS highly_flagged,
                jd.role_complexity_level AS complexity
            FROM job_descriptions jd
            JOIN recent r ON jd.id = r.job_id
            LEFT JOIN violation_counts v ON v.assessment_id = r.id
            GROUP BY jd.id, jd.title, jd.role_complexity_level
            ORDER BY avg_violations DESC
        """, (user_id,))
        return jsonify(_rows(cursor))


@proctor_bp.route("/assign-assessment", methods=["POST"])
@require_permission('proctoring:record')
@database_endpoint
def assign_assessment():
    user_id = get_current_user_id()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise RequestError("A JSON object is required")
    scheduled_assessment_id = data.get("scheduled_assessment_id")
    if isinstance(scheduled_assessment_id, bool):
        raise RequestError("scheduled_assessment_id must be a positive integer")
    try:
        scheduled_assessment_id = int(scheduled_assessment_id)
    except (TypeError, ValueError) as exc:
        raise RequestError(
            "scheduled_assessment_id must be a positive integer"
        ) from exc
    if scheduled_assessment_id <= 0:
        raise RequestError("scheduled_assessment_id must be a positive integer")

    with _db_cursor(write=True) as cursor:
        cursor.execute("""
            SELECT id, status, proctor_id
            FROM scheduled_assessments
            WHERE id = %s
            FOR UPDATE
        """, (scheduled_assessment_id,))
        scheduled = cursor.fetchone()
        if scheduled is None:
            raise RequestError("Scheduled assessment not found", 404)
        if scheduled["status"] not in {"scheduled", "in_progress"}:
            raise RequestError("Only scheduled or active assessments can be assigned", 409)
        if scheduled["proctor_id"] not in {None, user_id}:
            raise RequestError("Assessment is already assigned to another proctor", 409)

        cursor.execute("""
            UPDATE scheduled_assessments
            SET proctor_id = %s, updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
            RETURNING id, proctor_id
        """, (user_id, scheduled_assessment_id))
        assigned = dict(cursor.fetchone())
        # Claiming an assessment that is already yours changes nothing.
        if scheduled["proctor_id"] != user_id:
            audit_trail.record(
                cursor, "claim_assessment",
                entity_type="scheduled_assessment", entity_id=scheduled_assessment_id,
                actor_id=user_id,
                changes=audit_trail.changes(
                    {"proctor_id": scheduled["proctor_id"]}, {"proctor_id": user_id}
                ),
            )
    return jsonify({"status": "success", "message": "Assessment assigned", "data": assigned})


@proctor_bp.route("/violation-statistics", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_violation_statistics():
    period_days = _integer_query("days", 30, 1, 365)
    user_id = get_current_user_id()
    with _db_cursor() as cursor:
        cursor.execute("""
            WITH scoped AS (
                SELECT pv.assessment_id, pv.violation_type, pv.severity
                FROM proctoring_violations pv
                JOIN assessments a ON a.id = pv.assessment_id
                JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
                WHERE sa.proctor_id = %s
                  AND pv.timestamp >= NOW() - (%s || ' days')::INTERVAL
            )
            SELECT
                violation_type,
                severity,
                COUNT(*) AS count,
                COUNT(DISTINCT assessment_id) AS affected_assessments,
                ROUND(COUNT(*) * 100.0 / NULLIF(
                    (SELECT COUNT(*) FROM scoped), 0
                ), 2) AS percentage
            FROM scoped
            GROUP BY violation_type, severity
            ORDER BY count DESC
        """, (user_id, period_days))
        statistics = _rows(cursor)
    return jsonify({"period_days": period_days, "statistics": statistics})


@proctor_bp.route("/shift-summary", methods=["GET"])
@require_permission('proctoring:view')
@database_endpoint
def get_shift_summary():
    user_id = get_current_user_id()
    today = day_bounds(request.args.get("time_zone"))
    with _db_cursor() as cursor:
        cursor.execute("""
            WITH todays_assessments AS (
                SELECT a.id, a.status, a.overall_score
                FROM scheduled_assessments sa
                LEFT JOIN assessments a ON sa.id = a.scheduled_assessment_id
                WHERE sa.proctor_id = %s
                  AND sa.scheduled_time >= %s
                  AND sa.scheduled_time < %s
            ), violation_counts AS (
                SELECT pv.assessment_id, COUNT(*) AS total
                FROM proctoring_violations pv
                JOIN todays_assessments ta ON ta.id = pv.assessment_id
                GROUP BY pv.assessment_id
            )
            SELECT
                COUNT(ta.id) AS total_assessments,
                COUNT(*) FILTER (WHERE ta.status = 'completed') AS completed,
                COUNT(*) FILTER (WHERE ta.status = 'in_progress') AS in_progress,
                COUNT(*) FILTER (WHERE COALESCE(v.total, 0) > 0) AS flagged,
                COALESCE(SUM(v.total), 0) AS total_violations,
                AVG(ta.overall_score) AS avg_candidate_score
            FROM todays_assessments ta
            LEFT JOIN violation_counts v ON v.assessment_id = ta.id
        """, (user_id, *today))
        return jsonify(dict(cursor.fetchone()))
