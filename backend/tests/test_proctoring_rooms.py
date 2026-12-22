"""Live proctoring rooms, in memory and shared through Redis (#90).

The Redis tests run when HIRESENSE_TEST_REDIS_URL names a Redis they may write to.
"""

import os
import threading
import uuid

import pytest

import code_runner_turns
from code_runner_turns import RunnerTurnBusy, runner_turn
from proctoring_rooms import MemoryRooms, RedisRooms, empty_room

REDIS_URL = os.environ.get("HIRESENSE_TEST_REDIS_URL")
needs_redis = pytest.mark.skipif(not REDIS_URL, reason="HIRESENSE_TEST_REDIS_URL is not set")


@pytest.fixture
def redis():
    import redis

    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    yield client
    client.close()


@pytest.fixture
def assessment_id():
    """A room of its own, so a reused Redis does not matter."""
    return uuid.uuid4().int % 10**9


@pytest.fixture(params=["memory", pytest.param("redis", marks=needs_redis)])
def rooms(request):
    if request.param == "memory":
        return MemoryRooms()
    return RedisRooms(request.getfixturevalue("redis"), start_renewing=False)


def _fill(rooms, assessment_id):
    with rooms.edit(assessment_id) as room:
        room["candidate"] = "c1"
        room["identities"] = {"candidate": "c1", "staff:7": "s1"}
        room["viewers"] = {"viewer-1": "s1"}


def test_a_room_keeps_its_sockets_and_disappears_with_the_last(rooms, assessment_id):
    _fill(rooms, assessment_id)

    before = rooms.forget_socket(assessment_id, "s1")

    assert before["viewers"] == {"viewer-1": "s1"}
    assert rooms.peek(assessment_id) == {
        "candidate": "c1", "viewers": {}, "identities": {"candidate": "c1"},
    }
    rooms.forget_socket(assessment_id, "c1")
    assert rooms.peek(assessment_id) == empty_room()


def test_a_refused_change_leaves_the_room_as_it_was(rooms, assessment_id):
    _fill(rooms, assessment_id)

    room = rooms.peek(assessment_id)
    room["candidate"] = "someone else"

    assert rooms.peek(assessment_id)["candidate"] == "c1"


def test_only_one_of_many_claims_wins(rooms, assessment_id):
    winners = []

    def claim(sid):
        with rooms.edit(assessment_id) as room:
            if "candidate" not in room["identities"]:
                room["identities"]["candidate"] = sid
                winners.append(sid)

    threads = [threading.Thread(target=claim, args=(f"s{n}",)) for n in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)

    assert len(winners) == 1
    assert rooms.peek(assessment_id)["identities"] == {"candidate": winners[0]}


@needs_redis
def test_two_workers_see_the_same_room(redis, assessment_id):
    first, second = (RedisRooms(redis, start_renewing=False) for _ in range(2))
    _fill(first, assessment_id)

    with second.edit(assessment_id) as room:
        assert room["candidate"] == "c1"
        room["viewers"]["viewer-2"] = "s2"

    assert first.peek(assessment_id)["viewers"] == {"viewer-1": "s1", "viewer-2": "s2"}


@needs_redis
def test_the_sockets_of_a_dead_worker_no_longer_count(redis, assessment_id):
    dead, alive = (RedisRooms(redis, start_renewing=False) for _ in range(2))
    _fill(dead, assessment_id)
    with alive.edit(assessment_id) as room:
        room["viewers"]["viewer-2"] = "s2"

    redis.delete(dead._lease(dead.worker))  # as when it is not renewed in time

    assert alive.peek(assessment_id) == {
        "candidate": None, "viewers": {"viewer-2": "s2"}, "identities": {},
    }
    # The candidate can connect again, to the other worker.
    with alive.edit(assessment_id) as room:
        assert "candidate" not in room["identities"]


@needs_redis
def test_a_worker_that_lost_its_lease_reconnects_its_sockets(redis, assessment_id):
    reconnected = []
    rooms = RedisRooms(redis, on_lease_lost=lambda: reconnected.append(True), start_renewing=False)
    _fill(rooms, assessment_id)

    rooms.renew()
    assert reconnected == []

    redis.delete(rooms._lease(rooms.worker))
    rooms.renew()
    assert reconnected == [True]
    rooms.renew()
    assert reconnected == [True]


@needs_redis
def test_a_socket_that_closed_during_an_outage_is_forgotten_later(redis, assessment_id, monkeypatch):
    rooms = RedisRooms(redis, start_renewing=False)
    _fill(rooms, assessment_id)

    def unreachable(*_args, **_kwargs):
        raise ConnectionError("Redis is down")

    with monkeypatch.context() as outage:
        outage.setattr(redis, "lock", unreachable)
        with pytest.raises(ConnectionError):
            rooms.forget_socket(assessment_id, "c1")

    rooms.renew()

    assert rooms.peek(assessment_id)["candidate"] is None


@needs_redis
def test_a_runner_turn_counts_in_every_worker(redis, monkeypatch):
    monkeypatch.setattr(code_runner_turns, "redis_client", lambda: redis)
    key = ("assessment", uuid.uuid4().hex)

    with runner_turn([key]):
        # Another worker has locks of its own, and the same Redis.
        with monkeypatch.context() as other_worker:
            other_worker.setattr(code_runner_turns, "_turns", {})
            with pytest.raises(RunnerTurnBusy):
                with runner_turn([key]):
                    pass

    with runner_turn([key]):
        pass


def test_runner_turns_go_on_without_redis(monkeypatch):
    class Unreachable:
        def lock(self, *_args, **_kwargs):
            raise ConnectionError("Redis is down")

    monkeypatch.setattr(code_runner_turns, "redis_client", Unreachable)

    with runner_turn([("assessment", 1)]):
        with pytest.raises(RunnerTurnBusy):
            with runner_turn([("assessment", 1)]):
                pass
