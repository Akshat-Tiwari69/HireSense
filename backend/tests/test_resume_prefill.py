"""Filling in the application form from a resume, and the roles it suggests."""

import inspect
import io
import time
from types import SimpleNamespace

import pytest
from flask import Flask

import resume_prefill
import resume_routes
from document_text import DocumentTextError
from privacy_settings import PRIVACY_NOTICE_VERSION
from resume_analyzer import MAX_RESUME_CHARS, local_resume_facts

RESUME = "\n".join((
    "Meera Iyer",
    "Meera.Iyer@example.com | +91 98765 43210",
    "Skills: SQL, Python, Tableau, ReactJS",
    "2018 - 2022 Analyst, 4 years of experience with JavaScript",
))


def _job(job_id, required, **fields):
    return {"id": job_id, "title": f"Role {job_id}", "required_skills": required, "preferred_skills": None,
            "min_experience": 0, "max_experience": None, "experience_level": "mid", **fields}


def _suggest(jobs, text=RESUME):
    return resume_prefill.suggest_roles(text, local_resume_facts(text), jobs)


def test_the_best_three_roles_are_suggested_with_reasons():
    suggestions = _suggest([
        _job(1, "Java, Go"),  # JavaScript is not Java
        _job(2, "SQL, Excel, SAS, Stata"),
        _job(3, '["SQL", "Python", "Tableau"]', min_experience=2),
        _job(4, "SQL, Excel"),
        _job(5, "React, Python", min_experience=6),
        _job(6, None),
    ])

    assert [item["job_id"] for item in suggestions] == [3, 5, 4]
    assert suggestions[0] == {
        "job_id": 3, "title": "Role 3",
        "reasons": [
            "Your resume mentions SQL, Python and Tableau.",
            "It mentions 4 years of experience, and the role asks for 2 or more.",
        ],
    }
    # "ReactJS" is React; too little experience is not presented as a reason.
    assert suggestions[1]["reasons"] == ["Your resume mentions React and Python."]


def test_nothing_is_suggested_when_no_role_shares_a_skill():
    assert _suggest([_job(1, "Welding, Forklift")]) == []


def test_many_shared_skills_are_shortened():
    text = "Skills: a1, b1, c1, d1, e1, f1"
    (suggestion,) = _suggest([_job(1, "a1, b1, c1, d1, e1, f1")], text)
    assert suggestion["reasons"] == ["Your resume mentions a1, b1, c1, d1 and 2 more."]


def test_details_come_from_the_resume_and_a_period_is_not_a_phone_number(monkeypatch):
    monkeypatch.setattr(resume_prefill, "_open_jobs", lambda: [_job(3, "SQL")])
    read = {}

    def read_document(path, **options):
        read.update(options, path=path)
        return SimpleNamespace(blocks=RESUME.splitlines())

    monkeypatch.setattr(resume_prefill, "read_document", read_document)

    result = resume_prefill.prefill_from_resume("resume.pdf")

    assert result["read"] is True
    assert result["details"] == {
        "name": "Meera Iyer", "email": "meera.iyer@example.com", "phone": "+919876543210",
    }
    assert [item["job_id"] for item in result["suggestions"]] == [3]
    assert read["wait_seconds"] == resume_prefill.READER_WAIT_SECONDS
    assert local_resume_facts("2018 - 2022 Analyst")["phone"] is None


def test_an_unreadable_resume_leaves_the_form_to_the_applicant(monkeypatch):
    def busy(*_args, **_kwargs):
        raise DocumentTextError("busy")

    empty = {"read": False, "details": {"name": "", "email": "", "phone": ""}, "suggestions": []}
    monkeypatch.setattr(resume_prefill, "read_document", busy)
    assert resume_prefill.prefill_from_resume("resume.pdf") == empty
    # A scan has no text.
    monkeypatch.setattr(resume_prefill, "read_document", lambda *_a, **_k: SimpleNamespace(blocks=[" "]))
    assert resume_prefill.prefill_from_resume("resume.pdf") == empty


def test_the_details_survive_a_failed_suggestion(monkeypatch):
    def broken():
        raise RuntimeError("database down")

    monkeypatch.setattr(resume_prefill, "_open_jobs", broken)
    monkeypatch.setattr(resume_prefill, "read_document",
                        lambda *_a, **_k: SimpleNamespace(blocks=RESUME.splitlines()))
    result = resume_prefill.prefill_from_resume("resume.pdf")
    assert (result["details"]["name"], result["suggestions"]) == ("Meera Iyer", [])


@pytest.mark.parametrize("line", ["%", "a", "a@", "a.", "1 ", "1(", "+1-", "1.1", "9 y", "x@a."])
def test_a_crafted_resume_is_read_quickly(line):
    text = line * (MAX_RESUME_CHARS // len(line))
    started = time.monotonic()
    resume_prefill.suggest_roles(text, local_resume_facts(text), [_job(1, "SQL, a, 1")])
    assert time.monotonic() - started < 2


def test_no_ai_provider_is_asked_while_the_applicant_waits():
    assert "ai_provider" not in inspect.getsource(resume_prefill).replace("AI provider", "")
    assert "ai_provider" not in inspect.getsource(local_resume_facts)


def _post(tmp_path, content=b"%PDF-1.7\nminimal fixture\n%%EOF\n", version=PRIVACY_NOTICE_VERSION):
    app = Flask(__name__)
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    app.register_blueprint(resume_routes.resume_bp)
    return app.test_client().post("/resume/read", content_type="multipart/form-data", data={
        "privacy_notice_version": version, "file": (io.BytesIO(content), "resume.pdf"),
    })


def test_reading_needs_consent_and_a_real_file_and_keeps_nothing(tmp_path, monkeypatch):
    seen = []

    def prefill(path):
        with open(path, "rb") as stored:
            assert stored.read().startswith(b"%PDF")
        seen.append(path)
        return {"read": True}

    monkeypatch.setattr(resume_routes, "prefill_from_resume", prefill)

    assert _post(tmp_path, version="").status_code == 400
    assert _post(tmp_path, version="2020-01-01").status_code == 409
    fake = _post(tmp_path, content=b"not a pdf at all")
    assert fake.status_code == 400 and "not a real PDF" in fake.get_json()["message"]
    assert seen == []

    response = _post(tmp_path)
    assert response.get_json() == {"status": "success", "data": {"read": True}}
    assert not resume_routes.os.path.exists(seen[0])
    assert list(tmp_path.iterdir()) == []


def test_a_failure_asks_the_applicant_to_type(tmp_path, monkeypatch):
    def broken(_path):
        raise RuntimeError("private detail")

    monkeypatch.setattr(resume_routes, "prefill_from_resume", broken)
    response = _post(tmp_path)
    assert response.status_code == 500
    assert response.get_json()["message"] == (
        "Your resume could not be read just now. Type your details instead."
    )
