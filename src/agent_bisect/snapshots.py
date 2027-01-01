"""Snapshots of a workspace, stored as git trees in a git directory of our own.

A snapshot is the SHA-1 of a git tree. The tree holds every file and symlink under
the workspace, ignored files included, with their exact bytes and executable bit.
Entries named `.git` or `.agent-bisect` are left out, at any depth and in any letter
case. A directory with nothing left in it is an entry pointing at git's empty tree,
so read a tree with `ls-tree -r -t`: a plain checkout would drop those.

The store is a git directory, used by nothing else. On top of git's own layout:
`indexes/<sha256 of a workspace path>` is that workspace's index, kept only so that
unchanged files aren't rehashed, and `tmp/` holds the copy each snapshot works on.
No ref points at a snapshot, so anything that prunes objects must delete `indexes/`.
"""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

_SHA1_HEX = re.compile(r"[0-9a-f]{40}")
_EMPTY_TREE = b"4b825dc642cb6eb9a060e54bf8d69288fbee4904"
EXCLUDED_NAMES = (".git", ".agent-bisect")

_CONFIG = {
    "core.bare": "false",
    # Names and contents are recorded as they are on disk, so a restore can reproduce them.
    "core.ignorecase": "false",
    "core.precomposeunicode": "false",
    "core.filemode": "true",
    "core.symlinks": "true",
    "core.autocrlf": "false",
    # Names like `git~1` are ordinary files here.
    "core.protectHFS": "false",
    "core.protectNTFS": "false",
    "core.attributesFile": os.devnull,
    "core.excludesFile": os.devnull,
    "core.hooksPath": os.devnull,
    # Snapshot trees have no ref, so git's own cleanup would drop them.
    "gc.auto": "0",
    "gc.pruneExpire": "never",
}
# This outranks a workspace's `.gitattributes`, which could otherwise alter the stored bytes.
_ATTRIBUTES = "* -text -filter -ident -working-tree-encoding\n"


class SnapshotError(Exception):
    """git failed, or the workspace holds something a snapshot can't record."""


@dataclass(frozen=True)
class Changes:
    """Files and symlinks that differ between two snapshots. A rename is a delete and an add."""

    added: tuple[str, ...]  # sorted, "/"-separated, relative to the workspace
    modified: tuple[str, ...]
    deleted: tuple[str, ...]


class SnapshotStore:
    def __init__(self, git_dir: Path | str) -> None:
        """`git_dir` is the store itself. Nothing is created until the first snapshot."""
        # Absolute, because git runs from inside the workspace.
        self.git_dir = Path(git_dir).absolute()

    def snapshot(self, workspace: Path | str) -> str:
        """Store the contents of `workspace` and return the SHA of its tree."""
        root = Path(workspace).resolve()
        if not root.is_dir():
            raise SnapshotError(f"the workspace isn't a directory: {workspace}")
        self._check_location(root)
        # Before listing, as creating the store can create directories in the workspace.
        self._create()
        files, empty_dirs = _list_workspace(root)

        cached = self.git_dir / "indexes" / hashlib.sha256(os.fsencode(root)).hexdigest()
        # A copy of our own, so concurrent or killed snapshots leave no lock in each other's way.
        index = self.git_dir / "tmp" / uuid.uuid4().hex
        git = partial(_git, cwd=root, git_dir=self.git_dir, work_tree=root, index=index)
        try:
            _copy_index(cached, index)
            if index.exists():
                # By exact name: to git, a file renamed only in case still exists under the old one.
                listed = set(files)
                stale = [p for p in git("ls-files", "-z").split(b"\0") if p and p not in listed]
                git("update-index", "-z", "--force-remove", "--stdin", stdin=_nul(stale))
            git("update-index", "-z", "--add", "--stdin", stdin=_nul(files))
            tree = git("write-tree").strip()
            if empty_dirs:
                tree = _add_empty_dirs(git, tree, empty_dirs)
            # git need not write an index that has nothing in it.
            if index.exists():
                os.replace(index, cached)
        finally:
            index.unlink(missing_ok=True)
        return tree.decode()

    def changed_paths(self, tree_a: str, tree_b: str) -> Changes:
        """What changed from snapshot `tree_a` to snapshot `tree_b`."""
        # Checked first, so neither can be read by git as an option or a revision expression.
        for tree in (tree_a, tree_b):
            if not _SHA1_HEX.fullmatch(tree):
                raise SnapshotError(f"not a tree SHA: {tree!r}")
        if not self._exists():
            raise SnapshotError(f"no snapshot store at {self.git_dir}")
        out = _git(
            *("diff-tree", "-r", "-z", "--no-renames", "--name-status", tree_a, tree_b),
            cwd=self.git_dir,
            git_dir=self.git_dir,
        )
        added: list[str] = []
        modified: list[str] = []
        deleted: list[str] = []
        # T is a change of type, such as a file that became a symlink.
        by_status = {b"A": added, b"M": modified, b"T": modified, b"D": deleted}
        fields = out.split(b"\0")[:-1]
        for status, path in zip(fields[::2], fields[1::2], strict=True):
            by_status[status].append(os.fsdecode(path))
        return Changes(tuple(sorted(added)), tuple(sorted(modified)), tuple(sorted(deleted)))

    def export(self, tree_sha: str, directory: Path | str) -> None:
        """Write snapshot `tree_sha` into `directory`, which must exist and be empty."""
        if not _SHA1_HEX.fullmatch(tree_sha):
            raise SnapshotError(f"not a tree SHA: {tree_sha!r}")
        if not self._exists():
            raise SnapshotError(f"no snapshot store at {self.git_dir}")
        root = Path(directory).resolve()
        index = self.git_dir / "tmp" / uuid.uuid4().hex
        git = partial(_git, cwd=root, git_dir=self.git_dir, work_tree=root, index=index)
        try:
            # First, as git refuses a tree with paths that would leave the directory.
            git("read-tree", tree_sha)
            # `checkout-index` drops empty directories, so make them all here, parents first.
            # One that exists already is another name the filesystem takes for the same one.
            for record in git("ls-tree", "-r", "-t", "-z", tree_sha).split(b"\0")[:-1]:
                info, path = record.split(b"\t", 1)
                if info.startswith(b"040000 "):
                    os.mkdir(os.path.join(os.fsencode(root), path))
            # Without `-f`, files whose names collide are an error too.
            git("checkout-index", "-a")
        except OSError as error:
            raise SnapshotError(f"can't export {tree_sha} to {directory}: {error}") from error
        finally:
            index.unlink(missing_ok=True)

    def _exists(self) -> bool:
        return (self.git_dir / "HEAD").is_file()

    def _check_location(self, workspace: Path) -> None:
        """Refuse a store that a snapshot would include, or one inside the user's `.git`."""
        store = self.git_dir.resolve()
        for ancestor in (store, *store.parents):
            # By identity, not by spelling: the filesystem may ignore case.
            if ancestor.exists() and ancestor.samefile(workspace):
                above_store = store.parts[len(ancestor.parts) : -1]
                excluded = [p.casefold() for p in above_store if p.casefold() in EXCLUDED_NAMES]
                if excluded[:1] != [".agent-bisect"]:
                    raise SnapshotError(
                        f"the snapshot store {self.git_dir} is inside the workspace; "
                        "there it can only be under .agent-bisect/"
                    )

    def _create(self) -> None:
        if self._exists():
            return
        self.git_dir.parent.mkdir(parents=True, exist_ok=True)
        # Built beside its final place and renamed, so nobody sees half a store.
        # mkdtemp makes it 0700: it holds whatever secrets the workspace does.
        new = Path(tempfile.mkdtemp(prefix=f"{self.git_dir.name}.new-", dir=self.git_dir.parent))
        try:
            _git("init", "--quiet", "--bare", "--template=", "--object-format=sha1", cwd=new)
            git = partial(_git, cwd=new, git_dir=new)
            for key, value in _CONFIG.items():
                git("config", key, value)
            # git knows the empty tree without storing it, but `mktree` entries should resolve.
            git("mktree")
            for name in ("info", "indexes", "tmp"):
                (new / name).mkdir(exist_ok=True)
            (new / "info" / "attributes").write_text(_ATTRIBUTES)
            try:
                new.rename(self.git_dir)
            except OSError as error:
                # Another caller may have got there first.
                if not self._exists():
                    raise SnapshotError(
                        f"can't create the snapshot store at {self.git_dir}: {error}"
                    ) from error
        finally:
            shutil.rmtree(new, ignore_errors=True)  # already gone if the rename worked


def _git(
    *args: str,
    cwd: Path,
    git_dir: Path | None = None,
    work_tree: Path | None = None,
    index: Path | None = None,
    stdin: bytes = b"",
) -> bytes:
    """Run git, unaffected by the caller's git variables and config, and return its output."""
    # Inherited variables override `--git-dir`, and could point into the user's `.git`.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "LC_ALL": "C",
    }
    paths = {"GIT_DIR": git_dir, "GIT_WORK_TREE": work_tree, "GIT_INDEX_FILE": index}
    env |= {key: str(path) for key, path in paths.items() if path is not None}
    result = subprocess.run(
        ["git", *args], cwd=cwd, env=env, input=stdin, capture_output=True, check=False
    )
    # `update-index` exits 0 when it refuses a path, having left the file out.
    ignored = any(line.startswith(b"Ignoring path ") for line in result.stderr.splitlines())
    if result.returncode != 0 or ignored:
        stderr = result.stderr.decode(errors="replace").strip()
        raise SnapshotError(f"git {args[0]} failed: {stderr}")
    return result.stdout


def _list_workspace(root: Path) -> tuple[list[bytes], list[bytes]]:
    """The files and symlinks under `root`, and the directories with nothing in them.

    Paths are relative, "/"-separated bytes, spelled as they are on disk.
    """
    top = os.fsencode(root)
    files: list[bytes] = []
    empty_dirs: list[bytes] = []
    pending = [b""]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(os.path.join(top, directory)) as scan:
                entries = [e for e in scan if os.fsdecode(e.name).casefold() not in EXCLUDED_NAMES]
            if directory and not entries:
                empty_dirs.append(directory)
            for entry in entries:
                path = os.path.join(directory, entry.name)
                if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                    files.append(path)
                elif entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                else:
                    raise SnapshotError(
                        f"can't snapshot {os.fsdecode(path)}: not a file, directory or symlink"
                    )
        except OSError as error:
            raise SnapshotError(f"can't list the workspace: {error}") from error
    return files, empty_dirs


def _copy_index(cached: Path, copy: Path) -> None:
    """Copy a cached index, if there is one, along with its mtime.

    git rereads any file modified no earlier than the index, so the mtime matters.
    Both come from one open file: a concurrent snapshot replacing `cached` can't
    pair these entries with its newer mtime.
    """
    try:
        with cached.open("rb") as source:
            status = os.fstat(source.fileno())
            copy.write_bytes(source.read())
    except FileNotFoundError:
        return
    os.utime(copy, ns=(status.st_atime_ns, status.st_mtime_ns))


def _add_empty_dirs(git: Callable[..., bytes], tree: bytes, empty_dirs: list[bytes]) -> bytes:
    """Return `tree` with the empty directories added, which `write-tree` leaves out."""
    # Directory -> name -> "<mode> <type> <sha>".
    entries: defaultdict[bytes, dict[bytes, bytes]] = defaultdict(dict)
    for record in git("ls-tree", "-r", "-t", "-z", tree.decode()).split(b"\0")[:-1]:
        info, path = record.split(b"\t", 1)
        parent, _, name = path.rpartition(b"/")
        entries[parent][name] = info

    ancestors: set[bytes] = set()
    for path in empty_dirs:
        parent, _, name = path.rpartition(b"/")
        entries[parent][name] = b"040000 tree " + _EMPTY_TREE
        while path:
            path = path.rpartition(b"/")[0]
            ancestors.add(path)

    # Longest first, so a directory is rebuilt before its parent. The root, b"", comes last.
    for directory in sorted(ancestors, key=len, reverse=True):
        listing = _nul([info + b"\t" + name for name, info in entries[directory].items()])
        tree = git("mktree", "-z", stdin=listing).strip()
        if directory:
            parent, _, name = directory.rpartition(b"/")
            entries[parent][name] = b"040000 tree " + tree
    return tree


def _nul(items: list[bytes]) -> bytes:
    return b"".join(item + b"\0" for item in items)
