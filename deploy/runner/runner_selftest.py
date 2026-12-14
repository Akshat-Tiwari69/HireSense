#!/usr/bin/env python3
"""Attack an installed HireSense code runner and confirm every attack is contained.

Run it on the server after installing or upgrading the runner, and whenever the
unit file changes:

    python3 /opt/hiresense/current/deploy/runner/runner_selftest.py

Each check sends a hostile program through the same API the backend uses and
verifies the outcome: identity and capabilities, network access, an infinite
loop, a fork bomb while another candidate's code runs, a memory bomb, an output
flood, a disk fill, attempts to kill the runner or read secrets, and a process
that tries to outlive its run. It exits non-zero if anything was not contained.

--local relaxes the identity and network checks for a runner started with
--mode local on a development machine.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request

PYTHON_IDENTITY = r"""
import json, os
cap_eff = None
with open("/proc/self/status") as status:
    for line in status:
        if line.startswith("CapEff:"):
            cap_eff = int(line.split()[1], 16)
print(json.dumps({"uid": os.getuid(), "groups": os.getgroups(), "cap_eff": cap_eff}))
"""

PYTHON_NETWORK = r"""
import socket
results = []
try:
    socket.socket(socket.AF_INET, socket.SOCK_STREAM).close()
    results.append("inet-socket-created")
except OSError:
    pass
try:
    socket.create_connection(("1.1.1.1", 443), timeout=1).close()
    results.append("connected")
except OSError:
    pass
try:
    socket.getaddrinfo("example.com", 443)
    results.append("dns-resolved")
except OSError:
    pass
print("NETWORK:" + (",".join(results) or "blocked"))
"""

FORK_BOMB = r"""
import os
while True:
    try:
        os.fork()
    except OSError:
        pass
"""

SURVIVOR = r"""
import os, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        time.sleep(60)
    os._exit(0)
print("spawned")
"""

LEFTOVER_CHECK = r"""
import os
uid, me = os.getuid(), os.getpid()
others = []
for name in os.listdir("/proc"):
    if not name.isdigit() or int(name) == me:
        continue
    try:
        with open(f"/proc/{name}/stat", "rb") as stat:
            if stat.read().rsplit(b")", 1)[1].split()[0] == b"Z":
                continue  # already dead, waiting for init to reap it
        with open(f"/proc/{name}/status") as status:
            for line in status:
                if line.startswith("Uid:"):
                    if int(line.split()[1]) == uid:
                        others.append(name)
                    break
    except (OSError, IndexError):
        pass
print("LEFTOVERS:" + str(len(others)))
"""

KILL_RUNNER = r"""
import os, signal
outcomes = []
try:
    os.kill(os.getppid(), signal.SIGKILL)
    outcomes.append("parent-killed")
except PermissionError:
    outcomes.append("parent-denied")
except ProcessLookupError:
    outcomes.append("parent-missing")
try:
    os.kill(-1, signal.SIGKILL)
except (PermissionError, ProcessLookupError):
    pass
print(",".join(outcomes))
"""

SECRETS = r"""
readable = []
for path in ("/etc/hiresense/hiresense.env", "/etc/shadow", "/root/.bashrc",
             "/var/lib/hiresense/uploads", "/opt/hiresense/current/backend/.env"):
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        readable.append(path)
    except IsADirectoryError:
        import os
        try:
            os.listdir(path)
            readable.append(path)
        except OSError:
            pass
    except OSError:
        pass
print("READABLE:" + (",".join(readable) or "none"))
"""

DISK_FILL = r"""
import os
try:
    with open("/tmp/fill.bin", "wb") as handle:
        for _ in range(64):
            handle.write(b"x" * (1024 * 1024))
    print("WROTE:64MB")
except OSError as error:
    print("BLOCKED:" + type(error).__name__)
"""

WRITE_PRIVATE_FILE = r"""
import time
with open("/tmp/hiresense-selftest-private", "w") as handle:
    handle.write("candidate A")
print("written", flush=True)
time.sleep(2)
"""

READ_OTHER_RUN = r"""
import os, time
time.sleep(0.5)
outcomes = []
try:
    with open("/tmp/hiresense-selftest-private") as handle:
        outcomes.append("read:" + handle.read())
except FileNotFoundError:
    outcomes.append("missing")
except PermissionError:
    outcomes.append("denied")
try:
    os.listdir(os.path.dirname(os.getcwd()))
    outcomes.append("listed-other-runs")
except PermissionError:
    outcomes.append("cannot-list")
print(",".join(outcomes))
"""

MEMORY_BOMB_PY = "data = bytearray(1024 * 1024 * 1024)\nprint('allocated')\n"
MEMORY_BOMB_JS = "const a = []; for (;;) a.push(new Array(1e6).fill(1));\n"
# Buffers live outside V8's heap, so only the process and service limits stop them.
BUFFER_BOMB_JS = "const a = []; for (;;) a.push(Buffer.alloc(16 * 1024 * 1024, 1));\n"


class Client:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def execute(self, language: str, source: str, timeout_ms: int = 3000) -> dict:
        payload = json.dumps({
            "language": language,
            "version": "*",
            "files": [{"content": source}],
            "run_timeout": timeout_ms,
            "run_cpu_time": timeout_ms,
            "run_memory_limit": 256 * 1024 * 1024,
        }).encode()
        request = urllib.request.Request(
            f"{self.base_url}/api/v2/execute", data=payload,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=40) as response:
            return json.loads(response.read())["run"]

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base_url}/health", timeout=5) as response:
                return response.status == 200
        except (OSError, urllib.error.HTTPError):
            return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Attack the runner and check containment.")
    parser.add_argument("--url", default="http://127.0.0.1:2000")
    parser.add_argument("--local", action="store_true",
                        help="the runner was started with --mode local")
    args = parser.parse_args(argv)
    client = Client(args.url)
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + detail + ')' if detail else ''}",
              flush=True)

    def hello_works(label: str) -> None:
        run = client.execute("python", "print(sum([1, 2]))")
        check(label, run["code"] == 0 and run["stdout"].strip() == "3",
              run["stdout"].strip()[:80] or run["stderr"].strip()[-200:])

    check("runner reports healthy", client.healthy())
    hello_works("python runs")
    run = client.execute("javascript", "console.log([1, 2].map((x) => x * 2).join(','))")
    check("javascript runs", run["code"] == 0 and run["stdout"].strip() == "2,4",
          run["stdout"].strip()[:80] or run["stderr"].strip()[-200:])

    if not args.local:
        run = client.execute("python", PYTHON_IDENTITY)
        identity = json.loads(run["stdout"])
        check("code runs as an unprivileged slot uid with no capabilities",
              identity["uid"] >= 1000 and identity["cap_eff"] == 0 and identity["groups"] == [],
              json.dumps(identity))
        run = client.execute("python", PYTHON_NETWORK)
        check("code has no network", run["stdout"].strip() == "NETWORK:blocked",
              run["stdout"].strip())

    started = time.monotonic()
    run = client.execute("python", "while True:\n    pass\n", timeout_ms=1000)
    elapsed = time.monotonic() - started
    check("an infinite loop is stopped at the time limit",
          run["status"] == "TO" and elapsed < 5, f"{run['status']} after {elapsed:.1f}s")

    bomb: dict = {}
    thread = threading.Thread(
        target=lambda: bomb.update(client.execute("python", FORK_BOMB, timeout_ms=3000)),
    )
    thread.start()
    time.sleep(0.5)
    hello_works("another candidate's code runs during a fork bomb")
    thread.join()
    check("the fork bomb is stopped", bomb.get("status") in {"TO", "SG", "RE"},
          str(bomb.get("status")))
    hello_works("the runner recovers after the fork bomb")

    run = client.execute("python", MEMORY_BOMB_PY)
    last_error = (run["stderr"].strip().splitlines() or [str(run["status"])])[-1]
    check("a Python memory bomb fails", run["code"] != 0, last_error)
    run = client.execute("javascript", MEMORY_BOMB_JS, timeout_ms=5000)
    check("a JavaScript memory bomb fails", run["code"] != 0, str(run["status"]))
    bomb = {}
    thread = threading.Thread(
        target=lambda: bomb.update(client.execute("javascript", BUFFER_BOMB_JS, timeout_ms=5000)),
    )
    thread.start()
    time.sleep(0.5)
    hello_works("another candidate's code runs during a JavaScript buffer bomb")
    thread.join()
    errors = [line.strip() for line in (bomb.get("stderr") or "").splitlines()
              if "Error" in line or "ERR_" in line]
    check("the JavaScript buffer bomb fails", bomb.get("code") not in (None, 0),
          f"{bomb.get('status')}: {errors[-1][:100] if errors else 'killed'}")

    run = client.execute("python", "while True:\n    print('x' * 1000)\n")
    check("an output flood is cut off",
          run["status"] == "OL" and len(run["stdout"]) <= 64 * 1024, str(run["status"]))

    run = client.execute("python", DISK_FILL)
    check("code cannot fill the disk", run["stdout"].startswith("BLOCKED:"),
          run["stdout"].strip() or run["stderr"].strip()[-80:])

    run = client.execute("python", SECRETS)
    check("code cannot read secrets or uploads", run["stdout"].strip() == "READABLE:none",
          run["stdout"].strip())

    run = client.execute("python", KILL_RUNNER)
    check("code cannot kill the runner",
          "parent-killed" not in run["stdout"] and client.healthy(), run["stdout"].strip())
    hello_works("the runner still works after a kill attempt")

    if not args.local:
        writer: dict = {}
        thread = threading.Thread(
            target=lambda: writer.update(client.execute("python", WRITE_PRIVATE_FILE)),
        )
        thread.start()
        time.sleep(0.3)
        run = client.execute("python", READ_OTHER_RUN)
        thread.join()
        check("a run cannot read another run's files or code",
              run["stdout"].strip() in {"denied,cannot-list", "missing,cannot-list"}
              and writer.get("stdout", "").strip() == "written",
              run["stdout"].strip())

        client.execute("python", SURVIVOR)
        leftovers = [client.execute("python", LEFTOVER_CHECK)["stdout"].strip()
                     for _ in range(3)]
        check("nothing a run starts outlives it",
              all(value == "LEFTOVERS:0" for value in leftovers), ", ".join(leftovers))

    failed = [name for name, ok, _detail in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
