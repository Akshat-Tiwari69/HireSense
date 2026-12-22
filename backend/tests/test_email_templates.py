"""Every email, HTML and plain text, against a stored copy (tests/snapshots/emails).

After changing the wording, run this file with UPDATE_SNAPSHOTS=1 and review the diff.
"""

import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from jinja2 import UndefinedError

import email_templates
from email_service import EmailService

SNAPSHOTS = Path(__file__).parent / "snapshots" / "emails"
START = datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc)
ASHA = ("asha@example.test", "Asha <Rao>")
ROLE = "R&D Analyst"

EMAILS = {
    "application_received": lambda s: s.send_application_received(*ASHA, ROLE),
    "application_received_plain": lambda s: s.send_application_received(ASHA[0], None),
    "rejection": lambda s: s.send_rejection_email(*ASHA, "Needs more SQL.\nTry again in a year.", ROLE),
    "assessment_invitation": lambda s: s.send_assessment_invitation(
        *ASHA, "https://hire.example.test/assessment#token=abc", START, "Riya Sen",
        "Bring your ID.\nUse a wired connection.", time_zone="Asia/Kolkata",
        sections=[{"key": "knowledge", "count": 10}, {"key": "coding", "count": 1}],
        job_title=ROLE, schedule_id=7, duration_minutes=45,
    ),
    "assessment_reminder": lambda s: s.send_assessment_reminder(
        *ASHA, START, "24 hours", time_zone="Asia/Kolkata", job_title=ROLE, duration_minutes=45,
    ),
    "assessment_cancellation": lambda s: s.send_assessment_cancellation(*ASHA, ROLE),
    "final_decision_hire": lambda s: s.send_final_decision_email(
        *ASHA, "Hire", "Clear reasoning.", scores={"technical": 82, "psychometric": 75, "overall": 80},
        job_title=ROLE,
    ),
    "final_decision_no_hire": lambda s: s.send_final_decision_email(*ASHA, "No-Hire", job_title=ROLE),
    "password_reset": lambda s: s.send_password_reset(
        "staff@example.test", "Riya", "https://hire.example.test/reset-password#token=abc", 60,
    ),
}


def _sent(send):
    service = EmailService(provider="smtp")
    with patch.object(service, "_send_email", return_value=True) as deliver:
        assert send(service) is True
    return deliver.call_args.kwargs


@pytest.fixture(autouse=True)
def default_branding(monkeypatch):
    monkeypatch.delenv("ORG_NAME", raising=False)
    monkeypatch.delenv("EMAIL_LOGO_URL", raising=False)


@pytest.mark.parametrize("name", EMAILS)
def test_email_matches_its_stored_copy(name):
    sent = _sent(EMAILS[name])
    for suffix, text in (
        ("html", sent["html_body"]), ("txt", f"Subject: {sent['subject']}\n\n{sent['text_body']}"),
    ):
        path = SNAPSHOTS / f"{name}.{suffix}"
        if os.environ.get("UPDATE_SNAPSHOTS"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        assert text == path.read_text(encoding="utf-8"), f"{path.name} changed; see the top of this file"


def test_no_stored_copy_is_left_over():
    assert {path.stem for path in SNAPSHOTS.iterdir()} == set(EMAILS)


def test_every_email_is_escaped_and_has_a_plain_text_version():
    for name, send in EMAILS.items():
        sent = _sent(send)
        assert "<Rao>" not in sent["html_body"], name
        assert "&lt;" not in sent["text_body"] and "&amp;" not in sent["text_body"], name
        assert "\n\n\n" not in sent["text_body"].strip(), name


def test_the_organization_name_and_logo_come_from_the_settings(monkeypatch):
    monkeypatch.setenv("ORG_NAME", " Acme\r\nBcc: x@example.test ")
    monkeypatch.setenv("EMAIL_LOGO_URL", "https://cdn.example.test/logo.png")
    sent = _sent(EMAILS["rejection"])
    assert sent["subject"] == "Your application for R&D Analyst - Acme Bcc: x@example.test"
    assert '<img src="https://cdn.example.test/logo.png" alt="Acme Bcc' in sent["html_body"]
    assert "HireSense" not in sent["html_body"] + sent["text_body"]

    monkeypatch.setenv("EMAIL_LOGO_URL", "javascript:alert(1)")
    assert "<img" not in _sent(EMAILS["rejection"])["html_body"]


def test_a_missing_value_is_an_error():
    with pytest.raises(UndefinedError):
        email_templates.render("rejection", "Subject")
