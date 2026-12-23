"""Upload-boundary tests for public candidate applications."""

from contextlib import contextmanager
import io
import inspect
import zipfile
from pathlib import Path

import pytest
from flask import Flask

import resume_routes
from candidate_db import DuplicateApplicationError
from privacy_settings import PRIVACY_NOTICE_VERSION

DUPLICATE_MESSAGE = (
    "You have already applied for this role. You can still apply for other open roles."
)


def _write_docx(path, extra_entries=None):
    entries = {
        "[Content_Types].xml": b"<Types/>",
        "_rels/.rels": b"<Relationships/>",
        "word/document.xml": b"<document/>",
    }
    entries.update(extra_entries or {})
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)


def test_pdf_validation_rejects_renamed_arbitrary_file(tmp_path):
    filepath = tmp_path / "resume.pdf"
    filepath.write_bytes(b"this is not a PDF")

    with pytest.raises(resume_routes.UploadValidationError, match="not a real PDF"):
        resume_routes._validate_resume_file(filepath, "pdf")


def test_pdf_validation_requires_header_and_eof_marker(tmp_path):
    filepath = tmp_path / "resume.pdf"
    filepath.write_bytes(b"%PDF-1.7\nminimal fixture\n%%EOF\n")

    resume_routes._validate_resume_file(filepath, "pdf")


def test_resume_validation_enforces_file_limit_independently_of_multipart_size(
    tmp_path, monkeypatch
):
    filepath = tmp_path / "resume.pdf"
    filepath.write_bytes(b"%PDF-1.7\n" + (b"x" * 64) + b"\n%%EOF\n")
    monkeypatch.setattr(resume_routes, "MAX_FILE_SIZE_BYTES", 50)

    with pytest.raises(resume_routes.UploadValidationError, match="10 MB"):
        resume_routes._validate_resume_file(filepath, "pdf")


def test_docx_validation_accepts_required_safe_container(tmp_path):
    filepath = tmp_path / "resume.docx"
    _write_docx(filepath)

    resume_routes._validate_resume_file(filepath, "docx")


def test_docx_validation_rejects_unsafe_paths(tmp_path):
    filepath = tmp_path / "resume.docx"
    _write_docx(filepath, {"../outside.xml": b"unsafe"})

    with pytest.raises(resume_routes.UploadValidationError, match="unsafe file path"):
        resume_routes._validate_resume_file(filepath, "docx")


def test_docx_validation_rejects_excessive_expansion(tmp_path, monkeypatch):
    filepath = tmp_path / "resume.docx"
    _write_docx(filepath, {"word/large.xml": b"x" * 100})
    monkeypatch.setattr(resume_routes, "MAX_DOCX_UNCOMPRESSED_BYTES", 50)

    with pytest.raises(resume_routes.UploadValidationError, match="expands beyond"):
        resume_routes._validate_resume_file(filepath, "docx")


def test_job_application_lookup_excludes_expired_postings(monkeypatch):
    class Cursor:
        query = None

        def execute(self, query, _params):
            self.query = " ".join(query.split())

        def fetchone(self):
            return None

    cursor = Cursor()

    class Connection:
        def cursor(self):
            return cursor

    @contextmanager
    def fake_db_connection():
        yield Connection()

    monkeypatch.setattr(resume_routes, "db_connection", fake_db_connection)

    assert resume_routes._get_job_description_for_id(7) == (None, None)
    assert "closes_at IS NULL OR closes_at > CURRENT_TIMESTAMP" in cursor.query


def test_upload_rejects_invalid_pdf_before_parsing_or_persisting(tmp_path, monkeypatch):
    app = Flask(__name__)
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    app.register_blueprint(resume_routes.resume_bp)

    monkeypatch.setattr(
        resume_routes,
        "_get_job_description_for_id",
        lambda _job_id: (
            {"skills": [], "min_experience": 0, "title": "Engineer"},
            {"id": 7, "title": "Engineer", "department": "Technology"},
        ),
    )

    def unexpected_call(*_args, **_kwargs):
        raise AssertionError("invalid files must be rejected before parsing or persistence")

    monkeypatch.setattr(resume_routes, "insert_pending_application", unexpected_call)
    monkeypatch.setattr(resume_routes, "enqueue_task", unexpected_call)

    response = app.test_client().post(
        "/resume/upload",
        data={
            "job_id": "7",
            "name": "Candidate",
            "email": "candidate@example.test",
            "privacy_notice_version": PRIVACY_NOTICE_VERSION,
            "file": (io.BytesIO(b"not really a pdf"), "resume.pdf"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert "not a real PDF" in response.get_json()["message"]
    assert list(tmp_path.iterdir()) == []


def _active_job(_job_id):
    return (
        {"skills": [], "min_experience": 0, "title": "Engineer"},
        {"id": 7, "title": "Engineer", "department": "Technology"},
    )


def _resume_client(tmp_path):
    app = Flask(__name__)
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    app.register_blueprint(resume_routes.resume_bp)
    return app.test_client()


def _valid_pdf_upload(**fields):
    return {
        "job_id": "7",
        "privacy_notice_version": PRIVACY_NOTICE_VERSION,
        "file": (io.BytesIO(b"%PDF-1.7\nminimal fixture\n%%EOF\n"), "resume.pdf"),
        **fields,
    }


def _record_audits(monkeypatch):
    recorded = []
    monkeypatch.setattr(
        resume_routes.audit_trail,
        "record",
        lambda cursor, action, **fields: recorded.append((cursor, action, fields)),
    )
    return recorded


def test_manual_email_duplicate_is_normalized_and_rejected_before_storing(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(resume_routes, "_get_job_description_for_id", _active_job)
    checked = []

    def existing_application(email, job_id):
        checked.append((email, job_id))
        return {
            "name": "Private Applicant",
            "status": "hired",
            "created_at": "private timestamp",
        }

    def unexpected_call(*_args, **_kwargs):
        raise AssertionError("duplicates must be rejected before anything is stored")

    monkeypatch.setattr(resume_routes, "get_application_for_job", existing_application)
    monkeypatch.setattr(resume_routes, "insert_pending_application", unexpected_call)
    monkeypatch.setattr(resume_routes, "enqueue_task", unexpected_call)

    response = _resume_client(tmp_path).post(
        "/resume/upload",
        data=_valid_pdf_upload(
            name="Candidate",
            email="  Candidate@Example.TEST  ",
            phone="+91 98765 43210",
        ),
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 409
    # The same person may apply for other roles; only this role is a duplicate.
    assert checked == [("candidate@example.test", 7)]
    assert payload == {
        "status": "error",
        "message": DUPLICATE_MESSAGE,
    }
    assert "Private Applicant" not in response.get_data(as_text=True)
    assert "candidate@example.test" not in response.get_data(as_text=True).lower()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("name", "n" * 201, "Name must be 200 characters or fewer"),
        ("email", f"{'e' * 243}@example.test", "Email must be 254 characters or fewer"),
        ("phone", "1" * 33, "Phone must be 32 characters or fewer"),
    ],
)
def test_upload_rejects_oversized_manual_fields_before_database_or_parsing(
    tmp_path, monkeypatch, field, value, message
):
    def unexpected_call(*_args, **_kwargs):
        raise AssertionError("oversized fields must be rejected at the request boundary")

    monkeypatch.setattr(resume_routes, "_get_job_description_for_id", unexpected_call)
    monkeypatch.setattr(resume_routes, "get_application_for_job", unexpected_call)

    fields = {
        "name": "Candidate",
        "email": "candidate@example.test",
        "phone": "+91 98765 43210",
    }
    fields[field] = value
    response = _resume_client(tmp_path).post(
        "/resume/upload",
        data=_valid_pdf_upload(**fields),
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == message
    assert list(tmp_path.iterdir()) == []


def test_unique_constraint_race_returns_the_same_generic_conflict(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(resume_routes, "_get_job_description_for_id", _active_job)
    monkeypatch.setattr(resume_routes, "get_application_for_job", lambda _email, _job_id: None)

    def duplicate_insert(**_kwargs):
        raise DuplicateApplicationError("private database detail")

    monkeypatch.setattr(resume_routes, "insert_pending_application", duplicate_insert)

    response = _resume_client(tmp_path).post(
        "/resume/upload",
        data=_valid_pdf_upload(
            name="Candidate",
            email="candidate@example.test",
            phone="+91 98765 43210",
        ),
        content_type="multipart/form-data",
    )

    assert response.status_code == 409
    assert response.get_json() == {
        "status": "error",
        "message": DUPLICATE_MESSAGE,
    }
    assert list(tmp_path.iterdir()) == []


def test_successful_public_upload_stores_the_application_and_queues_its_analysis(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(resume_routes, "_get_job_description_for_id", _active_job)
    monkeypatch.setattr(resume_routes, "get_application_for_job", lambda _email, _job_id: None)
    stored, queued, woken = {}, [], []

    def store(on_created, **fields):
        stored.update(fields)
        on_created("transaction cursor", 123)
        return 123

    monkeypatch.setattr(resume_routes, "insert_pending_application", store)
    monkeypatch.setattr(
        resume_routes,
        "enqueue_task",
        lambda kind, **kwargs: queued.append((kind, kwargs)) or 9,
    )
    monkeypatch.setattr(resume_routes, "wake_task_runner", lambda: woken.append(True))
    audits = _record_audits(monkeypatch)

    response = _resume_client(tmp_path).post(
        "/resume/upload",
        data=_valid_pdf_upload(
            name="Private Candidate",
            email="Private@Example.test",
            phone="+91 98765 43210",
        ),
        content_type="multipart/form-data",
    )

    # The applicant hears back at once; nothing private is echoed.
    assert response.status_code == 200
    assert response.get_json() == {
        "status": "success",
        "message": "Application submitted successfully",
        "data": {
            "candidate_id": 123,
            "application_status": "applied",
            "analysis_status": "pending",
            "selected_job": {"id": 7, "title": "Engineer"},
        },
    }
    assert stored["name"] == "Private Candidate"
    assert stored["email"] == "private@example.test"
    assert stored["phone"] == "+91 98765 43210"
    assert stored["job_id"] == 7
    assert [path.name for path in tmp_path.iterdir()] == [Path(stored["resume_path"]).name]
    # The resume is read and analysed by a task queued in the same transaction.
    assert queued == [(
        "resume_analysis",
        {
            "payload": {"fill_name": False, "suggest_roles": False},
            "subject": ("candidate", 123),
            "cursor": "transaction cursor",
        },
    ), (
        "application_email",
        {
            "payload": {"name_given": True},
            "subject": ("candidate", 123),
            "cursor": "transaction cursor",
        },
    )]
    assert woken == [True]
    # Consent to the notice the applicant read is saved in the same transaction.
    assert audits == [(
        "transaction cursor",
        "give_consent",
        {
            "entity_type": "candidate",
            "entity_id": 123,
            "details": {
                "actor": "candidate",
                "notice_version": PRIVACY_NOTICE_VERSION,
                "purposes": [
                    "application_review", "ai_assisted_screening",
                    "proctored_assessment", "hiring_emails",
                ],
            },
        },
    )]


@pytest.mark.parametrize(
    ("version", "status", "message"),
    [
        (None, 400, "Please read and agree to the candidate privacy notice before applying."),
        ("  ", 400, "Please read and agree to the candidate privacy notice before applying."),
        ("2026-07-15", 409, "The candidate privacy notice has changed. Reload the page, "
                            "read it, and agree again."),
    ],
)
def test_an_application_needs_consent_to_the_current_privacy_notice(
    tmp_path, monkeypatch, version, status, message
):
    def unexpected_call(*_args, **_kwargs):
        raise AssertionError("an application without consent must not be looked up or stored")

    monkeypatch.setattr(resume_routes, "_get_job_description_for_id", unexpected_call)
    monkeypatch.setattr(resume_routes, "insert_pending_application", unexpected_call)
    fields = _valid_pdf_upload(email="candidate@example.test")
    if version is None:
        del fields["privacy_notice_version"]
    else:
        fields["privacy_notice_version"] = version

    response = _resume_client(tmp_path).post(
        "/resume/upload", data=fields, content_type="multipart/form-data",
    )

    assert response.status_code == status
    assert response.get_json()["message"] == message
    assert list(tmp_path.iterdir()) == []


def test_upload_without_a_name_lets_the_analysis_fill_it_in(tmp_path, monkeypatch):
    monkeypatch.setattr(resume_routes, "_get_job_description_for_id", _active_job)
    monkeypatch.setattr(resume_routes, "get_application_for_job", lambda _email, _job_id: None)
    stored, queued = {}, []

    def store(on_created, **fields):
        stored.update(fields)
        on_created("cursor", 5)
        return 5

    monkeypatch.setattr(resume_routes, "insert_pending_application", store)
    monkeypatch.setattr(
        resume_routes, "enqueue_task", lambda kind, **kwargs: queued.append(kwargs) or 1
    )
    monkeypatch.setattr(resume_routes, "wake_task_runner", lambda: None)
    _record_audits(monkeypatch)

    response = _resume_client(tmp_path).post(
        "/resume/upload",
        data=_valid_pdf_upload(email="asha.rao@example.test"),
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert stored["name"] == "Asha Rao"
    assert stored["phone"] == ""
    assert queued[0]["payload"] == {"fill_name": True, "suggest_roles": False}


@pytest.mark.parametrize(
    ("email", "message"),
    [
        (None, "Please provide your email address."),
        ("not-an-email", "Please provide a valid email address."),
    ],
)
def test_upload_needs_an_email_because_the_resume_is_read_later(
    tmp_path, monkeypatch, email, message
):
    monkeypatch.setattr(
        resume_routes,
        "_get_job_description_for_id",
        lambda _job_id: pytest.fail("checked the job before the email"),
    )
    fields = {"name": "Candidate"}
    if email is not None:
        fields["email"] = email

    response = _resume_client(tmp_path).post(
        "/resume/upload",
        data=_valid_pdf_upload(**fields),
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert response.get_json()["message"] == message
    assert list(tmp_path.iterdir()) == []


def test_resume_upload_logging_does_not_include_candidate_pii():
    source = inspect.getsource(resume_routes.upload_resume)

    assert "Name: {name}" not in source
    assert "Email: {email}" not in source


def test_the_upload_request_never_reads_the_resume_or_calls_the_ai_provider():
    source = inspect.getsource(resume_routes)

    for slow_call in ("read_resume_text", "read_document", "analyze_resume", "ResumeAnalyzer"):
        assert slow_call not in source
