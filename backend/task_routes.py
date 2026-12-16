"""Background task status for the people waiting on them, and the admin task list.

GET  /api/tasks/<id>                  the task's state and result (its creator or an admin)
GET  /api/admin/tasks                 recent tasks, newest first, with counts (admins)
POST /api/admin/tasks/<id>/retry      queue a failed or cancelled task again (admins)
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt, get_jwt_identity, jwt_required

from admin_middleware import _ADMIN_ROLES, require_admin_role
from background_tasks import STATUSES, TASK_KINDS, can_retry, retry_task
from db_config import db_connection

logger = logging.getLogger(__name__)

tasks_bp = Blueprint("tasks", __name__)
admin_tasks_bp = Blueprint("admin_tasks", __name__)

MAX_LIST_LIMIT = 100

_TASK_COLUMNS = """
    task.id, task.kind, task.status, task.attempts, task.max_attempts,
    task.last_error, task.result, task.created_at, task.started_at,
    task.finished_at, task.run_after, task.parent_id, task.subject_type,
    task.subject_id, task.created_by, creator.name,
    COALESCE(
        applicant.name, scheduled_applicant.name,
        task.payload->>'filename', task.payload->>'upload_name',
        task.payload->>'original_filename', LEFT(task.payload->>'title', 80)
    )
"""

_TASK_JOINS = """
    LEFT JOIN users creator ON creator.id = task.created_by
    LEFT JOIN candidates applicant
      ON task.subject_type = 'candidate' AND applicant.id = task.subject_id
    LEFT JOIN scheduled_assessments schedule
      ON task.subject_type = 'scheduled_assessment' AND schedule.id = task.subject_id
    LEFT JOIN candidates scheduled_applicant ON scheduled_applicant.id = schedule.candidate_id
"""


def _task_view(row, *, with_result=True):
    view = {
        "id": row[0],
        "kind": row[1],
        "state": row[2],
        "attempts": row[3],
        "max_attempts": row[4],
        "message": row[5],
        "created_at": row[7],
        "started_at": row[8],
        "finished_at": row[9],
        "retry_at": row[10] if row[2] == "queued" and row[3] > 0 else None,
        "parent_id": row[11],
        "subject": {"type": row[12], "id": row[13]} if row[12] else None,
        "created_by": {"id": row[14], "name": row[15]} if row[14] else None,
        "label": row[16],
        "can_retry": can_retry(row[1], row[2], row[6]),
    }
    if with_result:
        view["result"] = row[6] if row[2] == "succeeded" else None
    return view


def _load_task(cursor, task_id):
    cursor.execute(
        f"SELECT {_TASK_COLUMNS} FROM background_tasks task {_TASK_JOINS} WHERE task.id = %s",  # noqa: S608
        (task_id,),
    )
    return cursor.fetchone()


def _bulk_progress(cursor, task_view):
    """The files of a bulk upload, with counts, from its resume_import tasks."""
    cursor.execute(
        """
        SELECT id, status, attempts, max_attempts, last_error, result,
               payload->>'filename'
        FROM background_tasks
        WHERE parent_id = %s
        ORDER BY id
        """,
        (task_view["id"],),
    )
    items, counts = [], {"queued": 0, "running": 0, "success": 0, "duplicates": 0, "errors": 0}
    for task_id, status, attempts, max_attempts, message, result, filename in cursor.fetchall():
        outcome = (result or {}).get("status") if status == "succeeded" else None
        if status in ("queued", "running"):
            counts[status] += 1
        elif outcome == "duplicate":
            counts["duplicates"] += 1
        elif outcome == "success":
            counts["success"] += 1
        else:
            counts["errors"] += 1
        items.append({
            "task_id": task_id,
            "state": status,
            "attempts": attempts,
            "max_attempts": max_attempts,
            "filename": filename,
            "message": message,
            "result": result if status == "succeeded" else None,
            "can_retry": can_retry("resume_import", status, result),
        })
    result = task_view.get("result") or {}
    total = result.get("total") if task_view["state"] == "succeeded" else None
    done = counts["success"] + counts["duplicates"] + counts["errors"]
    return {
        "total": total,
        "done": done,
        "finished": task_view["state"] in ("failed", "cancelled")
        or (total is not None and done >= total),
        **counts,
    }, items


def _is_admin(claims):
    return claims.get("role") in _ADMIN_ROLES


@tasks_bp.route("/<int:task_id>", methods=["GET"])
@jwt_required()
def get_task(task_id):
    """A task's state and result, for the person who queued it (or an admin)."""
    try:
        user_id = int(get_jwt_identity())
        with db_connection() as conn:
            cursor = conn.cursor()
            row = _load_task(cursor, task_id)
            if not row or (row[14] != user_id and not _is_admin(get_jwt())):
                return jsonify({"status": "error", "message": "Task not found"}), 404
            view = _task_view(row)
            if view["kind"] == "bulk_upload":
                view["progress"], view["items"] = _bulk_progress(cursor, view)
        return jsonify({"status": "success", "data": view})
    except Exception:
        logger.exception("[TASKS] Could not read task %s", task_id)
        return jsonify({"status": "error", "message": "Internal server error"}), 500


@admin_tasks_bp.route("/tasks", methods=["GET"])
@jwt_required()
@require_admin_role
def list_tasks():
    """Recent tasks, newest first. Filters: state, kind, before (an id, for paging), limit."""
    state = request.args.get("state") or None
    kind = request.args.get("kind") or None
    if state is not None and state not in STATUSES and state != "active":
        return jsonify({"status": "error", "message": "Unknown task state"}), 400
    if kind is not None and kind not in TASK_KINDS:
        return jsonify({"status": "error", "message": "Unknown task kind"}), 400
    try:
        limit = min(max(int(request.args.get("limit", 50)), 1), MAX_LIST_LIMIT)
        before = int(request.args["before"]) if request.args.get("before") else None
    except ValueError:
        return jsonify({"status": "error", "message": "limit and before must be numbers"}), 400

    clauses, params = [], []
    if state == "active":
        clauses.append("task.status IN ('queued', 'running')")
    elif state:
        clauses.append("task.status = %s")
        params.append(state)
    if kind:
        clauses.append("task.kind = %s")
        params.append(kind)
    if before:
        clauses.append("task.id < %s")
        params.append(before)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT {_TASK_COLUMNS} FROM background_tasks task {_TASK_JOINS} "  # noqa: S608
                f"{where} ORDER BY task.id DESC LIMIT %s",
                (*params, limit + 1),
            )
            rows = cursor.fetchall()
            cursor.execute("SELECT status, COUNT(*) FROM background_tasks GROUP BY status")
            counts = {status: 0 for status in STATUSES}
            counts.update({status: count for status, count in cursor.fetchall()})
        tasks = [_task_view(row, with_result=False) for row in rows[:limit]]
        return jsonify({
            "status": "success",
            "data": {
                "tasks": tasks,
                "counts": counts,
                "next_before": tasks[-1]["id"] if len(rows) > limit else None,
            },
        })
    except Exception:
        logger.exception("[TASKS] Could not list tasks")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


@admin_tasks_bp.route("/tasks/<int:task_id>/retry", methods=["POST"])
@jwt_required()
@require_admin_role
def retry(task_id):
    """Queue a failed task again with a fresh set of attempts."""
    try:
        if not retry_task(task_id, actor_id=int(get_jwt_identity())):
            return jsonify({
                "status": "error",
                "message": "This task cannot be retried: it has not failed, or retrying cannot help.",
            }), 409
        with db_connection() as conn:
            row = _load_task(conn.cursor(), task_id)
        logger.info("[TASKS] Admin %s queued task %s again", get_jwt_identity(), task_id)
        return jsonify({
            "status": "success",
            "message": "The task will run again shortly.",
            "data": _task_view(row, with_result=False),
        })
    except Exception:
        logger.exception("[TASKS] Could not retry task %s", task_id)
        return jsonify({"status": "error", "message": "Internal server error"}), 500
