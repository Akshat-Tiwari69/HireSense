"""How gunicorn runs the backend. It reads this file by itself from its working directory.

Every request and every live proctoring socket has a thread of its own (#90).
"""

import os
import signal
import threading

from gunicorn.workers import SUPPORTED_WORKERS

# hiresense.service from before 1.1 still asks for "--worker-class eventlet" on the
# command line, which wins over this file. A deploy does not install the service file,
# so such a server gets threads under the old name until deploy/README.md is followed.
SUPPORTED_WORKERS["eventlet"] = SUPPORTED_WORKERS["gthread"]

worker_class = "gthread"
# Threads start when they are first needed. websocket_server.MAX_SOCKET_REQUESTS of them
# can be sockets.
threads = 256
worker_connections = 1000

# More than one worker needs REDIS_URL, for what they must share (shared_state.py).
workers = int(os.environ.get("WEB_CONCURRENCY") or 1)


def on_starting(server):
    if server.cfg.workers > 1 and not os.environ.get("REDIS_URL", "").strip():
        raise RuntimeError("Running more than one worker needs REDIS_URL (docs/DEPLOYMENT_GUIDE.md)")


def post_worker_init(worker):
    """Close the live sockets as soon as the worker is told to stop.

    Each one is a request that never ends, so a restart would otherwise wait for the
    whole graceful timeout. The pages connect to the next worker by themselves.
    """
    from websocket_server import close_all_sockets

    stop = signal.getsignal(signal.SIGTERM)

    def close_sockets_and_stop(signum, frame):
        threading.Thread(target=close_all_sockets, daemon=True).start()
        stop(signum, frame)

    signal.signal(signal.SIGTERM, close_sockets_and_stop)
