"""Every staff route × every role, checked against one table (#84)."""

import re
from pathlib import Path

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import permissions
import websocket_server
from app import app
from permissions import PERMISSIONS, ROLE_PERMISSIONS, SECTOR_SCOPED_ROLES, role_can


ROLES = ("super_admin", "admin", "sector_admin", "recruiter", "interviewer", "proctor")
ADMINS = {"super_admin", "admin"}
SECTOR_STAFF = {"sector_admin", "recruiter"}
REVIEWERS = SECTOR_STAFF | {"interviewer"}
PROCTORS = {"proctor"}
JOB_STAFF = ADMINS | SECTOR_STAFF
DENIED = "Access denied. Your role does not allow this."

# Written out by hand on purpose: a change to the matrix must also be made here.
ROUTES = {
    "GET /api/admin/absence-of-details": ADMINS,
    "POST /api/admin/ai-enhance": ADMINS,
    "GET /api/admin/analytics": ADMINS,
    "GET /api/admin/audit-log": ADMINS,
    "POST /api/admin/bulk-upload": ADMINS,
    "GET /api/admin/candidates": ADMINS,
    "PUT /api/admin/candidates/<int:candidate_id>": ADMINS,
    "DELETE /api/admin/candidates/<int:candidate_id>": ADMINS,
    "POST /api/admin/candidates/<int:candidate_id>/erase": ADMINS,
    "GET /api/admin/candidates/<int:candidate_id>/export": ADMINS,
    "GET /api/admin/candidates/<int:candidate_id>/privacy": ADMINS,
    "GET /api/admin/db/stats": ADMINS,
    "GET /api/admin/email-logs": ADMINS,
    "GET /api/admin/question-bank": ADMINS,
    "GET /api/admin/question-bank/<int:qb_id>": ADMINS,
    "PUT /api/admin/question-bank/<int:qb_id>": ADMINS,
    "DELETE /api/admin/question-bank/<int:qb_id>": ADMINS,
    "PATCH /api/admin/question-bank/<int:qb_id>/toggle": ADMINS,
    "POST /api/admin/question-bank/upload": ADMINS,
    "POST /api/admin/reset-candidate-status/<int:candidate_id>": ADMINS,
    "GET /api/admin/tasks": ADMINS,
    "POST /api/admin/tasks/<int:task_id>/retry": ADMINS,
    "GET /api/admin/users": ADMINS,
    "POST /api/admin/users": ADMINS,
    "PUT /api/admin/users/<int:user_id>": ADMINS,
    "DELETE /api/admin/users/<int:user_id>": ADMINS,
    "POST /api/interviewer/assessments/<int:assessment_id>/final-decision": REVIEWERS,
    "GET /api/interviewer/assessments/<int:assessment_id>/review": REVIEWERS,
    "GET /api/interviewer/assessments/<int:candidate_id>": REVIEWERS,
    "GET /api/interviewer/candidates": REVIEWERS,
    "GET /api/interviewer/candidates/<int:candidate_id>": REVIEWERS,
    "POST /api/interviewer/candidates/<int:candidate_id>/reject": REVIEWERS,
    "GET /api/interviewer/candidates/<int:candidate_id>/resume": REVIEWERS,
    "POST /api/interviewer/candidates/<int:candidate_id>/schedule": REVIEWERS,
    "POST /api/interviewer/candidates/<int:candidate_id>/schedule/cancel": REVIEWERS,
    "POST /api/interviewer/candidates/<int:candidate_id>/schedule/reschedule": REVIEWERS,
    "POST /api/interviewer/candidates/<int:candidate_id>/schedule/resend": REVIEWERS,
    "GET /api/interviewer/violations/<int:violation_id>/screenshot": REVIEWERS,
    "GET /api/jobs/audit-log": ADMINS,
    "POST /api/jobs/match-candidate": JOB_STAFF,
    "GET /api/jobs/matches/<int:candidate_id>": JOB_STAFF,
    "PATCH /api/jobs/matches/<int:candidate_id>/<int:job_id>": JOB_STAFF,
    "POST /api/jobs/postings": JOB_STAFF,
    "PUT /api/jobs/postings/<int:job_id>": JOB_STAFF,
    "DELETE /api/jobs/postings/<int:job_id>": JOB_STAFF,
    "GET /api/jobs/postings/<int:job_id>/candidates": JOB_STAFF,
    "POST /api/jobs/sectors": ADMINS,
    "PUT /api/jobs/sectors/<int:sector_id>": ADMINS,
    "DELETE /api/jobs/sectors/<int:sector_id>": ADMINS,
    "GET /api/proctor/active-assessments": PROCTORS,
    "GET /api/proctor/anomaly-detection": PROCTORS,
    "PUT /api/proctor/assessments/<int:assessment_id>/verdict": PROCTORS,
    "GET /api/proctor/assessments/<int:assessment_id>/violations": PROCTORS,
    "POST /api/proctor/assign-assessment": PROCTORS,
    "GET /api/proctor/completed-assessments": PROCTORS,
    "GET /api/proctor/dashboard-stats": PROCTORS,
    "GET /api/proctor/job-performance": PROCTORS,
    "GET /api/proctor/quality-metrics": PROCTORS,
    "GET /api/proctor/scheduled-assessments": PROCTORS,
    "GET /api/proctor/shift-summary": PROCTORS,
    "GET /api/proctor/violation-statistics": PROCTORS,
    "GET /api/proctor/violations/<int:violation_id>/screenshot": PROCTORS,
    "GET /api/proctor/violations/flagged": PROCTORS,
}
# Any signed-in staff member; the route looks at whose account or task it is.
SIGNED_IN = {
    "POST /api/auth/change-password",
    "GET /api/auth/me",
    "POST /api/auth/logout",
    "POST /api/auth/refresh",
    "GET /api/auth/verify",
    "GET /api/tasks/<int:task_id>",
}
# No staff token: public pages, sign-in, health checks and the candidate's own link.
PUBLIC = {
    "GET /",
    "POST /api/auth/demo-login",
    "POST /api/auth/forgot-password",
    "POST /api/auth/login",
    "POST /api/auth/reset-password",
    "POST /api/client-errors",
    "GET /api/health",
    "GET /api/health/metrics",
    "GET /api/health/ready",
    "PUT /api/interviewee/assessment/<int:assessment_id>/code-draft",
    "POST /api/interviewee/assessment/<int:assessment_id>/complete",
    "GET /api/interviewee/assessment/<int:assessment_id>/remaining-time",
    "POST /api/interviewee/assessment/<int:assessment_id>/submit-answer",
    "POST /api/interviewee/assessment/<int:assessment_id>/sync-time",
    "POST /api/interviewee/assessment/<int:assessment_id>/violation",
    "POST /api/interviewee/assessment/start",
    "GET /api/interviewee/assessment/verify",
    "POST /api/interviewee/run-code",
    "GET /api/jobs/postings",
    "GET /api/jobs/postings/<int:job_id>",
    "GET /api/jobs/sectors",
    "GET /api/privacy",
    "POST /api/resume/read",
    "POST /api/resume/upload",
    "GET /api/sitemap.xml",
    # Signed by the email provider instead (test_webhook_routes.py).
    "POST /api/webhooks/resend",
    "GET /static/<path:filename>",
}


@pytest.fixture(autouse=True)
def no_rate_limits(monkeypatch):
    for limiter in app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)


def _routes():
    return {
        f"{method} {rule.rule}": rule
        for rule in app.url_map.iter_rules()
        for method in rule.methods - {"HEAD", "OPTIONS"}
    }


def _call(client, route, headers=None):
    method, path = route.split(" ", 1)
    return client.open(re.sub(r"<[^>]+>", "1", path), method=method, headers=headers)


def _headers(role, sector_id=1):
    claims = {"role": role, "name": "Matrix", "sector_id": sector_id}
    return {"Authorization": f"Bearer {create_access_token(identity='1', additional_claims=claims)}"}


def test_every_route_has_an_access_rule():
    assert set(_routes()) == set(ROUTES) | SIGNED_IN | PUBLIC


@pytest.mark.parametrize("route", ROUTES)
def test_route_is_open_to_exactly_the_listed_roles(route):
    permission = app.view_functions[_routes()[route].endpoint].required_permission
    assert {role for role in ROLES if role_can(role, permission)} == ROUTES[route]

    client = app.test_client()
    assert _call(client, route).status_code == 401
    with app.app_context():
        tokens = {role: _headers(role) for role in (*ROLES, "candidate", None)}
    for role, headers in tokens.items():
        if role in ROUTES[route]:
            continue
        response = _call(client, route, headers)
        assert (response.status_code, response.get_json()["message"]) == (403, DENIED), role


@pytest.mark.parametrize("route", sorted(SIGNED_IN))
def test_account_routes_need_a_token(route):
    assert _call(app.test_client(), route).status_code == 401


@pytest.mark.parametrize("permission", PERMISSIONS)
def test_the_decorator_lets_exactly_the_right_roles_through(permission):
    small_app = Flask("matrix")
    small_app.config["JWT_SECRET_KEY"] = "matrix-test-secret-key-of-enough-length"
    JWTManager(small_app)
    small_app.add_url_rule("/", view_func=permissions.require_permission(permission)(lambda: "in"))
    with small_app.app_context():
        tokens = {role: _headers(role) for role in ROLES}
        without_sector = {role: _headers(role, None) for role in ROLES}

    for role in ROLES:
        allowed = permission in ROLE_PERMISSIONS[role]
        client = small_app.test_client()
        assert client.get("/", headers=tokens[role]).status_code == (200 if allowed else 403)
        refused = not allowed or role in SECTOR_SCOPED_ROLES
        assert client.get("/", headers=without_sector[role]).status_code == (403 if refused else 200)


def test_admin_is_a_super_admin_without_admin_accounts():
    assert ROLE_PERMISSIONS["super_admin"] - ROLE_PERMISSIONS["admin"] == {"admins:manage"}
    assert ROLE_PERMISSIONS["admin"] < ROLE_PERMISSIONS["super_admin"]


def test_a_misspelled_permission_is_an_error():
    with pytest.raises(ValueError, match="Unknown permission"):
        permissions.require_permission("jobs:wriet")
    with pytest.raises(ValueError, match="Unknown permission"):
        role_can("admin", "jobs:wriet")


def test_every_permission_belongs_to_a_role_and_every_role_is_listed():
    assert set(ROLE_PERMISSIONS) == set(ROLES)
    assert set().union(*ROLE_PERMISSIONS.values()) == set(PERMISSIONS)


@pytest.mark.parametrize("role", (*ROLES, "candidate", None))
def test_socket_sign_in_accepts_only_roles_that_may_watch(monkeypatch, role):
    user = {"id": 1, "role": role, "sector_id": 1}
    monkeypatch.setattr(websocket_server, "_flask_app", app)
    monkeypatch.setattr(websocket_server, "get_session_user", lambda _id, _session: user)
    monkeypatch.setattr(websocket_server, "user_auth_version", lambda _user: None)
    with app.app_context():
        token = _headers(role)["Authorization"].split()[1]

    expected = (1, role) if role in ROLES else None
    assert websocket_server._verify_interviewer_jwt(token) == expected


def test_no_other_module_compares_role_names():
    names = "|".join(ROLES)
    pattern = re.compile(rf"""role[^\n]*(?:==|!=|\bin\b)\s*[({{\[]*\s*['"](?:{names})['"]""")
    backend = Path(permissions.__file__).parent
    found = [
        f"{path.name}: {line.strip()}"
        for path in backend.glob("*.py")
        for line in path.read_text(encoding="utf-8").splitlines()
        if pattern.search(line)
    ]
    # The last super admin rule is about that one role, not about access.
    assert all(entry.startswith("admin_users.py: ") and "super_admin" in entry for entry in found), found


def test_roles_document_matches_the_matrix():
    document = (Path(permissions.__file__).parents[1] / "docs" / "ROLES.md").read_text(encoding="utf-8")
    header = "| Permission | Allows | " + " | ".join(f"`{role}`" for role in ROLES) + " |"
    rows = [
        f"| `{permission}` | {meaning} | "
        + " | ".join("✅" if role_can(role, permission) else "❌" for role in ROLES) + " |"
        for permission, meaning in PERMISSIONS.items()
    ]
    expected = "\n".join([header, "|---|---|" + ":-:|" * len(ROLES), *rows])
    assert expected in document, f"Paste this table into docs/ROLES.md:\n{expected}"
