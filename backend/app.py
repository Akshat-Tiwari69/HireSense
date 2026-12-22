from flask import Flask, g, jsonify, request
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from dotenv import load_dotenv
import socketio
import os
import logging
from pathlib import Path
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge, ServiceUnavailable
from storage_config import get_upload_root
from code_runner_config import code_runner_status
from proctoring_ice import relay_status, report_settings_problems
from demo_mode import demo_mode_enabled
from document_text import parse_limits

# Load environment variables
# Priority: local.env (for local development) > .env (for production)

# Tests (APP_ENV=test) must not inherit a developer's local settings.
local_env_path = Path(__file__).parent / 'local.env'
if os.environ.get('APP_ENV') == 'test':
    loaded_env_file = 'environment only'
elif local_env_path.exists():
    load_dotenv(local_env_path)
    loaded_env_file = local_env_path.name
else:
    # Fall back to .env
    load_dotenv()
    loaded_env_file = '.env'
# Trigger reload for updated SMTP credentials
from request_logger import init_request_logging
from security_headers import (
    DEVELOPMENT_ENVIRONMENTS,
    add_security_headers,
    configure_proxy_headers,
    configured_cors_origins,
    validate_jwt_secret,
)
from datetime import timedelta
from auth import auth_bp, session_id
from interviewer_routes import interviewer_bp
from interviewee_routes import interviewee_bp
from admin_routes import admin_bp
from proctor_routes import proctor_bp
from job_routes import jobs_bp
from resume_routes import resume_bp
from db_config import get_connection, return_connection
from json_provider import IsoJSONProvider
from schema_version import schema_readiness
from user_db import DatabaseError, get_session_user, user_auth_version
from log_setup import configure_logging
from error_tracking import init_error_tracking

# JSON lines in production (LOG_FORMAT=text for plain text), each with its
# request's id; then Sentry, when SENTRY_DSN is set.
configure_logging()
init_error_tracking()

# Initialize Flask app
app = Flask(__name__)
# Every API date is ISO 8601 with its offset, not Flask's default HTTP date.
app.json = IsoJSONProvider(app)
configure_proxy_headers(app)

logger = logging.getLogger(__name__)
logger.info("HireSense backend starting; configuration source=%s", loaded_env_file)

# Configure JWT
def _get_jwt_secret():
    """Load and validate JWT secret to prevent insecure defaults in deployment."""
    secret = os.environ.get('JWT_SECRET_KEY', '').strip()
    app_env = os.environ.get('APP_ENV', 'production').strip().lower()
    allow_insecure_dev_secret = (
        app_env in DEVELOPMENT_ENVIRONMENTS
        and os.environ.get('ALLOW_INSECURE_DEV_SECRET', '').lower() == 'true'
    )

    if not secret:
        if allow_insecure_dev_secret:
            logger.warning("[SECURITY] Using insecure dev JWT secret due to ALLOW_INSECURE_DEV_SECRET=true")
            return 'dev-secret-key-change-in-production'
        raise RuntimeError("JWT_SECRET_KEY must be set. Refusing to start with an insecure default.")

    try:
        return validate_jwt_secret(secret)
    except ValueError as exc:
        raise RuntimeError(f"JWT_SECRET_KEY {exc}.") from exc


def _bounded_setting(name, default, smallest, largest):
    message = f"{name} must be an integer between {smallest} and {largest}."
    try:
        value = int(os.environ.get(name, default))
    except ValueError as exc:
        raise RuntimeError(message) from exc
    if not smallest <= value <= largest:
        raise RuntimeError(message)
    return value


def _get_jwt_access_token_expires():
    """How long a staff session lasts without activity; the browser renews it before that."""
    return timedelta(minutes=_bounded_setting('JWT_ACCESS_TOKEN_MINUTES', 60, 5, 480))


def _get_staff_session_max_age():
    """How long after signing in a session can still be renewed."""
    return timedelta(hours=_bounded_setting('STAFF_SESSION_MAX_HOURS', 12, 1, 168))


app.config['JWT_SECRET_KEY'] = _get_jwt_secret()
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = _get_jwt_access_token_expires()
app.config['STAFF_SESSION_MAX_AGE'] = _get_staff_session_max_age()
# Refuse to start with an invalid DOCUMENT_PARSE_* limit rather than fail uploads.
parse_limits()
app.config['JWT_ALGORITHM'] = 'HS256'
# The frontend uses Authorization: Bearer. Keeping a second cookie-based JWT
# path would require CSRF tokens on every mutation and creates inconsistent auth.
app.config['JWT_TOKEN_LOCATION'] = ['headers']
jwt = JWTManager(app)
app.config.setdefault('JWT_SKIP_USER_VERSION_CHECK', False)


def _is_staff_token_revoked(jwt_payload):
    """Whether the session was signed out, or its account changed or disappeared.

    Raises when the database cannot say: the request is refused with a 503, so
    a short outage does not sign everyone out the way a 401 would.
    """
    try:
        user = get_session_user(jwt_payload.get('sub'), session_id(jwt_payload))
    except DatabaseError as exc:
        logger.exception("Unable to validate the current JWT user state")
        raise ServiceUnavailable() from exc
    if not user or user.get('role') != jwt_payload.get('role'):
        return True
    issued_version = jwt_payload.get('user_auth_version')
    return not issued_version or issued_version != user_auth_version(user)


@jwt.token_in_blocklist_loader
def staff_token_revocation_callback(_jwt_header, jwt_payload):
    if app.config.get('JWT_SKIP_USER_VERSION_CHECK'):
        return False
    return _is_staff_token_revoked(jwt_payload)


def _not_signed_in(code, message):
    """Every token problem answers 401 in one shape; `code` tells the browser what to say."""
    return jsonify({'status': 'error', 'code': code, 'message': message}), 401


@jwt.revoked_token_loader
def revoked_token_callback(_jwt_header, _jwt_payload):
    return _not_signed_in(
        'session_ended', 'Your session ended or your account changed. Please sign in again.'
    )


@jwt.expired_token_loader
def expired_token_callback(_jwt_header, _jwt_payload):
    logger.warning("[WARNING] JWT token expired")
    return _not_signed_in('token_expired', 'Your session expired. Please sign in again.')


@jwt.invalid_token_loader
def invalid_token_callback(_error):
    logger.warning("Invalid JWT token rejected")
    return _not_signed_in('token_invalid', 'Invalid token. Please sign in again.')


@jwt.unauthorized_loader
def unauthorized_callback(_error):
    logger.warning("Request rejected because authentication is missing")
    return _not_signed_in('token_missing', 'Authorization token is missing. Please sign in.')


# HTTP and Socket.IO share the same validated, fail-closed browser allowlist.
cors_origins = configured_cors_origins()
CORS(app, resources={
    r"/api/*": {
        "origins": cors_origins,
        "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
        "allow_headers": ["Content-Type", "Authorization", "X-Assessment-Token"],
        "supports_credentials": False
    }
})

# Initialize Socket.IO for live proctoring
from websocket_server import SocketRequestLimit, get_socketio_app, init_websocket_server
sio = get_socketio_app()
init_websocket_server(app)  # give websocket server access to app context for JWT decode
# Wrap Flask app with Socket.IO
app_with_socketio = SocketRequestLimit(socketio.WSGIApp(sio, app))
logger.info("[PROCTORING] Socket.IO initialized for live video streaming")
report_settings_problems()  # a wrong TURN setting turns the relay off; say so now

# Close assessments abandoned mid-way (runs only inside the gunicorn worker).
from assessment_sweeper import start_sweeper
start_sweeper(sio)

# Run queued slow work: document reading and AI calls (only inside the gunicorn
# worker; scripts drain the queue with background_tasks.run_pending_tasks()).
from background_tasks import start_runner, task_concurrency
task_concurrency()  # fail fast on a bad BACKGROUND_TASK_CONCURRENCY
from privacy_settings import retention_settings
retention_settings()  # and on a bad RETENTION_EVIDENCE_DAYS or RETENTION_RESUME_DAYS
start_runner(sio)

# Initialize request logging middleware
app = init_request_logging(app)

# Add security headers
app = add_security_headers(app)

# Register authentication blueprint
app.register_blueprint(auth_bp, url_prefix='/api/auth')
# Forgotten and changed staff passwords (#69)
from password_routes import password_bp
app.register_blueprint(password_bp, url_prefix='/api/auth')

# Register interviewer routes blueprint
app.register_blueprint(interviewer_bp, url_prefix='/api/interviewer')

# Register interviewee routes blueprint
app.register_blueprint(interviewee_bp, url_prefix='/api/interviewee')

# Register admin routes blueprint
app.register_blueprint(admin_bp, url_prefix='/api/admin')

# Register proctor routes blueprint
app.register_blueprint(proctor_bp, url_prefix='/api/proctor')

# Register job postings & sectors routes blueprint
app.register_blueprint(jobs_bp, url_prefix='/api/jobs')

# Register resume upload blueprint
app.register_blueprint(resume_bp, url_prefix='/api')

# Register background task status blueprints
from task_routes import admin_tasks_bp, tasks_bp
app.register_blueprint(tasks_bp, url_prefix='/api/tasks')
app.register_blueprint(admin_tasks_bp, url_prefix='/api/admin')

# The on-host monitor's facts and browser error reports
from ops_routes import ops_bp
app.register_blueprint(ops_bp, url_prefix='/api')

# The privacy notice's version and retention periods (public)
from privacy_routes import privacy_bp
app.register_blueprint(privacy_bp, url_prefix='/api')

# The sitemap of the public pages and open roles
from sitemap_routes import sitemap_bp
app.register_blueprint(sitemap_bp, url_prefix='/api')

# Delivery reports from the email provider
from webhook_routes import webhook_bp
app.register_blueprint(webhook_bp, url_prefix='/api/webhooks')

# Initialize rate limiting after blueprint registration
from rate_limiter import init_rate_limiting
init_rate_limiting(app)

# Ensure the shared upload root exists. Production deployments should point
# UPLOAD_FOLDER at a persistent mounted volume or durable storage adapter.
UPLOAD_FOLDER = str(get_upload_root(create=True))
logger.info("[UPLOAD] Private upload storage initialized")

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# Bound every HTTP request body; individual upload routes apply stricter file rules.
# Leave bounded multipart overhead above the route-level 10 MB resume limit.
MAX_REQUEST_BODY_MB = 11
app.config['MAX_CONTENT_LENGTH'] = MAX_REQUEST_BODY_MB * 1024 * 1024


@app.before_request
def reject_oversized_request():
    """Reject known oversized bodies before route-level error handlers can swallow 413."""
    if (
        request.content_length is not None
        and request.content_length > app.config['MAX_CONTENT_LENGTH']
    ):
        raise RequestEntityTooLarge()


@app.errorhandler(413)
def request_entity_too_large(_error):
    return jsonify({
        "status": "error",
        "message": f"Request body exceeds the {MAX_REQUEST_BODY_MB} MB limit"
    }), 413


@app.errorhandler(HTTPException)
def handle_http_error(error):
    """Keep framework-level failures on the same JSON contract as API routes."""
    return jsonify({
        'status': 'error',
        'message': error.name,
    }), error.code


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    """Return a safe response while retaining the full exception in server logs.

    The request id lets someone who reports the failure point at its log lines
    and its error-tracking event.
    """
    logger.exception("Unhandled request error", exc_info=error)
    return jsonify({
        'status': 'error',
        'message': 'Internal server error',
        'request_id': g.get('request_id'),
    }), 500






@app.route('/', methods=['GET'])
def root():
    """Root endpoint - API information"""
    return jsonify({
        "status": "success",
        "service": "HireSense API",
        "version": "1.0.0",
        "health": "/api/health"
    }), 200


@app.route('/api/health', methods=['GET'])
def health_check():
    """Liveness check; also tells the frontend whether to offer demo sign-in."""
    return jsonify({"status": "ok", "demo_mode": demo_mode_enabled()})


@app.route('/api/health/ready', methods=['GET'])
def readiness_check():
    """Readiness: PostgreSQL is reachable and has the migrations this release needs.

    A failed check makes the deploy script roll the release back.
    """
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        schema, schema_ready = schema_readiness(cursor)
    except Exception:
        logger.warning("Readiness check failed: database unavailable", exc_info=True)
        return jsonify({
            'status': 'not_ready',
            'database': 'unavailable',
            'schema': 'unknown',
            'code_runner': code_runner_status(),
            'video_relay': relay_status(),
        }), 503
    finally:
        if conn:
            return_connection(conn)
    return jsonify({
        'status': 'ready' if schema_ready else 'not_ready',
        'database': 'ok',
        'schema': schema,
        'code_runner': code_runner_status(),
        'video_relay': relay_status(),
    }), 200 if schema_ready else 503
