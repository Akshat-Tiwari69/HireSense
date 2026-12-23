"""Regression tests for proctoring persistence, routes, and socket authorization."""

import base64

import psycopg2
import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

import assessment_db
import interviewee_monitoring
import proctor_routes
import proctoring_db
import websocket_server


class FakeCursor:
    def __init__(self, fetchone_values=(), fetchall_value=(), fail_on_execute=None):
        self.fetchone_values = list(fetchone_values)
        self.fetchall_value = list(fetchall_value)
        self.fail_on_execute = fail_on_execute
        self.executions = []
        self.closed = False

    def execute(self, query, params=None):
        self.executions.append((query, params))
        if self.fail_on_execute == len(self.executions):
            raise RuntimeError("database write failed")

    def fetchone(self):
        return self.fetchone_values.pop(0) if self.fetchone_values else None

    def fetchall(self):
        return self.fetchall_value

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self.fake_cursor = cursor
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self, *args, **kwargs):
        return self.fake_cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def _close_connection(connection):
    connection.close()


def _jwt_app():
    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        JWT_SECRET_KEY="test-proctor-secret-that-is-long-enough-for-sha256",
    )
    JWTManager(app)
    app.register_blueprint(proctor_routes.proctor_bp, url_prefix="/api/proctor")
    return app


def _token(app, role="proctor", user_id="7"):
    with app.app_context():
        return create_access_token(identity=user_id, additional_claims={"role": role})


def test_violation_write_and_aggregate_are_one_transaction(monkeypatch):
    cursor = FakeCursor(fetchone_values=[(9,), (41,), (3,)])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctoring_db, "get_connection", lambda: connection)
    monkeypatch.setattr(proctoring_db, "return_connection", _close_connection)

    violation_id, count = proctoring_db.record_proctoring_violation_with_count(
        9, "tab_switch", "Candidate changed tabs", "high"
    )

    assert (violation_id, count) == (41, 3)
    assert connection.committed is True
    assert connection.rolled_back is False
    assert connection.closed is True
    assert "FOR UPDATE" in cursor.executions[0][0]
    assert "INSERT INTO proctoring_violations" in cursor.executions[1][0]
    assert "UPDATE assessments" in cursor.executions[2][0]
    assert "SELECT COUNT(*)" in cursor.executions[2][0]


def test_violation_write_rolls_back_when_counter_update_fails(monkeypatch):
    cursor = FakeCursor(fetchone_values=[(9,), (41,)], fail_on_execute=3)
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctoring_db, "get_connection", lambda: connection)
    monkeypatch.setattr(proctoring_db, "return_connection", _close_connection)

    with pytest.raises(proctoring_db.DatabaseError):
        proctoring_db.record_proctoring_violation(9, "tab_switch", "Changed tabs")

    assert connection.committed is False
    assert connection.rolled_back is True
    assert connection.closed is True


def test_candidate_violation_endpoint_returns_atomic_count(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(interviewee_monitoring.interviewee_monitoring_bp, url_prefix="/api")
    monkeypatch.setattr(interviewee_monitoring, "verify_assessment_access_token", lambda token, aid: True)
    monkeypatch.setattr(
        interviewee_monitoring,
        "get_assessment_by_id",
        lambda aid: {"id": aid, "status": "in_progress"},
    )
    monkeypatch.setattr(
        interviewee_monitoring,
        "record_proctoring_violation_with_count",
        lambda **kwargs: (52, 6),
    )

    response = app.test_client().post(
        "/api/assessment/11/violation",
        headers={"X-Assessment-Token": "candidate-token"},
        json={"violation_type": "tab_switch", "severity": "high"},
    )

    assert response.status_code == 201
    assert response.get_json()["data"] == {
        "violation_id": 52,
        "total_violations": 6,
        "screenshot_saved": False,
    }


def test_candidate_violation_rejects_malformed_screenshot(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(interviewee_monitoring.interviewee_monitoring_bp, url_prefix="/api")
    monkeypatch.setattr(interviewee_monitoring, "verify_assessment_access_token", lambda token, aid: True)
    monkeypatch.setattr(
        interviewee_monitoring,
        "get_assessment_by_id",
        lambda aid: {"id": aid, "status": "in_progress"},
    )

    response = app.test_client().post(
        "/api/assessment/11/violation",
        headers={"X-Assessment-Token": "candidate-token"},
        json={"violation_type": "tab_switch", "screenshot": "not-base64!"},
    )

    assert response.status_code == 400
    assert "base64" in response.get_json()["message"]


def test_candidate_violation_rejects_base64_that_is_not_an_image():
    encoded = base64.b64encode(b"this is not an image").decode("ascii")

    with pytest.raises(ValueError, match="supported image"):
        interviewee_monitoring._decode_screenshot(encoded)


def test_screenshot_storage_enforces_per_assessment_count_quota(tmp_path, monkeypatch):
    violations = tmp_path / "violations"
    violations.mkdir()
    monkeypatch.setattr(
        interviewee_monitoring,
        "get_upload_subdirectory",
        lambda *_args, **_kwargs: violations,
    )
    for index in range(interviewee_monitoring.MAX_SCREENSHOTS_PER_ASSESSMENT):
        (violations / f"violation_11_{index}.jpg").write_bytes(b"existing")

    with pytest.raises(
        interviewee_monitoring.ScreenshotQuotaExceeded,
        match="quota",
    ):
        interviewee_monitoring._save_screenshot(11, b"\xff\xd8\xffimage", "jpg")


def test_time_sync_never_rewinds_server_elapsed_time(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(interviewee_monitoring.interviewee_monitoring_bp, url_prefix="/api")
    updates = []
    monkeypatch.setattr(interviewee_monitoring, "verify_assessment_access_token", lambda token, aid: True)
    monkeypatch.setattr(
        interviewee_monitoring,
        "get_assessment_by_id",
        lambda aid: {"id": aid, "status": "in_progress", "duration_seconds": 3_600},
    )
    monkeypatch.setattr(interviewee_monitoring, "get_assessment_time_elapsed", lambda aid: 120)
    monkeypatch.setattr(
        interviewee_monitoring,
        "update_assessment_time_elapsed",
        lambda aid, elapsed: updates.append((aid, elapsed)),
    )

    response = app.test_client().post(
        "/api/assessment/11/sync-time",
        headers={"X-Assessment-Token": "candidate-token"},
        json={"time_elapsed_seconds": 60},
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["server_elapsed_seconds"] == 120
    assert updates == []


def _completed_row(**overrides):
    row = {
        "id": 4,
        "technical_score": 28,
        "psychometric_score": 81,
        "is_technical_role": True,
        "mcq_assigned": 10,
        "mcq_answered": 2,
        "mcq_correct": 2,
        "coding_cases": 10,
        "coding_submissions": 1,
        "coding_passed": 4,
        "violation_count": 2,
        "proctoring_violations": 2,
    }
    row.update(overrides)
    return row


def _completed_list(monkeypatch, rows):
    app = _jwt_app()
    cursor = FakeCursor(fetchone_values=[(1,)], fetchall_value=rows)
    monkeypatch.setattr(proctor_routes, "page_ids", lambda *_a, **_k: ([4], len(rows)))
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        "/api/proctor/completed-assessments",
        headers={"Authorization": f"Bearer {_token(app)}"},
    )

    assert response.status_code == 200
    return response.get_json()["data"], cursor.executions[0][0]


def test_completed_assessments_score_sections_like_the_official_result(monkeypatch):
    rows, query = _completed_list(monkeypatch, [_completed_row()])

    # Two of ten questions answered, both correct: 20%, not 100%.
    assert rows[0]["mcq_score"] == 20.0
    assert rows[0]["mcq_answered"] == 2
    assert rows[0]["mcq_total"] == 10
    assert rows[0]["coding_score"] == 40.0
    assert rows[0]["coding_tests_passed"] == 4
    assert rows[0]["coding_tests_total"] == 10
    assert rows[0]["coding_submitted"] is True
    assert rows[0]["is_technical_role"] is True
    # The raw counts stay on the server.
    assert not {"mcq_assigned", "coding_cases", "coding_submissions"} & rows[0].keys()
    assert assessment_db.SECTION_COUNT_COLUMNS in query
    assert assessment_db.SECTION_COUNT_JOINS in query
    assert "FROM proctoring_violations" in query


def test_completed_assessments_leave_out_sections_that_were_not_assigned(monkeypatch):
    rows, _query = _completed_list(
        monkeypatch,
        [_completed_row(is_technical_role=False, coding_cases=0, coding_submissions=0)],
    )

    assert rows[0]["mcq_score"] == 20.0
    assert rows[0]["coding_score"] is None
    assert rows[0]["coding_tests_total"] is None
    assert rows[0]["is_technical_role"] is False


@pytest.mark.parametrize(
    "path",
    [
        "/api/proctor/active-assessments",
        "/api/proctor/scheduled-assessments",
    ],
)
def test_claim_queues_only_show_own_or_unassigned_assessments(monkeypatch, path):
    app = _jwt_app()
    cursor = FakeCursor(fetchone_values=[(0,)])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        path,
        headers={"Authorization": f"Bearer {_token(app, user_id='29')}"},
    )

    assert response.status_code == 200
    query, params = cursor.executions[0]
    assert "sa.proctor_id = %s OR sa.proctor_id IS NULL" in query
    assert 29 in params


def test_completed_assessments_only_show_current_proctors_history(monkeypatch):
    app = _jwt_app()
    cursor = FakeCursor(fetchone_values=[(0,)])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        "/api/proctor/completed-assessments",
        headers={"Authorization": f"Bearer {_token(app, user_id='29')}"},
    )

    assert response.status_code == 200
    query, params = cursor.executions[0]
    assert "sa.proctor_id = %s" in query
    assert params[0] == 29


def test_dashboard_counts_only_assigned_work_and_claimable_queue(monkeypatch):
    app = _jwt_app()
    cursor = FakeCursor(fetchone_values=[{}])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        "/api/proctor/dashboard-stats",
        headers={"Authorization": f"Bearer {_token(app, user_id='29')}"},
    )

    assert response.status_code == 200
    query, params = cursor.executions[0]
    assert query.count("sa.proctor_id = %s OR sa.proctor_id IS NULL") == 2
    assert query.count("sa.proctor_id = %s") == 4
    # Today's no-shows drop out of the scheduled count once their window passes.
    assert "sa.scheduled_time >= NOW() - make_interval(mins => %s)" in query
    today = proctor_routes.day_bounds()
    assert params == (29, *today, 30, 29, *today, 29, *today, 29)


@pytest.mark.parametrize(
    "path",
    [
        "/api/proctor/anomaly-detection",
        "/api/proctor/job-performance",
        "/api/proctor/violation-statistics",
    ],
)
def test_proctor_analytics_only_use_assigned_assessments(monkeypatch, path):
    app = _jwt_app()
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        path,
        headers={"Authorization": f"Bearer {_token(app, user_id='29')}"},
    )

    assert response.status_code == 200
    query, params = cursor.executions[0]
    assert "sa.proctor_id = %s" in query
    assert 29 in params


def test_quality_metrics_cannot_query_another_proctor(monkeypatch):
    app = _jwt_app()
    response = app.test_client().get(
        "/api/proctor/quality-metrics?proctor_id=8",
        headers={"Authorization": f"Bearer {_token(app, user_id='7')}"},
    )

    assert response.status_code == 403
    assert "own quality metrics" in response.get_json()["message"]


def test_quality_metrics_only_reads_canonical_violation_log(monkeypatch):
    app = _jwt_app()
    cursor = FakeCursor(fetchone_values=[{}])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        "/api/proctor/quality-metrics",
        headers={"Authorization": f"Bearer {_token(app)}"},
    )

    assert response.status_code == 200
    query = cursor.executions[0][0]
    assert "proctoring_violations" in query
    assert "proctoring_events" not in query


def test_shift_summary_uses_sargable_today_range(monkeypatch):
    app = _jwt_app()
    cursor = FakeCursor(fetchone_values=[{}])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        "/api/proctor/shift-summary?time_zone=Europe/London",
        headers={"Authorization": f"Bearer {_token(app)}"},
    )

    assert response.status_code == 200
    query, params = cursor.executions[0]
    assert "DATE(" not in query
    assert "sa.scheduled_time >= %s" in query
    assert "sa.scheduled_time < %s" in query
    assert params == (7, *proctor_routes.day_bounds("Europe/London"))


def test_violation_screenshot_requires_assignment_and_serves_private_file(
    monkeypatch, tmp_path
):
    app = _jwt_app()
    screenshot = tmp_path / "violations" / "proof.png"
    screenshot.parent.mkdir()
    screenshot.write_bytes(b"private-image")
    monkeypatch.setenv("UPLOAD_FOLDER", str(tmp_path))

    cursor = FakeCursor(
        fetchone_values=[{"screenshot_path": "/uploads/violations/proof.png"}]
    )
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().get(
        "/api/proctor/violations/12/screenshot",
        headers={"Authorization": f"Bearer {_token(app, user_id='7')}"},
    )

    assert response.status_code == 200
    assert response.data == b"private-image"
    assert cursor.executions[0][1] == (12, 7)
    assert "sa.proctor_id = %s" in cursor.executions[0][0]


def test_private_screenshot_routes_hide_storage_paths():
    rows = [{"id": 12, "screenshot_url": "/uploads/violations/proof.png"}]

    assert proctor_routes._private_screenshot_routes(rows) == [{
        "id": 12,
        "screenshot_url": "/api/proctor/violations/12/screenshot",
    }]


def test_assignment_conflict_rolls_back(monkeypatch):
    app = _jwt_app()
    cursor = FakeCursor(fetchone_values=[{"id": 13, "status": "scheduled", "proctor_id": 99}])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().post(
        "/api/proctor/assign-assessment",
        headers={"Authorization": f"Bearer {_token(app)}"},
        json={"scheduled_assessment_id": 13},
    )

    assert response.status_code == 409
    assert connection.committed is False
    assert connection.rolled_back is True
    assert connection.closed is True


def test_assignment_rejects_misnamed_assessment_identifier(monkeypatch):
    app = _jwt_app()
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)

    response = app.test_client().post(
        "/api/proctor/assign-assessment",
        headers={"Authorization": f"Bearer {_token(app)}"},
        json={"assessment_id": 13},
    )

    assert response.status_code == 400
    assert "scheduled_assessment_id" in response.get_json()["message"]
    assert cursor.executions == []


def test_database_errors_are_sanitized(monkeypatch):
    app = _jwt_app()
    monkeypatch.setattr(
        proctor_routes,
        "get_db",
        lambda: (_ for _ in ()).throw(psycopg2.OperationalError("secret hostname")),
    )

    response = app.test_client().get(
        "/api/proctor/dashboard-stats",
        headers={"Authorization": f"Bearer {_token(app)}"},
    )

    assert response.status_code == 503
    assert response.get_json()["message"] == "Proctoring data is temporarily unavailable"
    assert "secret hostname" not in response.get_data(as_text=True)


@pytest.mark.parametrize(
    ("user_id", "role", "expected"),
    [
        (7, "interviewer", True),
        (8, "interviewer", False),
        (9, "proctor", True),
        (10, "proctor", False),
        (99, "admin", True),
        (99, "super_admin", True),
        (7, "sector_admin", True),
        (7, "recruiter", True),
    ],
)
def test_websocket_staff_access_respects_assignment_and_explicit_admin_roles(
    monkeypatch, user_id, role, expected
):
    cursor = FakeCursor(fetchone_values=[(7, 9, 12, 12)])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(websocket_server, "get_connection", lambda: connection)
    monkeypatch.setattr(websocket_server, "return_connection", _close_connection)

    assert websocket_server._verify_staff_assessment_access(user_id, role, 21) is expected

    query, params = cursor.executions[0]
    compact_query = " ".join(query.split())
    assert "sa.id = a.scheduled_assessment_id" in compact_query
    assert "sa.assessment_id" not in compact_query
    assert params == (user_id, 21)
    assert connection.closed is True


@pytest.mark.parametrize("role", ["recruiter", "sector_admin"])
def test_websocket_sector_reviewers_cannot_cross_sector(monkeypatch, role):
    cursor = FakeCursor(fetchone_values=[(7, 9, 13, 12)])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(websocket_server, "get_connection", lambda: connection)
    monkeypatch.setattr(websocket_server, "return_connection", _close_connection)

    assert websocket_server._verify_staff_assessment_access(7, role, 21) is False


def test_websocket_rejects_staff_not_assigned_to_assessment(monkeypatch):
    websocket_server.rooms.clear()
    websocket_server.connections.clear()
    websocket_server.authenticated_sockets.clear()
    monkeypatch.setattr(websocket_server, "_verify_interviewer_jwt", lambda token: (7, "proctor"))
    monkeypatch.setattr(
        websocket_server,
        "_verify_staff_assessment_access",
        lambda user_id, role, assessment_id: False,
    )
    connected = websocket_server.connect(
        "socket-1",
        {},
        {"role": "staff", "assessment_id": 21, "token": "valid-jwt"},
    )

    assert connected is False
    assert websocket_server.connections == {}
    assert websocket_server.authenticated_sockets == {}


def test_websocket_handshake_rejects_anonymous_and_gives_the_newest_socket_the_place(monkeypatch):
    websocket_server.rooms.clear()
    websocket_server.connections.clear()
    websocket_server.authenticated_sockets.clear()
    monkeypatch.setattr(
        websocket_server,
        "_verify_candidate_token",
        lambda token, assessment_id: token == "valid-token" and assessment_id == 21,
    )

    assert websocket_server.connect("anonymous", {}, None) is False
    assert websocket_server.connect(
        "candidate-1",
        {},
        {
            "role": "candidate",
            "assessment_id": 21,
            "access_token": "valid-token",
        },
    ) is True
    assert websocket_server.connect(
        "candidate-duplicate",
        {},
        {
            "role": "candidate",
            "assessment_id": 21,
            "access_token": "valid-token",
        },
    ) is True
    assert websocket_server.rooms.peek(21)["identities"] == {"candidate": "candidate-duplicate"}


def _live_room(monkeypatch):
    """Assessment 21 with a candidate and two watching proctors, all joined."""
    emitted, closed = [], []
    websocket_server.rooms.clear()
    websocket_server.connections.clear()
    websocket_server.authenticated_sockets.clear()
    monkeypatch.setattr(websocket_server, "_verify_candidate_token", lambda *_args: True)
    monkeypatch.setattr(websocket_server, "_verify_interviewer_jwt", lambda token: (int(token), "proctor"))
    monkeypatch.setattr(websocket_server, "_verify_staff_assessment_access", lambda *_args: True)
    monkeypatch.setattr(websocket_server.sio, "enter_room", lambda *_args: None)
    monkeypatch.setattr(
        websocket_server.sio, "emit", lambda event, data=None, room=None: emitted.append((event, room, data))
    )
    monkeypatch.setattr(websocket_server.sio, "start_background_task", lambda task, *args: task(*args))
    monkeypatch.setattr(websocket_server.sio, "disconnect", lambda sid: (closed.append(sid), websocket_server.disconnect(sid)))
    _connect_candidate("candidate-1")
    for user in ("7", "8"):
        _connect_proctor(f"proctor-{user}", user)
    emitted.clear()
    return emitted, closed


def _connect_candidate(sid):
    assert websocket_server.connect(sid, {}, {"role": "candidate", "assessment_id": 21, "access_token": "t"}) is True
    websocket_server.join_as_candidate(sid, {"assessment_id": 21})


def _connect_proctor(sid, user):
    assert websocket_server.connect(sid, {}, {"role": "staff", "assessment_id": 21, "token": user}) is True
    websocket_server.join_as_interviewer(sid, {"assessment_id": 21})


def test_a_candidate_back_on_another_network_takes_over_from_the_dead_socket(monkeypatch):
    emitted, closed = _live_room(monkeypatch)

    _connect_candidate("candidate-2")

    room = websocket_server.rooms.peek(21)
    assert room["candidate"] == "candidate-2"
    assert room["identities"]["candidate"] == "candidate-2"
    assert closed == ["candidate-1"]
    assert "candidate-1" not in websocket_server.connections
    # Both proctors drop the old video first, then hear of the new one, once each.
    for sid in ("proctor-7", "proctor-8"):
        assert [event for event, to, _ in emitted if to == sid] == ["candidate_disconnected", "candidate_joined"]
    announced = {data["viewer"] for event, to, data in emitted if (event, to) == ("interviewer_joined", "candidate-2")}
    assert announced == set(room["viewers"])


def test_a_proctor_back_on_another_network_replaces_only_their_own_socket(monkeypatch):
    emitted, closed = _live_room(monkeypatch)
    old_viewer = next(v for v, sid in websocket_server.rooms.peek(21)["viewers"].items() if sid == "proctor-7")

    _connect_proctor("proctor-7b", "7")

    room = websocket_server.rooms.peek(21)
    assert sorted(room["viewers"].values()) == ["proctor-7b", "proctor-8"]
    assert room["candidate"] == "candidate-1"
    assert closed == ["proctor-7"]
    gone = [data["viewer"] for event, to, data in emitted if (event, to) == ("interviewer_disconnected", "candidate-1")]
    assert set(gone) == {old_viewer}


def test_the_watching_proctors_hear_that_the_assessment_ended(monkeypatch):
    emitted, _closed = _live_room(monkeypatch)

    websocket_server.announce_assessment_ended(21)
    websocket_server.announce_assessment_ended(99)

    assert sorted((event, to) for event, to, _ in emitted) == [
        ("assessment_ended", "proctor-7"), ("assessment_ended", "proctor-8"),
    ]


def test_candidate_socket_token_uses_forward_schedule_link(monkeypatch):
    cursor = FakeCursor(fetchone_values=[(1,)])
    connection = FakeConnection(cursor)
    monkeypatch.setattr(websocket_server, "get_connection", lambda: connection)
    monkeypatch.setattr(websocket_server, "return_connection", _close_connection)

    assert websocket_server._verify_candidate_token("candidate-token", 21) is True

    query, params = cursor.executions[0]
    assert "a.scheduled_assessment_id = sa.id" in " ".join(query.split())
    assert "sa.assessment_id" not in query
    assert "sa.access_token_hash = %s" in " ".join(query.split())
    assert params == (
        websocket_server.hash_assessment_token("candidate-token"),
        21,
    )
    assert connection.closed is True


def test_websocket_active_list_only_contains_joined_assessment(monkeypatch):
    emitted = []
    websocket_server.rooms.clear()
    websocket_server.connections.clear()
    for assessment_id, staff in ((21, "staff"), (22, "other-staff")):
        with websocket_server.rooms.edit(assessment_id) as room:
            room["candidate"] = f"candidate-{assessment_id}"
            room["viewers"][f"viewer-{assessment_id}"] = staff
    websocket_server.connections["staff"] = {
        "type": "interviewer",
        "assessment_id": 21,
        "user_id": 7,
        "role": "proctor",
    }
    monkeypatch.setattr(
        websocket_server.sio,
        "emit",
        lambda event, data, room=None: emitted.append((event, data, room)),
    )

    websocket_server.get_active_assessments("staff", {})

    assert emitted == [(
        "active_assessments",
        {
            "assessments": [{
                "assessment_id": 21,
                "has_candidate": True,
                "interviewer_count": 1,
            }]
        },
        "staff",
    )]


def test_websocket_offer_requires_candidate_role(monkeypatch):
    emitted = []
    websocket_server.rooms.clear()
    websocket_server.connections.clear()
    with websocket_server.rooms.edit(21) as room:
        room.update(candidate="candidate", viewers={"viewer": "staff"})
    websocket_server.connections["staff"] = {"type": "interviewer", "assessment_id": 21}
    monkeypatch.setattr(
        websocket_server.sio,
        "emit",
        lambda event, data, room=None: emitted.append((event, data, room)),
    )

    websocket_server.webrtc_offer("staff", {"assessment_id": 21, "offer": {"sdp": "..."}})

    assert emitted == [("error", {"message": "Not authorized for this assessment"}, "staff")]


def _event_log(monkeypatch, assessment_row, violations=(), verdict=None):
    app = _jwt_app()
    if assessment_row is not None:
        assessment_row = {"status": "completed", "decision_recorded": False, **assessment_row}
    cursor = FakeCursor(fetchone_values=[assessment_row], fetchall_value=list(violations))
    connection = FakeConnection(cursor)
    monkeypatch.setattr(proctor_routes, "get_db", lambda: connection)
    monkeypatch.setattr(proctor_routes, "return_connection", _close_connection)
    monkeypatch.setattr(proctor_routes, "load_verdict", lambda _assessment_id: verdict)

    response = app.test_client().get(
        "/api/proctor/assessments/4/violations",
        headers={"Authorization": f"Bearer {_token(app)}"},
    )
    return response, cursor


def test_event_log_shows_when_the_candidate_accepted_the_rules(monkeypatch):
    response, cursor = _event_log(
        monkeypatch,
        {"rules_accepted_at": "Mon, 14 Dec 2026 04:32:00 GMT", "rules_version": "2026-12-14"},
        [{"id": 12, "violation_type": "tab_hidden", "screenshot_url": None}],
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["rules_acceptance"] == {
        "accepted_at": "Mon, 14 Dec 2026 04:32:00 GMT",
        "rules_version": "2026-12-14",
    }
    assert body["data"][0]["violation_type"] == "tab_hidden"
    assert (body["assessment_status"], body["decision_recorded"], body["verdict"]) == (
        "completed", False, None,
    )
    assignment_query, params = cursor.executions[0]
    assert assessment_db.RULES_ACCEPTANCE_JOIN in assignment_query
    assert "sa.proctor_id = %s" in assignment_query
    assert params == (4, 7)


def test_event_log_says_no_acceptance_was_recorded_for_older_assessments(monkeypatch):
    response, _cursor = _event_log(
        monkeypatch, {"rules_accepted_at": None, "rules_version": None},
    )

    assert response.status_code == 200
    assert response.get_json()["rules_acceptance"] is None


def test_event_log_stays_private_to_the_assigned_proctor(monkeypatch):
    response, cursor = _event_log(monkeypatch, None)

    assert response.status_code == 404
    assert len(cursor.executions) == 1
