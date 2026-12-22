"""ICE servers and TURN credentials for live proctoring video (#74)."""

import io
import json
import logging
import urllib.error

import pytest

import proctoring_ice

NOW = 1_767_218_400  # 2026-12-31 22:00 UTC
SECRET = "abcdefghijklmnop0123"
GOOGLE = {"urls": ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"]}
CLOUDFLARE_ANSWER = {
    "iceServers": [
        {"urls": ["stun:stun.cloudflare.com:3478", "stun:stun.cloudflare.com:443"]},
        {
            "urls": [
                "turn:turn.cloudflare.com:3478?transport=udp",
                "turn:turn.cloudflare.com:3478?transport=tcp",
                "turns:turn.cloudflare.com:5349?transport=tcp",
                "turn:turn.cloudflare.com:80?transport=tcp",
                "turns:turn.cloudflare.com:443?transport=tcp",
            ],
            "username": "g0123456789abcdef",
            "credential": "s3cr3t-credential",
            "extra": "dropped",
        },
    ]
}


@pytest.fixture(autouse=True)
def fresh_state():
    proctoring_ice._cloudflare_cache.clear()
    proctoring_ice._reported_problems.clear()
    yield
    proctoring_ice._cloudflare_cache.clear()
    proctoring_ice._reported_problems.clear()


def configuration(environ, side="candidate", assessment_id=21, now=NOW, post=None):
    return proctoring_ice.ice_configuration(
        assessment_id, side, environ=environ, now=now, post=post
    )


def shared_secret_environ(**overrides):
    return {
        "PROCTORING_TURN_PROVIDER": "shared-secret",
        "PROCTORING_TURN_URLS": (
            "turn:turn.example.com:3478?transport=udp, turns:turn.example.com:5349?transport=tcp"
        ),
        "PROCTORING_TURN_SECRET": SECRET,
        **overrides,
    }


def cloudflare_environ(**overrides):
    return {
        "PROCTORING_TURN_PROVIDER": "cloudflare",
        "PROCTORING_TURN_KEY_ID": "0123456789abcdef0123456789abcdef",
        "PROCTORING_TURN_KEY_SECRET": "cf-token-value",
        "PROCTORING_STUN_URLS": "none",
        **overrides,
    }


class FakePost:
    def __init__(self, answer=CLOUDFLARE_ANSWER, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    def __call__(self, url, token, body):
        self.calls.append((url, token, body))
        if self.error:
            raise self.error
        return self.answer


def test_without_settings_the_app_keeps_google_stun_and_no_relay():
    answer = configuration({})

    assert answer == {
        "iceServers": [GOOGLE],
        "iceTransportPolicy": "all",
        "expiresAt": None,
        "relay": False,
    }
    assert proctoring_ice.relay_status({}) == "off"


@pytest.mark.parametrize("value", ["none", "", "  NONE "])
def test_stun_can_be_turned_off(value):
    assert configuration({"PROCTORING_STUN_URLS": value})["iceServers"] == []


def test_stun_urls_are_configurable():
    answer = configuration({"PROCTORING_STUN_URLS": "stun:turn.example.com:3478, stuns:[2001:db8::1]:5349"})

    assert answer["iceServers"] == [{"urls": ["stun:turn.example.com:3478", "stuns:[2001:db8::1]:5349"]}]


def test_shared_secret_credentials_match_coturn_rest_api():
    # Computed independently: printf '%s' "$username" | openssl dgst -sha1 -hmac "$secret" -binary | base64
    assert proctoring_ice.shared_secret_credentials(SECRET, "hiresense-candidate-21", 1_767_225_600) == (
        "1767225600:hiresense-candidate-21",
        "HgVWF0NeLvly93vBQzYdEtHEd3Y=",
    )


def test_shared_secret_relay_gets_expiring_credentials():
    answer = configuration(shared_secret_environ(), now=NOW)

    assert answer["relay"] is True
    assert answer["expiresAt"] == NOW + 18_000
    assert answer["iceServers"][0] == GOOGLE
    relay = answer["iceServers"][1]
    assert relay["urls"] == [
        "turn:turn.example.com:3478?transport=udp",
        "turns:turn.example.com:5349?transport=tcp",
    ]
    assert relay["username"] == f"{NOW + 18_000}:hiresense-candidate-21"
    assert relay["credential"] == proctoring_ice.shared_secret_credentials(
        SECRET, "hiresense-candidate-21", NOW + 18_000
    )[1]
    assert SECRET not in json.dumps(answer)
    assert proctoring_ice.relay_status(shared_secret_environ()) == "on"


def test_staff_and_candidates_get_different_usernames():
    candidate = configuration(shared_secret_environ(), side="candidate")["iceServers"][1]
    staff = configuration(shared_secret_environ(), side="staff")["iceServers"][1]

    assert candidate["username"].endswith(":hiresense-candidate-21")
    assert staff["username"].endswith(":hiresense-staff-21")


def test_ttl_and_relay_only_policy_are_configurable():
    answer = configuration(shared_secret_environ(
        PROCTORING_TURN_TTL_SECONDS="3600",
        PROCTORING_ICE_TRANSPORT_POLICY="relay",
    ))

    assert answer["expiresAt"] == NOW + 3_600
    assert answer["iceTransportPolicy"] == "relay"


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"PROCTORING_TURN_URLS": ""}, "PROCTORING_TURN_URLS is required"),
        ({"PROCTORING_TURN_URLS": "stun:turn.example.com:3478"}, "not turn: or turns: URLs"),
        ({"PROCTORING_TURN_URLS": "turn:turn.example.com:3478?transport=sctp"}, "not turn: or turns: URLs"),
        ({"PROCTORING_TURN_URLS": "https://turn.example.com"}, "not turn: or turns: URLs"),
        ({"PROCTORING_TURN_SECRET": "short"}, "at least 16 characters"),
        ({"PROCTORING_TURN_TTL_SECONDS": "60"}, "PROCTORING_TURN_TTL_SECONDS must be"),
        ({"PROCTORING_TURN_TTL_SECONDS": "200000"}, "PROCTORING_TURN_TTL_SECONDS must be"),
        ({"PROCTORING_TURN_TTL_SECONDS": "two hours"}, "PROCTORING_TURN_TTL_SECONDS must be"),
        ({"PROCTORING_TURN_PROVIDER": "twilio"}, "must be none, shared-secret or cloudflare"),
        ({"PROCTORING_ICE_TRANSPORT_POLICY": "private"}, "must be all or relay"),
        ({"PROCTORING_STUN_URLS": "turn:turn.example.com"}, "not stun: or stuns: URLs"),
    ],
)
def test_wrong_settings_turn_the_relay_off_and_say_why(caplog, overrides, problem):
    caplog.set_level(logging.ERROR, logger="proctoring_ice")
    environ = shared_secret_environ(**overrides)

    answer = configuration(environ)
    configuration(environ)

    assert answer["relay"] is False
    assert answer["expiresAt"] is None
    assert not any("credential" in server for server in answer["iceServers"])
    assert proctoring_ice.relay_status(environ) == "misconfigured"
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1, "the same problem is reported once per process"
    assert problem in errors[0].getMessage()
    assert SECRET not in caplog.text


def test_relay_only_without_a_relay_fails_closed():
    environ = {"PROCTORING_ICE_TRANSPORT_POLICY": "relay"}

    answer = configuration(environ)

    # The admin asked that no IP address ever reach the other side, so the
    # app keeps that promise even though video then cannot connect.
    assert answer["iceTransportPolicy"] == "relay"
    assert answer["relay"] is False
    assert proctoring_ice.relay_status(environ) == "misconfigured"


def test_startup_report_logs_wrong_settings(caplog):
    caplog.set_level(logging.ERROR, logger="proctoring_ice")

    proctoring_ice.report_settings_problems({})
    assert caplog.records == []

    proctoring_ice.report_settings_problems({"PROCTORING_TURN_PROVIDER": "cloudflare"})
    assert "PROCTORING_TURN_KEY_ID" in caplog.text


def test_unknown_side_is_a_programming_error():
    with pytest.raises(ValueError):
        configuration({}, side="admin")


def test_cloudflare_credentials_come_from_its_api():
    post = FakePost()

    answer = configuration(cloudflare_environ(), post=post)

    assert post.calls == [(
        "https://rtc.live.cloudflare.com/v1/turn/keys/0123456789abcdef0123456789abcdef"
        "/credentials/generate-ice-servers",
        "cf-token-value",
        {"ttl": 18_000, "customIdentifier": "hiresense-a21"},
    )]
    assert answer["relay"] is True
    assert answer["expiresAt"] == NOW + 18_000
    assert answer["iceServers"] == [
        CLOUDFLARE_ANSWER["iceServers"][0],
        {key: value for key, value in CLOUDFLARE_ANSWER["iceServers"][1].items() if key != "extra"},
    ]
    assert proctoring_ice.relay_status(cloudflare_environ()) == "on"


def test_cloudflare_credentials_are_reused_while_they_outlast_an_assessment():
    post = FakePost()
    environ = cloudflare_environ()

    first = configuration(environ, now=NOW, post=post)
    again = configuration(environ, now=NOW + 3_000, post=post)
    other_side = configuration(environ, side="staff", now=NOW + 3_000, post=post)
    later = configuration(environ, now=NOW + 3_001, post=post)

    assert again == first
    assert len(post.calls) == 3, "staff get their own; stale ones are replaced"
    assert other_side["expiresAt"] == NOW + 3_000 + 18_000
    assert later["expiresAt"] == NOW + 3_001 + 18_000


def test_cloudflare_older_answer_shape_is_accepted():
    old_shape = {"iceServers": {
        "urls": ["stun:stun.cloudflare.com:3478", "turn:turn.cloudflare.com:3478?transport=udp"],
        "username": "user",
        "credential": "pass",
    }}

    answer = configuration(cloudflare_environ(), post=FakePost(old_shape))

    assert answer["relay"] is True
    assert answer["iceServers"] == [old_shape["iceServers"]]


@pytest.mark.parametrize(
    "bad_answer",
    [
        None,
        [],
        {"iceServers": []},
        {"iceServers": ["turn:turn.cloudflare.com"]},
        {"iceServers": [{"urls": []}]},
        {"iceServers": [{"urls": ["https://turn.cloudflare.com"]}]},
        {"iceServers": [{"urls": ["turn:turn.cloudflare.com:3478"], "username": "user"}]},
        {"iceServers": [{"urls": ["stun:stun.cloudflare.com:3478"]}]},
    ],
)
def test_unusable_cloudflare_answers_leave_video_on_stun(caplog, bad_answer):
    caplog.set_level(logging.WARNING, logger="proctoring_ice")
    environ = cloudflare_environ(PROCTORING_STUN_URLS="stun:stun.example.com:3478")

    answer = configuration(environ, post=FakePost(bad_answer))

    assert answer == {
        "iceServers": [{"urls": ["stun:stun.example.com:3478"]}],
        "iceTransportPolicy": "all",
        "expiresAt": None,
        "relay": False,
    }
    assert "Cloudflare TURN credentials unavailable for assessment 21" in caplog.text
    assert proctoring_ice._cloudflare_cache == {}


def test_cloudflare_outage_is_retried_on_the_next_request():
    failing = FakePost(error=proctoring_ice.TurnUnavailable("Cloudflare answered HTTP 503"))
    assert configuration(cloudflare_environ(), post=failing)["relay"] is False

    assert configuration(cloudflare_environ(), post=FakePost())["relay"] is True


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"PROCTORING_TURN_KEY_ID": ""}, "PROCTORING_TURN_KEY_ID"),
        ({"PROCTORING_TURN_KEY_ID": "../../accounts"}, "PROCTORING_TURN_KEY_ID"),
        ({"PROCTORING_TURN_KEY_SECRET": ""}, "PROCTORING_TURN_KEY_SECRET"),
        ({"PROCTORING_TURN_KEY_SECRET": "two words"}, "PROCTORING_TURN_KEY_SECRET"),
    ],
)
def test_cloudflare_settings_are_checked_before_any_call(caplog, overrides, problem):
    post = FakePost()

    answer = configuration(cloudflare_environ(**overrides), post=post)

    assert post.calls == []
    assert answer["relay"] is False
    assert problem in caplog.text


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_post_json_sends_the_token_only_in_the_header(monkeypatch):
    seen = {}

    def urlopen(request, timeout):
        seen["request"] = request
        seen["timeout"] = timeout
        return _Response(json.dumps(CLOUDFLARE_ANSWER).encode())

    monkeypatch.setattr(proctoring_ice.urllib.request, "urlopen", urlopen)

    answer = proctoring_ice._post_json("https://rtc.example/generate", "tok", {"ttl": 600})

    request = seen["request"]
    assert answer == CLOUDFLARE_ANSWER
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer tok"
    assert json.loads(request.data) == {"ttl": 600}
    assert "tok" not in request.full_url
    assert seen["timeout"] == proctoring_ice.CLOUDFLARE_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (urllib.error.HTTPError("https://rtc.example", 401, "Unauthorized", {}, io.BytesIO(b"tok")), "HTTP 401"),
        (urllib.error.URLError("timed out"), "could not be reached"),
        (TimeoutError("timed out"), "could not be reached"),
    ],
)
def test_post_json_failures_name_no_secret(monkeypatch, failure, message):
    def urlopen(request, timeout):
        raise failure

    monkeypatch.setattr(proctoring_ice.urllib.request, "urlopen", urlopen)

    with pytest.raises(proctoring_ice.TurnUnavailable) as caught:
        proctoring_ice._post_json("https://rtc.example/generate", "tok", {"ttl": 600})
    assert message in str(caught.value)
    assert "tok" not in str(caught.value)


@pytest.mark.parametrize("body", [b"not json", b"{" + b" " * proctoring_ice.MAX_RESPONSE_BYTES + b"}"])
def test_post_json_rejects_unreadable_answers(monkeypatch, body):
    monkeypatch.setattr(
        proctoring_ice.urllib.request, "urlopen", lambda request, timeout: _Response(body)
    )

    with pytest.raises(proctoring_ice.TurnUnavailable):
        proctoring_ice._post_json("https://rtc.example/generate", "tok", {"ttl": 600})


def test_settings_repr_hides_secrets():
    settings = proctoring_ice.load_settings({
        **shared_secret_environ(),
        "PROCTORING_TURN_KEY_SECRET": "cf-token-value",
    })

    assert SECRET not in repr(settings)
    assert "cf-token-value" not in repr(settings)
