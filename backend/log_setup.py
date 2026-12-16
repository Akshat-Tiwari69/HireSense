"""Process-wide logging: JSON lines in production, readable text elsewhere.

Every record logged while a request is handled carries that request's id (the
``X-Request-ID`` response header), so a reported error, a Sentry event and the
log lines around it can be matched. Assessment tokens are removed from every
line, whatever logger wrote it.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone

from flask import g, has_request_context

from request_logger import redact_sensitive_path

LOG_FORMATS = ("json", "text")
_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
_TEXT_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_TEXT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
# Attributes every LogRecord has; anything else was passed with extra=.
_RECORD_ATTRIBUTES = frozenset(
    vars(logging.LogRecord("", logging.INFO, "", 0, "", (), None))
) | {"message", "asctime", "request_id", "taskName"}


def current_request_id() -> str | None:
    """The id of the request being handled, or None outside a request."""
    if has_request_context():
        return g.get("request_id")
    return None


def log_format(environ=os.environ) -> str:
    """LOG_FORMAT, defaulting to json in production and text elsewhere."""
    configured = str(environ.get("LOG_FORMAT", "")).strip().lower()
    if not configured:
        environment = str(environ.get("APP_ENV", "production")).strip().lower()
        return "json" if environment == "production" else "text"
    if configured not in LOG_FORMATS:
        raise RuntimeError("LOG_FORMAT must be json or text")
    return configured


def log_level(environ=os.environ) -> int:
    configured = str(environ.get("LOG_LEVEL", "INFO")).strip().upper() or "INFO"
    if configured not in _LEVELS:
        raise RuntimeError(f"LOG_LEVEL must be one of {', '.join(_LEVELS)}")
    return getattr(logging, configured)


class RequestIdFilter(logging.Filter):
    """Stamp each record with the current request id (None outside requests)."""

    def filter(self, record):
        if getattr(record, "request_id", None) is None:
            record.request_id = current_request_id()
        return True


class TextFormatter(logging.Formatter):
    def __init__(self):
        super().__init__(_TEXT_FORMAT, _TEXT_DATE_FORMAT)

    def formatMessage(self, record):
        request_id = getattr(record, "request_id", None)
        suffix = f" [request {request_id}]" if request_id else ""
        return self._style.format(record) + suffix

    def format(self, record):
        return redact_sensitive_path(super().format(record))


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with any extra= fields as keys."""

    def format(self, record):
        entry = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_path(record.getMessage()),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            entry["request_id"] = request_id
        for key, value in vars(record).items():
            if key not in _RECORD_ATTRIBUTES and not key.startswith("_"):
                entry[key] = value
        if record.exc_info:
            entry["exception"] = redact_sensitive_path(self.formatException(record.exc_info))
        if record.stack_info:
            entry["stack"] = redact_sensitive_path(self.formatStack(record.stack_info))
        return json.dumps(entry, default=str, ensure_ascii=False)


class _HireSenseHandler(logging.StreamHandler):
    """Marks the handler this module installed, so setup can run again."""


def configure_logging(environ=os.environ, stream=None) -> str:
    """Send the root logger to stderr (journald in production); return the format."""
    chosen = log_format(environ)
    handler = _HireSenseHandler(stream or sys.stderr)
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(JsonFormatter() if chosen == "json" else TextFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        if isinstance(existing, _HireSenseHandler):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(log_level(environ))
    return chosen
