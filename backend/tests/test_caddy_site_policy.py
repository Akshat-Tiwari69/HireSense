"""deploy/caddy_site_policy.py: which Caddy site files a deploy may install.

The integration tests run the real caddy binary (HIRESENSE_TEST_CADDY, or caddy
on PATH) and are skipped without one; CI installs it.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "caddy_site_policy", REPOSITORY_ROOT / "deploy" / "caddy_site_policy.py"
)
policy = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = policy
_spec.loader.exec_module(policy)

SITE_FILE = REPOSITORY_ROOT / "deploy" / "Caddyfile.hiresense"
HOST = "hiresense.tiwaribabu.in"
DIST = "/opt/hiresense/current/frontend/dist"
CADDY = os.environ.get("HIRESENSE_TEST_CADDY") or shutil.which("caddy")
needs_caddy = pytest.mark.skipif(not CADDY, reason="the caddy binary is not installed")


def _route(handle, match=None):
    route = {"handle": handle}
    route["match"] = match if match is not None else [{"host": [HOST]}]
    return route


def _config(*routes, listen=(":443",), **server):
    return {"apps": {"http": {"servers": {"srv0": {"listen": list(listen), "routes": list(routes), **server}}}}}


PROXY = {"handler": "reverse_proxy", "upstreams": [{"dial": "127.0.0.1:5000"}]}
FILES = {"handler": "file_server", "root": DIST}


# --------------------------------------------------------------------------
# Without Caddy: the text and the adapted JSON
# --------------------------------------------------------------------------


def test_the_repositorys_site_file_reads_as_plain_site_blocks():
    assert policy.text_problems(SITE_FILE.read_text()) == []


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("import /etc/caddy/Caddyfile\n", "imports other files"),
        ("site {\n\timport common\n}\n", "imports other files"),
        ('site {\n\theader X "{$SECRET}"\n}\n', "environment variables"),
        ('site {\n\theader X "{env.SECRET}"\n}\n', "{env....} placeholders"),
        ('site {\n\trespond "{file./etc/shadow}"\n}\n', "{file....} placeholders"),
        ("(common) {\n\trespond hi\n}\n", "snippets or named routes"),
        ("&(app) {\n\trespond hi\n}\n", "snippets or named routes"),
        ("# options\n{\n\tadmin :2019\n}\n", "global options"),
    ],
)
def test_what_caddy_resolves_while_reading_is_refused(text, reason):
    assert any(reason in problem for problem in policy.text_problems(text))


def test_routes_for_the_site_with_allowed_handlers_pass():
    config = _config(
        _route([{"handler": "subroute", "routes": [
            {"handle": [{"handler": "headers", "response": {"set": {"X-Frame-Options": ["DENY"]}}}]},
            {"match": [{"path": ["/api/*"]}], "handle": [PROXY]},
            {"handle": [{"handler": "vars", "root": DIST}, {"handler": "rewrite", "uri": "/index.html"}, FILES],
             "match": [{"file": {"root": "{http.vars.root}", "try_files": ["{http.request.uri.path}"]}}]},
        ]}], match=[{"host": [HOST]}]),
        listen=(":443",),
    )
    assert policy.config_problems(config, {HOST}) == []
    assert policy.site_hosts(config) == {HOST}


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        ({"apps": {"http": {"servers": {}}}, "admin": {"listen": ":2019"}}, "only HTTP routes"),
        ({"apps": {"http": {"servers": {}}, "tls": {}}}, "only the http app"),
        ({"apps": {"http": {"servers": {}, "http_port": 81}}}, "not http app settings"),
        (_config(_route([PROXY]), logs={"default_logger_name": "x"}), "server settings ['logs']"),
        (_config(_route([PROXY]), listen=(":8080",)), "listening on :8080"),
        (_config(_route([PROXY], match=[{"path": ["/x"]}])), "must be limited to"),
        (_config(_route([PROXY], match=[])), "must be limited to"),
        (_config(_route([PROXY], match=[{"host": ["evil.example"]}])), "host matchers may name only"),
        (_config(_route([{"handler": "reverse_proxy", "upstreams": [{"dial": "169.254.169.254:80"}]}])),
         "reverse_proxy may reach only"),
        (_config(_route([{**PROXY, "transport": {"protocol": "http"}}])), "settings ['transport']"),
        (_config(_route([{"handler": "file_server", "root": "/var/lib/caddy"}])), "files may come only from"),
        (_config(_route([{"handler": "file_server", "root": DIST + "/../../.."}])), "files may come only from"),
        (_config(_route([{"handler": "file_server", "root": DIST, "browse": {}}])), "settings ['browse']"),
        (_config(_route([{"handler": "vars", "root": "/etc"}])), "files may come only from"),
        (_config(_route([{"handler": "templates"}])), "the templates handler is not allowed"),
        (_config(_route([{"handler": "subroute", "routes": [{"handle": [{"handler": "metrics"}]}]}])),
         "the metrics handler is not allowed"),
        (_config(_route([PROXY], match=[{"host": [HOST], "expression": "true"}])), "the expression matcher"),
        (_config(_route([PROXY], match=[{"host": [HOST], "not": [{"host": ["evil.example"]}]}])),
         "host matchers may name only"),
        (_config(_route([FILES], match=[{"host": [HOST], "file": {"root": "/"}}])), "files may come only from"),
        (_config(_route([{"handler": "static_response", "body": "{env.DATABASE_URL}"}])),
         "{env....} placeholders"),
        (_config({"match": [{"host": [HOST]}], "handle": [PROXY], "errors": {}}), "route settings ['errors']"),
    ],
)
def test_anything_beyond_the_sites_own_routes_is_refused(config, reason):
    problems = policy.config_problems(config, {HOST})
    assert any(reason in problem for problem in problems), problems


def _fake_caddy(adapted, *, validate_code=0, validate_error=""):
    calls = []

    def run(command, **kwargs):
        calls.append((command, {**kwargs, "stdin": kwargs["stdin"].read()}))
        if "adapt" in command:
            return subprocess.CompletedProcess(command, 0, json.dumps(adapted).encode(), b"")
        stderr = json.dumps({"level": "error", "msg": validate_error}).encode()
        return subprocess.CompletedProcess(command, validate_code, b"", stderr if validate_code else b"")

    return run, calls


def test_check_adapts_the_text_on_stdin_and_runs_as_the_given_user(tmp_path):
    installed = tmp_path / "installed.caddy"
    candidate = tmp_path / "candidate.caddy"
    installed.write_text(SITE_FILE.read_text())
    candidate.write_text(SITE_FILE.read_text().replace("DENY", "SAMEORIGIN"))
    run, calls = _fake_caddy(_config(_route([PROXY])))

    assert policy.check(installed, candidate, caddy="/usr/bin/caddy", run_as="nobody", run=run) == []
    commands = [command for command, _ in calls]
    assert commands[0][:5] == ["/usr/sbin/runuser", "-u", "nobody", "--", "/usr/bin/caddy"]
    assert all(command[-4:] == ["--config", "/dev/stdin", "--adapter", "caddyfile"] for command in commands)
    assert [command[5] for command in commands] == ["adapt", "adapt", "validate"]
    # Only the candidate's own text reaches Caddy, never a path it could follow.
    assert calls[1][1]["stdin"] == candidate.read_bytes()
    assert calls[1][1]["env"] == {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8"}


def test_check_reports_caddys_own_refusal(tmp_path):
    (tmp_path / "a.caddy").write_text(SITE_FILE.read_text())
    run, _ = _fake_caddy(_config(_route([PROXY])), validate_code=1, validate_error="loading http app: bad")
    problems = policy.check(tmp_path / "a.caddy", tmp_path / "a.caddy", run=run)
    assert problems == ["caddy validate refused it: loading http app: bad"]


def test_a_site_file_that_names_no_host_cannot_be_the_installed_one(tmp_path):
    (tmp_path / "a.caddy").write_text(":80 {\n\trespond hi\n}\n")
    run, _ = _fake_caddy(_config(_route([PROXY], match=[{"path": ["/"]}])))
    with pytest.raises(policy.CheckFailed, match="serves no named host"):
        policy.check(tmp_path / "a.caddy", tmp_path / "a.caddy", run=run)


def test_main_exit_status_says_allowed_refused_or_failed(tmp_path, monkeypatch, capsys):
    (tmp_path / "ok.caddy").write_text(SITE_FILE.read_text())
    (tmp_path / "bad.caddy").write_text("import /etc/caddy/Caddyfile\n" + SITE_FILE.read_text())
    run, _ = _fake_caddy(_config(_route([PROXY])))
    monkeypatch.setattr(policy.subprocess, "run", run)

    args = ["check", "--installed", str(tmp_path / "ok.caddy")]
    assert policy.main([*args, "--candidate", str(tmp_path / "ok.caddy")]) == 0
    assert policy.main([*args, "--candidate", str(tmp_path / "bad.caddy")]) == 1
    assert "imports other files" in capsys.readouterr().err
    assert policy.main([*args, "--candidate", str(tmp_path / "missing.caddy")]) == 2
    assert "cannot read" in capsys.readouterr().err
    assert policy.main(["hosts", str(tmp_path / "ok.caddy")]) == 0
    assert capsys.readouterr().out.strip() == HOST



# --------------------------------------------------------------------------
# With the real Caddy: the repository's site file and changes to it
# --------------------------------------------------------------------------

BASE = SITE_FILE.read_text()


def _replace(old, new):
    assert old in BASE, old
    return BASE.replace(old, new, 1)


ALLOWED = {
    "unchanged": BASE,
    "CSP for WebAssembly": _replace("script-src 'self';", "script-src 'self' 'wasm-unsafe-eval';"),
    "another header": _replace('X-Frame-Options "DENY"',
                               'X-Frame-Options "DENY"\n\t\tCross-Origin-Opener-Policy "same-origin"'),
    "a redirect from http": BASE + f"\nhttp://{HOST} {{\n\tredir https://{HOST}{{uri}}\n}}\n",
}

REFUSED = {
    "import": (_replace("\tencode zstd gzip", "\timport /etc/caddy/Caddyfile\n\tencode zstd gzip"),
               "imports other files"),
    "environment": (_replace('"nosniff"', '"{$SECRET}"'), "environment variables"),
    "env placeholder": (_replace('"nosniff"', '"{env.SECRET}"'), "{env."),
    "file placeholder": (_replace('"nosniff"', '"{file./etc/shadow}"'), "{file."),
    "global options": ("{\n\tadmin :2019\n}\n" + BASE, "global options"),
    "another host": (_replace(f"{HOST} {{", "other.example.com {"), "host matchers may name only"),
    "an extra site": (BASE + "\nevil.example.com {\n\trespond hi\n}\n", "host matchers may name only"),
    "a second name": (_replace(f"{HOST} {{", f"{HOST}, www.tiwaribabu.in {{"), "host matchers may name only"),
    "proxy elsewhere": (_replace("handle /api/* {\n\t\treverse_proxy 127.0.0.1:5000",
                                 "handle /api/* {\n\t\treverse_proxy 169.254.169.254:80"),
                        "reverse_proxy may reach only"),
    "directory listing": (_replace("\t\tfile_server\n", "\t\tfile_server browse\n"), "settings ['browse']"),
    "files from elsewhere": (_replace(f"root * {DIST}", "root * /var/lib/caddy"), "files may come only"),
    "path traversal": (_replace(f"root * {DIST}", f"root * {DIST}/../../.."), "files may come only"),
    "tls": (_replace("\tencode zstd gzip", "\ttls internal\n\tencode zstd gzip"), "only the http app"),
    "log file": (_replace("\tencode zstd gzip", "\tlog {\n\t\toutput file /tmp/x.log\n\t}\n\tencode zstd gzip"),
                 "only HTTP routes"),
    "another port": (_replace(f"{HOST} {{", ":8080 {"), "listening on :8080"),
    "bind": (_replace("\tencode zstd gzip", "\tbind 127.0.0.1\n\tencode zstd gzip"), "listening on 127.0.0.1:443"),
    "snippet": ("(evil) {\n\trespond hi\n}\n" + BASE, "snippets"),
    "transport": (_replace("handle /api/* {\n\t\treverse_proxy 127.0.0.1:5000",
                           "handle /api/* {\n\t\treverse_proxy 127.0.0.1:5000 {\n\t\t\ttransport http {\n"
                           "\t\t\t\ttls_insecure_skip_verify\n\t\t\t}\n\t\t}"),
                  "settings ['transport']"),
    "templates": (_replace("\tencode zstd gzip", "\ttemplates\n\tencode zstd gzip"), "templates handler"),
    "error routes": (_replace("\tencode zstd gzip", "\thandle_errors {\n\t\trespond err\n\t}\n\tencode zstd gzip"),
                     "server settings"),
    "metrics": (_replace("\thandle /api/* {", "\thandle /metrics {\n\t\tmetrics\n\t}\n\n\thandle /api/* {"),
                "metrics handler"),
    "expression": (_replace("\thandle /api/* {",
                            "\t@x expression {path}.startsWith('/x')\n\thandle @x {\n\t\trespond hi\n\t}\n\n"
                            "\thandle /api/* {"),
                   "expression matcher"),
}


@pytest.fixture
def installed(tmp_path):
    path = tmp_path / "installed.caddy"
    path.write_text(BASE)
    return path


def _check(installed, text):
    candidate = installed.parent / "candidate.caddy"
    candidate.write_text(text)
    return policy.check(installed, candidate, caddy=CADDY)


@needs_caddy
@pytest.mark.parametrize("name", sorted(ALLOWED))
def test_real_caddy_allows_changes_to_the_sites_own_routes(installed, name):
    assert _check(installed, ALLOWED[name]) == []


@needs_caddy
@pytest.mark.parametrize("name", sorted(REFUSED))
def test_real_caddy_refuses_everything_else(installed, name):
    text, reason = REFUSED[name]
    problems = _check(installed, text)
    assert any(reason in problem for problem in problems), problems


@needs_caddy
def test_real_caddy_cannot_read_a_broken_file(installed):
    with pytest.raises(policy.CheckFailed, match="Caddy could not read it"):
        _check(installed, _replace("handle /api/* {", "handle /api/* {{"))


@needs_caddy
def test_real_caddy_names_the_installed_host(installed, capsys):
    assert policy.main(["--caddy", CADDY, "hosts", str(installed)]) == 0
    assert capsys.readouterr().out.strip() == HOST


@needs_caddy
@pytest.mark.skipif(os.geteuid() != 0, reason="only root can run Caddy as nobody")
def test_as_root_caddy_reads_the_files_as_nobody(installed):
    # A pipe that root makes cannot be reopened through /dev/stdin by another user.
    candidate = installed.parent / "candidate.caddy"
    candidate.write_text(ALLOWED["CSP for WebAssembly"])
    assert policy.check(installed, candidate, caddy=CADDY, run_as="nobody") == []
