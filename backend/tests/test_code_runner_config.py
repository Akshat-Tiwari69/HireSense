"""Fail-closed code-runner configuration contracts."""

import json
import threading

import pytest

import code_runner_config


def test_runner_defaults_to_disabled_when_environment_is_missing(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("CODE_RUNNER_ENABLED", raising=False)
    monkeypatch.delenv("CODE_RUNNER_URL", raising=False)

    assert code_runner_config.code_runner_enabled() is False


def test_production_runner_requires_an_explicit_url(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "true")
    monkeypatch.delenv("CODE_RUNNER_URL", raising=False)

    assert code_runner_config.code_runner_enabled() is False


def test_development_runner_can_use_the_local_default(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("CODE_RUNNER_ENABLED", raising=False)
    monkeypatch.delenv("CODE_RUNNER_URL", raising=False)

    assert code_runner_config.code_runner_enabled() is True


class _Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


def _enable_runner(monkeypatch, url="http://127.0.0.1:2000/api/v2/execute"):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "true")
    monkeypatch.setenv("CODE_RUNNER_URL", url)
    monkeypatch.setattr(
        code_runner_config,
        "_probe_state",
        {"endpoint": None, "checked_at": 0.0, "status": None, "probing": False},
    )


class _RunnerResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _limit):
        return self.body


def test_status_is_disabled_without_probing(monkeypatch):
    monkeypatch.setenv("CODE_RUNNER_ENABLED", "false")
    monkeypatch.setattr(
        code_runner_config,
        "_runner_answers",
        lambda _endpoint: (_ for _ in ()).throw(AssertionError("probed a disabled runner")),
    )

    assert code_runner_config.code_runner_status() == "disabled"


def test_probe_runs_a_trivial_program_and_checks_its_output(monkeypatch):
    _enable_runner(monkeypatch)
    captured = {}

    def runner(request, timeout):
        captured["payload"] = json.loads(request.data)
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        return _RunnerResponse(json.dumps({"run": {"code": 0, "stdout": "42\n"}}).encode())

    monkeypatch.setattr(code_runner_config.urllib.request, "urlopen", runner)

    assert code_runner_config.code_runner_status() == "enabled"
    assert captured["url"] == "http://127.0.0.1:2000/api/v2/execute"
    assert captured["payload"]["files"][0]["content"] == "print(6 * 7)"
    # Fits inside the deploy script's 3 s readiness request.
    assert captured["timeout"] < 3


@pytest.mark.parametrize(
    "body",
    [
        json.dumps({"run": {"code": 0, "stdout": "41"}}).encode(),
        json.dumps({"run": {"code": 1, "stdout": "42"}}).encode(),
        json.dumps({"message": "runtime unknown"}).encode(),
        b"not json",
    ],
)
def test_wrong_or_broken_answers_mean_unavailable(monkeypatch, body):
    _enable_runner(monkeypatch)
    monkeypatch.setattr(
        code_runner_config.urllib.request, "urlopen", lambda *_a, **_k: _RunnerResponse(body)
    )

    assert code_runner_config.code_runner_status() == "unavailable"


def test_unreachable_runner_is_unavailable(monkeypatch):
    _enable_runner(monkeypatch)
    monkeypatch.setattr(
        code_runner_config.urllib.request,
        "urlopen",
        lambda *_a, **_k: (_ for _ in ()).throw(ConnectionRefusedError("refused")),
    )

    assert code_runner_config.code_runner_status() == "unavailable"


def test_probe_result_is_cached_for_the_interval(monkeypatch):
    _enable_runner(monkeypatch)
    clock = _Clock()
    answers = [True, False]
    calls = []

    def probe(endpoint):
        calls.append(endpoint)
        return answers[len(calls) - 1]

    monkeypatch.setattr(code_runner_config, "_runner_answers", probe)

    assert code_runner_config.code_runner_status(clock) == "enabled"
    clock.now += code_runner_config.PROBE_INTERVAL_SECONDS - 1
    assert code_runner_config.code_runner_status(clock) == "enabled"
    assert len(calls) == 1

    clock.now += 1
    assert code_runner_config.code_runner_status(clock) == "unavailable"
    assert len(calls) == 2


def test_a_new_endpoint_is_probed_at_once(monkeypatch):
    _enable_runner(monkeypatch)
    calls = []
    monkeypatch.setattr(
        code_runner_config, "_runner_answers", lambda endpoint: calls.append(endpoint) or True
    )

    code_runner_config.code_runner_status()
    monkeypatch.setenv("CODE_RUNNER_URL", "http://127.0.0.1:2001/api/v2/execute")
    code_runner_config.code_runner_status()

    assert calls == [
        "http://127.0.0.1:2000/api/v2/execute",
        "http://127.0.0.1:2001/api/v2/execute",
    ]


def test_only_one_probe_runs_at_a_time(monkeypatch):
    _enable_runner(monkeypatch)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_probe(_endpoint):
        calls.append(1)
        started.set()
        release.wait(5)
        return True

    monkeypatch.setattr(code_runner_config, "_runner_answers", slow_probe)
    results = []
    first = threading.Thread(target=lambda: results.append(code_runner_config.code_runner_status()))
    first.start()
    assert started.wait(5)

    # A second health check during the first probe does not start another.
    assert code_runner_config.code_runner_status() == "checking"
    release.set()
    first.join(5)

    assert results == ["enabled"]
    assert len(calls) == 1
    assert code_runner_config.code_runner_status() == "enabled"


def test_a_failed_probe_is_recorded_and_frees_the_next_probe(monkeypatch):
    _enable_runner(monkeypatch)
    clock = _Clock()

    def broken(_endpoint):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(code_runner_config, "_runner_answers", broken)
    with pytest.raises(RuntimeError):
        code_runner_config.code_runner_status(clock)

    assert code_runner_config._probe_state["probing"] is False
    assert code_runner_config.code_runner_status(clock) == "unavailable"
