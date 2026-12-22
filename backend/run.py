"""Development entry point for the Flask + Socket.IO application."""

import os

from werkzeug.serving import WSGIRequestHandler, run_simple

# Resume analysis, bulk uploads and question sets are background tasks. In
# production they run in the gunicorn worker; run them here too unless the
# environment turns them off.
os.environ.setdefault("BACKGROUND_TASKS_ENABLED", "true")

from app import app_with_socketio  # noqa: E402


class QuietRequestHandler(WSGIRequestHandler):
    """Writes no access line of its own.

    It would hold the raw request target, and so the assessment capability tokens in
    legacy URLs. The Flask request logger already records a redacted, structured line.
    """

    def log_request(self, code="-", size="-"):
        pass


def main() -> None:
    run_simple(
        "0.0.0.0", 5000, app_with_socketio, threaded=True, request_handler=QuietRequestHandler
    )


if __name__ == "__main__":
    main()
