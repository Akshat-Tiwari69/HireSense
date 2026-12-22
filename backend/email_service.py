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
from html import escape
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
        self.sender_name = os.environ.get("SMTP_SENDER_NAME", "HireSense")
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
        email_type: str,
        attachments: tuple = (),
    ) -> bool:
        """Send through Resend with a bounded HTTP timeout."""
        del recipient_name, email_type
        message = {
            "from": formataddr(
                (self._safe_display_name(self.sender_name), self.resend_from_email)
            ),
            "to": [recipient_email],
            "subject": subject,
            "html": html_body,
        }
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
                return False
            result = json.loads(response_body or b"{}")
            if not isinstance(result, dict) or not result.get("id"):
                self._last_provider_error = "Resend returned an invalid response"
                return False
            return True
        except HTTPError as exc:
            self._last_provider_error = f"Resend rejected request (HTTP {exc.code})"
        except (URLError, TimeoutError, socket.timeout):
            self._last_provider_error = "Resend request timed out or was unreachable"
        except (json.JSONDecodeError, ValueError, OSError):
            self._last_provider_error = "Resend returned an invalid response"
        except Exception as exc:
            self._last_provider_error = "Resend delivery failed"
            logger.warning("Unexpected Resend failure (%s)", type(exc).__name__)
        return False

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
                    email_type,
                    attachments=attachments,
                )
            if sent:
                self._safe_log_email(
                    recipient_email, recipient_name, email_type, subject, "sent"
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
    
    def send_rejection_email(
        self,
        candidate_email: str,
        candidate_name: str,
        reason: Optional[str] = None,
        job_title: Optional[str] = None,
    ) -> bool:
        """
        Send rejection email to candidate
        
        Args:
            candidate_email: Candidate's email address
            candidate_name: Candidate's name
            reason: Optional reason for rejection
            job_title: The role applied for; a person may have several applications
        
        Returns:
            bool: True if sent successfully
        """
        role_text = self._safe_display_name(job_title) if job_title else None
        subject = (
            f"Your application for {role_text} - HireSense"
            if role_text
            else "Application Status - HireSense"
        )
        application_text = (
            f"your application for the {role_text} role" if role_text else "your application"
        )
        candidate_name = self._safe_display_name(candidate_name)
        candidate_name_html = escape(candidate_name)
        reason_text = str(reason).strip()[:4_000] if reason else None
        reason_html = escape(reason_text) if reason_text else None
        
        # HTML email template
        html_body = f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background-color: #2c3e50; color: white; padding: 20px; text-align: center; }}
        .content {{ background-color: #f9f9f9; padding: 30px; border: 1px solid #ddd; }}
        .footer {{ text-align: center; padding: 20px; color: #777; font-size: 12px; }}
        .button {{ 
            display: inline-block; 
            padding: 12px 24px; 
            background-color: #3498db; 
            color: white; 
            text-decoration: none; 
            border-radius: 5px; 
            margin: 20px 0;
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>HireSense</h1>
        </div>
        <div class="content">
            <h2>Dear {candidate_name_html},</h2>
            
            <p>Thank you for your interest in joining our team and for taking the time to submit your application.</p>
            
            <p>After careful review of your qualifications, we regret to inform you that we will not be moving forward with {escape(application_text)} at this time.</p>
            
            {f'<p><strong>Feedback:</strong> {reason_html}</p>' if reason_html else ''}
            
            <p>We appreciate the effort you put into your application. We encourage you to apply for future opportunities that match your skills and experience.</p>
            
            <p>We wish you the best in your job search and future career endeavors.</p>
            
            <p>Best regards,<br>
            <strong>HireSense Team</strong></p>
        </div>
        <div class="footer">
            <p>This is an automated message. Please do not reply to this email.</p>
            <p>&copy; 2026 HireSense. All rights reserved.</p>
        </div>
    </div>
</body>
</html>
"""
        
        # Plain text version
        text_body = f"""
Dear {candidate_name},

Thank you for your interest in joining our team and for taking the time to submit your application.

After careful review of your qualifications, we regret to inform you that we will not be moving forward with {application_text} at this time.

{'Feedback: ' + reason_text if reason_text else ''}

We appreciate the effort you put into your application. We encourage you to apply for future opportunities that match your skills and experience.

We wish you the best in your job search and future career endeavors.

Best regards,
HireSense Team

---
This is an automated message. Please do not reply to this email.
© 2026 HireSense. All rights reserved.
"""
        
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=candidate_name,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            email_type="rejection"
        )
    
    def send_assessment_cancellation(
        self,
        candidate_email: str,
        candidate_name: str,
        job_title: Optional[str] = None,
    ) -> bool:
        """Tell a candidate their scheduled assessment was cancelled."""
        role_text = self._safe_display_name(job_title) if job_title else None
        subject = (
            f"Assessment for {role_text} cancelled - HireSense"
            if role_text
            else "Assessment cancelled - HireSense"
        )
        assessment_text = (
            f"Your scheduled HireSense assessment for the {role_text} role"
            if role_text
            else "Your scheduled HireSense assessment"
        )
        candidate_name = self._safe_display_name(candidate_name)
        candidate_name_html = escape(candidate_name)
        html_body = f"""
<!DOCTYPE html>
<html>
<body style="font-family: Arial, sans-serif; line-height: 1.6; color: #333;">
    <div style="max-width: 600px; margin: 0 auto; padding: 20px;">
        <h2>Dear {candidate_name_html},</h2>
        <p>{escape(assessment_text)} has been cancelled, and the
        assessment link we sent you no longer works.</p>
        <p>If the hiring team schedules a new assessment, you will receive a new
        invitation with a new link.</p>
        <p>Best regards,<br><strong>HireSense Team</strong></p>
        <p style="color: #777; font-size: 12px;">This is an automated message.
        Please do not reply to this email.</p>
    </div>
</body>
</html>
"""
        text_body = f"""
Dear {candidate_name},

{assessment_text} has been cancelled, and the assessment link
we sent you no longer works.

If the hiring team schedules a new assessment, you will receive a new invitation
with a new link.

Best regards,
HireSense Team

---
This is an automated message. Please do not reply to this email.
"""
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=candidate_name,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            email_type="assessment_cancellation",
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
        if not self._is_valid_http_url(reset_link):
            self._safe_log_email(
                staff_email, staff_name, "password_reset", "Reset your HireSense password",
                "failed", "invalid reset link",
            )
            return False
        staff_name = self._safe_display_name(staff_name)
        link_html = escape(reset_link, quote=True)
        html_body = f"""
<!DOCTYPE html>
<html>
<body style="font-family: Arial, sans-serif; line-height: 1.6; color: #333;">
    <div style="max-width: 600px; margin: 0 auto; padding: 20px;">
        <h2>Hello {escape(staff_name)},</h2>
        <p>Someone asked to reset the password of your HireSense staff account.
        To choose a new password, open this link within {valid_minutes} minutes:</p>
        <p style="margin: 24px 0;">
            <a href="{link_html}" style="background: #2563eb; color: #fff; padding: 12px 20px;
               border-radius: 6px; text-decoration: none; display: inline-block;">Choose a new password</a>
        </p>
        <p>The link works once. Choosing a new password signs your account out
        everywhere else.</p>
        <p>If you did not ask for this, ignore this email: your password stays
        the same.</p>
        <p style="color: #777; font-size: 12px;">If the button does not work, copy
        this address into your browser:<br>{link_html}</p>
        <p style="color: #777; font-size: 12px;">This is an automated message.
        Please do not reply to this email.</p>
    </div>
</body>
</html>
"""
        text_body = f"""
Hello {staff_name},

Someone asked to reset the password of your HireSense staff account. To choose
a new password, open this link within {valid_minutes} minutes:

{reset_link}

The link works once. Choosing a new password signs your account out everywhere
else.

If you did not ask for this, ignore this email: your password stays the same.

---
This is an automated message. Please do not reply to this email.
"""
        return self._send_email(
            recipient_email=staff_email,
            recipient_name=staff_name,
            subject="Reset your HireSense password",
            html_body=html_body,
            text_body=text_body,
            email_type="password_reset",
        )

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
            candidate_email: Candidate's email address
            candidate_name: Candidate's name
            assessment_link: Link to the assessment (carries the candidate's token)
            scheduled_time: An aware datetime, or an ISO 8601 string with an offset
            interviewer_name: Name of the interviewer (optional)
            additional_info: Additional instructions (optional)
            time_zone: IANA zone to show the time in, normally the interviewer's.
                Without one, DEFAULT_TIME_ZONE, else Asia/Kolkata. The time is
                also shown in UTC, and the link shows it in the candidate's zone.
            sections: The assessment's sections, as section_outline() lists them
            job_title: The role the assessment is for, when known
            schedule_id: Keeps the calendar event the same when it is rescheduled
            duration_minutes: How long the assessment lasts

        Returns:
            bool: True if sent successfully
        """
        subject = "Assessment Invitation - HireSense"
        candidate_name = self._safe_display_name(candidate_name)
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
            self._safe_log_email(
                str(candidate_email or "").strip(),
                candidate_name,
                "assessment_invitation",
                subject,
                "failed",
                failure,
            )
            return False

        zone = resolve_time_zone(time_zone)
        window = timedelta(minutes=START_WINDOW_MINUTES)
        when_text = format_meeting_time(start, zone)
        window_text = (
            f"any time from {format_clock_time(start - window, zone)} to "
            f"{format_clock_time(start + window, zone)} {zone_label(start.astimezone(zone))}"
        )
        duration_text = f"{duration_minutes} minutes, timed from when you select Start"
        role_text = self._safe_display_name(job_title) if job_title else None
        assessment_name = f"the assessment for the {role_text} role" if role_text else "our assessment"
        section_lines = _describe_sections(sections)
        preparation = [
            "Open the link before your start time to check your camera and see the "
            "time in your own time zone. Opening it does not start the timer.",
            "Use a laptop or desktop computer with a current browser, a working "
            "camera and a stable internet connection.",
            "Find a quiet, well-lit place where you will not be interrupted. Your "
            "camera stays on while you take the assessment.",
            f"Once you select Start, the {duration_minutes} minutes run without "
            "pausing. If you lose your connection, open the same link to carry on.",
        ]
        interviewer_text = (
            self._safe_display_name(interviewer_name) if interviewer_name else None
        )
        additional_text = str(additional_info).strip()[:8_000] if additional_info else None

        candidate_name_html = escape(candidate_name)
        assessment_link_html = escape(assessment_link, quote=True)
        interviewer_html = escape(interviewer_text) if interviewer_text else None
        additional_html = escape(additional_text) if additional_text else None
        sections_html = (
            '<div class="instructions"><h3>What the assessment covers</h3><ul>'
            + "".join(f"<li>{escape(line)}</li>" for line in section_lines)
            + "</ul></div>"
            if section_lines
            else ""
        )
        preparation_html = "".join(f"<li>{escape(line)}</li>" for line in preparation)

        html_body = f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background-color: #27ae60; color: white; padding: 20px; text-align: center; }}
        .content {{ background-color: #f9f9f9; padding: 30px; border: 1px solid #ddd; }}
        .highlight {{ background-color: #fff3cd; padding: 15px; border-left: 4px solid #ffc107; margin: 20px 0; }}
        .button {{
            display: inline-block;
            padding: 15px 30px;
            background-color: #27ae60;
            color: white !important;
            text-decoration: none;
            border-radius: 5px;
            margin: 20px 0;
            font-weight: bold;
        }}
        .footer {{ text-align: center; padding: 20px; color: #777; font-size: 12px; }}
        .instructions {{ background-color: #e8f5e9; padding: 15px; border-radius: 5px; margin: 15px 0; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>🎉 Congratulations!</h1>
        </div>
        <div class="content">
            <h2>Dear {candidate_name_html},</h2>

            <p>Great news! After reviewing your application, we are pleased to invite you to take {escape(assessment_name)}.</p>

            <div class="highlight">
                <p><strong>📅 When:</strong> {escape(when_text)}</p>
                <p><strong>⏰ Start window:</strong> {escape(window_text)}</p>
                <p><strong>⏱️ Duration:</strong> {escape(duration_text)}</p>
            </div>

            {sections_html}

            {f'<p><strong>Contact Person:</strong> {interviewer_html}</p>' if interviewer_html else ''}

            {f'<div class="instructions"><p>{additional_html}</p></div>' if additional_html else ''}

            <p><strong>Before you start:</strong></p>
            <ul>{preparation_html}</ul>

            <center>
                <a href="{assessment_link_html}" class="button">Open Assessment</a>
            </center>

            <p>A calendar file is attached so you can add the assessment to your calendar.</p>

            <p>If you need to reschedule or have any questions, please contact us as soon as possible.</p>

            <p>Good luck! We're excited to see your skills in action.</p>

            <p>Best regards,<br>
            <strong>HireSense Team</strong></p>
        </div>
        <div class="footer">
            <p>This is an automated message. Please do not reply to this email.</p>
            <p>&copy; 2026 HireSense. All rights reserved.</p>
        </div>
    </div>
</body>
</html>
"""

        sections_text = (
            "What the assessment covers:\n"
            + "\n".join(f"- {line}" for line in section_lines)
            + "\n\n"
            if section_lines
            else ""
        )
        contact_text = f"Contact Person: {interviewer_text}\n\n" if interviewer_text else ""
        extra_text = f"{additional_text}\n\n" if additional_text else ""
        preparation_text = "\n".join(f"- {line}" for line in preparation)
        text_body = f"""
🎉 Congratulations!

Dear {candidate_name},

Great news! After reviewing your application, we are pleased to invite you to take {assessment_name}.

📅 When: {when_text}
⏰ Start window: {window_text}
⏱️ Duration: {duration_text}

{sections_text}{contact_text}{extra_text}Before you start:
{preparation_text}

Assessment Link: {assessment_link}

A calendar file is attached so you can add the assessment to your calendar.

If you need to reschedule or have any questions, please contact us as soon as possible.

Good luck! We're excited to see your skills in action.

Best regards,
HireSense Team

---
This is an automated message. Please do not reply to this email.
© 2026 HireSense. All rights reserved.
"""

        # The calendar file never carries the link: calendars sync and share
        # events, and the link is the candidate's credential.
        host = urlparse(assessment_link).hostname or "hiresense"
        calendar_file = assessment_event(
            uid=f"assessment-{schedule_id if schedule_id is not None else uuid.uuid4().hex}@{host}",
            start=start,
            duration_minutes=duration_minutes,
            summary=f"HireSense assessment for {role_text}" if role_text else "HireSense assessment",
            description=(
                f"Start any time from {START_WINDOW_MINUTES} minutes before to "
                f"{START_WINDOW_MINUTES} minutes after this time. The assessment "
                f"lasts {duration_minutes} minutes from when you select Start. "
                "Open the link in your invitation email to begin."
            ),
        )

        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=candidate_name,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            email_type="assessment_invitation",
            attachments=(
                EmailAttachment(
                    "assessment.ics", calendar_file, "text/calendar", (("method", "PUBLISH"),)
                ),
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
        """
        Send final hiring decision email to candidate
        
        Args:
            candidate_email: Candidate's email address
            candidate_name: Candidate's name
            decision: "Hire" or "No-Hire"
            rationale: Explanation for the decision (optional)
            next_steps: Information about next steps (optional)
            scores: Assessment scores dictionary (optional)
            job_title: The role the decision is for (optional)
        
        Returns:
            bool: True if sent successfully
        """
        role_text = self._safe_display_name(job_title) if job_title else None
        offer_text = (
            f"We are delighted to offer you the {role_text} position!"
            if role_text
            else "We are delighted to offer you a position with us!"
        )
        application_text = (
            f"your application for the {role_text} role" if role_text else "your application"
        )
        candidate_name = self._safe_display_name(candidate_name)
        candidate_name_html = escape(candidate_name)
        rationale_text = str(rationale).strip()[:8_000] if rationale else None
        rationale_html = escape(rationale_text) if rationale_text else None
        next_steps_text = str(next_steps).strip()[:8_000] if next_steps else None
        next_steps_html = escape(next_steps_text) if next_steps_text else None
        is_hired = str(decision or "").strip().lower() in {"hire", "hired", "selected"}
        
        subject = f"{'Congratulations' if is_hired else 'Assessment Results'} - HireSense"
        if role_text:
            subject = f"{'Congratulations' if is_hired else 'Assessment Results'}: {role_text} - HireSense"
        
        if is_hired:
            # Positive decision email
            html_body = f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background-color: #27ae60; color: white; padding: 20px; text-align: center; }}
        .content {{ background-color: #f9f9f9; padding: 30px; border: 1px solid #ddd; }}
        .success-box {{ background-color: #d4edda; border: 1px solid #c3e6cb; padding: 15px; border-radius: 5px; margin: 20px 0; }}
        .footer {{ text-align: center; padding: 20px; color: #777; font-size: 12px; }}
        .scores {{ background-color: #fff; padding: 15px; border-radius: 5px; margin: 15px 0; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>🎉 Congratulations!</h1>
        </div>
        <div class="content">
            <h2>Dear {candidate_name_html},</h2>
            
            <div class="success-box">
                <h3>{escape(offer_text)}</h3>
            </div>
            
            <p>We were impressed by your performance in the assessment and believe you will be a valuable addition to our team.</p>
            
            {f'<p><strong>Assessment Feedback:</strong> {rationale_html}</p>' if rationale_html else ''}
            
            {self._format_scores_html(scores) if scores else ''}
            
            {f'<div class="success-box"><h4>Next Steps:</h4><p>{next_steps_html}</p></div>' if next_steps_html else
            '<div class="success-box"><h4>Next Steps:</h4><p>Our HR team will contact you within 2-3 business days with your offer letter and onboarding details.</p></div>'}
            
            <p>Welcome to the team! We look forward to working with you.</p>
            
            <p>Best regards,<br>
            <strong>HireSense Team</strong></p>
        </div>
        <div class="footer">
            <p>This is an automated message. Please do not reply to this email.</p>
            <p>&copy; 2026 HireSense. All rights reserved.</p>
        </div>
    </div>
</body>
</html>
"""
        else:
            # Negative decision email
            html_body = f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background-color: #2c3e50; color: white; padding: 20px; text-align: center; }}
        .content {{ background-color: #f9f9f9; padding: 30px; border: 1px solid #ddd; }}
        .footer {{ text-align: center; padding: 20px; color: #777; font-size: 12px; }}
        .scores {{ background-color: #fff; padding: 15px; border-radius: 5px; margin: 15px 0; }}
        .feedback-box {{ background-color: #fff3cd; padding: 15px; border-radius: 5px; margin: 15px 0; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>Assessment Results</h1>
        </div>
        <div class="content">
            <h2>Dear {candidate_name_html},</h2>
            
            <p>Thank you for completing our assessment. We appreciate the time and effort you invested in the process.</p>
            
            <p>After careful evaluation of your assessment results, we have decided not to proceed with {escape(application_text)} at this time.</p>
            
            {f'<div class="feedback-box"><strong>Feedback:</strong> {rationale_html}</div>' if rationale_html else ''}
            
            {self._format_scores_html(scores) if scores else ''}
            
            <p>We encourage you to continue developing your skills and apply for future opportunities with us. Your dedication to completing the assessment is commendable.</p>
            
            <p>We wish you the best in your job search and future career endeavors.</p>
            
            <p>Best regards,<br>
            <strong>HireSense Team</strong></p>
        </div>
        <div class="footer">
            <p>This is an automated message. Please do not reply to this email.</p>
            <p>&copy; 2026 HireSense. All rights reserved.</p>
        </div>
    </div>
</body>
</html>
"""
        
        # Plain text version
        if is_hired:
            text_body = f"""
🎉 Congratulations!

Dear {candidate_name},

{offer_text}

We were impressed by your performance in the assessment and believe you will be a valuable addition to our team.

{'Assessment Feedback: ' + rationale_text if rationale_text else ''}

{self._format_scores_text(scores) if scores else ''}

Next Steps:
{next_steps_text if next_steps_text else 'Our HR team will contact you within 2-3 business days with your offer letter and onboarding details.'}

Welcome to the team! We look forward to working with you.

Best regards,
HireSense Team
"""
        else:
            text_body = f"""
Assessment Results

Dear {candidate_name},

Thank you for completing our assessment. We appreciate the time and effort you invested in the process.

After careful evaluation of your assessment results, we have decided not to proceed with {application_text} at this time.

{'Feedback: ' + rationale_text if rationale_text else ''}

{self._format_scores_text(scores) if scores else ''}

We encourage you to continue developing your skills and apply for future opportunities with us.

We wish you the best in your job search and future career endeavors.

Best regards,
HireSense Team
"""
        
        return self._send_email(
            recipient_email=candidate_email,
            recipient_name=candidate_name,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            email_type="final_decision"
        )
    
    def _format_scores_html(self, scores: Dict) -> str:
        """Format scores dictionary as HTML"""
        if not scores:
            return ""
        
        html = '<div class="scores"><h4>Your Assessment Scores:</h4><ul>'
        
        if 'technical' in scores:
            html += f'<li><strong>Technical Score:</strong> {escape(str(scores["technical"]))}%</li>'
        if 'psychometric' in scores:
            html += f'<li><strong>Psychometric Score:</strong> {escape(str(scores["psychometric"]))}%</li>'
        if 'overall' in scores:
            html += f'<li><strong>Overall Score:</strong> {escape(str(scores["overall"]))}%</li>'
        
        html += '</ul></div>'
        return html
    
    def _format_scores_text(self, scores: Dict) -> str:
        """Format scores dictionary as plain text"""
        if not scores:
            return ""
        
        text = "Your Assessment Scores:\n"
        
        if 'technical' in scores:
            text += f"- Technical Score: {scores['technical']}%\n"
        if 'psychometric' in scores:
            text += f"- Psychometric Score: {scores['psychometric']}%\n"
        if 'overall' in scores:
            text += f"- Overall Score: {scores['overall']}%\n"
        
        return text


# Convenience functions for easy import
_email_service = None

def get_email_service() -> EmailService:
    """Get or create email service singleton"""
    global _email_service
    if _email_service is None:
        _email_service = EmailService()
    return _email_service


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
