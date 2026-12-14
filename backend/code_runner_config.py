"""Fail-closed configuration shared by coding assessment entry points."""

import http.client
import json
import os
import threading
import time
import urllib.request
from urllib.parse import urlsplit


_DEVELOPMENT_ENVIRONMENTS = {"dev", "development", "local", "test"}
_TRUTHY_ENV_VALUES = {"1", "true", "yes", "on"}


def code_runner_enabled() -> bool:
    """Return whether code execution is deliberately available in this process."""
    app_env = os.environ.get("APP_ENV", "production").strip().lower()
    configured = os.environ.get("CODE_RUNNER_ENABLED")
    enabled = (
        configured.strip().lower() in _TRUTHY_ENV_VALUES
        if configured is not None
        else app_env in _DEVELOPMENT_ENVIRONMENTS
    )
    if not enabled:
        return False

    runner_url = os.environ.get("CODE_RUNNER_URL", "").strip()
    if not runner_url:
        return app_env in _DEVELOPMENT_ENVIRONMENTS
    parsed = urlsplit(runner_url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def code_runner_endpoint() -> str:
    """Return the configured endpoint, with a local default only for development."""
    configured = os.environ.get("CODE_RUNNER_URL", "").strip()
    if configured:
        return configured
    return "http://127.0.0.1:2000/api/v2/execute"


# Readiness runs a trivial program at most this often, so polling the public
# health endpoint never turns into load on the runner.
PROBE_INTERVAL_SECONDS = 30
# The deploy script gives the whole readiness request 3 s.
PROBE_TIMEOUT_SECONDS = 2
_probe_lock = threading.Lock()
_probe_state = {"endpoint": None, "checked_at": 0.0, "status": None, "probing": False}


def _runner_answers(endpoint: str) -> bool:
    """Return whether the runner executes a trivial Python program correctly."""
    payload = json.dumps({
        "language": "python",
        "version": "*",
        "files": [{"name": "main.py", "content": "print(6 * 7)"}],
        "run_timeout": 1000,
        "run_cpu_time": 1000,
        "run_memory_limit": 64 * 1024 * 1024,
    }).encode("utf-8")
    request = urllib.request.Request(
        endpoint, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
            result = json.loads(response.read(65_536).decode("utf-8"))
        run = result.get("run") if isinstance(result, dict) else None
        return (
            isinstance(run, dict)
            and run.get("code") == 0
            and str(run.get("stdout") or "").strip() == "42"
        )
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False


def code_runner_status(clock=time.monotonic) -> str:
    """Return the runner's state for the readiness endpoint.

    'disabled': switched off by configuration. 'enabled': the runner ran a
    trivial program within the last PROBE_INTERVAL_SECONDS. 'unavailable': it
    did not. 'checking': the first probe is still running.
    """
    if not code_runner_enabled():
        return "disabled"
    endpoint = code_runner_endpoint()
    with _probe_lock:
        state = _probe_state
        known = state["status"] if state["endpoint"] == endpoint else None
        if known is not None and clock() - state["checked_at"] < PROBE_INTERVAL_SECONDS:
            return known
        if state["probing"]:
            # One probe at a time, however many health checks arrive.
            return known or "checking"
        state["probing"] = True
    status = "unavailable"
    try:
        status = "enabled" if _runner_answers(endpoint) else "unavailable"
    finally:
        with _probe_lock:
            _probe_state.update(
                endpoint=endpoint, checked_at=clock(), status=status, probing=False
            )
    return status
