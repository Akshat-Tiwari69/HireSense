"""Staff password reset and self-service password change (#69).

Forgotten password:

- POST /api/auth/forgot-password answers the same way for every address, and
  at once: looking the account up and sending the email happen after the
  answer (send_reset_link), so neither the answer nor its timing tells
  whether an account exists.
- The email links to /reset-password#token=... The token is signed with a key
  derived from JWT_SECRET_KEY, expires after RESET_TOKEN_MINUTES, and names the
  account and a fingerprint of its password hash and last change. Nothing is
  stored: setting the new password changes the fingerprint, so a link works
  once, and any other change to the account (an admin's edit) ends it too.
  The token travels in the URL fragment, which browsers never send to the
  server, so it stays out of access logs and Referer headers.
- POST /api/auth/reset-password sets the password (reset_with_token).

Signed-in staff change their own password with the current one
(change_own_password). Either way users.updated_at moves, which revokes every
session token issued before (see app.py), and the change is audited.

In demo mode no email leaves the server, so reset is off, and the shared demo
accounts' passwords cannot be changed by visitors.
"""

from __future__ import annotations

import hashlib
import hmac
import logging

from itsdangerous import BadSignature, URLSafeTimedSerializer
from psycopg2.extras import RealDictCursor

import audit_trail
from auth import hash_password, verify_password
from db_config import db_connection
from demo_mode import DEMO_ACCOUNTS, demo_mode_enabled
from email_service import send_password_reset
from frontend_url import frontend_base_url
from user_db import user_auth_version
from public_errors import InputError

logger = logging.getLogger(__name__)

RESET_TOKEN_MINUTES = 30
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128
MAX_TOKEN_LENGTH = 512
_TOKEN_SALT = "hiresense.password-reset.v1"
_USER_COLUMNS = "id, email, password_hash, role, name, sector_id, updated_at"

INVALID_LINK = "This reset link is invalid or has expired. Ask for a new one."
WRONG_PASSWORD = "Your current password is not right."
SAME_PASSWORD = "Choose a password different from your current one."
DEMO_ACCOUNT = "The demo accounts' passwords cannot be changed."


class PasswordChangeRefused(InputError):
    """A reset or change that cannot go ahead. The message is for the user."""


class DemoAccountRefused(PasswordChangeRefused):
    """Visitors share the demo accounts, so their passwords stay as they are."""


def password_problem(password) -> str | None:
    """Why ``password`` cannot be used as a new password, or None."""
    if (
        not isinstance(password, str)
        or not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH
    ):
        return f"Use a password of {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters."
    return None


def is_shared_demo_account(email) -> bool:
    return demo_mode_enabled() and str(email or "").strip().lower() in DEMO_ACCOUNTS.values()


def _fingerprint(secret: str, user) -> str:
    """Changes whenever the account's password, or anything else about it, does."""
    material = f"{user['id']}|{user['password_hash']}|{user_auth_version(user)}"
    return hmac.new(
        secret.encode(), b"password-reset|" + material.encode(), hashlib.sha256
    ).hexdigest()


def _serializer(secret: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret, salt=_TOKEN_SALT)


def issue_reset_token(secret: str, user) -> str:
    return _serializer(secret).dumps({"user": user["id"], "fingerprint": _fingerprint(secret, user)})


def _token_claims(secret: str, token) -> tuple[int, str]:
    if not isinstance(token, str) or not 0 < len(token) <= MAX_TOKEN_LENGTH:
        raise PasswordChangeRefused(INVALID_LINK)
    try:
        claims = _serializer(secret).loads(token, max_age=RESET_TOKEN_MINUTES * 60)
    except BadSignature:  # also an expired link (SignatureExpired)
        raise PasswordChangeRefused(INVALID_LINK) from None
    if not isinstance(claims, dict):
        raise PasswordChangeRefused(INVALID_LINK)
    user_id, fingerprint = claims.get("user"), claims.get("fingerprint")
    if isinstance(user_id, bool) or not isinstance(user_id, int) or not isinstance(fingerprint, str):
        raise PasswordChangeRefused(INVALID_LINK)
    return user_id, fingerprint


def _user(cursor, where: str, params, *, lock: bool = False):
    cursor.execute(
        f"SELECT {_USER_COLUMNS} FROM users WHERE {where}"  # noqa: S608 (fixed fragments)
        + (" FOR UPDATE" if lock else ""),
        params,
    )
    return cursor.fetchone()


def _set_password(cursor, user_id: int, password: str):
    """Store the new password and move updated_at, which revokes older sessions."""
    cursor.execute(
        "UPDATE users SET password_hash = %s, updated_at = CURRENT_TIMESTAMP "
        f"WHERE id = %s RETURNING {_USER_COLUMNS}",  # noqa: S608 (fixed fragments)
        (hash_password(password), user_id),
    )
    return cursor.fetchone()


def send_reset_link(email: str, *, secret: str, ip_address=None, user_agent=None) -> bool:
    """Email a reset link when ``email`` names a staff account; True when sent.

    Runs after the request has been answered, so it takes the requester's
    address and browser for the audit trail as arguments.
    """
    try:
        with db_connection() as conn:
            user = _user(conn.cursor(cursor_factory=RealDictCursor), "lower(email) = %s", (email,))
        if user is None or is_shared_demo_account(user["email"]):
            return False
        link = f"{frontend_base_url()}/reset-password#token={issue_reset_token(secret, user)}"
        delivered = bool(send_password_reset(user["email"], user["name"], link, RESET_TOKEN_MINUTES))
        with db_connection() as conn:
            audit_trail.record(
                conn.cursor(), "request_password_reset", entity_type="user", entity_id=user["id"],
                details={"actor": "visitor", "delivered": delivered},
                ip_address=ip_address, user_agent=user_agent,
            )
            conn.commit()
        return delivered
    except Exception:
        logger.exception("[AUTH] Could not send a password reset link")
        return False


def reset_with_token(token, new_password: str, *, secret: str) -> int:
    """Set the password of the account a reset link names; returns its id.

    Raises PasswordChangeRefused for a link that is malformed, expired, used,
    or older than the account's last change.
    """
    user_id, fingerprint = _token_claims(secret, token)
    with db_connection() as conn:
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        user = _user(cursor, "id = %s", (user_id,), lock=True)
        if user is None or not hmac.compare_digest(fingerprint, _fingerprint(secret, user)):
            raise PasswordChangeRefused(INVALID_LINK)
        if is_shared_demo_account(user["email"]):
            raise DemoAccountRefused(DEMO_ACCOUNT)
        _set_password(cursor, user_id, new_password)
        audit_trail.record(
            cursor, "reset_password", entity_type="user", entity_id=user_id, actor_id=user_id,
            changes={"password": audit_trail.CHANGED},
        )
        conn.commit()
    return user_id


def change_own_password(user_id: int, current_password: str, new_password: str):
    """Change a signed-in user's password; returns the updated user, or None if gone.

    Raises PasswordChangeRefused when the current password is wrong or the new
    one is the same, and DemoAccountRefused for a shared demo account.
    """
    with db_connection() as conn:
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        user = _user(cursor, "id = %s", (user_id,), lock=True)
        if user is None:
            return None
        if is_shared_demo_account(user["email"]):
            raise DemoAccountRefused(DEMO_ACCOUNT)
        if not verify_password(current_password, user["password_hash"]):
            raise PasswordChangeRefused(WRONG_PASSWORD)
        if new_password == current_password:
            raise PasswordChangeRefused(SAME_PASSWORD)
        updated = _set_password(cursor, user_id, new_password)
        audit_trail.record(
            cursor, "change_password", entity_type="user", entity_id=user_id, actor_id=user_id,
            changes={"password": audit_trail.CHANGED},
        )
        conn.commit()
    return dict(updated)
