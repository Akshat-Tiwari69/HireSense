"""
Email Notification Service
Handles all email communications for the HireSense system
Supports Resend API (recommended for cloud) and SMTP fallback
"""

import base64
import json
import logging
import os
import re
import smtplib
import socket
import ssl
import uuid
from datetime import timedelta
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, parseaddr
from typing import Dict, NamedTuple, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from assessment_db import START_WINDOW_MINUTES
from calendar_invite import assessment_event
from datetime_utils import (
    format_clock_time,
    format_meeting_time,
    parse_client_datetime,
    resolve_time_zone,
    zone_label,
)
from demo_mode import demo_mode_enabled
from email_db import log_email
from email_templates import org_name, render

# Setup logger
logger = logging.getLogger(__name__)

RESEND_API_URL = "https://api.resend.com/emails"
VALID_PROVIDERS = {"auto", "smtp", "resend"}
EMAIL_PATTERN = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")


def _bounded_float(value: object, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, minimum), maximum)


def _bounded_port(value: object, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if 1 <= parsed <= 65535 else default


class EmailAttachment(NamedTuple):
    filename: str
    content: bytes
    mime_type: str = "application/octet-stream"
    # Extra Content-Type parameters, such as method=PUBLISH for a calendar file.
    params: tuple = ()


# How the invitation describes each assessment section, by its key.
_SECTION_TEXT = {
    "knowledge": ("Knowledge", "multiple-choice question", "multiple-choice questions"),
    "coding": ("Practical exercise", "coding problem, in Python or JavaScript", "coding problems"),
    "workstyle": ("Work style", "scenario about how you work", "scenarios about how you work"),
}


def _describe_sections(sections) -> list[str]:
    lines = []
    for section in sections or ():
        key = section.get("key") if isinstance(section, dict) else None
        count = section.get("count") if isinstance(section, dict) else None
        if key not in _SECTION_TEXT or not isinstance(count, int) or count < 1:
            continue
        label, one, many = _SECTION_TEXT[key]
        lines.append(f"{label}: {count} {one if count == 1 else many}")
    return lines


def smtp_login(server: smtplib.SMTP, user: str, password: str) -> None:
    """Sign in with one method, so a refused password is reported as one.

    After refusing a login, Gmail closes the connection. smtplib's login() then
    retries with the next method on the closed socket and raises
    SMTPServerDisconnected, which would be logged as a connection failure.
    """
    server.ehlo_or_helo_if_needed()
    if "PLAIN" in server.esmtp_features.get("auth", "").upper().split():
        server.user, server.password = user, password
        server.auth("PLAIN", server.auth_plain)
    else:
        server.login(user, password)


class EmailService:
    """Send candidate notifications through a configured provider."""

    def __init__(
        self,
        smtp_host: Optional[str] = None,
        smtp_port: Optional[int] = None,
        smtp_user: Optional[str] = None,
        smtp_pass: Optional[str] = None,
        use_tls: bool = True,
        provider: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
    ):
        """Initialize provider configuration without opening network connections."""
        configured_provider = (provider or os.environ.get("EMAIL_PROVIDER", "auto")).lower()
        if configured_provider not in VALID_PROVIDERS:
            logger.warning("Unknown EMAIL_PROVIDER; falling back to automatic selection")
            configured_provider = "auto"
        self.provider = configured_provider

        self.timeout_seconds = _bounded_float(
            timeout_seconds or os.environ.get("EMAIL_TIMEOUT_SECONDS"),
            default=10.0,
            minimum=1.0,
            maximum=60.0,
        )
        self.resend_api_key = os.environ.get("RESEND_API_KEY")
        self.resend_from_email = os.environ.get(
            "RESEND_FROM_EMAIL", "onboarding@resend.dev"
        )

        self.smtp_host = smtp_host or os.environ.get("SMTP_HOST", "smtp.gmail.com")
        configured_port = smtp_port or os.environ.get("SMTP_PORT", "587")
        self.smtp_port = _bounded_port(configured_port, 587)
        if str(self.smtp_port) != str(configured_port):
            logger.warning("Invalid SMTP_PORT; using port 587")
        self.smtp_ssl_port = _bounded_port(os.environ.get("SMTP_SSL_PORT", "465"), 465)
        self.smtp_user = smtp_user or os.environ.get("SMTP_USER")
        self.smtp_pass = smtp_pass or os.environ.get("SMTP_PASS")
        self.use_tls = use_tls
        self.sender_email = os.environ.get("SMTP_SENDER_EMAIL") or self.smtp_user
        self.sender_name = os.environ.get("SMTP_SENDER_NAME") or org_name()
        self._last_provider_error = "delivery failed"

    @staticmethod
    def _is_valid_email(value: object) -> bool:
        if not isinstance(value, str):
            return False
        address = value.strip()
        if not address or len(address) > 254 or "\r" in address or "\n" in address:
            return False
        display_name, parsed_address = parseaddr(address)
        return not display_name and parsed_address == address and bool(EMAIL_PATTERN.fullmatch(address))

    @staticmethod
    def _safe_display_name(value: object) -> str:
        name = str(value or "Candidate").replace("\r", " ").replace("\n", " ").strip()
        return name[:200] or "Candidate"

    @staticmethod
    def _is_valid_http_url(value: object) -> bool:
        if not isinstance(value, str) or len(value) > 2048:
            return False
        parsed = urlparse(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)

    def _smtp_is_configured(self) -> bool:
        return bool(
            self.smtp_host
            and self.smtp_user
            and self.smtp_pass
            and self._is_valid_email(self.sender_email)
        )

    def _resend_is_configured(self) -> bool:
        return bool(self.resend_api_key and self._is_valid_email(self.resend_from_email))

    def _provider_order(self) -> list[str]:
        if self.provider == "smtp":
            return ["smtp"] if self._smtp_is_configured() else []
        if self.provider == "resend":
            return ["resend"] if self._resend_is_configured() else []

        providers = []
        # Preserve the existing SMTP-first behavior in automatic mode.
        if self._smtp_is_configured():
            providers.append("smtp")
        if self._resend_is_configured():
            providers.append("resend")
        return providers

    def _safe_log_email(
        self,
        recipient_email: str,
        recipient_name: str,
        email_type: str,
        subject: str,
        status: str,
        error_message: Optional[str] = None,
        provider_message_id: Optional[str] = None,
    ) -> None:
        """Persist one final outcome without changing the delivery result."""
        try:
            log_email(
                recipient_email=recipient_email,
                recipient_name=recipient_name,
                email_type=email_type,
                subject=subject,
                status=status,
                error_message=error_message,
                provider_message_id=provider_message_id,
            )
        except Exception as exc:
            # Database failures must never trigger a duplicate provider send.
            logger.error("Could not persist email outcome (%s)", type(exc).__name__)

    def _send_via_resend(
        self,
        recipient_email: str,
        recipient_name: str,
        subject: str,
        html_body: str,
        text_body: Optional[str],
        email_type: str,
        attachments: tuple = (),
    ) -> Optional[str]:
        """Send through Resend with a bounded HTTP timeout; return the message's id there."""
        del recipient_name, email_type
        message = {
            "from": formataddr(
                (self._safe_display_name(self.sender_name), self.resend_from_email)
            ),
            "to": [recipient_email],
            "subject": subject,
            "html": html_body,
        }
        if text_body:
            message["text"] = text_body
        if attachments:
            # Resend derives each file's content type from its filename.
            message["attachments"] = [
                {
                    "filename": attachment.filename,
                    "content": base64.b64encode(attachment.content).decode("ascii"),
                }
                for attachment in attachments
            ]
        payload = json.dumps(message).encode("utf-8")
        request = Request(
            RESEND_API_URL,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.resend_api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "HireSense/1.0",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                response_body = response.read(65_536)
                status_code = getattr(response, "status", None) or response.getcode()
            if not 200 <= status_code < 300:
                self._last_provider_error = f"Resend rejected request (HTTP {status_code})"
                return None
            result = json.loads(response_body or b"{}")
            if not isinstance(result, dict) or not result.get("id"):
                self._last_provider_error = "Resend returned an invalid response"
                return None
            return str(result["id"])[:200]
        except HTTPError as exc:
            self._last_provider_error = f"Resend rejected request (HTTP {exc.code})"
        except (URLError, TimeoutError, socket.timeout):
            self._last_provider_error = "Resend request timed out or was unreachable"
        except (json.JSONDecodeError, ValueError, OSError):
            self._last_provider_error = "Resend returned an invalid response"
        except Exception as exc:
            self._last_provider_error = "Resend delivery failed"
            logger.warning("Unexpected Resend failure (%s)", type(exc).__name__)
        return None

    def _send_email(
        self,
        recipient_email: str,
        recipient_name: str,
        subject: str,
        html_body: str,
        text_body: Optional[str] = None,
        email_type: str = "general",
        attachments: tuple = (),
    ) -> bool:
        """Validate, send through configured providers, and log one outcome."""
        recipient_email = str(recipient_email or "").strip()
        recipient_name = self._safe_display_name(recipient_name)
        validation_error = None
        if not self._is_valid_email(recipient_email):
            validation_error = "invalid recipient email"
        elif not subject or len(subject) > 255 or "\r" in subject or "\n" in subject:
            validation_error = "invalid email subject"
        elif not isinstance(html_body, str) or not html_body.strip():
            validation_error = "empty email body"

        if validation_error:
            self._safe_log_email(
                recipient_email,
                recipient_name,
                email_type,
                subject[:255] if isinstance(subject, str) else "",
                "failed",
                validation_error,
            )
            return False

        if demo_mode_enabled():
            # Demo visitors type arbitrary addresses; record the email, never send it.
            self._safe_log_email(
                recipient_email, recipient_name, email_type, subject, "sent",
                "Demo mode: recorded, not delivered",
            )
            return True

        providers = self._provider_order()
        for provider_name in providers:
            if provider_name == "smtp":
                sent = self._send_via_smtp(
                    recipient_email,
                    recipient_name,
                    subject,
                    html_body,
                    text_body,
                    email_type,
                    attachments=attachments,
                )
            else:
                sent = self._send_via_resend(
                    recipient_email,
                    recipient_name,
                    subject,
                    html_body,
                    text_body,
                    email_type,
                    attachments=attachments,
                )
            if sent:
                self._safe_log_email(
                    recipient_email, recipient_name, email_type, subject, "sent",
                    # Resend's id, to match its delivery reports (webhook_routes.py).
                    provider_message_id=sent if isinstance(sent, str) else None,
                )
                return True

        error_message = self._last_provider_error if providers else "no email provider configured"
        self._safe_log_email(
            recipient_email,
            recipient_name,
            email_type,
            subject,
            "failed",
            error_message,
        )
        return False

    @staticmethod
    def _mime_attachment(attachment: EmailAttachment):
        maintype, _, subtype = attachment.mime_type.partition("/")
        if maintype == "text":
            part = MIMEText(attachment.content.decode("utf-8"), subtype, "utf-8")
        else:
            part = MIMEBase(maintype, subtype)
            part.set_payload(attachment.content)
            encoders.encode_base64(part)
        for name, value in attachment.params:
            part.set_param(name, value)
        part.add_header("Content-Disposition", "attachment", filename=attachment.filename)
        return part

    def _deliver_smtp_message(self, message: MIMEMultipart, use_ssl: bool) -> None:
        smtp_class = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
        port = self.smtp_ssl_port if use_ssl else self.smtp_port
        kwargs = {"timeout": self.timeout_seconds}
        if use_ssl:
            kwargs["context"] = ssl.create_default_context()
        with smtp_class(self.smtp_host, port, **kwargs) as server:
            server.ehlo()
            if self.use_tls and not use_ssl:
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            smtp_login(server, self.smtp_user, self.smtp_pass)
            server.send_message(message)

    def _send_via_smtp(
        self,
        recipient_email: str,
        recipient_name: str,
        subject: str,
        html_body: str,
        text_body: Optional[str],
        email_type: str,
        attachments: tuple = (),
    ) -> bool:
        """Send through SMTP, falling back to SSL only for transport failures."""
        del email_type
        body = MIMEMultipart("alternative")
        if text_body:
            body.attach(MIMEText(text_body, "plain", "utf-8"))
        body.attach(MIMEText(html_body, "html", "utf-8"))
        if attachments:
            message = MIMEMultipart("mixed")
            message.attach(body)
            for attachment in attachments:
                message.attach(self._mime_attachment(attachment))
        else:
            message = body
        message["From"] = formataddr(
            (self._safe_display_name(self.sender_name), self.sender_email)
        )
        message["To"] = formataddr((self._safe_display_name(recipient_name), recipient_email))
        message["Subject"] = subject

        try:
            self._deliver_smtp_message(message, use_ssl=self.smtp_port == self.smtp_ssl_port)
            return True
        except smtplib.SMTPAuthenticationError:
            self._last_provider_error = "SMTP authentication failed"
            return False
        except smtplib.SMTPRecipientsRefused:
            self._last_provider_error = "SMTP recipient was rejected"
            return False
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
            self._last_provider_error = "SMTP sender or message was rejected"
            return False
        except (smtplib.SMTPException, OSError, TimeoutError, socket.timeout, ssl.SSLError) as exc:
            if self.use_tls and self.smtp_port != self.smtp_ssl_port:
                logger.info("SMTP TLS transport failed; trying configured SSL port")
                try:
                    self._deliver_smtp_message(message, use_ssl=True)
                    return True
                except smtplib.SMTPAuthenticationError:
                    self._last_provider_error = "SMTP authentication failed"
                    return False
                except smtplib.SMTPRecipientsRefused:
                    self._last_provider_error = "SMTP recipient was rejected"
                    return False
                except Exception as ssl_exc:
                    self._last_provider_error = "SMTP connection or delivery failed"
                    logger.warning("SMTP SSL fallback failed (%s)", type(ssl_exc).__name__)
                    return False
            self._last_provider_error = "SMTP connection or delivery failed"
            logger.warning("SMTP delivery failed (%s)", type(exc).__name__)
            return False
        except Exception as exc:
            self._last_provider_error = "SMTP delivery failed"
            logger.warning("Unexpected SMTP failure (%s)", type(exc).__name__)
            return False
    
    def _refuse(self, recipient_email, name, email_type, subject, reason) -> bool:
        """Log an email that cannot be written, and send nothing."""
        self._safe_log_email(
            str(recipient_email or "").strip(), name, email_type, subject, "failed", reason
        )
        return False

    def send_application_received(
        self, candidate_email: str, candidate_name: Optional[str], job_title: Optional[str] = None
    ) -> bool:
        """Confirm an application. Without a name the applicant typed, greet no one by name."""
        role = self._safe_display_name(job_title) if job_title else None
        subject = (
            f"We received your application for {role} - {org_name()}"
            if role else f"We received your application - {org_name()}"
        )
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=candidate_name,
            email_type="application_received",
            **render(
                "application_received", subject[:255], job_title=role,
                greeting=f"Dear {self._safe_display_name(candidate_name)}," if candidate_name else "Hello,",
            ),
        )

    def send_rejection_email(
        self,
        candidate_email: str,
        candidate_name: str,
        reason: Optional[str] = None,
        job_title: Optional[str] = None,
    ) -> bool:
        """Tell a candidate they were rejected, with feedback if there is any.

        ``job_title`` names the application; a person may have several.
        """
        role = self._safe_display_name(job_title) if job_title else None
        subject = (
            f"Your application for {role} - {org_name()}" if role else f"Application Status - {org_name()}"
        )
        name = self._safe_display_name(candidate_name)
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=name,
            email_type="rejection",
            **render(
                "rejection", subject, name=name,
                application=f"your application for the {role} role" if role else "your application",
                reason=str(reason).strip()[:4_000] if reason else None,
            ),
        )

    def send_assessment_cancellation(
        self,
        candidate_email: str,
        candidate_name: str,
        job_title: Optional[str] = None,
    ) -> bool:
        """Tell a candidate their scheduled assessment was cancelled."""
        org = org_name()
        role = self._safe_display_name(job_title) if job_title else None
        name = self._safe_display_name(candidate_name)
        assessment = f"Your scheduled {org} assessment"
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=name,
            email_type="assessment_cancellation",
            **render(
                "assessment_cancellation",
                f"Assessment for {role} cancelled - {org}" if role else f"Assessment cancelled - {org}",
                name=name,
                assessment=f"{assessment} for the {role} role" if role else assessment,
            ),
        )

    def send_password_reset(
        self,
        staff_email: str,
        staff_name: str,
        reset_link: str,
        valid_minutes: int,
    ) -> bool:
        """Send a staff member the link that sets a new password (#69).

        The link carries a secret: it is never logged, and email_logs keeps
        only the subject.
        """
        subject = f"Reset your {org_name()} password"
        if not self._is_valid_http_url(reset_link):
            return self._refuse(staff_email, staff_name, "password_reset", subject, "invalid reset link")
        name = self._safe_display_name(staff_name)
        return self._send_email(
            recipient_email=staff_email,
            recipient_name=name,
            email_type="password_reset",
            **render("password_reset", subject, name=name, link=reset_link, valid_minutes=valid_minutes),
        )

    @staticmethod
    def _timing(start, time_zone, duration_minutes) -> dict:
        """When an assessment is, as the invitation and the reminders say it."""
        zone = resolve_time_zone(time_zone)
        window = timedelta(minutes=START_WINDOW_MINUTES)
        return {
            "when": format_meeting_time(start, zone),
            "start_window": (
                f"any time from {format_clock_time(start - window, zone)} to "
                f"{format_clock_time(start + window, zone)} {zone_label(start.astimezone(zone))}"
            ),
            "duration": f"{duration_minutes} minutes, timed from when you select Start",
        }

    def send_assessment_invitation(
        self,
        candidate_email: str,
        candidate_name: str,
        assessment_link: str,
        scheduled_time,
        interviewer_name: Optional[str] = None,
        additional_info: Optional[str] = None,
        *,
        time_zone: Optional[str] = None,
        sections=None,
        job_title: Optional[str] = None,
        schedule_id=None,
        duration_minutes: int = 60,
    ) -> bool:
        """Invite a candidate to an assessment, with a calendar file attached.

        Args:
            assessment_link: Link to the assessment (carries the candidate's token)
            scheduled_time: An aware datetime, or an ISO 8601 string with an offset
            time_zone: IANA zone to show the time in, normally the interviewer's.
                Without one, DEFAULT_TIME_ZONE, else Asia/Kolkata. The time is
                also shown in UTC, and the link shows it in the candidate's zone.
            sections: The assessment's sections, as section_outline() lists them
            job_title: The role the assessment is for, when known
            schedule_id: Keeps the calendar event the same when it is rescheduled
            duration_minutes: How long the assessment lasts
        """
        org = org_name()
        subject = f"Assessment Invitation - {org}"
        name = self._safe_display_name(candidate_name)
        assessment_link = str(assessment_link or "").strip()
        start = None
        failure = None
        if not self._is_valid_http_url(assessment_link):
            failure = "invalid assessment link"
        else:
            try:
                start = parse_client_datetime(scheduled_time)
            except (TypeError, ValueError):
                failure = "invalid scheduled time"
        if failure:
            return self._refuse(candidate_email, name, "assessment_invitation", subject, failure)

        role = self._safe_display_name(job_title) if job_title else None
        message = render(
            "assessment_invitation", subject, name=name,
            assessment=f"the assessment for the {role} role" if role else "our assessment",
            sections=_describe_sections(sections),
            interviewer=self._safe_display_name(interviewer_name) if interviewer_name else None,
            additional_info=str(additional_info).strip()[:8_000] if additional_info else None,
            preparation=[
                "Open the link before your start time to check your camera and see the "
                "time in your own time zone. Opening it does not start the timer.",
                "Use a laptop or desktop computer with a current browser, a working "
                "camera and a stable internet connection.",
                "Find a quiet, well-lit place where you will not be interrupted. Your "
                "camera stays on while you take the assessment.",
                f"Once you select Start, the {duration_minutes} minutes run without "
                "pausing. If you lose your connection, open the same link to carry on.",
            ],
            link=assessment_link,
            **self._timing(start, time_zone, duration_minutes),
        )

        # The calendar file never carries the link: calendars sync and share
        # events, and the link is the candidate's credential.
        host = urlparse(assessment_link).hostname or "hiresense"
        calendar_file = assessment_event(
            uid=f"assessment-{schedule_id if schedule_id is not None else uuid.uuid4().hex}@{host}",
            start=start,
            duration_minutes=duration_minutes,
            summary=f"{org} assessment for {role}" if role else f"{org} assessment",
            description=(
                f"Start any time from {START_WINDOW_MINUTES} minutes before to "
                f"{START_WINDOW_MINUTES} minutes after this time. The assessment "
                f"lasts {duration_minutes} minutes from when you select Start. "
                "Open the link in your invitation email to begin."
            ),
        )
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=name,
            email_type="assessment_invitation",
            attachments=(
                EmailAttachment(
                    "assessment.ics", calendar_file, "text/calendar", (("method", "PUBLISH"),)
                ),
            ),
            **message,
        )

    def send_assessment_reminder(
        self,
        candidate_email: str,
        candidate_name: str,
        scheduled_time,
        starts_in: str,
        *,
        time_zone: Optional[str] = None,
        job_title: Optional[str] = None,
        duration_minutes: int = 60,
    ) -> bool:
        """Remind a candidate of an assessment. Only the link's hash is stored, so it is not repeated."""
        org = org_name()
        role = self._safe_display_name(job_title) if job_title else None
        name = self._safe_display_name(candidate_name)
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=name,
            email_type="assessment_reminder",
            **render(
                "assessment_reminder", f"Reminder: your assessment starts in {starts_in} - {org}",
                name=name, starts_in=starts_in,
                assessment=f"your assessment for the {role} role" if role else "your assessment",
                **self._timing(parse_client_datetime(scheduled_time), time_zone, duration_minutes),
            ),
        )

    def send_final_decision_email(
        self,
        candidate_email: str,
        candidate_name: str,
        decision: str,
        rationale: Optional[str] = None,
        next_steps: Optional[str] = None,
        scores: Optional[Dict] = None,
        job_title: Optional[str] = None,
    ) -> bool:
        """Send the hiring decision ("Hire" or "No-Hire"), with feedback and scores if given."""
        role = self._safe_display_name(job_title) if job_title else None
        name = self._safe_display_name(candidate_name)
        hired = str(decision or "").strip().lower() in {"hire", "hired", "selected"}
        title = "Congratulations" if hired else "Assessment Results"
        scores = scores or {}
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=name,
            email_type="final_decision",
            **render(
                "final_decision", f"{title}: {role} - {org_name()}" if role else f"{title} - {org_name()}",
                name=name, hired=hired,
                offer=(
                    f"We are delighted to offer you the {role} position!"
                    if role else "We are delighted to offer you a position with us!"
                ),
                application=f"your application for the {role} role" if role else "your application",
                rationale=str(rationale).strip()[:8_000] if rationale else None,
                next_steps=(
                    str(next_steps).strip()[:8_000] if next_steps
                    else "Our HR team will contact you within 2-3 business days with your "
                         "offer letter and onboarding details."
                ),
                scores=[
                    (label, f"{scores[key]}%")
                    for key, label in (
                        ("technical", "Technical score"), ("psychometric", "Work style score"),
                        ("overall", "Overall score"),
                    )
                    if key in scores
                ],
            ),
        )


# Convenience functions for easy import
_email_service = None

def get_email_service() -> EmailService:
    """Get or create email service singleton"""
    global _email_service
    if _email_service is None:
        _email_service = EmailService()
    return _email_service


def send_application_received(
    candidate_email: str, candidate_name: Optional[str], job_title: Optional[str] = None
) -> bool:
    """Confirm an application - convenience function"""
    return get_email_service().send_application_received(candidate_email, candidate_name, job_title)


def send_assessment_reminder(candidate_email: str, candidate_name: str, scheduled_time,
                             starts_in: str, **details) -> bool:
    """Remind a candidate of an assessment - convenience function"""
    return get_email_service().send_assessment_reminder(
        candidate_email, candidate_name, scheduled_time, starts_in, **details
    )


def send_rejection_email(
    candidate_email: str,
    candidate_name: str,
    reason: Optional[str] = None,
    job_title: Optional[str] = None,
) -> bool:
    """Send rejection email - convenience function"""
    return get_email_service().send_rejection_email(
        candidate_email, candidate_name, reason, job_title=job_title
    )


def send_assessment_cancellation(
    candidate_email: str, candidate_name: str, job_title: Optional[str] = None
) -> bool:
    """Send assessment cancellation notice - convenience function"""
    return get_email_service().send_assessment_cancellation(
        candidate_email, candidate_name, job_title=job_title
    )


def send_password_reset(
    staff_email: str, staff_name: str, reset_link: str, valid_minutes: int
) -> bool:
    """Send a staff password reset link - convenience function"""
    return get_email_service().send_password_reset(
        staff_email, staff_name, reset_link, valid_minutes
    )


def send_assessment_invitation(
    candidate_email: str,
    candidate_name: str,
    assessment_link: str,
    scheduled_time,
    interviewer_name: Optional[str] = None,
    additional_info: Optional[str] = None,
    *,
    time_zone: Optional[str] = None,
    sections=None,
    job_title: Optional[str] = None,
    schedule_id=None,
    duration_minutes: int = 60,
) -> bool:
    """Send assessment invitation - convenience function"""
    return get_email_service().send_assessment_invitation(
        candidate_email, candidate_name, assessment_link, scheduled_time,
        interviewer_name, additional_info,
        time_zone=time_zone, sections=sections, job_title=job_title, schedule_id=schedule_id,
        duration_minutes=duration_minutes,
    )


def send_final_decision_email(
    candidate_email: str,
    candidate_name: str,
    decision: str,
    rationale: Optional[str] = None,
    next_steps: Optional[str] = None,
    scores: Optional[Dict] = None,
    job_title: Optional[str] = None,
) -> bool:
    """Send final decision email - convenience function"""
    return get_email_service().send_final_decision_email(
        candidate_email, candidate_name, decision, rationale, next_steps, scores,
        job_title=job_title,
    )
