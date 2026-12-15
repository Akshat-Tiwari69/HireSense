"""deploy/check_public_site.py, the outside check of the live site."""

import importlib.util
import json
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

SITE = "https://hiresense.example/"
PAGE = (
    b'<!doctype html><html><head><script type="module" crossorigin '
    b'src="/assets/index-AbC123.js"></script></head><body><div id="root"></div></body></html>'
)
READY = {"status": "ready", "database": "ok", "schema": "current", "code_runner": "enabled"}


def _site(**overrides):
    responses = {
        "https://hiresense.example/api/health/ready": (200, "application/json", json.dumps(READY).encode()),
        "https://hiresense.example/": (200, "text/html; charset=utf-8", PAGE),
        "https://hiresense.example/assets/index-AbC123.js": (200, "text/javascript", b"console.log(1)"),
        "https://hiresense.example/jobs": (200, "text/html; charset=utf-8", PAGE),
    }
    responses.update(overrides)
    calls = []

    def get(url, timeout=20.0):
        calls.append(url)
        return responses.get(url, (404, "text/plain", b"not found"))

    return get, calls


def _run(get):
    log, sleeps = [], []
    code = site_check.run(SITE, get=get, sleep=sleeps.append, log=log.append)
    return code, log, sleeps


def test_a_healthy_site_passes_without_retries():
    get, _calls = _site()
    code, log, sleeps = _run(get)
    assert code == 0
    assert log == ["API: OK", "Web app: OK"]
    assert sleeps == []


def test_a_runner_that_is_switched_off_is_not_a_failure():
    body = json.dumps({**READY, "code_runner": "disabled"}).encode()
    get, _ = _site(**{"https://hiresense.example/api/health/ready": (200, "application/json", body)})
    assert _run(get)[0] == 0


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        (
            {"https://hiresense.example/api/health/ready": (
                503, "application/json",
                json.dumps({"status": "not_ready", "database": "ok", "schema": "behind",
                            "code_runner": "enabled"}).encode(),
            )},
            "API: the API is not ready (HTTP 503: status=not_ready database=ok schema=behind code_runner=enabled)",
        ),
        (
            {"https://hiresense.example/api/health/ready": (
                200, "application/json", json.dumps({**READY, "code_runner": "unavailable"}).encode(),
            )},
            "code_runner=unavailable",
        ),
        (
            {"https://hiresense.example/api/health/ready": (None, "", b"Name or service not known")},
            "API: the API did not answer (Name or service not known)",
        ),
        (
            {"https://hiresense.example/": (502, "text/html", b"Bad Gateway")},
            "Web app: the home page answered HTTP 502 (text/html)",
        ),
        (
            {"https://hiresense.example/": (200, "text/html", b"<html>Welcome to nginx!</html>")},
            "no root element",
        ),
        (
            {"https://hiresense.example/assets/index-AbC123.js": (404, "text/html", b"")},
            "the application script /assets/index-AbC123.js answered HTTP 404",
        ),
        (
            {"https://hiresense.example/jobs": (404, "text/plain", b"")},
            "client-side routes are not served",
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
        (502, "text/html", b""),
        (200, "application/json", json.dumps(READY).encode()),
    ])
    healthy, _ = _site()

    def get(url, timeout=20.0):
        if url.endswith("/api/health/ready"):
            return next(answers)
        return healthy(url)

    code, log, sleeps = _run(get)
    assert code == 0 and sleeps == [40.0]


def test_the_site_must_be_a_web_address(capsys):
    assert site_check.main(["hiresense.example"]) == 64
    assert "check_public_site.py https://" in capsys.readouterr().err
