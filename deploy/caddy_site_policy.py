#!/usr/bin/env python3
"""Decide whether a release may install its own Caddy site file.

deploy-hiresense runs this as root from /usr/local/lib/hiresense-deploy/, never
from the release it checks. Caddy on this host may serve other sites and holds
their certificates, so a site file from git may change how HireSense's own host
is served and nothing else:

  - no import, environment substitution ({$VAR}), global options, snippets or
    named routes;
  - in Caddy's adapted JSON: only HTTP routes for the hosts of the installed
    site file, on ports 443 and 80; only the handlers and matchers listed
    below; reverse_proxy only to the backend at 127.0.0.1:5000; files only
    from the current release's frontend build; no {env.*} or {file.*}
    placeholders, which would read the server's secrets.

Anything else is installed by hand (deploy/README.md, "Caddy").

    caddy_site_policy.py hosts SITE_FILE
    caddy_site_policy.py check --installed SITE_FILE --candidate SITE_FILE

Caddy adapts and validates the files as `nobody` when this runs as root. Exit
status: 0 allowed, 1 refused (reasons on stderr), 2 the check itself failed.
Needs only Python's standard library and the caddy binary.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile

CADDY = "/usr/bin/caddy"
RUNUSER = "/usr/sbin/runuser"
UNPRIVILEGED_USER = "nobody"
SITE_ROOT = "/opt/hiresense/current/frontend/dist"
BACKEND = "127.0.0.1:5000"
LISTEN = frozenset({":443", ":80"})
SECRET_PLACEHOLDERS = ("{env.", "{file.")

# Handler -> the settings it may carry besides "handler".
HANDLERS = {
    "subroute": {"routes"},
    "headers": {"request", "response"},
    "request_body": {"max_size", "read_timeout", "write_timeout"},
    "encode": {"encodings", "prefer", "minimum_length", "match"},
    "reverse_proxy": {
        "upstreams", "headers", "flush_interval", "request_buffers",
        "response_buffers", "stream_timeout", "stream_close_delay",
    },
    "vars": {"root"},
    "rewrite": {
        "method", "uri", "strip_path_prefix", "strip_path_suffix",
        "uri_substring", "path_regexp", "query",
    },
    "file_server": {
        "root", "hide", "index_names", "precompressed", "precompressed_order",
        "pass_thru", "canonical_uris", "status_code", "etag_file_extensions",
    },
    "static_response": {"status_code", "headers", "body", "close", "abort"},
}
MATCHERS = frozenset({
    "host", "path", "path_regexp", "method", "header", "header_regexp", "query",
    "protocol", "remote_ip", "client_ip", "not", "file",
})
FILE_MATCHER = frozenset({"root", "try_files", "try_policy", "split_path"})
ROUTE_KEYS = frozenset({"group", "match", "handle", "terminal"})

_IMPORT = re.compile(r"^\s*import\b", re.MULTILINE)
_SNIPPET = re.compile(r"^\s*&?\(", re.MULTILINE)


class CheckFailed(RuntimeError):
    """The file could not be checked at all (exit status 2)."""


# --------------------------------------------------------------------------
# The Caddyfile's text: what Caddy would resolve while reading it
# --------------------------------------------------------------------------


def text_problems(text):
    """Refuse what Caddy resolves while reading the file, before any JSON exists.

    Imports, {$VAR} and snippets are expanded by the Caddy that loads the file,
    with its own files and environment, so adapting the file elsewhere cannot
    show what they would become.
    """
    problems = []
    if _IMPORT.search(text):
        problems.append("it imports other files or snippets")
    if "{$" in text:
        problems.append("it reads environment variables ({$...})")
    for placeholder in SECRET_PLACEHOLDERS:
        if placeholder in text:
            problems.append(f"it uses {placeholder}...}} placeholders")
    if _SNIPPET.search(text):
        problems.append("it defines snippets or named routes")
    first = next((line.strip() for line in text.splitlines()
                  if line.strip() and not line.strip().startswith("#")), "")
    if first.startswith("{"):
        problems.append("it sets global options, which apply to every site on the server")
    return problems


# --------------------------------------------------------------------------
# The adapted JSON: what Caddy would run
# --------------------------------------------------------------------------


def _inside_site(path):
    if not isinstance(path, str) or "{" in path or not path.startswith("/"):
        return False
    normal = posixpath.normpath(path)
    return normal == SITE_ROOT or normal.startswith(SITE_ROOT + "/")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _matcher_set(matchers, where, hosts, problems):
    if not isinstance(matchers, dict):
        problems.append(f"{where}: a matcher set is not an object")
        return
    for name, value in matchers.items():
        if name not in MATCHERS:
            problems.append(f"{where}: the {name} matcher is not allowed")
        elif name == "host":
            if not isinstance(value, list) or not set(value) <= hosts:
                problems.append(f"{where}: host matchers may name only {', '.join(sorted(hosts))}")
        elif name == "not":
            for inner in value if isinstance(value, list) else [None]:
                _matcher_set(inner, where, hosts, problems)
        elif name == "file":
            if not isinstance(value, dict):
                problems.append(f"{where}: the file matcher is not an object")
                continue
            extra = sorted(set(value) - FILE_MATCHER)
            if extra:
                problems.append(f"{where}: file matcher settings {extra} are not allowed")
            root = value.get("root")
            if root is not None and root != "{http.vars.root}" and not _inside_site(root):
                problems.append(f"{where}: files may come only from {SITE_ROOT}")


def _handler(handler, where, hosts, problems):
    if not isinstance(handler, dict):
        problems.append(f"{where}: a handler is not an object")
        return
    kind = handler.get("handler")
    allowed = HANDLERS.get(kind)
    if allowed is None:
        problems.append(f"{where}: the {kind} handler is not allowed")
        return
    extra = sorted(set(handler) - allowed - {"handler"})
    if extra:
        problems.append(f"{where}: {kind} settings {extra} are not allowed")
    if kind == "subroute":
        for index, route in enumerate(handler.get("routes") or [], start=1):
            _route(route, f"{where} > {index}", hosts, problems)
    elif kind == "reverse_proxy":
        upstreams = handler.get("upstreams")
        if (not isinstance(upstreams, list) or not upstreams
                or any(upstream != {"dial": BACKEND} for upstream in upstreams)):
            problems.append(f"{where}: reverse_proxy may reach only the backend at {BACKEND}")
    elif kind == "vars":
        if "root" in handler and not _inside_site(handler["root"]):
            problems.append(f"{where}: files may come only from {SITE_ROOT}")
    elif kind == "file_server":
        if "root" in handler and not _inside_site(handler["root"]):
            problems.append(f"{where}: files may come only from {SITE_ROOT}")


def _route(route, where, hosts, problems):
    if not isinstance(route, dict):
        problems.append(f"{where}: a route is not an object")
        return
    extra = sorted(set(route) - ROUTE_KEYS)
    if extra:
        problems.append(f"{where}: route settings {extra} are not allowed")
    for matchers in route.get("match") or []:
        _matcher_set(matchers, where, hosts, problems)
    for handler in route.get("handle") or []:
        _handler(handler, where, hosts, problems)


def config_problems(config, hosts):
    """Everything in an adapted site file that reaches beyond HireSense's own host."""
    problems = []
    if not isinstance(config, dict) or set(config) != {"apps"}:
        found = sorted(config) if isinstance(config, dict) else type(config).__name__
        return [f"only HTTP routes are allowed, but it sets {found}"]
    apps = config["apps"]
    if not isinstance(apps, dict) or set(apps) != {"http"}:
        found = sorted(set(apps) - {"http"}) if isinstance(apps, dict) else apps
        return [f"only the http app is allowed, but it configures {found}"]
    http = apps["http"]
    if not isinstance(http, dict) or set(http) != {"servers"} or not isinstance(http["servers"], dict):
        return ["only HTTP servers are allowed, not http app settings"]
    for name, server in http["servers"].items():
        if not isinstance(server, dict):
            problems.append(f"server {name} is not an object")
            continue
        extra = sorted(set(server) - {"listen", "routes"})
        if extra:
            problems.append(f"server settings {extra} are not allowed: they apply to every site on its port")
        for address in server.get("listen") or []:
            if address not in LISTEN:
                problems.append(f"listening on {address} is not allowed")
        for index, route in enumerate(server.get("routes") or [], start=1):
            where = f"route {index}"
            matchers = route.get("match") if isinstance(route, dict) else None
            if (not isinstance(matchers, list) or not matchers
                    or any(not isinstance(m, dict) or not m.get("host") for m in matchers)):
                problems.append(f"{where} must be limited to {', '.join(sorted(hosts))}")
            _route(route, where, hosts, problems)
    for text in _strings(config):
        for placeholder in SECRET_PLACEHOLDERS:
            if placeholder in text:
                problems.append(f"{placeholder}...}} placeholders are not allowed")
    return list(dict.fromkeys(problems))


def site_hosts(config):
    """The hosts an adapted site file serves (from its top-level host matchers)."""
    hosts = set()
    try:
        servers = config["apps"]["http"]["servers"].values()
    except (KeyError, TypeError, AttributeError):
        return hosts
    for server in servers:
        for route in (server.get("routes") or []) if isinstance(server, dict) else []:
            for matchers in (route.get("match") or []) if isinstance(route, dict) else []:
                if isinstance(matchers, dict) and isinstance(matchers.get("host"), list):
                    hosts.update(host for host in matchers["host"] if isinstance(host, str))
    return hosts


# --------------------------------------------------------------------------
# Caddy itself
# --------------------------------------------------------------------------


def _caddy(arguments, text, *, caddy, run_as, run):
    command = [caddy, *arguments, "--config", "/dev/stdin", "--adapter", "caddyfile"]
    if run_as:
        command = [RUNUSER, "-u", run_as, "--", *command]
    # Caddy opens /dev/stdin by name, which reopens whatever is behind it. Another
    # user cannot reopen a pipe that root made, so the text goes in an unnamed
    # file that whoever holds the descriptor may read.
    try:
        with tempfile.TemporaryFile() as source:
            os.fchmod(source.fileno(), 0o644)
            source.write(text.encode("utf-8"))
            source.flush()
            source.seek(0)
            return (run or subprocess.run)(
                command, stdin=source, capture_output=True, timeout=60, check=False,
                env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8"},
            )
    except (OSError, subprocess.SubprocessError) as error:
        raise CheckFailed(f"could not run caddy: {error}") from error


def _reason(completed):
    lines = completed.stderr.decode("utf-8", "replace").strip().splitlines()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            return line.strip()[:500]
        if isinstance(entry, dict) and entry.get("level") in ("error", "fatal"):
            return str(entry.get("msg") or entry.get("error") or line)[:500]
    return (lines[-1] if lines else f"exit status {completed.returncode}")[:500]


def adapt(text, *, caddy=CADDY, run_as=None, run=None):
    completed = _caddy(["adapt"], text, caddy=caddy, run_as=run_as, run=run)
    if completed.returncode != 0:
        raise CheckFailed(f"Caddy could not read it: {_reason(completed)}")
    try:
        return json.loads(completed.stdout)
    except ValueError as error:
        raise CheckFailed("caddy adapt printed no JSON") from error


def validate(text, *, caddy=CADDY, run_as=None, run=None):
    completed = _caddy(["validate"], text, caddy=caddy, run_as=run_as, run=run)
    return None if completed.returncode == 0 else _reason(completed)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeError) as error:
        raise CheckFailed(f"cannot read {path}: {error}") from error


def installed_hosts(path, **caddy):
    hosts = site_hosts(adapt(_read(path), **caddy))
    if not hosts:
        raise CheckFailed(f"{path} serves no named host")
    return hosts


def check(installed, candidate, **caddy):
    """Return the reasons to refuse the candidate site file (empty: allowed)."""
    hosts = installed_hosts(installed, **caddy)
    text = _read(candidate)
    problems = text_problems(text)
    if problems:
        return problems
    config = adapt(text, **caddy)
    problems = config_problems(config, hosts)
    if not problems and not site_hosts(config):
        problems = ["it serves no host"]
    if not problems:
        reason = validate(text, **caddy)
        if reason:
            problems = [f"caddy validate refused it: {reason}"]
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--caddy", default=CADDY, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    hosts_command = commands.add_parser("hosts", help="print the hosts a site file serves")
    hosts_command.add_argument("site_file")
    check_command = commands.add_parser("check", help="may the candidate replace the installed file?")
    check_command.add_argument("--installed", required=True)
    check_command.add_argument("--candidate", required=True)
    args = parser.parse_args(argv)
    caddy = {"caddy": args.caddy, "run_as": UNPRIVILEGED_USER if os.geteuid() == 0 else None}
    try:
        if args.command == "hosts":
            print("\n".join(sorted(installed_hosts(args.site_file, **caddy))))
            return 0
        problems = check(args.installed, args.candidate, **caddy)
    except CheckFailed as error:
        print(f"Could not check the Caddy site file: {error}", file=sys.stderr)
        return 2
    if problems:
        print(f"The release's Caddy site file was refused ({args.candidate}):", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        print("Install it by hand if the change is intended (deploy/README.md, \"Caddy\").", file=sys.stderr)
        return 1
    print("The release's Caddy site file passed the site policy and caddy validate.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
