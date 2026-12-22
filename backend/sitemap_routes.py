"""The sitemap search engines read (named in the web app's robots.txt)."""

from __future__ import annotations

import logging
from xml.sax.saxutils import escape

from flask import Blueprint, Response, jsonify

from db_config import db_connection
from demo_mode import demo_mode_enabled
from frontend_url import frontend_base_url

logger = logging.getLogger(__name__)

sitemap_bp = Blueprint("sitemap", __name__)

PUBLIC_PAGES = ("/", "/jobs", "/privacy", "/terms")
# The sitemap protocol's limit for one file.
MAX_URLS = 50_000


def _open_roles():
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, updated_at FROM job_descriptions "
            "WHERE status = 'active' AND (closes_at IS NULL OR closes_at > CURRENT_TIMESTAMP) "
            "ORDER BY id DESC LIMIT %s",
            (MAX_URLS - len(PUBLIC_PAGES),),
        )
        return cursor.fetchall()


@sitemap_bp.route("/sitemap.xml", methods=["GET"])
def sitemap():
    """The public pages and every open role, without a demo's made-up roles."""
    try:
        site = frontend_base_url()
        roles = [] if demo_mode_enabled() else _open_roles()
    except Exception:
        logger.exception("[SITEMAP] Could not build the sitemap")
        return jsonify({"status": "error", "message": "Internal server error"}), 500

    entries = [f"<url><loc>{escape(site + path)}</loc></url>" for path in PUBLIC_PAGES]
    entries += [
        f"<url><loc>{escape(site)}/apply/{job_id}</loc>"
        f"<lastmod>{updated_at.date().isoformat()}</lastmod></url>"
        for job_id, updated_at in roles
    ]
    response = Response(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{''.join(entries)}</urlset>\n",
        mimetype="application/xml",
    )
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response
