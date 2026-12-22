"""Each job's own assessment settings: what is accepted and what they do (#88)."""

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager

import assessment_questions
import assessment_settings
import job_routes
from assessment_settings import DEFAULT_SETTINGS, validate_settings


def test_a_row_without_settings_keeps_the_original_constants():
    settings = assessment_settings.stored_settings(None)

    assert settings == DEFAULT_SETTINGS
    assert assessment_settings.duration_seconds(settings) == 3_600
    technical = assessment_settings.technical_score(settings, 75, 70, True)
    assert technical == pytest.approx(0.6 * 75 + 0.4 * 70)
    assert assessment_settings.overall_score(settings, technical, 70) == pytest.approx(
        0.7 * technical + 0.3 * 70
    )


def test_a_change_keeps_the_settings_it_leaves_out():
    current = {**DEFAULT_SETTINGS, "duration_minutes": 90}

    settings = validate_settings({"mcq_count": 20}, current)

    assert settings == {**DEFAULT_SETTINGS, "duration_minutes": 90, "mcq_count": 20}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ([], "must be an object"),
        ({"colour": "red"}, "Unknown assessment setting: colour"),
        ({"duration_minutes": 9}, "duration_minutes must be between 10 and 240"),
        ({"duration_minutes": "90"}, "duration_minutes must be a whole number"),
        ({"mcq_count": True}, "mcq_count must be a whole number"),
        ({"mcq_count": 0}, "mcq_count must be between 1 and 30"),
        ({"technical_weight": 101}, "technical_weight must be between 0 and 100"),
        ({"coding": "sometimes"}, "coding must be one of: optional, always, never"),
        ({"coding_difficulty": []}, "coding_difficulty must be one of"),
        ({"proctoring": "yes"}, "proctoring must be true or false"),
        ({"hire_threshold": 50}, "review_threshold must be lower than hire_threshold"),
    ],
)
def test_bad_settings_are_refused(change, message):
    with pytest.raises(ValueError, match=message):
        validate_settings(change)


def test_the_job_may_decide_whether_there_is_a_coding_exercise():
    decide = assessment_settings.includes_coding
    assert [decide({"coding": "optional"}, asked) for asked in (True, False)] == [True, False]
    assert [decide({"coding": "always"}, asked) for asked in (True, False)] == [True, True]
    assert [decide({"coding": "never"}, asked) for asked in (True, False)] == [False, False]


def test_sections_that_were_not_assigned_do_not_lower_the_score():
    settings = {**DEFAULT_SETTINGS, "scenario_count": 0}

    technical = assessment_settings.technical_score(settings, 80, 0, False)

    assert technical == 80
    assert assessment_settings.overall_score(settings, technical, 0) == 80


@pytest.mark.parametrize(
    ("overall", "expected"),
    [(90, "Recommend for Hire"), (89.9, "Consider for Interview"), (59.9, "Not Recommended")],
)
def test_the_recommendation_follows_the_thresholds(overall, expected):
    settings = {**DEFAULT_SETTINGS, "hire_threshold": 90, "review_threshold": 60}
    assert assessment_settings.recommendation(settings, overall)[0] == expected


def test_questions_follow_the_settings(monkeypatch):
    asked = {}

    class Generator:
        def generate_mcq_questions(self, *_args, **kwargs):
            asked["mcq"] = (kwargs["count"], kwargs["difficulty"])
            return []

        def generate_coding_problem(self, *_args, **kwargs):
            asked["coding"] = kwargs["difficulty"]
            return None

        def generate_psychometric_scenarios(self, **_kwargs):
            pytest.fail("asked for scenarios the job does not use")

    monkeypatch.setattr(assessment_questions, "get_ai_question_generator", Generator)
    settings = {
        "mcq_count": 25, "mcq_difficulty": "hard", "scenario_count": 0, "coding_difficulty": "easy",
    }

    questions = assessment_questions.generate_assessment_questions(
        ["Python"], [], "Engineer", True, settings=settings
    )

    assert asked == {"mcq": (25, "hard"), "coding": "easy"}
    # The bank filled what the generator did not write.
    assert len({question["question"] for question in questions["mcq_questions"]}) == 25
    assert questions["coding_problem"]["difficulty"] == "easy"
    assert questions["psychometric_scenarios"] == []
    complete = assessment_settings.stored_settings(settings)
    assert (
        assessment_questions.section_outline(questions, True)
        == assessment_questions.section_outline(None, True, complete)
        == [{"key": "knowledge", "count": 25}, {"key": "coding", "count": 1}]
    )


def test_applicants_never_see_how_a_job_tests_them(monkeypatch):
    class Cursor:
        def execute(self, *_args):
            pass

        def fetchone(self):
            return {"count": 1}

        def fetchall(self):
            return [{"id": 1, "title": "Analyst", "assessment_settings": {"hire_threshold": 90}}]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self, **_kwargs):
            return Cursor()

    monkeypatch.setattr(job_routes, "db_connection", Connection)
    app = Flask(__name__)
    app.config["JWT_SECRET_KEY"] = "test-secret-key-that-is-long-enough"
    JWTManager(app)
    app.register_blueprint(job_routes.jobs_bp, url_prefix="/api/jobs")

    response = app.test_client().get("/api/jobs/postings")

    assert response.status_code == 200
    assert response.get_json()["data"][0]["title"] == "Analyst"
    assert "assessment_settings" not in response.get_json()["data"][0]
