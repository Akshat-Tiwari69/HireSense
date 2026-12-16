"""Mocked tests for email delivery and persistence. No network calls are made."""

import base64
import json
from datetime import datetime, timezone
import smtplib
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

import email_db
import email_service
from email_service import EmailService
from user_db import DatabaseError


INVITATION_TIME = "2026-12-15T05:00:00Z"
ASSESSMENT_LINK = "https://hiresense.example.test/assessment#token=secret-token"


def _smtp_service(**overrides) -> EmailService:
    options = {
        "smtp_host": "smtp.example.test",
        "smtp_port": 587,
        "smtp_user": "sender@example.test",
        "smtp_pass": "smtp-password",
        "provider": "smtp",
    }
    options.update(overrides)
    with patch.dict("os.environ", {}, clear=True):
        return EmailService(**options)


def _resend_service(timeout_seconds=7) -> EmailService:
    with patch.dict(
        "os.environ",
        {
            "RESEND_API_KEY": "re_test_secret",
            "RESEND_FROM_EMAIL": "sender@example.test",
        },
        clear=True,
    ):
        return EmailService(provider="resend", timeout_seconds=timeout_seconds)


def test_invalid_recipient_is_not_sent_and_is_logged_once():
    service = _smtp_service()

    with (
        patch.object(service, "_send_via_smtp") as smtp_send,
        patch.object(service, "_send_via_resend") as resend_send,
        patch("email_service.log_email") as log_email,
    ):
        result = service._send_email(
            "victim@example.test\r\nBcc: attacker@example.test",
            "Candidate",
            "Subject",
            "<p>Body</p>",
        )

    assert result is False
    smtp_send.assert_not_called()
    resend_send.assert_not_called()
    log_email.assert_called_once()
    assert log_email.call_args.kwargs["status"] == "failed"
    assert log_email.call_args.kwargs["error_message"] == "invalid recipient email"


def test_successful_delivery_is_not_retried_when_database_logging_fails():
    service = _smtp_service()

    with (
        patch.object(service, "_deliver_smtp_message") as deliver,
        patch(
            "email_service.log_email",
            side_effect=RuntimeError("postgresql://user:secret@database"),
        ) as log_email,
    ):
        result = service._send_email(
            "candidate@example.test", "Candidate", "Subject", "<p>Body</p>"
        )

    assert result is True
    deliver.assert_called_once()
    log_email.assert_called_once()


def test_smtp_authentication_failure_does_not_retry_over_ssl_or_leak_details():
    service = _smtp_service()
    auth_error = smtplib.SMTPAuthenticationError(535, b"super-secret provider detail")

    with (
        patch.object(service, "_deliver_smtp_message", side_effect=auth_error) as deliver,
        patch("email_service.log_email") as log_email,
    ):
        result = service._send_email(
            "candidate@example.test", "Candidate", "Subject", "<p>Body</p>"
        )

    assert result is False
    deliver.assert_called_once()
    logged_error = log_email.call_args.kwargs["error_message"]
    assert logged_error == "SMTP authentication failed"
    assert "super-secret" not in logged_error


def test_a_refused_smtp_password_is_logged_as_an_authentication_failure(gmail_like_smtp):
    # Gmail hangs up right after refusing a login; smtplib's own login() would
    # then report SMTPServerDisconnected, logged as a connection problem.
    service = _smtp_service(
        smtp_host=gmail_like_smtp.host, smtp_port=gmail_like_smtp.port,
        smtp_pass="wrong-password", use_tls=False, timeout_seconds=5,
    )
    with (
        patch("email_service.demo_mode_enabled", return_value=False),
        patch("email_service.log_email") as log_email,
    ):
        refused = service._send_email("candidate@example.test", "Candidate", "Subject", "<p>Body</p>")
        service.smtp_pass = "right-password"
        accepted = service._send_email("candidate@example.test", "Candidate", "Subject", "<p>Body</p>")

    assert refused is False
    assert log_email.call_args_list[0].kwargs["error_message"] == "SMTP authentication failed"
    assert accepted is True
    assert log_email.call_args_list[1].kwargs["status"] == "sent"


def test_auto_provider_falls_back_without_writing_contradictory_log_rows():
    with patch.dict(
        "os.environ",
        {
            "RESEND_API_KEY": "re_test_secret",
            "RESEND_FROM_EMAIL": "sender@example.test",
        },
        clear=True,
    ):
        service = EmailService(
            smtp_host="smtp.example.test",
            smtp_user="sender@example.test",
            smtp_pass="smtp-password",
            provider="auto",
        )

    with (
        patch.object(service, "_send_via_smtp", return_value=False) as smtp_send,
        patch.object(service, "_send_via_resend", return_value=True) as resend_send,
        patch("email_service.log_email") as log_email,
    ):
        result = service._send_email(
            "candidate@example.test", "Candidate", "Subject", "<p>Body</p>"
        )

    assert result is True
    smtp_send.assert_called_once()
    resend_send.assert_called_once()
    log_email.assert_called_once()
    assert log_email.call_args.kwargs["status"] == "sent"
    assert log_email.call_args.kwargs["error_message"] is None


def test_resend_request_uses_timeout_and_logs_one_success():
    service = _resend_service(timeout_seconds=7)
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.read.return_value = b'{"id": "email_123"}'

    with (
        patch("email_service.urlopen", return_value=response) as urlopen,
        patch("email_service.log_email") as log_email,
    ):
        result = service._send_email(
            "candidate@example.test", "Candidate", "Subject", "<p>Body</p>"
        )

    assert result is True
    assert urlopen.call_args.kwargs["timeout"] == 7
    request = urlopen.call_args.args[0]
    assert request.full_url == email_service.RESEND_API_URL
    log_email.assert_called_once()
    assert log_email.call_args.kwargs["status"] == "sent"


def test_resend_http_error_is_reduced_to_secret_safe_status():
    service = _resend_service()
    provider_error = HTTPError(
        email_service.RESEND_API_URL,
        401,
        "re_test_secret is invalid",
        hdrs=None,
        fp=None,
    )

    with (
        patch("email_service.urlopen", side_effect=provider_error),
        patch("email_service.log_email") as log_email,
    ):
        result = service._send_email(
            "candidate@example.test", "Candidate", "Subject", "<p>Body</p>"
        )

    assert result is False
    logged_error = log_email.call_args.kwargs["error_message"]
    assert logged_error == "Resend rejected request (HTTP 401)"
    assert "re_test_secret" not in logged_error


def test_invitation_escapes_untrusted_html_and_rejects_unsafe_links():
    service = _smtp_service()

    with patch.object(service, "_send_email", return_value=True) as send:
        assert service.send_assessment_invitation(
            "candidate@example.test",
            "<b>Candidate</b>",
            'https://example.test/assessment?next="quoted"',
            INVITATION_TIME,
            interviewer_name="<Admin>",
            additional_info="<script>alert(1)</script>",
            job_title="<i>Lead</i>",
        )

    html_body = send.call_args.kwargs["html_body"]
    assert "<script>alert(1)</script>" not in html_body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_body
    assert "&lt;b&gt;Candidate&lt;/b&gt;" in html_body
    assert "&lt;i&gt;Lead&lt;/i&gt;" in html_body
    assert "&quot;quoted&quot;" in html_body

    with (
        patch.object(service, "_send_email") as send,
        patch("email_service.log_email") as log_email,
    ):
        result = service.send_assessment_invitation(
            "candidate@example.test",
            "Candidate",
            "javascript:alert(1)",
            INVITATION_TIME,
        )

    assert result is False
    send.assert_not_called()
    assert log_email.call_args.kwargs["error_message"] == "invalid assessment link"


@pytest.mark.parametrize("scheduled_time", ["2026-12-15T10:30:00", "tomorrow", None])
def test_invitation_refuses_a_time_without_a_known_instant(scheduled_time):
    service = _smtp_service()

    with (
        patch.object(service, "_send_email") as send,
        patch("email_service.log_email") as log_email,
    ):
        result = service.send_assessment_invitation(
            "candidate@example.test", "Candidate", ASSESSMENT_LINK, scheduled_time
        )

    assert result is False
    send.assert_not_called()
    assert log_email.call_args.kwargs["error_message"] == "invalid scheduled time"


def _invitation(service, **details):
    with patch.object(service, "_send_email", return_value=True) as send:
        assert service.send_assessment_invitation(
            "candidate@example.test",
            "Asha",
            ASSESSMENT_LINK,
            details.pop("scheduled_time", "2026-12-15T05:00:00.000Z"),
            interviewer_name="Riya",
            **details,
        )
    return send.call_args.kwargs


def test_invitation_shows_the_time_in_the_interviewers_zone_and_utc():
    sent = _invitation(
        _smtp_service(),
        time_zone="America/New_York",
        sections=[{"key": "knowledge", "count": 10}, {"key": "workstyle", "count": 3}],
        job_title="Data Analyst",
        schedule_id=11,
    )

    for body in (sent["html_body"], sent["text_body"]):
        assert "Tue 15 Dec 2026, 12:00 AM EST (05:00 UTC)" in body
        assert "any time from 11:30 PM to 12:30 AM EST" in body
        assert "60 minutes, timed from when you select Start" in body
        assert "the assessment for the Data Analyst role" in body
        assert "Knowledge: 10 multiple-choice questions" in body
        assert "Work style: 3 scenarios about how you work" in body
        # A role without coding never hears about a coding exercise.
        assert "coding" not in body.lower()
        assert "technical assessment" not in body
        assert "60-90" not in body
        assert "2026-12-15T" not in body


def test_invitation_without_a_zone_uses_the_configured_default(monkeypatch):
    monkeypatch.delenv("DEFAULT_TIME_ZONE", raising=False)
    sent = _invitation(
        _smtp_service(),
        sections=[
            {"key": "knowledge", "count": 10},
            {"key": "coding", "count": 1},
            {"key": "workstyle", "count": 3},
        ],
    )
    assert "Tue 15 Dec 2026, 10:30 AM IST (05:00 UTC)" in sent["text_body"]
    assert "our assessment." in sent["text_body"]
    assert "Practical exercise: 1 coding problem, in Python or JavaScript" in sent["text_body"]

    monkeypatch.setenv("DEFAULT_TIME_ZONE", "Europe/London")
    sent = _invitation(_smtp_service(), time_zone="Not/AZone")
    assert "When: Tue 15 Dec 2026, 5:00 AM GMT\n" in sent["text_body"]


def test_invitation_attaches_a_calendar_file_without_the_link():
    sent = _invitation(
        _smtp_service(),
        scheduled_time=datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc),
        schedule_id=11,
        job_title="Data Analyst",
    )

    (attachment,) = sent["attachments"]
    assert attachment.filename == "assessment.ics"
    assert attachment.mime_type == "text/calendar"
    assert ("method", "PUBLISH") in attachment.params
    calendar = attachment.content.decode("utf-8")
    assert "DTSTART:20261215T050000Z" in calendar
    assert "DTEND:20261215T060000Z" in calendar
    assert "UID:assessment-11@hiresense.example.test" in calendar
    assert "SUMMARY:HireSense assessment for Data Analyst" in calendar
    assert "token" not in calendar and "secret-token" not in calendar
    assert "hiresense.example.test/assessment" not in calendar


def test_smtp_sends_attachments_in_a_mixed_message():
    service = _smtp_service()
    attachment = email_service.EmailAttachment(
        "assessment.ics", b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", "text/calendar",
        (("method", "PUBLISH"),),
    )

    with (
        patch.object(service, "_deliver_smtp_message") as deliver,
        patch("email_service.log_email"),
    ):
        assert service._send_email(
            "candidate@example.test", "Candidate", "Subject", "<p>Body</p>",
            text_body="Body", attachments=(attachment,),
        )

    message = deliver.call_args.args[0]
    assert message.get_content_type() == "multipart/mixed"
    body, calendar = message.get_payload()
    assert body.get_content_type() == "multipart/alternative"
    assert calendar.get_content_type() == "text/calendar"
    assert calendar.get_param("method") == "PUBLISH"
    assert calendar.get_filename() == "assessment.ics"
    assert calendar.get_payload(decode=True) == attachment.content


def test_resend_sends_attachments_as_base64():
    service = _resend_service()
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.read.return_value = b'{"id": "email_123"}'
    attachment = email_service.EmailAttachment("assessment.ics", b"BEGIN:VCALENDAR", "text/calendar")

    with (
        patch("email_service.urlopen", return_value=response) as urlopen,
        patch("email_service.log_email"),
    ):
        assert service._send_email(
            "candidate@example.test", "Candidate", "Subject", "<p>Body</p>",
            attachments=(attachment,),
        )

    payload = json.loads(urlopen.call_args.args[0].data)
    assert payload["attachments"] == [
        {"filename": "assessment.ics", "content": base64.b64encode(b"BEGIN:VCALENDAR").decode()}
    ]


def test_log_email_commits_and_releases_cursor_and_connection():
    conn = MagicMock()
    cursor = conn.cursor.return_value
    cursor.fetchone.return_value = (42,)

    with (
        patch("email_db.get_connection", return_value=conn),
        patch("email_db.return_connection") as return_connection,
    ):
        log_id = email_db.log_email(
            "candidate@example.test", "Candidate", "rejection", "Subject"
        )

    assert log_id == 42
    conn.commit.assert_called_once()
    cursor.close.assert_called_once()
    return_connection.assert_called_once_with(conn)


def test_log_email_rolls_back_and_raises_generic_database_error():
    conn = MagicMock()
    cursor = conn.cursor.return_value
    cursor.execute.side_effect = RuntimeError("postgresql://user:secret@database")

    with (
        patch("email_db.get_connection", return_value=conn),
        patch("email_db.return_connection") as return_connection,
        pytest.raises(DatabaseError, match="^Error logging email$") as error,
    ):
        email_db.log_email(
            "candidate@example.test", "Candidate", "rejection", "Subject"
        )

    assert "secret" not in str(error.value)
    conn.rollback.assert_called_once()
    cursor.close.assert_called_once()
    return_connection.assert_called_once_with(conn)


def test_get_candidate_emails_releases_connection_on_success_and_failure():
    sent_at = datetime(2026, 7, 13, 12, 0)
    conn = MagicMock()
    cursor = conn.cursor.return_value
    cursor.fetchall.return_value = [
        (1, "candidate@example.test", "Candidate", "rejection", "Subject", "sent", None, sent_at)
    ]

    with (
        patch("email_db.get_connection", return_value=conn),
        patch("email_db.return_connection") as return_connection,
    ):
        history = email_db.get_candidate_emails("candidate@example.test")

    assert history[0]["sent_at"] == sent_at
    cursor.close.assert_called_once()
    return_connection.assert_called_once_with(conn)

    failed_conn = MagicMock()
    failed_cursor = failed_conn.cursor.return_value
    failed_cursor.execute.side_effect = RuntimeError("database unavailable")
    with (
        patch("email_db.get_connection", return_value=failed_conn),
        patch("email_db.return_connection") as failed_return,
        pytest.raises(DatabaseError, match="^Error retrieving candidate emails$"),
    ):
        email_db.get_candidate_emails("candidate@example.test")

    failed_cursor.close.assert_called_once()
    failed_return.assert_called_once_with(failed_conn)


def test_demo_mode_records_email_without_contacting_any_provider(monkeypatch):
    service = _smtp_service()
    monkeypatch.setenv("DEMO_MODE", "true")

    with (
        patch.object(service, "_send_via_smtp") as smtp_send,
        patch.object(service, "_send_via_resend") as resend_send,
        patch("email_service.log_email") as log_email,
    ):
        result = service._send_email("visitor@example.test", "Visitor", "Subject", "<p>Body</p>")

    assert result is True
    smtp_send.assert_not_called()
    resend_send.assert_not_called()
    assert log_email.call_args.kwargs["status"] == "sent"
    assert "not delivered" in log_email.call_args.kwargs["error_message"]


def test_cancellation_notice_escapes_the_candidate_name():
    service = _smtp_service()
    sent = {}
    with patch.object(service, "_send_email", side_effect=lambda **kwargs: sent.update(kwargs) or True):
        assert service.send_assessment_cancellation("asha@example.test", "<Asha>") is True

    assert sent["email_type"] == "assessment_cancellation"
    assert "&lt;Asha&gt;" in sent["html_body"]
    assert "<Asha>" not in sent["html_body"]
    assert "no longer works" in sent["text_body"]


def _captured(service, send):
    sent = {}
    with patch.object(
        service, "_send_email", side_effect=lambda **kwargs: sent.update(kwargs) or True
    ):
        assert send() is True
    return sent


def test_candidate_emails_name_the_role_because_a_person_can_apply_for_several():
    service = _smtp_service()
    role = "Backend <Engineer>\r\nBcc: someone@example.test"

    rejection = _captured(
        service,
        lambda: service.send_rejection_email("asha@example.test", "Asha", job_title=role),
    )
    cancellation = _captured(
        service,
        lambda: service.send_assessment_cancellation(
            "asha@example.test", "Asha", job_title=role
        ),
    )
    hired = _captured(
        service,
        lambda: service.send_final_decision_email(
            "asha@example.test", "Asha", "Hire", job_title=role
        ),
    )
    declined = _captured(
        service,
        lambda: service.send_final_decision_email(
            "asha@example.test", "Asha", "No-Hire", job_title=role
        ),
    )

    flat_role = "Backend <Engineer>  Bcc: someone@example.test"
    assert rejection["subject"] == f"Your application for {flat_role} - HireSense"
    assert cancellation["subject"] == f"Assessment for {flat_role} cancelled - HireSense"
    assert hired["subject"] == f"Congratulations: {flat_role} - HireSense"
    assert declined["subject"] == f"Assessment Results: {flat_role} - HireSense"
    for sent in (rejection, cancellation, hired, declined):
        assert "\r" not in sent["subject"] and "\n" not in sent["subject"]
        assert "Backend &lt;Engineer&gt;" in sent["html_body"]
        assert "Backend <Engineer>" not in sent["html_body"]
        assert "Backend <Engineer>" in sent["text_body"]
    assert f"your application for the {flat_role} role" in rejection["text_body"]
    assert f"We are delighted to offer you the {flat_role} position!" in hired["text_body"]
    assert f"your application for the {flat_role} role" in declined["text_body"]


def test_candidate_emails_without_a_role_keep_their_general_wording():
    service = _smtp_service()

    rejection = _captured(
        service, lambda: service.send_rejection_email("asha@example.test", "Asha")
    )
    cancellation = _captured(
        service, lambda: service.send_assessment_cancellation("asha@example.test", "Asha")
    )
    hired = _captured(
        service,
        lambda: service.send_final_decision_email("asha@example.test", "Asha", "Hire"),
    )

    assert rejection["subject"] == "Application Status - HireSense"
    assert "moving forward with your application at this time" in rejection["text_body"]
    assert cancellation["subject"] == "Assessment cancelled - HireSense"
    assert "Your scheduled HireSense assessment has been cancelled" in cancellation["text_body"]
    assert hired["subject"] == "Congratulations - HireSense"
    assert "We are delighted to offer you a position with us!" in hired["text_body"]
