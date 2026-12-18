"""Safety and validation contracts for admin content ingestion."""

import io
import json
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from flask_jwt_extended import create_access_token

import admin_content
from admin_content import (
    _normalize_parsed_questions,
    extract_resume_zip,
    inspect_resume_zip,
)
from app import app


class _AuditedQueue:
    """Stands in for the database while an upload is queued and audited."""

    def __init__(self, monkeypatch, task_id):
        self.task_id = task_id
        self.queued = []
        self.audits = []
        self.commits = 0
        self.woken = 0
        queue = self

        class Cursor:
            @staticmethod
            def execute(query, params=None):
                if "INSERT INTO audit_log" in query:
                    queue.audits.append(params)

        class Connection:
            cursor_instance = Cursor()

            def cursor(self):
                return self.cursor_instance

            @staticmethod
            def commit():
                queue.commits += 1

        @contextmanager
        def connection():
            yield Connection()

        def enqueue(kind, **kwargs):
            assert kwargs.pop("cursor") is Connection.cursor_instance
            self.queued.append((kind, kwargs))
            return self.task_id

        monkeypatch.setattr(admin_content, "db_connection", connection)
        monkeypatch.setattr(admin_content, "enqueue_task", enqueue)
        monkeypatch.setattr(admin_content, "wake_tasks", self._wake)

    def _wake(self):
        self.woken += 1


def _admin_headers():
    with app.app_context():
        token = create_access_token(
            identity="1",
            additional_claims={"role": "admin", "name": "Admin"},
        )
    return {"Authorization": f"Bearer {token}"}


def _write_zip(path, members):
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)


def test_zip_extraction_rejects_path_traversal(tmp_path):
    archive_path = tmp_path / "unsafe.zip"
    destination = tmp_path / "extract"
    destination.mkdir()
    _write_zip(archive_path, {"../outside.pdf": b"resume"})

    with pytest.raises(ValueError, match="unsafe file path"):
        extract_resume_zip(archive_path, destination)
    with pytest.raises(ValueError, match="unsafe file path"):
        inspect_resume_zip(archive_path)

    assert not (tmp_path / "outside.pdf").exists()


def test_zip_extraction_only_materializes_supported_resumes(tmp_path):
    archive_path = tmp_path / "resumes.zip"
    destination = tmp_path / "extract"
    destination.mkdir()
    _write_zip(
        archive_path,
        {
            "engineering/Alice Resume.pdf": b"pdf-content",
            "notes.txt": b"not a resume",
        },
    )

    # The request only reads the archive's directory; the task unpacks it.
    assert inspect_resume_zip(archive_path) == ["engineering/Alice Resume.pdf"]
    assert list(destination.iterdir()) == []

    extracted = extract_resume_zip(archive_path, destination)

    assert len(extracted) == 1
    assert extracted[0][1] == "engineering/Alice Resume.pdf"
    assert Path(extracted[0][0]).read_bytes() == b"pdf-content"


def test_question_normalization_rejects_non_list_provider_output():
    with pytest.raises(ValueError, match="did not return a list"):
        _normalize_parsed_questions({"question": "Not a list"})


def test_question_normalization_bounds_and_defaults_fields():
    normalized = _normalize_parsed_questions(
        [{"question": "  What is Python?  ", "options": "invalid", "difficulty": "unknown"}]
    )

    assert normalized == [{
        "question": "What is Python?",
        "options": None,
        "correct_answer": None,
        "category": "custom",
        "difficulty": "medium",
    }]


def test_ai_enhance_requires_json_object():
    response = app.test_client().post(
        "/api/admin/ai-enhance",
        headers=_admin_headers(),
        data="not-json",
        content_type="text/plain",
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == "A JSON object is required"


def test_ai_enhance_says_so_at_once_when_no_provider_is_configured(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        admin_content, "enqueue_task", lambda *_a, **_k: pytest.fail("queued doomed work")
    )

    response = app.test_client().post(
        "/api/admin/ai-enhance",
        headers=_admin_headers(),
        json={"type": "job", "title": "Engineer", "description": "Builds things"},
    )

    assert response.status_code == 503
    assert response.get_json()["message"] == "AI enhancement is not configured"


def test_ai_enhance_queues_the_provider_call(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    queued = []
    monkeypatch.setattr(
        admin_content,
        "enqueue_task",
        lambda kind, **kwargs: queued.append((kind, kwargs)) or 12,
    )

    response = app.test_client().post(
        "/api/admin/ai-enhance",
        headers=_admin_headers(),
        json={"type": "sector", "title": " Sales ", "description": {"focus": ["B2B", "SaaS"]}},
    )

    assert response.status_code == 202
    assert response.get_json()["data"]["task"] == {
        "id": 12, "kind": "text_enhance", "state": "queued",
    }
    assert queued == [(
        "text_enhance",
        {
            "payload": {"type": "sector", "title": "Sales", "description": "Focus:\n- B2B\n- SaaS"},
            "created_by": 1,
        },
    )]


def test_bulk_upload_rejects_rar_archives():
    response = app.test_client().post(
        "/api/admin/bulk-upload",
        headers=_admin_headers(),
        data={"file": (io.BytesIO(b"not-rar"), "resumes.rar")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == "Please upload a .zip file"


def _zip_bytes(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    buffer.seek(0)
    return buffer


def _bulk_target(monkeypatch, tmp_path):
    monkeypatch.setattr(
        admin_content,
        "_fetch_job_for_bulk",
        lambda _job_id: ({"skills": []}, {"id": 3, "title": "Engineer", "department": "Tech"}),
    )
    monkeypatch.setattr(
        admin_content, "get_upload_subdirectory", lambda *args, **kwargs: tmp_path
    )


def test_bulk_upload_queues_the_archive_and_answers_at_once(monkeypatch, tmp_path):
    _bulk_target(monkeypatch, tmp_path)
    queue = _AuditedQueue(monkeypatch, 40)
    queued = queue.queued

    response = app.test_client().post(
        "/api/admin/bulk-upload",
        headers=_admin_headers(),
        data={
            "job_id": "3",
            "file": (_zip_bytes({"a.pdf": b"%PDF-1", "b.docx": b"docx", "notes.txt": b"x"}), "Batch 1.zip"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 202
    data = response.get_json()["data"]
    assert data["task"] == {"id": 40, "kind": "bulk_upload", "state": "queued"}
    assert data["summary"]["total"] == 2
    assert data["summary"]["job"]["title"] == "Engineer"
    ((kind, kwargs),) = queued
    assert kind == "bulk_upload"
    assert kwargs["created_by"] == 1
    assert kwargs["payload"]["job_id"] == 3
    assert kwargs["payload"]["upload_name"] == "Batch_1.zip"
    # The archive is kept, unopened, for the task.
    (stored,) = tmp_path.iterdir()
    assert kwargs["payload"]["archive"] == str(stored)
    assert zipfile.is_zipfile(stored)
    # The upload is audited in the task's transaction, then the runner is woken.
    (audit,) = queue.audits
    assert audit[0] == 1 and audit[2:5] == ("bulk_upload", "background_task", 40)
    details = json.loads(audit[5])
    assert {key: details[key] for key in ("job_id", "resume_files", "upload_name")} == {
        "job_id": 3, "resume_files": 2, "upload_name": "Batch_1.zip",
    }
    assert (queue.commits, queue.woken) == (1, 1)


@pytest.mark.parametrize(
    ("archive", "message"),
    [
        (_zip_bytes({"notes.txt": b"x"}), "No PDF or DOCX files found in the archive"),
        (io.BytesIO(b"not a zip"), "Invalid or corrupted archive file"),
        (_zip_bytes({"../escape.pdf": b"x"}), "Archive contains an unsafe file path"),
    ],
)
def test_bulk_upload_refuses_archives_it_cannot_use_and_keeps_nothing(
    monkeypatch, tmp_path, archive, message
):
    _bulk_target(monkeypatch, tmp_path)
    monkeypatch.setattr(
        admin_content, "enqueue_task", lambda *_a, **_k: pytest.fail("queued a bad archive")
    )

    response = app.test_client().post(
        "/api/admin/bulk-upload",
        headers=_admin_headers(),
        data={"job_id": "3", "file": (archive, "resumes.zip")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == message
    assert list(tmp_path.iterdir()) == []


def test_question_bank_upload_saves_the_file_and_queues_its_parsing(monkeypatch, tmp_path):
    monkeypatch.setattr(
        admin_content, "get_upload_subdirectory", lambda *args, **kwargs: tmp_path
    )
    queue = _AuditedQueue(monkeypatch, 8)
    queued = queue.queued

    response = app.test_client().post(
        "/api/admin/question-bank/upload",
        headers=_admin_headers(),
        data={
            "file": (io.BytesIO(b"question bank"), "Java Questions.pdf"),
            "description": "Core Java",
            "tags": "java",
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 202
    assert response.get_json()["data"]["task"]["id"] == 8
    ((kind, kwargs),) = queued
    (stored,) = tmp_path.iterdir()
    assert kind == "question_bank"
    assert kwargs == {
        "payload": {
            "file_path": str(stored),
            "original_filename": "Java_Questions.pdf",
            "description": "Core Java",
            "tags": "java",
        },
        "created_by": 1,
    }
    assert stored.read_bytes() == b"question bank"
    (audit,) = queue.audits
    assert audit[2:5] == ("upload_question_bank", "background_task", 8)
    assert json.loads(audit[5])["filename"] == "Java_Questions.pdf"


def test_question_bank_upload_removes_the_file_when_it_cannot_be_queued(monkeypatch, tmp_path):
    monkeypatch.setattr(
        admin_content, "get_upload_subdirectory", lambda *args, **kwargs: tmp_path
    )

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("database down")

    queue = _AuditedQueue(monkeypatch, 8)
    monkeypatch.setattr(admin_content, "enqueue_task", unavailable)

    response = app.test_client().post(
        "/api/admin/question-bank/upload",
        headers=_admin_headers(),
        data={"file": (io.BytesIO(b"question bank"), "questions.docx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 500
    assert list(tmp_path.iterdir()) == []
    assert (queue.audits, queue.commits) == ([], 0)


def test_question_bank_mcqs_parse_without_an_ai_provider():
    questions = admin_content._parse_mcq_blocks(
        "1. What does CRM stand for\nin sales?\n"
        "a. Customer Relationship Management\nb. Client Revenue Model\n"
        "c. Cost Reduction Method\nd. Contract Review Meeting\nCorrect answer: (a)\n"
        "2. An open question without options?\n"
    )

    assert questions == [{
        "question": "What does CRM stand for in sales?",
        "options": ["Customer Relationship Management", "Client Revenue Model",
                    "Cost Reduction Method", "Contract Review Meeting"],
        "correct_answer": "Customer Relationship Management",
        "category": "custom",
        "difficulty": "medium",
    }]


def test_question_bank_text_includes_tables_and_skips_blank_lines(tmp_path):
    from docx import Document

    document = Document()
    for paragraph in ("1. What is Python?", "", "A) A language"):
        document.add_paragraph(paragraph)
    table = document.add_table(rows=1, cols=1)
    table.rows[0].cells[0].text = "Answer: A"
    path = tmp_path / "bank.docx"
    document.save(path)

    assert admin_content.read_question_bank_text(str(path)) == (
        "1. What is Python?\nA) A language\nAnswer: A"
    )


def test_an_oversized_question_bank_is_refused(monkeypatch, tmp_path):
    from docx import Document

    document = Document()
    document.add_paragraph("Q" * 200)
    path = tmp_path / "bank.docx"
    document.save(path)
    monkeypatch.setattr(admin_content, "MAX_QUESTION_TEXT_CHARS", 100)
    monkeypatch.delenv("DOCUMENT_PARSE_MAX_PAGES", raising=False)

    with pytest.raises(ValueError, match="too large. Keep it under 100 characters and 100 pages"):
        admin_content.read_question_bank_text(str(path))


def test_no_admin_content_route_reads_documents_or_calls_the_ai_provider():
    import inspect
    import re

    for route in (
        admin_content.bulk_upload_resumes,
        admin_content.ai_enhance_text,
        admin_content.upload_question_bank,
    ):
        source = inspect.getsource(route)
        for slow_call in (
            "read_question_bank_text", "read_document", "parse_questions_from_text",
            "enhance_text", "extract_resume_zip", "_create_openai_client",
        ):
            assert not re.search(rf"\b{slow_call}\(", source), (route.__name__, slow_call)
