"""The audit trail's recorder and reader (#71), without a database.

tests/test_audit_trail_db.py checks, against PostgreSQL, that each privileged
action writes exactly one entry.
"""

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from flask import Flask
from werkzeug.datastructures import MultiDict

import admin_audit
import audit_trail
from app import app as hiresense_app


BACKEND = Path(__file__).resolve().parents[1]


class RecordingCursor:
    def __init__(self, rows=()):
        self.executions = []
        self.rows = list(rows)

    def execute(self, query, params=None):
        self.executions.append((" ".join(str(query).split()), params))

    def fetchall(self):
        return self.rows


def test_secrets_are_dropped_at_any_depth_but_a_changed_marker_stays():
    details = {
        "password": "hunter2",
        "new_password_hash": "pbkdf2:abc",
        "access_token": "t0k3n",
        "nested": [{"api_key": "sk-1", "job_id": 4}, {"Authorization": "Bearer x"}],
        "changes": {"password": audit_trail.CHANGED, "role": {"from": "a", "to": "b"}},
        "amount": Decimal("2.50"),
        "at": datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc),
    }

    assert audit_trail.scrub(details) == {
        "nested": [{"job_id": 4}, {}],
        "changes": {"password": "changed", "role": {"from": "a", "to": "b"}},
        "amount": 2.5,
        "at": "2026-12-16T05:00:00+00:00",
    }


def test_changes_lists_only_what_changed_and_hides_what_it_must():
    before = {"status": "applied", "score": Decimal("85.00"), "email": "a@example.test", "notes": None}
    after = {"status": "rejected", "score": 85, "email": "b@example.test", "notes": None}

    assert audit_trail.changes(before, after, hidden=("email",)) == {
        "status": {"from": "applied", "to": "rejected"},
        "email": "changed",
    }
    assert audit_trail.changes({"status": "applied"}, {"status": "applied"}) == {}
    # A field the row did not have before counts as changed from nothing.
    assert audit_trail.changes({}, {"sector_id": 3}) == {"sector_id": {"from": None, "to": 3}}


def test_an_entry_takes_the_requests_address_and_browser():
    app = Flask(__name__)
    cursor = RecordingCursor()
    agent = "Mozilla/5.0 " + "x" * 400
    with app.test_request_context(
        "/", headers={"User-Agent": agent}, environ_base={"REMOTE_ADDR": "203.0.113.7"}
    ):
        audit_trail.record(
            cursor, "update_user", entity_type="user", entity_id="12", actor_id="3",
            details={"token": "secret"}, changes={"name": {"from": "A", "to": "B"}},
        )

    ((sql, params),) = cursor.executions
    assert "INSERT INTO audit_log" in sql
    assert "(SELECT email FROM users WHERE id = %s)" in sql
    assert params[:5] == (3, 3, "update_user", "user", 12)
    assert params[6] == "203.0.113.7"
    stored = json.loads(params[5])
    assert stored == {
        "changes": {"name": {"from": "A", "to": "B"}},
        "user_agent": agent[:audit_trail.MAX_USER_AGENT],
    }


def test_outside_a_request_an_entry_uses_what_the_caller_passes():
    cursor = RecordingCursor()

    audit_trail.record(cursor, "void_assessment", entity_type="assessment", entity_id=5)
    audit_trail.record(cursor, "match_candidate", actor_id=4, ip_address="198.51.100.2")

    assert cursor.executions[0][1] == (None, None, "void_assessment", "assessment", 5, None, None)
    assert cursor.executions[1][1][0] == 4 and cursor.executions[1][1][6] == "198.51.100.2"


def _sql_statements_in(path):
    return " ".join(path.read_text().split())


_CHANGES_AN_ENTRY = re.compile(
    r"\b(UPDATE\s+audit_log|DELETE\s+FROM\s+audit_log|TRUNCATE\s+(TABLE\s+)?audit_log)\b", re.IGNORECASE
)


def test_no_backend_code_changes_or_removes_an_audit_entry():
    offenders = []
    for path in sorted(BACKEND.rglob("*.py")):
        if "tests" in path.parts or "__pycache__" in path.parts:
            continue
        if path == BACKEND / "audit_trail.py":
            continue  # its one UPDATE is checked below
        if _CHANGES_AN_ENTRY.search(_sql_statements_in(path)):
            offenders.append(path.name)
    assert offenders == []


def test_erasing_a_candidate_clears_only_the_network_details_of_their_own_entries():
    text = _sql_statements_in(BACKEND / "audit_trail.py")
    assert [match.group(0) for match in _CHANGES_AN_ENTRY.finditer(text)] == ["UPDATE audit_log"]
    (assignments,) = re.findall(r"UPDATE audit_log SET (.*?) WHERE", text)
    assert assignments == "ip_address = NULL, details = details - 'user_agent'"
    assert "WHERE details->>'actor' = 'candidate'" in text

    cursor = RecordingCursor()
    cursor.rowcount = 2
    assert audit_trail.forget_candidate_network_details(
        cursor, candidate_ids=(3, 4), assessment_ids=()
    ) == 2
    assert cursor.executions[0][1] == ([3, 4], [])


def test_the_audit_routes_only_read():
    methods = {
        rule.rule: rule.methods - {"HEAD", "OPTIONS"}
        for rule in hiresense_app.url_map.iter_rules()
        if "audit" in rule.rule
    }
    assert methods == {"/api/admin/audit-log": {"GET"}, "/api/jobs/audit-log": {"GET"}}


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"limit": "0"}, "limit must be at least 1"),
        ({"limit": "201"}, "limit must be between 1 and 200"),
        ({"before": "ten"}, "before must be a whole number"),
        ({"entity_id": "-1"}, "entity_id must be at least 1"),
        ({"since": "2026-12-16T00:00:00"}, "since must be an ISO datetime with a UTC offset"),
        ({"since": "2026-12-17T00:00:00Z", "until": "2026-12-16T00:00:00Z"},
         "since must be before until"),
        ({"action": "x" * 201}, "action is too long"),
    ],
)
def test_bad_filters_are_refused(args, message):
    with pytest.raises(admin_audit.AuditQueryError, match=re.escape(message)):
        admin_audit.parse_query(MultiDict(args))


def test_filters_become_parameters_and_the_page_knows_whats_next():
    query = admin_audit.parse_query(MultiDict({
        "actor": "50%_off", "action": "create_user", "entity_type": "user", "entity_id": "9",
        "since": "2026-12-16T00:00:00+05:30", "until": "2026-12-17T00:00:00+05:30",
        "before": "500", "limit": "2",
    }))
    created = datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc)
    rows = [
        {"id": id_, "created_at": created, "user_id": 1, "user_email": "a@example.test",
         "action": "create_user", "entity_type": "user", "entity_id": 9,
         "details": {"user_agent": "Firefox", "role": "admin"} if id_ == 30 else None,
         "ip_address": "203.0.113.1"}
        for id_ in (30, 20, 10)
    ]
    cursor = RecordingCursor(rows)

    entries, next_before = admin_audit.fetch_entries(cursor, query)

    ((sql, params),) = cursor.executions
    assert ("WHERE user_email ILIKE %s AND action = %s AND entity_type = %s AND entity_id = %s "
            "AND created_at >= %s AND created_at < %s AND id < %s") in sql
    assert params[0] == "%50\\%\\_off%"
    assert params[1:4] == ("create_user", "user", 9)
    assert params[4] == datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc)
    assert params[-2:] == (500, 3)  # one more than the page, to know if there is another
    assert [entry["id"] for entry in entries] == [30, 20] and next_before == 20
    assert entries[0]["user_agent"] == "Firefox" and entries[0]["details"] == {"role": "admin"}
    assert entries[1]["details"] is None and entries[1]["user_agent"] is None
    assert entries[0]["created_at"] == "2026-12-16T03:00:00+00:00"
