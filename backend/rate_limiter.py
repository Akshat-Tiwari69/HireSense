"""
Rate Limiting Configuration for Flask Backend
Prevents API abuse and ensures fair usage
"""

import hashlib
import os
from urllib.parse import urlsplit

from flask import jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address


def _limit_if_present(limiter, app, endpoint_name, limit, **limit_options):
    """Attach a rate limit to endpoint if it exists."""
    endpoint = app.view_functions.get(endpoint_name)
    if endpoint is not None:
        app.view_functions[endpoint_name] = limiter.limit(
            limit,
            **limit_options,
        )(endpoint)
        return True
    app.logger.warning("[RATE LIMIT] Endpoint not found: %s", endpoint_name)
    return False


def _client_key():
    """Count a candidate's requests per assessment link, everyone else's per IP.

    A college lab or an office sends all its candidates from one address, so a
    per-IP count would make one group share a single candidate's allowance.
    """
    token = request.headers.get('X-Assessment-Token', '').strip()
    if token and (request.blueprint or '').startswith('interviewee'):
        return f"candidate:{hashlib.sha256(token.encode('utf-8')).hexdigest()}"
    return get_remote_address()


# A ceiling per IP on every candidate route, so made-up tokens cannot each get
# their own allowance. A lab of 60 candidates stays well below it.
CANDIDATE_ROUTE_LIMIT_PER_IP = "300 per minute"


def _assessment_submission_key():
    """Scope expensive submissions without storing bearer tokens in limiter keys."""
    assessment_id = (request.view_args or {}).get('assessment_id', 'unknown')
    token = request.headers.get('X-Assessment-Token', '').strip()
    if token:
        token_key = hashlib.sha256(token.encode('utf-8')).hexdigest()
    else:
        token_key = f"ip:{get_remote_address()}"
    return f"assessment:{assessment_id}:{token_key}"


def _password_reset_address_key():
    """Count reset emails per address, without keeping the address in the limiter."""
    payload = request.get_json(silent=True)
    email = payload.get('email') if isinstance(payload, dict) else None
    address = email.strip().lower() if isinstance(email, str) else ''
    return f"password-reset:{hashlib.sha256(address.encode('utf-8')).hexdigest()}"


def _not_a_coding_submission():
    """Keep ordinary assessment autosaves outside the expensive-code quota."""
    payload = request.get_json(silent=True)
    return not (isinstance(payload, dict) and payload.get('type') == 'coding')


def _not_screenshot_evidence():
    """Keep lightweight telemetry outside the screenshot-storage quota."""
    payload = request.get_json(silent=True)
    return not (isinstance(payload, dict) and payload.get('screenshot') is not None)


def init_rate_limiting(app):
    """Initialize rate limiting for the Flask app"""

    # Use Redis if available so limits persist across restarts and workers.
    # Fall back to in-process memory for single-process dev environments.
    redis_url = os.environ.get('REDIS_URL')
    storage_uri = redis_url if redis_url else "memory://"
    if redis_url:
        # Log only scheme and host so query-string secrets (and any userinfo)
        # never reach the startup log.
        parsed = urlsplit(redis_url)
        app.logger.info(
            "[RATE LIMIT] Using Redis storage: %s://%s",
            parsed.scheme,
            parsed.hostname,
        )
    else:
        app.logger.warning("[RATE LIMIT] No REDIS_URL set — using in-memory storage (limits reset on restart)")

    limiter = Limiter(
        app=app,
        key_func=_client_key,
        default_limits=["5000 per day", "1000 per hour"],
        storage_uri=storage_uri,
        # While Redis is unreachable, count in memory instead of failing every request.
        in_memory_fallback_enabled=bool(redis_url),
    )

    # Auth endpoints - stricter limits
    _limit_if_present(limiter, app, 'auth.login', "10 per minute")
    _limit_if_present(limiter, app, 'auth.demo_login', "20 per minute")
    _limit_if_present(limiter, app, 'password.forgot_password', "5 per minute; 20 per hour")
    # Whoever asks, one address gets at most 3 reset emails in 15 minutes, 6 a day.
    _limit_if_present(
        limiter,
        app,
        'password.forgot_password',
        "3 per 15 minutes; 6 per day",
        key_func=_password_reset_address_key,
        override_defaults=False,
    )
    _limit_if_present(limiter, app, 'password.reset_password', "10 per minute")
    _limit_if_present(limiter, app, 'password.change_password', "10 per minute; 30 per hour")

    # File upload - limited
    _limit_if_present(limiter, app, 'resume.upload_resume', "10 per hour")
    # Reading starts a process, and applicants may try a few files.
    _limit_if_present(limiter, app, 'resume.read_resume', "6 per minute; 30 per hour")
    _limit_if_present(limiter, app, 'admin.admin_content.bulk_upload_resumes', "5 per hour")
    _limit_if_present(limiter, app, 'admin.admin_content.ai_enhance_text', "30 per hour")
    _limit_if_present(limiter, app, 'admin.admin_content.upload_question_bank', "10 per hour")
    # Dashboards poll queued work about once a second while someone waits on it.
    _limit_if_present(limiter, app, 'tasks.get_task', "120 per minute")
    _limit_if_present(limiter, app, 'interviewee.interviewee_answers.run_code', "30 per minute")
    # Browsers report their own errors; a broken page should not flood the log.
    _limit_if_present(limiter, app, 'ops.report_client_error', "10 per minute; 60 per hour")
    _limit_if_present(
        limiter,
        app,
        'interviewee.interviewee_answers.submit_answer',
        "6 per minute; 30 per hour",
        key_func=_assessment_submission_key,
        exempt_when=_not_a_coding_submission,
        override_defaults=False,
    )
    # The page sends a draft every 45 seconds at most, and once when it is left.
    _limit_if_present(
        limiter,
        app,
        'interviewee.interviewee_answers.keep_code_draft',
        "10 per minute; 240 per hour",
        key_func=_assessment_submission_key,
    )
    _limit_if_present(
        limiter,
        app,
        'interviewee.interviewee_monitoring.report_violation',
        "120 per minute",
    )
    _limit_if_present(
        limiter,
        app,
        'interviewee.interviewee_monitoring.report_violation',
        "6 per minute; 20 per hour",
        key_func=_assessment_submission_key,
        exempt_when=_not_screenshot_evidence,
        override_defaults=False,
    )

    for endpoint_name in list(app.view_functions):
        if endpoint_name.startswith('interviewee.'):
            _limit_if_present(
                limiter,
                app,
                endpoint_name,
                CANDIDATE_ROUTE_LIMIT_PER_IP,
                key_func=get_remote_address,
                override_defaults=False,
            )

    @app.errorhandler(429)
    def rate_limit_exceeded(_error):
        return jsonify({
            'status': 'error',
            'message': 'Too many requests. Please try again later.'
        }), 429

    return limiter
