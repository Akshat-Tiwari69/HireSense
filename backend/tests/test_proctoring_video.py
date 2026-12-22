"""Signalling for live proctoring video: ICE servers, viewers and state logs (#74)."""

import logging

import pytest

import websocket_server as ws


class FakeCursor:
    def __init__(self, row):
        self.row = row
        self.executions = []

    def execute(self, query, params=None):
        self.executions.append((" ".join(query.split()), params))

    def fetchone(self):
        return self.row

    def close(self):
        pass


class FakeConnection:
    def __init__(self, cursor):
        self.fake_cursor = cursor
        self.returned = False

    def cursor(self):
        return self.fake_cursor


@pytest.fixture
def emitted(monkeypatch):
    for state in (ws.rooms, ws.connections, ws.authenticated_sockets):
        state.clear()
    sent = []
    monkeypatch.setattr(
        ws.sio, "emit", lambda event, data, room=None: sent.append((event, data, room))
    )
    monkeypatch.setattr(ws.sio, "enter_room", lambda sid, room: None)
    yield sent
    for state in (ws.rooms, ws.connections, ws.authenticated_sockets):
        state.clear()


def _authenticate_candidate(sid="candidate", assessment_id=21):
    ws.authenticated_sockets[sid] = {"type": "candidate", "assessment_id": assessment_id}


def _authenticate_staff(sid, user_id, assessment_id=21, role="proctor"):
    ws.authenticated_sockets[sid] = {
        "type": "interviewer",
        "assessment_id": assessment_id,
        "user_id": user_id,
        "role": role,
    }


def _room_with_two_viewers(emitted):
    _authenticate_staff("staff-a", 7)
    _authenticate_staff("staff-b", 8, role="admin")
    _authenticate_candidate()
    ws.join_as_interviewer("staff-a", {"assessment_id": 21})
    ws.join_as_interviewer("staff-b", {"assessment_id": 21})
    ws.join_as_candidate("candidate", {"assessment_id": 21})
    viewers = {
        sid: ws.connections[sid]["viewer"] for sid in ("staff-a", "staff-b")
    }
    emitted.clear()
    return viewers


def test_candidate_is_told_about_each_viewer_by_a_random_id(emitted):
    _authenticate_staff("staff-a", 7)
    _authenticate_staff("staff-b", 8, role="admin")
    _authenticate_candidate()
    ws.join_as_interviewer("staff-a", {"assessment_id": 21})
    ws.join_as_interviewer("staff-b", {"assessment_id": 21})

    ws.join_as_candidate("candidate", {"assessment_id": 21})

    viewer_a = ws.connections["staff-a"]["viewer"]
    viewer_b = ws.connections["staff-b"]["viewer"]
    assert viewer_a != viewer_b
    assert {viewer_a, viewer_b}.isdisjoint({"staff-a", "staff-b"})
    to_candidate = [(event, data) for event, data, room in emitted if room == "candidate"]
    assert ("interviewer_joined", {"viewer": viewer_a}) in to_candidate
    assert ("interviewer_joined", {"viewer": viewer_b}) in to_candidate


def test_a_viewer_joining_later_is_announced_to_the_candidate(emitted):
    _authenticate_candidate()
    ws.join_as_candidate("candidate", {"assessment_id": 21})
    _authenticate_staff("staff-a", 7)

    ws.join_as_interviewer("staff-a", {"assessment_id": 21})

    viewer = ws.connections["staff-a"]["viewer"]
    assert ("interviewer_joined", {"viewer": viewer}, "candidate") in emitted


def test_an_offer_goes_only_to_the_viewer_it_names(emitted):
    viewers = _room_with_two_viewers(emitted)

    ws.webrtc_offer("candidate", {
        "assessment_id": 21, "viewer": viewers["staff-b"], "offer": {"type": "offer"},
    })

    assert emitted == [(
        "webrtc_offer", {"assessment_id": 21, "offer": {"type": "offer"}}, "staff-b",
    )]


def test_an_offer_without_a_viewer_reaches_every_viewer_like_older_pages(emitted):
    _room_with_two_viewers(emitted)

    ws.webrtc_offer("candidate", {"assessment_id": 21, "offer": {"type": "offer"}})

    assert sorted(room for _event, _data, room in emitted) == ["staff-a", "staff-b"]


def test_an_offer_for_a_viewer_who_left_goes_nowhere(emitted):
    _room_with_two_viewers(emitted)

    ws.webrtc_offer("candidate", {"assessment_id": 21, "viewer": "gone", "offer": {}})

    assert emitted == []


@pytest.mark.parametrize("viewer", [7, "", "x" * 33, ["staff-a"]])
def test_malformed_viewer_ids_are_refused(emitted, viewer):
    _room_with_two_viewers(emitted)

    ws.webrtc_offer("candidate", {"assessment_id": 21, "viewer": viewer, "offer": {}})
    ws.ice_candidate("candidate", {"assessment_id": 21, "viewer": viewer, "candidate": {}})

    assert emitted == [
        ("error", {"message": "Invalid WebRTC offer"}, "candidate"),
        ("error", {"message": "Invalid ICE candidate"}, "candidate"),
    ]


def test_answers_and_candidates_from_a_viewer_carry_its_id(emitted):
    viewers = _room_with_two_viewers(emitted)

    ws.webrtc_answer("staff-a", {"assessment_id": 21, "answer": {"type": "answer"}})
    ws.ice_candidate("staff-a", {
        "assessment_id": 21, "candidate": {"candidate": "c1"}, "target": "candidate",
    })

    assert emitted == [
        ("webrtc_answer", {
            "assessment_id": 21, "viewer": viewers["staff-a"], "answer": {"type": "answer"},
        }, "candidate"),
        ("ice_candidate", {
            "assessment_id": 21, "candidate": {"candidate": "c1"}, "viewer": viewers["staff-a"],
        }, "candidate"),
    ]


def test_candidate_ice_goes_only_to_the_named_viewer(emitted):
    viewers = _room_with_two_viewers(emitted)

    ws.ice_candidate("candidate", {
        "assessment_id": 21, "viewer": viewers["staff-a"], "candidate": {"candidate": "c1"},
    })

    assert emitted == [(
        "ice_candidate", {"assessment_id": 21, "candidate": {"candidate": "c1"}}, "staff-a",
    )]


def test_candidate_hears_which_viewer_left(emitted):
    viewers = _room_with_two_viewers(emitted)

    ws.disconnect("staff-b")

    assert emitted == [(
        "interviewer_disconnected",
        {"assessment_id": 21, "viewer": viewers["staff-b"]},
        "candidate",
    )]


def test_staff_hear_that_the_candidate_left(emitted):
    _room_with_two_viewers(emitted)

    ws.disconnect("candidate")

    assert sorted(emitted, key=str) == [
        ("candidate_disconnected", {"assessment_id": 21}, "staff-a"),
        ("candidate_disconnected", {"assessment_id": 21}, "staff-b"),
    ]
    assert ws.rooms.peek(21)["candidate"] is None


def test_a_socket_joins_only_once(emitted):
    viewers = _room_with_two_viewers(emitted)

    ws.join_as_interviewer("staff-a", {"assessment_id": 21})
    ws.join_as_candidate("candidate", {"assessment_id": 21})

    assert [(event, room) for event, _data, room in emitted] == [("error", "staff-a"), ("error", "candidate")]
    assert set(ws.rooms.peek(21)["viewers"]) == set(viewers.values())


def test_ice_servers_go_to_a_candidate_whose_assessment_is_running(emitted, monkeypatch):
    calls = []
    _authenticate_candidate()
    monkeypatch.setattr(ws, "_assessment_is_live", lambda assessment_id: assessment_id == 21)
    monkeypatch.setattr(
        ws, "ice_configuration",
        lambda assessment_id, side: calls.append((assessment_id, side)) or {"iceServers": []},
    )

    assert ws.get_ice_servers("candidate", {"assessment_id": 21}) == {"iceServers": []}
    assert calls == [(21, "candidate")]


def test_ice_servers_go_to_staff_still_assigned(emitted, monkeypatch):
    checks = []
    _authenticate_staff("staff-a", 7)
    monkeypatch.setattr(
        ws, "_verify_staff_assessment_access",
        lambda user_id, role, assessment_id: checks.append((user_id, role, assessment_id)) or True,
    )
    monkeypatch.setattr(ws, "ice_configuration", lambda assessment_id, side: {"side": side})

    assert ws.get_ice_servers("staff-a", {"assessment_id": 21}) == {"side": "staff"}
    assert checks == [(7, "proctor", 21)]


def test_no_ice_servers_once_the_assessment_has_ended(emitted, monkeypatch):
    _authenticate_candidate()
    _authenticate_staff("staff-a", 7)
    monkeypatch.setattr(ws, "_assessment_is_live", lambda assessment_id: False)
    monkeypatch.setattr(ws, "_verify_staff_assessment_access", lambda *args: False)
    monkeypatch.setattr(ws, "ice_configuration", pytest.fail)

    expected = {"error": "This assessment is not in progress"}
    assert ws.get_ice_servers("candidate", {"assessment_id": 21}) == expected
    assert ws.get_ice_servers("staff-a", {"assessment_id": 21}) == expected


@pytest.mark.parametrize(
    ("sid", "data"),
    [
        ("stranger", {"assessment_id": 21}),
        ("candidate", {"assessment_id": 22}),
        ("candidate", {}),
        ("candidate", None),
        ("candidate", {"assessment_id": True}),
    ],
)
def test_ice_servers_need_this_sockets_assessment(emitted, monkeypatch, sid, data):
    _authenticate_candidate()
    monkeypatch.setattr(ws, "_assessment_is_live", pytest.fail)

    assert ws.get_ice_servers(sid, data) == {"error": "Not authorized for this assessment"}


def test_ice_server_requests_are_limited_per_socket(emitted, monkeypatch):
    clock = [1_000.0]
    _authenticate_candidate()
    monkeypatch.setattr(ws.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ws, "_assessment_is_live", lambda assessment_id: True)
    monkeypatch.setattr(ws, "ice_configuration", lambda assessment_id, side: {"ok": True})

    answers = [ws.get_ice_servers("candidate", {"assessment_id": 21}) for _ in range(11)]
    clock[0] += 60
    after_a_minute = ws.get_ice_servers("candidate", {"assessment_id": 21})

    assert answers[:10] == [{"ok": True}] * 10
    assert answers[10] == {"error": "Too many requests"}
    assert after_a_minute == {"ok": True}


def test_assessment_liveness_checks_both_statuses(monkeypatch):
    cursor = FakeCursor((1,))
    connection = FakeConnection(cursor)
    monkeypatch.setattr(ws, "get_connection", lambda: connection)
    monkeypatch.setattr(ws, "return_connection", lambda conn: setattr(conn, "returned", True))

    assert ws._assessment_is_live(21) is True

    query, params = cursor.executions[0]
    assert "sa.id = a.scheduled_assessment_id" in query
    assert "sa.status = 'in_progress'" in query
    assert "a.status IN ('started', 'in_progress')" in query
    assert params == (21,)
    assert connection.returned is True

    cursor.row = None
    assert ws._assessment_is_live(21) is False


def test_liveness_check_fails_closed_on_database_errors(monkeypatch):
    def unavailable():
        raise RuntimeError("database offline")

    monkeypatch.setattr(ws, "get_connection", unavailable)

    assert ws._assessment_is_live(21) is False


def test_video_failures_are_logged_as_proctoring_events(emitted, caplog):
    caplog.set_level(logging.INFO, logger="websocket_server")
    viewers = _room_with_two_viewers(emitted)
    viewer = viewers["staff-a"]

    ws.video_state("candidate", {"assessment_id": 21, "viewer": viewer, "state": "connecting"})
    ws.video_state("candidate", {"assessment_id": 21, "viewer": viewer, "state": "connecting"})
    ws.video_state("candidate", {"assessment_id": 21, "viewer": viewer, "state": "failed"})
    ws.video_state("staff-a", {"assessment_id": 21, "state": "connected", "route": "relay"})

    records = [record for record in caplog.records if getattr(record, "event", None) == "proctoring_video"]
    assert [(r.side, r.state, r.route, r.levelname) for r in records] == [
        ("candidate", "connecting", None, "INFO"),
        ("candidate", "failed", None, "WARNING"),
        ("staff", "connected", "relay", "INFO"),
    ]
    assert records[1].getMessage() == "Proctoring video failed for assessment 21 (candidate side)"
    assert records[2].getMessage() == "Proctoring video connected for assessment 21 (staff side, relay)"
    assert all(record.assessment_id == 21 for record in records)
    assert emitted == [], "a state report is only logged, never sent on"


@pytest.mark.parametrize(
    ("sid", "data"),
    [
        ("candidate", {"assessment_id": 21, "state": "exploded"}),
        ("candidate", {"assessment_id": 21, "state": "connected", "route": "satellite"}),
        ("candidate", {"assessment_id": 21, "state": "connected", "viewer": 5}),
        ("candidate", {"assessment_id": 22, "state": "connected"}),
        ("stranger", {"assessment_id": 21, "state": "connected"}),
        ("candidate", "connected"),
    ],
)
def test_bad_video_state_reports_are_ignored(emitted, caplog, sid, data):
    caplog.set_level(logging.INFO, logger="websocket_server")
    _room_with_two_viewers(emitted)

    ws.video_state(sid, data)

    assert not any(getattr(record, "event", None) == "proctoring_video" for record in caplog.records)


def test_video_state_logging_is_capped_per_socket(emitted, caplog):
    caplog.set_level(logging.INFO, logger="websocket_server")
    _room_with_two_viewers(emitted)

    for index in range(ws.MAX_VIDEO_REPORTS + 5):
        state = "connecting" if index % 2 else "closed"
        ws.video_state("staff-a", {"assessment_id": 21, "state": state})

    records = [record for record in caplog.records if getattr(record, "event", None) == "proctoring_video"]
    assert len(records) == ws.MAX_VIDEO_REPORTS
