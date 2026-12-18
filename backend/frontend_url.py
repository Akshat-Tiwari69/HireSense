"""The web app's public address, for links sent by email."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

_DEVELOPMENT_ENVIRONMENTS = {'dev', 'development', 'local', 'test'}


def frontend_base_url() -> str:
    """FRONTEND_URL without its trailing slash.

    Links that carry a secret (assessment links, password reset links) always
    point at the configured site, never at the Origin or Referer a request
    claims. Outside development a missing or malformed FRONTEND_URL raises.
    """
    frontend_url = os.environ.get('FRONTEND_URL', '').strip().rstrip('/')
    if frontend_url:
        parsed = urlsplit(frontend_url)
        if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
            raise RuntimeError('FRONTEND_URL must be a valid HTTP or HTTPS URL')
        return frontend_url
    app_env = os.environ.get('APP_ENV', 'production').strip().lower()
    if app_env in _DEVELOPMENT_ENVIRONMENTS:
        return 'http://localhost:5173'
    raise RuntimeError('FRONTEND_URL must be configured outside development')
