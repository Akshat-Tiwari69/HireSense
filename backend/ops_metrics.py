"""Facts the on-host monitor reads from GET /api/health/metrics.

The worker counts its own responses; the database supplies email and task
outcomes, so those survive a restart. Nothing here names a person: counts,
times and fixed error categories only.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone

WINDOW_SECONDS = 300
EMAIL_WINDOW_MINUTES = 30
# Failures that mean bad input (a mistyped address), not a delivery problem.
EMAIL_INPUT_ERRORS = (
    "invalid recipient email",
    "invalid email subject",
    "empty email body",
    "invalid assessment link",
    "invalid scheduled time",
)
_UNCOUNTED_PREFIX = "/api/health"


class RollingCount:
    """Events in the last ``window`` seconds, kept in ``bucket``-second slots."""

    def __init__(self, window: int = WINDOW_SECONDS, bucket: int = 10, clock=time.monotonic):
        self._window = window
        self._bucket = bucket
        self._clock = clock
        self._slots: deque[list] = deque()
        self._lock = threading.Lock()

    def _trim(self, now: float) -> None:
        while self._slots and self._slots[0][0] <= now - self._window:
            self._slots.popleft()

    def add(self, count: int = 1) -> None:
        now = self._clock()
        start = now - (now % self._bucket)
        with self._lock:
            self._trim(now)
            if self._slots and self._slots[-1][0] == start:
                self._slots[-1][1] += count
            else:
                self._slots.append([start, count])

    def total(self) -> int:
        now = self._clock()
        with self._lock:
            self._trim(now)
            return sum(count for _start, count in self._slots)


_started_at = datetime.now(timezone.utc)
_started_monotonic = time.monotonic()
_recent_requests = RollingCount()
_recent_server_errors = RollingCount()
_totals = {"requests": 0, "server_errors": 0}


def record_response(path: str, status: int) -> None:
    """Count one finished request; health checks are left out."""
    if isinstance(path, str) and path.startswith(_UNCOUNTED_PREFIX):
        return
    _totals["requests"] += 1
    _recent_requests.add()
    if status >= 500:
        _totals["server_errors"] += 1
        _recent_server_errors.add()


def request_counts() -> dict:
    return {
        "last_5_minutes": _recent_requests.total(),
        "server_errors_last_5_minutes": _recent_server_errors.total(),
        "total": _totals["requests"],
        "server_errors_total": _totals["server_errors"],
    }


def process_facts() -> dict:
    return {
        "started_at": _started_at,
        "uptime_seconds": int(time.monotonic() - _started_monotonic),
    }


def _seconds(value) -> int | None:
    return None if value is None else max(0, int(value))


def email_facts(cursor) -> dict:
    """Delivery failures (not bad input) in the last 30 minutes, and the latest one."""
    cursor.execute(
        """
        SELECT COUNT(*), MAX(sent_at),
               (ARRAY_AGG(error_message ORDER BY sent_at DESC))[1]
        FROM email_logs
        WHERE status = 'failed'
          AND sent_at > NOW() - make_interval(mins => %s)
          AND COALESCE(error_message, '') <> ALL(%s)
        """,
        (EMAIL_WINDOW_MINUTES, list(EMAIL_INPUT_ERRORS)),
    )
    failures, latest_at, latest = cursor.fetchone()
    return {
        "window_minutes": EMAIL_WINDOW_MINUTES,
        "delivery_failures": int(failures or 0),
        "latest_failure_at": latest_at,
        # The provider's error category, as email_service wrote it (no address).
        "latest_failure": (latest or "delivery failed")[:120] if failures else None,
    }


def task_facts(cursor, runner_on: bool) -> dict:
    """How long due work has waited, and when the runner last started any."""
    cursor.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE status = 'queued' AND run_after <= NOW()),
            EXTRACT(EPOCH FROM NOW() - MIN(run_after)
                    FILTER (WHERE status = 'queued' AND run_after <= NOW())),
            EXTRACT(EPOCH FROM NOW() - MAX(started_at)),
            COUNT(*) FILTER (WHERE status = 'failed'
                             AND finished_at > NOW() - INTERVAL '1 hour')
        FROM background_tasks
        """
    )
    due, oldest_due, since_last_start, failed = cursor.fetchone()
    return {
        "runner": "on" if runner_on else "off",
        "due": int(due or 0),
        "oldest_due_seconds": _seconds(oldest_due),
        "seconds_since_last_start": _seconds(since_last_start),
        "failed_last_hour": int(failed or 0),
    }
