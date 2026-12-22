"""How the server runs: threads, their limits, and a quick stop (#90)."""

import os
import runpy
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import websocket_server as ws

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def config(monkeypatch):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    return runpy.run_path(str(BACKEND / "gunicorn.conf.py"))


def test_production_runs_one_worker_with_threads_left_over_for_the_api(config):
    assert config["worker_class"] == "gthread"
    assert config["workers"] == 1
    assert config["threads"] - ws.MAX_SOCKET_REQUESTS >= 64
    assert config["worker_connections"] > config["threads"]


def test_a_service_file_that_still_names_eventlet_gets_threads(config):
    from gunicorn.util import load_class

    assert load_class("eventlet").__name__ == "ThreadWorker"


@pytest.mark.parametrize(("workers", "redis_url", "starts"), [
    (1, "", True), (2, "redis://127.0.0.1:6379/0", True), (2, "", False),
])
def test_more_than_one_worker_needs_redis(config, monkeypatch, workers, redis_url, starts):
    monkeypatch.setenv("REDIS_URL", redis_url)
    server = SimpleNamespace(cfg=SimpleNamespace(workers=workers))

    if starts:
        config["on_starting"](server)
    else:
        with pytest.raises(RuntimeError, match="REDIS_URL"):
            config["on_starting"](server)


def test_stopping_a_worker_closes_its_sockets_first(config, monkeypatch):
    closed, stopped = [], []
    monkeypatch.setattr(ws, "close_all_sockets", lambda: closed.append(True))
    original = signal.signal(signal.SIGTERM, lambda *_args: stopped.append(True))
    try:
        config["post_worker_init"](None)
        os.kill(os.getpid(), signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, original)

    assert closed == [True]
    assert stopped == [True]


def test_sockets_cannot_take_every_thread():
    answers = []

    def app(environ, _start_response):
        if environ["PATH_INFO"] == "/socket.io/":
            # While this one is open, a second is refused and the API still answers.
            answers.append(limited({"PATH_INFO": "/socket.io/"}, lambda status, _headers: answers.append(status)))
            answers.append(limited({"PATH_INFO": "/api/health"}, None))
        return [b"served"]

    limited = ws.SocketRequestLimit(app, limit=1)

    assert limited({"PATH_INFO": "/socket.io/"}, None) == [b"served"]
    assert answers == ["503 Service Unavailable", [b"Too many open connections"], [b"served"]]
    # The place is free again.
    answers.clear()
    assert limited({"PATH_INFO": "/socket.io/"}, None) == [b"served"]


def test_a_socket_refuses_a_message_that_is_too_large_while_it_arrives():
    assert ws.sio.async_mode == "threading"
    assert ws.sio.eio._async["websocket"].keywords == {"max_message_size": ws.MAX_MESSAGE_BYTES}


def test_the_backend_starts_without_any_deprecation_warning():
    environment = {
        **os.environ, "APP_ENV": "test", "JWT_SECRET_KEY": "a-test-key-that-is-long-enough-012345",
        "DATABASE_URL": "postgresql://hiresense_app:x@127.0.0.1:1/none", "REDIS_URL": "",
    }
    result = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c",
         "import app, sys; assert 'eventlet' not in sys.modules"],
        cwd=BACKEND, env=environment, capture_output=True, text=True, timeout=60,
    )

    assert result.returncode == 0, result.stderr[-2000:]
