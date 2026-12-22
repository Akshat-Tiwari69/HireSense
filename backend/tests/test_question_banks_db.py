"""A question bank from review to statistics, on PostgreSQL (#87).

Skipped unless HIRESENSE_TEST_DATABASE_URL names a database with the current
schema; CI points it at its disposable database. The tests only touch rows they
create, but the database's name must still end in _ci or _test.
"""

import os
import re
import secrets
from contextlib import contextmanager
from types import SimpleNamespace

import psycopg2
import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from psycopg2.extras import Json

import admin_content
import question_banks

DATABASE_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set HIRESENSE_TEST_DATABASE_URL to run this against PostgreSQL"
)

DOMAIN = "bank-tests.invalid"


@contextmanager
def _connect():
    connection = psycopg2.connect(DATABASE_URL)
    try:
        yield connection
    finally:
        connection.close()


def _sql(query, params=()):
    with _connect() as connection:
        cursor = connection.cursor()
        cursor.execute(query, params)
        rows = cursor.fetchall() if cursor.description else None
        connection.commit()
    return rows


def _clean():
    _sql("DELETE FROM candidates WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
    _sql("DELETE FROM custom_question_bank WHERE original_filename LIKE 'bank-tests-%%'")
    _sql("DELETE FROM job_descriptions WHERE title LIKE 'Bank tests %%'")
    _sql("DELETE FROM sectors WHERE name LIKE 'Bank tests %%'")


def _question(number, **changes):
    return {
        "question": f"Bank question {number}?", "options": ["one", "two", "three", "four"],
        "correct_answer": "two", "category": "custom", "difficulty": "medium", **changes,
    }


@pytest.fixture
def world(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    for module in (admin_content, question_banks):
        monkeypatch.setattr(module, "db_connection", _connect)
    _clean()
    suffix = secrets.token_hex(4)
    admin = _sql(
        "INSERT INTO users (email, password_hash, role, name) "
        "VALUES (%s, 'x', 'admin', 'Admin') RETURNING id",
        (f"admin-{suffix}@{DOMAIN}",),
    )[0][0]
    sector = _sql(
        "INSERT INTO sectors (name) VALUES (%s) RETURNING id", (f"Bank tests {suffix}",)
    )[0][0]
    jobs = [
        _sql(
            "INSERT INTO job_descriptions (title, description, required_skills, sector_id) "
            "VALUES (%s, 'x', '[]', %s) RETURNING id",
            (f"Bank tests {label}", sector_id),
        )[0][0]
        for label, sector_id in (("direct", None), ("by sector", sector), ("other", None))
    ]
    bank = _sql(
        "INSERT INTO custom_question_bank (original_filename, file_path, questions_text, "
        "parsed_questions, is_active) VALUES (%s, '/dev/null', 'x', %s, FALSE) RETURNING id",
        (
            f"bank-tests-{suffix}.pdf",
            Json([_question(number) for number in range(1, 13)]
                 + [_question(13, options=None, correct_answer=None)]),
        ),
    )[0][0]
    app = Flask(__name__)
    app.config.update(JWT_SECRET_KEY="test-secret-key-that-is-long-enough", TESTING=True)
    JWTManager(app)
    app.register_blueprint(admin_content.admin_content_bp, url_prefix="/api/admin")
    with app.app_context():
        token = create_access_token(identity=str(admin), additional_claims={"role": "admin"})
    client = app.test_client()
    headers = {"Authorization": f"Bearer {token}"}
    path = f"/api/admin/question-bank/{bank}"
    yield SimpleNamespace(
        bank=bank, sector=sector, jobs=jobs, suffix=suffix, client=client, headers=headers,
        path=path,
        get=lambda: client.get(path, headers=headers).get_json()["data"],
        put=lambda **body: client.put(path, json=body, headers=headers),
        toggle=lambda: client.patch(f"{path}/toggle", headers=headers),
    )
    _clean()


def test_a_bank_is_corrected_attached_and_sampled(world):
    direct, by_sector, other = world.jobs
    bank = world.get()
    assert bank["questions_count"] == 13
    assert bank["parsed_questions"][12]["problem"] == "Give it four options."
    assert bank["parsed_questions"][0]["correct_index"] == 1

    refused = world.toggle()
    assert refused.status_code == 409
    assert "1 question needs a fix" in refused.get_json()["message"]
    assert world.put(is_active=True).status_code == 400

    # The answer key of question 1 is corrected and the unfinished one deleted.
    questions = [_question(1, correct_answer="three")] + [_question(n) for n in range(2, 13)]
    saved = world.put(
        questions=questions, job_ids=[direct], sector_ids=[world.sector], is_active=True
    )
    assert saved.status_code == 200, saved.get_json()
    bank = world.get()
    assert bank["is_active"] is True
    assert bank["parsed_questions"][0]["correct_index"] == 2
    assert bank["jobs"] == [{"id": direct, "name": "Bank tests direct"}]
    assert bank["sectors"] == [{"id": world.sector, "name": f"Bank tests {world.suffix}"}]
    listed = next(
        item for item in world.client.get(
            "/api/admin/question-bank", headers=world.headers
        ).get_json()["data"] if item["id"] == world.bank
    )
    assert (listed["questions_count"], listed["incomplete_count"]) == (12, 0)
    assert listed["jobs"] == bank["jobs"]

    for job in (direct, by_sector):
        sample = question_banks.sample_questions(job, 10)
        assert len({item["question"] for item in sample}) == 10
        assert {item["bank_id"] for item in sample} == {world.bank}
    assert question_banks.sample_questions(other, 10) == []
    everything = {q["question"]: q for q in question_banks.sample_questions(direct, 30)}
    assert everything["Bank question 1?"]["correct_answer"] == "three"

    # An active bank cannot be left with an unfinished question.
    assert world.put(questions=[_question(1, correct_answer=None)]).status_code == 400
    assert world.toggle().get_json()["is_active"] is False
    assert question_banks.sample_questions(direct, 10) == []

    details = _sql(
        "SELECT details FROM audit_log WHERE action = 'update_question_bank' AND entity_id = %s",
        (world.bank,),
    )
    assert len(details) == 1
    assert details[0][0]["changes"] == {
        "job_ids": {"from": [], "to": [direct]},
        "sector_ids": {"from": [], "to": [world.sector]},
        "is_active": {"from": False, "to": True},
        "questions": "changed",
    }


def test_saving_part_of_a_bank_keeps_the_rest(world):
    assert world.put(job_ids=[world.jobs[0]]).status_code == 200
    assert world.put(sector_ids=[world.sector]).status_code == 200
    bank = world.get()
    assert bank["questions_count"] == 13
    assert [job["id"] for job in bank["jobs"]] == [world.jobs[0]]

    missing = world.put(job_ids=[2**31 - 1])
    assert missing.status_code == 400
    assert "no longer exists" in missing.get_json()["message"]
    assert [job["id"] for job in world.get()["jobs"]] == [world.jobs[0]]
    assert world.put(is_active="yes").status_code == 400
    assert world.client.put(world.path, json=[1], headers=world.headers).status_code == 400
    assert world.client.put(
        f"/api/admin/question-bank/{2**31 - 1}", json={}, headers=world.headers
    ).status_code == 404


def test_statistics_count_the_answers_to_each_question(world):
    first = _question(1)
    key = question_banks.question_key(first)
    for number, (correct, seconds) in enumerate([(True, 20), (False, 40), (True, 0), (None, None)]):
        candidate = _sql(
            "INSERT INTO candidates (name, email, phone, resume_path) "
            "VALUES ('Bank', %s, '0', '/dev/null') RETURNING id",
            (f"candidate-{number}@{DOMAIN}",),
        )[0][0]
        # Question 1 was the second one this candidate saw.
        questions = {"mcq_questions": [
            {"id": 1, "question": "Written?", "options": ["a", "b", "c", "d"]},
            {**first, "id": 2, "bank_id": world.bank, "bank_key": key},
        ]}
        assessment = _sql(
            "INSERT INTO assessments (candidate_id, questions_data) VALUES (%s, %s) RETURNING id",
            (candidate, Json(questions)),
        )[0][0]
        if correct is not None:
            for question_id, is_correct in ((1, True), (2, correct)):
                _sql(
                    "INSERT INTO mcq_responses (assessment_id, question_id, selected_answer, "
                    "is_correct, time_spent) VALUES (%s, %s, 'A', %s, %s)",
                    (assessment, question_id, is_correct, seconds),
                )

    questions = world.get()["parsed_questions"]
    assert questions[0]["statistics"] == {
        "served": 4, "answered": 3, "correct_percent": 67, "average_seconds": 30,
    }
    assert questions[1]["statistics"] is None

    # Another answer key makes it another question, so its statistics start again.
    world.put(questions=[_question(1, correct_answer="four")])
    assert world.get()["parsed_questions"][0]["statistics"] is None
