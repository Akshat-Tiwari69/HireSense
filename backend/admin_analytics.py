"""Admin analytics routes — system-wide stats and email logs."""

import logging
from flask import Blueprint, jsonify, request
from psycopg2.extras import RealDictCursor
from assessment_db import START_WINDOW_MINUTES
from db_config import db_connection
from listing import ListQueryError, ListSpec, list_response, page_ids, parse_list_query
from permissions import require_permission
from public_errors import public_message

logger = logging.getLogger(__name__)

admin_analytics_bp = Blueprint('admin_analytics', __name__)

def _fetch_database_stats():
    with db_connection() as conn:
        cursor = conn.cursor()

        cursor.execute("SELECT role, COUNT(*) FROM users GROUP BY role")
        users_by_role = {row[0]: row[1] for row in cursor.fetchall()}

        cursor.execute("SELECT COALESCE(status, 'applied') as s, COUNT(*) FROM candidates GROUP BY s")
        candidates_by_status = {row[0]: row[1] for row in cursor.fetchall()}

        cursor.execute("SELECT status, COUNT(*) FROM scheduled_assessments GROUP BY status")
        assessments_by_status = {row[0]: row[1] for row in cursor.fetchall()}

        cursor.execute("SELECT COUNT(*) FROM users")
        total_users = cursor.fetchone()[0]

        # Each candidates row is an application; one person may have several.
        cursor.execute("SELECT COUNT(*), COUNT(DISTINCT LOWER(email)) FROM candidates")
        total_candidates, total_people = cursor.fetchone()

        cursor.execute("SELECT COUNT(*) FROM assessments")
        total_assessments = cursor.fetchone()[0]

    return {
        'users_by_role': users_by_role,
        'candidates_by_status': candidates_by_status,
        'assessments_by_status': assessments_by_status,
        'total_users': total_users,
        'total_candidates': total_candidates,
        'total_people': total_people,
        'total_assessments': total_assessments
    }


@admin_analytics_bp.route('/db/stats', methods=['GET'])
@require_permission('analytics:view')
def get_db_stats():
    try:
        stats = _fetch_database_stats()
        return jsonify({'status': 'success', 'data': stats}), 200
    except Exception:
        logger.exception("Could not read the database statistics")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500


@admin_analytics_bp.route('/analytics', methods=['GET'])
@require_permission('analytics:view')
def get_analytics():
    try:
        with db_connection() as conn:
            cursor = conn.cursor(cursor_factory=RealDictCursor)

            cursor.execute("""
                SELECT
                    (SELECT COUNT(*) FROM candidates) as total_candidates,
                    (SELECT COUNT(DISTINCT LOWER(email)) FROM candidates) as total_people,
                    (SELECT COUNT(*) FROM candidates WHERE status = 'applied') as applied_candidates,
                    (SELECT COUNT(*) FROM candidates WHERE status = 'absence_of_details') as absence_of_details_candidates,
                    (SELECT COUNT(*) FROM candidates WHERE status = 'pending') as pending_candidates,
                    (SELECT COUNT(*) FROM candidates WHERE status = 'under_review') as under_review_candidates,
                    (SELECT COUNT(*) FROM candidates WHERE status = 'completed') as completed_candidates,
                    (SELECT COUNT(*) FROM candidates WHERE status = 'hired') as hired_candidates,
                    (SELECT COUNT(*) FROM candidates WHERE status = 'rejected') as rejected_candidates,
                    (SELECT AVG(match_score) FROM candidates) as avg_match_score,
                    (SELECT COUNT(*) FROM candidates WHERE created_at >= NOW() - INTERVAL '30 days') as candidates_this_month,
                    (SELECT COUNT(*) FROM scheduled_assessments) as total_assessments,
                    (SELECT COUNT(*) FROM scheduled_assessments
                     WHERE status = 'scheduled'
                       AND scheduled_time >= NOW() - make_interval(mins => %s)) as scheduled_assessments,
                    (SELECT COUNT(*) FROM scheduled_assessments WHERE status = 'in_progress') as in_progress_assessments,
                    (SELECT COUNT(*) FROM scheduled_assessments WHERE status = 'completed') as completed_assessments,
                    (SELECT AVG(technical_score) FROM assessments) as avg_technical_score,
                    (SELECT AVG(psychometric_score) FROM assessments) as avg_psychometric_score,
                    (SELECT COUNT(*) FROM scheduled_assessments WHERE created_at >= NOW() - INTERVAL '30 days') as assessments_this_month
            """, (START_WINDOW_MINUTES,))

            stats = cursor.fetchone()

        analytics = {
            'candidates': {
                'total': stats['total_candidates'] or 0,
                'people': stats['total_people'] or 0,
                'applied': stats['applied_candidates'] or 0,
                'absence_of_details': stats['absence_of_details_candidates'] or 0,
                'pending': stats['pending_candidates'] or 0,
                'under_review': stats['under_review_candidates'] or 0,
                'completed': stats['completed_candidates'] or 0,
                'hired': stats['hired_candidates'] or 0,
                'rejected': stats['rejected_candidates'] or 0,
                'avg_match_score': round(float(stats['avg_match_score'] or 0), 2),
                'this_month': stats['candidates_this_month'] or 0
            },
            'assessments': {
                'total': stats['total_assessments'] or 0,
                'scheduled': stats['scheduled_assessments'] or 0,
                'in_progress': stats['in_progress_assessments'] or 0,
                'completed': stats['completed_assessments'] or 0,
                'avg_technical_score': round(float(stats['avg_technical_score'] or 0), 2),
                'avg_psychometric_score': round(float(stats['avg_psychometric_score'] or 0), 2),
                'this_month': stats['assessments_this_month'] or 0
            }
        }

        return jsonify({'status': 'success', 'data': analytics})
    except Exception as e:
        logger.error(f"[ADMIN ERROR] Failed to fetch analytics: {str(e)}")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500


EMAIL_LOGS = ListSpec(
    key='id',
    source='email_logs',
    search=('recipient_name', 'recipient_email', 'subject'),
    sorts={'sent_at': 'sent_at', 'recipient': 'LOWER(recipient_email)', 'status': 'status'},
    default_sort='sent_at',
    filters={
        # Everything else needs a look, whatever the provider called it.
        'status': {
            'sent': "status IN ('sent', 'delivered')",
            'failed': "COALESCE(status, '') NOT IN ('sent', 'delivered')",
        },
    },
)


@admin_analytics_bp.route('/email-logs', methods=['GET'])
@require_permission('email_logs:view')
def get_email_logs():
    try:
        query = parse_list_query(request.args, EMAIL_LOGS)
        with db_connection() as conn:
            cursor = conn.cursor(cursor_factory=RealDictCursor)
            ids, total = page_ids(cursor, EMAIL_LOGS, query)
            cursor.execute(
                "SELECT * FROM email_logs WHERE id = ANY(%s::int[]) ORDER BY array_position(%s::int[], id)",
                (ids, ids),
            )
            logs = [dict(row) for row in cursor.fetchall()]
    except ListQueryError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 400
    except Exception:
        logger.exception("[ADMIN ERROR] Failed to fetch email logs")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    return jsonify(list_response(logs, total, query))
