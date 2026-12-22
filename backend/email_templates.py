"""Renders the emails in templates/email (#89).

Every email is a pair of files, ``<name>.html`` and ``<name>.txt``, that extend a
shared layout. HTML is escaped automatically. A missing value is an error, not a
blank. ``ORG_NAME`` and ``EMAIL_LOGO_URL`` set whose emails they are.

tests/test_email_templates.py compares every email with a stored copy; after a
change of wording run it once with UPDATE_SNAPSHOTS=1 and review the diff.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, StrictUndefined

DEFAULT_ORG_NAME = "HireSense"

_environment = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent / "templates" / "email"),
    autoescape=lambda name: bool(name) and name.endswith(".html"),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)


def org_name() -> str:
    """Whose name the emails carry, on one line."""
    return " ".join((os.environ.get("ORG_NAME") or "").split())[:100] or DEFAULT_ORG_NAME


def _logo_url() -> str | None:
    url = (os.environ.get("EMAIL_LOGO_URL") or "").strip()
    parsed = urlparse(url)
    return url if parsed.scheme == "https" and parsed.netloc and len(url) <= 2048 else None


def render(template: str, subject: str, /, **values) -> dict:
    """The ``subject``, ``html_body`` and ``text_body`` of an email."""
    values.update(subject=subject, org=org_name(), logo_url=_logo_url())
    return {
        "subject": subject,
        "html_body": _environment.get_template(f"{template}.html").render(values),
        "text_body": _environment.get_template(f"{template}.txt").render(values),
    }
