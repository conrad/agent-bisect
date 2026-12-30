"""The content-addressed blob store: each file is named after the SHA-256 of its contents.

Blobs live at `<root>/<sha[:2]>/<sha>`. They're written to `<root>/tmp/` first and
renamed into place, so a crash never leaves a partial blob under a blob's name.
"""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from agent_bisect.interfaces import JsonValue

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class BlobNotFoundError(LookupError):
    """No blob has this SHA-256 (or the string isn't a SHA-256 at all)."""


class CorruptBlobError(Exception):
    """A blob's contents no longer match its file name."""


class BlobStore:
    def __init__(self, root: Path | str) -> None:
        """`root` is the blobs directory itself. Nothing is created until the first write."""
        self.root = Path(root)

    def put(self, data: bytes) -> str:
        """Store `data`, if it isn't stored already, and return its SHA-256."""
        sha = hashlib.sha256(data).hexdigest()
        path = self._path(sha)
        # Compare contents, not just existence, so a damaged blob gets rewritten.
        if _holds(path, data):
            return sha
        path.parent.mkdir(parents=True, exist_ok=True)
        # Same filesystem as the destination, so the rename is atomic. A temp file
        # left by a hard kill stays out of the blob directories.
        tmp_dir = self.root / "tmp"
        tmp_dir.mkdir(exist_ok=True)
        # mkstemp creates the file 0600 and the rename keeps that: blobs hold conversations.
        fd, tmp = tempfile.mkstemp(dir=tmp_dir)
        try:
            with open(fd, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return sha

    def get(self, sha: str) -> bytes:
        """Return the blob named `sha`, after checking that its contents still match."""
        # Checked before building a path, so `sha` can't reach outside the store.
        if not _SHA256_HEX.fullmatch(sha):
            raise BlobNotFoundError(f"not a SHA-256 digest: {sha!r}")
        try:
            data = self._path(sha).read_bytes()
        except FileNotFoundError:
            raise BlobNotFoundError(f"no blob has SHA-256 {sha}") from None
        if hashlib.sha256(data).hexdigest() != sha:
            raise CorruptBlobError(f"blob {sha} is damaged: its contents don't match its name")
        return data

    def put_json(self, value: JsonValue) -> str:
        """Store `value` as canonical JSON, so that key order doesn't change the SHA-256."""
        # This encoding is a persisted format. Changing it means new writes no
        # longer deduplicate against existing blobs.
        text = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        )
        return self.put(text.encode())

    def _path(self, sha: str) -> Path:
        return self.root / sha[:2] / sha


def _holds(path: Path, data: bytes) -> bool:
    try:
        return path.read_bytes() == data
    except FileNotFoundError:
        return False
