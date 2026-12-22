"""
Authentication Module
Handles staff login and JWT token management. Staff accounts are created only
through the admin API.
"""

from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, request, jsonify
from flask_jwt_extended import (
    create_access_token,
    jwt_required,
    get_jwt_identity,
    get_jwt
)
import re
import logging
import secrets
from time import perf_counter
from functools import lru_cache
from eventlet import patcher, tpool
from werkzeug.security import generate_password_hash, check_password_hash
from demo_mode import DEMO_ACCOUNTS, demo_mode_enabled
from permissions import ROLE_PERMISSIONS
from user_db import (
    DatabaseError,
    get_user_by_email,
    get_user_by_id,
    revoke_session,
    user_auth_version,
)

# Setup logger
logger = logging.getLogger(__name__)

# Create Blueprint for authentication routes
auth_bp = Blueprint('auth', __name__)

# Email validation pattern
EMAIL_PATTERN = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?)*\.[a-zA-Z]{2,}$'

VALID_ROLES = tuple(ROLE_PERMISSIONS)

# Cache compiled regex pattern for validation (avoids recompiling on each request)
_EMAIL_PATTERN_COMPILED = re.compile(EMAIL_PATTERN)
_DUMMY_PASSWORD_HASH = generate_password_hash("timing-only-nonexistent-account")
SLOW_LOGIN_SECONDS = 2.0


@lru_cache(maxsize=128)
def validate_email(email):
    """Validate email format with cached regex pattern"""
    if not email:
        return False
    return _EMAIL_PATTERN_COMPILED.match(email) is not None


def _off_event_loop(function, *args):
    """Run slow password hashing in a real thread when eventlet runs the server.

    The server is one eventlet process: scrypt on its thread would stall every
    other request, live assessments included, for each login attempt.
    """
    if patcher.is_monkey_patched("thread"):
        return tpool.execute(function, *args)
    return function(*args)


def hash_password(password):
    """Hash a password using Werkzeug's configured password hasher."""
    return _off_event_loop(generate_password_hash, password)


def verify_password(password, password_hash):
    """Verify a password hash and fail closed for malformed legacy values."""
    try:
        return _off_event_loop(check_password_hash, password_hash, password)
    except Exception as exc:
        logger.warning(
            "Password hash could not be verified (%s)",
            type(exc).__name__,
        )
        return False


def _record_login_timing(request_started, lookup_seconds, verify_seconds):
    total_seconds = perf_counter() - request_started
    if total_seconds >= SLOW_LOGIN_SECONDS:
        logger.warning(
            "[AUTH] Slow login request: total=%.3fs lookup=%.3fs verify=%.3fs",
            total_seconds,
            lookup_seconds,
            verify_seconds,
        )


def session_id(claims):
    """What names a sign-in across its renewed tokens; tokens issued before #83 have only a jti."""
    return claims.get('sid') or claims['jti']


def session_ends_at(claims):
    """When the session can no longer be renewed, however active its user is."""
    signed_in = datetime.fromtimestamp(claims.get('auth_time') or claims['iat'], timezone.utc)
    return signed_in + current_app.config['STAFF_SESSION_MAX_AGE']


def _seconds_left(moment, now):
    return max(0, int((moment - now).total_seconds()))


def issue_session(user, renewing=None):
    """A staff JWT carrying the role/sector claims used for RBAC, and the user it names.

    The token is only valid while users.updated_at is unchanged, so any later
    change to the account (a new password, a new role) ends it. `renewing` is the
    claims of the token it replaces: the new one belongs to the same session, and
    never outlives the session's limit.
    """
    now = datetime.now(timezone.utc)
    if renewing is None:
        renewing = {'sid': secrets.token_urlsafe(24), 'auth_time': int(now.timestamp())}
    ends_at = session_ends_at(renewing)
    expires_at = min(now + current_app.config['JWT_ACCESS_TOKEN_EXPIRES'], ends_at)
    # Never zero: the JWT library reads that as a token without an expiry.
    expires_at = max(expires_at, now + timedelta(seconds=1))
    access_token = create_access_token(
        identity=str(user['id']),  # JWT requires a string identity
        expires_delta=expires_at - now,
        additional_claims={
            'role': user['role'],
            'name': user['name'],
            'sector_id': user.get('sector_id'),
            'user_auth_version': user_auth_version(user),
            'sid': session_id(renewing),
            'auth_time': renewing.get('auth_time') or renewing['iat'],
        },
    )
    return {
        'access_token': access_token,
        'expires_in': _seconds_left(expires_at, now),
        'session_ends_in': _seconds_left(ends_at, now),
        'user': {
            'id': user['id'],
            'email': user['email'],
            'role': user['role'],
            'name': user['name'],
            'sector_id': user.get('sector_id')
        }
    }


def _session_response(user):
    return jsonify({
        'status': 'success',
        'message': 'Login successful',
        'data': issue_session(user),
    }), 200


@auth_bp.route('/login', methods=['POST'])
def login():
    """
    Authenticate user and return JWT token
    
    Request body:
    {
        "email": "user@example.com",
        "password": "securepassword"
    }
    
    Returns:
        200: Login successful with JWT token
        400: Missing fields
        401: Invalid credentials
        500: Server error
    """
    request_started = perf_counter()
    try:
        # Get request data
        data = request.get_json(silent=True)
        
        # Validate required fields
        if not isinstance(data, dict) or 'email' not in data or 'password' not in data:
            return jsonify({
                'status': 'error',
                'message': 'Email and password are required'
            }), 400
        
        if not isinstance(data['email'], str) or not isinstance(data['password'], str):
            return jsonify({
                'status': 'error',
                'message': 'Email and password must be strings'
            }), 400

        email = data['email'].strip().lower()
        password = data['password']
        if not email or not password or len(email) > 254 or len(password) > 128:
            return jsonify({
                'status': 'error',
                'message': 'Invalid email or password'
            }), 400
        
        # Get user from the user-domain data module.
        user_lookup_start = perf_counter()
        user = get_user_by_email(email)
        lookup_seconds = perf_counter() - user_lookup_start
        logger.debug("[AUTH] User lookup completed in %.3fs", lookup_seconds)
        
        # Always perform one password-hash check so unknown accounts and wrong
        # passwords have the same expensive code path and generic response.
        verify_start = perf_counter()
        password_hash = user.get('password_hash') if user else _DUMMY_PASSWORD_HASH
        is_valid = verify_password(password, password_hash)
        verify_seconds = perf_counter() - verify_start
        logger.debug("[AUTH] Password verification completed in %.3fs", verify_seconds)

        if not user or not is_valid:
            _record_login_timing(request_started, lookup_seconds, verify_seconds)
            logger.warning("[AUTH] Login rejected")
            return jsonify({
                'status': 'error',
                'message': 'Invalid email or password'
            }), 401
        
        _record_login_timing(request_started, lookup_seconds, verify_seconds)
        logger.info("[AUTH] Login succeeded for user %s with role %s", user['id'], user['role'])
        return _session_response(user)

    except Exception:
        logger.exception("[ERROR] Login failed")
        return jsonify({
            'status': 'error',
            'message': 'Login failed. Please try again later.'
        }), 500


@auth_bp.route('/demo-login', methods=['POST'])
def demo_login():
    """Sign in as the seeded demo account for a role. Exists only when DEMO_MODE=true."""
    if not demo_mode_enabled():
        return jsonify({'status': 'error', 'message': 'Not Found'}), 404
    data = request.get_json(silent=True)
    email = DEMO_ACCOUNTS.get(data.get('role') if isinstance(data, dict) else None)
    if not email:
        return jsonify({
            'status': 'error',
            'message': f"role must be one of: {', '.join(DEMO_ACCOUNTS)}",
        }), 400
    try:
        user = get_user_by_email(email)
    except Exception:
        logger.exception("[ERROR] Demo login failed")
        return jsonify({'status': 'error', 'message': 'Demo is temporarily unavailable.'}), 503
    if not user:
        return jsonify({
            'status': 'error',
            'message': 'Demo accounts are not set up. Run database/seed_demo.py.',
        }), 503
    return _session_response(user)


@auth_bp.route('/refresh', methods=['POST'])
@jwt_required()
def refresh_session():
    """A new token for a session that is still valid.

    The browser asks while its user is active, so only an idle session expires.
    The token travels in the Authorization header, never in a cookie, so another
    site cannot trigger this.
    """
    try:
        user = get_user_by_id(get_jwt_identity())
    except DatabaseError:
        logger.exception('[AUTH] Could not renew a session')
        return jsonify({'status': 'error', 'message': 'Could not renew the session.'}), 503
    if not user:
        return jsonify({'status': 'error', 'message': 'User not found'}), 404
    return jsonify({'status': 'success', 'data': issue_session(user, renewing=get_jwt())}), 200


@auth_bp.route('/logout', methods=['POST'])
@jwt_required()
def logout():
    """End this session on the server: every token it was given stops working."""
    claims = get_jwt()
    try:
        revoke_session(session_id(claims), session_ends_at(claims))
    except Exception:
        logger.exception('[AUTH] Could not record a sign-out')
        return jsonify({'status': 'error', 'message': 'Could not sign out on the server.'}), 503
    logger.info('[AUTH] User %s signed out', get_jwt_identity())
    return jsonify({'status': 'success', 'message': 'Signed out'}), 200


@auth_bp.route('/me', methods=['GET'])
@jwt_required()
def get_current_user():
    """
    Get current authenticated user information
    Protected route - requires valid JWT token
    
    Headers:
        Authorization: Bearer <jwt_token>
    
    Returns:
        200: User information
        401: Invalid or missing token
        404: User not found
        500: Server error
    """
    try:
        # Get user ID from JWT
        user_id = get_jwt_identity()
        
        # Get user from database
        user = get_user_by_id(user_id)
        
        if not user:
            return jsonify({
                'status': 'error',
                'message': 'User not found'
            }), 404
        
        return jsonify({
            'status': 'success',
            'data': {
                'id': user['id'],
                'email': user['email'],
                'role': user['role'],
                'name': user['name'],
                'sector_id': user.get('sector_id'),
                'created_at': user['created_at']
            }
        }), 200
        
    except Exception:
        logger.exception("[ERROR] Failed to get current user")
        return jsonify({
            'status': 'error',
            'message': 'Failed to get user info'
        }), 500


@auth_bp.route('/verify', methods=['GET'])
@jwt_required()
def verify_token():
    """
    Verify JWT token validity
    Protected route - requires valid JWT token
    
    Headers:
        Authorization: Bearer <jwt_token>
    
    Returns:
        200: Token is valid
        401: Invalid or expired token
    """
    try:
        user_id = get_jwt_identity()
        claims = get_jwt()
        now = datetime.now(timezone.utc)

        return jsonify({
            'status': 'success',
            'message': 'Token is valid',
            'data': {
                'user_id': user_id,
                'role': claims.get('role'),
                'name': claims.get('name'),
                'expires_in': _seconds_left(
                    datetime.fromtimestamp(claims['exp'], timezone.utc), now
                ),
                'session_ends_in': _seconds_left(session_ends_at(claims), now),
            }
        }), 200
        
    except Exception:
        logger.exception("[ERROR] Token verification failed")
        return jsonify({
            'status': 'error',
            'message': 'Token verification failed'
        }), 401
