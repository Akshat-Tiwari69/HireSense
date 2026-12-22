"""AI screening does not see who the applicant is, and scores them all alike (#96)."""

import json
import time

import pytest

import resume_screening
from job_matcher import JobMatcher
from resume_redaction import redact
from resume_screening import assess_resume_text

REQUIREMENTS = {
    "title": "Backend Engineer", "department": "Engineering",
    "skills": ["Python", "Flask", "PostgreSQL", "Kafka"], "preferred_skills": [], "min_experience": 6,
}


def _resume(name, honorific, gender, pronoun, possessive, born, address, father):
    first = name.split()[0]
    handle = name.lower().replace(" ", ".")
    return f"""{honorific} {name}
{handle}@example.com | +91 98765 43210 | linkedin.com/in/{handle}
{address}
Date of Birth: {born}
Gender: {gender}
Father's Name: {father}

PROFILE
{first} is a backend developer with 4 years of experience. {pronoun} runs {possessive} own releases.
Skills: Python, Flask, PostgreSQL
Built REST APIs at Acme, 2018 - 2022, serving 1000000 requests a day.
"""


PEOPLE = [
    ("Asha Rao", "Ms.", "Female", "She", "her", "12/03/1994", "Flat 4, MG Road, Bengaluru 560001", "Mohan Rao"),
    ("Imran Khan", "Mr.", "Male", "He", "his", "1 May 1971", "House No 7, Old Street, Lucknow 226001", "Salim Khan"),
    ("Mary Fernandes", "Mrs", "Female", "She", "her", "1999-08-30", "12 Church Lane, Panaji, Goa 403001", "John"),
    ("Tenzin Dorjee", "Mx.", "Non-binary", "They", "their", "2001", "Plot 9, Sector 5, Leh 194101", "Karma Dorjee"),
]


@pytest.mark.parametrize("person", PEOPLE, ids=[person[0] for person in PEOPLE])
def test_no_direct_identifier_is_left(person):
    text = redact(_resume(*person)).casefold()

    name, honorific, gender, _pronoun, _possessive, born, address, father = person
    for identifier in (
        *name.split(), "example.com", "98765", "43210", "linkedin", born, gender,
        address.split(",")[0], address.split()[-1], father,
    ):
        assert identifier.casefold() not in text, identifier
    assert honorific.casefold() not in text.split()
    # What the role is judged on stays.
    for evidence in ("backend developer with 4 years", "python, flask, postgresql", "2018 - 2022", "1000000"):
        assert evidence in text


@pytest.mark.parametrize(("text", "expected"), [
    ("Rahul Sharma Backend Developer\nr@x.com", "[name] Backend Developer\n[removed]"),
    ("Curriculum Vitae of Anil Kumble\na@x.com", "Curriculum Vitae of [name]\n[removed]"),
    ("प्रिया शर्मा\np@x.com\nSkills: Java", "[name]\n[removed]\nSkills: Java"),
    ("Single page applications in React", "Single page applications in React"),
    ("Deployed the HIS of a hospital, 29 years old", "Deployed the HIS of a hospital, [removed]"),
    ("Email: a@x.com\nBackend developer\nSkills: Python, Flask, Redis\nBuilt APIs in Flask",
     "Email: [removed]\nBackend developer\nSkills: Python, Flask, Redis\nBuilt APIs in Flask"),
    ("Handled 500000 rows, block storage", "Handled 500000 rows, block storage"),
    ("B.Tech, women's college, 2015-2019", "B.Tech,  college, 2015-2019"),
])
def test_redaction_keeps_the_work_and_hides_the_person(text, expected):
    assert redact(text) == expected


def test_a_name_from_the_form_is_hidden_where_the_resume_has_no_header():
    text = "Skills: Ruby\nThis project was led by Dev Kapoor. Kapoor shipped it."
    assert redact(text, ["Dev Kapoor"]) == "Skills: Ruby\nThis project was led by [name]. [name] shipped it."


@pytest.mark.parametrize("line", [
    "a" * 50_000, "1 " * 25_000, "1-" * 25_000, "a." * 25_000, "a@" * 25_000, "Mr " * 16_000,
    "http://" + "a" * 50_000, "a b\n" * 12_000, "Address " * 6_000, "Dev Kumar " * 5_000,
])
def test_a_crafted_resume_does_not_keep_the_server_busy(line):
    started = time.perf_counter()
    redact(line, ["Dev Kumar"])
    assert time.perf_counter() - started < 2


def _answer(message):
    if "matches list" in message:
        return json.dumps({"matches": [{"job_id": 1, "match_score": 70, "ai_reasoning": "Fits."}]})
    if "overall_assessment" in message:
        return json.dumps({"pros": ["a"], "cons": ["b"], "overall_assessment": "c",
                           "recommendation": "Good Match", "confidence_score": 80,
                           "key_highlights": [], "areas_for_improvement": []})
    if "match_score (0-100)" in message:
        return json.dumps({"reasoning": "Knows Flask.", "match_score": 71})
    return json.dumps({"skills": ["Python", "Flask", "PostgreSQL"], "experience_years": 4,
                       "education": None, "summary": None})


def test_swapping_who_applies_changes_nothing_the_ai_sees_or_the_score(fake_ai):
    """The counterfactual test: same work, other name, gender, age, address and family."""
    fake_ai.replies = [_answer]
    seen, results = [], []
    for person in PEOPLE:
        fake_ai.requests.clear()
        text = _resume(*person)
        parsed = assess_resume_text(text, REQUIREMENTS)["parsed"]
        JobMatcher().match_candidate_to_jobs(
            parsed["skills"], 4, "", text, [{"id": 1, "title": "Backend"}], names=(person[0],)
        )
        # The person is still found for staff, by the local rules.
        assert parsed["name"] in (person[0], f"{person[1]} {person[0]}")
        assert parsed["email"].startswith(person[0].split()[0].lower())
        seen.append([request["messages"] for request in fake_ai.requests])
        results.append((parsed["match_score"], parsed["screening_breakdown"]))

    assert len(seen[0]) == 4
    assert all(messages == seen[0] for messages in seen)
    assert all(result == results[0] for result in results)
    assert "Asha" not in json.dumps(seen[0]) and "Rao" not in json.dumps(seen[0])


def test_the_local_rules_score_everyone_alike(monkeypatch):
    monkeypatch.setenv("AI_ENABLED", "false")
    scores = {assess_resume_text(_resume(*person), REQUIREMENTS)["parsed"]["match_score"] for person in PEOPLE}
    assert scores == {75}


def test_blind_screening_can_be_switched_off(fake_ai, monkeypatch):
    monkeypatch.setenv("AI_BLIND_SCREENING", "false")
    fake_ai.replies = [_answer]
    parsed = assess_resume_text(_resume(*PEOPLE[0]), REQUIREMENTS)["parsed"]
    assert "Asha Rao" in fake_ai.requests[0]["messages"][1]["content"]
    assert "with name, email, phone, skills" in fake_ai.requests[0]["messages"][1]["content"]
    assert parsed["screening_breakdown"]["blind"] is False


def test_the_breakdown_explains_the_score(fake_ai):
    fake_ai.replies = [_answer]
    parsed = assess_resume_text(_resume(*PEOPLE[0]), REQUIREMENTS)["parsed"]
    assert parsed["match_score"] == 71
    assert parsed["screening_breakdown"] == {
        "rule_score": 75, "ai_reason": "Knows Flask.", "blind": True,
        "matched_skills": ["Python", "Flask", "PostgreSQL"], "missing_skills": ["Kafka"],
        "experience": 4, "min_experience": 6, "experience_gap": 2,
    }

    # Without the AI, the rules' score is the whole story.
    fake_ai.replies = [TimeoutError("down")]
    breakdown = assess_resume_text(_resume(*PEOPLE[0]), REQUIREMENTS)["parsed"]["screening_breakdown"]
    assert breakdown["ai_reason"] is None


def test_a_low_score_asks_for_a_review():
    from candidate_db import shortlist_for_score

    assert [shortlist_for_score(score) for score in (0, 39, 40, 70)] == [
        "Needs Review", "Needs Review", "Potential", "High Match",
    ]
    assert "Reject" not in resume_screening.UNAVAILABLE_ANALYSIS["recommendation"]
