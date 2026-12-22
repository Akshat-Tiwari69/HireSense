"""Rate-limiter response contract tests."""

import logging

from flask import Flask, abort

from rate_limiter import init_rate_limiting


def test_rate_limit_errors_are_json(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    test_app = Flask(__name__)

    @test_app.get("/limited")
    def limited():
        abort(429)

    init_rate_limiting(test_app)
    response = test_app.test_client().get("/limited")

    assert response.status_code == 429
    assert response.get_json() == {
        "status": "error",
        "message": "Too many requests. Please try again later.",
    }


def test_named_endpoint_limit_wraps_the_registered_view(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    test_app = Flask(__name__)
    test_app.add_url_rule(
        "/login",
        endpoint="auth.login",
        view_func=lambda: {"status": "ok"},
        methods=["POST"],
    )
    init_rate_limiting(test_app)

    client = test_app.test_client()
    statuses = [client.post("/login").status_code for _ in range(11)]

    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429


def test_coding_submission_limit_is_scoped_without_throttling_other_answers(
    monkeypatch,
):
    monkeypatch.delenv("REDIS_URL", raising=False)
    test_app = Flask(__name__)
    test_app.add_url_rule(
        "/assessment/<int:assessment_id>/submit-answer",
        endpoint="interviewee.interviewee_answers.submit_answer",
        view_func=lambda assessment_id: {"status": "ok", "assessment_id": assessment_id},
        methods=["POST"],
    )
    init_rate_limiting(test_app)
    client = test_app.test_client()
    token_a = {"X-Assessment-Token": "candidate-token-a"}

    coding_statuses = [
        client.post(
            "/assessment/7/submit-answer",
            headers=token_a,
            json={"type": "coding"},
        ).status_code
        for _ in range(7)
    ]

    assert coding_statuses[:6] == [200] * 6
    assert coding_statuses[6] == 429
    assert client.post(
        "/assessment/7/submit-answer",
        headers=token_a,
        json={"type": "mcq"},
    ).status_code == 200
    assert client.post(
        "/assessment/7/submit-answer",
        headers={"X-Assessment-Token": "candidate-token-b"},
        json={"type": "coding"},
    ).status_code == 200
    assert client.post(
        "/assessment/8/submit-answer",
        headers=token_a,
        json={"type": "coding"},
    ).status_code == 200


def test_screenshot_limit_is_token_scoped_without_throttling_plain_events(
    monkeypatch,
):
    monkeypatch.delenv("REDIS_URL", raising=False)
    test_app = Flask(__name__)
    test_app.add_url_rule(
        "/assessment/<int:assessment_id>/violation",
        endpoint="interviewee.interviewee_monitoring.report_violation",
        view_func=lambda assessment_id: {"status": "ok", "assessment_id": assessment_id},
        methods=["POST"],
    )
    init_rate_limiting(test_app)
    client = test_app.test_client()
    token_a = {"X-Assessment-Token": "candidate-token-a"}

    statuses = [
        client.post(
            "/assessment/7/violation",
            headers=token_a,
            json={"violation_type": "tab_hidden", "screenshot": "image-data"},
        ).status_code
        for _ in range(7)
    ]

    assert statuses[:6] == [200] * 6
    assert statuses[6] == 429
    assert client.post(
        "/assessment/7/violation",
        headers=token_a,
        json={"violation_type": "camera_interrupted"},
    ).status_code == 200
    assert client.post(
        "/assessment/7/violation",
        headers={"X-Assessment-Token": "candidate-token-b"},
        json={"violation_type": "tab_hidden", "screenshot": "image-data"},
    ).status_code == 200


def _run_code_app(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    test_app = Flask(__name__)
    test_app.add_url_rule(
        "/run-code",
        endpoint="interviewee.interviewee_answers.run_code",
        view_func=lambda: {"status": "ok"},
        methods=["POST"],
    )
    init_rate_limiting(test_app)
    return test_app.test_client()


def test_candidates_on_one_network_each_get_their_own_allowance(monkeypatch):
    """A lab of candidates shares one IP; one candidate's runs must not block the rest."""
    client = _run_code_app(monkeypatch)

    first = [
        client.post("/run-code", headers={"X-Assessment-Token": "candidate-a"}).status_code
        for _ in range(31)
    ]
    others = [
        client.post("/run-code", headers={"X-Assessment-Token": f"candidate-{n}"}).status_code
        for n in range(40)
    ]

    assert first[:30] == [200] * 30
    assert first[30] == 429
    assert others == [200] * 40


def test_made_up_tokens_still_hit_a_ceiling_per_ip(monkeypatch):
    client = _run_code_app(monkeypatch)

    statuses = [
        client.post("/run-code", headers={"X-Assessment-Token": f"made-up-{n}"}).status_code
        for n in range(301)
    ]

    assert statuses[:300] == [200] * 300
    assert statuses[300] == 429


def test_staff_routes_still_count_per_ip_whatever_token_is_sent(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    test_app = Flask(__name__)
    test_app.add_url_rule(
        "/login",
        endpoint="auth.login",
        view_func=lambda: {"status": "ok"},
        methods=["POST"],
    )
    init_rate_limiting(test_app)
    client = test_app.test_client()

    statuses = [
        client.post("/login", headers={"X-Assessment-Token": f"token-{n}"}).status_code
        for n in range(11)
    ]

    assert statuses[10] == 429


def test_limiter_initializes_with_redis_url(monkeypatch):
    """Constructing the limiter with a redis:// URL must not raise.

    Regression guard for issue #82: without the ``redis`` client package
    installed, the underlying ``limits`` library raises
    ``ConfigurationError`` at startup the moment ``REDIS_URL`` is set.
    """
    monkeypatch.setenv("REDIS_URL", "redis://:defaultpw@redis-host:6379/0")
    test_app = Flask(__name__)

    limiter = init_rate_limiting(test_app)

    assert limiter is not None


def test_requests_still_work_and_count_while_redis_is_down(monkeypatch):
    # Nothing listens on port 1, so every storage call fails at once.
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    test_app = Flask(__name__)
    test_app.add_url_rule(
        "/login", endpoint="auth.login", view_func=lambda: {"status": "ok"}, methods=["POST"]
    )
    init_rate_limiting(test_app)
    client = test_app.test_client()

    statuses = [client.post("/login").status_code for _ in range(11)]

    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429


def test_redis_url_query_string_secret_is_not_logged(monkeypatch, caplog):
    """The Redis URL's query string and userinfo must never reach the log."""
    secret_url = "redis://:defaultpw@redis-host:6379/0?password=supersecret"
    monkeypatch.setenv("REDIS_URL", secret_url)
    test_app = Flask(__name__)

    with caplog.at_level(logging.INFO):
        init_rate_limiting(test_app)

    logged = caplog.text
    assert "supersecret" not in logged
    assert "defaultpw" not in logged
    # The host is still surfaced for operations and debugging.
    assert "redis-host" in logged
