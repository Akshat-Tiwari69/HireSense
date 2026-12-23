"""The audit trail for admins: GET /api/admin/audit-log (#71).

Entries are newest first. Filters: actor (part of an email), action,
entity_type, entity_id, since and until (ISO datetimes with an offset), and
before (an entry id, for the next page). The trail is read-only: this module
has no route that changes it, and audit_trail.record() only inserts.
"""

import logging

from flask import Blueprint, jsonify, request
from psycopg2.extras import RealDictCursor

from demo_mode import DEMO_EMAIL_DOMAIN, HIDDEN_IN_DEMO, demo_mode_enabled, shown_ip_address, shown_staff_email
from listing import like_pattern
from permissions import require_permission
from datetime_utils import parse_client_datetime
from db_config import db_connection
from public_errors import InputError, public_message

logger = logging.getLogger(__name__)

admin_audit_bp = Blueprint('admin_audit', __name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_MAX_FILTER_CHARS = 200


class AuditQueryError(InputError):
    """A filter the audit trail cannot apply."""


def _text_filter(args, name):
    value = (args.get(name) or '').strip()
    if len(value) > _MAX_FILTER_CHARS:
        raise AuditQueryError(f'{name} is too long')
    return value or None


def _int_filter(args, name, minimum=1):
    raw = (args.get(name) or '').strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise AuditQueryError(f'{name} must be a whole number') from None
    if value < minimum:
        raise AuditQueryError(f'{name} must be at least {minimum}')
    return value


def _time_filter(args, name):
    raw = (args.get(name) or '').strip()
    if not raw:
        return None
    try:
        return parse_client_datetime(raw)
    except ValueError:
        raise AuditQueryError(
            f'{name} must be an ISO datetime with a UTC offset, such as 2026-12-16T00:00:00+05:30'
        ) from None


def parse_query(args):
    """The filters and page of a request's query string, or AuditQueryError."""
    limit = _int_filter(args, 'limit') or DEFAULT_LIMIT
    if limit > MAX_LIMIT:
        raise AuditQueryError(f'limit must be between 1 and {MAX_LIMIT}')
    query = {
        'actor': _text_filter(args, 'actor'),
        'action': _text_filter(args, 'action'),
        'entity_type': _text_filter(args, 'entity_type'),
        'entity_id': _int_filter(args, 'entity_id'),
        'since': _time_filter(args, 'since'),
        'until': _time_filter(args, 'until'),
        'before': _int_filter(args, 'before'),
        'limit': limit,
    }
    if query['since'] and query['until'] and query['since'] > query['until']:
        raise AuditQueryError('since must be before until')
    return query


def _entry_view(row):
    entry = dict(row)
    details = dict(entry.get('details') or {})
    entry['user_agent'] = details.pop('user_agent', None)
    entry['details'] = details or None
    if entry['user_agent'] and demo_mode_enabled():
        entry['user_agent'] = HIDDEN_IN_DEMO
    entry['ip_address'] = shown_ip_address(entry.get('ip_address'))
    entry['user_email'] = shown_staff_email(entry.get('user_email'))
    if entry.get('created_at'):
        entry['created_at'] = entry['created_at'].isoformat()
    return entry


def fetch_entries(cursor, query):
    """(entries, next_before) for parse_query()'s filters, newest first."""
    clauses, params = [], []
    if query['actor']:
        clauses.append('user_email ILIKE %s')
        params.append(like_pattern(query['actor']))
        if demo_mode_enabled():
            # Searching must not confirm an email that the entries hide.
            clauses.append('user_email ILIKE %s')
            params.append(f'%{DEMO_EMAIL_DOMAIN}')
    for column in ('action', 'entity_type', 'entity_id'):
        if query[column] is not None:
            clauses.append(f'{column} = %s')
            params.append(query[column])
    if query['since']:
        clauses.append('created_at >= %s')
        params.append(query['since'])
    if query['until']:
        clauses.append('created_at < %s')
        params.append(query['until'])
    if query['before']:
        clauses.append('id < %s')
        params.append(query['before'])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    cursor.execute(
        f"""
        SELECT id, created_at, user_id, user_email, action, entity_type, entity_id,
               details, ip_address
        FROM audit_log
        {where}
        ORDER BY id DESC
        LIMIT %s
        """,  # noqa: S608 - fixed column names; values are parameters
        (*params, query['limit'] + 1),
    )
    rows = cursor.fetchall()
    entries = [_entry_view(row) for row in rows[:query['limit']]]
    next_before = entries[-1]['id'] if len(rows) > query['limit'] else None
    return entries, next_before


@admin_audit_bp.route('/audit-log', methods=['GET'])
@require_permission('audit:view')
def list_audit_log():
    try:
        query = parse_query(request.args)
    except AuditQueryError as error:
        return jsonify({'status': 'error', 'message': public_message(error)}), 400
    try:
        with db_connection() as conn:
            cursor = conn.cursor(cursor_factory=RealDictCursor)
            entries, next_before = fetch_entries(cursor, query)
            cursor.execute('SELECT DISTINCT action FROM audit_log ORDER BY action')
            actions = [row['action'] for row in cursor.fetchall()]
            cursor.execute(
                'SELECT DISTINCT entity_type FROM audit_log '
                'WHERE entity_type IS NOT NULL ORDER BY entity_type'
            )
            entity_types = [row['entity_type'] for row in cursor.fetchall()]
        return jsonify({
            'status': 'success',
            'data': {
                'entries': entries,
                'next_before': next_before,
                'actions': actions,
                'entity_types': entity_types,
            },
        })
    except Exception:
        logger.exception('[AUDIT] Could not read the audit trail')
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
