"""Confines the file tools to one directory, the sandbox root.

There are two layers. `Jail.resolve` turns a model's path into plain names below the
root, following symlinks itself and refusing any step that would leave the root. The
other methods open those names one directory at a time, from a descriptor on the
root, with O_NOFOLLOW. So a mistake in the first layer, or a directory swapped for a
link after it, ends in an OSError and not in an escape.

Entries named `.git` or `.agent-bisect` are refused at any depth and in any letter
case: snapshots leave them out.
"""

import contextlib
import errno
import os
import stat
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, Self

from agent_bisect.snapshots import EXCLUDED_NAMES

type Parts = tuple[str, ...]
"""Plain names below the root. () is the root itself."""

_MAX_LINKS = 40
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class PathRejectedError(Exception):
    """The path isn't one the tools may use."""


class NotAFileError(Exception):
    """What's there is the wrong kind: a directory, FIFO, socket or device."""


class Jail:
    """Context manager. Entering opens `root`, and raises OSError if it isn't a directory."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._root_fd = -1

    def __enter__(self) -> Self:
        self._root_fd = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY)
        return self

    def __exit__(self, *exc_info: object) -> None:
        os.close(self._root_fd)
        self._root_fd = -1

    def resolve(self, path: str, *, file: bool = False) -> Parts:
        """Where `path`, relative to the root, leads once its symlinks are followed.

        Nothing there need exist. With `file`, a path or link target that ends like a
        directory's (`/` or `/.`) raises NotAFileError, as opening it would: the names
        returned can't show that. Messages don't quote link targets, which can hold the
        root's own path.
        """
        if "\0" in path:
            raise PathRejectedError(f"paths can't contain a NUL character: {path!r}")
        try:
            path.encode()
        except UnicodeEncodeError:
            raise PathRejectedError(f"the path can't be encoded as UTF-8: {path!r}") from None
        if path.startswith("/"):
            # Not quoted: it could be the root's own path, which differs from run to run.
            raise PathRejectedError(
                "absolute paths aren't allowed: give a path relative to the workspace"
            )
        pending = path.split("/")[::-1]  # the next component is last
        if ".." in pending:
            raise PathRejectedError(f"'..' isn't allowed in a path: {path!r}")

        parts: list[str] = []
        links = 0
        name = ""
        while pending:
            name = pending.pop()
            if name in ("", "."):
                continue
            if name == "..":  # from a link's target
                if not parts:
                    raise PathRejectedError(f"a symlink leads out of the workspace: {path!r}")
                parts.pop()
                continue
            if name.casefold() in EXCLUDED_NAMES:
                raise PathRejectedError(f".git and .agent-bisect are off limits: {path!r}")
            try:
                target = os.readlink("/".join([*parts, name]), dir_fd=self._root_fd)
            except OSError:
                # Not a link. If something else is wrong, opening it will say so.
                parts.append(name)
                continue
            links += 1
            if links > _MAX_LINKS:
                raise PathRejectedError(f"too many symlinks: {path!r}")
            if target.startswith("/"):
                raise PathRejectedError(f"a symlink has an absolute target: {path!r}")
            pending.extend(target.split("/")[::-1])
        if file and name in ("", ".", ".."):  # the last component
            raise NotAFileError("the path names a directory")
        return tuple(parts)

    def open_dir(self, parts: Parts, *, create: bool = False) -> int:
        """A descriptor on a directory, which the caller closes."""
        _check_plain(parts)
        fd = os.open(".", _DIRECTORY, dir_fd=self._root_fd)
        for name in parts:
            try:
                if create:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(name, dir_fd=fd)
                child = os.open(name, _DIRECTORY, dir_fd=fd)
            finally:
                os.close(fd)
            fd = child
        return fd

    def open_file(self, parts: Parts) -> BinaryIO:
        """Open a regular file for reading."""
        _check_plain(parts)
        if not parts:
            raise NotAFileError("the workspace root is a directory")
        directory = self.open_dir(parts[:-1])
        try:
            # Without O_NONBLOCK, opening a FIFO would wait for a writer.
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(parts[-1], flags, dir_fd=directory)
        except OSError as error:
            if error.errno == errno.EOPNOTSUPP:  # a socket
                raise NotAFileError("not a regular file") from None
            raise
        finally:
            os.close(directory)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise NotAFileError("not a regular file")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise

    def replace_file(self, parts: Parts, data: bytes) -> bool:
        """Put `data` in the file, in one rename. Return True if the file is new.

        Missing directories are made. An existing file keeps its permission bits.
        """
        _check_plain(parts)
        if not parts:
            raise NotAFileError("the workspace root is a directory")
        name = parts[-1]
        directory = self.open_dir(parts[:-1], create=True)
        try:
            try:
                mode = os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
            except FileNotFoundError:
                mode = None
            if mode is not None and not stat.S_ISREG(mode):
                raise NotAFileError("not a regular file")
            # In the same directory, so the rename is atomic.
            temporary = f".{uuid.uuid4().hex}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(temporary, flags, 0o666, dir_fd=directory)
            try:
                with open(fd, "wb") as file:
                    if mode is not None:
                        os.fchmod(file.fileno(), mode & 0o777)
                    file.write(data)
                os.rename(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            except BaseException:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=directory)
                raise
            return mode is None
        finally:
            os.close(directory)

    def remove(self, parts: Parts) -> None:
        """Delete the entry: of a link, the link itself and not its target.

        Nothing happens if it, or a directory above it, is missing. A directory raises
        OSError.
        """
        _check_plain(parts)
        if not parts:
            raise NotAFileError("the workspace root is a directory")
        with contextlib.suppress(FileNotFoundError):
            directory = self.open_dir(parts[:-1])
            try:
                os.unlink(parts[-1], dir_fd=directory)
            finally:
                os.close(directory)

    def walk_files(self, parts: Parts) -> Iterator[Parts]:
        """The regular files under a directory, in an order that doesn't vary.

        A directory's files come first, then its subdirectories, each sorted by name.
        Symlinks, excluded names and subdirectories that can't be opened are skipped.
        """
        pending = [parts]
        while pending:
            directory = pending.pop()
            try:
                files, subdirectories = self._list(directory)
            except OSError as error:
                if directory != parts:
                    continue
                if isinstance(error, NotADirectoryError):  # a FIFO or the like
                    raise NotAFileError("not a file or directory") from None
                raise
            for name in files:
                yield (*directory, name)
            pending.extend((*directory, name) for name in reversed(subdirectories))

    def _list(self, parts: Parts) -> tuple[list[str], list[str]]:
        """The names of a directory's regular files and of its subdirectories."""
        fd = self.open_dir(parts)
        try:
            with os.scandir(fd) as scan:
                entries = [e for e in scan if e.name.casefold() not in EXCLUDED_NAMES]
            files = sorted(e.name for e in entries if e.is_file(follow_symlinks=False))
            subdirectories = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
        finally:
            os.close(fd)
        return files, subdirectories


def _check_plain(parts: Parts) -> None:
    """O_NOFOLLOW guards one name: `..`, or a name with a `/` in it, would get past it."""
    for name in parts:
        if name in ("", ".", "..") or "/" in name:
            raise PathRejectedError(f"not a plain name: {name!r}")
