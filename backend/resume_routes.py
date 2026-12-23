"""
Resume upload routes — candidate application entry point.
Reads a resume to fill in the form (nothing is stored), then checks the upload,
stores the application and queues its resume analysis
(a resume_analysis background task reads the file and asks the AI provider).
Registered in app.py at url_prefix='/api'.
"""

import os
import re
import uuid
import logging
import stat
import tempfile
import zipfile
from pathlib import PurePosixPath
from flask import Blueprint, request, jsonify, current_app
from werkzeug.utils import secure_filename
import audit_trail
from background_tasks import enqueue as enqueue_task, wake as wake_task_runner
from privacy_settings import APPLICATION_CONSENT_PURPOSES, PRIVACY_NOTICE_VERSION
from resume_parser import job_skill_list
from resume_prefill import prefill_from_resume
from candidate_db import (
    DuplicateApplicationError,
    get_application_for_job,
    insert_pending_application,
)
from db_config import db_connection
from user_db import DatabaseError
from public_errors import InputError, public_message

logger = logging.getLogger(__name__)

resume_bp = Blueprint('resume', __name__)

ALLOWED_EXTENSIONS = {'pdf', 'docx'}
MAX_FILE_SIZE_MB = 10
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_ENTRY_BYTES = 20 * 1024 * 1024
MAX_DOCX_FILES = 2_000
MAX_NAME_LENGTH = 200
MAX_EMAIL_LENGTH = 254
MAX_PHONE_LENGTH = 32
EMAIL_PATTERN = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?)*\.[a-zA-Z]{2,}$'
DUPLICATE_APPLICATION_MESSAGE = (
    "You have already applied for this role. You can still apply for other open roles."
)
DUPLICATE_OPEN_APPLICATION_MESSAGE = (
    "You have already asked the team to choose a role for you. You can still apply for a specific role."
)
# The job_id of an applicant who leaves the choice of role to the hiring team.
ANY_ROLE = 'any'


class UploadValidationError(InputError):
    """Raised when uploaded resume bytes do not match a safe PDF/DOCX file."""


def _allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def _validate_pdf_file(filepath):
    file_size = os.path.getsize(filepath)
    if file_size < 10:
        raise UploadValidationError("Uploaded PDF is empty or incomplete")
    with open(filepath, 'rb') as pdf_file:
        header = pdf_file.read(8)
        if not header.startswith(b'%PDF-'):
            raise UploadValidationError("This file is not a real PDF. Export your resume as a PDF and try again.")
        pdf_file.seek(max(0, file_size - 4096))
        if b'%%EOF' not in pdf_file.read(4096):
            raise UploadValidationError("Uploaded PDF is incomplete")


def _validate_docx_file(filepath):
    if not zipfile.is_zipfile(filepath):
        raise UploadValidationError("Uploaded file is not a valid DOCX container")

    required_parts = {'[Content_Types].xml', '_rels/.rels', 'word/document.xml'}
    try:
        with zipfile.ZipFile(filepath) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_DOCX_FILES:
                raise UploadValidationError("DOCX contains too many files")

            names = set()
            uncompressed_total = 0
            for info in infos:
                normalized_name = info.filename.replace('\\', '/')
                path = PurePosixPath(normalized_name)
                if (
                    not normalized_name
                    or normalized_name.startswith('/')
                    or '..' in path.parts
                ):
                    raise UploadValidationError("DOCX contains an unsafe file path")
                if normalized_name in names:
                    raise UploadValidationError("DOCX contains duplicate file entries")
                names.add(normalized_name)

                if info.flag_bits & 0x1:
                    raise UploadValidationError("Encrypted DOCX files are not supported")
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode and stat.S_ISLNK(mode):
                    raise UploadValidationError("DOCX must not contain symbolic links")
                if info.is_dir():
                    continue
                if info.file_size > MAX_DOCX_ENTRY_BYTES:
                    raise UploadValidationError("DOCX contains an oversized file entry")
                uncompressed_total += info.file_size
                if uncompressed_total > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise UploadValidationError("DOCX expands beyond the allowed size")

            if not required_parts.issubset(names):
                raise UploadValidationError("DOCX is missing required document parts")
            if corrupt_name := archive.testzip():
                raise UploadValidationError(
                    f"DOCX contains a corrupt file entry: {corrupt_name}"
                )
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise UploadValidationError("Uploaded file is not a valid DOCX container") from exc


def _validate_resume_file(filepath, extension):
    if os.path.getsize(filepath) > MAX_FILE_SIZE_BYTES:
        raise UploadValidationError(
            f"Resume file exceeds the {MAX_FILE_SIZE_MB} MB limit"
        )
    if extension == 'pdf':
        _validate_pdf_file(filepath)
    elif extension == 'docx':
        _validate_docx_file(filepath)
    else:
        raise UploadValidationError("Unsupported resume file type")


def _is_valid_email(email):
    if not email or not isinstance(email, str) or not email.strip():
        return False
    return bool(re.match(EMAIL_PATTERN, email))


def _clean_text_field(value, label, maximum):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise UploadValidationError(f"{label} must be text")
    value = value.strip()
    if len(value) > maximum:
        raise UploadValidationError(f"{label} must be {maximum} characters or fewer")
    return value


def _name_from_email(email):
    if not email or '@' not in email:
        return None
    local = email.split('@', 1)[0]
    parts = re.split(r'[._-]+', local)
    parts = [p for p in parts if p]
    return " ".join(p.capitalize() for p in parts) if parts else None


def _delete_file(filepath):
    """Silently delete a file — used for cleanup when request fails after upload."""
    try:
        if filepath and os.path.exists(filepath):
            os.remove(filepath)
    except OSError:
        pass


def _duplicate_application_response(job_id):
    return jsonify({
        "status": "error",
        "message": DUPLICATE_OPEN_APPLICATION_MESSAGE if job_id is None else DUPLICATE_APPLICATION_MESSAGE,
    }), 409


def _uploaded_resume():
    """The request's resume file and its safe name, or UploadValidationError."""
    file = request.files.get('file')
    if file is None:
        raise UploadValidationError("No file uploaded")
    if not file.filename:
        raise UploadValidationError("No file selected")
    if not _allowed_file(file.filename):
        raise UploadValidationError("Invalid file type. Only PDF and DOCX allowed")
    filename = secure_filename(file.filename)
    if not filename or "." not in filename:
        raise UploadValidationError("Invalid filename after sanitization")
    return file, filename


def _consent_problem():
    """The answer to a request without consent to the current notice (#81), or None."""
    notice_version = (request.form.get('privacy_notice_version') or '').strip()
    if not notice_version:
        return jsonify({
            "status": "error",
            "message": "Please read and agree to the candidate privacy notice before applying.",
        }), 400
    if notice_version != PRIVACY_NOTICE_VERSION:
        return jsonify({
            "status": "error",
            "message": "The candidate privacy notice has changed. Reload the page, "
                       "read it, and agree again.",
        }), 409
    return None


def _get_job_description_for_id(job_id):
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, title, department, required_skills, preferred_skills, min_experience "
                "FROM job_descriptions WHERE id = %s AND status = 'active' "
                "AND (closes_at IS NULL OR closes_at > CURRENT_TIMESTAMP)",
                (int(job_id),)
            )
            row = cursor.fetchone()
        if row:
            # Preferred skills inform evidence but must not count as missing requirements.
            skills, preferred = (job_skill_list(value) for value in (row[3], row[4]))
            job_info = {'id': row[0], 'title': row[1], 'department': row[2]}
            return {'skills': skills, 'preferred_skills': preferred, 'min_experience': row[5] or 0,
                    'title': row[1], 'department': row[2]}, job_info
    except Exception as e:
        logger.warning(f"[MATCH] Could not load job posting {job_id}: {e}")
    return None, None


@resume_bp.errorhandler(413)
def request_entity_too_large(error):
    return jsonify({
        "status": "error",
        "message": f"File size exceeds the maximum allowed limit of {MAX_FILE_SIZE_MB}MB"
    }), 413


@resume_bp.route('/resume/read', methods=['POST'])
def read_resume():
    """Fill in the application form from a resume. The file is deleted at once."""
    refusal = _consent_problem()
    if refusal:
        return refusal
    try:
        file, filename = _uploaded_resume()
        extension = filename.rsplit('.', 1)[1].lower()
        with tempfile.TemporaryDirectory(prefix='hiresense-prefill-') as folder:
            filepath = os.path.join(folder, f'resume.{extension}')
            file.save(filepath)
            _validate_resume_file(filepath, extension)
            result = prefill_from_resume(filepath)
    except UploadValidationError as exc:
        return jsonify({"status": "error", "message": public_message(exc)}), 400
    except Exception as exc:
        logger.error("[PREFILL] Resume could not be read (%s)", type(exc).__name__)
        return jsonify({
            "status": "error",
            "message": "Your resume could not be read just now. Type your details instead.",
        }), 500
    return jsonify({"status": "success", "data": result})


@resume_bp.route('/resume/upload', methods=['POST'])
def upload_resume():
    logger.info("[UPLOAD] RESUME UPLOAD REQUEST RECEIVED")

    try:
        file, original_filename = _uploaded_resume()
    except UploadValidationError as exc:
        return jsonify({"status": "error", "message": public_message(exc)}), 400

    extension = original_filename.rsplit('.', 1)[1].lower()
    filename_stem = original_filename.rsplit('.', 1)[0]
    unique_filename = f"{uuid.uuid4()}_{filename_stem}.{extension}"
    upload_folder = current_app.config['UPLOAD_FOLDER']
    filepath = os.path.join(upload_folder, unique_filename)

    try:
        manual_name = _clean_text_field(
            request.form.get('name'), "Name", MAX_NAME_LENGTH
        )
        manual_email = _clean_text_field(
            request.form.get('email'), "Email", MAX_EMAIL_LENGTH
        ).lower()
        manual_phone = _clean_text_field(
            request.form.get('phone'), "Phone", MAX_PHONE_LENGTH
        )
    except UploadValidationError as exc:
        return jsonify({"status": "error", "message": public_message(exc)}), 400

    # The application is stored before the resume is read, so the applicant
    # gives the email address the team will use.
    if not manual_email:
        return jsonify({
            "status": "error",
            "message": "Please provide your email address.",
        }), 400
    if not _is_valid_email(manual_email):
        return jsonify({
            "status": "error",
            "message": "Please provide a valid email address.",
        }), 400
    email = manual_email
    name = manual_name or _name_from_email(email) or "Candidate"

    # Applying records consent to the notice the applicant read (#81).
    refusal = _consent_problem()
    if refusal:
        return refusal

    selected_job_id = request.form.get('job_id')
    if not selected_job_id:
        return jsonify({"status": "error", "message": "Please select a job position to apply for."}), 400

    selected_job_info = None
    if selected_job_id != ANY_ROLE:
        job_description, selected_job_info = _get_job_description_for_id(selected_job_id)
        if not job_description:
            return jsonify({"status": "error",
                            "message": "The selected job position is no longer active."}), 400

    try:
        file.save(filepath)
    except OSError as e:
        logger.error("[UPLOAD] File save failed (%s)", type(e).__name__)
        return jsonify({"status": "error", "message": "Failed to save uploaded file."}), 500

    try:
        _validate_resume_file(filepath, extension)
    except UploadValidationError as exc:
        _delete_file(filepath)
        return jsonify({"status": "error", "message": public_message(exc)}), 400

    job_id = selected_job_info['id'] if selected_job_info else None
    try:
        existing_application = get_application_for_job(email, job_id)
    except DatabaseError as exc:
        logger.error("[UPLOAD] Candidate lookup failed (%s)", type(exc).__name__)
        _delete_file(filepath)
        return jsonify({
            "status": "error",
            "message": "Application service is temporarily unavailable.",
        }), 503
    if existing_application:
        _delete_file(filepath)
        return _duplicate_application_response(job_id)

    # Reading the resume and the AI analysis run in a background task, queued
    # in the same transaction as the application, so the applicant gets an
    # answer at once and the hiring team sees "analysing" until it finishes.
    def queue_analysis(cursor, candidate_id):
        # The consent record is saved with the application, or not at all.
        audit_trail.record(
            cursor, 'give_consent', entity_type='candidate', entity_id=candidate_id,
            details={
                'actor': 'candidate',
                'notice_version': PRIVACY_NOTICE_VERSION,
                'purposes': list(APPLICATION_CONSENT_PURPOSES),
            },
        )
        enqueue_task(
            'resume_analysis',
            payload={'fill_name': not manual_name, 'suggest_roles': job_id is None},
            subject=('candidate', candidate_id),
            cursor=cursor,
        )
        enqueue_task(
            'application_email',
            payload={'name_given': bool(manual_name)},
            subject=('candidate', candidate_id),
            cursor=cursor,
        )

    try:
        candidate_id = insert_pending_application(
            name=name, email=email, phone=manual_phone, resume_path=filepath,
            job_id=job_id, on_created=queue_analysis,
        )
    except DuplicateApplicationError:
        _delete_file(filepath)
        return _duplicate_application_response(job_id)
    except Exception as e:
        logger.error("[UPLOAD] Candidate save failed (%s)", type(e).__name__)
        _delete_file(filepath)
        return jsonify({"status": "error", "message": "Failed to save application. Please try again."}), 500
    wake_task_runner()

    response_data = {
        "candidate_id": candidate_id,
        "application_status": "applied",
        "analysis_status": "pending",
        # None when the team chooses the role.
        "selected_job": {
            "id": selected_job_info['id'],
            "title": selected_job_info['title'],
        } if selected_job_info else None,
    }

    logger.info("[UPLOAD] Candidate application stored: id=%s", candidate_id)
    return jsonify({"status": "success", "message": "Application submitted successfully",
                    "data": response_data}), 200
