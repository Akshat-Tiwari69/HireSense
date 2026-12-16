#!/usr/bin/env python3
"""Check the public HireSense site from outside the server.

    python3 deploy/check_public_site.py https://hiresense.tiwaribabu.in

Passes when the API is ready (database reachable, schema current, code runner
working or deliberately off) and the web app loads: the page, its script, and
a page reached by a client-side route. Each check gets three tries, 40 seconds
apart, because the code runner's status is cached for 30 seconds and a deploy
restarts the backend. Exits 1 with the reasons otherwise. Needs only Python's
standard library.
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

USER_AGENT = "hiresense-site-check/1"
_SCRIPT_TAG = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
_SOURCE = re.compile(r'\bsrc="(?P<src>/assets/[^"]+\.js)"', re.IGNORECASE)


def module_script(page):
    """The built app's entry script, e.g. /assets/index-1a2b3c.js, or None."""
    for tag in _SCRIPT_TAG.findall(page):
        source = _SOURCE.search(tag)
        if source and 'type="module"' in tag:
            return source.group("src")
    return None


def fetch(url, timeout=20.0):
    """Return (status, content type, body bytes); status None when unreachable."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read(2_000_000)
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Content-Type", ""), error.read(65_536)
    except (OSError, ValueError) as error:
        return None, "", str(getattr(error, "reason", error)).encode()


def check_api(site, get=fetch):
    status, _type, body = get(urljoin(site, "/api/health/ready"))
    if status is None:
        return f"the API did not answer ({body.decode(errors='replace')})"
    try:
        ready = json.loads(body)
    except ValueError:
        return f"the readiness check answered HTTP {status} without JSON"
    runner = ready.get("code_runner")
    if status == 200 and ready.get("status") == "ready" and runner in ("enabled", "disabled"):
        return None
    return (
        f"the API is not ready (HTTP {status}: status={ready.get('status')} "
        f"database={ready.get('database')} schema={ready.get('schema')} code_runner={runner})"
    )


def check_app(site, get=fetch):
    status, content_type, body = get(site)
    if status != 200 or "text/html" not in content_type:
        return f"the home page answered HTTP {status} ({content_type or 'no content type'})"
    page = body.decode("utf-8", errors="replace")
    if 'id="root"' not in page:
        return "the home page is not the HireSense app (no root element)"
    script = module_script(page)
    if not script:
        return "the home page names no application script"
    status, content_type, body = get(urljoin(site, script))
    if status != 200 or "javascript" not in content_type or not body:
        return f"the application script {script} answered HTTP {status} ({content_type})"
    status, content_type, body = get(urljoin(site, "/jobs"))
    if status != 200 or b'id="root"' not in body:
        return f"the /jobs page answered HTTP {status}; client-side routes are not served"
    return None


def run(site, *, get=fetch, attempts=3, wait=40.0, sleep=time.sleep, log=print):
    problems = []
    for name, check in (("API", check_api), ("Web app", check_app)):
        problem = None
        for attempt in range(attempts):
            if attempt:
                sleep(wait)
            problem = check(site, get)
            if problem is None:
                log(f"{name}: OK")
                break
        if problem:
            problems.append(f"{name}: {problem}")
    for problem in problems:
        log(f"::error::{problem}")
    return 1 if problems else 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or urlsplit(args[0]).scheme not in ("http", "https"):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 64
    site = args[0].rstrip("/") + "/"
    return run(site)


if __name__ == "__main__":
    sys.exit(main())
