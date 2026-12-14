#!/usr/bin/env python3
"""HireSense code runner: a small Piston-compatible sandbox for candidate code.

The backend runs candidate solutions through Piston's v2 API, but Piston has no
working runtimes on the ARM production host. This runner implements the part
of that API the backend uses, natively, with no container engine:

    POST /api/v2/execute     run one Python 3 or JavaScript (Node.js) program
    GET  /api/v2/runtimes    list the available languages and versions
    GET  /health             200 when the runner passed its self-test

Isolation has two layers.

1. The systemd unit (deploy/hiresense-runner.service) confines the runner and
   every process it starts: no network at all, a read-only system, no home
   directories or HireSense secrets, a small private /tmp, a system-call
   filter, and caps on CPU, memory and tasks for the whole service, so nothing
   a candidate runs can starve the API on the same host.
2. Each run executes under its own unprivileged uid from a small pool, with no
   capabilities and per-process limits on CPU time, memory, processes and
   threads, file size and open files, plus a wall-clock timeout. A run cannot
   signal, trace or read the runner or another run. When it ends, every
   process left under its uid is killed and its temporary files are removed.
   If a slot cannot be cleaned, the runner stops taking work and exits so
   systemd restarts it, which kills everything left in the service.

The runner refuses to start unless a self-test passes: both languages must run,
and in sandbox mode the program must have the pool uid, no capabilities and no
way to open a network socket. Local mode, for development and tests only, skips
the uid switch and the network check.

Standard library only; Python 3.10+. Needs prlimit and setpriv (util-linux).
"""

from __future__ import annotations

import argparse
import contextlib
import grp
import http.server
import ipaddress
import json
import logging
import math
import os
import pwd
import queue
import secrets
import select
import selectors
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass

LOG = logging.getLogger("hiresense-runner")

# Request limits. The backend sends one file of at most 120 KB.
MAX_REQUEST_BYTES = 512 * 1024
MAX_SOURCE_BYTES = 128 * 1024
MAX_STDIN_BYTES = 64 * 1024
MAX_ARGS = 16
MAX_ARG_BYTES = 1024

# Run limits. Requests may ask for less, never for more.
DEFAULT_TIMEOUT_MS = 3_000
MIN_TIMEOUT_MS = 100
MAX_TIMEOUT_MS = 10_000
DEFAULT_CPU_MS = 3_000
MAX_CPU_MS = 10_000
DEFAULT_MEMORY_BYTES = 256 * 1024 * 1024
MIN_MEMORY_BYTES = 64 * 1024 * 1024
MAX_MEMORY_BYTES = 512 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024  # per stream
MAX_TASKS = 32  # processes and threads under one run's uid; Node uses about 11
# V8 maps its whole JIT code range as writable memory when Node.js starts (512 MB
# on x86-64 in Node.js 24, 128 MB on ARM64). RLIMIT_DATA counts that although
# little of it is ever used, so JavaScript gets this allowance on top of its
# limit. Its heap is capped by --max-old-space-size, and all real memory by the
# service's MemoryMax=.
V8_RESERVATION_BYTES = 1024 * 1024 * 1024
MAX_OPEN_FILES = 128
MAX_FILE_BYTES = 1024 * 1024

SLOT_WAIT_SECONDS = 15
REQUEST_SOCKET_TIMEOUT = 15
EXIT_GRACE_SECONDS = 0.2  # after the program exits, leftovers may hold its pipes
POLL_SECONDS = 0.05
CLEANUP_ATTEMPTS = 3
EX_CONFIG = 78  # systemd's unit does not restart a runner that refused to start
EX_TEMPFAIL = 75

CHILD_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "HOME": "/tmp",
    "TMPDIR": "/tmp",
}

# Runs as the slot's uid after every run. kill(-1) signals every process the
# caller may signal, which for an unprivileged uid means its own processes and
# never the runner or other slots (different uids). The kernel sends it while
# holding the task list lock, and a process with SIGKILL pending cannot fork,
# so one pass ends even a fork bomb; the loop only confirms it. Then the files
# the slot left in the shared temporary directories are removed.
CLEANUP_PROGRAM = """
import os, shutil, signal, sys, time
uid, me = os.getuid(), os.getpid()

def leftovers():
    live = zombies = 0
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == me:
            continue
        try:
            with open(f"/proc/{name}/status") as status:
                owner = next(
                    int(line.split()[1]) for line in status if line.startswith("Uid:")
                )
            if owner != uid:
                continue
            with open(f"/proc/{name}/stat", "rb") as stat:
                state = stat.read().rsplit(b")", 1)[1].split()[0]
        except (OSError, IndexError, ValueError, StopIteration):
            continue
        if state == b"Z":
            zombies += 1
        else:
            live += 1
    return live, zombies

# Zombies wait for init to reap them; they hold no memory or CPU, but they
# count against the slot's process limit, so give init a moment.
deadline = time.monotonic() + 3
while True:
    for _ in range(2):
        try:
            os.kill(-1, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    live, zombies = leftovers()
    if not live and not zombies:
        break
    if time.monotonic() >= deadline:
        if live:
            sys.exit(3)
        break
    time.sleep(0.01)

for root in ("/tmp", "/dev/shm"):
    try:
        entries = list(os.scandir(root))
    except OSError:
        continue
    for entry in entries:
        try:
            if entry.stat(follow_symlinks=False).st_uid != uid:
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            else:
                os.unlink(entry.path)
        except FileNotFoundError:
            pass
        except OSError:
            sys.exit(4)
"""

KILL_PROGRAM = """
import os, signal
for _ in range(2):
    try:
        os.kill(-1, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
"""

PYTHON_PROBE = """
import json, os, socket, sys
cap_eff = -1
with open("/proc/self/status") as status:
    for line in status:
        if line.startswith("CapEff:"):
            cap_eff = int(line.split()[1], 16)
try:
    socket.socket(socket.AF_INET, socket.SOCK_STREAM).close()
    network = "open"
except OSError:
    network = "blocked"
print(json.dumps({
    "uid": os.getuid(), "gid": os.getgid(), "groups": os.getgroups(),
    "cap_eff": cap_eff, "network": network,
    "version": ".".join(map(str, sys.version_info[:3])),
}))
"""

NODE_PROBE = """
console.log(JSON.stringify({ uid: process.getuid(), version: process.versions.node }));
"""


class RequestError(ValueError):
    """The request is invalid; reported to the caller as HTTP 400."""


class RunnerBusy(RuntimeError):
    """Every slot stayed busy for too long; reported as HTTP 503."""


class RunnerUnavailable(RuntimeError):
    """The runner is restarting or unhealthy; reported as HTTP 503."""


class RunnerSetupError(RuntimeError):
    """The host is not configured safely; the runner refuses to start."""


@dataclass(frozen=True)
class Language:
    name: str
    aliases: tuple[str, ...]
    filename: str


LANGUAGES = {
    "python": Language("python", ("py", "py3", "python3"), "main.py"),
    "javascript": Language("javascript", ("js", "node", "nodejs", "node-js"), "main.js"),
}


@dataclass(frozen=True)
class RunRequest:
    language: Language
    source: bytes
    stdin: bytes = b""
    args: tuple[str, ...] = ()
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    cpu_ms: int = DEFAULT_CPU_MS
    memory_bytes: int = DEFAULT_MEMORY_BYTES


@dataclass(frozen=True)
class Config:
    mode: str = "sandbox"
    uid_base: int = 61000
    slots: int = 2
    work_dir: str = ""
    python: str = "/usr/bin/python3"
    node: str = "/usr/bin/node"
    prlimit: str = "/usr/bin/prlimit"
    setpriv: str = "/usr/bin/setpriv"
    choom: str | None = "/usr/bin/choom"
    require_no_network: bool = True

    @property
    def sandboxed(self) -> bool:
        return self.mode == "sandbox"

    @classmethod
    def from_env(cls, mode: str, environ=os.environ) -> Config:
        if mode not in {"sandbox", "local"}:
            raise RunnerSetupError(f"Unknown mode {mode!r}")

        def number(name, default, low, high):
            raw = environ.get(name, "").strip()
            try:
                value = int(raw) if raw else default
            except ValueError as error:
                raise RunnerSetupError(f"{name} must be an integer") from error
            if not low <= value <= high:
                raise RunnerSetupError(f"{name} must be between {low} and {high}")
            return value

        def tool(name, default):
            return environ.get(name, "").strip() or default

        choom = tool("RUNNER_CHOOM", "/usr/bin/choom")
        network = environ.get("RUNNER_REQUIRE_NO_NETWORK", "").strip().lower()
        return cls(
            mode=mode,
            uid_base=number("RUNNER_UID_BASE", 61000, 1000, 2**31 - 64),
            slots=number("RUNNER_SLOTS", 2, 1, 8),
            work_dir=environ.get("RUNTIME_DIRECTORY", "").split(":")[0]
            or environ.get("RUNNER_WORK_DIR", "").strip(),
            python=tool("RUNNER_PYTHON", "/usr/bin/python3"),
            node=tool("RUNNER_NODE", "/usr/bin/node"),
            prlimit=tool("RUNNER_PRLIMIT", "/usr/bin/prlimit"),
            setpriv=tool("RUNNER_SETPRIV", "/usr/bin/setpriv"),
            choom=choom if os.path.exists(choom) else None,
            require_no_network=(
                mode == "sandbox" and network not in {"0", "false", "no", "off"}
            ),
        )


def _clamp(value, default, low, high, name):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RequestError(f"{name} must be a number")
    if value <= 0:  # Piston uses -1 for "no limit"; this runner always limits.
        return default
    return int(min(max(value, low), high))


def resolve_language(name) -> Language:
    if not isinstance(name, str):
        raise RequestError("language is required")
    wanted = name.strip().lower()
    for language in LANGUAGES.values():
        if wanted == language.name or wanted in language.aliases:
            return language
    raise RequestError(f"{name} runtime is unknown")


def parse_request(body: bytes, versions: dict[str, str]) -> RunRequest:
    """Validate a Piston v2 execute request."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise RequestError("The request body must be JSON") from error
    if not isinstance(data, dict):
        raise RequestError("The request body must be a JSON object")

    language = resolve_language(data.get("language"))
    version = data.get("version", "*")
    installed = versions.get(language.name, "")
    if not isinstance(version, str) or not (
        version.strip() in {"*", ""}
        or installed == version.strip()
        or installed.startswith(version.strip() + ".")
    ):
        raise RequestError(f"{language.name}-{version} runtime is unknown")

    files = data.get("files")
    if not isinstance(files, list) or not files:
        raise RequestError("files must be a non-empty array")
    if len(files) != 1:
        raise RequestError("Only one file is supported")
    file = files[0]
    if not isinstance(file, dict) or not isinstance(file.get("content"), str):
        raise RequestError("Each file needs text content")
    if file.get("encoding", "utf8") not in {"utf8", "utf-8"}:
        raise RequestError("Only utf8 file content is supported")
    source = file["content"].encode("utf-8")
    if len(source) > MAX_SOURCE_BYTES:
        raise RequestError(f"Source code is limited to {MAX_SOURCE_BYTES} bytes")

    stdin = data.get("stdin", "")
    if stdin is None:
        stdin = ""
    if not isinstance(stdin, str):
        raise RequestError("stdin must be text")
    stdin_bytes = stdin.encode("utf-8")
    if len(stdin_bytes) > MAX_STDIN_BYTES:
        raise RequestError(f"stdin is limited to {MAX_STDIN_BYTES} bytes")

    args = data.get("args", [])
    if args is None:
        args = []
    if (
        not isinstance(args, list)
        or len(args) > MAX_ARGS
        or not all(
            isinstance(arg, str)
            and "\x00" not in arg
            and len(arg.encode("utf-8")) <= MAX_ARG_BYTES
            for arg in args
        )
    ):
        raise RequestError(
            f"args must be up to {MAX_ARGS} strings of {MAX_ARG_BYTES} bytes"
        )

    return RunRequest(
        language=language,
        source=source,
        stdin=stdin_bytes,
        args=tuple(args),
        timeout_ms=_clamp(
            data.get("run_timeout"), DEFAULT_TIMEOUT_MS, MIN_TIMEOUT_MS,
            MAX_TIMEOUT_MS, "run_timeout",
        ),
        cpu_ms=_clamp(
            data.get("run_cpu_time"), DEFAULT_CPU_MS, MIN_TIMEOUT_MS,
            MAX_CPU_MS, "run_cpu_time",
        ),
        memory_bytes=_clamp(
            data.get("run_memory_limit"), DEFAULT_MEMORY_BYTES, MIN_MEMORY_BYTES,
            MAX_MEMORY_BYTES, "run_memory_limit",
        ),
    )


def interpreter_command(config: Config, request: RunRequest, source_path: str) -> list[str]:
    if request.language.name == "python":
        # -I ignores PYTHON* variables and user site-packages; -u shows output
        # printed before a timeout.
        return [config.python, "-I", "-B", "-u", "-X", "utf8", source_path, *request.args]
    heap_mb = max(16, request.memory_bytes // (2 * 1024 * 1024))
    return [config.node, f"--max-old-space-size={heap_mb}", source_path, *request.args]


def drop_to_uid(config: Config, uid: int) -> list[str]:
    """setpriv prefix: become the slot uid with no groups and no capabilities."""
    return [
        config.setpriv,
        f"--reuid={uid}",
        f"--regid={uid}",
        "--clear-groups",
        "--inh-caps=-all",
        "--ambient-caps=-all",
        "--no-new-privs",
        "--",
    ]


def data_limit(request: RunRequest) -> int:
    """RLIMIT_DATA for a run: its memory limit, plus V8's code range for JavaScript."""
    if request.language.name == "javascript":
        return request.memory_bytes + V8_RESERVATION_BYTES
    return request.memory_bytes


def build_command(config: Config, uid: int, request: RunRequest, source_path: str) -> list[str]:
    cpu_seconds = max(1, math.ceil(request.cpu_ms / 1000))
    limits = [
        config.prlimit,
        f"--cpu={cpu_seconds}",
        # RLIMIT_DATA caps real allocations without breaking V8's large
        # address-space reservations, which an RLIMIT_AS of this size would.
        f"--data={data_limit(request)}",
        f"--fsize={MAX_FILE_BYTES}",
        f"--nofile={MAX_OPEN_FILES}",
        "--core=0",
    ]
    if config.sandboxed:
        # Per uid, so in sandbox mode it bounds this run alone (a fork bomb).
        limits.append(f"--nproc={MAX_TASKS}")
    command = [*limits, "--"]
    if config.choom:
        # If the service hits its memory cap, the kernel kills candidate code first.
        command += [config.choom, "-n", "1000", "--"]
    if config.sandboxed:
        command += drop_to_uid(config, uid)
    return command + interpreter_command(config, request, source_path)


def describe_exit(returncode: int, reason: str | None, timeout_ms: int):
    """Return Piston's (code, signal, status, message) for a finished run."""
    if returncode < 0:
        signum = -returncode
        code = 128 + signum
        try:
            signal_name = signal.Signals(signum).name
        except ValueError:
            signal_name = f"SIG{signum}"
    else:
        code = returncode
        signal_name = None

    if reason == "timeout":
        return code, signal_name, "TO", f"Time limit exceeded ({timeout_ms} ms)"
    if reason == "output":
        return code, signal_name, "OL", "Output limit exceeded"
    if signal_name == "SIGXCPU":
        return code, signal_name, "TO", "CPU time limit exceeded"
    if signal_name:
        return code, signal_name, "SG", f"Stopped by {signal_name} (a resource limit)"
    if code != 0:
        return code, None, "RE", None
    return code, None, None, None


def communicate(proc, stdin: bytes, deadline: float, limit: int = MAX_OUTPUT_BYTES):
    """Feed stdin and collect capped output until exit, overflow or deadline."""
    selector = selectors.DefaultSelector()
    output = {proc.stdout.fileno(): bytearray(), proc.stderr.fileno(): bytearray()}
    for stream in (proc.stdout, proc.stderr):
        os.set_blocking(stream.fileno(), False)
        selector.register(stream.fileno(), selectors.EVENT_READ)
    stdin_fd = proc.stdin.fileno()
    pending = memoryview(stdin)
    if pending:
        os.set_blocking(stdin_fd, False)
        selector.register(stdin_fd, selectors.EVENT_WRITE)
    else:
        proc.stdin.close()

    reason = None
    exited_at = None
    try:
        while reason is None:
            now = time.monotonic()
            if now >= deadline:
                reason = "timeout"
                break
            if proc.poll() is not None:
                exited_at = exited_at or now
                readers = [
                    key for key in selector.get_map().values()
                    if key.events & selectors.EVENT_READ
                ]
                if not readers or now - exited_at >= EXIT_GRACE_SECONDS:
                    break
            if not selector.get_map():
                time.sleep(min(POLL_SECONDS, deadline - now))
                continue
            for key, _events in selector.select(min(POLL_SECONDS, deadline - now)):
                fd = key.fd
                if fd == stdin_fd:
                    try:
                        written = os.write(fd, pending[:65536])
                        pending = pending[written:]
                    except BlockingIOError:
                        continue
                    except (BrokenPipeError, OSError):
                        pending = pending[:0]
                    if not pending:
                        selector.unregister(fd)
                        proc.stdin.close()
                    continue
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(fd)
                    continue
                buffer = output[fd]
                room = limit - len(buffer)
                buffer += chunk[:max(room, 0)]
                if len(chunk) > room:
                    reason = "output"
                    break
    finally:
        selector.close()
        if not proc.stdin.closed:
            with contextlib.suppress(OSError):
                proc.stdin.close()
    return (
        bytes(output[proc.stdout.fileno()]),
        bytes(output[proc.stderr.fileno()]),
        reason,
    )


class Runner:
    def __init__(self, config: Config):
        self.config = config
        self.versions: dict[str, str] = {}
        self.healthy = False
        self._free: queue.Queue[int] = queue.Queue()
        self._lock = threading.Lock()
        self._in_flight = 0
        self._draining = False
        self.work_dir = config.work_dir
        self._owns_work_dir = False

    # ------------------------------------------------------------ setup
    @property
    def uids(self) -> list[int]:
        return [self.config.uid_base + index for index in range(self.config.slots)]

    def start(self) -> None:
        """Check the host, then prove the sandbox works before taking requests."""
        self._preflight()
        self._prepare_work_dir()
        for uid in self.uids:
            if self.config.sandboxed and not self._clean_slot(uid):
                raise RunnerSetupError(f"Slot uid {uid} could not be cleaned")
            self._free.put(uid)
        self._self_test()
        self.healthy = True

    def _preflight(self) -> None:
        config = self.config
        for path in [config.prlimit, config.python, config.node] + (
            [config.setpriv] if config.sandboxed else []
        ):
            if not (os.path.isfile(path) and os.access(path, os.X_OK)):
                raise RunnerSetupError(f"Required program {path} is missing")
        if not config.sandboxed:
            LOG.warning("LOCAL MODE: code runs as this user without isolation. Development only.")
            return
        if os.geteuid() == 0:
            raise RunnerSetupError(
                "Refusing to run as root; run as the hiresense-runner service user"
            )
        for uid in self.uids:
            # Each slot runs as uid N and gid N, so neither may belong to anyone.
            for kind, lookup in (("account", pwd.getpwuid), ("group", grp.getgrgid)):
                try:
                    owner = lookup(uid)[0]
                except KeyError:
                    continue
                raise RunnerSetupError(
                    f"Slot id {uid} belongs to {kind} {owner!r}; choose another RUNNER_UID_BASE"
                )
        if os.geteuid() in self.uids:
            raise RunnerSetupError("The runner's own uid overlaps the slot uids")
        if not config.choom:
            LOG.warning("choom is missing; candidate code is not preferred by the OOM killer")

    def _prepare_work_dir(self) -> None:
        if not self.work_dir:
            if self.config.sandboxed:
                raise RunnerSetupError(
                    "No work directory; systemd's RuntimeDirectory= provides one"
                )
            self.work_dir = tempfile.mkdtemp(prefix="hiresense-runner-")
            self._owns_work_dir = True
        work_dir = self.work_dir
        os.makedirs(work_dir, exist_ok=True)
        info = os.stat(work_dir)
        if info.st_uid != os.geteuid():
            raise RunnerSetupError(f"{work_dir} must be owned by the runner user")
        # Slots may traverse to their own run directory but cannot list others.
        os.chmod(work_dir, 0o711)
        for entry in os.scandir(work_dir):
            shutil.rmtree(entry.path, ignore_errors=True)

    def _self_test(self) -> None:
        uid = self.uids[0]
        python = self._probe(uid, "python", PYTHON_PROBE)
        node = self._probe(uid, "javascript", NODE_PROBE)
        self.versions = {"python": python["version"], "javascript": node["version"]}
        if self.config.sandboxed:
            if python["uid"] != uid or python["gid"] != uid or node["uid"] != uid:
                raise RunnerSetupError("Sandboxed code did not run as the slot uid")
            if python["groups"] not in ([], [uid]):
                raise RunnerSetupError("Sandboxed code kept supplementary groups")
            if python["cap_eff"] != 0:
                raise RunnerSetupError("Sandboxed code kept Linux capabilities")
        if self.config.require_no_network and python["network"] != "blocked":
            raise RunnerSetupError(
                "Sandboxed code can open network sockets; install the hardened "
                "systemd unit (PrivateNetwork=, RestrictAddressFamilies=)"
            )
        LOG.info(
            "Self-test passed (%s mode): Python %s, Node.js %s, %s slot(s)",
            self.config.mode, self.versions["python"], self.versions["javascript"],
            self.config.slots,
        )

    def _probe(self, uid: int, language: str, program: str) -> dict:
        request = RunRequest(LANGUAGES[language], program.encode("utf-8"), timeout_ms=10_000)
        result = self.run(uid, request)["run"]
        if self.config.sandboxed and not self._clean_slot(uid):
            raise RunnerSetupError(f"Slot uid {uid} could not be cleaned after the self-test")
        if result["code"] != 0:
            raise RunnerSetupError(
                f"{language} self-test failed: {result['message'] or result['stderr'][-500:]}"
            )
        try:
            return json.loads(result["stdout"].strip().splitlines()[-1])
        except (ValueError, IndexError) as error:
            raise RunnerSetupError(f"{language} self-test printed unexpected output") from error

    # ------------------------------------------------------------ slots
    @contextlib.contextmanager
    def slot(self, wait: float | None = None):
        wait = SLOT_WAIT_SECONDS if wait is None else wait
        with self._lock:
            if self._draining or not self.healthy:
                raise RunnerUnavailable("The runner is restarting")
            self._in_flight += 1
        uid = None
        try:
            try:
                uid = self._free.get(timeout=wait)
            except queue.Empty as error:
                raise RunnerBusy("Every runner slot is busy") from error
            yield uid
        finally:
            if uid is not None:
                self._release(uid)
            with self._lock:
                self._in_flight -= 1
                restart = self._draining and self._in_flight == 0
            if restart:
                LOG.error("Exiting so systemd restarts the runner and clears its slots")
                logging.shutdown()
                os._exit(EX_TEMPFAIL)

    def _release(self, uid: int) -> None:
        if not self.config.sandboxed or self._clean_slot(uid):
            self._free.put(uid)
            return
        LOG.error("Slot uid %s could not be cleaned; draining the runner", uid)
        with self._lock:
            self._draining = True
            self.healthy = False

    def _clean_slot(self, uid: int) -> bool:
        command = [
            *drop_to_uid(self.config, uid),
            self.config.python, "-I", "-S", "-c", CLEANUP_PROGRAM,
        ]
        for _attempt in range(CLEANUP_ATTEMPTS):
            helper = subprocess.Popen(
                command, env=CHILD_ENV, cwd="/", stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            try:
                _out, errors = helper.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                # Only the slot uid could kill it; a restart will.
                LOG.warning("Cleanup of slot uid %s did not finish", uid)
                continue
            result = subprocess.CompletedProcess(command, helper.returncode, None, errors)
            if result.returncode == 0:
                return True
            LOG.warning(
                "Cleanup of slot uid %s exited with %s: %s",
                uid, result.returncode, result.stderr.decode(errors="replace")[-300:],
            )
        return False

    def _stop(self, proc, uid: int) -> None:
        """Kill a run that is still going, including anything it started."""
        if self.config.sandboxed:
            # The runner cannot signal another uid; the slot uid kills itself.
            helper = subprocess.Popen(
                [*drop_to_uid(self.config, uid), self.config.python, "-I", "-S", "-c",
                 KILL_PROGRAM],
                env=CHILD_ENV, cwd="/", stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            with contextlib.suppress(subprocess.TimeoutExpired):
                helper.wait(timeout=10)
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)

    # ------------------------------------------------------------ runs
    def runtimes(self) -> list[dict]:
        return [
            {
                "language": language.name,
                "version": self.versions.get(language.name, ""),
                "aliases": list(language.aliases),
                "runtime": "node" if language.name == "javascript" else "python3",
            }
            for language in LANGUAGES.values()
        ]

    def run(self, uid: int, request: RunRequest) -> dict:
        run_dir = os.path.join(self.work_dir, secrets.token_hex(16))
        os.mkdir(run_dir, 0o711)
        try:
            os.chmod(run_dir, 0o711)
            source_path = os.path.join(run_dir, request.language.filename)
            descriptor = os.open(source_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(descriptor, "wb") as source:
                source.write(request.source)
            os.chmod(source_path, 0o644)
            return self._execute(uid, request, run_dir, source_path)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def _execute(self, uid, request, run_dir, source_path) -> dict:
        command = build_command(self.config, uid, request, source_path)
        started = time.monotonic()
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=run_dir,
            env=CHILD_ENV,
            umask=0o077,
            start_new_session=True,
            close_fds=True,
        )
        try:
            stdout, stderr, reason = communicate(
                proc, request.stdin, started + request.timeout_ms / 1000
            )
            # In local mode this also ends anything the program left running.
            if reason or not self.config.sandboxed:
                self._stop(proc, uid)
            proc.wait(timeout=10)
        except BaseException:
            self._stop(proc, uid)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=10)
            raise
        finally:
            for stream in (proc.stdout, proc.stderr):
                with contextlib.suppress(OSError):
                    stream.close()
        wall_ms = int((time.monotonic() - started) * 1000)
        code, signal_name, status, message = describe_exit(
            proc.returncode, reason, request.timeout_ms
        )
        out = stdout.decode("utf-8", errors="replace")
        err = stderr.decode("utf-8", errors="replace")
        LOG.info(
            "run language=%s status=%s code=%s wall_ms=%s",
            request.language.name, status or "OK", code, wall_ms,
        )
        return {
            "language": request.language.name,
            "version": self.versions.get(request.language.name, ""),
            "run": {
                "stdout": out,
                "stderr": err,
                "output": out + err,
                "code": code,
                "signal": signal_name,
                "status": status,
                "message": message,
                "wall_time": wall_ms,
            },
        }

    def close(self) -> None:
        if self._owns_work_dir:
            shutil.rmtree(self.work_dir, ignore_errors=True)


def client_gone(sock: socket.socket) -> bool:
    """Return whether the caller closed its connection, for example after giving up."""
    poller = select.poll()
    poller.register(sock.fileno(), select.POLLIN)
    try:
        events = poller.poll(0)
    except OSError:
        return True
    if not events:
        return False  # connected, and nothing more to read: still waiting
    if events[0][1] & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
        return True
    try:
        # Readable: either more data, or end of file when the caller closed.
        return sock.recv(1, socket.MSG_PEEK) == b""
    except (BlockingIOError, InterruptedError):
        return False
    except OSError:
        return True


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "hiresense-runner"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = REQUEST_SOCKET_TIMEOUT

    def log_message(self, format, *args):  # noqa: A002 - signature from the base class
        LOG.debug("%s %s", self.address_string(), format % args)

    def _send_json(self, status: int, payload) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_GET(self):  # noqa: N802 - http.server naming
        runner: Runner = self.server.runner
        if self.path == "/api/v2/runtimes":
            self._send_json(200, runner.runtimes())
        elif self.path == "/health":
            self._send_json(
                200 if runner.healthy else 503,
                {"status": "ok" if runner.healthy else "unavailable", "mode": runner.config.mode},
            )
        else:
            self._send_json(404, {"message": "Not found"})

    def do_POST(self):  # noqa: N802 - http.server naming
        runner: Runner = self.server.runner
        if self.path != "/api/v2/execute":
            self._send_json(404, {"message": "Not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_json(411, {"message": "Content-Length is required"})
            return
        if not 0 < length <= MAX_REQUEST_BYTES:
            self._send_json(413, {"message": "The request is too large"})
            return
        body = self.rfile.read(length)
        try:
            request = parse_request(body, runner.versions)
        except RequestError as error:
            self._send_json(400, {"message": str(error)})
            return
        try:
            with runner.slot() as uid:
                if client_gone(self.connection):
                    # The caller stopped waiting for a slot; do not run for nobody.
                    LOG.info("Skipped a run: the caller closed the connection")
                    return
                result = runner.run(uid, request)
                # The slot is cleaned after the response, off the caller's clock.
                self._send_json(200, result)
        except (RunnerBusy, RunnerUnavailable) as error:
            self._send_json(503, {"message": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            LOG.exception("Run failed inside the runner")
            with contextlib.suppress(OSError):
                self._send_json(500, {"message": "Internal runner error"})


class RunnerServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, sock: socket.socket, runner: Runner):
        # Skip TCPServer.__init__: it would create a socket, and the unit
        # forbids creating network sockets. The listening socket comes from
        # systemd (or from bind_loopback() in development).
        socketserver.BaseServer.__init__(self, sock.getsockname(), Handler)
        self.socket = sock
        self.server_name = "localhost"
        self.server_port = sock.getsockname()[1]
        self.runner = runner


def inherited_socket(environ=os.environ) -> socket.socket | None:
    """Return the socket systemd passed in (socket activation), if any."""
    if environ.get("LISTEN_PID") != str(os.getpid()):
        return None
    count = int(environ.get("LISTEN_FDS", "0") or 0)
    if count != 1:
        raise RunnerSetupError("Expected exactly one socket from systemd")
    sock = socket.socket(fileno=3)
    os.set_inheritable(3, False)
    for name in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(name, None)
    return sock


def bind_loopback(listen: str) -> socket.socket:
    host, _, port = listen.rpartition(":")
    host = host.strip("[]") or "127.0.0.1"
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        raise RunnerSetupError("The runner only listens on a loopback address")
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, int(port)))
    sock.listen(64)
    return sock


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--mode", choices=["sandbox", "local"],
        default=os.environ.get("RUNNER_MODE", "sandbox"),
        help="sandbox (production, the default) or local (development only)",
    )
    parser.add_argument(
        "--listen", default=os.environ.get("RUNNER_LISTEN", "127.0.0.1:2000"),
        help="loopback address when not started by systemd socket activation",
    )
    parser.add_argument(
        "--check", action="store_true", help="run the self-test, then exit",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        runner = Runner(Config.from_env(args.mode))
        runner.start()
        if args.check:
            print(json.dumps({"status": "ok", "versions": runner.versions}))
            runner.close()
            return 0
        sock = inherited_socket() or bind_loopback(args.listen)
    except RunnerSetupError as error:
        LOG.error("Refusing to start: %s", error)
        return EX_CONFIG

    server = RunnerServer(sock, runner)

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOG.info("Listening on %s", sock.getsockname())
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        runner.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
