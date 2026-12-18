"""The candidate privacy notice's version, and how long candidate data is kept (#81).

PRIVACY_NOTICE_VERSION names the notice text candidates agree to when they
apply. frontend/src/lib/privacy.js holds the same value, and
tests/test_candidate_privacy.py checks that they match: change both whenever
the notice's text changes, so every consent record names the text it covered.

How long data is kept, in days (0 keeps it until an admin erases it):

RETENTION_EVIDENCE_DAYS
    Proctoring screenshots, counted from when the application closed (the
    candidate was hired or rejected). Default 90. The integrity events
    themselves stay, without their images.
RETENTION_RESUME_DAYS
    Resume files, counted from when the application last changed. Default 365.
    The application and its screening results stay, without the file.

data_retention.py deletes what has expired every hour, and writes each purge
to the audit trail. GET /api/privacy tells the public notice these periods.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

PRIVACY_NOTICE_VERSION = "2026-12-16"

# What applying agrees to, as stored in each consent record.
APPLICATION_CONSENT_PURPOSES = (
    "application_review",
    "ai_assisted_screening",
    "proctored_assessment",
    "hiring_emails",
)

DEFAULT_EVIDENCE_DAYS = 90
DEFAULT_RESUME_DAYS = 365
MAX_RETENTION_DAYS = 3650


@dataclass(frozen=True)
class Retention:
    evidence_days: int
    resume_days: int

    def as_dict(self) -> dict:
        return {"evidence_days": self.evidence_days, "resume_days": self.resume_days}


def _days(environ, name: str, default: int) -> int:
    raw = str(environ.get(name, "")).strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number of days") from None
    if not 0 <= value <= MAX_RETENTION_DAYS:
        raise RuntimeError(
            f"{name} must be between 1 and {MAX_RETENTION_DAYS} days, or 0 to keep the data"
        )
    return value


def retention_settings(environ=os.environ) -> Retention:
    """The configured retention periods; RuntimeError names a bad setting."""
    return Retention(
        evidence_days=_days(environ, "RETENTION_EVIDENCE_DAYS", DEFAULT_EVIDENCE_DAYS),
        resume_days=_days(environ, "RETENTION_RESUME_DAYS", DEFAULT_RESUME_DAYS),
    )
