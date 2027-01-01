"""The command sandbox: model-chosen commands run under `sandbox-exec`, or not at all.

The profile denies by default. A command can read the workspace, its own temp directory,
the system directories and the Python that runs agent-bisect, and can write only the first
two. It inherits no environment variable. Nothing here can run a command unsandboxed: if
the sandbox won't start, `SandboxError` is raised.

`HOME` and `TMPDIR` are one directory, new for each command and deleted after it. Snapshots
don't include it, so anything a command kept there would be missing from a replay. What can't
be deleted, or would take too long to, is left behind with a warning, so that the command's
result isn't lost.

`system.sb` and the names in the profile are Apple's private interface, so a macOS update
can change them. `tests/test_sandbox_i9.py` shows whether they still hold.
"""

import logging
import os
import stat
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_bisect.process import ProcessResult, run_process

DEFAULT_TIMEOUT_S = 120.0
MAX_OUTPUT_BYTES = 30_000

_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_START_TIMEOUT_S = 30.0
_LOCK_FLAGS = stat.UF_IMMUTABLE | stat.UF_APPEND | stat.UF_NOUNLINK
_DELETE_TRIES = 3
# For all the tries together.
_DELETE_TIMEOUT_S = 30.0
_RESTORE_TIMEOUT_S = 30.0
_OPEN_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

_log = logging.getLogger(__name__)

# The last matching rule wins, so the order matters. Paths are only ever `(param ...)`:
# pasted into the text, a quote in one could add rules.
_PROFILE = """
(version 1)
(deny default)
; A version 1 profile leaves these allowed unless they're named.
(deny file-map-executable process-info* nvram* file-link file-clone)
; What every process needs in order to start.
(import "system.sb")

; system.sb also lets a process look up any XPC service, and write core dumps.
(deny mach-lookup (xpc-service-name-prefix ""))
(deny file-write-create (prefix "/cores/"))

(allow process-fork)
(allow signal (target same-sandbox))
(allow process-info* (target same-sandbox))
; Python's `multiprocessing` locks, queues and pools are named semaphores.
(allow ipc-posix-sem)

(allow sysctl-read)
; Another process's arguments and environment, which may hold an API key.
(deny sysctl-read (sysctl-name-prefix "kern.procargs"))

; Path lookup needs metadata, so that stays readable everywhere.
(allow file-read-metadata file-test-existence)
(allow file-read* (literal "/"))

(allow file-read* file-map-executable process-exec
    (subpath "/bin")
    (subpath "/sbin")
    (subpath "/usr/bin")
    (subpath "/usr/sbin")
    (subpath "/usr/lib")
    (subpath "/usr/libexec")
    (subpath "/usr/share")
    (subpath "/System")
    (subpath (param "PYTHON_PREFIX"))
    (subpath (param "PYTHON_BASE_PREFIX")))
; Every user file has a second path under here.
(deny file-read-data file-read-xattr file-map-executable process-exec
    (subpath "/System/Volumes/Data"))

(allow file-read*
    (literal "/dev/null")
    (literal "/dev/zero")
    (literal "/dev/random")
    (literal "/dev/urandom")
    (subpath "/dev/fd")
    (literal "/private/etc/hosts")
    (literal "/private/etc/resolv.conf")
    (literal "/private/var/run/resolv.conf")
    (literal "/private/etc/services")
    (literal "/private/etc/protocols")
    (literal "/private/etc/localtime")
    (subpath "/private/etc/ssl")
    (subpath "/private/var/db/timezone")
    (subpath "/private/var/select")
    (subpath "/private/var/db/dyld"))
(allow file-write-data file-ioctl (literal "/dev/null"))

; A second layer, which also covers files inside the Python prefixes.
(deny file-read-data file-read-xattr
    (subpath (param "HOME_SSH"))
    (subpath (param "HOME_AWS"))
    (regex #"/\\.env(\\.[^/]*)?$"))

; After the denials: a `.env` in the workspace belongs to the task.
(allow file-read* file-write* file-map-executable process-exec
    (subpath (param "WORKSPACE"))
    (subpath (param "TEMP_DIR")))
; Neither directory may be replaced, say with a link that the next command would follow.
(deny file-write-unlink
    (literal (param "WORKSPACE"))
    (literal (param "TEMP_DIR")))
"""

# IP only: a Unix socket, such as Docker's, would be a way out of the sandbox. Certificate
# trust needs `trustd`, which system.sb already allows.
_NETWORK_RULES = """
(system-network)
(allow network-outbound (remote ip))
(allow network-inbound (local ip))
(allow network-bind (local ip))
(allow network-outbound (literal "/private/var/run/mDNSResponder"))
(allow mach-lookup
    (global-name "com.apple.SystemConfiguration.configd")
    (global-name "com.apple.SystemConfiguration.DNSConfiguration"))
"""


class SandboxError(Exception):
    """The sandbox can't be used. The harness's problem, never shown as a command result."""


@dataclass(frozen=True, slots=True)
class SandboxResult:
    process: ProcessResult
    temp_dir: Path
    """Already deleted. Used to take its path out of the output."""


class CommandSandbox:
    def __init__(
        self,
        *,
        network: bool = False,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
        home: Path | None = None,
        stderr_only: bool = False,
    ) -> None:
        """`home` is the home folder to protect, by default the user's own. With
        `stderr_only`, the command's stdout is thrown away."""
        self._network = network
        self._timeout_s = timeout_s
        self._max_output_bytes = max_output_bytes
        self._home = (home or Path.home()).resolve()
        self._stderr_only = stderr_only

    def run(self, argv: Sequence[str], root: Path) -> SandboxResult:
        """Run `argv` in the workspace `root`, under the profile."""
        self.check_workspace(root)
        workspace = root.resolve()
        prefix = Path(sys.prefix).resolve()
        base_prefix = Path(sys.base_prefix).resolve()
        self._refuse_home(prefix, "Python prefix")
        self._refuse_home(base_prefix, "Python base prefix")

        temp_dir = Path(tempfile.mkdtemp(prefix="agent-bisect-")).resolve()
        try:
            env = {
                "PATH": f"{prefix / 'bin'}:{_SYSTEM_PATH}",
                "HOME": str(temp_dir),
                "TMPDIR": str(temp_dir),
                "LANG": "en_US.UTF-8",
                "TERM": "dumb",
                # A `.pyc` holds a timestamp, so a replay's snapshot would differ.
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            params = {
                "WORKSPACE": workspace,
                "TEMP_DIR": temp_dir,
                "PYTHON_PREFIX": prefix,
                "PYTHON_BASE_PREFIX": base_prefix,
                "HOME_SSH": (self._home / ".ssh").resolve(),
                "HOME_AWS": (self._home / ".aws").resolve(),
            }
            sandboxed = [_SANDBOX_EXEC, "-p", _PROFILE + (_NETWORK_RULES if self._network else "")]
            for name, path in params.items():
                sandboxed += ["-D", f"{name}={path}"]
            self._check_start(sandboxed, workspace, env)
            try:
                process = run_process(
                    [*sandboxed, *argv],
                    cwd=workspace,
                    env=env,
                    timeout_s=self._timeout_s,
                    max_output_bytes=self._max_output_bytes,
                    stderr_only=self._stderr_only,
                )
            finally:
                _give_back(workspace)
        finally:
            delete_tree(temp_dir)
        return SandboxResult(process, temp_dir)

    def check_workspace(self, root: Path) -> None:
        """Raise `SandboxError` if `root` can't be a workspace. A caller that changes the
        workspace before `run` calls this first."""
        # A link could lead anywhere, and the command would get whatever it led to.
        if root.is_symlink() or not root.is_dir():
            raise SandboxError(f"the workspace isn't a directory: {root}")
        self._refuse_home(root.resolve(), "workspace")

    def _refuse_home(self, path: Path, what: str) -> None:
        # By identity, not by name: the filesystem ignores case.
        for folder in (self._home, *self._home.parents):
            if folder.exists() and folder.samefile(path):
                raise SandboxError(f"the {what} holds the home folder: {path}")

    def _check_start(self, sandboxed: list[str], cwd: Path, env: dict[str, str]) -> None:
        # `sandbox-exec` exits 71 when it can't start, and so can a command. Running
        # something that can't fail first tells the two apart.
        try:
            check = run_process(
                [*sandboxed, "/usr/bin/true"],
                cwd=cwd,
                env=env,
                timeout_s=_START_TIMEOUT_S,
                max_output_bytes=MAX_OUTPUT_BYTES,
            )
        except OSError as error:
            # Such as a workspace that can't be entered.
            raise SandboxError(f"sandbox-exec couldn't be run in {cwd}: {error}") from error
        if check.exit_code != 0:
            message = (check.head + check.tail).decode(errors="replace").strip()
            raise SandboxError(
                f"sandbox-exec couldn't start the sandbox (exit {check.exit_code}): {message}"
            )


def _give_back(workspace: Path) -> None:
    """Give the owner back the access to the workspace that a command took away.

    Without it the workspace can't be snapshotted, and after a `chmod 644 .`, say, no later
    command could even start there to undo it. Folders get the owner's `rwx`, and files and
    links get owner read. Of all that, a snapshot records only whether a file is executable,
    so a replay doesn't see the difference. No link is followed. A failure is only logged, to
    keep the command's result, and so is running out of time, as in `delete_tree`.
    """
    deadline = time.monotonic() + _RESTORE_TIMEOUT_S
    errors: list[OSError] = []
    try:
        _restore_access(str(workspace), str(workspace))
        # Top down, so each folder is restored before `fwalk` tries to open it.
        for folder, folders, files, folder_fd in os.fwalk(workspace, onerror=errors.append):
            for name in folders + files:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"gave up after {_RESTORE_TIMEOUT_S:g} s")
                try:
                    _restore_access(name, os.path.join(folder, name), dir_fd=folder_fd)
                except OSError as error:
                    errors.append(error)
    except OSError as error:
        errors.insert(0, error)
    if errors:
        _log.warning("couldn't restore access to the workspace %s: %s", workspace, errors[:3])


def _restore_access(name: str, path: str, *, dir_fd: int | None = None) -> None:
    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    needed = stat.S_IRWXU if stat.S_ISDIR(info.st_mode) else stat.S_IRUSR
    if info.st_mode & needed == needed:
        return
    if info.st_flags & _LOCK_FLAGS:
        # By `path`, with the same risk as in `_unlock`.
        os.chflags(path, info.st_flags & ~_LOCK_FLAGS, follow_symlinks=False)
    os.chmod(name, stat.S_IMODE(info.st_mode) | needed, dir_fd=dir_fd, follow_symlinks=False)


def delete_tree(top: Path) -> None:
    """Delete `top`, whatever a command left in it. No link is followed.

    What can't be deleted is left behind and logged. Raising would throw away the command's
    result, or replace the exception that's already on its way. The same goes for what's left
    when time runs out: a process that left the group can add to the tree faster than it's
    deleted, and the command's timeout doesn't cover this.
    """
    deadline = time.monotonic() + _DELETE_TIMEOUT_S
    errors: list[OSError] = []
    # More than once, in case something appears while the tree is being deleted.
    for _ in range(_DELETE_TRIES):
        errors = _try_delete_tree(top, deadline)
        if not os.path.lexists(top):
            return
        if time.monotonic() >= deadline:
            errors.insert(0, TimeoutError(f"gave up after {_DELETE_TIMEOUT_S:g} s"))
            break
    _log.warning("couldn't delete the temp directory %s: %s", top, errors[:3])


def _try_delete_tree(top: Path, deadline: float) -> list[OSError]:
    """Go over `top` once, deleting all that can be by `deadline`. Returns what went wrong."""
    try:
        _unlock(str(top), str(top))
        top_fd = os.open(top, _OPEN_FOLDER)
    except OSError as error:
        return [error]
    errors: list[OSError] = []
    # Each folder found is moved to sit directly in `top`, so that however deep a command
    # nested it, no path gets too long. Names are looked up from an open folder, so that a
    # link put in a folder's place leads nowhere.
    pending = ["."]
    try:
        while pending and time.monotonic() < deadline:
            name = pending.pop()
            try:
                folder_fd = os.open(name, _OPEN_FOLDER, dir_fd=top_fd)
                try:
                    for entry in os.listdir(folder_fd):
                        if time.monotonic() >= deadline:
                            break
                        try:
                            if _unlock(entry, str(top / name / entry), dir_fd=folder_fd):
                                moved = uuid.uuid4().hex
                                os.rename(entry, moved, src_dir_fd=folder_fd, dst_dir_fd=top_fd)
                                pending.append(moved)
                            else:
                                os.unlink(entry, dir_fd=folder_fd)
                        except OSError as error:
                            errors.append(error)
                finally:
                    os.close(folder_fd)
                if name != ".":
                    os.rmdir(name, dir_fd=top_fd)
            except OSError as error:
                errors.append(error)
        os.rmdir(top)
    except OSError as error:
        errors.append(error)
    finally:
        os.close(top_fd)
    return errors


def _unlock(name: str, path: str, *, dir_fd: int | None = None) -> bool:
    """Take away what a command set to stop a deletion. True if `name` is a folder."""
    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if info.st_flags & _LOCK_FLAGS:
        # `chflags` can't start from an open folder, so it needs `path`. A link swapped in
        # along it meanwhile would be followed, and could only lose its target these flags.
        os.chflags(path, info.st_flags & ~_LOCK_FLAGS, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        return False
    os.chmod(name, stat.S_IRWXU, dir_fd=dir_fd, follow_symlinks=False)
    return True
