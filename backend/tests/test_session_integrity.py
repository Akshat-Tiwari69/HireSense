"""Verdict parsing, event counts and evidence paths for #66 (no database needed)."""

import pytest
from flask import Flask

from session_integrity import (
    MAX_NOTES_LENGTH,
    VerdictRefused,
    parse_verdict,
    summarise_events,
    violation_screenshot_file,
)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"verdict": "clear"}, ("clear", None)),
        ({"verdict": "clear", "notes": "   "}, ("clear", None)),
        ({"verdict": "clear", "notes": None}, ("clear", None)),
        ({"verdict": "review_needed", "notes": " Looked at a phone. "}, ("review_needed", "Looked at a phone.")),
        ({"verdict": "integrity_concern", "notes": "x" * MAX_NOTES_LENGTH},
         ("integrity_concern", "x" * MAX_NOTES_LENGTH)),
    ],
)
def test_a_verdict_is_read_with_its_notes_trimmed(body, expected):
    assert parse_verdict(body) == expected


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (None, "A JSON object is required"),
        (["clear"], "A JSON object is required"),
        ({"verdict": "Clear"}, "verdict must be one of: clear, review_needed, integrity_concern"),
        ({"verdict": "review_needed"}, "Say what the hiring reviewer should look at."),
        ({"verdict": "integrity_concern", "notes": "\n\t"}, "Say what the hiring reviewer should look at."),
        ({"verdict": "clear", "notes": ["a"]}, "notes must be text"),
        ({"verdict": "clear", "notes": "x" * (MAX_NOTES_LENGTH + 1)}, "notes must be at most 2,000 characters"),
    ],
)
def test_a_verdict_without_a_known_value_or_a_reason_is_refused(body, message):
    with pytest.raises(VerdictRefused) as refused:
        parse_verdict(body)

    assert refused.value.status_code == 400
    assert refused.value.message == message


def test_events_are_counted_by_severity_and_by_type_most_severe_first():
    summary = summarise_events([
        ("tab_hidden", "medium", 3),
        ("copy_paste", "low", 4),
        ("copy_paste", "medium", 1),
        ("no_face", "high", 1),
        ("focus_lost", "low", 4),
    ])

    assert summary["events_total"] == 13
    assert summary["by_severity"] == {"critical": 0, "high": 1, "medium": 4, "low": 8}
    assert summary["highest_severity"] == "high"
    assert summary["by_type"] == [
        {"type": "no_face", "count": 1, "highest_severity": "high"},
        {"type": "copy_paste", "count": 5, "highest_severity": "medium"},
        {"type": "tab_hidden", "count": 3, "highest_severity": "medium"},
        {"type": "focus_lost", "count": 4, "highest_severity": "low"},
    ]


def test_a_session_without_events_has_no_highest_severity():
    summary = summarise_events([])

    assert summary["events_total"] == 0
    assert summary["highest_severity"] is None
    assert summary["by_type"] == []


@pytest.fixture
def uploads(tmp_path):
    app = Flask(__name__)
    app.config["UPLOAD_FOLDER"] = str(tmp_path / "uploads")
    (tmp_path / "uploads" / "violations").mkdir(parents=True)
    (tmp_path / "uploads" / "violations" / "violation_1_a.jpg").write_bytes(b"image")
    (tmp_path / "secret.txt").write_text("outside the upload folder")
    with app.app_context():
        yield tmp_path / "uploads"


def test_evidence_is_read_only_from_the_upload_folder(uploads):
    assert violation_screenshot_file("/uploads/violations/violation_1_a.jpg") == (
        uploads / "violations" / "violation_1_a.jpg"
    )


@pytest.mark.parametrize(
    "stored",
    [
        None,
        42,
        "",
        "violations/violation_1_a.jpg",
        "/elsewhere/violations/violation_1_a.jpg",
        "/uploads/../secret.txt",
        "/uploads/violations",
        "/uploads/violations/missing.jpg",
    ],
)
def test_evidence_outside_the_upload_folder_or_missing_is_never_served(uploads, stored):
    assert violation_screenshot_file(stored) is None
