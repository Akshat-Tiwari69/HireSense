"""GET /api/privacy: the facts the public privacy notice shows (#81).

The notice's version, which applicants agree to, and how long screenshots and
resumes are kept on this deployment. Nobody needs to sign in to read it.
"""

from flask import Blueprint, jsonify

from privacy_settings import PRIVACY_NOTICE_VERSION, retention_settings

privacy_bp = Blueprint("privacy", __name__)


@privacy_bp.route("/privacy", methods=["GET"])
def privacy_facts():
    return jsonify({
        "status": "success",
        "data": {
            "notice_version": PRIVACY_NOTICE_VERSION,
            "retention": retention_settings().as_dict(),
        },
    })
