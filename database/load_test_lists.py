"""Time every dashboard list on a database full of made-up records (#85).

Fills a test database with 10,000 candidates (and the jobs, assessments, violations
and emails that go with them), then asks the real API for the pages people open and
prints how long each took. Only for a database whose name ends in _ci or _test, which
it leaves filled: drop it afterwards.

Usage (repository root, on a database prepared with backend/scripts/run_migration.py):
    DATABASE_URL=postgresql://.../lists_test python database/load_test_lists.py
    ... --candidates 50000   # a bigger one
    ... --explain            # also print the query plan of anything slower than 50 ms
"""

import argparse
import logging
import os
import re
import statistics
import sys
import time
from pathlib import Path

import psycopg2

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["DEMO_MODE"] = "true"
os.environ["BACKGROUND_TASKS_ENABLED"] = "false"

SLOW_MS = 50
DOMAIN = "load-test.invalid"

SEED_SQL = (
    # 20 sectors, 60 staff (30 interviewers, 25 proctors, 5 admins) and a job per 50 candidates
    "INSERT INTO sectors (name) SELECT 'Load sector ' || n FROM generate_series(1, 20) n",
    f"""INSERT INTO users (email, password_hash, role, name, created_at)
        SELECT 'staff' || n || '@{DOMAIN}', 'x',
               CASE WHEN n <= 30 THEN 'interviewer' WHEN n <= 55 THEN 'proctor' ELSE 'admin' END,
               'Load Staff ' || n, now() - n * interval '1 day'
        FROM generate_series(1, 60) n""",
    """INSERT INTO job_descriptions (title, department, required_skills, description, sector_id,
                                     status, experience_level, created_at)
       SELECT (ARRAY['Backend','Frontend','Data','Platform','Mobile'])[1 + n % 5]
                  || ' Engineer ' || n,
              'Department ' || n % 12, '["Python", "SQL", "React"]', repeat('Role text. ', 200),
              (SELECT min(id) FROM sectors) + n % 20,
              CASE WHEN n % 7 = 0 THEN 'closed' ELSE 'active' END,
              (ARRAY['junior','mid','senior','lead'])[1 + n % 4], now() - n * interval '1 hour'
       FROM generate_series(1, %(candidates)s / 50) n""",
    f"""INSERT INTO candidates (name, email, phone, resume_path, parsed_skills, match_score, pros,
                                 cons, status, sector_id, applied_job_id, created_at)
        SELECT (ARRAY['Asha','Ravi','Meera','Karan','Priya','Dev','Anita'])[1 + n % 7]
                   || ' ' || (ARRAY['Sharma','Patel','Iyer','Khan','Das'])[1 + n % 5] || ' ' || n,
               'candidate' || n || '@{DOMAIN}', '0', 'load-test-' || n || '.pdf',
               '["Python", "SQL"]', n % 101, repeat('A strength. ', 20), repeat('A gap. ', 20),
               (ARRAY['applied','applied','pending','absence_of_details','under_review',
                      'completed','rejected','hired'])[1 + n % 8],
               j.sector_id, j.id, now() - n * interval '3 minutes'
        FROM generate_series(1, %(candidates)s) n
        JOIN job_descriptions j
          ON j.id = (SELECT min(id) FROM job_descriptions) + n % (%(candidates)s / 50)""",
    # Everyone past the first steps has an assessment with one of the interviewers and proctors.
    f"""INSERT INTO scheduled_assessments (candidate_id, interviewer_id, proctor_id, job_id,
                                            scheduled_time, status, access_token_hash, created_at)
        SELECT c.id, i.id, p.id, c.applied_job_id, now() + (c.id / 8 % 397 - 100) * interval '1 hour',
               CASE c.status WHEN 'under_review' THEN (ARRAY['scheduled','in_progress'])[1 + c.id / 8 % 2]
                    ELSE 'completed' END,
               encode(sha256(c.id::text::bytea), 'hex'), c.created_at
        FROM candidates c
        JOIN users i ON i.email = 'staff' || (1 + c.id / 8 % 30) || '@{DOMAIN}'
        JOIN users p ON p.email = 'staff' || (31 + c.id / 8 % 25) || '@{DOMAIN}'
        WHERE c.status IN ('under_review', 'completed', 'rejected', 'hired')""",
    """INSERT INTO assessments (candidate_id, job_id, scheduled_assessment_id, status,
                                technical_score, psychometric_score, started_at, completed_at)
       SELECT sa.candidate_id, sa.job_id, sa.id, sa.status, 70, 60, now() - interval '1 hour',
              CASE WHEN sa.status = 'completed' THEN now() - sa.id % 61 * interval '1 day' END
       FROM scheduled_assessments sa WHERE sa.status IN ('in_progress', 'completed')""",
    """INSERT INTO proctoring_violations (assessment_id, violation_type, severity, timestamp)
       SELECT a.id, 'tab_switch', (ARRAY['low','medium','high','critical'])[1 + n % 4],
              now() - a.id % 60 * interval '1 day'
       FROM assessments a, generate_series(1, 4) n""",
    """INSERT INTO email_logs (recipient_email, recipient_name, email_type, subject, status, sent_at)
       SELECT c.email, c.name, 'assessment_invitation', 'Your assessment for role ' || c.applied_job_id,
              CASE WHEN c.id % 20 = 0 THEN 'failed' ELSE 'sent' END,
              c.created_at + n * interval '1 minute'
       FROM candidates c, generate_series(1, 3) n""",
    "ANALYZE",
)

# (who asks, path)
REQUESTS = (
    ("admin", "/api/admin/candidates"),
    ("admin", "/api/admin/candidates?page={last}"),
    ("admin", "/api/admin/candidates?q=meera+khan"),
    ("admin", "/api/admin/candidates?status=hired&sort=match_score"),
    ("admin", "/api/admin/absence-of-details"),
    ("admin", "/api/admin/users"),
    ("admin", "/api/admin/email-logs"),
    ("admin", "/api/admin/email-logs?q=candidate77"),
    ("admin", "/api/admin/email-logs?status=failed"),
    ("admin", "/api/admin/question-bank"),
    ("admin", "/api/jobs/postings?status=all"),
    ("interviewer", "/api/interviewer/candidates"),
    ("interviewer", "/api/interviewer/candidates?page=20"),
    ("interviewer", "/api/interviewer/candidates?q=meera"),
    ("interviewer", "/api/interviewer/candidates?status=completed&sort=match_score"),
    ("proctor", "/api/proctor/active-assessments"),
    ("proctor", "/api/proctor/scheduled-assessments?days=90"),
    ("proctor", "/api/proctor/completed-assessments?days=365"),
    ("proctor", "/api/proctor/violations/flagged"),
    (None, "/api/jobs/postings"),
    (None, "/api/jobs/postings?q=backend"),
)


def seed(url, candidates):
    connection = psycopg2.connect(url)
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            name = cursor.fetchone()[0]
            if not re.search(r"_(ci|test)$", name):
                sys.exit(f"Refusing to fill {name!r}: use a database whose name ends in _ci or _test")
            cursor.execute("SELECT COUNT(*) FROM candidates")
            existing = cursor.fetchone()[0]
            if existing:
                print(f"{name} already holds {existing} candidates; timing the lists on those.")
                return existing
            for statement in SEED_SQL:
                # Only statements that name a parameter have %% signs to fill in.
                cursor.execute(statement.replace("% ", "%% ") if "%(" in statement else statement,
                               {"candidates": candidates} if "%(" in statement else None)
            return candidates
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--candidates", type=int, default=10_000)
    parser.add_argument("--explain", action="store_true")
    options = parser.parse_args()
    if options.candidates < 1000:
        parser.error("--candidates must be at least 1000")
    count = seed(os.environ["DATABASE_URL"], options.candidates)

    from flask_jwt_extended import create_access_token

    import listing
    from app import app

    app.config["JWT_SKIP_USER_VERSION_CHECK"] = True
    for limiter in app.extensions.get("limiter", ()):
        limiter.enabled = False
    logging.disable(logging.INFO)  # one line per request would hide the timings
    client = app.test_client()

    with psycopg2.connect(os.environ["DATABASE_URL"]) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT role, min(id) FROM users WHERE email LIKE %s GROUP BY role",
                       (f"%@{DOMAIN}",))
        staff = dict(cursor.fetchall())
    headers = {None: {}}
    with app.app_context():
        for role, user_id in staff.items():
            token = create_access_token(identity=str(user_id), additional_claims={"role": role})
            headers[role] = {"Authorization": f"Bearer {token}"}

    slowest = 0
    for role, path in REQUESTS:
        path = path.format(last=count // listing.DEFAULT_PAGE_SIZE)
        times = []
        for _attempt in range(6):
            started = time.perf_counter()
            response = client.get(path, headers=headers[role])
            times.append((time.perf_counter() - started) * 1000)
            if response.status_code != 200:
                sys.exit(f"{path} answered {response.status_code}: {response.get_data(as_text=True)}")
        body = response.get_json()
        typical = statistics.median(times[1:])  # the first request also warms the caches
        slowest = max(slowest, typical)
        print(f"{typical:7.1f} ms  {len(body['data']):3} of {body['total']:<6} "
              f"{len(response.data) / 1024:6.1f} KB  {path}")
        if options.explain and typical > SLOW_MS:
            explain(client, path, headers[role])
    print(f"Slowest: {slowest:.1f} ms")


def explain(client, path, headers):
    """Print the plan of each statement the request runs."""
    import listing

    original = listing.page_ids

    def explained(cursor, spec, query, **scope):
        class Recorder:
            def execute(self, sql, params=None):
                cursor.execute(f"EXPLAIN ANALYZE {sql}", params)
                for row in cursor.fetchall():
                    print("        ", next(iter(row.values())) if isinstance(row, dict) else row[0])
                cursor.execute(sql, params)

            def __getattr__(self, name):
                return getattr(cursor, name)
        return original(Recorder(), spec, query, **scope)

    modules = [module for module in list(sys.modules.values())
               if getattr(module, "page_ids", None) is original]
    for module in modules:
        module.page_ids = explained
    try:
        client.get(path, headers=headers)
    finally:
        for module in modules:
            module.page_ids = original


if __name__ == "__main__":
    main()
