"""The production code runner in deploy/runner, exercised in local mode.

Local mode skips the per-run uid switch and the network check, which need the
hardened systemd unit; deploy/runner/runner_selftest.py checks those on the
server. Everything else here is the code that runs in production.
"""

import http.client
import importlib.util
import json
import os
import shutil
import socket
import sys
import threading
from pathlib import Path

import pytest

RUNNER_PATH = Path(__file__).resolve().parents[2] / "deploy" / "runner" / "hiresense_runner.py"
_spec = importlib.util.spec_from_file_location("hiresense_runner", RUNNER_PATH)
runner_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = runner_module  # dataclasses look the module up while loading
_spec.loader.exec_module(runner_module)

VERSIONS = {"python": "3.12.3", "javascript": "20.11.1"}
NODE = shutil.which("node")
PRLIMIT = shutil.which("prlimit")


def _request(**overrides):
    body = {
        "language": "python",
        "version": "*",
        "files": [{"name": "main.py", "content": "print(1)"}],
    }
    body.update(overrides)
    return json.dumps(body).encode()


# ------------------------------------------------------------ request parsing

def test_a_backend_request_is_accepted_with_its_limits():
    request = runner_module.parse_request(
        _request(run_timeout=3000, run_cpu_time=3000, run_memory_limit=256 * 1024 * 1024),
        VERSIONS,
    )

    assert request.language.name == "python"
    assert request.source == b"print(1)"
    assert (request.timeout_ms, request.cpu_ms, request.memory_bytes) == (
        3000, 3000, 256 * 1024 * 1024,
    )


@pytest.mark.parametrize("alias", ["js", "node", "javascript"])
def test_javascript_aliases_and_versions(alias):
    assert runner_module.parse_request(
        _request(language=alias, version="20"), VERSIONS
    ).language.name == "javascript"


def test_limits_can_be_lowered_but_never_raised():
    request = runner_module.parse_request(
        _request(run_timeout=600_000, run_cpu_time=-1, run_memory_limit=8 * 1024**3), VERSIONS
    )

    assert request.timeout_ms == runner_module.MAX_TIMEOUT_MS
    assert request.cpu_ms == runner_module.DEFAULT_CPU_MS  # Piston's -1 means "default" here
    assert request.memory_bytes == runner_module.MAX_MEMORY_BYTES


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"not json", "must be JSON"),
        (json.dumps([1]).encode(), "JSON object"),
        (_request(language="ruby"), "runtime is unknown"),
        (_request(version="2.7"), "runtime is unknown"),
        (_request(files=[]), "non-empty array"),
        (_request(files=[{"content": "a"}, {"content": "b"}]), "Only one file"),
        (_request(files=[{"content": "x", "encoding": "base64"}]), "utf8"),
        (_request(files=[{"content": "x" * (128 * 1024 + 1)}]), "limited to"),
        (_request(stdin=["a"]), "stdin must be text"),
        (_request(args=["ok", "bad\x00arg"]), "args must be"),
        (_request(run_timeout=True), "must be a number"),
    ],
)
def test_invalid_requests_are_refused(body, message):
    with pytest.raises(runner_module.RequestError, match=message):
        runner_module.parse_request(body, VERSIONS)


# ------------------------------------------------------------ commands and exits

def _config(**overrides):
    values = {
        "mode": "sandbox",
        "python": "/usr/bin/python3",
        "node": "/usr/bin/node",
        "prlimit": "/usr/bin/prlimit",
        "setpriv": "/usr/bin/setpriv",
        "choom": "/usr/bin/choom",
    }
    values.update(overrides)
    return runner_module.Config(**values)


def test_sandbox_runs_drop_to_the_slot_uid_with_every_limit():
    request = runner_module.parse_request(_request(), VERSIONS)
    command = runner_module.build_command(_config(), 61001, request, "/run/x/main.py")

    assert command[0] == "/usr/bin/prlimit"
    for limit in ("--cpu=3", f"--data={256 * 1024 * 1024}", "--fsize=1048576",
                  "--nofile=128", "--core=0", "--nproc=32"):
        assert limit in command
    assert command[command.index("/usr/bin/choom"):][:4] == ["/usr/bin/choom", "-n", "1000", "--"]
    setpriv = command.index("/usr/bin/setpriv")
    assert command[setpriv + 1:setpriv + 8] == [
        "--reuid=61001", "--regid=61001", "--clear-groups",
        "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--",
    ]
    assert command[-7:] == [
        "/usr/bin/python3", "-I", "-B", "-u", "-X", "utf8", "/run/x/main.py",
    ]


def test_local_mode_never_switches_uid_or_limits_processes_per_user():
    request = runner_module.parse_request(_request(language="js"), VERSIONS)
    command = runner_module.build_command(
        _config(mode="local", choom=None), 61000, request, "/tmp/x/main.js"
    )

    assert "/usr/bin/setpriv" not in command
    assert not any(part.startswith("--nproc") for part in command)
    assert command[-2:] == ["--max-old-space-size=128", "/tmp/x/main.js"]


def test_javascript_gets_room_for_v8s_code_range():
    python = runner_module.parse_request(_request(), VERSIONS)
    javascript = runner_module.parse_request(_request(language="js"), VERSIONS)

    # Node.js 24 maps a 512 MB code range as writable at startup on x86-64.
    assert runner_module.data_limit(python) == 256 * 1024 * 1024
    assert runner_module.data_limit(javascript) == 256 * 1024 * 1024 + 1024**3
    command = runner_module.build_command(_config(), 61000, javascript, "/run/x/main.js")
    assert f"--data={256 * 1024 * 1024 + 1024**3}" in command
    assert "--max-old-space-size=128" in command


@pytest.mark.parametrize(
    ("returncode", "reason", "expected"),
    [
        (0, None, (0, None, None, None)),
        (1, None, (1, None, "RE", None)),
        (-9, "timeout", (137, "SIGKILL", "TO", "Time limit exceeded (3000 ms)")),
        (-9, "output", (137, "SIGKILL", "OL", "Output limit exceeded")),
        (-24, None, (152, "SIGXCPU", "TO", "CPU time limit exceeded")),
        (-11, None, (139, "SIGSEGV", "SG", "Stopped by SIGSEGV (a resource limit)")),
    ],
)
def test_exits_are_described_like_piston(returncode, reason, expected):
    assert runner_module.describe_exit(returncode, reason, 3000) == expected


# ------------------------------------------------------------ configuration

def test_configuration_defaults_to_the_sandbox():
    config = runner_module.Config.from_env("sandbox", {})

    assert (config.uid_base, config.slots) == (61000, 2)
    assert config.require_no_network is True


def test_local_mode_does_not_demand_a_network_sandbox():
    assert runner_module.Config.from_env("local", {}).require_no_network is False


@pytest.mark.parametrize(
    "environ",
    [{"RUNNER_SLOTS": "0"}, {"RUNNER_SLOTS": "two"}, {"RUNNER_UID_BASE": "0"}],
)
def test_bad_configuration_refuses_to_start(environ):
    with pytest.raises(runner_module.RunnerSetupError):
        runner_module.Config.from_env("sandbox", environ)


def test_unknown_mode_refuses_to_start():
    with pytest.raises(runner_module.RunnerSetupError):
        runner_module.Config.from_env("container", {})


def test_the_sandbox_refuses_to_run_as_root(monkeypatch):
    runner = runner_module.Runner(_config(
        python=sys.executable, node=sys.executable, prlimit=sys.executable,
        setpriv=sys.executable,
    ))
    monkeypatch.setattr(runner_module.os, "geteuid", lambda: 0)

    with pytest.raises(runner_module.RunnerSetupError, match="root"):
        runner._preflight()


def _raise_key_error(value):
    raise KeyError(value)


def test_slot_ids_must_not_belong_to_an_account_or_group(monkeypatch):
    runner = runner_module.Runner(_config(
        python=sys.executable, node=sys.executable, prlimit=sys.executable,
        setpriv=sys.executable,
    ))
    monkeypatch.setattr(runner_module.os, "geteuid", lambda: 4242)
    monkeypatch.setattr(runner_module.pwd, "getpwuid", _raise_key_error)
    monkeypatch.setattr(
        runner_module.grp,
        "getgrgid",
        lambda gid: ("docker",) if gid == 61001 else _raise_key_error(gid),
    )

    # A slot running as gid 61001 would get the docker group's access.
    with pytest.raises(runner_module.RunnerSetupError, match="group 'docker'"):
        runner._preflight()

    monkeypatch.setattr(runner_module.grp, "getgrgid", _raise_key_error)
    runner._preflight()


def test_it_only_listens_on_loopback():
    with pytest.raises(runner_module.RunnerSetupError, match="loopback"):
        runner_module.bind_loopback("0.0.0.0:0")
    sock = runner_module.bind_loopback("127.0.0.1:0")
    try:
        assert sock.getsockname()[0] == "127.0.0.1"
    finally:
        sock.close()


def test_without_socket_activation_no_socket_is_inherited():
    assert runner_module.inherited_socket({"LISTEN_PID": "1", "LISTEN_FDS": "1"}) is None


def test_a_closed_connection_is_noticed():
    left, right = socket.socketpair()
    try:
        assert runner_module.client_gone(left) is False
        right.sendall(b"x")
        assert runner_module.client_gone(left) is False  # data waiting is not a hang-up
        left.recv(1)
        right.close()
        assert runner_module.client_gone(left) is True
    finally:
        left.close()


# ------------------------------------------------------------ a running server

@pytest.fixture(scope="module")
def server():
    if PRLIMIT is None:
        pytest.skip("prlimit (util-linux) is not installed")
    config = runner_module.Config(
        mode="local",
        slots=1,
        python=sys.executable,
        node=NODE or sys.executable,
        prlimit=PRLIMIT,
        choom=None,
        require_no_network=False,
    )
    runner = runner_module.Runner(config)
    runner._preflight()
    runner._prepare_work_dir()
    runner._free.put(config.uid_base)
    if NODE:
        runner._self_test()
    else:
        runner.versions = {"python": "3", "javascript": ""}
    runner.healthy = True
    sock = runner_module.bind_loopback("127.0.0.1:0")
    http_server = runner_module.RunnerServer(sock, runner)
    thread = threading.Thread(target=http_server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    yield http_server
    http_server.shutdown()
    thread.join(5)
    http_server.server_close()
    runner.close()


def _call(server, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, json.loads(response.read() or b"null")
    finally:
        connection.close()


def _execute(server, source, language="python", **options):
    status, result = _call(
        server, "POST", "/api/v2/execute",
        body=json.dumps({
            "language": language, "version": "*",
            "files": [{"content": source}], **options,
        }),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200, result
    return result["run"]


def test_python_runs_and_reads_stdin(server):
    run = _execute(server, "import sys\nprint('hello', sys.stdin.read().strip())", stdin="there")

    assert (run["code"], run["status"], run["stdout"]) == (0, None, "hello there\n")


def test_a_failing_program_reports_its_exit_code(server):
    run = _execute(server, "import sys\nsys.stderr.write('bad')\nsys.exit(3)")

    assert (run["code"], run["status"], run["stderr"]) == (3, "RE", "bad")


def test_an_endless_loop_is_stopped_at_the_time_limit(server):
    run = _execute(server, "while True:\n    pass", run_timeout=500)

    assert run["status"] == "TO"
    assert run["signal"] == "SIGKILL"
    assert run["wall_time"] < 5000


def test_endless_output_is_cut_off(server):
    run = _execute(server, "while True:\n    print('x' * 1000)")

    assert run["status"] == "OL"
    assert len(run["stdout"]) <= runner_module.MAX_OUTPUT_BYTES


def test_javascript_runs(server):
    if not NODE:
        pytest.skip("Node.js is not installed")

    run = _execute(server, "console.log(6 * 7)", language="javascript")

    assert (run["code"], run["stdout"]) == (0, "42\n")


def test_runtimes_and_health(server):
    status, runtimes = _call(server, "GET", "/api/v2/runtimes")
    assert status == 200
    assert {runtime["language"] for runtime in runtimes} == {"python", "javascript"}

    assert _call(server, "GET", "/health") == (200, {"status": "ok", "mode": "local"})
    assert _call(server, "GET", "/nothing")[0] == 404


def test_malformed_and_oversized_requests_are_refused(server):
    assert _call(server, "POST", "/api/v2/execute", body="{")[0] == 400
    status, _ = _call(
        server, "POST", "/api/v2/execute",
        headers={"Content-Length": str(runner_module.MAX_REQUEST_BYTES + 1)},
    )
    assert status == 413


def test_a_full_runner_answers_busy(server, monkeypatch):
    monkeypatch.setattr(runner_module, "SLOT_WAIT_SECONDS", 0.1)

    with server.runner.slot():
        status, result = _call(
            server, "POST", "/api/v2/execute", body=_request(),
            headers={"Content-Type": "application/json"},
        )

    assert status == 503
    assert "busy" in result["message"]


def test_runs_leave_no_files_behind(server):
    _execute(server, "open('scratch.txt', 'w').write('x')")

    assert os.listdir(server.runner.work_dir) == []


def test_a_caller_that_gave_up_waiting_gets_no_run(server, monkeypatch):
    monkeypatch.setattr(runner_module, "SLOT_WAIT_SECONDS", 5)
    runs = []
    real_run = server.runner.run
    monkeypatch.setattr(
        server.runner, "run", lambda *args: runs.append(1) or real_run(*args)
    )
    body = _request()

    with server.runner.slot():
        caller = socket.create_connection(("127.0.0.1", server.server_port))
        caller.sendall(
            b"POST /api/v2/execute HTTP/1.0\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode() + body
        )
        caller.close()  # like the backend timing out while every slot is busy
        threading.Event().wait(0.3)

    # The waiting handler gets the slot, sees nobody is listening, and skips the run.
    threading.Event().wait(0.5)
    assert runs == []
    assert _execute(server, "print('next')")["stdout"] == "next\n"
    assert runs == [1]
