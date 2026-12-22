"""Admin routes for a candidate's data requests (#81): summary, export, erase.

GET  /api/admin/candidates/<id>/privacy  what an export or erase covers
GET  /api/admin/candidates/<id>/export   a ZIP of everything stored (audited)
POST /api/admin/candidates/<id>/erase    {"confirm_email": ...} deletes it all (audited)

Each covers every application from the candidate's email address; see
candidate_privacy.py for what is included and what stays.
"""

import logging

from flask import Blueprint, jsonify, request, send_file
from flask_jwt_extended import get_jwt_identity

from permissions import require_permission
from candidate_privacy import (
    ConfirmationMismatch,
    erase_person,
    export_person,
    summarize_person,
)
from public_errors import public_message

logger = logging.getLogger(__name__)

admin_privacy_bp = Blueprint('admin_privacy', __name__)


def _not_found():
    return jsonify({'status': 'error', 'message': 'Candidate not found'}), 404


@admin_privacy_bp.route('/candidates/<int:candidate_id>/privacy', methods=['GET'])
@require_permission('candidates:privacy')
def candidate_privacy_summary(candidate_id):
    try:
        summary = summarize_person(candidate_id)
    except Exception:
        logger.exception('[PRIVACY] Could not summarize the data of candidate %s', candidate_id)
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    if summary is None:
        return _not_found()
    return jsonify({'status': 'success', 'data': summary})


@admin_privacy_bp.route('/candidates/<int:candidate_id>/export', methods=['GET'])
@require_permission('candidates:privacy')
def export_candidate_data(candidate_id):
    try:
        exported = export_person(
            candidate_id, actor_id=get_jwt_identity(), ip_address=request.remote_addr,
        )
    except Exception:
        logger.exception('[PRIVACY] Could not export the data of candidate %s', candidate_id)
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    if exported is None:
        return _not_found()
    archive, download_name, _summary = exported
    response = send_file(
        archive, mimetype='application/zip', as_attachment=True, download_name=download_name,
    )
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_privacy_bp.route('/candidates/<int:candidate_id>/erase', methods=['POST'])
@require_permission('candidates:privacy')
def erase_candidate_data(candidate_id):
    body = request.get_json(silent=True) or {}
    try:
        summary = erase_person(
            candidate_id, body.get('confirm_email'),
            actor_id=get_jwt_identity(), ip_address=request.remote_addr,
        )
    except ConfirmationMismatch as error:
        return jsonify({'status': 'error', 'message': public_message(error)}), 400
    except Exception:
        logger.exception('[PRIVACY] Could not erase the data of candidate %s', candidate_id)
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    if summary is None:
        return _not_found()
    logger.info('[PRIVACY] Erased %s application(s) of candidate %s',
                len(summary['application_ids']), candidate_id)
    return jsonify({'status': 'success', 'data': summary})
