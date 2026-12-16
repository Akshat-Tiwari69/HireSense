"""deploy/hiresense-set-turn: choosing the video relay on the server (#74)."""

import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY_ROOT / "deploy" / "hiresense-set-turn"
_loader = importlib.machinery.SourceFileLoader("hiresense_set_turn", str(SCRIPT))
_spec = importlib.util.spec_from_loader("hiresense_set_turn", _loader)
set_turn = importlib.util.module_from_spec(_spec)
_loader.exec_module(set_turn)

TOKEN = "cf-token-0123456789abcdef"
SECRET = "coturn-secret-0123456789"
KEY_ID = "0123456789abcdef0123456789abcdef"
ENV = """# HireSense production settings
DATABASE_URL=postgresql://hiresense_app@db/hiresense
SMTP_PASS=keep-me
PROCTORING_STUN_URLS=stun:old.example.com:3478
export PROCTORING_TURN_SECRET=old-secret-0123456789
"""


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def cloudflare(answer=None, error=None):
    seen = []

    def post(request, timeout):
        seen.append((request, timeout))
        if error:
            raise error
        return Answer(json.dumps(answer if answer is not None else {"iceServers": [
            {"urls": ["stun:stun.cloudflare.com:3478"]},
            {"urls": ["turn:turn.cloudflare.com:3478?transport=udp"], "username": "u", "credential": "c"},
        ]}).encode())

    post.seen = seen
    return post


def args(mode, value=None, relay_only=False):
    return SimpleNamespace(mode=mode, value=value, relay_only=relay_only)


def test_cloudflare_settings_are_checked_then_saved():
    post = cloudflare()

    settings = set_turn.settings_for(args("cloudflare", KEY_ID), ask=lambda prompt: f" {TOKEN} ", post=post)

    assert settings == {
        "PROCTORING_TURN_PROVIDER": "cloudflare",
        "PROCTORING_TURN_KEY_ID": KEY_ID,
        "PROCTORING_TURN_KEY_SECRET": TOKEN,
        "PROCTORING_STUN_URLS": "none",
    }
    request, timeout = post.seen[0]
    assert request.full_url.endswith(f"/turn/keys/{KEY_ID}/credentials/generate-ice-servers")
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"
    assert json.loads(request.data) == {"ttl": 600, "customIdentifier": "hiresense-setup"}
    assert TOKEN not in request.full_url
    assert timeout == 10


@pytest.mark.parametrize(
    ("post", "message"),
    [
        (cloudflare(error=urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO())), "HTTP 401"),
        (cloudflare(error=urllib.error.URLError("no route")), "could not be reached"),
        (cloudflare(answer={"iceServers": [{"urls": ["stun:stun.cloudflare.com:3478"]}]}), "no TURN credentials"),
        (cloudflare(answer={"error": "nope"}), "no TURN credentials"),
    ],
)
def test_cloudflare_refusals_save_nothing_and_never_echo_the_token(post, message):
    with pytest.raises(set_turn.Stop) as stopped:
        set_turn.settings_for(args("cloudflare", KEY_ID), ask=lambda prompt: TOKEN, post=post)

    assert message in str(stopped.value)
    assert "Nothing was changed" in str(stopped.value)
    assert TOKEN not in str(stopped.value)


@pytest.mark.parametrize(
    ("given", "answer", "message"),
    [
        (args("cloudflare", "../keys"), TOKEN, "key ID"),
        (args("cloudflare", KEY_ID), "short", "TURN key secret"),
        (args("cloudflare", KEY_ID), "has space in it 0123456789", "TURN key secret"),
        (args("shared-secret", "https://turn.example.com"), SECRET, "turn: or turns:"),
        (args("shared-secret", ""), SECRET, "turn: or turns:"),
        (args("shared-secret", "turn:turn.example.com:3478"), "short", "16 to 256"),
        (args("shared-secret", "turn:turn.example.com:3478"), 'quote"in-the-secret-0123', "16 to 256"),
    ],
)
def test_bad_input_is_refused_before_anything_is_saved(given, answer, message):
    with pytest.raises(set_turn.Stop) as stopped:
        set_turn.settings_for(given, ask=lambda prompt: answer, post=pytest.fail)

    assert message in str(stopped.value)


def test_shared_secret_with_relay_only():
    settings = set_turn.settings_for(
        args("shared-secret", "turn:turn.example.com:3478?transport=udp, turns:turn.example.com:5349?transport=tcp",
             relay_only=True),
        ask=lambda prompt: SECRET,
    )

    assert settings == {
        "PROCTORING_TURN_PROVIDER": "shared-secret",
        "PROCTORING_TURN_URLS": "turn:turn.example.com:3478?transport=udp,turns:turn.example.com:5349?transport=tcp",
        "PROCTORING_TURN_SECRET": SECRET,
        "PROCTORING_ICE_TRANSPORT_POLICY": "relay",
    }


def test_off_clears_every_relay_setting():
    assert set_turn.settings_for(args("off"), ask=pytest.fail) == {}
    text = set_turn.updated_env(ENV, {})

    assert "PROCTORING" not in text
    assert "SMTP_PASS=keep-me" in text
    assert text.endswith("SMTP_PASS=keep-me\n")


def test_env_update_replaces_old_values_and_is_stable():
    settings = {"PROCTORING_TURN_PROVIDER": "cloudflare", "PROCTORING_TURN_KEY_ID": KEY_ID}

    once = set_turn.updated_env(ENV, settings)
    twice = set_turn.updated_env(once, settings)

    assert once == twice
    assert once.splitlines() == [
        "# HireSense production settings",
        "DATABASE_URL=postgresql://hiresense_app@db/hiresense",
        "SMTP_PASS=keep-me",
        "",
        set_turn.COMMENT,
        "PROCTORING_TURN_PROVIDER=cloudflare",
        f"PROCTORING_TURN_KEY_ID={KEY_ID}",
    ]


def test_env_file_is_replaced_with_the_same_owner_and_mode(tmp_path):
    env_file = tmp_path / "hiresense.env"
    env_file.write_text(ENV)
    env_file.chmod(0o640)

    set_turn.write_env(str(env_file), "NEW=1\n")

    assert env_file.read_text() == "NEW=1\n"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o640
    backup = tmp_path / "hiresense.env.before-turn"
    assert backup.read_text() == ENV
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert sorted(path.name for path in tmp_path.iterdir()) == ["hiresense.env", "hiresense.env.before-turn"]


def ready(body, status=200):
    if status == 200:
        return lambda url, timeout: Answer(json.dumps(body).encode())

    def refuse(url, timeout):
        raise urllib.error.HTTPError(url, status, "Service Unavailable", {}, io.BytesIO(json.dumps(body).encode()))

    return refuse


def test_waits_for_readiness_to_report_the_relay():
    answers = iter([
        urllib.error.URLError("refused"),
        {"status": "ready", "video_relay": "off"},
        {"status": "ready", "video_relay": "on"},
    ])

    def fetch(url, timeout):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return Answer(json.dumps(answer).encode())

    result = set_turn.wait_until_ready("on", fetch=fetch, sleep=lambda seconds: None)

    assert result == {"status": "ready", "video_relay": "on"}


def test_a_database_outage_does_not_hide_the_relay_state():
    result = set_turn.wait_until_ready(
        "on", fetch=ready({"status": "not_ready", "video_relay": "on"}, status=503), sleep=lambda seconds: None
    )

    assert result["video_relay"] == "on"


def test_gives_up_when_the_relay_never_comes_on():
    with pytest.raises(set_turn.Stop) as stopped:
        set_turn.wait_until_ready(
            "on", fetch=ready({"status": "ready", "video_relay": "misconfigured"}),
            attempts=3, sleep=lambda seconds: None,
        )

    assert "video_relay=misconfigured instead of on" in str(stopped.value)


def test_needs_root(monkeypatch, capsys):
    monkeypatch.setattr(set_turn.os, "geteuid", lambda: 1000)

    assert set_turn.main(["off"]) == 77
    assert "sudo" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["off", "extra"], ["off", "--relay-only"], ["cloudflare"], ["shared-secret"], ["twilio"]])
def test_usage_errors(argv):
    with pytest.raises(SystemExit) as exited:
        set_turn.main(argv)

    assert exited.value.code == 2


def test_saves_without_restarting_when_asked(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / "hiresense.env"
    env_file.write_text(ENV)
    monkeypatch.setattr(set_turn.os, "geteuid", lambda: 0)
    monkeypatch.setattr(set_turn.getpass, "getpass", lambda prompt: SECRET)
    monkeypatch.setattr(set_turn.subprocess, "run", pytest.fail)

    code = set_turn.main([
        "shared-secret", "turn:turn.example.com:3478", "--env-file", str(env_file), "--no-restart",
    ])

    assert code == 0
    assert f"PROCTORING_TURN_SECRET={SECRET}" in env_file.read_text()
    output = capsys.readouterr()
    assert "Not restarted" in output.out
    assert SECRET not in output.out + output.err


def test_restarts_and_reports_readiness(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / "hiresense.env"
    env_file.write_text(ENV)
    commands = []
    monkeypatch.setattr(set_turn.os, "geteuid", lambda: 0)
    monkeypatch.setattr(set_turn.subprocess, "run", lambda command, check: commands.append(command))
    monkeypatch.setattr(set_turn, "wait_until_ready", lambda expected: {"status": "ready", "video_relay": expected})

    assert set_turn.main(["off", "--env-file", str(env_file)]) == 0

    assert commands == [["systemctl", "restart", "hiresense.service"]]
    assert "video_relay=off" in capsys.readouterr().out
    assert "PROCTORING" not in env_file.read_text()


def test_the_script_is_plain_python_with_no_app_imports():
    source = SCRIPT.read_text()

    assert source.startswith("#!/usr/bin/env python3\n")
    assert "import proctoring_ice" not in source
    assert os.access(SCRIPT, os.R_OK)


def test_coturn_example_uses_the_shared_secret_and_relays_only_to_public_addresses():
    lines = (REPOSITORY_ROOT / "deploy" / "coturn" / "turnserver.conf.example").read_text().splitlines()
    settings = [line.strip() for line in lines if line.strip() and not line.startswith("#")]

    assert "use-auth-secret" in settings
    assert any(line.startswith("static-auth-secret=") for line in settings)
    for private_range in (
        "10.0.0.0-10.255.255.255",
        "127.0.0.0-127.255.255.255",
        "169.254.0.0-169.254.255.255",
        "172.16.0.0-172.31.255.255",
        "192.168.0.0-192.168.255.255",
        "::1",
    ):
        assert f"denied-peer-ip={private_range}" in settings
    assert {"no-multicast-peers", "no-tcp-relay", "no-cli"} <= set(settings)
    assert not any(line.startswith(("allow-loopback-peers", "allowed-peer-ip")) for line in settings)
