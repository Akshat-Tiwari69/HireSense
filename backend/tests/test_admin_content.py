"""Safety and validation contracts for admin content ingestion."""

import io
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from flask_jwt_extended import create_access_token

import admin_content
from admin_content import (
    _extract_resume_zip,
    _normalize_parsed_questions,
    _process_single_resume,
)
from app import app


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
        _extract_resume_zip(archive_path, destination)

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

    extracted = _extract_resume_zip(archive_path, destination)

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
    with app.app_context():
        token = create_access_token(
            identity="1",
            additional_claims={"role": "admin", "name": "Admin"},
        )

    response = app.test_client().post(
        "/api/admin/ai-enhance",
        headers={"Authorization": f"Bearer {token}"},
        data="not-json",
        content_type="text/plain",
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == "A JSON object is required"


def test_bulk_upload_rejects_rar_archives():
    with app.app_context():
        token = create_access_token(
            identity="1",
            additional_claims={"role": "admin", "name": "Admin"},
        )

    response = app.test_client().post(
        "/api/admin/bulk-upload",
        headers={"Authorization": f"Bearer {token}"},
        data={"file": (io.BytesIO(b"not-rar"), "resumes.rar")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == "Please upload a .zip file"


def test_unreadable_bulk_resume_has_no_fake_shortlist_decision(monkeypatch, tmp_path):
    import resume_parser

    resume_path = tmp_path / "unreadable.pdf"
    resume_path.write_bytes(b"not-a-real-pdf")
    captured = {}

    # A scanned resume: the file opens but holds no text.
    monkeypatch.setattr(resume_parser, "read_resume_text", lambda _path: "")
    monkeypatch.setattr(resume_parser, "parse_resume", lambda *_args: {})

    def fake_insert_candidate_application(**kwargs):
        captured.update(kwargs)
        return 17

    monkeypatch.setattr(
        admin_content,
        "insert_candidate_application",
        fake_insert_candidate_application,
    )

    result = _process_single_resume(
        str(resume_path),
        resume_path.name,
        {"skills": [], "min_experience": 0},
        {"title": "Engineer"},
        3,
    )

    assert result["status"] == "success"
    assert captured["parsed_data"]["shortlist_status"] is None


def test_question_bank_persists_one_canonical_filename(monkeypatch, tmp_path):
    class Cursor:
        def execute(self, query, params):
            self.query = " ".join(query.split())
            self.params = params

        @staticmethod
        def fetchone():
            return (17,)

    class Connection:
        def __init__(self):
            self.cursor_instance = Cursor()

        def cursor(self):
            return self.cursor_instance

        def commit(self):
            pass

    connection = Connection()

    @contextmanager
    def fake_db_connection():
        yield connection

    monkeypatch.setattr(admin_content, "db_connection", fake_db_connection)
    monkeypatch.setattr(
        admin_content, "get_upload_subdirectory", lambda *args, **kwargs: tmp_path
    )
    monkeypatch.setattr(
        admin_content, "_extract_text_from_file", lambda *args: "Q" * 40
    )
    monkeypatch.setattr(
        admin_content,
        "_parse_questions_from_text",
        lambda *args: [{"question": "What is Python?"}],
    )

    with app.app_context():
        token = create_access_token(
            identity="1",
            additional_claims={"role": "admin", "name": "Admin"},
        )

    response = app.test_client().post(
        "/api/admin/question-bank/upload",
        headers={"Authorization": f"Bearer {token}"},
        data={"file": (io.BytesIO(b"question bank"), "questions.pdf")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 201
    assert "(original_filename, file_path" in connection.cursor_instance.query
    assert "(filename, original_filename" not in connection.cursor_instance.query
    assert len(connection.cursor_instance.params) == 7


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


def _readable_bulk_resume(monkeypatch, tmp_path):
    import resume_analyzer
    import resume_parser

    resume_path = tmp_path / "asha.pdf"
    resume_path.write_bytes(b"%PDF-1.7 fixture")

    monkeypatch.setattr(
        resume_parser,
        "read_resume_text",
        lambda _path: "Asha Verma, asha@example.test, Python and PostgreSQL. " * 3,
    )
    monkeypatch.setattr(
        resume_parser,
        "parse_resume",
        lambda *_args: {"name": "Asha Verma", "email": "asha@example.test", "skills": []},
    )
    monkeypatch.setattr(
        resume_analyzer.ResumeAnalyzer, "extract_resume_data", lambda *_args: None
    )
    monkeypatch.setattr(
        resume_analyzer,
        "analyze_resume",
        lambda **_kwargs: {"pros": [], "cons": [], "overall_assessment": ""},
    )
    return resume_path


def test_bulk_upload_skips_a_person_already_applied_for_this_role(monkeypatch, tmp_path):
    resume_path = _readable_bulk_resume(monkeypatch, tmp_path)
    lookups = []

    def existing(email, job_id):
        lookups.append((email, job_id))
        return {"id": 41}

    monkeypatch.setattr(admin_content, "get_application_for_job", existing)
    monkeypatch.setattr(
        admin_content,
        "insert_candidate_application",
        lambda **_kwargs: pytest.fail("a duplicate application must not be stored"),
    )

    result = _process_single_resume(
        str(resume_path), resume_path.name, {"skills": [], "min_experience": 0},
        {"title": "Engineer"}, 3,
    )

    assert lookups == [("asha@example.test", 3)]
    assert result["status"] == "duplicate"
    assert result["error"] == "Already applied for this role (ID: 41)"
    assert not resume_path.exists()


def test_bulk_upload_reports_a_concurrent_duplicate_instead_of_failing(monkeypatch, tmp_path):
    from candidate_db import DuplicateApplicationError

    resume_path = _readable_bulk_resume(monkeypatch, tmp_path)
    monkeypatch.setattr(admin_content, "get_application_for_job", lambda *_args: None)

    def duplicate(**_kwargs):
        raise DuplicateApplicationError("private detail")

    monkeypatch.setattr(admin_content, "insert_candidate_application", duplicate)

    result = _process_single_resume(
        str(resume_path), resume_path.name, {"skills": [], "min_experience": 0},
        {"title": "Engineer"}, 3,
    )

    assert result["status"] == "duplicate"
    assert result["error"] == "Already applied for this role"
    assert not resume_path.exists()


def test_a_bulk_resume_the_reader_gives_up_on_is_reported_and_removed(monkeypatch, tmp_path):
    import resume_parser
    from document_text import DocumentTextError

    resume_path = tmp_path / "slow.pdf"
    resume_path.write_bytes(b"%PDF-1.7 fixture")

    def give_up(_path):
        raise DocumentTextError("too_slow")

    monkeypatch.setattr(resume_parser, "read_resume_text", give_up)
    monkeypatch.setattr(resume_parser, "parse_resume", lambda *_args: {})
    monkeypatch.setattr(
        admin_content,
        "insert_candidate_application",
        lambda **_kwargs: pytest.fail("an unread resume must not be stored"),
    )

    result = _process_single_resume(
        str(resume_path), "slow.pdf", {"skills": [], "min_experience": 0}, {"title": "Engineer"}, 3
    )

    assert result["status"] == "error"
    assert result["error"] == "Could not read this resume. The file took too long to read."
    assert not resume_path.exists()


def test_question_bank_text_includes_tables_and_skips_blank_lines(tmp_path):
    from docx import Document

    document = Document()
    for paragraph in ("1. What is Python?", "", "A) A language"):
        document.add_paragraph(paragraph)
    table = document.add_table(rows=1, cols=1)
    table.rows[0].cells[0].text = "Answer: A"
    path = tmp_path / "bank.docx"
    document.save(path)

    assert admin_content._extract_text_from_file(str(path)) == (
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
        admin_content._extract_text_from_file(str(path))


@pytest.mark.parametrize(("reason", "status"), [("busy", 503), ("too_slow", 400)])
def test_a_question_bank_the_reader_gives_up_on_is_refused(monkeypatch, tmp_path, reason, status):
    from document_text import DocumentTextError

    def give_up(*_args):
        raise DocumentTextError(reason)

    monkeypatch.setattr(
        admin_content, "get_upload_subdirectory", lambda *args, **kwargs: tmp_path
    )
    monkeypatch.setattr(admin_content, "_extract_text_from_file", give_up)
    with app.app_context():
        token = create_access_token(
            identity="1",
            additional_claims={"role": "admin", "name": "Admin"},
        )

    response = app.test_client().post(
        "/api/admin/question-bank/upload",
        headers={"Authorization": f"Bearer {token}"},
        data={"file": (io.BytesIO(b"question bank"), "questions.pdf")},
        content_type="multipart/form-data",
    )

    assert response.status_code == status
    assert response.get_json()["message"] == str(DocumentTextError(reason))
    assert list(tmp_path.iterdir()) == []
