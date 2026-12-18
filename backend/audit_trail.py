"""The audit trail: one audit_log row for every privileged action (#71).

Call record() with the cursor that makes the change, before the commit, so
the entry and the change are saved or rolled back together. An entry names:

- the actor: the staff user who acted (``actor_id``), or nobody for the
  system and for candidates (their entries say ``{"actor": "candidate"}``);
- the action and the entity it changed (``entity_type``, ``entity_id``);
- what changed, as ``{"changes": {field: {"from": old, "to": new}}}`` (see
  changes()), and any context, such as the candidate a schedule belongs to;
- the IP address and browser (user agent) of the request, when there is one.

Secrets never reach the trail: keys that name a password, token, secret or
hash are dropped from the details at any depth, and fields passed as
``hidden`` to changes() show only that they changed.

Entries are only ever inserted. GET /api/admin/audit-log reads them, and no
code deletes them or changes what they say (tests/test_audit_trail.py checks
this). The one exception is forget_candidate_network_details(): erasing a
candidate's data (#81) clears the IP address and browser from the entries the
candidate made, and keeps what they did. Deleting a staff account keeps its
entries: they keep the email, and only the link to the account is cleared.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal

from flask import has_request_context, request

# Shown in place of a hidden field's values when it changed.
CHANGED = "changed"
MAX_USER_AGENT = 300
_SENSITIVE_KEY = re.compile(
    r"password|passwd|token|secret|hash|api[_-]?key|authorization|cookie|credential",
    re.IGNORECASE,
)


def _plain(value):
    """A JSON-friendly copy of a database value."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def scrub(value):
    """Drop every key that names a secret, at any depth.

    A key whose value is only CHANGED stays, so a trail can say that a
    password changed without holding it.
    """
    if isinstance(value, Mapping):
        return {
            str(key): scrub(item)
            for key, item in value.items()
            if item == CHANGED or not _SENSITIVE_KEY.search(str(key))
        }
    if isinstance(value, (list, tuple, set)):
        return [scrub(item) for item in value]
    return _plain(value)


def changes(before: Mapping, after: Mapping, *, hidden=()) -> dict:
    """The fields of ``after`` whose values differ from ``before``.

    Each changed field maps to ``{"from": old, "to": new}``; a field named in
    ``hidden`` (contact details, passwords, long text) maps to CHANGED.
    """
    result = {}
    for field, new in after.items():
        old = before.get(field)
        if _plain(old) == _plain(new):
            continue
        result[field] = CHANGED if field in hidden else {"from": _plain(old), "to": _plain(new)}
    return result


def _request_metadata():
    if not has_request_context():
        return None, None
    user_agent = (request.headers.get("User-Agent") or "").strip()[:MAX_USER_AGENT]
    return request.remote_addr, user_agent or None


def record(
    cursor,
    action: str,
    *,
    entity_type: str | None = None,
    entity_id: int | None = None,
    actor_id: int | str | None = None,
    details: Mapping | None = None,
    changes: Mapping | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> None:
    """Write one audit_log row in the caller's transaction.

    ``ip_address`` and ``user_agent`` default to the current request's; a
    background task passes the ones it was queued with.
    """
    request_ip, request_agent = _request_metadata()
    payload = dict(details or {})
    if changes:
        payload["changes"] = dict(changes)
    user_agent = user_agent or request_agent
    if user_agent:
        payload["user_agent"] = user_agent[:MAX_USER_AGENT]
    payload = scrub(payload)
    actor = int(actor_id) if actor_id is not None else None
    cursor.execute(
        """
        INSERT INTO audit_log (
            user_id, user_email, action, entity_type, entity_id, details, ip_address
        )
        SELECT %s, (SELECT email FROM users WHERE id = %s), %s, %s, %s, %s, %s
        """,
        (
            actor,
            actor,
            action,
            entity_type,
            int(entity_id) if entity_id is not None else None,
            json.dumps(payload, default=str) if payload else None,
            ip_address or request_ip,
        ),
    )


def forget_candidate_network_details(cursor, *, candidate_ids, assessment_ids) -> int:
    """Clear the IP address and browser from a candidate's own entries.

    Used only when an admin erases the candidate's data, in that transaction:
    the entries still show what the candidate agreed to, and when, but no
    longer where from. Returns how many entries changed.
    """
    cursor.execute(
        """
        UPDATE audit_log
        SET ip_address = NULL, details = details - 'user_agent'
        WHERE details->>'actor' = 'candidate'
          AND ((entity_type = 'candidate' AND entity_id = ANY(%s::int[]))
            OR (entity_type = 'assessment' AND entity_id = ANY(%s::int[])))
          AND (ip_address IS NOT NULL OR details ? 'user_agent')
        """,
        (list(candidate_ids), list(assessment_ids)),
    )
    return cursor.rowcount
