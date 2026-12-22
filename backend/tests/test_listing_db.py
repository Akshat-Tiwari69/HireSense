"""Every dashboard list pages, searches, filters and sorts on a real PostgreSQL (#85).

Skipped unless HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL
name a database with the current schema whose name ends in _ci or _test.
"""

import os
import re
import secrets
from urllib.parse import urlencode

import psycopg2
import pytest
from flask_jwt_extended import create_access_token

import admin_analytics
import admin_candidates
import admin_content
import admin_users
import candidate_db
import job_routes
import proctor_routes

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)
DOMAIN = "listing-test.invalid"

# who asks, path, spec
LISTS = {
    "users": ("admin", "/api/admin/users", admin_users.USERS),
    "candidates": ("admin", "/api/admin/candidates", admin_candidates.CANDIDATES),
    "missing": ("admin", "/api/admin/absence-of-details", admin_candidates.MISSING_DETAILS),
    "emails": ("admin", "/api/admin/email-logs", admin_analytics.EMAIL_LOGS),
    "banks": ("admin", "/api/admin/question-bank", admin_content.QUESTION_BANKS),
    "jobs": ("admin", "/api/jobs/postings", job_routes.JOB_POSTINGS),
    "pipeline": ("interviewer", "/api/interviewer/candidates", candidate_db.INTERVIEWER_CANDIDATES),
    "active": ("proctor", "/api/proctor/active-assessments", proctor_routes.ACTIVE_SESSIONS),
    "scheduled": ("proctor", "/api/proctor/scheduled-assessments", proctor_routes.SCHEDULED_SESSIONS),
    "completed": ("proctor", "/api/proctor/completed-assessments", proctor_routes.COMPLETED_SESSIONS),
    "flagged": ("proctor", "/api/proctor/violations/flagged", proctor_routes.FLAGGED_VIOLATIONS),
}


def _sql(query, params=()):
    connection = psycopg2.connect(OWNER_URL)
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall() if cursor.description else None
    finally:
        connection.close()


def _clean():
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM email_logs WHERE recipient_email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM job_descriptions WHERE department = %s", (DOMAIN,))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM sectors WHERE name LIKE %s", (f"%{DOMAIN}",))


@pytest.fixture
def world(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    monkeypatch.setenv("DATABASE_URL", APP_URL)
    monkeypatch.setenv("DEMO_MODE", "false")

    import app as app_module
    import db_config

    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    # The tokens below are made by hand, so they carry no account version.
    monkeypatch.setitem(app_module.app.config, "JWT_SKIP_USER_VERSION_CHECK", True)
    for limiter in app_module.app.extensions.get("limiter", ()):
        monkeypatch.setattr(limiter, "enabled", False)
    _clean()

    sectors = [
        _sql("INSERT INTO sectors (name) VALUES (%s) RETURNING id", (f"{label} {DOMAIN}",))[0][0]
        for label in ("One", "Two")
    ]
    users = {
        key: _sql(
            "INSERT INTO users (email, password_hash, role, name, sector_id) "
            "VALUES (%s, 'x', %s, %s, %s) RETURNING id",
            (f"{key}@{DOMAIN}", role, key, sector),
        )[0][0]
        for key, role, sector in (
            ("admin", "admin", None), ("interviewer", "interviewer", None),
            ("colleague", "interviewer", None), ("proctor", "proctor", None),
            ("other-proctor", "proctor", None), ("recruiter", "recruiter", sectors[0]),
        )
    }
    jobs = [
        _sql(
            "INSERT INTO job_descriptions (title, department, required_skills, sector_id, status) "
            "VALUES (%s, %s, 'Python', %s, %s) RETURNING id",
            (title, DOMAIN, sector, status),
        )[0][0]
        for title, sector, status in (
            ("Listing Engineer", sectors[0], "active"), ("Listing Analyst", sectors[1], "active"),
            ("Listing Draft", sectors[0], "draft"),
        )
    ]

    def candidate(name, *, job=0, status="applied", score=50):
        return _sql(
            "INSERT INTO candidates (name, email, phone, resume_path, match_score, status, "
            "sector_id, applied_job_id) VALUES (%s, %s, '0', '/dev/null', %s, %s, %s, %s) RETURNING id",
            (name, f"{secrets.token_hex(6)}@{DOMAIN}", score, status, sectors[job], jobs[job]),
        )[0][0]

    def session(candidate_id, *, interviewer="interviewer", proctor="proctor", status="scheduled",
                starts="1 hour"):
        """An assessment, started unless it is only scheduled."""
        schedule = _sql(
            "INSERT INTO scheduled_assessments (candidate_id, interviewer_id, proctor_id, "
            "scheduled_time, status, access_token_hash, job_id) SELECT c.id, %s, %s, "
            "now() + %s::interval, %s, %s, c.applied_job_id FROM candidates c WHERE c.id = %s RETURNING id",
            (users[interviewer], proctor and users[proctor], starts, status, secrets.token_hex(32),
             candidate_id),
        )[0][0]
        if status == "scheduled":
            return schedule
        return _sql(
            "INSERT INTO assessments (candidate_id, scheduled_assessment_id, status, started_at, "
            "completed_at) VALUES (%s, %s, %s, now(), CASE WHEN %s = 'completed' THEN now() END) "
            "RETURNING id",
            (candidate_id, schedule, status, status),
        )[0][0]

    def get(who, path, **params):
        headers = {}
        if who:
            role, sector = _sql("SELECT role, sector_id FROM users WHERE id = %s", (users[who],))[0]
            claims = {"role": role, **({"sector_id": sector} if sector else {})}
            with app_module.app.app_context():
                token = create_access_token(identity=str(users[who]), additional_claims=claims)
            headers = {"Authorization": f"Bearer {token}"}
        return app_module.app.test_client().get(f"{path}?{urlencode(params)}", headers=headers)

    def rows(name, who=None, **params):
        asks, path, _spec = LISTS[name]
        response = get(who or asks, path, **params)
        assert response.status_code == 200, response.get_json()
        body = response.get_json()
        assert body["total"] >= len(body["data"]) <= body["page_size"]
        return body

    yield {
        "get": get, "rows": rows, "candidate": candidate, "session": session,
        "users": users, "jobs": jobs, "sectors": sectors,
    }
    pool = db_config._connection_pool
    if pool is not None:
        pool.closeall()
    _clean()


@pytest.mark.parametrize("name", LISTS)
def test_every_search_filter_and_order_runs(world, name):
    who, path, spec = LISTS[name]
    session = world["session"]
    session(world["candidate"]("Active"), status="in_progress")
    session(world["candidate"]("Waiting"))
    done = session(world["candidate"]("Done", status="completed"), status="completed")
    _sql("INSERT INTO proctoring_violations (assessment_id, violation_type, severity) "
         "VALUES (%s, 'tab_switch', 'high')", (done,))

    for sort in spec.sorts:
        for order in ("asc", "desc"):
            world["rows"](name, sort=sort, order=order, q="listing")
    for filter_name, rule in spec.filters.items():
        for value in (rule if isinstance(rule, dict) else ("1",)):
            world["rows"](name, **{filter_name: value})
    for bad in ({"page_size": 101}, {"page": 0}, {"sort": "id;"}, {"order": "up"}):
        refused = world["get"](who, path, **bad)
        assert refused.status_code == 400, bad
        assert refused.get_json()["message"]
    assert world["rows"](name, page=9999)["data"] == []


def test_pages_hold_every_row_once_even_when_the_order_ties(world):
    # One statement, so all of them share a creation time.
    _sql(
        "INSERT INTO candidates (name, email, phone, resume_path, sector_id, applied_job_id) "
        "SELECT 'Paged Person', n || %s, '0', '/dev/null', %s, %s FROM generate_series(1, 23) n",
        (f"@{DOMAIN}", world["sectors"][0], world["jobs"][0]),
    )
    seen, page = [], 1
    while page:
        body = world["rows"]("candidates", q="paged person", page=page, page_size=10)
        assert body["total"] == 23
        seen += [row["id"] for row in body["data"]]
        page = body["next_cursor"]
    assert len(seen) == 23 and seen == sorted(set(seen), reverse=True)


def test_search_takes_wildcards_literally_and_finds_roles(world):
    world["candidate"]("50% Off")
    world["candidate"]("500 Off")
    assert [row["name"] for row in world["rows"]("candidates", q="50% off")["data"]] == ["50% Off"]
    world["candidate"]("Analyst Applicant", job=1)
    found = world["rows"]("candidates", q="listing ANALYST")["data"]
    assert [row["name"] for row in found] == ["Analyst Applicant"]


def test_the_pipeline_filters_by_the_status_it_shows_and_counts_everyone(world):
    candidate, session = world["candidate"], world["session"]
    applied = candidate("Applied", score=90)
    scheduled, no_show, running, completed, hired = (
        candidate(name, status=status, score=score) for name, status, score in (
            ("Scheduled", "under_review", 84), ("No show", "under_review", 70),
            ("Running", "under_review", 69), ("Completed", "completed", 85),
            ("Hired", "hired", 99),
        )
    )
    session(scheduled)
    session(no_show, starts="-3 hours")
    session(running, status="in_progress")
    session(completed, status="completed")
    session(hired, status="completed")
    session(candidate("Someone else's", status="under_review"), interviewer="colleague")

    def ids(**params):
        return {row["id"] for row in world["rows"]("pipeline", q=DOMAIN, **params)["data"]}

    assert ids() == {applied, scheduled, no_show, running, completed, hired}
    for status, expected in (
        ("applied", applied), ("scheduled", scheduled), ("expired", no_show),
        ("in_progress", running), ("completed", completed), ("hired", hired),
    ):
        assert ids(status=status) == {expected}, status
    assert ids(score="high") == {applied, completed, hired}
    assert ids(score="medium") == {scheduled, no_show}
    assert ids(score="low") == {running}
    body = world["rows"]("pipeline", q="no show")
    assert body["total"] == 1
    summary = body["summary"]
    assert summary["total"] >= 6 and summary["high_match"] >= 3
    assert (summary["scheduled"], summary["completed"], summary["hired"]) == (1, 1, 1)


def test_searching_and_filtering_never_widens_what_a_person_may_see(world):
    candidate, session = world["candidate"], world["session"]
    mine = candidate("Sector one")
    candidate("Sector two", job=1)
    assert [row["id"] for row in world["rows"]("pipeline", "recruiter", q="sector")["data"]] == [mine]
    assert world["rows"]("pipeline", "recruiter", job_id=world["jobs"][1])["data"] == []

    theirs = session(candidate("Watched", status="under_review"), proctor="other-proctor",
                     status="in_progress")
    free = session(candidate("Watched", status="under_review"), proctor=None, status="in_progress")
    assert [row["assessment_id"] for row in world["rows"]("active", q="watched")["data"]] == [free]
    assert theirs != free

    def titles(who, **params):
        return {row["title"] for row in world["rows"]("jobs", who, q="listing", **params)["data"]}

    assert titles("admin", status="all") == {"Listing Engineer", "Listing Analyst", "Listing Draft"}
    assert titles("recruiter", status="all") == {"Listing Engineer", "Listing Draft"}
    public = world["get"](None, "/api/jobs/postings", status="all", q="listing").get_json()["data"]
    assert {row["title"] for row in public} == {"Listing Engineer", "Listing Analyst"}
    assert world["get"](None, "/api/jobs/postings", status="draft", q="draft").get_json()["data"] == []


def test_blind_review_hides_who_applied_until_an_assessment_is_scheduled(world):
    _sql("UPDATE job_descriptions SET blind_review = TRUE WHERE id = %s", (world["jobs"][0],))
    hidden = world["candidate"]("Zubaida Listing", score=77)
    _sql(
        "UPDATE candidates SET phone = '9876512345', "
        "screening_breakdown = '{\"rule_score\": 77}' WHERE id = %s", (hidden,),
    )
    email = _sql("SELECT email FROM candidates WHERE id = %s", (hidden,))[0][0]
    # The same person's open application elsewhere must not say who this is.
    other = world["candidate"]("Zubaida Listing", job=1)
    _sql("UPDATE candidates SET email = %s WHERE id = %s", (email, other))
    _sql(
        "INSERT INTO candidate_job_matches (candidate_id, job_id, match_score) VALUES (%s, %s, 77)",
        (hidden, world["jobs"][0]),
    )
    secrets_of = ("Zubaida", email, "9876512345", "/dev/null")

    def seen(who, path, **params):
        response = world["get"](who, path, **params)
        assert response.status_code == 200, response.get_json()
        return response.get_data(as_text=True)

    details = f"/api/interviewer/candidates/{hidden}"
    matches = f"/api/jobs/postings/{world['jobs'][0]}/candidates"
    for path, params in (
        ("/api/interviewer/candidates", {"job_id": world["jobs"][0]}), (details, {}), (matches, {}),
    ):
        text = seen("recruiter", path, **params)
        assert f"Candidate #{hidden}" in text, path
        assert not [secret for secret in secrets_of if secret in text], path
    # Searching for a name or address does not confirm it either.
    for guess in ("zubaida", email):
        assert hidden not in [row["id"] for row in world["rows"]("pipeline", "recruiter", q=guess)["data"]]
    [row] = world["rows"]("pipeline", "recruiter", q=f"candidate #{hidden}")["data"]
    assert row["person_hidden"] is True and row["screening_breakdown"] == {"rule_score": 77}
    assert row["other_applications"] == []
    assert world["get"]("recruiter", f"{details}/resume").status_code == 403
    others = [row for row in world["rows"]("pipeline", job_id=world["jobs"][1])["data"] if row["id"] == other]
    assert others[0]["other_applications"] == []
    # Whoever manages applications still sees the person.
    assert "Zubaida" in seen("admin", "/api/admin/candidates", q="zubaida")
    assert "Zubaida" in seen("admin", matches)
    # Applicants are not told, nor how they will be tested and scored.
    for path in ("/api/jobs/postings", f"/api/jobs/postings/{world['jobs'][0]}"):
        text = seen(None, path)
        assert "blind_review" not in text and "assessment_settings" not in text
        assert "blind_review" in seen("admin", path)

    world["session"](hidden)
    assert "Zubaida" in seen("interviewer", details)
    assert "Zubaida" in seen("interviewer", "/api/interviewer/candidates", job_id=world["jobs"][0])
