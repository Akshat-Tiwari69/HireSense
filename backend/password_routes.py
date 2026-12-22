"""Staff password routes (#69), under /api/auth next to the sign-in routes.

POST /forgot-password  {"email"}                         always the same answer
POST /reset-password   {"token", "password"}             sets it from an emailed link
POST /change-password  {"current_password", "new_password"}  signed in; answers
                       with a new session token, while every other session ends

See password_reset.py for how links are made, used once and expire.
"""

import logging
import threading

from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from auth import issue_session, validate_email
from demo_mode import demo_mode_enabled
from password_reset import (
    PASSWORD_MAX_LENGTH,
    RESET_TOKEN_MINUTES,
    DemoAccountRefused,
    PasswordChangeRefused,
    change_own_password,
    password_problem,
    reset_with_token,
    send_reset_link,
)
from public_errors import public_message

logger = logging.getLogger(__name__)

password_bp = Blueprint('password', __name__)

RESET_OFF_IN_DEMO = 'Password reset is off in the demo, because the demo sends no email.'
LINK_REQUESTED = (
    'If a staff account uses that address, we sent it a link to choose a new password. '
    f'The link works for {RESET_TOKEN_MINUTES} minutes.'
)


def _spawn(function, *args, **kwargs):
    """Run after the answer."""
    threading.Thread(target=function, args=args, kwargs=kwargs, daemon=True).start()


def _error(message, status):
    return jsonify({'status': 'error', 'message': message}), status


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@password_bp.route('/forgot-password', methods=['POST'])
def forgot_password():
    if demo_mode_enabled():
        return _error(RESET_OFF_IN_DEMO, 403)
    email = _body().get('email')
    email = email.strip().lower() if isinstance(email, str) else ''
    if not email or len(email) > 254 or not validate_email(email):
        return _error('Enter a valid email address.', 400)
    # Nothing here depends on whether the account exists: the lookup and the
    # email happen after the answer.
    _spawn(
        send_reset_link,
        email,
        secret=current_app.config['JWT_SECRET_KEY'],
        ip_address=request.remote_addr,
        user_agent=request.headers.get('User-Agent'),
    )
    return jsonify({'status': 'success', 'message': LINK_REQUESTED}), 200


@password_bp.route('/reset-password', methods=['POST'])
def reset_password():
    if demo_mode_enabled():
        return _error(RESET_OFF_IN_DEMO, 403)
    data = _body()
    problem = password_problem(data.get('password'))
    if problem:
        return _error(problem, 400)
    try:
        user_id = reset_with_token(
            data.get('token'), data['password'], secret=current_app.config['JWT_SECRET_KEY']
        )
    except DemoAccountRefused as error:
        return _error(public_message(error), 403)
    except PasswordChangeRefused as error:
        return _error(public_message(error), 400)
    except Exception:
        logger.exception('[AUTH] Password reset failed')
        return _error('Could not change the password. Please try again.', 500)
    logger.info('[AUTH] User %s set a new password from a reset link', user_id)
    return jsonify({
        'status': 'success',
        'message': 'Your password was changed. Sign in with the new one.',
    }), 200


@password_bp.route('/change-password', methods=['POST'])
@jwt_required()
def change_password():
    data = _body()
    current = data.get('current_password')
    if not isinstance(current, str) or not current or len(current) > PASSWORD_MAX_LENGTH:
        return _error('Enter your current password.', 400)
    problem = password_problem(data.get('new_password'))
    if problem:
        return _error(problem, 400)
    user_id = int(get_jwt_identity())
    try:
        user = change_own_password(user_id, current, data['new_password'])
    except DemoAccountRefused as error:
        return _error(public_message(error), 403)
    except PasswordChangeRefused as error:
        # Not 401: a wrong current password must not end the session it came from.
        return _error(public_message(error), 400)
    except Exception:
        logger.exception('[AUTH] Password change failed for user %s', user_id)
        return _error('Could not change the password. Please try again.', 500)
    if user is None:
        return _error('User not found', 404)
    logger.info('[AUTH] User %s changed their password', user_id)
    return jsonify({
        'status': 'success',
        'message': 'Password changed. Your other sessions were signed out.',
        'data': issue_session(user),
    }), 200
