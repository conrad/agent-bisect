"""Step 3: content-addressed blob store (and invariant I4)."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent_bisect.blobs import BlobNotFoundError, BlobStore, CorruptBlobError
from agent_bisect.interfaces import JsonValue

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda children: st.lists(children) | st.dictionaries(st.text(), children),
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "blobs"


@pytest.fixture
def store(root: Path) -> BlobStore:
    return BlobStore(root)


def sha_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob_path(root: Path, data: bytes) -> Path:
    sha = sha_of(data)
    return root / sha[:2] / sha


def files_under(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if path.is_file()]


def assert_i4(root: Path) -> None:
    """Every blob is named after the SHA-256 of its contents. Temp files aren't blobs."""
    for path in files_under(root):
        if path.parent == root / "tmp":
            continue
        assert path.name == sha_of(path.read_bytes())
        assert path.parent == root / path.name[:2]


# --- Round trips ----------------------------------------------------------------


@pytest.mark.parametrize("data", [b"", bytes(range(256))], ids=["empty", "all-byte-values"])
def test_bytes_round_trip(store: BlobStore, root: Path, data: bytes) -> None:
    sha = store.put(data)
    assert sha == sha_of(data)
    assert blob_path(root, data).read_bytes() == data
    assert store.get(sha) == data


def test_json_round_trip(store: BlobStore) -> None:
    value: JsonValue = {
        "text": "héllo ✓",
        "nothing": None,
        "flags": [True, False],
        "numbers": {"int": -3, "float": 0.1},
    }
    assert json.loads(store.get(store.put_json(value))) == value


@settings(deadline=None)
@given(data=st.binary())
def test_any_bytes_round_trip(data: bytes) -> None:
    with tempfile.TemporaryDirectory() as directory:
        store = BlobStore(directory)
        assert store.get(store.put(data)) == data


@settings(deadline=None)
@given(value=json_values)
def test_any_json_round_trips(value: JsonValue) -> None:
    with tempfile.TemporaryDirectory() as directory:
        store = BlobStore(directory)
        assert json.loads(store.get(store.put_json(value))) == value


def test_another_store_reads_what_was_written(root: Path) -> None:
    sha = BlobStore(root).put(b"shared")
    assert BlobStore(root).get(sha) == b"shared"


# --- Deduplication --------------------------------------------------------------


def test_same_content_twice_creates_one_file(store: BlobStore, root: Path) -> None:
    assert store.put(b"same") == store.put(b"same")
    assert files_under(root) == [blob_path(root, b"same")]
    assert files_under(root / "tmp") == []


def test_second_put_does_not_rewrite(store: BlobStore, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = store.put(b"same")

    def fail(*args: object) -> None:
        raise OSError("rewrote an intact blob")

    monkeypatch.setattr(os, "replace", fail)
    assert store.put(b"same") == sha


def test_concurrent_puts_of_the_same_content(root: Path) -> None:
    data = b"x" * 100_000
    barrier = threading.Barrier(8, timeout=10)
    errors: list[BaseException] = []

    def put() -> None:
        try:
            store = BlobStore(root)
            barrier.wait()
            store.put(data)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=put) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert files_under(root) == [blob_path(root, data)]
    assert_i4(root)


# --- Canonical JSON -------------------------------------------------------------


def test_key_order_does_not_change_the_sha(store: BlobStore, root: Path) -> None:
    first: JsonValue = {"a": 1, "b": {"c": 2, "d": [{"e": 3, "f": 4}]}}
    second: JsonValue = {"b": {"d": [{"f": 4, "e": 3}], "c": 2}, "a": 1}
    assert store.put_json(first) == store.put_json(second)
    assert len(files_under(root)) == 1


def test_json_encoding_is_pinned(store: BlobStore) -> None:
    sha = store.put_json({"b": [1, 2.5, True, None], "a": "é"})
    assert store.get(sha) == b'{"a":"\\u00e9","b":[1,2.5,true,null]}'


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_are_rejected(store: BlobStore, root: Path, number: float) -> None:
    with pytest.raises(ValueError, match="JSON compliant"):
        store.put_json({"x": number})
    assert files_under(root) == []


# --- Unknown SHA ----------------------------------------------------------------


def test_get_unknown_sha(store: BlobStore) -> None:
    unknown = sha_of(b"never stored")
    with pytest.raises(BlobNotFoundError, match=f"no blob has SHA-256 {unknown}"):
        store.get(unknown)
    store.put(b"something else")
    with pytest.raises(BlobNotFoundError, match=f"no blob has SHA-256 {unknown}"):
        store.get(unknown)


@pytest.mark.parametrize(
    "malformed",
    ["", "abc123", sha_of(b"stored").upper(), sha_of(b"stored") + "\n", "../../etc/passwd"],
    ids=["empty", "short", "uppercase", "trailing-newline", "path-traversal"],
)
def test_get_malformed_sha(store: BlobStore, malformed: str) -> None:
    store.put(b"stored")
    with pytest.raises(BlobNotFoundError, match="not a SHA-256 digest"):
        store.get(malformed)


# --- I4: blobs can't be corrupted -----------------------------------------------


@pytest.mark.parametrize("raised", [OSError, KeyboardInterrupt])
def test_crash_between_write_and_rename(
    store: BlobStore,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: type[BaseException],
) -> None:
    data = b"interrupted"
    written: list[bytes] = []

    def crash(source: str, destination: Path) -> None:
        written.append(Path(source).read_bytes())
        raise raised("injected")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", crash)
        with pytest.raises(raised, match="injected"):
            store.put(data)

    assert written == [data]  # the crash really came after the write
    assert not blob_path(root, data).exists()
    assert files_under(root) == []
    with pytest.raises(BlobNotFoundError):
        store.get(sha_of(data))
    assert store.get(store.put(data)) == data


def test_hard_kill_between_write_and_rename(store: BlobStore, root: Path) -> None:
    data = b"killed"
    script = """
import os, sys
from agent_bisect.blobs import BlobStore
os.replace = lambda *args, **kwargs: os._exit(17)
BlobStore(sys.argv[1]).put(sys.argv[2].encode())
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(root), data.decode()], check=False, timeout=30
    )

    assert result.returncode == 17
    # The temp file is left behind, complete, but it isn't a blob.
    assert [path.read_bytes() for path in files_under(root / "tmp")] == [data]
    assert not blob_path(root, data).exists()
    with pytest.raises(BlobNotFoundError):
        store.get(sha_of(data))
    assert_i4(root)
    assert store.get(store.put(data)) == data
    assert_i4(root)


def test_failed_fsync_leaves_nothing(
    store: BlobStore, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="disk full"):
        store.put(b"unsynced")
    assert files_under(root) == []


def test_damaged_blob_is_reported_and_repaired(store: BlobStore, root: Path) -> None:
    data = b"original"
    sha = store.put(data)
    blob_path(root, data).write_bytes(b"orig")

    with pytest.raises(CorruptBlobError, match=sha):
        store.get(sha)
    assert store.put(data) == sha
    assert store.get(sha) == data
    assert_i4(root)
