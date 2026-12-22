"""The work background tasks do: screening resumes, unpacking uploads, questions."""

import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest

import task_handlers
from ai_provider import AIUnavailable
from background_tasks import PermanentTaskError, RetryableTaskError, Task, TaskCancelled
from candidate_db import DuplicateApplicationError
from document_text import DocumentTextError
from public_errors import GENERIC_MESSAGE, InputError


def _task(kind, payload=None, **fields):
    defaults = {
        "id": 70, "kind": kind, "payload": payload or {}, "attempts": 1,
        "max_attempts": 3, "priority": 3,
    }
    defaults.update(fields)
    return Task(**defaults)


@pytest.fixture
def uploads(monkeypatch, tmp_path):
    root = tmp_path / "uploads"
    root.mkdir()
    monkeypatch.setenv("UPLOAD_FOLDER", str(root))
    return root


SCREENED = {
    "text_found": True,
    "parsed": {
        "name": "Asha Verma", "email": "asha@example.test", "phone": "+91 98765 43210",
        "skills": ["Python"], "experience": 4, "education": "BSc", "match_score": 81,
    },
    "analysis": {
        "pros": ["Python depth"], "cons": ["No cloud work"],
        "overall_assessment": "Strong backend fit.", "recommendation": "Strong Match",
    },
}

NO_TEXT = {
    "text_found": False,
    "parsed": {"skills": [], "experience": 0, "education": "", "name": "", "email": "",
               "phone": "", "match_score": 0},
    "analysis": None,
}


# --------------------------------------------------------------------------
# resume_analysis
# --------------------------------------------------------------------------


def _application(monkeypatch, uploads, **overrides):
    resume = uploads / "resume.pdf"
    resume.write_bytes(b"%PDF-1.7")
    candidate = {"id": 5, "resume_path": str(resume), "applied_job_id": 3, **overrides}
    monkeypatch.setattr(task_handlers, "get_candidate_by_id", lambda _id: candidate)
    monkeypatch.setattr(
        task_handlers, "job_requirements", lambda job_id: {"id": job_id, "title": "Engineer",
                                                          "skills": ["Python"],
                                                          "preferred_skills": [],
                                                          "min_experience": 2}
    )
    return resume


def test_resume_analysis_saves_the_scores_on_the_application(monkeypatch, uploads):
    resume = _application(monkeypatch, uploads, name="Asha Rao")
    screened, recorded = [], []
    monkeypatch.setattr(
        task_handlers, "screen_resume",
        lambda path, requirements, names: screened.append((path, requirements["title"], names)) or SCREENED,
    )
    monkeypatch.setattr(
        task_handlers, "record_application_analysis",
        lambda *args, **kwargs: recorded.append((args, kwargs)) or True,
    )

    result = task_handlers.analyse_application(
        _task("resume_analysis", {"fill_name": True}, subject_type="candidate", subject_id=5)
    )

    assert screened == [(str(resume), "Engineer", ("Asha Rao",))]
    ((args, kwargs),) = recorded
    assert args == (
        5, SCREENED["parsed"], "Strong backend fit.", "Python depth", "No cloud work",
    )
    assert kwargs == {"fill_name": True}
    assert result == {"match_score": 81, "recommendation": "Strong Match", "text_found": True}


def test_resume_analysis_of_a_scan_asks_for_manual_review(monkeypatch, uploads):
    _application(monkeypatch, uploads)
    monkeypatch.setattr(task_handlers, "screen_resume", lambda *_args, **_kwargs: NO_TEXT)
    recorded = []
    monkeypatch.setattr(
        task_handlers, "record_application_analysis",
        lambda *args, **kwargs: recorded.append(args) or True,
    )

    result = task_handlers.analyse_application(
        _task("resume_analysis", subject_type="candidate", subject_id=5)
    )

    assert recorded[0][2:] == (task_handlers.NO_TEXT_REASONING, None, None)
    assert result["text_found"] is False


def test_resume_analysis_of_a_deleted_application_is_cancelled(monkeypatch):
    monkeypatch.setattr(task_handlers, "get_candidate_by_id", lambda _id: None)

    with pytest.raises(TaskCancelled, match="deleted"):
        task_handlers.analyse_application(
            _task("resume_analysis", subject_type="candidate", subject_id=5)
        )


def test_resume_analysis_refuses_a_file_outside_the_uploads(monkeypatch, uploads, tmp_path):
    outside = tmp_path / "elsewhere.pdf"
    outside.write_bytes(b"%PDF-1.7")
    _application(monkeypatch, uploads, resume_path=str(outside))

    with pytest.raises(PermanentTaskError, match="outside the upload folder"):
        task_handlers.analyse_application(
            _task("resume_analysis", subject_type="candidate", subject_id=5)
        )


@pytest.mark.parametrize(
    ("reason", "outcome"),
    [
        ("busy", RetryableTaskError),
        ("too_slow", RetryableTaskError),
        ("failed", RetryableTaskError),
        ("unreadable", PermanentTaskError),
        ("too_large", PermanentTaskError),
    ],
)
def test_resume_reading_problems_retry_only_when_a_later_try_can_help(
    monkeypatch, uploads, reason, outcome
):
    _application(monkeypatch, uploads)

    def give_up(*_args, **_kwargs):
        raise DocumentTextError(reason)

    monkeypatch.setattr(task_handlers, "screen_resume", give_up)

    with pytest.raises(outcome, match=str(DocumentTextError(reason))):
        task_handlers.analyse_application(
            _task("resume_analysis", subject_type="candidate", subject_id=5)
        )


# --------------------------------------------------------------------------
# bulk_upload
# --------------------------------------------------------------------------


class Cursor:
    def __init__(self, fetchone=None):
        self.queries = []
        self._fetchone = fetchone

    def execute(self, query, params=None):
        self.queries.append((" ".join(query.split()), params))

    def fetchone(self):
        return self._fetchone


class Connection:
    def __init__(self, fetchone=None):
        self.cursor_instance = Cursor(fetchone)
        self.commits = 0

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.commits += 1


def _fake_db(monkeypatch, fetchone=None):
    connection = Connection(fetchone)

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(task_handlers, "db_connection", fake_db_connection)
    return connection


def _archive(uploads, members):
    bulk = uploads / "bulk"
    bulk.mkdir(exist_ok=True)
    path = bulk / "upload.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def _bulk_role(monkeypatch, job=True):
    monkeypatch.setattr(
        task_handlers, "job_requirements",
        lambda job_id: {"id": job_id, "title": "Engineer", "skills": [], "preferred_skills": [],
                        "min_experience": 0} if job else None,
    )


def test_bulk_upload_unpacks_the_archive_into_one_task_per_resume(monkeypatch, uploads):
    archive = _archive(uploads, {"a/Asha.pdf": b"%PDF-a", "Ravi.docx": b"docx", "x.txt": b"x"})
    _bulk_role(monkeypatch)
    monkeypatch.setattr(task_handlers, "_child_count", lambda _task_id: 0)
    connection = _fake_db(monkeypatch)
    queued, woken = [], []
    monkeypatch.setattr(
        task_handlers, "enqueue", lambda kind, **kwargs: queued.append((kind, kwargs)) or 1
    )
    monkeypatch.setattr(task_handlers, "wake", lambda: woken.append(True))

    result = task_handlers.unpack_bulk_upload(
        _task("bulk_upload", {"archive": str(archive), "job_id": 3}, created_by=2)
    )

    assert result == {"total": 2, "job": {"id": 3, "title": "Engineer"}}
    assert [kwargs["payload"]["filename"] for _kind, kwargs in queued] == ["a/Asha.pdf", "Ravi.docx"]
    for kind, kwargs in queued:
        assert kind == "resume_import"
        assert kwargs["parent_id"] == 70 and kwargs["created_by"] == 2
        assert kwargs["cursor"] is connection.cursor_instance
        staged = Path(kwargs["payload"]["path"])
        assert staged.parent == uploads / "bulk" / "task-70"
        assert staged.is_file()
    assert connection.commits == 1
    assert woken == [True]
    assert not archive.exists()


def test_bulk_upload_run_again_does_not_unpack_twice(monkeypatch, uploads):
    archive = _archive(uploads, {"a.pdf": b"%PDF-a"})
    monkeypatch.setattr(task_handlers, "_child_count", lambda _task_id: 4)
    monkeypatch.setattr(
        task_handlers, "extract_resume_zip", lambda *_a: pytest.fail("unpacked twice")
    )

    result = task_handlers.unpack_bulk_upload(
        _task("bulk_upload", {"archive": str(archive), "job_id": 3})
    )

    assert result["total"] == 4


@pytest.mark.parametrize(
    ("members", "job", "message"),
    [
        ({"a.pdf": b"%PDF"}, False, "The selected role was deleted."),
        ({"notes.txt": b"x"}, True, "No PDF or DOCX files found in the archive."),
    ],
)
def test_bulk_upload_failures_that_retrying_cannot_fix(monkeypatch, uploads, members, job, message):
    archive = _archive(uploads, members)
    _bulk_role(monkeypatch, job=job)
    monkeypatch.setattr(task_handlers, "_child_count", lambda _task_id: 0)

    with pytest.raises(PermanentTaskError, match=message):
        task_handlers.unpack_bulk_upload(
            _task("bulk_upload", {"archive": str(archive), "job_id": 3})
        )


def test_a_damaged_archive_fails_and_its_files_are_removed(monkeypatch, uploads):
    archive = _archive(uploads, {"a.pdf": b"%PDF" * 1000})
    data = bytearray(archive.read_bytes())
    data[60:80] = b"\0" * 20  # corrupt the stored resume
    archive.write_bytes(bytes(data))
    _bulk_role(monkeypatch)
    monkeypatch.setattr(task_handlers, "_child_count", lambda _task_id: 0)
    task = _task("bulk_upload", {"archive": str(archive), "job_id": 3})

    with pytest.raises(PermanentTaskError, match="damaged"):
        task_handlers.unpack_bulk_upload(task)
    task_handlers._discard_bulk_upload(task)

    assert not archive.exists()
    assert not (uploads / "bulk" / "task-70").exists()


# --------------------------------------------------------------------------
# resume_import
# --------------------------------------------------------------------------


def _staged(uploads, name="1f2e_asha.pdf"):
    staging = uploads / "bulk" / "task-70"
    staging.mkdir(parents=True, exist_ok=True)
    path = staging / name
    path.write_bytes(b"%PDF-1.7")
    return path


def _import_task(staged):
    return _task(
        "resume_import",
        {"path": str(staged), "filename": "people/asha_verma.pdf", "job_id": 3},
        parent_id=69, priority=7,
    )


def _screen(monkeypatch, screening=SCREENED):
    monkeypatch.setattr(task_handlers, "screen_resume", lambda *_args: screening)


def test_a_bulk_resume_becomes_an_application_with_its_file_kept(monkeypatch, uploads):
    staged = _staged(uploads)
    _bulk_role(monkeypatch)
    _screen(monkeypatch)
    monkeypatch.setattr(task_handlers, "find_application_by_resume", lambda _path: None)
    monkeypatch.setattr(task_handlers, "get_application_for_job", lambda *_args: None)
    stored = {}
    monkeypatch.setattr(
        task_handlers, "insert_candidate_application",
        lambda **kwargs: stored.update(kwargs) or 44,
    )

    result = task_handlers.import_bulk_resume(_import_task(staged))

    final = uploads / staged.name
    assert final.read_bytes() == b"%PDF-1.7"
    assert not staged.parent.exists()  # the last resume of the upload
    assert stored["resume_path"] == str(final)
    assert stored["email"] == "asha@example.test"
    assert stored["status"] == "applied"
    assert stored["ai_reasoning"] == "Strong backend fit."
    assert result["status"] == "success"
    assert result["candidate_id"] == 44
    assert result["match_score"] == 81
    assert result["recommendation"] == "Strong Match"


def test_a_bulk_resume_already_stored_by_an_earlier_attempt_is_not_stored_twice(
    monkeypatch, uploads
):
    staged = _staged(uploads)
    monkeypatch.setattr(
        task_handlers, "find_application_by_resume",
        lambda path: {"id": 44, "name": "Asha", "email": "asha@example.test", "match_score": 81}
        if path == str(uploads / staged.name) else None,
    )
    monkeypatch.setattr(
        task_handlers, "screen_resume", lambda *_args: pytest.fail("screened twice")
    )

    result = task_handlers.import_bulk_resume(_import_task(staged))

    assert result["status"] == "success" and result["candidate_id"] == 44


def test_a_bulk_resume_from_someone_who_already_applied_is_skipped(monkeypatch, uploads):
    staged = _staged(uploads)
    _bulk_role(monkeypatch)
    _screen(monkeypatch)
    monkeypatch.setattr(task_handlers, "find_application_by_resume", lambda _path: None)
    monkeypatch.setattr(task_handlers, "get_application_for_job", lambda *_args: {"id": 41})
    monkeypatch.setattr(
        task_handlers, "insert_candidate_application",
        lambda **_kwargs: pytest.fail("a duplicate application must not be stored"),
    )

    result = task_handlers.import_bulk_resume(_import_task(staged))

    assert result["status"] == "duplicate"
    assert result["note"] == "Already applied for this role (ID: 41)"
    assert not staged.exists() and not (uploads / staged.name).exists()


def test_a_bulk_resume_that_loses_a_duplicate_race_is_reported_not_failed(monkeypatch, uploads):
    staged = _staged(uploads)
    _bulk_role(monkeypatch)
    _screen(monkeypatch)
    monkeypatch.setattr(task_handlers, "find_application_by_resume", lambda _path: None)
    monkeypatch.setattr(task_handlers, "get_application_for_job", lambda *_args: None)

    def duplicate(**_kwargs):
        raise DuplicateApplicationError("private detail")

    monkeypatch.setattr(task_handlers, "insert_candidate_application", duplicate)

    result = task_handlers.import_bulk_resume(_import_task(staged))

    assert result["status"] == "duplicate"
    assert result["note"] == "Already applied for this role"
    assert not (uploads / staged.name).exists()


def test_a_bulk_resume_without_text_is_kept_for_manual_review(monkeypatch, uploads):
    staged = _staged(uploads)
    _bulk_role(monkeypatch)
    _screen(monkeypatch, NO_TEXT)
    monkeypatch.setattr(task_handlers, "find_application_by_resume", lambda _path: None)
    monkeypatch.setattr(
        task_handlers, "get_application_for_job", lambda *_a: pytest.fail("looked up a placeholder")
    )
    stored = {}
    monkeypatch.setattr(
        task_handlers, "insert_candidate_application",
        lambda **kwargs: stored.update(kwargs) or 45,
    )

    result = task_handlers.import_bulk_resume(_import_task(staged))

    assert stored["status"] == "absence_of_details"
    assert stored["name"] == "Asha Verma"  # from the file name
    assert stored["email"].endswith("@bulk-upload.local")
    # No fake shortlist decision for a resume nobody could read.
    assert stored["parsed_data"]["match_score"] == 0
    assert stored["pros"] is None and stored["cons"] is None
    assert result["missing"] == ["name", "email"]
    assert result["note"] == "Could not extract text — saved with Absence of Details"


def test_a_bulk_resume_keeps_its_file_for_the_retry_when_saving_fails(monkeypatch, uploads):
    staged = _staged(uploads, "a1_asha.pdf")
    _staged(uploads, "b2_ravi.pdf")  # another resume of the same upload
    _bulk_role(monkeypatch)
    _screen(monkeypatch)
    monkeypatch.setattr(task_handlers, "find_application_by_resume", lambda _path: None)
    monkeypatch.setattr(task_handlers, "get_application_for_job", lambda *_args: None)

    def database_down(**_kwargs):
        raise RuntimeError("connection lost")

    monkeypatch.setattr(task_handlers, "insert_candidate_application", database_down)

    with pytest.raises(RuntimeError):
        task_handlers.import_bulk_resume(_import_task(staged))

    assert staged.is_file()
    assert not (uploads / staged.name).exists()


def test_an_unreadable_bulk_resume_fails_and_its_file_is_deleted(monkeypatch, uploads):
    staged = _staged(uploads)
    _bulk_role(monkeypatch)
    monkeypatch.setattr(task_handlers, "find_application_by_resume", lambda _path: None)

    def unreadable(*_args):
        raise DocumentTextError("unreadable")

    monkeypatch.setattr(task_handlers, "screen_resume", unreadable)
    task = _import_task(staged)

    with pytest.raises(PermanentTaskError, match="could not be read"):
        task_handlers.import_bulk_resume(task)
    task_handlers._discard_import_file(task)

    assert not staged.exists()
    assert not staged.parent.exists()


def test_a_bulk_resume_whose_file_is_gone_cannot_be_retried(monkeypatch, uploads):
    staged = uploads / "bulk" / "task-70" / "gone.pdf"
    monkeypatch.setattr(task_handlers, "find_application_by_resume", lambda _path: None)

    with pytest.raises(PermanentTaskError, match="no longer available"):
        task_handlers.import_bulk_resume(_import_task(staged))


# --------------------------------------------------------------------------
# question_bank
# --------------------------------------------------------------------------


def _bank_file(uploads):
    folder = uploads / "question_banks"
    folder.mkdir()
    path = folder / "abc_java.docx"
    path.write_bytes(b"docx")
    return path


def test_a_question_bank_is_parsed_and_stored(monkeypatch, uploads):
    path = _bank_file(uploads)
    monkeypatch.setattr(task_handlers, "_stored_question_bank", lambda _path: None)
    monkeypatch.setattr(task_handlers, "read_question_bank_text", lambda _path: "1. What? " * 10)
    questions = [{"question": f"Q{index}"} for index in range(5)]
    monkeypatch.setattr(task_handlers, "parse_questions_from_text", lambda _text: questions)
    connection = _fake_db(monkeypatch, fetchone=(17,))

    result = task_handlers.parse_question_bank(
        _task("question_bank", {
            "file_path": str(path), "original_filename": "java.docx",
            "description": "Core Java", "tags": "java",
        }, created_by=2)
    )

    assert result == {
        "id": 17, "filename": "java.docx", "questions_count": 5,
        "parsed_questions": questions[:3], "raw_text_length": 90,
    }
    query, params = connection.cursor_instance.queries[0]
    assert "(original_filename, file_path, questions_text, parsed_questions" in query
    assert "FALSE)" in query  # inactive until reviewed
    assert params[0:2] == ("java.docx", str(path))
    assert params[3].adapted == questions
    assert params[4:] == (2, "Core Java", "java")
    assert connection.commits == 1


def test_a_question_bank_stored_by_an_earlier_attempt_is_returned(monkeypatch, uploads):
    path = _bank_file(uploads)
    monkeypatch.setattr(
        task_handlers, "_stored_question_bank",
        lambda _path: (17, "java.docx", [{"question": "Q"}], 400),
    )
    monkeypatch.setattr(
        task_handlers, "read_question_bank_text", lambda _path: pytest.fail("read twice")
    )

    result = task_handlers.parse_question_bank(_task("question_bank", {"file_path": str(path)}))

    assert result["id"] == 17 and result["questions_count"] == 1


@pytest.mark.parametrize(
    ("text", "questions", "message"),
    [
        ("too short", [], "Could not extract any text from the file."),
        ("A long text without any questions in it at all.", [], "No valid questions were found."),
    ],
)
def test_a_question_bank_without_questions_fails_and_its_file_is_deleted(
    monkeypatch, uploads, text, questions, message
):
    path = _bank_file(uploads)
    monkeypatch.setattr(task_handlers, "_stored_question_bank", lambda _path: None)
    monkeypatch.setattr(task_handlers, "read_question_bank_text", lambda _path: text)
    monkeypatch.setattr(task_handlers, "parse_questions_from_text", lambda _text: questions)
    task = _task("question_bank", {"file_path": str(path)})

    with pytest.raises(PermanentTaskError, match=message):
        task_handlers.parse_question_bank(task)
    task_handlers._discard_question_bank_file(task)

    assert not path.exists()


def test_a_library_error_is_not_shown_as_the_reason(monkeypatch, uploads):
    path = _bank_file(uploads)
    monkeypatch.setattr(task_handlers, "_stored_question_bank", lambda _path: None)

    def broken(_path):
        raise ValueError("invalid literal for int() in /opt/hiresense/reader.py")

    monkeypatch.setattr(task_handlers, "read_question_bank_text", broken)

    with pytest.raises(PermanentTaskError) as failure:
        task_handlers.parse_question_bank(_task("question_bank", {"file_path": str(path)}))

    assert str(failure.value) == GENERIC_MESSAGE


def test_an_oversized_question_bank_fails_with_the_limits(monkeypatch, uploads):
    path = _bank_file(uploads)
    monkeypatch.setattr(task_handlers, "_stored_question_bank", lambda _path: None)

    def too_large(_path):
        raise InputError("The question bank is too large. Keep it under 100,000 characters.")

    monkeypatch.setattr(task_handlers, "read_question_bank_text", too_large)

    with pytest.raises(PermanentTaskError, match="too large"):
        task_handlers.parse_question_bank(_task("question_bank", {"file_path": str(path)}))


# --------------------------------------------------------------------------
# assessment_questions, candidate_match, text_enhance
# --------------------------------------------------------------------------


def _questions_task():
    return _task(
        "assessment_questions",
        {"candidate_skills": ["Python"], "job_skills": ["SQL"], "job_title": "Analyst",
         "is_technical_role": False, "settings": {"mcq_count": 5}, "job_id": 8},
        subject_type="scheduled_assessment", subject_id=12,
    )


def test_assessment_questions_are_generated_and_stored_before_the_start(monkeypatch):
    monkeypatch.setattr(task_handlers, "schedule_question_state", lambda _id: ("scheduled", False))
    generated = []
    questions = {"mcq_questions": [{}] * 10, "coding_problem": None,
                 "psychometric_scenarios": [{}] * 3}
    monkeypatch.setattr(
        task_handlers, "generate_assessment_questions",
        lambda **kwargs: generated.append(kwargs) or questions,
    )
    stored = []
    monkeypatch.setattr(
        task_handlers, "store_prepared_questions",
        lambda schedule_id, data: stored.append((schedule_id, data)) or True,
    )

    result = task_handlers.prepare_assessment_questions(_questions_task())

    assert generated == [{
        "candidate_skills": ["Python"], "job_skills": ["SQL"], "job_title": "Analyst",
        "is_technical_role": False, "settings": {"mcq_count": 5}, "job_id": 8,
    }]
    assert stored == [(12, questions)]
    assert result == {
        "stored": True,
        "sections": [{"key": "knowledge", "count": 10}, {"key": "workstyle", "count": 3}],
    }


@pytest.mark.parametrize(
    ("state", "stored", "outcome"),
    [
        (None, True, TaskCancelled),
        (("in_progress", False), True, TaskCancelled),
        (("scheduled", False), False, TaskCancelled),
    ],
)
def test_assessment_questions_are_dropped_when_the_candidate_started_first(
    monkeypatch, state, stored, outcome
):
    monkeypatch.setattr(task_handlers, "schedule_question_state", lambda _id: state)
    monkeypatch.setattr(
        task_handlers, "generate_assessment_questions", lambda **_kwargs: {"mcq_questions": []}
    )
    monkeypatch.setattr(task_handlers, "store_prepared_questions", lambda *_args: stored)

    with pytest.raises(outcome):
        task_handlers.prepare_assessment_questions(_questions_task())


def test_assessment_questions_already_stored_are_not_generated_again(monkeypatch):
    monkeypatch.setattr(task_handlers, "schedule_question_state", lambda _id: ("scheduled", True))
    monkeypatch.setattr(
        task_handlers, "generate_assessment_questions",
        lambda **_kwargs: pytest.fail("generated twice"),
    )

    assert task_handlers.prepare_assessment_questions(_questions_task()) == {"stored": True}


def test_role_matching_runs_for_the_recruiter_who_asked(monkeypatch):
    import job_routes

    calls = []
    monkeypatch.setattr(
        job_routes, "run_candidate_match",
        lambda *args: calls.append(args) or [{"job_id": 10, "match_score": 88}],
    )

    result = task_handlers.match_application(
        _task("candidate_match", {"sector_id": 2, "ip": "203.0.113.9"},
              subject_type="candidate", subject_id=7, created_by=5)
    )

    assert calls == [(7, 2, 5, "203.0.113.9")]
    assert result == {"matches": [{"job_id": 10, "match_score": 88}]}


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        ("gone", TaskCancelled),
        ("permission", PermanentTaskError),
        ("no jobs", PermanentTaskError),
        ("changed", RetryableTaskError),
    ],
)
def test_role_matching_problems(monkeypatch, error, outcome):
    import job_routes

    errors = {
        "gone": job_routes.MatchSubjectGone("The application was deleted."),
        "permission": PermissionError("own sector"),
        "no jobs": ValueError("No active job postings to match against"),
        "changed": job_routes.ConcurrentJobChangeError("Active jobs changed"),
    }

    def fail(*_args):
        raise errors[error]

    monkeypatch.setattr(job_routes, "run_candidate_match", fail)

    with pytest.raises(outcome):
        task_handlers.match_application(
            _task("candidate_match", subject_type="candidate", subject_id=7)
        )


def test_ai_writing_help_returns_the_polished_text(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        task_handlers, "enhance_text",
        lambda kind, title, description: {"enhanced_title": f"{kind}:{title}:{description}"},
    )

    result = task_handlers.enhance_text_task(
        _task("text_enhance", {"type": "job", "title": "Dev", "description": "Code"})
    )

    assert result == {"enhanced_title": "job:Dev:Code"}


def test_ai_writing_help_explains_provider_problems(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def provider_down(*_args):
        raise TimeoutError("private provider detail")

    monkeypatch.setattr(task_handlers, "enhance_text", provider_down)

    with pytest.raises(PermanentTaskError, match="could not enhance this text") as raised:
        task_handlers.enhance_text_task(_task("text_enhance", {"title": "Dev"}))
    assert "private provider detail" not in str(raised.value)

    def paused(*_args):
        raise AIUnavailable("AI is paused because this month's budget is used.")

    monkeypatch.setattr(task_handlers, "enhance_text", paused)
    with pytest.raises(PermanentTaskError, match="budget is used"):
        task_handlers.enhance_text_task(_task("text_enhance", {"title": "Dev"}))
