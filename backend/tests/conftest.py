"""Shared backend test configuration."""

from pathlib import Path
from types import SimpleNamespace
import base64
import os
import socketserver
import sys
import threading

import pytest


BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.environ["APP_ENV"] = "test"
os.environ["ALLOW_INSECURE_DEV_SECRET"] = "true"


@pytest.fixture(autouse=True)
def skip_live_user_version_check_for_unit_tests():
    """Unit JWTs are synthetic; production checks current database user state."""
    app_module = sys.modules.get("app")
    if app_module is None:
        yield
        return

    previous = app_module.app.config.get("JWT_SKIP_USER_VERSION_CHECK", False)
    app_module.app.config["JWT_SKIP_USER_VERSION_CHECK"] = True
    try:
        yield
    finally:
        app_module.app.config["JWT_SKIP_USER_VERSION_CHECK"] = previous


class FakeAI:
    """Stands in for the OpenAI client: answers with ``replies`` and keeps the requests.

    A reply is the text of an answer, an exception to raise, or a function of
    the request's user message that returns the text.
    """

    def __init__(self):
        self.replies = []
        self.requests = []
        self.options = []
        self.recorded = []
        self.chat = SimpleNamespace(completions=self)

    def with_options(self, **options):
        self.options.append(options)
        return self

    def create(self, **request):
        self.requests.append(request)
        reply = self.replies[0] if len(self.replies) == 1 else self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = reply(request["messages"][-1]["content"])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=reply), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=1_000, completion_tokens=200),
        )


@pytest.fixture
def fake_ai(monkeypatch):
    """AI is on, and a FakeAI answers. Usage is kept in ``recorded``, not in a database."""
    import ai_provider

    fake = FakeAI()
    for name in ("AI_ENABLED", "AI_MONTHLY_BUDGET_USD", "OPENAI_MODEL", "OPENAI_PRICES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(ai_provider, "_client", lambda: fake)
    monkeypatch.setattr(
        ai_provider, "_record",
        lambda task, model, outcome, started, usage=None: fake.recorded.append((task, outcome)),
    )
    return fake


class _GmailLikeSMTP(socketserver.StreamRequestHandler):
    """A plain-text SMTP server that refuses a wrong password with 535 and then
    hangs up, as Gmail does. Its subclasses set `password` and `mechanisms`."""

    password = "right-password"
    mechanisms = "LOGIN PLAIN XOAUTH2"

    def _send(self, *lines):
        self.wfile.write("".join(f"{line}\r\n" for line in lines).encode("ascii"))

    def _read(self):
        return self.rfile.readline().decode("ascii", "replace").strip()

    def _password_given(self, command):
        parts = command.split()
        method = parts[1].upper() if len(parts) > 1 else ""
        if method == "PLAIN":
            if len(parts) > 2:
                answer = parts[2]
            else:
                self._send("334 ")
                answer = self._read()
            return base64.b64decode(answer).split(b"\0")[-1].decode()
        if method == "LOGIN":
            self._send("334 VXNlcm5hbWU6")
            self._read()
            self._send("334 UGFzc3dvcmQ6")
            return base64.b64decode(self._read()).decode()
        return None

    def handle(self):
        self._send("220 smtp.test ESMTP")
        while True:
            command = self._read()
            if not command:
                return
            verb = command.split(" ", 1)[0].upper()
            if verb == "EHLO":
                self._send("250-smtp.test", f"250-AUTH {self.mechanisms}", "250 8BITMIME")
            elif verb == "HELO":
                self._send("250 smtp.test")
            elif verb == "AUTH":
                if self._password_given(command) != self.password:
                    self._send("535-5.7.8 Username and Password not accepted.",
                               "535 5.7.8 https://support.test/BadCredentials")
                    return
                self._send("235 2.7.0 Accepted")
            elif verb in ("MAIL", "RCPT"):
                self._send("250 2.1.0 OK")
            elif verb == "DATA":
                self._send("354 Go ahead")
                while self.rfile.readline() not in (b".\r\n", b""):
                    pass
                self._send("250 2.0.0 OK queued")
            elif verb == "QUIT":
                self._send("221 2.0.0 closing connection")
                return
            else:
                self._send("502 5.5.1 Unrecognized command.")


@pytest.fixture
def gmail_like_smtp():
    """A local SMTP server that, like Gmail, hangs up right after refusing a login."""
    handler = type("Handler", (_GmailLikeSMTP,), {})
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(host="127.0.0.1", port=server.server_address[1], handler=handler)
    finally:
        server.shutdown()
        server.server_close()
