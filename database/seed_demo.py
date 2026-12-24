"""
HireSense demo data seeder.

Adds demo staff accounts, open roles, and candidates at every hiring stage.
Existing (non-demo) staff accounts are never modified or removed. It drives the real API through Flask's test
client, so resume parsing, scoring, assessments, and decisions all run through
the application's own code paths.

Usage (repository root, backend environment configured as for the server):
    python database/seed_demo.py           # add the demo accounts and data; safe to
                                           # re-run, it resumes where a run stopped
    python database/seed_demo.py --reset   # delete ALL hiring data and demo accounts
                                           # (real staff accounts stay), then seed

--reset runs only where the environment says DEMO_MODE=true (the public demo), or
on a development or test database named with --yes-delete-everything <database>.

On a server, run it as the backend service user so resume files land in
UPLOAD_FOLDER. Pair the deployment with DEMO_MODE=true.
"""

import argparse
import io
import os
import re
import secrets
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
# What the environment itself says, before the line below changes it: only a
# deployment already marked as a demo may be reset without naming its database.
CONFIGURED_DEMO_MODE = os.environ.get("DEMO_MODE", "").strip().lower() == "true"
# Seeding sends invitations and decisions; record them, never email anyone.
os.environ["DEMO_MODE"] = "true"
# The seeder runs background tasks itself (settle_tasks), never in a runner thread.
os.environ["BACKGROUND_TASKS_ENABLED"] = "false"

from docx import Document  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

import audit_trail  # noqa: E402
from app import app  # noqa: E402
from assessment_db import ASSESSMENT_RULES_VERSION, get_assessment_questions  # noqa: E402
from background_tasks import run_pending_tasks  # noqa: E402
from db_config import db_connection  # noqa: E402
from demo_mode import DEMO_ACCOUNTS, DEMO_SECTORS  # noqa: E402
from interviewee_answers import _resolve_correct_answer  # noqa: E402
from privacy_settings import PRIVACY_NOTICE_VERSION  # noqa: E402
from storage_config import get_upload_root, get_upload_subdirectory  # noqa: E402

DEMO_EMAIL_SUFFIX = "@hiresense.demo"
# Deleted children-first so foreign keys never block the reset.
DEMO_TABLES = (
    "background_tasks", "audit_log", "email_logs", "custom_question_bank", "candidate_job_matches",
    "proctoring_verdicts", "proctoring_violations", "mcq_responses", "coding_submissions",
    "psychometric_responses", "assessments", "scheduled_assessments",
    "candidates", "job_descriptions",
)

# Every upload the app stores is either in one of these directories or in the
# upload root under a random id: "<uuid>_<name>".
UPLOAD_DIRECTORIES = ("question_banks", "violations")
STORED_UPLOAD_NAME = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}_.+")

RESETTABLE_ENVIRONMENTS = ("development", "test")

STAFF = {
    "admin": "Asha Verma",
    "interviewer": "Dev Malhotra",
    "proctor": "Ira Sen",
    "recruiter": "Kabir Shah",
}
# Recruiters work in one sector; the database refuses one without it.
STAFF_SECTORS = {"recruiter": "Engineering"}

JOBS = [
    {
        "title": "Senior Backend Engineer", "sector": "Engineering", "department": "Platform",
        "description": "Design and own the Flask and PostgreSQL services behind our hiring workflows.",
        "required_skills": ["Python", "Flask", "PostgreSQL", "REST APIs"],
        "preferred_skills": ["Docker", "Redis"],
        "min_experience": 4, "max_experience": 9, "experience_level": "senior",
        "work_mode": "Remote", "salary_range": "INR 28-40 LPA",
    },
    {
        "title": "Frontend Engineer", "sector": "Engineering", "department": "Product Engineering",
        "description": "Build accessible React interfaces used by recruiters every day.",
        "required_skills": ["React", "JavaScript", "TypeScript", "Tailwind CSS"],
        "preferred_skills": ["Vite", "Testing Library"],
        "min_experience": 2, "max_experience": 6, "experience_level": "mid",
        "work_mode": "Hybrid", "salary_range": "INR 16-26 LPA",
    },
    {
        "title": "Data Analyst", "sector": "Data Science", "department": "Analytics",
        "description": "Turn hiring-funnel data into dashboards and decisions.",
        "required_skills": ["SQL", "Python", "Tableau", "Statistics"],
        "preferred_skills": ["Power BI"],
        "min_experience": 0, "max_experience": 3, "experience_level": "junior",
        "work_mode": "On-Site", "salary_range": "INR 8-12 LPA",
    },
    {
        "title": "Product Designer", "sector": "Design", "department": "Design",
        "description": "Shape the end-to-end candidate and recruiter experience.",
        "required_skills": ["Figma", "User Research", "Prototyping", "Design Systems"],
        "preferred_skills": ["Accessibility"],
        "min_experience": 2, "max_experience": 7, "experience_level": "mid",
        "work_mode": "Hybrid", "salary_range": "INR 18-28 LPA",
    },
    {
        "title": "Sales Development Representative", "sector": "Sales", "department": "Growth",
        "description": "Open conversations with talent teams evaluating HireSense.",
        "required_skills": ["Salesforce", "Lead Generation", "Communication", "CRM"],
        "preferred_skills": ["Cold Calling"],
        "min_experience": 0, "max_experience": 3, "experience_level": "junior",
        "work_mode": "On-Site", "salary_range": "INR 6-9 LPA + incentives",
    },
]

# One entry per application. stage: applied | screen_reject | upcoming | completed
# | hired | no_hire. accuracy: share of assessment answers the candidate gets right.
# A person may apply for several roles (Rohan Mehta applies for two).
CANDIDATES = [
    ("Ananya Iyer", 0, ["Python", "Flask", "PostgreSQL", "REST APIs", "Docker", "Redis"], 6,
     "B.Tech Computer Science, IIT Madras", "hired", 0.9, []),
    ("Rohan Mehta", 0, ["Python", "Django", "PostgreSQL", "Docker"], 5,
     "B.E. Information Technology, Pune University", "completed", 0.7,
     [("tab_switch", "medium", "Switched to another browser tab"),
      ("copy_paste", "low", "Pasted text into an answer field")]),
    ("Kabir Singh", 0, ["Java", "Spring Boot", "MySQL"], 3,
     "B.Tech Electronics, VIT Vellore", "screen_reject", 0, []),
    ("Sara Thomas", 0, ["Python", "Flask", "REST APIs"], 4,
     "M.Sc Computer Science, Christ University", "applied", 0, []),
    ("Meera Nair", 1, ["React", "TypeScript", "JavaScript", "Tailwind CSS", "Vite"], 3,
     "B.Tech Computer Science, NIT Calicut", "completed", 0.85, []),
    ("Arjun Reddy", 1, ["React", "JavaScript", "CSS"], 2,
     "Bachelor of Computer Applications, Osmania University", "upcoming", 0, []),
    ("Liam Fernandes", 1, ["Angular", "JavaScript", "HTML"], 1,
     "B.Sc Information Technology, Mumbai University", "applied", 0, []),
    ("Priya Das", 2, ["SQL", "Python", "Tableau", "Statistics", "Excel"], 1,
     "B.Sc Statistics, Presidency University", "no_hire", 0.35,
     [("tab_switch", "medium", "Switched to another browser tab"),
      ("tab_switch", "medium", "Switched to another browser tab"),
      ("multiple_faces", "high", "A second face was detected on camera"),
      ("no_face", "medium", "No face detected for 12 seconds")]),
    ("Vikram Joshi", 2, ["SQL", "Excel", "Power BI"], 2,
     "MBA Business Analytics, NMIMS", "applied", 0, []),
    ("Zoya Khan", 3, ["Figma", "Prototyping", "User Research", "Design Systems"], 4,
     "Bachelor of Design, NID Ahmedabad", "upcoming", 0, []),
    ("Neha Kulkarni", 3, ["Figma", "Illustrator"], 1,
     "Bachelor of Fine Arts, JJ School of Art", "applied", 0, []),
    ("Aditya Rao", 4, ["CRM", "Communication", "Lead Generation"], 1,
     "Bachelor of Commerce, Delhi University", "applied", 0, []),
    ("Rohan Mehta", 2, ["Python", "SQL", "PostgreSQL", "Statistics"], 5,
     "B.E. Information Technology, Pune University", "applied", 0, []),
]

# The proctor's verdict on sessions that raised integrity events, by (name, job),
# recorded before any hiring decision, as the API requires.
PROCTOR_VERDICTS = {
    ("Rohan Mehta", 0): (
        "clear",
        "The tab switch lasted a few seconds and the paste was a short variable name. "
        "Nothing to follow up.",
    ),
    ("Priya Das", 2): (
        "integrity_concern",
        "A second person sat beside the candidate for about a minute during the "
        "multiple-choice section, and the candidate looked away from the screen to talk to them.",
    ),
}


class Api:
    def __init__(self, client):
        self.client = client

    def call(self, method, path, token=None, expect=(200, 201), headers=None, **kwargs):
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        response = getattr(self.client, method)(path, headers=headers, **kwargs)
        if response.status_code not in expect:
            raise SystemExit(f"{method.upper()} {path} -> {response.status_code}: {response.get_data(as_text=True)[:300]}")
        return (response.get_json(silent=True) or {}).get("data")

    def demo_token(self, role):
        return self.call("post", "/api/auth/demo-login", json={"role": role})["access_token"]


def upload_entry(stored_path):
    """The upload-directory entry a stored path names, or None if it lives anywhere else.

    Imported rows can carry paths from other machines. Only the parent directory is
    resolved, so a symlink is judged by where it sits, never by where it points.
    """
    if not isinstance(stored_path, str) or not stored_path.strip():
        return None
    root = get_upload_root()
    path = Path(stored_path.removeprefix("/uploads/"))  # screenshots are stored as /uploads/...
    if not path.is_absolute():
        path = root / path
    try:
        entry = path.parent.resolve() / path.name
    except (OSError, RuntimeError):  # unreadable directory or symlink loop
        return None
    return entry if root in entry.parents else None


def leftover_uploads():
    """Uploads still on disk after the rows that named them are gone.

    A question bank that was never read, or a file whose removal failed once,
    has no row naming it, so only the directory itself shows it. Anything the
    app would not have named itself is left alone.
    """
    root = get_upload_root()
    entries = [entry for entry in root.glob("*") if STORED_UPLOAD_NAME.fullmatch(entry.name)]
    for name in UPLOAD_DIRECTORIES:
        directory = root / name
        if not directory.is_symlink():
            entries.extend(directory.glob("*"))
    return [entry for entry in entries if entry.is_symlink() or entry.is_file()]


def refuse_unsafe_reset(confirmed_database):
    """Stop unless this database is a demo, or a named development or test one.

    The reset deletes every candidate, job and assessment, and nothing brings
    them back but a backup.
    """
    if CONFIGURED_DEMO_MODE:
        return
    environment = os.environ.get("APP_ENV", "production").strip().lower()
    if environment not in RESETTABLE_ENVIRONMENTS:
        raise SystemExit(
            "Refusing to reset: this is not a demo. --reset deletes every candidate, job and "
            "assessment, so it needs DEMO_MODE=true in the environment, or APP_ENV set to "
            f"{' or '.join(RESETTABLE_ENVIRONMENTS)} (it is {environment!r})."
        )
    database = existing_row("SELECT current_database()", ())[0]
    if confirmed_database == database:
        return
    print(f"The reset would delete these rows from the database {database!r}:")
    for table in DEMO_TABLES:
        print(f"  {table:<24} {existing_row(f'SELECT COUNT(*) FROM {table}', ())[0]}")  # noqa: S608
    raise SystemExit(f"Nothing was deleted. To go ahead, add: --yes-delete-everything {database}")


def reset(confirmed_database=None):
    refuse_unsafe_reset(confirmed_database)
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT resume_path FROM candidates "
            "UNION SELECT screenshot_path FROM proctoring_violations "
            "UNION SELECT file_path FROM custom_question_bank"
        )
        stored_paths = [row[0] for row in cursor.fetchall()]
        deleted = {}
        for table in DEMO_TABLES:
            cursor.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
            deleted[table] = cursor.rowcount
        cursor.execute("DELETE FROM users WHERE email LIKE %s", (f"%{DEMO_EMAIL_SUFFIX}",))
        deleted["demo_accounts"] = cursor.rowcount
        # Sectors that visitors added; one that real staff belong to stays.
        cursor.execute(
            "DELETE FROM sectors s WHERE NOT (s.name = ANY(%s)) "
            "AND NOT EXISTS (SELECT 1 FROM users u WHERE u.sector_id = s.id)",
            (list(DEMO_SECTORS),),
        )
        deleted["added_sectors"] = cursor.rowcount
        # The reset empties the audit trail with everything else; this entry says so.
        audit_trail.record(cursor, "demo_reset", details={"deleted_rows": deleted})
        conn.commit()
    # The rows are gone, so file cleanup is best effort: a bad path must never stop the reseed.
    removed = 0
    entries = set(filter(None, map(upload_entry, stored_paths)))
    if CONFIGURED_DEMO_MODE:
        # Two development databases may share one upload directory; a demo has its own.
        entries.update(leftover_uploads())
    for entry in entries:
        try:
            entry.unlink()
            removed += 1
        except FileNotFoundError:
            pass  # retention or an erasure already removed it
        except OSError as error:
            print(f"  could not remove {entry.name}: {error.strerror}")
    # Archives and unpacked resumes of bulk uploads that had not finished: their tasks are gone.
    shutil.rmtree(get_upload_subdirectory("bulk"), ignore_errors=True)
    print(f"Reset: removed hiring data, demo accounts, and {removed} uploaded files.")


def create_staff():
    with db_connection() as conn:
        cursor = conn.cursor()
        for role, email in DEMO_ACCOUNTS.items():
            sector_id = None
            if role in STAFF_SECTORS:
                cursor.execute("SELECT id FROM sectors WHERE name = %s", (STAFF_SECTORS[role],))
                row = cursor.fetchone()
                if row is None:
                    raise SystemExit(f"The demo {role} needs the {STAFF_SECTORS[role]} sector.")
                sector_id = row[0]
            # Demo accounts sign in through /api/auth/demo-login; nobody knows this password.
            cursor.execute(
                "INSERT INTO users (email, password_hash, role, name, sector_id) "
                "SELECT %s, %s, %s, %s, %s WHERE NOT EXISTS (SELECT 1 FROM users WHERE email = %s)",
                (
                    email, generate_password_hash(secrets.token_urlsafe(32)), role, STAFF[role],
                    sector_id, email,
                ),
            )
        conn.commit()


def resume_docx(name, email, skills, years, education, job_title):
    document = Document()
    for line in (
        name,
        f"{email} | +91 98{secrets.randbelow(10**8):08d}",
        f"Applying for {job_title}",
        f"Skills: {', '.join(skills)}",
        f"Experience: {years} years of professional experience",
        education,
    ):
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    buffer.seek(0)
    return buffer


def take_assessment(api, access_token, accuracy, violations):
    headers = {"X-Assessment-Token": access_token}
    assessment_id = api.call(
        "post", "/api/interviewee/assessment/start", headers=headers,
        json={"rules_version": ASSESSMENT_RULES_VERSION},
    )["assessment_id"]
    questions = get_assessment_questions(assessment_id)
    letters = ("A", "B", "C", "D")

    mcqs = questions.get("mcq_questions", [])
    for index, question in enumerate(mcqs):
        correct = _resolve_correct_answer(int(question["id"]), mcqs)
        right = index < round(accuracy * len(mcqs))
        answer = correct if right else letters[(letters.index(correct) + 1) % 4]
        api.call("post", f"/api/interviewee/assessment/{assessment_id}/submit-answer", headers=headers,
                 json={"type": "mcq", "questionId": question["id"], "answer": answer, "timeSpent": 40 + index * 7})

    scenarios = questions.get("psychometric_scenarios", [])
    for index, scenario in enumerate(scenarios):
        optimal = int(scenario["optimal_choice"])
        right = index < round(accuracy * len(scenarios))
        choice = optimal if right else (optimal + 1) % len(scenario["options"])
        api.call("post", f"/api/interviewee/assessment/{assessment_id}/submit-answer", headers=headers,
                 json={"type": "psychometric", "questionId": scenario["id"], "selectedOption": choice})

    for violation_type, severity, description in violations:
        api.call("post", f"/api/interviewee/assessment/{assessment_id}/violation", headers=headers,
                 json={"violation_type": violation_type, "severity": severity, "description": description})

    api.call("post", f"/api/interviewee/assessment/{assessment_id}/complete", headers=headers)
    return assessment_id


def existing_row(query, params):
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        return cursor.fetchone()


def settle_tasks(timeout=300):
    """Run due background tasks here, then wait for any the running app took.

    Resume analysis and question sets are background tasks (#73), and later
    steps need their results. The nightly reset stops the API, but a first seed
    may run beside it, and then its worker can claim a task first.
    """
    deadline = time.monotonic() + timeout
    while True:
        run_pending_tasks()
        busy = existing_row(
            "SELECT COUNT(*) FROM background_tasks "
            "WHERE status = 'running' OR (status = 'queued' AND run_after <= now())",
            (),
        )[0]
        if not busy:
            return
        if time.monotonic() > deadline:
            raise SystemExit(f"{busy} background tasks did not finish within {timeout} seconds.")
        time.sleep(1)


def seed():
    for limiter in app.extensions.get("limiter", ()):
        limiter.enabled = False  # seeding is a burst of legitimate requests
    api = Api(app.test_client())
    create_staff()
    admin, interviewer, proctor = (api.demo_token(role) for role in ("admin", "interviewer", "proctor"))

    sectors = {sector["name"]: sector["id"] for sector in api.call("get", "/api/jobs/sectors")}
    job_ids = []
    for job in JOBS:
        existing = existing_row(
            "SELECT jd.id FROM job_descriptions jd JOIN users u ON u.id = jd.created_by "
            "WHERE u.email = %s AND jd.title = %s",
            (DEMO_ACCOUNTS["admin"], job["title"]),
        )
        if existing:
            job_ids.append(existing[0])
            continue
        payload = {key: value for key, value in job.items() if key != "sector"}
        payload["sector_id"] = sectors.get(job["sector"])
        job_ids.append(api.call("post", "/api/jobs/postings", token=admin, json=payload)["id"])

    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(
        hour=5, minute=0, second=0, microsecond=0)  # 10:30 IST
    for index, (name, job_index, skills, years, education, stage, accuracy, violations) in enumerate(CANDIDATES):
        email = f"{name.lower().replace(' ', '.')}@example.com"
        existing = existing_row(
            "SELECT id, status FROM candidates WHERE LOWER(email) = %s AND applied_job_id = %s",
            (email, job_ids[job_index]),
        )
        if existing and (existing[1] != "applied" or stage == "applied"):
            print(f"  {'(done)':<13} {name}")
            continue  # an earlier run already took this candidate to its stage
        if existing:
            candidate_id = existing[0]
        else:
            resume = resume_docx(name, email, skills, years, education, JOBS[job_index]["title"])
            candidate_id = api.call("post", "/api/resume/upload", data={
                "file": (resume, f"{name.replace(' ', '_')}_Resume.docx"),
                "job_id": str(job_ids[job_index]), "name": name, "email": email,
                "privacy_notice_version": PRIVACY_NOTICE_VERSION,
            }, content_type="multipart/form-data")["candidate_id"]
        settle_tasks()  # the resume analysis

        if stage == "screen_reject":
            api.call("post", f"/api/interviewer/candidates/{candidate_id}/reject", token=interviewer,
                     json={"reason": "Core backend stack does not match the role requirements."})
        elif stage == "upcoming":
            schedule = api.call("post", f"/api/interviewer/candidates/{candidate_id}/schedule", token=interviewer,
                                json={"scheduled_time": (tomorrow + timedelta(hours=index % 3)).isoformat(),
                                      "is_technical_role": False})
            api.call("post", "/api/proctor/assign-assessment", token=proctor,
                     json={"scheduled_assessment_id": schedule["scheduled_assessment_id"]})
            settle_tasks()  # the question set
        elif stage in {"completed", "hired", "no_hire"}:
            schedule = api.call("post", f"/api/interviewer/candidates/{candidate_id}/schedule", token=interviewer,
                                json={"scheduled_time": (datetime.now(timezone.utc)
                                                         + timedelta(minutes=1)).isoformat(),
                                      "is_technical_role": False})
            api.call("post", "/api/proctor/assign-assessment", token=proctor,
                     json={"scheduled_assessment_id": schedule["scheduled_assessment_id"]})
            settle_tasks()
            access_token = schedule["assessment_link"].split("#token=", 1)[1]
            assessment_id = take_assessment(api, access_token, accuracy, violations)
            if (name, job_index) in PROCTOR_VERDICTS:
                verdict, notes = PROCTOR_VERDICTS[(name, job_index)]
                api.call("put", f"/api/proctor/assessments/{assessment_id}/verdict", token=proctor,
                         json={"verdict": verdict, "notes": notes})
            if stage != "completed":
                api.call("post", f"/api/interviewer/assessments/{assessment_id}/final-decision", token=interviewer,
                         json={"decision": "hire" if stage == "hired" else "no-hire",
                               "rationale": ("Strong system design and clear communication." if stage == "hired"
                                             else "Assessment results and integrity flags do not support an offer.")})
        print(f"  {stage:<13} {name}")

    people = len({name for name, *_rest in CANDIDATES})
    print(f"\nSeeded {len(JOBS)} roles and {len(CANDIDATES)} applications from {people} people.")
    print("Open /login on a DEMO_MODE=true deployment and pick a role.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="delete existing demo data before seeding")
    parser.add_argument(
        "--yes-delete-everything", metavar="DATABASE",
        help="outside a demo deployment, confirm --reset by naming the database",
    )
    options = parser.parse_args()
    if options.reset:
        reset(options.yes_delete_everything)
    seed()
