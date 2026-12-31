"""Mounting a snapshot: putting its tree into a directory of its own.

The first mount of a snapshot writes it to `<cache_dir>/<tree sha>/`. Every mount,
that one included, then gets an APFS clone of that directory (`cp -cR`), or a plain
copy if that fails. An entry is built in `<cache_dir>/<tree sha>.new-*` and renamed
into place, so one that exists is complete. The cache directory is `0700`, as it
holds whatever secrets the workspaces do.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from agent_bisect.snapshots import SnapshotStore

_SHA1_HEX = re.compile(r"[0-9a-f]{40}")
_CLONE = ("cp", "-cR")
_COPY = ("cp", "-R")


class MountError(Exception):
    """The SHA or the destination can't be used, or the copy failed."""


class TreeMounter:
    def __init__(self, store: SnapshotStore, cache_dir: Path | str) -> None:
        """`cache_dir` is the cache itself. Nothing is created until the first mount."""
        self.store = store
        self.cache_dir = Path(cache_dir).absolute()

    def mount(self, tree_sha: str, dest: Path | str) -> None:
        """Put snapshot `tree_sha` into `dest`, which must be missing or an empty directory."""
        # Checked before building a path, so `tree_sha` can't reach outside the cache.
        if not _SHA1_HEX.fullmatch(tree_sha):
            raise MountError(f"not a tree SHA: {tree_sha!r}")
        target = Path(dest).absolute()
        try:
            self.cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._check_destination(target)
            entry = self._cached(tree_sha)
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            _copy(entry, target)
        except OSError as error:
            raise MountError(f"can't mount {tree_sha} at {dest}: {error}") from error

    def _check_destination(self, dest: Path) -> None:
        if _within(dest, self.cache_dir) or _within(self.cache_dir, dest):
            raise MountError(f"the destination {dest} and the cache {self.cache_dir} overlap")
        if dest.is_dir():
            if any(dest.iterdir()):
                raise MountError(f"the destination isn't empty: {dest}")
        elif dest.exists() or dest.is_symlink():
            raise MountError(f"the destination isn't a directory: {dest}")

    def _cached(self, tree_sha: str) -> Path:
        """The cache entry for `tree_sha`, made first if there isn't one."""
        entry = self.cache_dir / tree_sha
        if entry.is_dir():
            return entry
        new = Path(tempfile.mkdtemp(prefix=f"{tree_sha}.new-", dir=self.cache_dir))
        try:
            self.store.export(tree_sha, new)
            try:
                new.rename(entry)
            except OSError:
                # Another caller may have got there first.
                if not entry.is_dir():
                    raise
        finally:
            shutil.rmtree(new, ignore_errors=True)  # already gone if the rename worked
        return entry


def _within(path: Path, directory: Path) -> bool:
    """Whether `path` is `directory` or somewhere inside it."""
    if not directory.exists():
        return False
    resolved = path.resolve()
    # By identity, not by spelling: the filesystem may ignore case.
    return any(p.exists() and p.samefile(directory) for p in (resolved, *resolved.parents))


def _copy(entry: Path, dest: Path) -> None:
    """Fill the empty directory `dest` with what's in `entry`, cloned if possible."""
    # The `/.` copies what's in the entry, not the entry itself. `Path` would drop it.
    source = os.path.join(entry, ".")
    if _run([*_CLONE, source, str(dest)]) is None:
        return
    _empty(dest)
    error = _run([*_COPY, source, str(dest)])
    if error is not None:
        _empty(dest)
        raise MountError(f"can't copy {entry} to {dest}: {error}")


def _run(command: list[str]) -> str | None:
    """Run `command`, and return why it failed, if it did."""
    try:
        result = subprocess.run(command, capture_output=True, check=False)
    except OSError as error:
        return str(error)
    if result.returncode == 0:
        return None
    return result.stderr.decode(errors="replace").strip()


def _empty(directory: Path) -> None:
    for path in directory.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
