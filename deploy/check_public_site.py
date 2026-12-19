#!/usr/bin/env python3
"""Check the public HireSense site.

    python3 deploy/check_public_site.py [--expect-headers-from deploy/Caddyfile.hiresense] https://hiresense.tiwaribabu.in

Passes when the API is ready (database reachable, schema current, code runner
working or deliberately off), the web app loads (the page, its hashed script
and a page reached by a client-side route) and Socket.IO answers a handshake.
With --expect-headers-from, the home page must also carry the headers that
Caddy site file sets, such as the Content-Security-Policy. Behind the Cloudflare
proxy, Cloudflare's own "Server: cloudflare" is accepted (an answer with a
CF-Ray header), since no setting removes it.

Each check gets three tries, 40 seconds apart, because the code runner's status
is cached for 30 seconds and a deploy restarts the backend. Exits 1 with the
reasons otherwise. Needs only Python's standard library.

deploy-hiresense runs it on the server after every deploy with --after-deploy
(eight tries, 5 seconds apart, and any code runner state, since a deploy does
not touch the runner and the monitor alerts about it) and --connect-to
127.0.0.1, which reaches the local Caddy under the site's name: the request
needs no DNS but passes through the site's certificate and Caddy's routes.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import socket
import ssl
import sys
import time
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

USER_AGENT = "hiresense-site-check/2"
USAGE = (
    "usage: check_public_site.py [--after-deploy] [--connect-to ADDRESS] "
    "[--expect-headers-from CADDYFILE] https://SITE"
)
SOCKET_HANDSHAKE = "/socket.io/?EIO=4&transport=polling"
_SCRIPT_TAG = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
_SOURCE = re.compile(r'\bsrc="(?P<src>/assets/[^"]+\.js)"', re.IGNORECASE)
_HEADER_BLOCK = re.compile(r"^\s*header\s*\{\s*$")
_HEADER_NAME = re.compile(r"[A-Za-z0-9-]+")


class Answer(NamedTuple):
    """One HTTP answer; status is None when the site could not be reached."""

    status: int | None
    headers: dict  # lower-case names
    body: bytes

    @property
    def content_type(self):
        return self.headers.get("content-type", "")


def _text(body, limit=200):
    return body.decode("utf-8", errors="replace").strip()[:limit]


def module_script(page):
    """The built app's entry script, e.g. /assets/index-1a2b3c.js, or None."""
    for tag in _SCRIPT_TAG.findall(page):
        source = _SOURCE.search(tag)
        if source and 'type="module"' in tag:
            return source.group("src")
    return None


def expected_headers(caddyfile):
    """{name: value, or None for a removed header} from the site's `header { }` block.

    Reads lines of the form `Name "value"`, `Name value` and `-Name`. Anything
    else raises ValueError, so a reshaped block is noticed instead of going
    unchecked.
    """
    expected, inside, found = {}, False, False
    for number, raw in enumerate(caddyfile.splitlines(), start=1):
        line = raw.strip()
        if not inside:
            if _HEADER_BLOCK.match(raw):
                if found:
                    raise ValueError(f"line {number}: a second header block")
                inside = found = True
            continue
        if not line or line.startswith("#"):
            continue
        if line == "}":
            inside = False
            continue
        if line.startswith("-"):
            name, value = line[1:].strip(), None
        else:
            pieces = re.split(r"\s+", line, maxsplit=1)
            name = pieces[0]
            value = pieces[1].strip() if len(pieces) > 1 else ""
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            if not value or '"' in value or "{" in value:
                raise ValueError(f"line {number}: cannot read the header line {line!r}")
        if not _HEADER_NAME.fullmatch(name):
            raise ValueError(f"line {number}: cannot read the header line {line!r}")
        expected[name] = value
    if inside:
        raise ValueError("the header block is not closed")
    if not found:
        raise ValueError("it has no header block")
    return expected


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a fixed address, checking the certificate against the URL's host."""

    def __init__(self, host, port, *, address, timeout):
        self._address = address
        self._tls = ssl.create_default_context()
        super().__init__(host, port, timeout=timeout, context=self._tls)

    def connect(self):
        raw = socket.create_connection((self._address, self.port), self.timeout)
        try:
            self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def fetch(url, *, timeout=20.0, connect_to=None):
    """GET url and return an Answer. connect_to replaces the address DNS would give."""
    parts = urlsplit(url)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        if parts.scheme == "https" and connect_to:
            connection = _PinnedHTTPSConnection(
                parts.hostname, parts.port, address=connect_to, timeout=timeout,
            )
        elif parts.scheme == "https":
            connection = http.client.HTTPSConnection(
                parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context(),
            )
        else:
            connection = http.client.HTTPConnection(
                connect_to or parts.hostname, parts.port, timeout=timeout,
            )
        try:
            connection.request("GET", target, headers={"Host": parts.netloc, "User-Agent": USER_AGENT})
            response = connection.getresponse()
            headers = {}
            for name, value in response.getheaders():
                key = name.lower()
                headers[key] = f"{headers[key]}, {value}" if key in headers else value
            return Answer(response.status, headers, response.read(2_000_000))
        finally:
            connection.close()
    except (OSError, http.client.HTTPException, ValueError) as error:
        return Answer(None, {}, str(getattr(error, "reason", None) or error).encode())


def check_api(site, get=fetch, *, any_runner=False):
    answer = get(urljoin(site, "/api/health/ready"))
    if answer.status is None:
        return f"the API did not answer ({_text(answer.body)})"
    try:
        ready = json.loads(answer.body)
    except ValueError:
        ready = None
    if not isinstance(ready, dict):
        return f"the readiness check answered HTTP {answer.status} without JSON"
    runner = ready.get("code_runner")
    runner_ok = any_runner or runner in ("enabled", "disabled")
    if answer.status == 200 and ready.get("status") == "ready" and runner_ok:
        return None
    return (
        f"the API is not ready (HTTP {answer.status}: status={ready.get('status')} "
        f"database={ready.get('database')} schema={ready.get('schema')} code_runner={runner})"
    )


def check_app(site, get=fetch):
    answer = get(site)
    if answer.status != 200 or "text/html" not in answer.content_type:
        return f"the home page answered HTTP {answer.status} ({answer.content_type or 'no content type'})"
    page = answer.body.decode("utf-8", errors="replace")
    if 'id="root"' not in page:
        return "the home page is not the HireSense app (no root element)"
    script = module_script(page)
    if not script:
        return "the home page names no application script"
    answer = get(urljoin(site, script))
    if answer.status != 200 or "javascript" not in answer.content_type or not answer.body:
        return f"the application script {script} answered HTTP {answer.status} ({answer.content_type})"
    answer = get(urljoin(site, "/jobs"))
    if answer.status != 200 or b'id="root"' not in answer.body:
        return f"the /jobs page answered HTTP {answer.status}; client-side routes are not served"
    return None


def check_socket(site, get=fetch):
    """Socket.IO's first polling request opens a session: Engine.IO answers 0{"sid": ...}."""
    answer = get(urljoin(site, SOCKET_HANDSHAKE))
    text = _text(answer.body)
    if answer.status == 200 and text.startswith("0{") and '"sid"' in text:
        return None
    if answer.status is None:
        return f"Socket.IO did not answer ({text})"
    return f"the Socket.IO handshake answered HTTP {answer.status} ({text[:80]!r})"


def _cloudflare_server(name, headers):
    """Cloudflare's own Server header on an answer that came through its proxy.

    Cloudflare sends "Server: cloudflare" on every proxied answer, and no setting
    removes it. Caddy's removal of its own Server header is still checked by the
    deploy's run, which reaches Caddy directly (--connect-to 127.0.0.1).
    """
    return (
        name.lower() == "server"
        and "cf-ray" in headers
        and headers.get("server", "").lower() == "cloudflare"
    )


def check_headers(site, get=fetch, *, expected):
    answer = get(site)
    if answer.status is None:
        return f"the home page did not answer ({_text(answer.body)})"
    problems = []
    for name, value in expected.items():
        actual = answer.headers.get(name.lower())
        if value is None and actual is not None:
            if _cloudflare_server(name, answer.headers):
                continue
            problems.append(f"{name} is sent ({actual!r}), but the site file removes it")
        elif value is not None and actual is None:
            problems.append(f"{name} is missing")
        elif value is not None and actual != value:
            problems.append(f"{name} is {actual!r} instead of {value!r}")
    return "; ".join(problems) or None


def run(site, *, get=fetch, attempts=3, wait=40.0, sleep=time.sleep, log=print,
        any_runner=False, headers=None):
    checks = [
        ("API", lambda: check_api(site, get, any_runner=any_runner)),
        ("Web app", lambda: check_app(site, get)),
        ("Socket.IO", lambda: check_socket(site, get)),
    ]
    if headers:
        checks.append(("Headers", lambda: check_headers(site, get, expected=headers)))
    problems = []
    for name, check in checks:
        problem = None
        for attempt in range(attempts):
            if attempt:
                sleep(wait)
            problem = check()
            if problem is None:
                log(f"{name}: OK")
                break
        if problem:
            problems.append(f"{name}: {problem}")
    for problem in problems:
        log(f"::error::{problem}")
    return 1 if problems else 0


def main(argv=None):
    parser = argparse.ArgumentParser(usage=USAGE, description=__doc__.split("\n\n")[0])
    parser.add_argument("site")
    parser.add_argument("--after-deploy", action="store_true",
                        help="eight tries 5 seconds apart, and any code runner state")
    parser.add_argument("--connect-to", metavar="ADDRESS",
                        help="connect to this address instead of the site's DNS address")
    parser.add_argument("--expect-headers-from", metavar="CADDYFILE",
                        help="also check the headers this Caddy site file sets")
    args = parser.parse_args(argv)
    parts = urlsplit(args.site)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        print(USAGE, file=sys.stderr)
        return 64
    headers = None
    if args.expect_headers_from:
        try:
            with open(args.expect_headers_from, encoding="utf-8") as handle:
                headers = expected_headers(handle.read())
        except (OSError, UnicodeError, ValueError) as error:
            print(f"Cannot read the expected headers from {args.expect_headers_from}: {error}",
                  file=sys.stderr)
            return 2

    def get(url):
        return fetch(url, connect_to=args.connect_to)

    timing = {"attempts": 8, "wait": 5.0} if args.after_deploy else {}
    return run(args.site.rstrip("/") + "/", get=get, any_runner=args.after_deploy,
               headers=headers, **timing)


if __name__ == "__main__":
    sys.exit(main())
