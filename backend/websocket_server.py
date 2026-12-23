"""Authenticated WebRTC signalling for live assessment proctoring.

Each open socket holds one server thread (gunicorn.conf.py). A socket is served by
one worker, which keeps what only that socket needs (``authenticated_sockets``,
``connections``); who is in which room is in ``rooms``, which all workers share when
``REDIS_URL`` is set (proctoring_rooms.py).
"""

from __future__ import annotations

import contextlib
import copy
import functools
import logging
import secrets
import threading
import time

import socketio
from engineio.async_drivers._websocket_wsgi import SimpleWebSocketWSGI

from assessment_db import hash_assessment_token
from auth import session_id
from db_config import get_connection, return_connection
from permissions import SECTOR_SCOPED_ROLES, role_can
from proctoring_ice import ice_configuration
from proctoring_rooms import MemoryRooms, RedisRooms, remove_socket
from security_headers import configured_cors_origins
from shared_state import redis_client, redis_url
from user_db import get_session_user, user_auth_version


logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 256 * 1024
# Requests to /socket.io served at once, each on its own thread. The rest of the
# worker's threads (gunicorn.conf.py) stay free for the API however many sockets,
# signed in or not, are open.
MAX_SOCKET_REQUESTS = 192

_allowed_origins = configured_cors_origins()
sio = socketio.Server(
    cors_allowed_origins=_allowed_origins,
    async_mode="threading",
    max_http_buffer_size=MAX_MESSAGE_BYTES,
    logger=False,
    engineio_logger=False,
    # Each socket's events run in turn on its own thread, so an offer never overtakes
    # or trails the ICE candidates sent with it.
    async_handlers=False,
    # Carries events to sockets that another worker serves.
    client_manager=(
        socketio.RedisManager(redis_url(), channel="hiresense:socketio") if redis_url() else None
    ),
)
# Engine.IO checks the size of a message once it has all of it; the WebSocket itself
# must refuse a larger one while it arrives.
sio.eio._async = {
    **sio.eio._async,
    "websocket": functools.partial(SimpleWebSocketWSGI, max_message_size=MAX_MESSAGE_BYTES),
}


def close_all_sockets():
    """Close this worker's sockets; the pages connect again by themselves."""
    for socket in list(sio.eio.sockets.values()):
        with contextlib.suppress(Exception):
            socket.close(wait=False)


rooms = RedisRooms(redis_client(), on_lease_lost=close_all_sockets) if redis_url() else MemoryRooms()

# Sockets of this worker that joined their room:
# {sid: {'type': 'candidate'|'interviewer', 'assessment_id': int, ...}}
# Each interviewer also has a random 'viewer' id. The candidate's browser keeps
# one video connection per viewer and names it by that id, never by socket id.
connections = {}
# Every accepted socket is authenticated during the Socket.IO handshake. Keeping
# this separate from room membership bounds idle authenticated sockets too.
authenticated_sockets = {}
_state_lock = threading.Lock()

# Injected by app.py so handlers can decode staff JWTs in Flask context.
_flask_app = None

ICE_REQUESTS_PER_MINUTE = 10
VIDEO_STATES = frozenset({"connecting", "connected", "failed", "closed"})
VIDEO_ROUTES = frozenset({"direct", "relay"})
# State changes one socket may log, so a misbehaving page cannot flood the logs.
MAX_VIDEO_REPORTS = 60
MAX_VIEWER_ID_LENGTH = 32


def init_websocket_server(app):
    global _flask_app
    _flask_app = app


class SocketRequestLimit:
    """WSGI middleware that keeps sockets from taking every server thread."""

    def __init__(self, app, limit=MAX_SOCKET_REQUESTS, path="/socket.io/"):
        self._app = app
        self._path = path
        self._free = threading.BoundedSemaphore(limit)

    def __call__(self, environ, start_response):
        if not environ.get("PATH_INFO", "").startswith(self._path):
            return self._app(environ, start_response)
        if not self._free.acquire(blocking=False):
            logger.warning("[PROCTORING] Refused a socket: every place is taken")
            start_response("503 Service Unavailable", [("Content-Type", "text/plain"), ("Retry-After", "5")])
            return [b"Too many open connections"]
        try:
            # Both transports answer before they return, so nothing runs after this.
            return self._app(environ, start_response)
        finally:
            self._free.release()


def _positive_int(value):
    if isinstance(value, bool):
        return None
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _verify_candidate_token(access_token, assessment_id):
    """Verify that a candidate token belongs to this active assessment."""

    assessment_id = _positive_int(assessment_id)
    if assessment_id is None or not isinstance(access_token, str) or not access_token:
        return False

    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT 1
            FROM scheduled_assessments sa
                    JOIN assessments a ON a.scheduled_assessment_id = sa.id
            WHERE sa.access_token_hash = %s
              AND a.id = %s
              AND sa.status = 'in_progress'
              AND a.status IN ('started', 'in_progress')
        """, (hash_assessment_token(access_token), assessment_id))
        return cursor.fetchone() is not None
    except Exception:
        logger.exception("Candidate token verification failed for assessment %s", assessment_id)
        return False
    finally:
        if cursor is not None:
            with contextlib.suppress(Exception):
                cursor.close()
        if conn is not None:
            return_connection(conn)


def _assessment_is_live(assessment_id):
    """Whether the assessment is still running (its token was checked at connect)."""

    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT 1
            FROM assessments a
                    JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
            WHERE a.id = %s
              AND sa.status = 'in_progress'
              AND a.status IN ('started', 'in_progress')
        """, (assessment_id,))
        return cursor.fetchone() is not None
    except Exception:
        logger.exception("Assessment status check failed for assessment %s", assessment_id)
        return False
    finally:
        if cursor is not None:
            with contextlib.suppress(Exception):
                cursor.close()
        if conn is not None:
            return_connection(conn)


def _verify_interviewer_jwt(token):
    """Return ``(user_id, role)`` for an authenticated staff token."""

    if _flask_app is None or not isinstance(token, str) or not token:
        return None
    try:
        with _flask_app.app_context():
            from flask_jwt_extended import decode_token

            decoded = decode_token(token)
        role = decoded.get("role")
        user_id = _positive_int(decoded.get("sub"))
        if not role_can(role, "proctoring:watch") or user_id is None:
            return None
        user = get_session_user(user_id, session_id(decoded))
        if (
            not user
            or user.get("role") != role
            or decoded.get("user_auth_version") != user_auth_version(user)
            or (
                role in SECTOR_SCOPED_ROLES
                and user.get("sector_id") is None
            )
        ):
            return None
        return user_id, role
    except Exception:
        logger.warning("Proctoring JWT decode failed", exc_info=True)
        return None


def _verify_staff_assessment_access(user_id, role, assessment_id):
    """Require an active assessment assignment, except for system administrators."""

    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT sa.interviewer_id, sa.proctor_id, c.sector_id, staff.sector_id
            FROM assessments a
            JOIN scheduled_assessments sa ON sa.id = a.scheduled_assessment_id
            JOIN candidates c ON c.id = a.candidate_id
            JOIN users staff ON staff.id = %s
            WHERE a.id = %s
              AND a.status IN ('started', 'in_progress')
              AND sa.status = 'in_progress'
        """, (user_id, assessment_id))
        assignment = cursor.fetchone()
        if assignment is None:
            return False
        if role_can(role, "proctoring:watch_any"):
            return True
        if not role_can(role, "proctoring:watch"):
            return False
        if role_can(role, "candidates:review"):
            return assignment[0] == user_id and (
                role not in SECTOR_SCOPED_ROLES
                or (assignment[2] is not None and assignment[2] == assignment[3])
            )
        return assignment[1] == user_id
    except Exception:
        logger.exception("Staff access verification failed for assessment %s", assessment_id)
        return False
    finally:
        if cursor is not None:
            with contextlib.suppress(Exception):
                cursor.close()
        if conn is not None:
            return_connection(conn)


def _emit_error(sid, message):
    sio.emit("error", {"message": message}, room=sid)


def _socket_identity_key(identity):
    """Who a socket belongs to, within its assessment's room."""
    if identity.get("type") == "candidate":
        return "candidate"
    return f"staff:{identity.get('user_id')}"


@sio.event
def connect(sid, environ, auth=None):
    if not isinstance(auth, dict):
        return False
    assessment_id = _positive_int(auth.get("assessment_id"))
    if assessment_id is None:
        return False

    requested_role = auth.get("role")
    if requested_role == "candidate":
        access_token = auth.get("access_token")
        if not _verify_candidate_token(access_token, assessment_id):
            return False
        identity = {"type": "candidate", "assessment_id": assessment_id}
    elif requested_role == "staff":
        staff = _verify_interviewer_jwt(auth.get("token"))
        if staff is None:
            return False
        user_id, role = staff
        if not _verify_staff_assessment_access(user_id, role, assessment_id):
            return False
        identity = {
            "type": "interviewer",
            "assessment_id": assessment_id,
            "user_id": user_id,
            "role": role,
        }
    else:
        return False

    identity_key = _socket_identity_key(identity)
    try:
        with rooms.edit(assessment_id) as room:
            before = copy.deepcopy(room)
            replaced = room["identities"].get(identity_key)
            if replaced:
                remove_socket(room, replaced)
            room["identities"][identity_key] = sid
    except Exception:
        logger.exception("Could not open the proctoring room of assessment %s", assessment_id)
        return False
    with _state_lock:
        authenticated_sockets[sid] = identity
    if replaced:
        _retire_socket(assessment_id, before, replaced)
    logger.info("Proctoring socket connected: %s", sid)
    return True


def _retire_socket(assessment_id, room, sid):
    """Tell the others that a socket was replaced, then close it.

    After a network change the old connection can look open for most of a minute,
    so the newest socket of the same person takes its place at once. ``room`` is
    the room as it was with the old socket in it.
    """
    if room["candidate"] == sid:
        for viewer_sid in room["viewers"].values():
            sio.emit("candidate_disconnected", {"assessment_id": assessment_id}, room=viewer_sid)
    elif room["candidate"]:
        for viewer, viewer_sid in room["viewers"].items():
            if viewer_sid == sid:
                sio.emit("interviewer_disconnected", {
                    "assessment_id": assessment_id,
                    "viewer": viewer,
                }, room=room["candidate"])
    # Its network may be gone, and closing waits for the last messages to leave.
    sio.start_background_task(_close_socket, sid)


def _close_socket(sid):
    try:
        sio.disconnect(sid)
    except Exception:
        logger.warning("Could not close a replaced proctoring socket: %s", sid, exc_info=True)


def announce_assessment_ended(assessment_id):
    """Tell the staff who are watching that the candidate has submitted."""
    try:
        for viewer_sid in rooms.peek(assessment_id)["viewers"].values():
            sio.emit("assessment_ended", {"assessment_id": assessment_id}, room=viewer_sid)
    except Exception:
        # The submission is already saved; the monitor only misses its message.
        logger.exception("Could not announce the end of assessment %s", assessment_id)


@sio.event
def disconnect(sid):
    logger.info("Proctoring socket disconnected: %s", sid)
    with _state_lock:
        identity = authenticated_sockets.pop(sid, None)
        connection = connections.pop(sid, None)
    if identity is None:
        return
    assessment_id = identity["assessment_id"]
    try:
        room = rooms.forget_socket(assessment_id, sid)
    except Exception:
        # Tried again when this worker next renews its lease.
        logger.exception("Could not take a socket out of assessment %s", assessment_id)
        return
    if connection is None:
        return

    if connection["type"] == "candidate" and room["candidate"] == sid:
        for interviewer_sid in room["viewers"].values():
            sio.emit("candidate_disconnected", {"assessment_id": assessment_id}, room=interviewer_sid)
    elif connection["type"] == "interviewer" and room["candidate"]:
        sio.emit("interviewer_disconnected", {
            "assessment_id": assessment_id,
            "viewer": connection.get("viewer"),
        }, room=room["candidate"])


@sio.event
def join_as_candidate(sid, data):
    if not isinstance(data, dict):
        _emit_error(sid, "Invalid join payload")
        return
    assessment_id = _positive_int(data.get("assessment_id"))
    with _state_lock:
        authenticated = authenticated_sockets.get(sid, {})
    if (
        assessment_id is None
        or authenticated.get("type") != "candidate"
        or authenticated.get("assessment_id") != assessment_id
    ):
        _emit_error(sid, "Socket authentication required for this assessment")
        return

    with _state_lock:
        already_joined = sid in connections
        if not already_joined:
            connections[sid] = {"type": "candidate", "assessment_id": assessment_id}
    if already_joined:
        _emit_error(sid, "Socket has already joined a proctoring room")
        return
    with rooms.edit(assessment_id) as room:
        room["candidate"] = sid
        viewers = dict(room["viewers"])
    interviewer_sids = list(viewers.values())

    sio.enter_room(sid, f"assessment_{assessment_id}")
    for interviewer_sid in interviewer_sids:
        sio.emit("candidate_joined", {"assessment_id": assessment_id}, room=interviewer_sid)
    sio.emit("joined", {
        "assessment_id": assessment_id,
        "role": "candidate",
        "interviewers_present": bool(interviewer_sids),
    }, room=sid)
    for viewer in viewers:
        sio.emit("interviewer_joined", {"viewer": viewer}, room=sid)


@sio.event
def join_as_interviewer(sid, data):
    if not isinstance(data, dict):
        _emit_error(sid, "Invalid join payload")
        return
    assessment_id = _positive_int(data.get("assessment_id"))
    if assessment_id is None:
        _emit_error(sid, "Missing assessment_id")
        return
    with _state_lock:
        authenticated = authenticated_sockets.get(sid, {})
    if (
        authenticated.get("type") != "interviewer"
        or authenticated.get("assessment_id") != assessment_id
    ):
        _emit_error(sid, "Socket authentication required for this assessment")
        return
    user_id = authenticated["user_id"]
    role = authenticated["role"]

    viewer = secrets.token_urlsafe(12)
    with _state_lock:
        already_joined = sid in connections
        if not already_joined:
            connections[sid] = {
                "type": "interviewer",
                "assessment_id": assessment_id,
                "user_id": user_id,
                "role": role,
                "viewer": viewer,
            }
    if already_joined:
        _emit_error(sid, "Socket has already joined a proctoring room")
        return
    with rooms.edit(assessment_id) as room:
        room["viewers"][viewer] = sid
        candidate_sid = room["candidate"]

    sio.enter_room(sid, f"assessment_{assessment_id}")
    sio.emit("joined", {
        "assessment_id": assessment_id,
        "role": "interviewer",
        "candidate_present": candidate_sid is not None,
    }, room=sid)
    if candidate_sid:
        sio.emit("interviewer_joined", {"viewer": viewer}, room=candidate_sid)


def _viewer_sids(room, viewer):
    """Interviewer sockets an offer or ICE candidate from the candidate goes to.

    A page from before per-viewer connections sends no viewer, so it reaches
    every interviewer as it used to.
    """

    if viewer is None:
        return list(room["viewers"].values())
    return [room["viewers"][viewer]] if viewer in room["viewers"] else []


def _joined_room(sid, assessment_id):
    """This socket's connection and its room, or ``({}, None)`` if it is not in that room."""

    with _state_lock:
        connection = dict(connections.get(sid, {}))
    if assessment_id is None or connection.get("assessment_id") != assessment_id:
        return {}, None
    room = rooms.peek(assessment_id)
    if sid != room["candidate"] and sid not in room["viewers"].values():
        return {}, None
    return connection, room


def _viewer_id(data):
    """The viewer a candidate message names: None, or a string id (else invalid)."""

    viewer = data.get("viewer")
    if viewer is None:
        return None
    if isinstance(viewer, str) and 0 < len(viewer) <= MAX_VIEWER_ID_LENGTH:
        return viewer
    raise ValueError("invalid viewer")


@sio.event
def webrtc_offer(sid, data):
    if not isinstance(data, dict) or data.get("offer") is None:
        _emit_error(sid, "Invalid WebRTC offer")
        return
    try:
        viewer = _viewer_id(data)
    except ValueError:
        _emit_error(sid, "Invalid WebRTC offer")
        return
    assessment_id = _positive_int(data.get("assessment_id"))
    connection, room = _joined_room(sid, assessment_id)
    if connection.get("type") != "candidate":
        _emit_error(sid, "Not authorized for this assessment")
        return
    for interviewer_sid in _viewer_sids(room, viewer):
        sio.emit("webrtc_offer", {
            "assessment_id": assessment_id,
            "offer": data["offer"],
        }, room=interviewer_sid)


@sio.event
def webrtc_answer(sid, data):
    if not isinstance(data, dict) or data.get("answer") is None:
        _emit_error(sid, "Invalid WebRTC answer")
        return
    assessment_id = _positive_int(data.get("assessment_id"))
    connection, room = _joined_room(sid, assessment_id)
    if connection.get("type") != "interviewer":
        _emit_error(sid, "Not authorized for this assessment")
        return
    if room["candidate"]:
        sio.emit("webrtc_answer", {
            "assessment_id": assessment_id,
            "viewer": connection.get("viewer"),
            "answer": data["answer"],
        }, room=room["candidate"])


@sio.event
def ice_candidate(sid, data):
    if not isinstance(data, dict) or data.get("candidate") is None:
        _emit_error(sid, "Invalid ICE candidate")
        return
    try:
        viewer = _viewer_id(data)
    except ValueError:
        _emit_error(sid, "Invalid ICE candidate")
        return
    assessment_id = _positive_int(data.get("assessment_id"))
    target = data.get("target", "interviewer")
    payload = {"assessment_id": assessment_id, "candidate": data["candidate"]}
    connection, room = _joined_room(sid, assessment_id)
    if room is None:
        _emit_error(sid, "Not authorized for this assessment")
        return
    if target == "interviewer" and connection["type"] == "candidate":
        recipients = _viewer_sids(room, viewer)
    elif target == "candidate" and connection["type"] == "interviewer":
        recipients = [room["candidate"]] if room["candidate"] else []
        payload["viewer"] = connection.get("viewer")
    else:
        _emit_error(sid, "Invalid ICE routing target")
        return
    for recipient in recipients:
        sio.emit("ice_candidate", payload, room=recipient)


@sio.event
def get_ice_servers(sid, data):
    """Acknowledge with this socket's RTCPeerConnection settings.

    TURN credentials are made per request and expire, and only a socket that
    is still authorized for a running assessment gets them.
    """

    assessment_id = _positive_int(data.get("assessment_id")) if isinstance(data, dict) else None
    now = time.monotonic()
    with _state_lock:
        identity = authenticated_sockets.get(sid)
        if (
            identity is None
            or assessment_id is None
            or identity.get("assessment_id") != assessment_id
        ):
            return {"error": "Not authorized for this assessment"}
        window_started, count = identity.get("ice_requests", (now, 0))
        if now - window_started >= 60:
            window_started, count = now, 0
        if count >= ICE_REQUESTS_PER_MINUTE:
            return {"error": "Too many requests"}
        identity["ice_requests"] = (window_started, count + 1)
        identity = dict(identity)

    if identity.get("type") == "candidate":
        side = "candidate"
        allowed = _assessment_is_live(assessment_id)
    else:
        side = "staff"
        allowed = _verify_staff_assessment_access(
            identity.get("user_id"), identity.get("role"), assessment_id
        )
    if not allowed:
        return {"error": "This assessment is not in progress"}
    return ice_configuration(assessment_id, side)


@sio.event
def video_state(sid, data):
    """Log a change in one video connection, so failures leave a trace.

    A failure is a network problem, not something the candidate did, so it is
    kept in the logs and never recorded as a proctoring violation.
    """

    if not isinstance(data, dict):
        return
    assessment_id = _positive_int(data.get("assessment_id"))
    state = data.get("state")
    route = data.get("route")
    try:
        viewer = _viewer_id(data)
    except ValueError:
        return
    if state not in VIDEO_STATES or (route is not None and route not in VIDEO_ROUTES):
        return
    with _state_lock:
        connection = connections.get(sid)
        if connection is None or connection.get("assessment_id") != assessment_id:
            return
        reports = connection.setdefault("video_reports", {"count": 0, "last": {}})
        key = viewer if connection.get("type") == "candidate" else None
        if reports["count"] >= MAX_VIDEO_REPORTS or reports["last"].get(key) == (state, route):
            return
        reports["count"] += 1
        reports["last"][key] = (state, route)
        side = "candidate" if connection.get("type") == "candidate" else "staff"

    logger.log(
        logging.WARNING if state == "failed" else logging.INFO,
        "Proctoring video %s for assessment %s (%s side%s)",
        state,
        assessment_id,
        side,
        f", {route}" if route else "",
        extra={
            "event": "proctoring_video",
            "assessment_id": assessment_id,
            "side": side,
            "state": state,
            "route": route,
        },
    )


@sio.event
def get_active_assessments(sid, data):
    with _state_lock:
        assessment_id = connections.get(sid, {}).get("assessment_id")
    connection, room = _joined_room(sid, assessment_id)
    if connection.get("type") != "interviewer":
        _emit_error(sid, "Not authorized")
        return
    sio.emit("active_assessments", {"assessments": [{
        "assessment_id": assessment_id,
        "has_candidate": room["candidate"] is not None,
        "interviewer_count": len(room["viewers"]),
    }]}, room=sid)


def get_socketio_app():
    return sio
