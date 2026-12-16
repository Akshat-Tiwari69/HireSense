"""One code-runner call at a time per candidate.

The production runner has two slots on a one-vCPU host. Without a turn per
candidate, one candidate could hold both slots (an infinite loop in every test
case, or many runs fired at once) and every other candidate's code would wait
behind it. With turns, a candidate holds at most one slot, so the other stays
free for everyone else.

The backend runs as one Gunicorn worker, so in-process locks cover every
request. Under Eventlet these are green locks and waiting never blocks the
worker.
"""

from __future__ import annotations

import contextlib
import threading
import time


class RunnerTurnBusy(RuntimeError):
    """The candidate already has code running."""


_guard = threading.Lock()
_turns: dict[tuple, list] = {}  # key -> [lock, number of requests using it]


@contextlib.contextmanager
def runner_turn(keys, wait_seconds: float = 0):
    """Hold the turn for every key, waiting up to ``wait_seconds`` for each.

    Raises RunnerTurnBusy if a turn stays taken. Keys are taken in a fixed
    order, so two requests that share several keys cannot deadlock.
    """
    ordered = sorted(set(keys))
    entries = []
    with _guard:
        for key in ordered:
            entry = _turns.setdefault(key, [threading.Lock(), 0])
            entry[1] += 1
            entries.append((key, entry))
    held = []
    try:
        deadline = time.monotonic() + max(wait_seconds, 0)
        for _key, entry in entries:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                acquired = entry[0].acquire(timeout=remaining)
            else:
                acquired = entry[0].acquire(blocking=False)
            if not acquired:
                raise RunnerTurnBusy("This candidate already has code running")
            held.append(entry[0])
        yield
    finally:
        for lock in reversed(held):
            lock.release()
        with _guard:
            for key, entry in entries:
                entry[1] -= 1
                if entry[1] == 0 and _turns.get(key) is entry:
                    del _turns[key]


def active_turns() -> int:
    """Return how many keys are in use (for tests and diagnostics)."""
    with _guard:
        return len(_turns)
