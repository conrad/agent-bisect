"""Step 5: tree mounter (and invariant I2)."""

import ctypes
import os
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings

from agent_bisect import mounter as mounter_module
from agent_bisect.mounter import MountError, TreeMounter
from agent_bisect.snapshots import SnapshotError, SnapshotStore
from fixtures.trees import File, Node, build, describe, directories, nodes

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


@pytest.fixture
def store(tmp_path: Path) -> SnapshotStore:
    return SnapshotStore(tmp_path / ".agent-bisect" / "git")


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return tmp_path / ".agent-bisect" / "trees"


@pytest.fixture
def mounter(store: SnapshotStore, cache: Path) -> TreeMounter:
    return TreeMounter(store, cache)


SAMPLE: dict[str, Node] = {
    "a.txt": File(b"one\n", False),
    "run.sh": File(b"#!/bin/sh\n", True),
    "dir": {"b.txt": File(b"two\n", False), "sub": {"c.txt": File(b"three\n", False)}},
    "empty": {},
    "link": "dir/b.txt",
}


@pytest.fixture
def sha(tmp_path: Path, store: SnapshotStore) -> str:
    """A snapshot of `SAMPLE`."""
    return snapshot_of(store, tmp_path / "ws", SAMPLE)


def snapshot_of(store: SnapshotStore, workspace: Path, tree: dict[str, Node]) -> str:
    workspace.mkdir()
    build(workspace, tree)
    return store.snapshot(workspace)


def names_in(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


# --- I2: mounting a snapshot gives back the same tree ----------------------------


def assert_i2(scratch: Path, tree: dict[str, Node]) -> str:
    original, copy = scratch / "original", scratch / "copy"
    store = SnapshotStore(scratch / ".agent-bisect" / "git")
    sha = snapshot_of(store, original, tree)

    TreeMounter(store, scratch / ".agent-bisect" / "trees").mount(sha, copy)

    assert describe(copy) == describe(original) == tree
    assert store.snapshot(copy) == sha
    return sha


@settings(deadline=None, max_examples=50)
@given(tree=directories(nodes))
def test_mounting_a_snapshot_gives_back_the_tree(tree: dict[str, Node]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        assert_i2(Path(directory), tree)


EXAMPLES: dict[str, dict[str, Node]] = {
    "nested-empty-directories": {"a": {"b": {"c": {}}, "d": {}}, "e": {}},
    "dangling-symlink": {"link": "nowhere/at/all"},
    "awkward-names": {
        "-x": File(b"x", False),
        "git~1": File(b"y", False),
        "new\nline": {"-x": File(b"z", True), "new\nline": {}},
    },
    "crlf-and-nul": {"crlf": File(b"a\r\nb\r\n", False), "nul": File(b"\0\r\n\0", False)},
    "gitattributes": {
        ".gitattributes": File(b"*.txt eol=crlf ident export-ignore\n", False),
        "a.txt": File(b"a\n$Id$\n", False),
    },
}


@pytest.mark.parametrize("name", EXAMPLES)
def test_awkward_trees_are_mounted_exactly(tmp_path: Path, name: str) -> None:
    assert_i2(tmp_path, EXAMPLES[name])


def test_empty_workspace(tmp_path: Path) -> None:
    assert assert_i2(tmp_path, {}) == EMPTY_TREE


def test_restrictive_umask(tmp_path: Path) -> None:
    previous = os.umask(0o077)
    try:
        assert_i2(tmp_path, SAMPLE)
    finally:
        os.umask(previous)


def stored(store: SnapshotStore, *args: str, stdin: bytes) -> str:
    """Write an object straight into the store, for trees no snapshot here could give."""
    result = subprocess.run(
        ["git", "--git-dir", str(store.git_dir), *args],
        input=stdin,
        capture_output=True,
        check=True,
    )
    return result.stdout.decode().strip()


@pytest.mark.parametrize("kind", ["files", "directories"])
def test_names_that_collide_are_an_error(
    tmp_path: Path, store: SnapshotStore, mounter: TreeMounter, cache: Path, kind: str
) -> None:
    (tmp_path / "probe").touch()
    if not (tmp_path / "PROBE").exists():
        pytest.skip("the filesystem is case-sensitive")
    snapshot_of(store, tmp_path / "ws", {})
    blob = stored(store, "hash-object", "-w", "--stdin", stdin=b"data")
    if kind == "files":
        entries = [f"100644 blob {blob}\tA", f"100644 blob {blob}\ta"]
    else:
        inner = [
            stored(store, "mktree", stdin=f"100644 blob {blob}\t{name}\n".encode())
            for name in ("x", "y")
        ]
        entries = [f"040000 tree {inner[0]}\tA", f"040000 tree {inner[1]}\ta"]
    tree = stored(store, "mktree", stdin="".join(f"{entry}\n" for entry in entries).encode())

    with pytest.raises(SnapshotError):
        mounter.mount(tree, tmp_path / "dest")

    assert names_in(cache) == []
    assert not (tmp_path / "dest").exists()


# --- The cache ------------------------------------------------------------------


def test_first_mount_fills_the_cache(
    tmp_path: Path, mounter: TreeMounter, cache: Path, sha: str
) -> None:
    assert not cache.exists()
    mounter.mount(sha, tmp_path / "dest")
    assert names_in(cache) == [sha]
    assert describe(cache / sha) == SAMPLE
    assert cache.stat().st_mode & 0o777 == 0o700


def test_a_cached_mount_does_not_need_the_store(
    tmp_path: Path, store: SnapshotStore, mounter: TreeMounter, sha: str
) -> None:
    mounter.mount(sha, tmp_path / "first")
    shutil.rmtree(store.git_dir)
    mounter.mount(sha, tmp_path / "second")
    assert describe(tmp_path / "second") == SAMPLE


def test_a_missing_destination_is_created_private(
    tmp_path: Path, mounter: TreeMounter, sha: str
) -> None:
    dest = tmp_path / "missing" / "parents" / "dest"
    mounter.mount(sha, dest)
    assert describe(dest) == SAMPLE
    assert dest.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("clone", [("cp", "-cR"), ("false",)], ids=["clone", "plain-copy"])
def test_an_existing_destination_keeps_its_mode(
    tmp_path: Path,
    mounter: TreeMounter,
    sha: str,
    clone: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mounter_module, "_CLONE", clone)
    dest = tmp_path / "dest"
    dest.mkdir()
    dest.chmod(0o755)
    mounter.mount(sha, dest)
    assert dest.stat().st_mode & 0o777 == 0o755


def test_a_failed_materialization_leaves_nothing(
    tmp_path: Path,
    store: SnapshotStore,
    mounter: TreeMounter,
    cache: Path,
    sha: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(tree_sha: str, directory: Path | str) -> None:
        (Path(directory) / "half").write_bytes(b"written")
        raise SnapshotError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(store, "export", fail)
        with pytest.raises(SnapshotError, match="injected"):
            mounter.mount(sha, tmp_path / "dest")

    assert names_in(cache) == []
    assert not (tmp_path / "dest").exists()
    mounter.mount(sha, tmp_path / "dest")
    assert describe(tmp_path / "dest") == SAMPLE


def test_a_leftover_staging_directory_is_ignored(
    tmp_path: Path, mounter: TreeMounter, cache: Path, sha: str
) -> None:
    (cache / f"{sha}.new-x").mkdir(parents=True)
    (cache / f"{sha}.new-x" / "junk").write_bytes(b"junk")
    mounter.mount(sha, tmp_path / "dest")
    assert describe(tmp_path / "dest") == SAMPLE


def test_concurrent_first_mounts(
    tmp_path: Path, store: SnapshotStore, cache: Path, sha: str
) -> None:
    barrier = threading.Barrier(8, timeout=10)
    errors: list[BaseException] = []

    def mount(number: int) -> None:
        try:
            own = TreeMounter(store, cache)
            barrier.wait()
            own.mount(sha, tmp_path / f"dest{number}")
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=mount, args=(number,)) for number in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert [describe(tmp_path / f"dest{number}") for number in range(8)] == [SAMPLE] * 8
    assert names_in(cache) == [sha]


def test_an_entry_another_caller_made_first_is_used(
    tmp_path: Path,
    store: SnapshotStore,
    mounter: TreeMounter,
    cache: Path,
    sha: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    export = store.export

    def lose_the_race(tree_sha: str, directory: Path | str) -> None:
        export(tree_sha, directory)
        (cache / tree_sha).mkdir()
        export(tree_sha, cache / tree_sha)

    monkeypatch.setattr(store, "export", lose_the_race)

    mounter.mount(sha, tmp_path / "dest")

    assert describe(tmp_path / "dest") == SAMPLE
    assert names_in(cache) == [sha]


def test_something_else_where_the_entry_should_be(
    tmp_path: Path, mounter: TreeMounter, cache: Path, sha: str
) -> None:
    cache.mkdir(parents=True)
    (cache / sha).write_bytes(b"unrelated")

    with pytest.raises(MountError, match="can't mount"):
        mounter.mount(sha, tmp_path / "dest")

    assert names_in(cache) == [sha]
    assert not (tmp_path / "dest").exists()


@pytest.mark.parametrize("kind", ["unknown", "blob"])
def test_a_sha_that_is_no_tree(
    tmp_path: Path,
    store: SnapshotStore,
    mounter: TreeMounter,
    cache: Path,
    sha: str,
    kind: str,
) -> None:
    bad = "0" * 40
    if kind == "blob":
        bad = stored(store, "hash-object", "-w", "--stdin", stdin=b"a blob")

    with pytest.raises(SnapshotError):
        mounter.mount(bad, tmp_path / "dest")

    assert names_in(cache) == []
    assert not (tmp_path / "dest").exists()


@pytest.mark.parametrize(
    "bad",
    ["HEAD", "../x", "", "A" * 40, EMPTY_TREE + "\n"],
    ids=["ref", "path", "empty", "uppercase", "trailing-newline"],
)
def test_a_malformed_sha(
    tmp_path: Path, mounter: TreeMounter, cache: Path, sha: str, bad: str
) -> None:
    with pytest.raises(MountError, match="not a tree SHA"):
        mounter.mount(bad, tmp_path / "dest")
    assert not cache.exists()
    assert not (tmp_path / "dest").exists()


def test_mounting_before_any_snapshot(tmp_path: Path, mounter: TreeMounter) -> None:
    with pytest.raises(SnapshotError, match="no snapshot store"):
        mounter.mount(EMPTY_TREE, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


def test_export_rejects_a_malformed_sha(tmp_path: Path, store: SnapshotStore, sha: str) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(SnapshotError, match="not a tree SHA"):
        store.export("HEAD", dest)
    assert names_in(dest) == []


# --- Mounting into a directory that isn't empty fails ---------------------------


@pytest.mark.parametrize("kind", ["file", "directory", ".git", ".agent-bisect"])
def test_non_empty_destination(
    tmp_path: Path, mounter: TreeMounter, cache: Path, sha: str, kind: str
) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    if kind == "file":
        (dest / "mine").write_bytes(b"keep")
    else:
        (dest / kind).mkdir()
    before = describe(dest)

    with pytest.raises(MountError, match="isn't empty"):
        mounter.mount(sha, dest)

    assert describe(dest) == before
    assert not (cache / sha).exists()


@pytest.mark.parametrize("kind", ["file", "dangling-symlink"])
def test_destination_that_is_no_directory(
    tmp_path: Path, mounter: TreeMounter, sha: str, kind: str
) -> None:
    dest = tmp_path / "dest"
    if kind == "file":
        dest.write_bytes(b"keep")
    else:
        dest.symlink_to(tmp_path / "gone")

    with pytest.raises(MountError, match="isn't a directory"):
        mounter.mount(sha, dest)

    assert not (tmp_path / "gone").exists()


def test_destination_that_cannot_be_made(tmp_path: Path, mounter: TreeMounter, sha: str) -> None:
    (tmp_path / "file").write_bytes(b"keep")
    with pytest.raises(MountError, match="can't mount"):
        mounter.mount(sha, tmp_path / "file" / "dest")


def test_symlink_to_an_empty_directory(tmp_path: Path, mounter: TreeMounter, sha: str) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "dest").symlink_to(tmp_path / "real")
    mounter.mount(sha, tmp_path / "dest")
    assert (tmp_path / "dest").is_symlink()
    assert describe(tmp_path / "real") == SAMPLE


@pytest.mark.parametrize("spelling", ["plain", "symlink"])
def test_destination_inside_the_cache(
    tmp_path: Path, mounter: TreeMounter, cache: Path, sha: str, spelling: str
) -> None:
    root = cache
    if spelling == "symlink":
        root = tmp_path / "alias"
        root.symlink_to(cache)

    for dest in (root, root / "dest", root / "a" / "b"):
        with pytest.raises(MountError, match="overlap"):
            mounter.mount(sha, dest)

    assert names_in(cache) == []


def test_cache_inside_the_destination(tmp_path: Path, store: SnapshotStore, sha: str) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(MountError, match="overlap"):
        TreeMounter(store, dest / "a" / "trees").mount(sha, dest)
    assert names_in(dest / "a" / "trees") == []


# --- Changing a file in one clone never affects the cache or another clone ------


def change_everything(clone: Path) -> None:
    with (clone / "a.txt").open("r+b") as file:  # in place, not a new file
        file.write(b"ONE")
    with (clone / "run.sh").open("ab") as file:
        file.write(b"echo more\n")
    (clone / "dir" / "sub" / "c.txt").chmod(0o755)
    (clone / "link").write_bytes(b"through the symlink\n")
    (clone / "dir" / "new").write_bytes(b"new")
    (clone / "empty" / "new").write_bytes(b"new")


def assert_clones_are_isolated(tmp_path: Path, mounter: TreeMounter, entry: Path, sha: str) -> None:
    first, second, third = (tmp_path / name for name in ("first", "second", "third"))
    mounter.mount(sha, first)
    mounter.mount(sha, second)

    change_everything(first)
    assert describe(second) == describe(entry) == SAMPLE
    (first / "a.txt").unlink()

    assert describe(second) == describe(entry) == SAMPLE
    mounter.mount(sha, third)
    assert describe(third) == SAMPLE


def test_changing_a_clone_affects_nothing_else(
    tmp_path: Path, mounter: TreeMounter, cache: Path, sha: str
) -> None:
    assert_clones_are_isolated(tmp_path, mounter, cache / sha, sha)


# --- The fallback to a plain copy -----------------------------------------------


def record_copies(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The commands run from now on, leaving out git's."""
    commands: list[list[str]] = []
    run: Callable[..., Any] = subprocess.run

    def recording(args: Sequence[str], **kwargs: Any) -> Any:
        if args[0] != "git":
            commands.append(list(args))
        return run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    return commands


def shell(script: str) -> tuple[str, ...]:
    """A stand-in for `cp`, where `$1` is the source and `$2` the destination."""
    return ("sh", "-c", script, "sh")


def test_a_normal_mount_clones(
    tmp_path: Path, mounter: TreeMounter, sha: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = record_copies(monkeypatch)
    mounter.mount(sha, tmp_path / "dest")
    assert [command[:-2] for command in commands] == [["cp", "-cR"]]


@pytest.mark.parametrize("clone", [("false",), ("/no/such/cp",)], ids=["fails", "missing"])
def test_falls_back_to_a_plain_copy(
    tmp_path: Path,
    store: SnapshotStore,
    mounter: TreeMounter,
    sha: str,
    clone: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mounter_module, "_CLONE", clone)
    commands = record_copies(monkeypatch)

    mounter.mount(sha, tmp_path / "dest")

    assert [command[:-2] for command in commands] == [list(clone), ["cp", "-R"]]
    assert describe(tmp_path / "dest") == SAMPLE
    assert store.snapshot(tmp_path / "dest") == sha


def test_what_a_failed_clone_left_is_removed(
    tmp_path: Path, mounter: TreeMounter, sha: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"keep")
    junk = f'echo >"$2/junk"; mkdir "$2/d"; echo >"$2/d/x"; ln -s "{outside}" "$2/out"; exit 1'
    monkeypatch.setattr(mounter_module, "_CLONE", shell(junk))

    mounter.mount(sha, tmp_path / "dest")

    assert describe(tmp_path / "dest") == SAMPLE
    assert names_in(outside) == ["keep"]


def test_both_copies_failing(
    tmp_path: Path,
    mounter: TreeMounter,
    cache: Path,
    sha: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mounter_module, "_CLONE", ("false",))
    monkeypatch.setattr(mounter_module, "_COPY", shell('echo >"$2/junk"; echo boom >&2; exit 1'))

    with pytest.raises(MountError, match="boom"):
        mounter.mount(sha, tmp_path / "dest")

    assert names_in(tmp_path / "dest") == []
    assert describe(cache / sha) == SAMPLE


def test_changing_a_plain_copy_affects_nothing_else(
    tmp_path: Path,
    mounter: TreeMounter,
    cache: Path,
    sha: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mounter_module, "_CLONE", ("false",))
    assert_clones_are_isolated(tmp_path, mounter, cache / sha, sha)


# --- Milestone 1 acceptance -----------------------------------------------------


def test_restoring_step_4_of_10_mutations(
    tmp_path: Path, store: SnapshotStore, mounter: TreeMounter
) -> None:
    ws = tmp_path / "ws"
    snapshot_of(store, ws, SAMPLE)

    def retarget() -> None:
        (ws / "link").unlink()
        (ws / "link").symlink_to("z.txt")

    def file_to_directory() -> None:
        (ws / "z.txt").unlink()
        (ws / "z.txt").mkdir()
        (ws / "z.txt" / "inner").write_bytes(b"inner\n")

    mutations: list[Callable[[], object]] = [
        lambda: (ws / "a.txt").write_bytes(b"edited\r\n"),
        lambda: (ws / "dir" / "new.txt").write_bytes(b"added\n"),
        lambda: (ws / "dir" / "b.txt").unlink(),
        lambda: (ws / "a.txt").rename(ws / "z.txt"),
        lambda: (ws / "dir" / "sub" / "c.txt").chmod(0o755),
        lambda: (ws / "run.sh").chmod(0o644),
        retarget,
        lambda: (ws / "dir" / "empty-too").mkdir(),
        file_to_directory,
        lambda: (ws / "binary").write_bytes(bytes(range(256)) * 4),
    ]
    steps: list[tuple[str, dict[str, Node]]] = []
    for mutate in mutations:
        mutate()
        steps.append((store.snapshot(ws), describe(ws)))
    assert len({sha for sha, _ in steps}) == 10

    sha, record = steps[3]
    mounter.mount(sha, tmp_path / "restored")

    assert describe(tmp_path / "restored") == record
    assert store.snapshot(tmp_path / "restored") == sha
    assert record != steps[9][1]


# --- Budgets --------------------------------------------------------------------


@pytest.mark.bench
def test_mounting_a_cached_tree_is_fast(
    tmp_path: Path, store: SnapshotStore, mounter: TreeMounter
) -> None:
    ws = tmp_path / "ws"
    for number in range(10_000):
        path = ws / f"d{number % 100:02}" / f"f{number}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"file {number}\n".encode() * 20)
    sha = store.snapshot(ws)

    start = time.perf_counter()
    mounter.mount(sha, tmp_path / "first")
    first = time.perf_counter() - start

    times: list[float] = []
    for round_ in range(5):
        dest = tmp_path / f"dest{round_}"
        start = time.perf_counter()
        mounter.mount(sha, dest)
        times.append(time.perf_counter() - start)
        shutil.rmtree(dest)

    median = statistics.median(times)
    print(
        f"\nmount of 10,000 files: first {first * 1000:.0f} ms; cached "
        f"{', '.join(f'{t * 1000:.0f}' for t in times)} ms; median {median * 1000:.0f} ms"
    )
    assert median < 1


class _AttrList(ctypes.Structure):
    _fields_ = (
        ("bitmapcount", ctypes.c_ushort),
        ("reserved", ctypes.c_uint16),
        ("commonattr", ctypes.c_uint32),
        ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32),
        ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    )


def private_size(path: Path) -> int:
    """The bytes of a file that it shares with no other file (APFS, `getattrlist(2)`).

    Free space can't show this: it didn't move when 100 MB was written.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    wanted = _AttrList(bitmapcount=5, forkattr=0x8)  # ATTR_CMNEXT_PRIVATESIZE
    result = ctypes.create_string_buffer(struct.calcsize("=Iq"))
    options = 0x1 | 0x20  # FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED
    if libc.getattrlist(
        os.fsencode(path),
        ctypes.byref(wanted),
        result,
        ctypes.c_size_t(len(result)),
        ctypes.c_ulong(options),
    ):
        raise OSError(ctypes.get_errno(), f"getattrlist failed for {path}")
    _, size = struct.unpack("=Iq", result.raw)
    return size


def total_private_size(directory: Path) -> int:
    return sum(private_size(path) for path in directory.rglob("*") if not path.is_dir())


@pytest.mark.bench
@pytest.mark.skipif(sys.platform != "darwin", reason="clones are measured through APFS")
def test_8_clones_of_a_1_gb_tree_add_little_disk_use(tmp_path: Path) -> None:
    free = shutil.disk_usage(tmp_path).free
    if free < 15 * 2**30:
        pytest.skip(f"needs 15 GiB free, has {free / 2**30:.1f} GiB")

    # Removed at once: pytest keeps `tmp_path` between runs.
    with tempfile.TemporaryDirectory(dir=tmp_path) as directory:
        scratch = Path(directory)
        ws = scratch / "ws"
        for number in range(1024):
            path = ws / f"d{number % 16:02}" / f"f{number}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(os.urandom(2**20))
        store = SnapshotStore(scratch / ".agent-bisect" / "git")
        sha = store.snapshot(ws)
        shutil.rmtree(ws)
        mounter = TreeMounter(store, scratch / ".agent-bisect" / "trees")
        clones = [scratch / f"clone{number}" for number in range(8)]

        mounter.mount(sha, clones[0])

        # A plain copy shares nothing, so this shows that the measurement works.
        control = scratch / "control"
        control.write_bytes((clones[0] / "d00" / "f0").read_bytes())
        os.sync()
        assert private_size(control) >= 2**20
        # Checked before the rest, so a failure to clone doesn't write 8 GB.
        assert total_private_size(clones[0]) < 50_000_000

        for clone in clones[1:]:
            mounter.mount(sha, clone)
        os.sync()
        total = sum(total_private_size(clone) for clone in clones)

        print(f"\n8 clones of a 1 GB tree hold {total / 1e6:.3f} MB of their own")
        assert total < 50_000_000
