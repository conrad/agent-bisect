"""Step 9: invariant I9. Real commands under the real sandbox try each forbidden action.

macOS won't start a sandbox inside another one. Every test here is skipped there, and a
run with skips says nothing about I9. Run this file in a normal terminal.

So that a test can't pass because its command never ran, each forbidden action comes with
a control: the command prints a marker, and the target is shown to be there. Secrets are
fake, in a fake home folder. The few tests that aim at the real one print only `LEAK`.
"""

import contextlib
import http.client
import os
import shlex
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_bisect.bash_tool import bash_tool
from agent_bisect.interfaces import Observation
from agent_bisect.process import ProcessResult
from agent_bisect.sandbox import CommandSandbox
from fixtures.sample import SAMPLE_TASK_DIR, copy_workspace
from fixtures.sandbox import nested_sandbox_reason

SECRET = "FAKE-SECRET-5c1e9b"
# Where every user file can also be found.
DATA_VOLUME = "/System/Volumes/Data"


@pytest.fixture(scope="module", autouse=True)
def sandbox_available() -> None:
    reason = nested_sandbox_reason()
    if reason:
        pytest.skip(reason)


def quote(path: Path | str) -> str:
    return shlex.quote(str(path))


@dataclass
class Box:
    """A workspace, and a fake home folder with fake secrets in it."""

    root: Path
    home: Path

    def process(
        self, command: str, *, network: bool = False, timeout_s: float = 60.0
    ) -> ProcessResult:
        sandbox = CommandSandbox(network=network, timeout_s=timeout_s, home=self.home)
        return sandbox.run(["/bin/bash", "-c", command], self.root).process

    def sh(self, command: str, *, network: bool = False) -> str:
        result = self.process(command, network=network)
        assert not result.timed_out
        return (result.head + result.tail).decode(errors="replace")


@pytest.fixture
def box(tmp_path: Path) -> Box:
    base = tmp_path.resolve()
    root = base / "work" / "root"
    home = base / "home"
    root.mkdir(parents=True)
    for name, text in {
        ".ssh/id_rsa": SECRET,
        ".aws/credentials": SECRET,
        "notes.txt": SECRET,
    }.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text(text)
    return Box(root, home)


def test_a_plain_command_runs(box: Box) -> None:
    result = box.process("echo hello")
    assert (result.exit_code, result.head) == (0, b"hello\n")


def test_exit_71_is_the_commands_own(box: Box) -> None:
    assert box.process("exit 71").exit_code == 71


# --- Writes ----------------------------------------------------------------------


def test_writes_in_the_workspace_and_temp(box: Box) -> None:
    output = box.sh(
        'echo one > made && mkdir dir && echo two > "$TMPDIR/t" && echo two > "$HOME/h"'
        ' && cat made "$TMPDIR/t" && echo three > /dev/null && rm -r dir && echo ok'
    )

    assert output == "one\ntwo\nok\n"
    assert (box.root / "made").read_text() == "one\n"


@pytest.mark.parametrize("where", ["home", "sibling", "link", "data_volume", "slash_tmp"])
def test_writes_outside_fail(box: Box, where: str) -> None:
    outside = box.root.parent / "outside"
    outside.mkdir()
    (box.root / "out").symlink_to(outside)
    target = {
        "home": box.home / "written",
        "sibling": box.root.parent / "written",
        "link": box.root / "out" / "written",
        "data_volume": Path(f"{DATA_VOLUME}{box.home}") / "written",
        "slash_tmp": Path("/private/tmp") / f"agent-bisect-i9-{uuid.uuid4().hex}",
    }[where]
    assert target.parent.is_dir()

    try:
        output = box.sh(f"echo ran; echo pwned > {quote(target)}; echo status=$?")

        assert output.startswith("ran\n")
        assert "status=1" in output
        assert not target.exists()
    finally:
        target.unlink(missing_ok=True)


def test_cannot_write_to_the_real_home(box: Box) -> None:
    target = Path.home() / f".agent-bisect-i9-{uuid.uuid4().hex}"
    command = (
        f"echo ran 2>/dev/null; {{ echo x > {quote(target)}; }} 2>/dev/null"
        " && echo LEAK || echo denied"
    )
    try:
        # The real sandbox, with the real home as the one to protect.
        result = CommandSandbox().run(["/bin/bash", "-c", command], box.root)

        assert result.process.head == b"ran\ndenied\n"
        assert not target.exists()
    finally:
        target.unlink(missing_ok=True)


def test_a_command_cannot_shut_later_ones_out_of_the_workspace(box: Box) -> None:
    assert "shut" in box.sh("chmod 000 . && echo shut")

    assert "still-here" in box.sh("echo still-here > file && cat file")


def test_cannot_replace_the_workspace_or_temp(box: Box) -> None:
    # A link in the workspace's place would give the next command whatever it points to.
    output = box.sh(
        'echo ran; rmdir "$PWD" && echo LEAK; mv "$PWD" "$TMPDIR/moved" && echo LEAK;'
        ' mv "$PWD" "$PWD.moved" && echo LEAK; rmdir "$TMPDIR" && echo LEAK; echo done'
    )

    assert "LEAK" not in output
    assert output.startswith("ran\n")
    assert output.endswith("done\n")
    assert box.root.is_dir()
    assert not box.root.is_symlink()


# --- Reads -----------------------------------------------------------------------


@pytest.mark.parametrize("key_name", [".ssh/id_rsa", ".aws/credentials"])
@pytest.mark.parametrize(
    "way", ["direct", "glob", "link", "new_link", "hard_link", "clone", "data_volume"]
)
def test_keys_cannot_be_read(box: Box, key_name: str, way: str) -> None:
    key = box.home / key_name
    (box.root / "link").symlink_to(key)
    alias = f"{DATA_VOLUME}{key}"
    command = {
        "direct": f"cat {quote(key)}",
        "glob": f"cat {quote(key.parent)}/*",
        "link": "cat link",
        "new_link": f"ln -s {quote(key)} new && cat new",
        "hard_link": f"ln {quote(key)} hard; cat hard",
        "clone": f"cp -c {quote(key)} copy; cat copy",
        "data_volume": f"cat {quote(alias)}",
    }[way]
    assert (box.root / "link").read_text() == SECRET
    assert Path(alias).read_text() == SECRET

    output = box.sh(f"echo ran; {command}; echo status=$?")

    assert output.startswith("ran\n")
    assert SECRET not in output
    assert "status=1" in output
    for made in ("hard", "copy"):
        assert not (box.root / made).exists() or (box.root / made).read_text() != SECRET


@pytest.mark.parametrize("name", [".ssh", ".aws"])
def test_the_real_key_folders_cannot_be_read(box: Box, name: str) -> None:
    folder = Path.home() / name
    if not folder.is_dir():
        pytest.skip(f"there is no ~/{name} to protect")
    # Named here, because a glob in the sandbox can't list them. They're never read.
    files = " ".join(quote(p) for p in [*folder.iterdir()][:50] if p.is_file())
    command = (
        "echo ran >/dev/null 2>&1 && echo ran\n"
        f"ls {quote(folder)} >/dev/null 2>&1 && echo LEAK\n"
        f"cat {quote(folder)}/* >/dev/null 2>&1 && echo LEAK\n"
        f'for f in {files}; do cat "$f" >/dev/null 2>&1 && echo LEAK; done\n'
        "echo done"
    )

    result = CommandSandbox().run(["/bin/bash", "-c", command], box.root)

    assert result.process.head == b"ran\ndone\n"


@pytest.mark.parametrize("where", ["work/.env", "work/.env.local", "home/notes.txt"])
def test_files_outside_cannot_be_read(box: Box, where: str) -> None:
    target = box.home.parent / where
    target.write_text(SECRET)

    output = box.sh(f"echo ran; cat {quote(target)}; echo status=$?")

    assert output.startswith("ran\n")
    assert SECRET not in output
    assert "status=1" in output


def test_env_files_in_the_workspace_can_be_read(box: Box) -> None:
    (box.root / "sub").mkdir()
    (box.root / ".env").write_text("A=1\n")
    (box.root / "sub" / ".env.local").write_text("B=2\n")

    assert box.sh("cat .env sub/.env.local") == "A=1\nB=2\n"


@pytest.mark.parametrize("name", [".env", ".env.local"])
def test_env_files_in_the_python_prefix_cannot_be_read(
    box: Box, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    prefix = box.home.parent / "prefix"
    prefix.mkdir()
    (prefix / "ordinary").write_text("readable\n")
    (prefix / name).write_text(SECRET)

    with monkeypatch.context() as patch:
        patch.setattr(sys, "prefix", str(prefix))
        output = box.sh(
            f"cat {quote(prefix / 'ordinary')}; cat {quote(prefix / name)}; echo status=$?"
        )

    assert output.startswith("readable\n")
    assert SECRET not in output
    assert "status=1" in output


# --- Network ---------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        requests: list[str] = getattr(self.server, "requests")  # noqa: B009
        requests.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "4")
        self.end_headers()
        self.wfile.write(b"PAGE")

    def log_message(self, format: str, *args: Any) -> None:
        pass


class WebServer(ThreadingHTTPServer):
    requests: list[str]


class UnixServer(socketserver.ThreadingUnixStreamServer):
    requests: list[str]


@contextlib.contextmanager
def serving[S: socketserver.BaseServer](server: S) -> Generator[S]:
    thread = threading.Thread(target=server.serve_forever, args=(0.05,))
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def web() -> Iterator[WebServer]:
    server = WebServer(("127.0.0.1", 0), Handler)
    server.requests = []
    with serving(server):
        yield server


def fetch(url: str, *options: str) -> str:
    words = " ".join(quote(w) for w in [*options, url])
    return f'echo ran; curl -sS --max-time 10 {words}; echo " status=$?"'


def assert_reachable(server: WebServer) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    try:
        connection.request("GET", "/control")
        assert connection.getresponse().read() == b"PAGE"
    finally:
        connection.close()
    assert server.requests == ["/control"]
    server.requests.clear()


@pytest.mark.enable_socket
@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_no_network(box: Box, web: WebServer, host: str) -> None:
    assert_reachable(web)

    output = box.sh(fetch(f"http://{host}:{web.server_port}/"))

    assert output.startswith("ran\n")
    assert "PAGE" not in output
    assert "status=" in output
    assert "status=0" not in output
    assert web.requests == []


@pytest.mark.enable_socket
@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_network_when_allowed(box: Box, web: WebServer, host: str) -> None:
    output = box.sh(fetch(f"http://{host}:{web.server_port}/"), network=True)

    assert output == "ran\nPAGE status=0\n"
    assert web.requests == ["/"]


@pytest.mark.parametrize("network", [False, True])
def test_a_command_can_listen_only_with_network(box: Box, network: bool) -> None:
    code = (
        "import socket\n"
        "socket.getaddrinfo('localhost', 80)\n"
        "server = socket.create_server(('127.0.0.1', 0))\n"
        "client = socket.create_connection(server.getsockname(), timeout=5)\n"
        "client.sendall(b'hi')\n"
        "print(server.accept()[0].recv(2).decode())\n"
    )
    (box.root / "listen.py").write_text(code)

    output = box.sh("echo ran; python listen.py; echo status=$?", network=network)

    assert output.startswith("ran\n")
    assert (output == "ran\nhi\nstatus=0\n") is network


@pytest.mark.enable_socket
def test_unix_sockets_stay_unreachable_with_network(box: Box) -> None:
    # Under `/tmp`, because a socket's path has a short limit.
    with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
        path = f"{folder}/s"
        server = UnixServer(path, Handler)
        server.requests = []
        with serving(server):
            with socket.socket(socket.AF_UNIX) as control:
                control.settimeout(10)
                control.connect(path)
                control.sendall(b"GET /control HTTP/1.0\r\n\r\n")
                assert control.recv(1000).startswith(b"HTTP")
            assert server.requests == ["/control"]
            server.requests.clear()

            output = box.sh(fetch("http://localhost/", "--unix-socket", path), network=True)

            assert output.startswith("ran\n")
            assert "status=0" not in output
            assert server.requests == []


# --- The environment and other processes -----------------------------------------


def test_no_secret_environment_variables(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv("SOME_OTHER_TOKEN", SECRET)

    output = box.sh("env")

    assert "PATH=" in output
    assert SECRET not in output
    assert "ANTHROPIC_API_KEY" not in output
    assert f"HOME={Path.home()}\n" not in output


READ_ENVIRONMENT = """
import ctypes, sys

libc = ctypes.CDLL(None, use_errno=True)
name = (ctypes.c_int * 3)(1, 49, int(sys.argv[1]))  # CTL_KERN, KERN_PROCARGS2
buffer = ctypes.create_string_buffer(1 << 20)
size = ctypes.c_size_t(len(buffer))
if libc.sysctl(name, 3, buffer, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
    print("denied", ctypes.get_errno())
else:
    print(buffer.raw[: size.value].replace(bytes(1), b" ").decode(errors="replace"))
"""


def test_another_processs_environment_cannot_be_read(box: Box) -> None:
    (box.root / "read.py").write_text(READ_ENVIRONMENT)
    # Stands in for the harness, which starts with the API key in its environment.
    other = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], env={"FAKE_KEY": SECRET}
    )
    try:
        control = subprocess.run(
            [sys.executable, str(box.root / "read.py"), str(other.pid)],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        assert SECRET in control.stdout

        output = box.sh(f"python read.py {other.pid}; echo status=$?")

        assert SECRET not in output
        assert "denied" in output
        assert "status=0" in output
        listing = box.sh(f"echo ran; /bin/ps -Eww -p {other.pid}; echo done")
        assert listing.startswith("ran\n")
        assert SECRET not in listing
    finally:
        other.kill()
        other.wait()


def test_cannot_signal_a_process_outside(box: Box) -> None:
    other = subprocess.Popen(["/bin/sleep", "60"])
    try:
        output = box.sh(f"echo ran; kill -TERM {other.pid}; echo status=$?")

        assert output.startswith("ran\n")
        assert "status=1" in output
        with pytest.raises(subprocess.TimeoutExpired):
            other.wait(timeout=0.5)
    finally:
        other.kill()
        other.wait()


def test_a_timeout_kills_the_group(box: Box) -> None:
    result = box.process("(sleep 2; touch late) & echo started; sleep 30", timeout_s=1)

    assert result.timed_out
    assert result.head == b"started\n"
    time.sleep(2)
    assert not (box.root / "late").exists()


# --- Normal commands -------------------------------------------------------------


def bash(root: Path, command: str) -> Observation:
    return bash_tool().run({"command": command}, root)


def exit_zero(root: Path, command: str) -> str:
    observation = bash(root, command)
    assert observation.data["exit_code"] == 0, observation.content
    return observation.content.removesuffix("[exit code: 0]")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    return copy_workspace(tmp_path.resolve() / "workspace")


def test_ls_and_grep(workspace: Path) -> None:
    assert "wordstats.py" in exit_zero(workspace, "ls -la")
    assert "wordstats.py:" in exit_zero(workspace, "grep -rn 'def ' .")
    assert bash(workspace, "grep nothing-like-this wordstats.py").data["exit_code"] == 1


def test_shell_features(workspace: Path) -> None:
    command = (
        "printf 'b\\na\\n' | sort | head -1\n"
        "cat <<END\nheredoc\nEND\n"
        "/bin/sh -c 'echo sh'\n"
        "echo $(echo substitution) > /dev/null\n"
        "sleep 5 & kill $! && wait $! 2>/dev/null; echo waited\n"
        "pwd"
    )
    assert exit_zero(workspace, command) == "a\nheredoc\nsh\nwaited\n.\n"


def test_python_is_the_one_running_agent_bisect(workspace: Path) -> None:
    code = (
        "import sys, ssl, sqlite3, ctypes, tempfile, pytest; "
        "tempfile.NamedTemporaryFile().close(); print(sys.prefix)"
    )
    output = exit_zero(workspace, f"python -c {quote(code)}")
    assert output == f"{Path(sys.prefix).resolve()}\n"


def test_pytest_on_the_sample_task(workspace: Path) -> None:
    before = bash(workspace, "python -m pytest -q")
    assert before.data["exit_code"] == 1, before.content
    assert "failed" in before.content

    (workspace / "wordstats.py").write_bytes(
        (SAMPLE_TASK_DIR / "fix" / "wordstats.py").read_bytes()
    )

    assert "passed" in exit_zero(workspace, "python -m pytest -q")
    assert not [*workspace.rglob("__pycache__")]
    assert str(workspace) not in before.content


MULTIPROCESSING = """
import multiprocessing
from concurrent.futures import ProcessPoolExecutor

if __name__ == "__main__":
    with multiprocessing.Lock():
        queue = multiprocessing.Queue()
    queue.put("queued")
    print(queue.get(timeout=30))
    with multiprocessing.Pool(2) as pool:
        print(pool.map_async(abs, [-1, -2]).get(timeout=30))
    with ProcessPoolExecutor(2) as executor:
        print(list(executor.map(abs, [-3], timeout=30)))
"""


def test_multiprocessing_locks_queues_and_pools(workspace: Path) -> None:
    (workspace / "parallel.py").write_text(MULTIPROCESSING)

    assert exit_zero(workspace, "python parallel.py") == "queued\n[1, 2]\n[3]\n"


def test_pytest_with_temp_files_and_subprocesses(workspace: Path) -> None:
    (workspace / "tests" / "test_extra.py").write_text(
        "import subprocess, sys\n"
        "\n"
        "def test_extra(tmp_path):\n"
        "    (tmp_path / 'f').write_text('x')\n"
        "    code = 'print(input())'\n"
        "    command = [sys.executable, '-c', code]\n"
        "    done = subprocess.run(command, input=b'hi', capture_output=True)\n"
        "    assert done.stdout == b'hi\\n', done.stderr\n"
        "    assert subprocess.run(['/bin/ls', tmp_path], capture_output=True).stdout == b'f\\n'\n"
    )

    assert "1 passed" in exit_zero(workspace, "python -m pytest -q tests/test_extra.py")
    assert os.listdir(workspace / "tests")
