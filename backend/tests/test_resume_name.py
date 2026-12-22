"""The name guessed without the AI provider: a real name, or nothing (#107)."""

import time

import pytest

from resume_name import find_name


@pytest.mark.parametrize(
    ("resume", "expected"),
    [
        ("Jane Doe | +91 98765 43210 | jane@example.com\nProfessional Experience", "Jane Doe"),
        ("Jane Doe • Bengaluru • jane@example.com", "Jane Doe"),
        ("Jane Doe - Senior Software Engineer", "Jane Doe"),
        ("Jane Doe, PMP\nProject Manager", "Jane Doe"),
        ("Jane Doe +91 98765 43210", "Jane Doe"),
        ("Jane Doe (jane@example.com)", "Jane Doe"),
        ("RESUME\n\nJane Doe\nSkills: Python", "Jane Doe"),
        ("Curriculum Vitae - Jane Doe", "Jane Doe"),
        ("Name: Jane Doe\nEmail: jane@example.com", "Jane Doe"),
        ("jane@example.com | +91 98765 43210\nJane Doe", "Jane Doe"),
        ("Email: jane@example.com\nPhone: +91 98765 43210\nJane Doe", "Jane Doe"),
        ("A. K. Sharma\nBackend Engineer", "A. K. Sharma"),
        ("Dr. Priya Nair", "Dr. Priya Nair"),
        ("Anne-Marie O'Neill", "Anne-Marie O'Neill"),
        ("PRIYA SHARMA\nSKILLS", "PRIYA SHARMA"),
        ("Ludwig van der Berg", "Ludwig van der Berg"),
        ("José Álvarez", "José Álvarez"),
        ("प्रिया शर्मा\nकौशल", "प्रिया शर्मा"),
        ("Мария Иванова", "Мария Иванова"),
        ("王 小明", "王 小明"),
    ],
)
def test_finds_the_name(resume, expected):
    assert find_name(resume) == expected


@pytest.mark.parametrize(
    "resume",
    [
        "",
        "Professional Experience\nJane Doe worked here",
        "WORK EXPERIENCE\nAcme Corp",
        "Skills & Tools\nGit Hub",
        "Skills: React, PostgreSQL, REST APIs, Docker",
        "Python, Flask, PostgreSQL",
        "Machine Learning, Deep Learning",
        "Senior Backend Engineer\nSkills: Python",
        "Applying for Data Analyst",
        "Bachelor of Technology",
        # The name line is unusable, so what follows it is not the name either.
        "jane | +91 98765 43210 | jane@example.com\nNew Delhi\nProfessional Experience",
        "J4ne D0e jane@example.com\nHappy Coder",
        "jane doe\njane@example.com",
        "worked with many teams",
        "A. K.",
        "One Two Three Four Five Six",
        "\n".join(["2019"] * 8 + ["Jane Doe"]),
    ],
)
def test_returns_nothing_rather_than_a_wrong_name(resume):
    assert find_name(resume) is None


@pytest.mark.parametrize("text", ["a" * 50_000, "a." * 25_000, "a@" * 25_000])
def test_a_crafted_line_cannot_stall_the_server(text):
    started = time.perf_counter()
    assert find_name("\n".join([text] * 8)) is None
    assert time.perf_counter() - started < 2
