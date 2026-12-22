"""Hold many live proctored sessions open at once and time them (#90).

Every session is one candidate socket and one staff socket that exchange WebRTC
signalling once a second, as fast as real pages ever do while they connect. The
dashboards are used at the same time, and somebody logs in every second. Prints how
long signalling and API requests took, and fails if any session could not be served.

Start a backend first, on a database whose name ends in _ci or _test, with
TRUST_PROXY_HOPS=1 (the script gives every client its own address, so rate limits do
not get in the way). Then, from the repository root:
    DATABASE_URL=postgresql://... python database/load_test_proctoring.py
    ... --sessions 100 --seconds 60 --url http://127.0.0.1:5000

The sockets speak Socket.IO's own text protocol over simple-websocket, which the
backend already installs, so the script needs nothing else.
"""

import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.request

import psycopg2
import simple_websocket
from werkzeug.security import generate_password_hash

from load_test_lists import DOMAIN, seed

PASSWORD = "load-test-password-1"


class Socket:
    """One Socket.IO client: engine.io 4 packets on a WebSocket."""

    def __init__(self, url, auth):
        self.received = {}
        self.closed = False
        self._changed = threading.Condition()
        self._on_event = None
        self._ws = simple_websocket.Client(
            url.replace("http", "ws", 1) + "/socket.io/?EIO=4&transport=websocket"
        )
        # Send first: this client can hold back a packet that came with the handshake
        # until the next one arrives.
        self._ws.send("40" + json.dumps(auth))
        threading.Thread(target=self._read, daemon=True).start()
        self.wait("connected")

    def _read(self):
        try:
            while True:
                packet = self._ws.receive()
                if packet == "2":  # the server's heartbeat
                    self._ws.send("3")
                elif packet.startswith("40"):
                    self._store("connected", True)
                elif packet.startswith("44"):
                    self._store("refused", packet)
                elif packet.startswith("42"):
                    name, *data = json.loads(packet[2:])
                    if self._on_event and self._on_event(name, data[0] if data else None):
                        continue
                    self._store(name, data[0] if data else None)
        except simple_websocket.ConnectionClosed:
            self.closed = True
            self._store("closed", True)

    def _store(self, name, value):
        with self._changed:
            self.received[name] = value
            self._changed.notify_all()

    def wait(self, name, timeout=30):
        with self._changed:
            done = self._changed.wait_for(
                lambda: name in self.received or "refused" in self.received or self.closed, timeout
            )
            if not done or name not in self.received:
                raise RuntimeError(f"no {name!r} event; got {sorted(self.received)}")
            return self.received[name]

    def on_event(self, handler):
        self._on_event = handler

    def emit(self, name, data):
        self._ws.send("42" + json.dumps([name, data]))

    def close(self):
        self._ws.close()


def request(url, path, address, token=None, body=None):
    headers = {"X-Forwarded-For": address, "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    call = urllib.request.Request(
        url + path, headers=headers, data=None if body is None else json.dumps(body).encode()
    )
    with urllib.request.urlopen(call, timeout=60) as response:
        return json.load(response)


def prepare(database_url, sessions):
    """Fill the database if needed; return (assessment id, candidate token) pairs."""
    seed(database_url, max(1000, sessions * 20))
    with psycopg2.connect(database_url) as connection, connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO users (email, password_hash, role, name) VALUES (%s, %s, 'admin', 'Load Admin')
               ON CONFLICT (LOWER(email)) DO UPDATE SET password_hash = EXCLUDED.password_hash""",
            (f"proctoring-admin@{DOMAIN}", generate_password_hash(PASSWORD)),
        )
        # Restart their clocks, or the sweep would close them as abandoned.
        cursor.execute(
            """UPDATE assessments SET started_at = now() WHERE id IN (
                   SELECT id FROM assessments WHERE status = 'in_progress' ORDER BY id LIMIT %s)
               RETURNING id, candidate_id""",
            (sessions,),
        )
        # load_test_lists.py makes each candidate's own id their link token.
        rows = [(assessment, str(candidate)) for assessment, candidate in cursor.fetchall()]
    if len(rows) < sessions:
        sys.exit(f"Only {len(rows)} assessments are in progress; use a fresh database.")
    return rows


def report(name, values):
    values = sorted(values)
    if not values:
        sys.exit(f"No measurements of {name}")
    print(f"{name:28} {len(values):6} done   median {statistics.median(values):7.1f} ms   "
          f"95% under {values[int(len(values) * 0.95)]:7.1f} ms   slowest {values[-1]:7.1f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sessions", type=int, default=50)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--url", default="http://127.0.0.1:5000")
    options = parser.parse_args()
    rows = prepare(os.environ["DATABASE_URL"], options.sessions)
    login = {"email": f"proctoring-admin@{DOMAIN}", "password": PASSWORD}
    token = request(options.url, "/api/auth/login", "10.0.0.1", body=login)["data"]["access_token"]

    problems, opened, signalling, api, logins = [], [], [], [], []
    ready = threading.Barrier(options.sessions + 1)
    stop = threading.Event()

    def session(assessment_id, candidate_token):
        sockets = []
        try:
            started = time.perf_counter()
            candidate = Socket(options.url, {
                "role": "candidate", "assessment_id": assessment_id, "access_token": candidate_token,
            })
            sockets.append(candidate)
            candidate.emit("join_as_candidate", {"assessment_id": assessment_id})
            candidate.wait("joined")
            staff = Socket(options.url, {
                "role": "staff", "assessment_id": assessment_id, "token": token,
            })
            sockets.append(staff)
            staff.emit("join_as_interviewer", {"assessment_id": assessment_id})
            if staff.wait("joined")["candidate_present"] is not True:
                raise RuntimeError("the staff socket was told the candidate is absent")
            viewer = candidate.wait("interviewer_joined")["viewer"]
            opened.append((time.perf_counter() - started) * 1000)
            sent = 0
            got = []

            def arrived(name, data):
                if name != "ice_candidate":
                    return False
                delay = (time.perf_counter() - data["candidate"]["sent"]) * 1000
                got.append(delay)
                return True

            candidate.on_event(arrived)
            staff.on_event(arrived)
        except Exception as error:
            problems.append(f"session {assessment_id}: {error}")
            ready.wait()
            return
        ready.wait()
        while not stop.wait(1):
            message = {"assessment_id": assessment_id, "candidate": {"sent": time.perf_counter()}}
            try:
                candidate.emit("ice_candidate", {**message, "viewer": viewer, "target": "interviewer"})
                staff.emit("ice_candidate", {**message, "target": "candidate"})
            except simple_websocket.ConnectionClosed:
                problems.append(f"session {assessment_id}: the server closed a socket")
                return
            sent += 2
        time.sleep(2)
        if len(got) != sent:
            problems.append(f"session {assessment_id}: {sent - len(got)} of {sent} messages were lost")
        signalling.extend(got)
        for socket in sockets:
            socket.close()

    def repeat(times, pause, call):
        turn = 0
        while not stop.wait(pause):
            turn += 1
            started = time.perf_counter()
            try:
                call(turn)
            except Exception as error:
                problems.append(f"API: {error}")
            times.append((time.perf_counter() - started) * 1000)

    threads = [threading.Thread(target=session, args=row) for row in rows]
    for thread in threads:
        thread.start()
    ready.wait()
    print(f"{len(opened)} of {options.sessions} sessions open "
          f"({threading.active_count()} threads here); measuring for {options.seconds} s")
    paths = ("/api/admin/candidates", "/api/admin/email-logs", "/api/health/ready")
    helpers = [
        threading.Thread(target=repeat, args=(api, 0.1, lambda turn, n=n: request(
            options.url, paths[turn % len(paths)], f"10.{n + 1}.{turn // 250}.{turn % 250}", token)))
        for n in range(4)
    ]
    helpers.append(threading.Thread(target=repeat, args=(logins, 1, lambda turn: request(
        options.url, "/api/auth/login", f"10.9.{turn // 250}.{turn % 250}", body=login))))
    for thread in helpers:
        thread.start()
    time.sleep(options.seconds)
    stop.set()
    for thread in threads + helpers:
        thread.join()

    report("Open one session", opened)
    report("Signalling, one way", signalling)
    report("API request", api)
    report("Log in", logins)
    for problem in problems[:10]:
        print("Problem:", problem)
    if problems:
        sys.exit(f"{len(problems)} problem(s)")


if __name__ == "__main__":
    main()
