"""deploy/check_public_site.py, the check of the live site from outside and after a deploy."""

import importlib.util
import json
import shutil
import ssl
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "check_public_site", REPOSITORY_ROOT / "deploy" / "check_public_site.py"
)
site_check = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = site_check
_spec.loader.exec_module(site_check)

Answer = site_check.Answer
SITE = "https://hiresense.example/"
PAGE = (
    b'<!doctype html><html><head><script type="module" crossorigin '
    b'src="/assets/index-AbC123.js"></script></head><body><div id="root"></div></body></html>'
)
READY = {"status": "ready", "database": "ok", "schema": "current", "code_runner": "enabled"}
HANDSHAKE = b'0{"sid":"abc","upgrades":["websocket"],"pingTimeout":20000,"pingInterval":25000}'
SECURITY_HEADERS = {
    "content-security-policy": "default-src 'self'",
    "x-frame-options": "DENY",
}


def _answer(status, content_type, body, **headers):
    if content_type:
        headers["content-type"] = content_type
    return Answer(status, {name.replace("_", "-"): value for name, value in headers.items()}, body)


def _site(**overrides):
    responses = {
        "https://hiresense.example/api/health/ready": _answer(200, "application/json", json.dumps(READY).encode()),
        "https://hiresense.example/": Answer(
            200, {"content-type": "text/html; charset=utf-8", **SECURITY_HEADERS}, PAGE,
        ),
        "https://hiresense.example/assets/index-AbC123.js": _answer(200, "text/javascript", b"console.log(1)"),
        "https://hiresense.example/jobs": _answer(200, "text/html; charset=utf-8", PAGE),
        "https://hiresense.example/socket.io/?EIO=4&transport=polling": _answer(
            200, "text/plain; charset=UTF-8", HANDSHAKE,
        ),
    }
    responses.update(overrides)
    calls = []

    def get(url):
        calls.append(url)
        return responses.get(url, _answer(404, "text/plain", b"not found"))

    return get, calls


def _run(get, **options):
    log, sleeps = [], []
    code = site_check.run(SITE, get=get, sleep=sleeps.append, log=log.append, **options)
    return code, log, sleeps


def test_a_healthy_site_passes_without_retries():
    get, calls = _site()
    code, log, sleeps = _run(get)
    assert code == 0
    assert log == ["API: OK", "Web app: OK", "Socket.IO: OK"]
    assert sleeps == []
    assert "https://hiresense.example/socket.io/?EIO=4&transport=polling" in calls


def test_a_runner_that_is_switched_off_is_not_a_failure():
    body = json.dumps({**READY, "code_runner": "disabled"}).encode()
    get, _ = _site(**{"https://hiresense.example/api/health/ready": _answer(200, "application/json", body)})
    assert _run(get)[0] == 0


def test_after_a_deploy_any_runner_state_passes():
    # A deploy does not touch the code runner, and the monitor alerts about it.
    body = json.dumps({**READY, "code_runner": "unavailable"}).encode()
    get, _ = _site(**{"https://hiresense.example/api/health/ready": _answer(200, "application/json", body)})
    assert _run(get)[0] == 1
    assert _run(get, any_runner=True)[0] == 0


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        (
            {"https://hiresense.example/api/health/ready": _answer(
                503, "application/json",
                json.dumps({"status": "not_ready", "database": "ok", "schema": "behind",
                            "code_runner": "enabled"}).encode(),
            )},
            "API: the API is not ready (HTTP 503: status=not_ready database=ok schema=behind code_runner=enabled)",
        ),
        (
            {"https://hiresense.example/api/health/ready": _answer(
                200, "application/json", json.dumps({**READY, "code_runner": "unavailable"}).encode(),
            )},
            "code_runner=unavailable",
        ),
        (
            {"https://hiresense.example/api/health/ready": _answer(502, "text/html", b"<html>Bad Gateway</html>")},
            "the readiness check answered HTTP 502 without JSON",
        ),
        (
            {"https://hiresense.example/api/health/ready": Answer(None, {}, b"Name or service not known")},
            "API: the API did not answer (Name or service not known)",
        ),
        (
            {"https://hiresense.example/": _answer(502, "text/html", b"Bad Gateway")},
            "Web app: the home page answered HTTP 502 (text/html)",
        ),
        (
            {"https://hiresense.example/": _answer(200, "text/html", b"<html>Welcome to nginx!</html>")},
            "no root element",
        ),
        (
            {"https://hiresense.example/assets/index-AbC123.js": _answer(404, "text/html", b"")},
            "the application script /assets/index-AbC123.js answered HTTP 404",
        ),
        (
            {"https://hiresense.example/jobs": _answer(404, "text/plain", b"")},
            "client-side routes are not served",
        ),
        (
            {"https://hiresense.example/socket.io/?EIO=4&transport=polling": _answer(
                200, "text/html", PAGE,
            )},
            "Socket.IO: the Socket.IO handshake answered HTTP 200",
        ),
        (
            {"https://hiresense.example/socket.io/?EIO=4&transport=polling": _answer(
                502, "text/plain", b"",
            )},
            "Socket.IO: the Socket.IO handshake answered HTTP 502",
        ),
    ],
)
def test_failures_name_what_is_broken_after_three_tries(overrides, reason):
    get, calls = _site(**overrides)
    code, log, sleeps = _run(get)
    assert code == 1
    assert any(reason in line and line.startswith("::error::") for line in log), log
    assert sleeps == [40.0, 40.0]


def test_a_check_that_recovers_on_retry_passes():
    answers = iter([
        _answer(502, "text/html", b""),
        _answer(200, "application/json", json.dumps(READY).encode()),
    ])
    healthy, _ = _site()

    def get(url):
        if url.endswith("/api/health/ready"):
            return next(answers)
        return healthy(url)

    code, log, sleeps = _run(get)
    assert code == 0 and sleeps == [40.0]


def test_the_site_must_be_a_web_address(capsys):
    assert site_check.main(["hiresense.example"]) == 64
    assert "usage: check_public_site.py" in capsys.readouterr().err


# --------------------------------------------------------------------------
# The headers the Caddy site file sets
# --------------------------------------------------------------------------


def test_the_expected_headers_come_from_the_caddy_site_file():
    expected = site_check.expected_headers(
        (REPOSITORY_ROOT / "deploy" / "Caddyfile.hiresense").read_text()
    )

    assert expected["Server"] is None
    assert expected["X-Frame-Options"] == "DENY"
    assert expected["X-Content-Type-Options"] == "nosniff"
    assert expected["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"
    csp = expected["Content-Security-Policy"]
    assert csp.startswith("default-src 'self';") and "frame-ancestors 'none'" in csp
    # The face detector's WebAssembly needs 'wasm-unsafe-eval'; eval() stays blocked.
    assert "script-src 'self' 'wasm-unsafe-eval';" in csp
    assert "'unsafe-eval'" not in csp.replace("'wasm-unsafe-eval'", "")


@pytest.mark.parametrize(
    ("caddyfile", "reason"),
    [
        ("site {\n\theader {\n\t\t+Link \"x\"\n\t}\n}\n", "cannot read the header line"),
        ("site {\n\theader {\n\t\tX-Host {host}\n\t}\n}\n", "cannot read the header line"),
        ("site {\n\theader {\n\t\tX-Empty\n\t}\n}\n", "cannot read the header line"),
        ("site {\n\theader {\n\t\tX-A \"1\"\n", "not closed"),
        ("site {\n\trespond hi\n}\n", "no header block"),
        ("site {\n\theader {\n\t}\n\theader {\n\t}\n}\n", "a second header block"),
    ],
)
def test_a_header_block_it_cannot_read_is_an_error(caddyfile, reason):
    with pytest.raises(ValueError, match=reason):
        site_check.expected_headers(caddyfile)


def test_headers_must_match_the_site_file():
    get, _ = _site()
    expected = {**{"Content-Security-Policy": "default-src 'self'", "X-Frame-Options": "DENY"}, "Server": None}
    assert _run(get, headers=expected) == (0, ["API: OK", "Web app: OK", "Socket.IO: OK", "Headers: OK"], [])

    stale = {
        "Content-Security-Policy": "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'",
        "Referrer-Policy": "no-referrer",
    }
    code, log, _ = _run(get, headers=stale)
    assert code == 1
    problem = next(line for line in log if line.startswith("::error::Headers:"))
    assert "Content-Security-Policy is \"default-src 'self'\" instead of" in problem
    assert "Referrer-Policy is missing" in problem

    leaky, _ = _site(**{SITE: Answer(200, {"content-type": "text/html", "server": "Caddy"}, PAGE)})
    code, log, _ = _run(leaky, headers={"Server": None})
    assert code == 1
    assert any("Server is sent ('Caddy'), but the site file removes it" in line for line in log)


def test_cloudflares_own_server_header_is_accepted_behind_its_proxy():
    """Cloudflare sends "Server: cloudflare" on every proxied answer and nothing
    removes it; the deploy's direct check still covers Caddy's own header."""
    proxied = {"content-type": "text/html", **SECURITY_HEADERS, "server": "cloudflare", "cf-ray": "8f1e2d3c4b5a6978-BOM"}
    get, _ = _site(**{SITE: Answer(200, proxied, PAGE)})
    expected = {"Server": None, "X-Frame-Options": "DENY"}
    assert _run(get, headers=expected) == (0, ["API: OK", "Web app: OK", "Socket.IO: OK", "Headers: OK"], [])

    # Only Cloudflare's own value on a proxied answer: anything else still fails.
    for headers, sent in (
        ({"server": "cloudflare"}, "cloudflare"),
        ({"server": "Caddy", "cf-ray": "8f1e2d3c4b5a6978-BOM"}, "Caddy"),
    ):
        get, _ = _site(**{SITE: Answer(200, {"content-type": "text/html", **headers}, PAGE)})
        code, log, _ = _run(get, headers={"Server": None})
        assert code == 1
        assert any(f"Server is sent ('{sent}'), but the site file removes it" in line for line in log)

    # The other headers are still compared through Cloudflare.
    get, _ = _site(**{SITE: Answer(200, proxied, PAGE)})
    code, log, _ = _run(get, headers={"Server": None, "Referrer-Policy": "no-referrer"})
    assert code == 1
    assert any("Referrer-Policy is missing" in line for line in log)


def test_after_deploy_uses_short_retries_the_pinned_address_and_the_headers(monkeypatch, tmp_path):
    caddyfile = tmp_path / "Caddyfile"
    caddyfile.write_text("site {\n\theader {\n\t\t-Server\n\t}\n}\n")
    seen = {}

    def fake_run(site, **options):
        seen.update(options, site=site)
        return 0

    fetched = []
    monkeypatch.setattr(site_check, "run", fake_run)
    monkeypatch.setattr(site_check, "fetch", lambda url, **kw: fetched.append((url, kw)))

    assert site_check.main([
        "--after-deploy", "--connect-to", "127.0.0.1",
        "--expect-headers-from", str(caddyfile), "https://hiresense.example",
    ]) == 0
    assert seen["site"] == "https://hiresense.example/"
    assert (seen["attempts"], seen["wait"], seen["any_runner"]) == (8, 5.0, True)
    assert seen["headers"] == {"Server": None}
    seen["get"]("https://hiresense.example/jobs")
    assert fetched == [("https://hiresense.example/jobs", {"connect_to": "127.0.0.1"})]


def test_an_unreadable_header_file_stops_the_check(tmp_path, capsys):
    assert site_check.main(["--expect-headers-from", str(tmp_path / "missing"), SITE]) == 2
    assert "Cannot read the expected headers" in capsys.readouterr().err


# --------------------------------------------------------------------------
# --connect-to: the site's certificate and name, the local address
# --------------------------------------------------------------------------


def _openssl(*args, cwd):
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


# A separate process: the backend's eventlet hub, once imported by other tests,
# stops a server thread's shutdown in this process from ever returning.
_TLS_SERVER = """
import http.server, ssl, sys

certificate, key, log = sys.argv[1:4]


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        with open(log, "a") as handle:
            handle.write(f"{self.headers['Host']} {self.path}\\n")
        body = b"hello"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(certificate, key)
server.socket = context.wrap_socket(server.socket, server_side=True)
print(server.server_address[1], flush=True)
server.serve_forever()
"""


@pytest.fixture
def tls_site(tmp_path, monkeypatch):
    """An HTTPS server on 127.0.0.1 with a certificate for hiresense.example."""
    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    ec = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes")
    _openssl("req", "-x509", *ec, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
             "-subj", "/CN=Test CA", "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=tmp_path)
    _openssl("req", *ec, "-keyout", "site.key", "-out", "site.csr", "-subj", "/CN=hiresense.example",
             cwd=tmp_path)
    (tmp_path / "site.ext").write_text(
        "subjectAltName=DNS:hiresense.example\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
    )
    _openssl("x509", "-req", "-in", "site.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
             "-CAcreateserial", "-out", "site.pem", "-days", "2", "-extfile", "site.ext", cwd=tmp_path)

    log = tmp_path / "requests.log"
    log.touch()
    server = subprocess.Popen(
        [sys.executable, "-I", "-c", _TLS_SERVER, str(tmp_path / "site.pem"), str(tmp_path / "site.key"), str(log)],
        stdout=subprocess.PIPE, text=True,
    )
    default_context = ssl.create_default_context
    monkeypatch.setattr(
        ssl, "create_default_context", lambda: default_context(cafile=str(tmp_path / "ca.pem")),
    )
    try:
        port = int(server.stdout.readline())
        yield port, lambda: [tuple(line.split(" ", 1)) for line in log.read_text().splitlines()]
    finally:
        server.kill()
        server.wait(timeout=10)
        server.stdout.close()


def test_connect_to_reaches_the_local_server_under_the_sites_name(tls_site):
    port, requests = tls_site
    answer = site_check.fetch(f"https://hiresense.example:{port}/socket.io/?EIO=4", connect_to="127.0.0.1")
    assert (answer.status, answer.content_type, answer.body) == (200, "text/plain", b"hello")
    assert requests() == [(f"hiresense.example:{port}", "/socket.io/?EIO=4")]


def test_connect_to_still_checks_the_certificate_against_the_sites_name(tls_site):
    port, requests = tls_site
    answer = site_check.fetch(f"https://other.example:{port}/", connect_to="127.0.0.1")
    assert answer.status is None
    assert b"certificate" in answer.body.lower() or b"hostname" in answer.body.lower()
    assert requests() == []
