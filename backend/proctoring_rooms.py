"""Who is connected to which live proctoring session (issues #74 and #90).

A room is a plain dict:

    candidate   the candidate's socket id, or None
    viewers     {viewer id: socket id} of the staff who are watching
    identities  {who: socket id} of every authenticated socket, joined or not, so
                nobody holds two sockets for one assessment

``edit`` gives one caller at a time the room to change and forgets it once it is
empty; ``peek`` only reads it. ``MemoryRooms`` serves one worker. ``RedisRooms``
serves several: Socket.IO's own Redis manager carries the messages between them, and
this keeps the rooms.

A worker that dies cannot take its sockets out of the rooms. Every worker therefore
renews a short lease, and sockets of a worker without one are ignored.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import threading
import uuid

from shared_state import PREFIX

logger = logging.getLogger(__name__)

LEASE_SECONDS = 60
RENEW_SECONDS = 15
ROOM_SECONDS = 24 * 60 * 60
# Longest one change may hold a room, and longest another waits for it.
LOCK_SECONDS = 10


def empty_room() -> dict:
    return {"candidate": None, "viewers": {}, "identities": {}}


def _in_use(room: dict) -> bool:
    return bool(room["candidate"] or room["viewers"] or room["identities"])


def remove_socket(room: dict, sid: str) -> None:
    """Take a socket out of every part of the room."""
    if room["candidate"] == sid:
        room["candidate"] = None
    for part in ("viewers", "identities"):
        room[part] = {key: value for key, value in room[part].items() if value != sid}


class MemoryRooms:
    """Rooms of a server that runs one worker."""

    def __init__(self):
        self._lock = threading.Lock()
        self._rooms: dict[int, dict] = {}

    @contextlib.contextmanager
    def edit(self, assessment_id: int):
        with self._lock:
            room = self._rooms.get(assessment_id) or empty_room()
            yield room
            if _in_use(room):
                self._rooms[assessment_id] = room
            else:
                self._rooms.pop(assessment_id, None)

    def peek(self, assessment_id: int) -> dict:
        with self._lock:
            return copy.deepcopy(self._rooms.get(assessment_id) or empty_room())

    def forget_socket(self, assessment_id: int, sid: str) -> dict:
        """Take the socket out; return the room as it was just before."""
        with self.edit(assessment_id) as room:
            before = copy.deepcopy(room)
            remove_socket(room, sid)
        return before

    def clear(self) -> None:
        with self._lock:
            self._rooms.clear()


class RedisRooms:
    """Rooms that several workers share."""

    def __init__(self, client, on_lease_lost=None, start_renewing=True):
        self._redis = client
        self.worker = uuid.uuid4().hex
        self._on_lease_lost = on_lease_lost
        self._start_renewing = start_renewing
        self._start_lock = threading.Lock()
        self._started = False
        # Sockets that closed while Redis could not be reached.
        self._unforgotten: set[tuple[int, str]] = set()

    def _lease(self, worker: str) -> str:
        return f"{PREFIX}proctoring:worker:{worker}"

    @staticmethod
    def _key(assessment_id: int) -> str:
        return f"{PREFIX}proctoring:room:{assessment_id}"

    def _ensure_started(self) -> None:
        with self._start_lock:
            if self._started:
                return
            self._redis.set(self._lease(self.worker), "1", ex=LEASE_SECONDS)
            self._started = True
            if self._start_renewing:
                threading.Thread(
                    target=self._renew_forever, name="proctoring-lease", daemon=True
                ).start()

    def _renew_forever(self) -> None:
        pause = threading.Event()
        while not pause.wait(RENEW_SECONDS):
            try:
                self.renew()
            except Exception:
                logger.exception("[PROCTORING] Could not renew this worker's lease in Redis")

    def renew(self) -> None:
        """Keep this worker's sockets in their rooms; call it often."""
        before = self._redis.set(self._lease(self.worker), "1", ex=LEASE_SECONDS, get=True)
        for assessment_id, sid in list(self._unforgotten):
            self.forget_socket(assessment_id, sid)
        if before is None and self._on_lease_lost is not None:
            # The others dropped this worker's sockets, or Redis lost its data. The
            # pages connect and join again by themselves once their sockets close.
            logger.warning("[PROCTORING] The lease in Redis had ended; reconnecting live sessions")
            self._on_lease_lost()

    def _load(self, assessment_id: int) -> tuple[dict, dict]:
        """The room and {socket id: worker}, without the sockets of dead workers."""
        stored = self._redis.get(self._key(assessment_id))
        if stored is None:
            return empty_room(), {}
        stored = json.loads(stored)
        room, owners = stored["room"], stored["owners"]
        workers = sorted(set(owners.values()))
        alive = dict(zip(workers, self._redis.mget([self._lease(name) for name in workers])))
        for sid, worker in list(owners.items()):
            if alive[worker] is None:
                remove_socket(room, sid)
                del owners[sid]
        return room, owners

    @contextlib.contextmanager
    def edit(self, assessment_id: int):
        self._ensure_started()
        key = self._key(assessment_id)
        with self._redis.lock(f"{key}:lock", timeout=LOCK_SECONDS, blocking_timeout=LOCK_SECONDS):
            room, owners = self._load(assessment_id)
            yield room
            if not _in_use(room):
                self._redis.delete(key)
                return
            sids = {room["candidate"], *room["viewers"].values(), *room["identities"].values()}
            sids.discard(None)
            # Only the worker that serves a socket ever adds it.
            owners = {sid: owners.get(sid, self.worker) for sid in sids}
            self._redis.set(key, json.dumps({"room": room, "owners": owners}), ex=ROOM_SECONDS)

    def peek(self, assessment_id: int) -> dict:
        return self._load(assessment_id)[0]

    def forget_socket(self, assessment_id: int, sid: str) -> dict:
        """Take the socket out; return the room as it was just before."""
        self._unforgotten.add((assessment_id, sid))
        with self.edit(assessment_id) as room:
            before = copy.deepcopy(room)
            remove_socket(room, sid)
        self._unforgotten.discard((assessment_id, sid))
        return before
