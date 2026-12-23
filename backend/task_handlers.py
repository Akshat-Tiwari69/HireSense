"""Background task handlers (issue #73): the slow work that requests queue.

Each handler gets a background_tasks.Task and returns a JSON-able result for
whoever polls the task. Handlers must be safe to run again: a task is retried
after a failure, and run again when its worker stopped mid-way.

Raising PermanentTaskError fails the task with a message for people,
RetryableTaskError retries it later with one, and TaskCancelled ends it when
there is nothing left to do. Anything else is retried, then shown as an
unexpected error.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import uuid
import zipfile
import zlib
from pathlib import Path

from ai_provider import AIUnavailable
from admin_content import (
    enhance_text,
    extract_resume_zip,
    parse_questions_from_text,
    read_question_bank_text,
)
from assessment_db import schedule_question_state, store_prepared_questions
from assessment_reminders import REMINDERS, reminder_details
from assessment_questions import generate_assessment_questions, section_outline
from background_tasks import (
    PermanentTaskError,
    RetryableTaskError,
    TaskCancelled,
    enqueue,
    handler,
    wake,
)
from candidate_db import (
    DuplicateApplicationError,
    find_application_by_resume,
    get_application_for_job,
    get_candidate_by_id,
    insert_candidate_application,
    record_application_analysis,
)
from assessment_settings import stored_settings
from db_config import db_connection
from document_text import DocumentTextError
from email_service import send_application_received, send_assessment_reminder
from psycopg2.extras import Json
from public_errors import public_message
from resume_screening import NO_REQUIREMENTS, job_requirements, screen_resume
from storage_config import get_upload_root, get_upload_subdirectory, is_within_upload_root

logger = logging.getLogger(__name__)

# Reasons a document read may succeed on a later try (document_text reasons).
_PASSING_READ_PROBLEMS = {"busy", "failed", "too_slow"}
_EMAIL_RE = re.compile(
    r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?"
    r"(\.[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?)*\.[a-zA-Z]{2,}$"
)
NO_TEXT_REASONING = "Resume text could not be extracted; manual review required."
GONE_FILE_MESSAGE = "The uploaded file is no longer available. Upload it again."


def _read_problem(error: DocumentTextError) -> Exception:
    if error.reason in _PASSING_READ_PROBLEMS:
        return RetryableTaskError(str(error))
    return PermanentTaskError(str(error))


def _lines(value):
    if isinstance(value, (list, tuple)):
        return "\n".join(str(item) for item in value)
    return value or None


# --------------------------------------------------------------------------
# Applications from the public form
# --------------------------------------------------------------------------


@handler("resume_analysis")
def analyse_application(task):
    """Read an application's resume, analyse it for its job and save the scores."""
    candidate = get_candidate_by_id(task.subject_id)
    if not candidate:
        raise TaskCancelled("The application was deleted.")
    resume_path = candidate.get("resume_path")
    if not resume_path or not os.path.isfile(resume_path):
        raise PermanentTaskError("The resume file is missing.")
    if not is_within_upload_root(resume_path):
        raise PermanentTaskError("The resume file is outside the upload folder.")

    requirements = job_requirements(candidate.get("applied_job_id")) or NO_REQUIREMENTS
    try:
        screening = screen_resume(resume_path, requirements, names=(candidate.get("name"),))
    except DocumentTextError as error:
        raise _read_problem(error) from error

    parsed, analysis = screening["parsed"], screening["analysis"]
    if screening["text_found"]:
        reasoning = analysis.get("overall_assessment", "")
        pros, cons = analysis.get("pros"), analysis.get("cons")
    else:
        reasoning, pros, cons = NO_TEXT_REASONING, None, None
    if not record_application_analysis(
        task.subject_id,
        parsed,
        reasoning,
        _lines(pros),
        _lines(cons),
        fill_name=bool(task.payload.get("fill_name")),
    ):
        raise TaskCancelled("The application was deleted.")
    if task.payload.get("suggest_roles"):
        # The applicant left the role to the team, so its suggestions come first.
        enqueue("candidate_match", subject=("candidate", task.subject_id))
    return {
        "match_score": parsed.get("match_score"),
        "recommendation": analysis.get("recommendation") if analysis else None,
        "text_found": screening["text_found"],
    }


# --------------------------------------------------------------------------
# Emails nobody waits for
# --------------------------------------------------------------------------

NOT_SENT_MESSAGE = "The email could not be delivered. The email log says why."


@handler("application_email")
def confirm_application(task):
    """Tell an applicant that their application arrived."""
    candidate = get_candidate_by_id(task.subject_id)
    if not candidate:
        raise TaskCancelled("The application was deleted.")
    sent = send_application_received(
        candidate["email"],
        # A name guessed from the address or resume is not used to greet someone.
        candidate["name"] if task.payload.get("name_given") else None,
        candidate.get("applied_job_title"),
    )
    if not sent:
        raise RetryableTaskError(NOT_SENT_MESSAGE)


@handler("assessment_reminder")
def remind_candidate(task):
    """Remind a candidate of their assessment, unless it started, moved or was cancelled."""
    details = reminder_details(task.subject_id, task.payload["scheduled_time"])
    if details is None:
        raise TaskCancelled("The assessment started, moved or was cancelled.")
    email, name, scheduled_time, time_zone, job_title, settings = details
    sent = send_assessment_reminder(
        email, name, scheduled_time, REMINDERS[task.payload["hours"]][1],
        time_zone=time_zone, job_title=job_title,
        duration_minutes=stored_settings(settings)["duration_minutes"],
    )
    if not sent:
        raise RetryableTaskError(NOT_SENT_MESSAGE)


# --------------------------------------------------------------------------
# Bulk upload: one parent task per archive, one task per resume in it
# --------------------------------------------------------------------------


def _staging_dir(task_id) -> Path:
    return get_upload_subdirectory("bulk", f"task-{int(task_id)}", create=False)


def _child_count(task_id) -> int:
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM background_tasks WHERE parent_id = %s", (task_id,))
        return cursor.fetchone()[0]


def _discard_bulk_upload(task):
    """Delete the archive and, unless resumes were queued from it, its unpacked files."""
    archive = task.payload.get("archive")
    if archive and is_within_upload_root(archive):
        Path(archive).unlink(missing_ok=True)
    if _child_count(task.id) == 0:
        shutil.rmtree(_staging_dir(task.id), ignore_errors=True)


@handler("bulk_upload", cleanup=_discard_bulk_upload)
def unpack_bulk_upload(task):
    """Unpack the archive and queue a resume_import task for each resume in it."""
    payload = task.payload
    already_queued = _child_count(task.id)
    if already_queued:
        return {"total": already_queued, "job": payload.get("job")}

    requirements = job_requirements(payload.get("job_id"))
    if requirements is None:
        raise PermanentTaskError("The selected role was deleted.")
    job = {"id": requirements["id"], "title": requirements["title"]}
    archive = payload.get("archive")
    if not archive or not os.path.isfile(archive) or not is_within_upload_root(archive):
        raise PermanentTaskError(GONE_FILE_MESSAGE)

    staging = _staging_dir(task.id)
    shutil.rmtree(staging, ignore_errors=True)  # a half-finished earlier attempt
    staging.mkdir(parents=True)
    try:
        extracted = extract_resume_zip(archive, str(staging))
    except ValueError as error:
        raise PermanentTaskError(public_message(error)) from error
    except (zipfile.BadZipFile, zlib.error, EOFError) as error:
        raise PermanentTaskError("The archive is damaged and could not be unpacked.") from error
    if not extracted:
        raise PermanentTaskError("No PDF or DOCX files found in the archive.")

    with db_connection() as conn:
        cursor = conn.cursor()
        for path, display_name in extracted:
            enqueue(
                "resume_import",
                payload={"path": path, "filename": display_name, "job_id": job["id"]},
                parent_id=task.id,
                created_by=task.created_by,
                cursor=cursor,
            )
        conn.commit()
    wake()
    Path(archive).unlink(missing_ok=True)
    logger.info("[BULK] Task %s queued %s resume(s)", task.id, len(extracted))
    return {"total": len(extracted), "job": job}


def _remove_staging_if_empty(staged: Path) -> None:
    try:
        staged.parent.rmdir()
    except OSError:
        pass  # other resumes of the upload are still waiting


def _discard_import_file(task):
    """Delete the resume's unpacked file. A stored application's file has moved on."""
    staged = Path(task.payload.get("path", ""))
    if staged.name and is_within_upload_root(staged):
        staged.unlink(missing_ok=True)
        _remove_staging_if_empty(staged)


def _valid_email(email) -> bool:
    return isinstance(email, str) and bool(_EMAIL_RE.match(email.strip()))


def _name_from_email(email):
    if not email or "@" not in email:
        return None
    parts = [part for part in re.split(r"[._-]+", email.split("@", 1)[0]) if part]
    return " ".join(part.capitalize() for part in parts) if parts else None


def _name_from_filename(filename) -> str:
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    return stem.replace("_", " ").replace("-", " ").title() or "Unknown Candidate"


def _import_result(filename, status, **fields):
    result = {
        "filename": filename,
        "status": status,
        "name": None,
        "email": None,
        "match_score": 0,
        "recommendation": None,
        "candidate_id": None,
        "missing": [],
        "note": None,
    }
    result.update(fields)
    return result


@handler("resume_import", cleanup=_discard_import_file)
def import_bulk_resume(task):
    """Screen one resume from a bulk upload and store it as an application."""
    payload = task.payload
    filename = payload.get("filename") or "resume"
    staged = Path(payload.get("path", ""))
    if not staged.name or not is_within_upload_root(staged):
        raise PermanentTaskError(GONE_FILE_MESSAGE)
    final = get_upload_root() / staged.name

    # An earlier attempt may have stored the application before it could
    # record the outcome.
    stored = find_application_by_resume(str(final))
    if stored:
        _remove_staging_if_empty(staged)
        return _import_result(
            filename, "success", name=stored["name"], email=stored["email"],
            match_score=stored["match_score"] or 0, candidate_id=stored["id"],
        )
    source = staged if staged.is_file() else final if final.is_file() else None
    if source is None:
        raise PermanentTaskError(GONE_FILE_MESSAGE)

    job_id = payload.get("job_id")
    requirements = job_requirements(job_id)
    if requirements is None:
        raise PermanentTaskError("The role was deleted.")
    try:
        screening = screen_resume(str(source), requirements)
    except DocumentTextError as error:
        raise _read_problem(error) from error

    parsed, analysis = screening["parsed"], screening["analysis"]
    if screening["text_found"]:
        name, email = parsed.get("name"), parsed.get("email")
        missing = [field for field, ok in (("name", bool(name)), ("email", _valid_email(email))) if not ok]
        reasoning = analysis.get("overall_assessment", "")
        pros, cons = _lines(analysis.get("pros")), _lines(analysis.get("cons"))
        recommendation = analysis.get("recommendation", "Pending Review")
        note = (
            f"Saved with Absence of Details (missing: {', '.join(missing)})" if missing else None
        )
    else:
        name = email = None
        missing = ["name", "email"]
        reasoning, pros, cons, recommendation = NO_TEXT_REASONING, None, None, None
        note = "Could not extract text — saved with Absence of Details"
    if not _valid_email(email):
        email = f"unknown-{uuid.uuid4().hex[:12]}@bulk-upload.local"
    if not name:
        name = _name_from_email(email)
        if not name or "unknown" in name.lower():
            name = _name_from_filename(filename)
    email = email.strip().lower()

    if not email.endswith("@bulk-upload.local"):
        existing = get_application_for_job(email, int(job_id))
        if existing:
            source.unlink(missing_ok=True)
            _remove_staging_if_empty(staged)
            return _import_result(
                filename, "duplicate", name=name, email=email,
                candidate_id=existing["id"],
                note=f"Already applied for this role (ID: {existing['id']})",
            )

    if source != final:
        os.replace(source, final)
    try:
        candidate_id = insert_candidate_application(
            name=name,
            email=email,
            phone=parsed.get("phone") or "",
            resume_path=str(final),
            parsed_data=parsed,
            job_id=int(job_id),
            ai_reasoning=reasoning,
            pros=pros,
            cons=cons,
            status="absence_of_details" if missing else "applied",
        )
    except DuplicateApplicationError:
        # Another upload of the same person for this role won the race.
        final.unlink(missing_ok=True)
        _remove_staging_if_empty(staged)
        return _import_result(
            filename, "duplicate", name=name, email=email, note="Already applied for this role"
        )
    except Exception:
        staged.parent.mkdir(parents=True, exist_ok=True)
        os.replace(final, staged)  # keep it where the retry looks for it
        raise
    _remove_staging_if_empty(staged)
    logger.info("[BULK] Stored application %s from task %s", candidate_id, task.id)
    return _import_result(
        filename, "success", name=name, email=email,
        match_score=parsed.get("match_score", 0), recommendation=recommendation,
        candidate_id=candidate_id, missing=missing, note=note,
    )


# --------------------------------------------------------------------------
# Question banks
# --------------------------------------------------------------------------


def _stored_question_bank(file_path):
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, original_filename, parsed_questions, LENGTH(questions_text)
            FROM custom_question_bank WHERE file_path = %s
            """,
            (file_path,),
        )
        return cursor.fetchone()


def _question_bank_result(bank_id, filename, questions, text_length):
    questions = questions if isinstance(questions, list) else []
    return {
        "id": bank_id,
        "filename": filename,
        "questions_count": len(questions),
        "parsed_questions": questions[:3],
        "raw_text_length": text_length or 0,
    }


def _discard_question_bank_file(task):
    file_path = task.payload.get("file_path")
    if file_path and is_within_upload_root(file_path) and not _stored_question_bank(file_path):
        Path(file_path).unlink(missing_ok=True)


@handler("question_bank", cleanup=_discard_question_bank_file)
def parse_question_bank(task):
    """Read an uploaded question bank, parse its questions and store it.

    It stays inactive until an administrator has reviewed the questions.
    """
    payload = task.payload
    file_path = payload.get("file_path")
    stored = _stored_question_bank(file_path)
    if stored:
        return _question_bank_result(stored[0], stored[1], stored[2], stored[3])
    if not file_path or not os.path.isfile(file_path) or not is_within_upload_root(file_path):
        raise PermanentTaskError(GONE_FILE_MESSAGE)

    try:
        text = read_question_bank_text(file_path)
    except DocumentTextError as error:
        raise _read_problem(error) from error
    except ValueError as error:
        raise PermanentTaskError(public_message(error)) from error
    if len(text.strip()) < 30:
        raise PermanentTaskError("Could not extract any text from the file.")
    questions = parse_questions_from_text(text)
    if not questions:
        raise PermanentTaskError("No valid questions were found.")

    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO custom_question_bank
            (original_filename, file_path, questions_text, parsed_questions,
             uploaded_by, description, tags, is_active)
            VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE)
            RETURNING id
            """,
            (
                payload.get("original_filename") or os.path.basename(file_path),
                file_path,
                text,
                Json(questions),
                task.created_by,
                payload.get("description", ""),
                payload.get("tags", ""),
            ),
        )
        bank_id = cursor.fetchone()[0]
        conn.commit()
    logger.info("[CUSTOM QB] Stored question bank #%s (%s questions)", bank_id, len(questions))
    return _question_bank_result(bank_id, payload.get("original_filename"), questions, len(text))


# --------------------------------------------------------------------------
# Assessment questions, role matching and AI writing help
# --------------------------------------------------------------------------


@handler("assessment_questions")
def prepare_assessment_questions(task):
    """Generate a scheduled assessment's questions before the candidate starts."""
    state = schedule_question_state(task.subject_id)
    if state is None:
        raise TaskCancelled("The assessment was deleted.")
    status, has_questions = state
    if has_questions:
        return {"stored": True}
    if status != "scheduled":
        raise TaskCancelled(
            "The assessment had already started, so it used questions from the bank."
        )
    payload = task.payload
    technical = bool(payload.get("is_technical_role", True))
    questions = generate_assessment_questions(
        candidate_skills=payload.get("candidate_skills") or [],
        job_skills=payload.get("job_skills") or [],
        job_title=payload.get("job_title") or "",
        is_technical_role=technical,
        settings=payload.get("settings"),
        job_id=payload.get("job_id"),
    )
    if not store_prepared_questions(task.subject_id, questions):
        raise TaskCancelled(
            "The assessment started or was cancelled before its questions were ready."
        )
    return {"stored": True, "sections": section_outline(questions, technical)}


@handler("candidate_match")
def match_application(task):
    """Match an application against the open roles and store the suggestions."""
    from job_routes import ConcurrentJobChangeError, MatchSubjectGone, run_candidate_match

    try:
        matches = run_candidate_match(
            task.subject_id,
            task.payload.get("sector_id"),
            task.created_by,
            task.payload.get("ip"),
        )
    except MatchSubjectGone as error:
        raise TaskCancelled(str(error)) from error
    except (PermissionError, ValueError) as error:
        raise PermanentTaskError(public_message(error)) from error
    except ConcurrentJobChangeError as error:
        raise RetryableTaskError(str(error)) from error
    return {"matches": matches}


@handler("text_enhance")
def enhance_text_task(task):
    """Polish a job or sector text with the AI provider (AI writing help)."""
    payload = task.payload
    try:
        return enhance_text(
            payload.get("type", "job"), payload.get("title", ""), payload.get("description", "")
        )
    except AIUnavailable as error:
        raise PermanentTaskError(str(error)) from error
    except Exception as error:
        logger.warning("[AI ENHANCE] Provider request failed (%s)", type(error).__name__)
        raise PermanentTaskError(
            "The AI provider could not enhance this text. Try again in a moment."
        ) from error
