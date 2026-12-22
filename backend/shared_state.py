"""Redis, for what several server workers must agree on (issue #90).

Production runs one worker and needs no Redis: rate limits, live proctoring rooms
and code-runner turns are then kept in that worker's memory. With ``REDIS_URL`` set
they are kept in Redis instead, so several workers or hosts can serve the same people.
"""

from __future__ import annotations

import os
from functools import lru_cache

PREFIX = "hiresense:"


def redis_url() -> str | None:
    return os.environ.get("REDIS_URL", "").strip() or None


@lru_cache(maxsize=4)
def _client(url: str):
    import redis

    return redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        health_check_interval=30,
    )


def redis_client():
    """The shared Redis client, or None when ``REDIS_URL`` is not set."""
    url = redis_url()
    return _client(url) if url else None
