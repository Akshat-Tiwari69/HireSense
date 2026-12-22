"""
Admin content routes — bulk resume upload, AI text enhancement, and custom question banks.

Each upload or AI request is checked here and its slow work queued as a
background task (task_handlers.py): bulk uploads, question bank parsing and
AI writing help. The routes answer 202 with the task, which the dashboard
polls at /api/tasks/<id>.
"""

import os
import re
import time
import uuid
import json as _json
import zipfile
import contextlib
import logging
import stat
from pathlib import PurePosixPath
from flask import Blueprint, request, jsonify
from flask_jwt_extended import get_jwt_identity
from psycopg2.extras import Json
from werkzeug.utils import secure_filename
from ai_provider import chat_model, chat_params
from db_config import get_connection, return_connection, db_connection
from listing import ListQueryError, ListSpec, list_response, page_ids, parse_list_query
from permissions import require_permission
import question_banks
import audit_trail
from background_tasks import enqueue as enqueue_task, wake as wake_tasks
from document_text import parse_limits, read_document
from resume_parser import job_skill_list
from mcq_answers import resolve_correct_index
from storage_config import get_upload_subdirectory

logger = logging.getLogger(__name__)

admin_content_bp = Blueprint('admin_content', __name__)

ALLOWED_RESUME_EXTENSIONS = {'pdf', 'docx'}
MAX_ARCHIVE_MEMBERS = 100
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_RESUME_BYTES = 10 * 1024 * 1024
MAX_QUESTION_TEXT_CHARS = 100_000
# One part's questions must fit, as JSON, in one 4,000-token reply. A question
# takes about 120 tokens, so short ones are limited by number, not by length.
QUESTION_CHUNK_CHARS = 6_000
QUESTION_CHUNK_BLOCKS = 20
MAX_AI_INPUT_CHARS = 20_000
QUESTION_BANK_EXTENSIONS = ('pdf', 'docx')


# ============================================================================
#                        BULK UPLOAD HELPERS
# ============================================================================

def _safe_zip_member_name(member):
    """Return a normalized archive name or reject traversal/symlink entries."""
    normalized = member.filename.replace('\\', '/')
    path = PurePosixPath(normalized)
    mode = member.external_attr >> 16
    if (
        path.is_absolute()
        or not path.parts
        or '..' in path.parts
        or ':' in path.parts[0]
        or stat.S_ISLNK(mode)
    ):
        raise ValueError('Archive contains an unsafe file path')
    if member.flag_bits & 0x1:
        raise ValueError('Encrypted archives are not supported')
    return path


def _resume_members(archive):
    """The archive's resume entries, as (member, path), after checking every entry.

    Reads only the archive's directory, so it is quick enough for a request.
    Raises ValueError for an archive that must not be unpacked.
    """
    members = archive.infolist()
    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise ValueError(f'Archive contains more than {MAX_ARCHIVE_MEMBERS} files')

    total_size = sum(member.file_size for member in members if not member.is_dir())
    if total_size > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
        raise ValueError('Archive expands beyond the allowed size')

    resumes = []
    for member in members:
        path = _safe_zip_member_name(member)
        if member.is_dir() or '__MACOSX' in path.parts or path.name.startswith('.'):
            continue
        extension = path.suffix.lower().lstrip('.')
        if extension not in ALLOWED_RESUME_EXTENSIONS:
            continue
        if member.file_size > MAX_RESUME_BYTES:
            raise ValueError(f'Resume {path.name} exceeds the 10 MB limit')
        if member.compress_size == 0 and member.file_size:
            raise ValueError('Archive contains an invalid compressed entry')
        if member.compress_size and member.file_size / member.compress_size > 200:
            raise ValueError('Archive contains a suspiciously compressed entry')
        if not secure_filename(path.name):
            raise ValueError('Archive contains a resume with an invalid filename')
        resumes.append((member, path))
    return resumes


def inspect_resume_zip(archive_path):
    """The display names of the archive's resumes, without unpacking anything.

    Raises zipfile.BadZipFile or ValueError for an archive that must not be unpacked.
    """
    with zipfile.ZipFile(archive_path, 'r') as archive:
        return [str(path) for _member, path in _resume_members(archive)]


def extract_resume_zip(archive_path, destination):
    """Safely extract bounded PDF/DOCX members and return (path, display name) pairs.

    Yields to other green threads between chunks: the bulk_upload task runs in
    the web worker.
    """
    extracted = []
    with zipfile.ZipFile(archive_path, 'r') as archive:
        for member, path in _resume_members(archive):
            safe_name = secure_filename(path.name)
            extracted_path = os.path.join(destination, f'{uuid.uuid4()}_{safe_name}')
            bytes_written = 0
            with archive.open(member, 'r') as source, open(extracted_path, 'wb') as target:
                while chunk := source.read(1024 * 1024):
                    bytes_written += len(chunk)
                    if bytes_written > MAX_RESUME_BYTES:
                        raise ValueError(f'Resume {path.name} exceeds the 10 MB limit')
                    target.write(chunk)
                    time.sleep(0)
            extracted.append((extracted_path, str(path)))
    return extracted


def _create_openai_client():
    api_key = os.environ.get('OPENAI_API_KEY')
    if not api_key:
        raise RuntimeError('OPENAI_API_KEY not configured')
    from openai import OpenAI
    return OpenAI(api_key=api_key, timeout=30.0, max_retries=1)


def _parse_ai_json(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError('AI provider returned an empty response')
    content = raw.strip()
    if content.startswith('```'):
        content = content.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
    return _json.loads(content)


def _normalize_parsed_questions(value):
    if not isinstance(value, list):
        raise ValueError('Question parser did not return a list')
    normalized = []
    for item in value[:200]:
        if not isinstance(item, dict):
            continue
        question = item.get('question')
        if not isinstance(question, str) or not question.strip():
            continue
        options = item.get('options')
        if options is not None:
            if not isinstance(options, list):
                options = None
            else:
                options = [str(option).strip()[:500] for option in options[:20] if str(option).strip()]
        correct_answer = item.get('correct_answer')
        normalized.append({
            'question': question.strip()[:2_000],
            'options': options,
            'correct_answer': str(correct_answer).strip()[:500] if correct_answer is not None else None,
            'category': str(item.get('category') or 'custom').strip()[:100],
            'difficulty': str(item.get('difficulty') or 'medium').lower()
            if str(item.get('difficulty') or 'medium').lower() in {'easy', 'medium', 'hard'}
            else 'medium',
        })
    return normalized

def _fetch_job_for_bulk(job_id):
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, title, department, required_skills, preferred_skills, min_experience "
            "FROM job_descriptions WHERE id = %s AND status = 'active'",
            (int(job_id),)
        )
        row = cursor.fetchone()
        if row:
            # Preferred skills inform evidence but must not count as missing requirements.
            skills, preferred = (job_skill_list(value) for value in (row[3], row[4]))
            min_exp = row[5] or 0
            job_info = {'id': row[0], 'title': row[1], 'department': row[2]}
            return {'skills': skills, 'preferred_skills': preferred, 'min_experience': min_exp, 'title': row[1], 'department': row[2]}, job_info
    except Exception as e:
        logger.warning(f"[BULK] Could not load job posting {job_id}: {e}")
    finally:
        if conn:
            return_connection(conn)
    return None, None

# ============================================================================
#                        QUESTION BANK HELPERS
# ============================================================================

def read_question_bank_text(filepath):
    """A question bank's text, read in a limited child process (document_text)."""
    document = read_document(
        filepath,
        max_chars=MAX_QUESTION_TEXT_CHARS,
        include_tables=True,
        skip_blank=True,
    )
    if not document.complete:
        raise ValueError(
            f'The question bank is too large. Keep it under {MAX_QUESTION_TEXT_CHARS:,} '
            f'characters and {parse_limits().max_pages} pages.'
        )
    return "\n".join(document.blocks).strip()


_MCQ_QUESTION_RE = re.compile(r"^(?:Q\s*)?\d+\s*[.)]\s*(.+)$", re.IGNORECASE)
_MCQ_OPTION_RE = re.compile(r"^\(?([A-Da-d])[.)]\s*(.+)$")
_MCQ_ANSWER_RE = re.compile(r"^(?:correct\s+)?answer\s*[:\-]\s*\(?([A-Da-d])(?![A-Za-z])", re.IGNORECASE)


def _parse_mcq_blocks(text):
    """Parse '1. Question / A) .. D) options / Answer: B' blocks without an AI provider."""
    questions, current = [], None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if current is not None and (match := _MCQ_ANSWER_RE.match(line)):
            index = "ABCD".index(match.group(1).upper())
            if index < len(current['options']):
                current['correct_answer'] = current['options'][index]
        elif current is not None and (match := _MCQ_OPTION_RE.match(line)):
            current['options'].append(match.group(2).strip())
        elif match := _MCQ_QUESTION_RE.match(line):
            current = {'question': match.group(1).strip(), 'options': [], 'correct_answer': None,
                       'category': 'custom', 'difficulty': 'medium'}
            questions.append(current)
        elif current is not None and not current['options']:
            current['question'] += ' ' + line  # question text wrapped onto the next line
    return [q for q in questions if len(q['options']) == 4 and q['correct_answer']]

_QUESTION_PARSER_PROMPT = """You are an expert at parsing assessment questions from documents.
Extract ALL questions from the given text. For each question, identify:
- The question text
- The options (if multiple-choice)
- The correct answer (if indicated, otherwise null)
- A category/topic tag
- Difficulty level (easy/medium/hard)

Return a JSON array. Each element:
{
  "question": "...",
  "options": ["A", "B", "C", "D"] or null if not MCQ,
  "correct_answer": "..." or null,
  "category": "topic",
  "difficulty": "medium"
}

If the document contains free-form questions (not MCQ), still include them with options=null.
Return ONLY valid JSON, no markdown."""


def _question_text_chunks(text, limit=QUESTION_CHUNK_CHARS):
    """Split a document into parts the model can answer in full, between questions.

    A part starts at a numbered question where it can, so a question stays with
    its options and answer; a single longer block is cut at the limit.
    """
    blocks = []
    for line in text.splitlines():
        if not blocks or _MCQ_QUESTION_RE.match(line.strip()):
            blocks.append(line)
        else:
            blocks[-1] += '\n' + line
    chunks, in_chunk = [], 0
    for block in blocks:
        if chunks and in_chunk < QUESTION_CHUNK_BLOCKS and len(chunks[-1]) + len(block) < limit:
            chunks[-1] += '\n' + block
            in_chunk += 1
        else:
            pieces = [block[start:start + limit] for start in range(0, len(block), limit)]
            chunks.extend(pieces or [''])
            in_chunk = 1
    return [chunk for chunk in chunks if chunk.strip()]


def _parse_question_chunk(client, chunk):
    response = client.chat.completions.create(
        messages=[
            {"role": "system", "content": _QUESTION_PARSER_PROMPT},
            {"role": "user", "content": f"Parse all questions from this document:\n\n{chunk}"},
        ],
        **chat_params(chat_model(), max_tokens=4000, temperature=0.2),
    )
    return _normalize_parsed_questions(_parse_ai_json(response.choices[0].message.content))


def parse_questions_from_text(text):
    """Parse a question bank with the AI provider, part by part, else by pattern.

    A part whose reply is unusable is read by pattern on its own, so it never
    costs the rest of the document. Once the provider itself fails (after its
    own retry), the remaining parts are read by pattern without waiting for it.
    """
    try:
        client = _create_openai_client()
    except Exception as ai_err:
        logger.warning("[CUSTOM QB] AI parsing unavailable (%s)", type(ai_err).__name__)
        return _parse_questions_by_pattern(text)

    questions = []
    try:
        provider_up = True
        for chunk in _question_text_chunks(text):
            if not provider_up:
                questions.extend(_parse_questions_by_pattern(chunk))
                continue
            try:
                questions.extend(_parse_question_chunk(client, chunk))
            except Exception as ai_err:
                provider_up = isinstance(ai_err, ValueError)
                logger.warning(
                    "[CUSTOM QB] AI parsing failed for one part (%s); reading it by pattern",
                    type(ai_err).__name__,
                )
                questions.extend(_parse_questions_by_pattern(chunk))
    finally:
        with contextlib.suppress(Exception):
            client.close()
    logger.info("[CUSTOM QB] Parsed %s questions from uploaded document", len(questions))
    return questions


def _parse_questions_by_pattern(text):
    """Find questions without an AI provider."""
    questions = []

    if mcq_questions := _parse_mcq_blocks(text):
        logger.info(f"[CUSTOM QB] Parsed {len(mcq_questions)} multiple-choice questions without AI")
        return mcq_questions

    q_pattern = re.compile(r'(?:^|\n)\s*(\d+)\s*[.)]\s*(.+?)(?=\n\s*\d+\s*[.)]|\n*$)', re.DOTALL)
    matches = q_pattern.findall(text)
    for num, q_text in matches:
        q_text = q_text.strip()
        if len(q_text) > 15:
            questions.append({'question': q_text, 'options': None, 'correct_answer': None,
                              'category': 'custom', 'difficulty': 'medium'})

    if not questions:
        for line in text.split('\n'):
            line = line.strip()
            if line.endswith('?') and len(line) > 20:
                questions.append({'question': line, 'options': None, 'correct_answer': None,
                                  'category': 'custom', 'difficulty': 'medium'})

    logger.info(f"[CUSTOM QB] Regex parsed {len(questions)} questions from uploaded document")
    return questions

# ============================================================================
#                        ROUTES
# ============================================================================

def _queue_audited_upload(kind, payload, action, details):
    """Queue an upload's task and audit the upload in one transaction."""
    actor_id = int(get_jwt_identity())
    with db_connection() as conn:
        cursor = conn.cursor()
        task_id = enqueue_task(kind, payload=payload, created_by=actor_id, cursor=cursor)
        audit_trail.record(
            cursor, action, entity_type='background_task', entity_id=task_id,
            actor_id=actor_id, details=details,
        )
        conn.commit()
    wake_tasks()
    return task_id


def _task_response(task_id, kind, message, extra=None):
    data = {'task': {'id': task_id, 'kind': kind, 'state': 'queued'}}
    data.update(extra or {})
    return jsonify({'status': 'success', 'message': message, 'data': data}), 202


@admin_content_bp.route('/bulk-upload', methods=['POST'])
@require_permission('candidates:import')
def bulk_upload_resumes():
    """Check the archive and queue it; a bulk_upload task unpacks and screens it."""
    logger.info("[BULK] BULK RESUME UPLOAD REQUEST RECEIVED")

    if 'file' not in request.files:
        return jsonify({'status': 'error', 'message': 'No file uploaded'}), 400

    archive_file = request.files['file']
    fname = (archive_file.filename or '').lower()
    if not fname.endswith('.zip'):
        return jsonify({'status': 'error', 'message': 'Please upload a .zip file'}), 400

    job_id = request.form.get('job_id')
    if not job_id:
        return jsonify({'status': 'error', 'message': 'Please select a job position'}), 400

    job_description, job_info = _fetch_job_for_bulk(job_id)
    if not job_description:
        return jsonify({'status': 'error', 'message': 'Selected job is no longer active'}), 400

    archive_path = os.path.join(
        str(get_upload_subdirectory('bulk', create=True)), f'{uuid.uuid4()}.zip'
    )
    queued = False
    try:
        archive_file.save(archive_path)
        resume_names = inspect_resume_zip(archive_path)
        if not resume_names:
            return jsonify({'status': 'error', 'message': 'No PDF or DOCX files found in the archive'}), 400

        upload_name = secure_filename(archive_file.filename or '') or 'upload.zip'
        task_id = _queue_audited_upload(
            'bulk_upload',
            {'archive': archive_path, 'job_id': job_info['id'], 'upload_name': upload_name},
            'bulk_upload',
            {
                'job_id': job_info['id'],
                'job_title': job_info['title'],
                'resume_files': len(resume_names),
                'upload_name': upload_name,
            },
        )
        queued = True
        logger.info("[BULK] Queued task %s with %s resume file(s)", task_id, len(resume_names))
        return _task_response(
            task_id,
            'bulk_upload',
            f'Uploaded {len(resume_names)} resume file(s). Screening has started.',
            {
                'summary': {
                    'total': len(resume_names),
                    'job': {
                        'id': job_info['id'], 'title': job_info['title'],
                        'department': job_info.get('department'),
                    },
                },
            },
        )
    except zipfile.BadZipFile:
        return jsonify({'status': 'error', 'message': 'Invalid or corrupted archive file'}), 400
    except ValueError as error:
        return jsonify({'status': 'error', 'message': str(error)}), 400
    except Exception as e:
        logger.exception(f"[BULK] Unexpected error: {e}")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    finally:
        if not queued:
            with contextlib.suppress(OSError):
                os.remove(archive_path)


def _enhance_input(data):
    """(text_type, title, description) from an AI writing help request, or an error message."""
    if not isinstance(data, dict):
        return None, 'A JSON object is required'
    text_type = data.get('type', 'job')
    if text_type not in {'job', 'sector'}:
        return None, 'Type must be job or sector'
    title = data.get('title') or ''
    description = data.get('description') or ''

    if isinstance(title, dict):
        title = ' '.join(str(v) for v in title.values())
    if isinstance(description, dict):
        parts = []
        for key, val in description.items():
            heading = key.replace('_', ' ').title()
            if isinstance(val, list):
                val = '\n'.join(f'- {item}' for item in val)
            parts.append(f"{heading}:\n{val}")
        description = '\n\n'.join(parts)
    elif isinstance(description, list):
        description = '\n'.join(str(item) for item in description)

    title = str(title).strip()
    description = str(description).strip()

    if not title and not description:
        return None, 'Provide at least a title or description to enhance'
    if len(title) > 300 or len(description) > MAX_AI_INPUT_CHARS:
        return None, 'Input is too long'
    return (text_type, title, description), None


def enhance_text(text_type, title, description):
    """Ask the AI provider to polish a job or sector text (the text_enhance task).

    Raises RuntimeError when no provider is configured.
    """
    client = _create_openai_client()

    if text_type == 'sector':
        system_msg = (
            "You are a corporate branding specialist. The user will give you a sector/department name and description. "
            "Polish them to sound professional and clear. Keep it concise. "
            "Return JSON with keys: enhanced_title (string), enhanced_description (single plain-text string, not nested). No markdown fences."
        )
        user_msg = f"Sector name: {title}\nDescription: {description}"
    else:
        system_msg = (
            "You are a senior HR copywriter at a leading company based in India. "
            "The user will give you a job title and description draft. "
            "Polish the title to be industry-standard (concise, clear seniority). "
            "Rewrite the description to focus ONLY on: a brief overview of the role, key responsibilities, and what is expected day-to-day. "
            "Use bullet points for responsibilities. Make it compelling and professional. "
            "Do NOT include qualifications, experience requirements, education/degree requirements, or salary in the description — the recruiter fills those separately. "
            "From the description, extract ONLY concrete, domain-specific skills relevant to the job title. "
            "For tech roles these would be tools/frameworks/languages (e.g. React, Python, AWS, Docker, PostgreSQL). "
            "For non-tech roles these would be domain expertise areas (e.g. Contract Law, Corporate Governance, Financial Modelling, Supply Chain Management, Talent Acquisition). "
            "Do NOT list soft skills or vague abilities like 'communication', 'problem solving', 'team management', 'leadership' as skills — those belong in the description. "
            "Write every skill with its official capitalisation (AWS, PostgreSQL, Node.js, Contract Law). "
            "Split them into required_skills and preferred_skills (comma-separated strings). "
            "Return JSON with keys: enhanced_title (string), enhanced_description (plain-text string, responsibilities only), "
            "required_skills (comma-separated string of must-have domain skills), preferred_skills (comma-separated string of nice-to-have domain skills). "
            "No markdown fences."
        )
        user_msg = f"Job title: {title}\nDescription draft: {description}"

    response = client.chat.completions.create(
        messages=[
            {'role': 'system', 'content': system_msg},
            {'role': 'user', 'content': user_msg}
        ],
        **chat_params(chat_model(), max_tokens=1500, temperature=0.7),
    )

    result = _parse_ai_json(response.choices[0].message.content)
    if not isinstance(result, dict):
        raise ValueError('AI provider returned an invalid response')

    enhanced_title = result.get('enhanced_title', title)
    enhanced_desc = result.get('enhanced_description', description)

    if isinstance(enhanced_title, dict):
        enhanced_title = str(enhanced_title)
    if isinstance(enhanced_desc, dict):
        parts = []
        for key, val in enhanced_desc.items():
            heading = key.replace('_', ' ').title()
            if isinstance(val, list):
                val = '\n'.join(f'- {item}' for item in val)
            parts.append(f"{heading}:\n{val}")
        enhanced_desc = '\n\n'.join(parts)
    elif isinstance(enhanced_desc, list):
        enhanced_desc = '\n'.join(str(item) for item in enhanced_desc)

    required_skills = result.get('required_skills', '')
    preferred_skills = result.get('preferred_skills', '')
    if isinstance(required_skills, list):
        required_skills = ', '.join(str(s) for s in required_skills)
    if isinstance(preferred_skills, list):
        preferred_skills = ', '.join(str(s) for s in preferred_skills)

    def _title_case_skills(skills_str):
        if not skills_str:
            return ''
        # Only an all-lowercase skill is capitalised: "AWS", "PostgreSQL" and
        # "Internet of Things" stay as written.
        return ', '.join(
            ' '.join(word[0].upper() + word[1:] for word in skill.split())
            if skill.islower() else skill.strip()
            for skill in str(skills_str).split(',') if skill.strip()
        )

    resp = {
        'enhanced_title': str(enhanced_title),
        'enhanced_description': str(enhanced_desc)
    }
    if text_type == 'job':
        resp['required_skills'] = _title_case_skills(required_skills)
        resp['preferred_skills'] = _title_case_skills(preferred_skills)

    return resp


@admin_content_bp.route('/ai-enhance', methods=['POST'])
@require_permission('jobs:enhance')
def ai_enhance_text():
    """Queue AI writing help; the text_enhance task's result holds the polished text."""
    request_input, error = _enhance_input(request.get_json(silent=True))
    if error:
        return jsonify({'status': 'error', 'message': error}), 400
    if not os.environ.get('OPENAI_API_KEY'):
        return jsonify({'status': 'error', 'message': 'AI enhancement is not configured'}), 503
    text_type, title, description = request_input
    try:
        task_id = enqueue_task(
            'text_enhance',
            payload={'type': text_type, 'title': title, 'description': description},
            created_by=int(get_jwt_identity()),
        )
    except Exception:
        logger.exception("[AI ENHANCE] Could not queue the request")
        return jsonify({'status': 'error', 'message': 'AI enhancement failed'}), 502
    return _task_response(task_id, 'text_enhance', 'Enhancing the text')


@admin_content_bp.route('/question-bank/upload', methods=['POST'])
@require_permission('question_banks:manage')
def upload_question_bank():
    """Save the file and queue it; a question_bank task reads and parses it."""
    filepath = None
    queued = False
    try:
        if 'file' not in request.files:
            return jsonify({'status': 'error', 'message': 'No file uploaded'}), 400

        file = request.files['file']
        if not file.filename:
            return jsonify({'status': 'error', 'message': 'No file selected'}), 400

        ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
        if ext not in QUESTION_BANK_EXTENSIONS:
            return jsonify({'status': 'error', 'message': 'Only PDF and DOCX files allowed'}), 400

        description = request.form.get('description', '')
        tags = request.form.get('tags', '')
        if len(description) > 2_000 or len(tags) > 500:
            return jsonify({'status': 'error', 'message': 'Description or tags are too long'}), 400

        upload_dir = str(get_upload_subdirectory('question_banks', create=True))
        original_filename = secure_filename(file.filename)
        if not original_filename or '.' not in original_filename:
            return jsonify({'status': 'error', 'message': 'Invalid filename'}), 400
        unique_filename = f"{uuid.uuid4()}_{original_filename}"
        filepath = os.path.join(upload_dir, unique_filename)
        file.save(filepath)

        task_id = _queue_audited_upload(
            'question_bank',
            {
                'file_path': filepath,
                'original_filename': original_filename,
                'description': description,
                'tags': tags,
            },
            'upload_question_bank',
            {'filename': original_filename},
        )
        queued = True
        return _task_response(
            task_id, 'question_bank', f'Uploaded {original_filename}. Reading the questions.'
        )
    except Exception:
        logger.exception("[CUSTOM QB] Upload failed")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
    finally:
        if filepath and not queued:
            with contextlib.suppress(OSError):
                os.remove(filepath)


QUESTION_BANKS = ListSpec(
    key='qb.id',
    source='custom_question_bank qb',
    search=('qb.original_filename', 'qb.description', 'qb.tags'),
    sorts={'created_at': 'qb.created_at', 'filename': 'LOWER(qb.original_filename)'},
    default_sort='created_at',
    filters={'status': {'active': 'qb.is_active', 'inactive': 'NOT qb.is_active'}},
)


@admin_content_bp.route('/question-bank', methods=['GET'])
@require_permission('question_banks:manage')
def list_question_banks():
    try:
        query = parse_list_query(request.args, QUESTION_BANKS)
        with db_connection() as conn:
            cur = conn.cursor()
            ids, total = page_ids(cur, QUESTION_BANKS, query)
            cur.execute("""
                SELECT qb.id, qb.original_filename, qb.description, qb.tags,
                       qb.is_active, qb.created_at, u.name as uploaded_by_name,
                       qb.parsed_questions
                FROM custom_question_bank qb
                LEFT JOIN users u ON qb.uploaded_by = u.id
                WHERE qb.id = ANY(%s::int[])
                ORDER BY array_position(%s::int[], qb.id)
            """, (ids, ids))
            rows = cur.fetchall()
            links = question_banks.bank_links(cur, [row[0] for row in rows])

        items = []
        for row in rows:
            questions = question_banks.stored_questions(row[7])
            items.append({
                'id': row[0], 'filename': row[1], 'description': row[2],
                'tags': row[3], 'is_active': row[4],
                'created_at': str(row[5]) if row[5] else None,
                'uploaded_by': row[6], 'questions_count': len(questions),
                'incomplete_count': question_banks.incomplete_count(questions),
                **links[row[0]],
            })

        return jsonify(list_response(items, total, query))

    except ListQueryError as exc:
        return jsonify({'status': 'error', 'message': str(exc)}), 400
    except Exception as e:
        logger.error(f"[CUSTOM QB] List failed: {e}")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500


@admin_content_bp.route('/question-bank/<int:qb_id>', methods=['GET'])
@require_permission('question_banks:manage')
def get_question_bank(qb_id):
    try:
        with db_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT qb.id, qb.original_filename, qb.description, qb.tags,
                       qb.is_active, qb.created_at, qb.parsed_questions, qb.questions_text,
                       u.name as uploaded_by_name
                FROM custom_question_bank qb
                LEFT JOIN users u ON qb.uploaded_by = u.id
                WHERE qb.id = %s
            """, (qb_id,))
            row = cur.fetchone()
            if not row:
                return jsonify({'status': 'error', 'message': 'Not found'}), 404
            links = question_banks.bank_links(cur, [qb_id])[qb_id]
            statistics = question_banks.question_statistics(cur, qb_id)

        parsed = []
        for question in question_banks.stored_questions(row[6]):
            problem = question_banks.question_problem(question)
            parsed.append({
                **question,
                'correct_index': resolve_correct_index(question),
                'problem': problem,
                'statistics': None if problem else statistics.get(
                    question_banks.question_key(question)
                ),
            })

        return jsonify({'status': 'success', 'data': {
            'id': row[0], 'filename': row[1], 'description': row[2], 'tags': row[3],
            'is_active': row[4], 'created_at': str(row[5]) if row[5] else None,
            'parsed_questions': parsed, 'raw_text_preview': (row[7] or '')[:500],
            'uploaded_by': row[8], 'questions_count': len(parsed), **links
        }})

    except Exception as e:
        logger.error(f"[CUSTOM QB] Get failed: {e}")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500


@admin_content_bp.route('/question-bank/<int:qb_id>', methods=['PUT'])
@require_permission('question_banks:manage')
def update_question_bank(qb_id):
    """Save the reviewed questions, where the bank is used and whether it is active.

    Fields the request leaves out keep their value.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'status': 'error', 'message': 'Invalid request'}), 400
    try:
        questions = (
            question_banks.validate_questions(data['questions']) if 'questions' in data else None
        )
        ids = {
            name: question_banks.validate_ids(data[name], name)
            for name in ('job_ids', 'sector_ids') if name in data
        }
        is_active = data.get('is_active')
        if is_active is not None and not isinstance(is_active, bool):
            raise ValueError('is_active must be true or false')

        with db_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT original_filename, parsed_questions, is_active
                FROM custom_question_bank WHERE id = %s FOR UPDATE
                """,
                (qb_id,),
            )
            row = cur.fetchone()
            if not row:
                return jsonify({'status': 'error', 'message': 'Not found'}), 404
            stored = question_banks.stored_questions(row[1])
            if questions is None:
                questions = stored
            if is_active is None:
                is_active = row[2]
            # A bank from before the review step may be active with unfinished
            # questions; they are never used, and saving asks to finish them.
            if is_active and (problem := question_banks.activation_problem(questions)):
                raise ValueError(problem)

            links = question_banks.bank_links(cur, [qb_id])[qb_id]
            before = {
                'job_ids': sorted(link['id'] for link in links['jobs']),
                'sector_ids': sorted(link['id'] for link in links['sectors']),
            }
            after = {**before, **ids}
            if after != before:
                question_banks.replace_links(cur, qb_id, after['job_ids'], after['sector_ids'])
            cur.execute(
                """
                UPDATE custom_question_bank
                SET parsed_questions = %s, is_active = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (Json(questions), is_active, qb_id),
            )
            changes = audit_trail.changes(
                {**before, 'is_active': row[2], 'questions': stored},
                {**after, 'is_active': is_active, 'questions': questions},
                hidden=('questions',),
            )
            if changes:
                audit_trail.record(
                    cur, 'update_question_bank', entity_type='question_bank', entity_id=qb_id,
                    actor_id=get_jwt_identity(),
                    details={'filename': row[0], 'questions': len(questions)}, changes=changes,
                )
            conn.commit()
        return jsonify({'status': 'success', 'message': 'Question bank saved'})
    except ValueError as error:
        return jsonify({'status': 'error', 'message': str(error)}), 400
    except Exception:
        logger.exception("[CUSTOM QB] Update failed")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500


@admin_content_bp.route('/question-bank/<int:qb_id>', methods=['DELETE'])
@require_permission('question_banks:manage')
def delete_question_bank(qb_id):
    try:
        with db_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT file_path, original_filename,
                       jsonb_array_length(COALESCE(parsed_questions, '[]'::jsonb))
                FROM custom_question_bank
                WHERE id = %s
                FOR UPDATE
                """,
                (qb_id,),
            )
            row = cur.fetchone()
            if not row:
                return jsonify({'status': 'error', 'message': 'Not found'}), 404

            filepath = row[0]
            cur.execute("DELETE FROM custom_question_bank WHERE id = %s", (qb_id,))
            audit_trail.record(
                cur, 'delete_question_bank', entity_type='question_bank', entity_id=qb_id,
                actor_id=get_jwt_identity(),
                details={'filename': row[1], 'questions': row[2] or 0},
            )
            conn.commit()

        if filepath and os.path.exists(filepath):
            with contextlib.suppress(Exception):
                os.remove(filepath)

        return jsonify({'status': 'success', 'message': 'Question bank deleted'})

    except Exception as e:
        logger.error(f"[CUSTOM QB] Delete failed: {e}")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500


@admin_content_bp.route('/question-bank/<int:qb_id>/toggle', methods=['PATCH'])
@require_permission('question_banks:manage')
def toggle_question_bank(qb_id):
    try:
        with db_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT is_active, parsed_questions FROM custom_question_bank "
                "WHERE id = %s FOR UPDATE",
                (qb_id,),
            )
            row = cur.fetchone()
            if not row:
                return jsonify({'status': 'error', 'message': 'Not found'}), 404
            is_active = not row[0]
            problem = is_active and question_banks.activation_problem(
                question_banks.stored_questions(row[1])
            )
            if problem:
                return jsonify({'status': 'error', 'message': problem}), 409
            cur.execute(
                "UPDATE custom_question_bank "
                "SET is_active = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                (is_active, qb_id),
            )
            audit_trail.record(
                cur, 'toggle_question_bank', entity_type='question_bank', entity_id=qb_id,
                actor_id=get_jwt_identity(),
                changes=audit_trail.changes({'is_active': row[0]}, {'is_active': is_active}),
            )
            conn.commit()

        return jsonify({'status': 'success', 'is_active': is_active})

    except Exception as e:
        logger.error(f"[CUSTOM QB] Toggle failed: {e}")
        return jsonify({'status': 'error', 'message': 'Internal server error'}), 500
