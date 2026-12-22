"""Delivery reports from Resend (#89): POST /api/webhooks/resend.

Resend tells here whether an email arrived or bounced, and email_logs keeps it, so
that an interviewer sees an invitation that never reached the candidate. Anyone can
call the address: a report counts only when it is signed with
RESEND_WEBHOOK_SECRET (Svix's scheme, https://docs.svix.com/receiving/verifying-payloads/how-manual).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import time

from flask import Blueprint, jsonify, request

from datetime_utils import parse_client_datetime
from email_db import record_delivery

logger = logging.getLogger(__name__)

webhook_bp = Blueprint("webhooks", __name__)

# An old signed report must not be replayed.
TOLERANCE_SECONDS = 300
MAX_BODY_BYTES = 256 * 1024
# An email is logged just after Resend accepts it, so its first report can come
# before that. Refused, the report is sent again a little later.
UNKNOWN_RETRY_SECONDS = 120

_NOT_DELIVERED = {
    "email.bounced": "The address did not accept the email",
    "email.suppressed": "Resend no longer sends to this address after earlier bounces or complaints",
    "email.failed": "The email could not be sent",
}


def _signing_key() -> bytes | None:
    secret = (os.environ.get("RESEND_WEBHOOK_SECRET") or "").strip()
    try:
        return base64.b64decode(secret.removeprefix("whsec_"), validate=True) or None
    except (binascii.Error, ValueError):
        logger.error("RESEND_WEBHOOK_SECRET is not a valid signing secret")
        return None


def signature_is_valid(key: bytes, headers, body: bytes, now: float) -> bool:
    message_id = headers.get("svix-id", "")
    timestamp = headers.get("svix-timestamp", "")
    if not message_id or not (timestamp.isascii() and timestamp.isdigit() and len(timestamp) <= 12):
        return False
    if abs(now - int(timestamp)) > TOLERANCE_SECONDS:
        return False
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
    # Several signatures are sent while a secret is being replaced.
    return any(
        version == "v1" and hmac.compare_digest(expected, signature.encode())
        for version, _, signature in (
            part.partition(",") for part in headers.get("svix-signature", "").split()
        )
    )


def _reason(event_type: str, data: dict) -> str:
    bounce = data.get("bounce")
    detail = bounce.get("message") if isinstance(bounce, dict) else None
    text = _NOT_DELIVERED[event_type]
    return f"{text}: {' '.join(detail.split())[:300]}" if isinstance(detail, str) and detail.strip() else text


def _is_fresh(event: dict, now: float) -> bool:
    try:
        created = parse_client_datetime(event.get("created_at")).timestamp()
    except (TypeError, ValueError, AttributeError):
        return False
    return now - created < UNKNOWN_RETRY_SECONDS


@webhook_bp.route("/resend", methods=["POST"])
def resend_webhook():
    key = _signing_key()
    if key is None:
        return jsonify({"status": "error", "message": "Delivery reports are not configured"}), 503
    if (request.content_length or 0) > MAX_BODY_BYTES:
        return jsonify({"status": "error", "message": "The report is too large"}), 413
    body = request.get_data(cache=False)
    now = time.time()
    if not signature_is_valid(key, request.headers, body, now):
        return jsonify({"status": "error", "message": "Invalid signature"}), 401

    try:
        event = json.loads(body)
    except ValueError:
        event = None
    data = event.get("data") if isinstance(event, dict) else None
    event_type = event.get("type") if isinstance(event, dict) else None
    message_id = data.get("email_id") if isinstance(data, dict) else None
    if not isinstance(event_type, str) or not isinstance(message_id, str):
        return jsonify({"status": "error", "message": "Unknown report"}), 400

    if event_type == "email.delivered":
        status, reason = "delivered", None
    elif event_type in _NOT_DELIVERED:
        status, reason = "bounced", _reason(event_type, data)
    else:
        return jsonify({"status": "success"})  # opened, clicked, delayed and the like
    try:
        found = record_delivery(message_id, status, reason)
    except Exception:
        logger.exception("[WEBHOOK] Could not save a delivery report")
        return jsonify({"status": "error", "message": "Internal server error"}), 500  # sent again later
    if not found and _is_fresh(event, now):
        return jsonify({"status": "error", "message": "Unknown email"}), 404
    return jsonify({"status": "success"})
