"""
Admin candidate management routes — view, update, delete, and reset candidates.
"""

import logging

import psycopg2
from flask import Blueprint, request, jsonify
from flask_jwt_extended import get_jwt_identity
from db_config import db_connection, get_connection, return_connection
from listing import (
    ListQueryError, ListSpec, list_response, page_ids, parse_list_query, positive_id,
)
from permissions import require_permission
import audit_trail
from assessment_db import (
    START_WINDOW_MINUTES,
    generate_assessment_token,
    hash_assessment_token,
)
from auth import validate_email
from candidate_db import ANALYSIS_JOIN, analysis_state
from storage_config import remove_stored_upload
from public_errors import public_message

logger = logging.getLogger(__name__)

admin_candidates_bp = Blueprint('admin_candidates', __name__)

_CANDIDATE_STATUSES = {
    'applied', 'absence_of_details', 'pending', 'under_review',
    'rejected', 'completed', 'hired',
}
_SHORTLIST_STATUSES = {'High Match', 'Potential', 'Needs Review'}
_AUDITED_CANDIDATE_FIELDS = (
    'name', 'email', 'phone', 'status', 'shortlist_status', 'match_score',
)
# The audit trail says that contact details changed, never what they were.
_CONTACT_FIELDS = ('name', 'email', 'phone')


def _remove_upload_file(stored_path):
    remove_stored_upload(stored_path)


def _remove_resume_file(resume_path):
    _remove_upload_file(resume_path)


_SOURCE = 'candidates c LEFT JOIN job_descriptions jd ON jd.id = c.applied_job_id'
_SEARCH = ('c.name', 'c.email', 'jd.title')
_SORTS = {
    'created_at': 'c.created_at',
    'name': 'LOWER(c.name)',
    'match_score': 'c.match_score',
    'status': 'c.status',
}
_JOB_FILTER = (positive_id, 'c.applied_job_id = %s')

CANDIDATES = ListSpec(
    key='c.id', source=_SOURCE, search=_SEARCH, sorts=_SORTS, default_sort='created_at',
    filters={
        'status': {
            status: (
                "(c.status IS NULL OR c.status = 'applied')" if status == 'applied'
                else f"c.status = '{status}'"
            )
            for status in sorted(_CANDIDATE_STATUSES)
        },
        'job_id': _JOB_FILTER,
    },
)
MISSING_DETAILS = ListSpec(
    key='c.id', source=_SOURCE, search=_SEARCH, sorts=_SORTS, default_sort='created_at',
    filters={'job_id': _JOB_FILTER},
)


def _missing_fields(name, email):
    missing = []
    if (name or '').strip().lower() in ('', 'unknown candidate', 'candidate'):
        missing.append('name')
    if not email or email.endswith('@bulk-upload.local'):
        missing.append('email')
    return missing


@admin_candidates_bp.route('/absence-of-details', methods=['GET'])
@require_permission('candidates:manage')
def get_absence_of_details():
    try:
        query = parse_list_query(request.args, MISSING_DETAILS)
        with db_connection() as conn:
            cursor = conn.cursor()
            ids, total = page_ids(
                cursor, MISSING_DETAILS, query,
                scope=("c.status IN ('absence_of_details', 'Absence of Details')",),
            )
            cursor.execute(
                """
                SELECT c.id, c.name, c.email, c.phone, c.match_score,
                       c.status, c.created_at, c.applied_job_id, jd.title
                FROM candidates c
                LEFT JOIN job_descriptions jd ON jd.id = c.applied_job_id
                WHERE c.id = ANY(%s::int[])
                ORDER BY array_position(%s::int[], c.id)
                """,
                (ids, ids),
            )
            rows = cursor.fetchall()
    except ListQueryError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 400
    except Exception:
        logger.exception("Could not list candidates with missing details")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    return jsonify(list_response([{
        'id': row[0],
        'name': row[1],
        'email': row[2],
        'phone': row[3] or '',
        'match_score': row[4] or 0,
        'status': row[5],
        'created_at': row[6],
        'job_id': row[7],
        'job_title': row[8] or 'N/A',
        'missing_fields': _missing_fields(row[1], row[2]),
    } for row in rows], total, query)), 200


@admin_candidates_bp.route('/candidates', methods=['GET'])
@require_permission('candidates:manage')
def get_all_candidates():
    """One page of applications; a person who applied for two jobs has two rows."""
    try:
        query = parse_list_query(request.args, CANDIDATES)
        with db_connection() as conn:
            cursor = conn.cursor()
            ids, total = page_ids(cursor, CANDIDATES, query)
            cursor.execute(
                f"""
                SELECT c.id, c.name, c.email, c.phone, c.match_score,
                       c.shortlist_status, c.pros, c.cons, c.created_at, c.status,
                       c.applied_job_id, jd.title,
                       analysis.analysis_task_status, analysis.analysis_task_error
                FROM candidates c
                LEFT JOIN job_descriptions jd ON jd.id = c.applied_job_id
                {ANALYSIS_JOIN}
                WHERE c.id = ANY(%s::int[])
                ORDER BY array_position(%s::int[], c.id)
                """,
                (ids, ids),
            )
            rows = cursor.fetchall()
    except ListQueryError as exc:
        return jsonify({'status': 'error', 'message': public_message(exc)}), 400
    except Exception:
        logger.exception("Could not list candidates for the admin dashboard")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500

    candidates = []
    for row in rows:
        analysis_status, analysis_error = analysis_state(row[12], row[13])
        candidates.append({
            'id': row[0],
            'name': row[1],
            'email': row[2],
            'phone': row[3],
            'match_score': row[4],
            'shortlist_status': row[5],
            'pros': row[6],
            'cons': row[7],
            'created_at': row[8],
            'status': row[9] or 'applied',
            'applied_job_id': row[10],
            'applied_job_title': row[11],
            'analysis_status': analysis_status,
            'analysis_error': analysis_error,
        })
    return jsonify(list_response(candidates, total, query)), 200


@admin_candidates_bp.route('/candidates/<int:candidate_id>', methods=['PUT'])
@require_permission('candidates:manage')
def update_candidate(candidate_id):
    conn = None
    try:
        admin_email = get_jwt_identity()
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'status': 'error', 'message': 'A JSON object is required'}), 400

        unknown_fields = set(data) - {
            'name', 'email', 'phone', 'status', 'shortlist_status', 'match_score'
        }
        if unknown_fields:
            return jsonify({'status': 'error', 'message': 'Unsupported candidate fields'}), 400

        logger.info(f"[ADMIN ACTION] {admin_email} updating candidate ID: {candidate_id} with data: {list(data.keys())}")

        from psycopg2 import sql as psql
        field_names = []
        values = []

        if 'name' in data:
            if not isinstance(data['name'], str) or not data['name'].strip():
                return jsonify({'status': 'error', 'message': 'Name must be a non-empty string'}), 400
            if len(data['name'].strip()) > 120:
                return jsonify({'status': 'error', 'message': 'Name is too long'}), 400
            field_names.append('name')
            values.append(data['name'].strip())
        if 'email' in data:
            if not isinstance(data['email'], str) or not validate_email(data['email'].strip().lower()):
                return jsonify({'status': 'error', 'message': 'Invalid email format'}), 400
            if len(data['email'].strip()) > 254:
                return jsonify({'status': 'error', 'message': 'Email is too long'}), 400
            field_names.append('email')
            values.append(data['email'].strip().lower())
        if 'phone' in data:
            if not isinstance(data['phone'], str):
                return jsonify({'status': 'error', 'message': 'Phone must be a string'}), 400
            if len(data['phone'].strip()) > 50:
                return jsonify({'status': 'error', 'message': 'Phone is too long'}), 400
            field_names.append('phone')
            values.append(data['phone'].strip())
        if 'status' in data:
            if not isinstance(data['status'], str):
                return jsonify({'status': 'error', 'message': 'Status must be a string'}), 400
            normalized_status = data['status'].strip().lower().replace(' ', '_')
            if normalized_status not in _CANDIDATE_STATUSES:
                return jsonify({'status': 'error', 'message': 'Invalid candidate status'}), 400
            field_names.append('status')
            values.append(normalized_status)
        if 'shortlist_status' in data:
            if data['shortlist_status'] not in _SHORTLIST_STATUSES:
                return jsonify({'status': 'error', 'message': 'Invalid shortlist status'}), 400
            field_names.append('shortlist_status')
            values.append(data['shortlist_status'])
        if 'match_score' in data:
            if isinstance(data['match_score'], bool) or not isinstance(data['match_score'], (int, float)):
                return jsonify({'status': 'error', 'message': 'Match score must be a number'}), 400
            if not 0 <= data['match_score'] <= 100:
                return jsonify({'status': 'error', 'message': 'Match score must be between 0 and 100'}), 400
            field_names.append('match_score')
            values.append(data['match_score'])

        if not field_names:
            return jsonify({'status': 'error', 'message': 'No fields to update'}), 400

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT {', '.join(_AUDITED_CANDIDATE_FIELDS)} FROM candidates "  # noqa: S608
            "WHERE id = %s FOR UPDATE",
            (candidate_id,),
        )
        before = cursor.fetchone()
        if before is None:
            conn.rollback()
            return jsonify({'status': 'error', 'message': 'Candidate not found'}), 404
        updated = dict(zip(field_names, values))
        values.append(candidate_id)
        set_clause = psql.SQL(', ').join(
            [psql.SQL("{} = %s").format(psql.Identifier(f)) for f in field_names]
        )
        query = psql.SQL(
            "UPDATE candidates SET {}, updated_at = CURRENT_TIMESTAMP WHERE id = %s"
        ).format(set_clause)
        cursor.execute(query, values)
        if cursor.rowcount == 0:
            conn.rollback()
            return jsonify({'status': 'error', 'message': 'Candidate not found'}), 404
        candidate_changes = audit_trail.changes(
            dict(zip(_AUDITED_CANDIDATE_FIELDS, before)), updated,
            hidden=_CONTACT_FIELDS,
        )
        if candidate_changes:
            audit_trail.record(
                cursor, 'update_candidate', entity_type='candidate', entity_id=candidate_id,
                actor_id=get_jwt_identity(), changes=candidate_changes,
            )
        conn.commit()

        logger.info(f"[ADMIN ACTION] {admin_email} successfully updated candidate ID: {candidate_id}")

        return jsonify({'status': 'success', 'message': 'Candidate updated successfully'}), 200
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        return jsonify({
            'status': 'error',
            'message': 'That email already has an application for this role',
        }), 409
    except Exception:
        if conn:
            conn.rollback()
        logger.exception("[ADMIN ERROR] Failed to update candidate %s", candidate_id)
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    finally:
        if conn:
            return_connection(conn)


@admin_candidates_bp.route('/candidates/<int:candidate_id>', methods=['DELETE'])
@require_permission('candidates:manage')
def delete_candidate(candidate_id):
    try:
        admin_id = get_jwt_identity()
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT resume_path, status, applied_job_id FROM candidates "
                "WHERE id = %s FOR UPDATE",
                (candidate_id,),
            )
            candidate = cursor.fetchone()
            if not candidate:
                return jsonify({'status': 'error', 'message': 'Candidate not found'}), 404

            resume_path = candidate[0]
            cursor.execute(
                """
                SELECT pv.screenshot_path
                FROM proctoring_violations pv
                JOIN assessments a ON a.id = pv.assessment_id
                WHERE a.candidate_id = %s
                  AND pv.screenshot_path IS NOT NULL
                """,
                (candidate_id,),
            )
            evidence_paths = [row[0] for row in cursor.fetchall()]
            logger.warning(
                "[ADMIN ACTION] %s deleting candidate ID %s",
                admin_id, candidate_id,
            )
            cursor.execute("DELETE FROM candidates WHERE id = %s", (candidate_id,))
            # Who deleted which application, but nothing that identifies the person.
            audit_trail.record(
                cursor, 'delete_candidate', entity_type='candidate', entity_id=candidate_id,
                actor_id=admin_id,
                details={
                    'status': candidate[1],
                    'applied_job_id': candidate[2],
                    'evidence_files': len(evidence_paths),
                },
            )
            # An application created from a confirmed match shares its resume file.
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM candidates WHERE resume_path = %s)",
                (resume_path,),
            )
            resume_still_used = bool(cursor.fetchone()[0])
            conn.commit()

        if not resume_still_used:
            _remove_resume_file(resume_path)
        for evidence_path in evidence_paths:
            _remove_upload_file(evidence_path)

        logger.info("[ADMIN ACTION] %s deleted candidate ID %s", admin_id, candidate_id)

        return jsonify({'status': 'success', 'message': 'Candidate deleted successfully'}), 200
    except Exception:
        logger.exception("[ADMIN ERROR] Failed to delete candidate ID %s", candidate_id)
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500


@admin_candidates_bp.route('/reset-candidate-status/<int:candidate_id>', methods=['POST'])
@require_permission('candidates:manage')
def reset_candidate_status(candidate_id):
    try:
        admin_id = get_jwt_identity()
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT name, status FROM candidates WHERE id = %s FOR UPDATE",
                (candidate_id,),
            )
            candidate = cursor.fetchone()
            if not candidate:
                return jsonify({'status': 'error', 'message': 'Candidate not found'}), 404

            # A no-show (unstarted, start window passed) does not block a reset;
            # anything else that is active must be cancelled or finish first.
            cursor.execute(
                """
                SELECT
                    EXISTS (
                        SELECT 1
                        FROM scheduled_assessments
                        WHERE candidate_id = %s
                          AND (
                              status = 'in_progress'
                              OR (
                                  status = 'scheduled'
                                  AND scheduled_time
                                      >= CURRENT_TIMESTAMP - make_interval(mins => %s)
                              )
                          )
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM assessments
                        WHERE candidate_id = %s
                          AND status IN ('started', 'in_progress')
                    )
                """,
                (candidate_id, START_WINDOW_MINUTES, candidate_id),
            )
            if cursor.fetchone()[0]:
                return jsonify({
                    'status': 'error',
                    'message': (
                        'Cancel or complete the active assessment before '
                        'resetting this candidate'
                    ),
                }), 409

            logger.info(
                "[ADMIN ACTION] %s resetting candidate ID %s (%s)",
                admin_id, candidate_id, candidate[0],
            )
            # Retire a no-show schedule so its link stops working and the
            # candidate can be scheduled again.
            cursor.execute(
                """
                UPDATE scheduled_assessments
                SET status = 'cancelled', access_token_hash = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE candidate_id = %s AND status = 'scheduled'
                RETURNING id
                """,
                (hash_assessment_token(generate_assessment_token()), candidate_id),
            )
            cancelled = sorted(row[0] for row in cursor.fetchall())
            cursor.execute("""
                UPDATE candidates
                SET status = 'applied', updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (candidate_id,))
            audit_trail.record(
                cursor, 'reset_candidate', entity_type='candidate', entity_id=candidate_id,
                actor_id=admin_id,
                details={'cancelled_scheduled_assessment_ids': cancelled} if cancelled else None,
                changes=audit_trail.changes({'status': candidate[1]}, {'status': 'applied'}),
            )
            conn.commit()

        logger.info("[ADMIN ACTION] %s reset candidate ID %s to applied", admin_id, candidate_id)

        return jsonify({'status': 'success', 'message': 'Candidate status reset to Applied'}), 200
    except Exception:
        logger.exception("[ADMIN ERROR] Failed to reset candidate ID %s", candidate_id)
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
