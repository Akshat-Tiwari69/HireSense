"""Who may do what: the one permission matrix behind the HTTP API and Socket.IO.

A route names the permission it needs with ``@require_permission('jobs:write')``;
``ROLE_PERMISSIONS`` says which roles hold it. No other module compares role
names to decide access. docs/ROLES.md repeats the matrix for people, and
tests/test_permissions.py fails when the two differ or a route has no rule.

``admin`` is a role of its own, not another name for ``super_admin``: it holds
every administration permission except ``admins:manage``, so an admin cannot
create, change or delete the accounts that outrank or equal it.
"""

from functools import wraps

from flask import jsonify
from flask_jwt_extended import get_jwt, jwt_required
from public_errors import AccessRefused, public_message


# Permission -> what it allows, in the order docs/ROLES.md lists them.
PERMISSIONS = {
    'users:manage': 'View, create, edit and delete staff accounts',
    'admins:manage': 'Create, edit and delete admin and super admin accounts',
    'candidates:manage': 'List, edit, delete and reset every candidate',
    'candidates:privacy': "See, export and erase a candidate's personal data",
    'candidates:import': 'Bulk upload resumes',
    'candidates:review': 'Review candidates, their resumes and results',
    'candidates:decide': 'Reject a candidate or record the hiring decision',
    'assessments:schedule': 'Schedule, move, cancel and resend assessments',
    'jobs:write': 'Create, edit and delete job postings; see drafts and closed ones',
    'jobs:enhance': 'Rewrite a job description with AI',
    'matches:review': 'Run and review candidate and job matches',
    'sectors:write': 'Create, edit and delete sectors',
    'question_banks:manage': 'Upload, review, attach and delete question banks',
    'proctoring:view': 'See proctoring lists, events, screenshots and statistics',
    'proctoring:record': 'Claim an assessment and record its verdict',
    'proctoring:watch': 'Watch the live video of an assigned assessment',
    'proctoring:watch_any': 'Watch the live video of any assessment',
    'analytics:view': 'See analytics and database statistics',
    'email_logs:view': 'See the email log',
    'audit:view': 'See the audit trail',
    'tasks:manage': 'See and retry every background task',
}

_ADMIN = frozenset({
    'users:manage',
    'candidates:manage',
    'candidates:privacy',
    'candidates:import',
    'jobs:write',
    'jobs:enhance',
    'matches:review',
    'sectors:write',
    'question_banks:manage',
    'proctoring:watch',
    'proctoring:watch_any',
    'analytics:view',
    'email_logs:view',
    'audit:view',
    'tasks:manage',
})
_REVIEWER = frozenset({
    'candidates:review',
    'candidates:decide',
    'assessments:schedule',
    'proctoring:watch',
})
_SECTOR_STAFF = _REVIEWER | {'jobs:write', 'matches:review'}

ROLE_PERMISSIONS = {
    'super_admin': _ADMIN | {'admins:manage'},
    'admin': _ADMIN,
    'sector_admin': _SECTOR_STAFF,
    'recruiter': _SECTOR_STAFF,
    'interviewer': _REVIEWER,
    'proctor': frozenset({'proctoring:view', 'proctoring:record', 'proctoring:watch'}),
}

# Changing one of these accounts takes admins:manage, not just users:manage.
PRIVILEGED_ROLES = frozenset({'admin', 'super_admin'})
# These roles only reach records in the sector on their account.
SECTOR_SCOPED_ROLES = frozenset({'sector_admin', 'recruiter'})


class SectorScopeError(AccessRefused):
    """A sector-scoped account has no usable sector."""


def role_can(role, permission):
    """Whether a role holds a permission. An unknown permission is a bug, not a no."""
    if permission not in PERMISSIONS:
        raise ValueError(f'Unknown permission: {permission}')
    return permission in ROLE_PERMISSIONS.get(role, ())


def can(claims, permission):
    return role_can((claims or {}).get('role'), permission)


def sector_scope(claims):
    """The only sector this account may reach, or None when it has no sector limit."""
    if claims.get('role') not in SECTOR_SCOPED_ROLES:
        return None
    value = claims.get('sector_id')
    try:
        sector_id = int(value)
    except (TypeError, ValueError):
        sector_id = 0
    if isinstance(value, bool) or sector_id <= 0:
        raise SectorScopeError('No sector assigned to your account')
    return sector_id


def require_permission(permission):
    """Require a valid staff token whose role holds the permission."""
    if permission not in PERMISSIONS:
        raise ValueError(f'Unknown permission: {permission}')

    def decorator(function):
        @wraps(function)
        @jwt_required()
        def check_permission(*args, **kwargs):
            claims = get_jwt()
            if not can(claims, permission):
                return jsonify({
                    'status': 'error',
                    'message': 'Access denied. Your role does not allow this.',
                }), 403
            try:
                sector_scope(claims)
            except SectorScopeError as exc:
                return jsonify({'status': 'error', 'message': public_message(exc)}), 403
            return function(*args, **kwargs)

        check_permission.required_permission = permission
        return check_permission
    return decorator
