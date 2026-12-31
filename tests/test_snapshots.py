"""Step 4: tree snapshotter (and invariant I1)."""

import hashlib
import os
import statistics
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent_bisect.snapshots import Changes, SnapshotError, SnapshotStore

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
NFC_NAME = unicodedata.normalize("NFC", "é.txt")
NFD_NAME = unicodedata.normalize("NFD", "é.txt")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    path = tmp_path / "ws"
    path.mkdir()
    return path


@pytest.fixture
def store(tmp_path: Path) -> SnapshotStore:
    return SnapshotStore(tmp_path / ".agent-bisect" / "git")


def write(root: Path, name: str, data: bytes = b"data\n") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def git_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return env | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(*args: str | Path, cwd: Path) -> bytes:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    result = subprocess.run(
        ["git", *identity, *args], cwd=cwd, env=git_env(), capture_output=True, check=True
    )
    return result.stdout


def tree_entries(store: SnapshotStore, sha: str) -> dict[str, tuple[str, str]]:
    """Every entry in a stored tree, as path -> (mode, object SHA)."""
    out = git("--git-dir", store.git_dir, "ls-tree", "-r", "-t", "-z", sha, cwd=store.git_dir)
    entries: dict[str, tuple[str, str]] = {}
    for record in out.split(b"\0")[:-1]:
        info, path = record.split(b"\t", 1)
        mode, _, object_sha = info.decode().split(" ")
        entries[os.fsdecode(path)] = (mode, object_sha)
    return entries


def blob(store: SnapshotStore, sha: str) -> bytes:
    return git("--git-dir", store.git_dir, "cat-file", "blob", sha, cwd=store.git_dir)


def fresh_sha(workspace: Path) -> str:
    """The SHA a brand new store gives, so with no cached index to go stale."""
    with tempfile.TemporaryDirectory() as directory:
        return SnapshotStore(Path(directory) / "git").snapshot(workspace)


def files_in(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if not path.is_dir()]


def assert_i1(workspace: Path) -> str:
    """A checksum of everything in the workspace's `.git`, to compare before and after."""
    digest = hashlib.sha256()
    for path in sorted((workspace / ".git").rglob("*")):
        mode = path.lstat().st_mode
        data = path.read_bytes() if path.is_file() else b""
        digest.update(repr((path.relative_to(workspace).as_posix(), mode, data)).encode())
    return digest.hexdigest()


# --- Same contents, same SHA; any change alters it ------------------------------


def test_same_contents_give_the_same_sha(tmp_path: Path, store: SnapshotStore) -> None:
    contents = {"a.txt": b"a", "d/b.txt": b"b", "d/e/c.bin": bytes(range(256))}
    for index, order in enumerate([list(contents), list(reversed(list(contents)))]):
        root = tmp_path / f"copy{index}"
        for name in order:
            path = write(root, name, contents[name])
            os.utime(path, (1000 + index, 1000 + index))

    first = store.snapshot(tmp_path / "copy0")
    assert store.snapshot(tmp_path / "copy1") == first
    assert store.snapshot(tmp_path / "copy0") == first
    assert fresh_sha(tmp_path / "copy1") == first
    assert len(first) == 40


def populate(ws: Path) -> None:
    write(ws, "a.txt", b"one\n")
    write(ws, "dir/b.txt", b"two\n")
    write(ws, NFC_NAME, b"accent\n")
    (ws / "link").symlink_to("a.txt")
    for name in ("committed", "uncommitted"):
        write(ws, f"{name}/f.txt", b"nested\n")
        git("init", "--quiet", "--template=", cwd=ws / name)
    git("add", "f.txt", cwd=ws / "committed")
    git("commit", "--quiet", "-m", "first", cwd=ws / "committed")


def same_size_edit(ws: Path) -> None:
    before = (ws / "a.txt").stat()
    (ws / "a.txt").write_bytes(b"eno\n")
    os.utime(ws / "a.txt", ns=(before.st_atime_ns, before.st_mtime_ns))


def retarget(ws: Path) -> None:
    (ws / "link").unlink()
    (ws / "link").symlink_to("dir/b.txt")


def file_to_symlink(ws: Path) -> None:
    (ws / "a.txt").unlink()
    (ws / "a.txt").symlink_to("one\n")


def symlink_to_file(ws: Path) -> None:
    (ws / "link").unlink()
    (ws / "link").write_bytes(b"a.txt")


def file_to_directory(ws: Path) -> None:
    (ws / "a.txt").unlink()
    write(ws, "a.txt/inner")


def directory_to_file(ws: Path) -> None:
    (ws / "dir/b.txt").unlink()
    (ws / "dir").rmdir()
    write(ws, "dir")


def rename(old: str, new: str) -> Callable[[Path], None]:
    def mutate(ws: Path) -> None:
        (ws / old).rename(ws / new)

    return mutate


MUTATIONS: dict[str, Callable[[Path], object]] = {
    "edit": lambda ws: write(ws, "a.txt", b"changed\n"),
    "same-size-edit-mtime-restored": same_size_edit,
    "add": lambda ws: write(ws, "dir/new.txt"),
    "delete": lambda ws: (ws / "a.txt").unlink(),
    "rename": rename("a.txt", "z.txt"),
    "move": rename("a.txt", "dir/a.txt"),
    "case-only-file": rename("a.txt", "A.txt"),
    "case-only-directory": rename("dir", "DIR"),
    "nfc-to-nfd": rename(NFC_NAME, NFD_NAME),
    "executable": lambda ws: (ws / "a.txt").chmod(0o755),
    "retarget-symlink": retarget,
    "file-to-symlink": file_to_symlink,
    "symlink-to-file": symlink_to_file,
    "file-to-directory": file_to_directory,
    "directory-to-file": directory_to_file,
    "edit-in-nested-repo": lambda ws: write(ws, "committed/f.txt", b"changed\n"),
    "edit-in-nested-repo-without-commit": lambda ws: write(ws, "uncommitted/f.txt", b"changed\n"),
}


@pytest.mark.parametrize("name", MUTATIONS)
def test_any_change_alters_the_sha(ws: Path, store: SnapshotStore, name: str) -> None:
    populate(ws)
    before = store.snapshot(ws)

    MUTATIONS[name](ws)
    after = store.snapshot(ws)

    assert after != before
    assert after == fresh_sha(ws)


def test_removing_the_executable_bit_restores_the_sha(ws: Path, store: SnapshotStore) -> None:
    path = write(ws, "run.sh")
    plain = store.snapshot(ws)
    path.chmod(0o755)
    executable = store.snapshot(ws)
    assert tree_entries(store, executable)["run.sh"][0] == "100755"
    path.chmod(0o644)
    assert store.snapshot(ws) == plain != executable


def test_bytes_are_stored_exactly_and_ignored_files_are_included(
    ws: Path, store: SnapshotStore
) -> None:
    contents = {
        ".gitattributes": b"* text eol=lf ident\n",
        ".gitignore": b"ignored.txt\n",
        "crlf.txt": b"a\r\n$Id: x $\r\n",
        "ignored.txt": b"secret\n",
    }
    for name, data in contents.items():
        write(ws, name, data)

    entries = tree_entries(store, store.snapshot(ws))

    assert {name: blob(store, sha) for name, (_, sha) in entries.items()} == contents


def test_names_git_treats_specially_are_recorded(ws: Path, store: SnapshotStore) -> None:
    names = ["git~1", "back\\slash", "new\nline", "-leading", ".git\u200c", "d/git~1/x", 'quo"te']
    for name in names:
        write(ws, name)

    entries = tree_entries(store, store.snapshot(ws))

    assert {path for path, (mode, _) in entries.items() if mode != "040000"} == set(names)


def test_a_path_git_refuses_is_an_error(ws: Path, store: SnapshotStore) -> None:
    # git leaves this one out and exits 0.
    (ws / ".gitmodules").symlink_to("elsewhere")
    with pytest.raises(SnapshotError, match=r"Ignoring path \.gitmodules"):
        store.snapshot(ws)


# --- Empty workspace ------------------------------------------------------------


def test_empty_workspace(ws: Path, store: SnapshotStore) -> None:
    assert store.snapshot(ws) == EMPTY_TREE
    assert store.snapshot(ws) == EMPTY_TREE
    assert tree_entries(store, EMPTY_TREE) == {}


def test_workspace_with_only_excluded_entries(ws: Path, store: SnapshotStore) -> None:
    write(ws, ".agent-bisect/traces.db")
    write(ws, ".git/HEAD")
    assert store.snapshot(ws) == EMPTY_TREE


def test_deleting_the_only_file_gives_the_empty_tree(ws: Path, store: SnapshotStore) -> None:
    path = write(ws, "only")
    assert store.snapshot(ws) != EMPTY_TREE
    path.unlink()
    assert store.snapshot(ws) == EMPTY_TREE


# --- .agent-bisect/ is never included -------------------------------------------


def test_store_inside_the_workspace_is_never_included(ws: Path) -> None:
    store = SnapshotStore(ws / ".agent-bisect" / "git")
    write(ws, "a.txt")
    write(ws, "n/.agent-bisect/t")
    write(ws, "n/kept")

    first = store.snapshot(ws)
    write(ws, ".agent-bisect/traces.db")
    write(ws, "n/.agent-bisect/t", b"changed")

    assert store.snapshot(ws) == first
    assert set(tree_entries(store, first)) == {"a.txt", "n", "n/kept"}


def test_agent_bisect_symlink_is_left_out(tmp_path: Path, ws: Path, store: SnapshotStore) -> None:
    write(tmp_path, "elsewhere/t")
    write(ws, "a.txt")
    (ws / ".agent-bisect").symlink_to(tmp_path / "elsewhere")
    assert set(tree_entries(store, store.snapshot(ws))) == {"a.txt"}


def test_excluded_names_in_any_letter_case(ws: Path, store: SnapshotStore) -> None:
    write(ws, "a.txt")
    write(ws, ".Agent-Bisect/t")
    write(ws, "n/.GIT/config")
    write(ws, "n/kept")
    assert set(tree_entries(store, store.snapshot(ws))) == {"a.txt", "n", "n/kept"}


# --- changed_paths --------------------------------------------------------------


def test_added_modified_and_deleted(ws: Path, store: SnapshotStore) -> None:
    for name in ("keep", "mod", "del", "d/mod", "d/del", "d/e/f/del", "gone/x"):
        write(ws, name, b"old")
    before = store.snapshot(ws)
    for name in ("mod", "d/mod"):
        write(ws, name, b"new")
    for name in ("del", "d/del", "d/e/f/del", "gone/x"):
        (ws / name).unlink()
    (ws / "gone").rmdir()
    (ws / "d/e/f").rmdir()
    (ws / "d/e").rmdir()
    for name in ("add", "d/add", "new/deep/add"):
        write(ws, name)
    after = store.snapshot(ws)

    added = ("add", "d/add", "new/deep/add")
    modified = ("d/mod", "mod")
    deleted = ("d/del", "d/e/f/del", "del", "gone/x")
    assert store.changed_paths(before, after) == Changes(added, modified, deleted)
    assert store.changed_paths(after, before) == Changes(deleted, modified, added)
    assert store.changed_paths(after, after) == Changes((), (), ())


def test_mode_type_and_rename_changes(ws: Path, store: SnapshotStore) -> None:
    write(ws, "mode")
    write(ws, "type", b"target")
    write(ws, "old-name", b"same bytes")
    before = store.snapshot(ws)
    (ws / "mode").chmod(0o755)
    (ws / "type").unlink()
    (ws / "type").symlink_to("target")
    (ws / "old-name").rename(ws / "new\nname")
    after = store.snapshot(ws)

    assert store.changed_paths(before, after) == Changes(
        added=("new\nname",), modified=("mode", "type"), deleted=("old-name",)
    )


def test_empty_tree_as_either_argument(ws: Path, store: SnapshotStore) -> None:
    write(ws, "a")
    sha = store.snapshot(ws)
    assert store.changed_paths(EMPTY_TREE, sha) == Changes(("a",), (), ())
    assert store.changed_paths(sha, EMPTY_TREE) == Changes((), (), ("a",))


@pytest.mark.parametrize(
    "bad",
    ["0" * 40, "", "abc123", "A" * 40, EMPTY_TREE + "\n", "--output=" + "a" * 31],
    ids=["unknown", "empty", "short", "uppercase", "trailing-newline", "option"],
)
def test_changed_paths_rejects_a_bad_sha(ws: Path, store: SnapshotStore, bad: str) -> None:
    sha = store.snapshot(ws)
    with pytest.raises(SnapshotError):
        store.changed_paths(sha, bad)
    with pytest.raises(SnapshotError):
        store.changed_paths(bad, sha)


def test_changed_paths_before_any_snapshot(store: SnapshotStore) -> None:
    with pytest.raises(SnapshotError, match="no snapshot store"):
        store.changed_paths(EMPTY_TREE, EMPTY_TREE)
    assert not store.git_dir.exists()


# --- In a git repo or not, and I1 -----------------------------------------------


@pytest.fixture
def repo(ws: Path) -> Path:
    git("init", "--quiet", "--template=", cwd=ws)
    write(ws, "committed.txt", b"one\n")
    git("add", "committed.txt", cwd=ws)
    git("commit", "--quiet", "-m", "first", cwd=ws)
    write(ws, "staged.txt", b"two\n")
    git("add", "staged.txt", cwd=ws)
    write(ws, "committed.txt", b"modified\n")
    write(ws, "untracked.txt", b"three\n")
    return ws


def test_git_repo_is_snapshotted_and_untouched(repo: Path, store: SnapshotStore) -> None:
    status = git("status", "--porcelain", cwd=repo)
    checksum = assert_i1(repo)

    sha = store.snapshot(repo)
    store.changed_paths(EMPTY_TREE, sha)

    assert assert_i1(repo) == checksum
    assert git("status", "--porcelain", cwd=repo) == status
    assert set(tree_entries(store, sha)) == {"committed.txt", "staged.txt", "untracked.txt"}


def test_inherited_git_variables_are_ignored(
    repo: Path, store: SnapshotStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = fresh_sha(repo)
    checksum = assert_i1(repo)
    variables = {
        "GIT_DIR": str(repo / ".git"),
        "GIT_WORK_TREE": str(repo),
        "GIT_INDEX_FILE": str(repo / ".git" / "index"),
        "GIT_OBJECT_DIRECTORY": str(repo / ".git" / "objects"),
    }
    for key, value in variables.items():
        monkeypatch.setenv(key, value)

    sha = store.snapshot(repo)
    store.changed_paths(EMPTY_TREE, sha)

    assert sha == expected
    assert assert_i1(repo) == checksum
    assert {key: os.environ[key] for key in variables} == variables


@pytest.mark.parametrize(
    "location", [".git/store", "store", "d/store", ".agent-bisect", ".git/.agent-bisect/git", "."]
)
def test_store_in_the_workspace_outside_agent_bisect_is_refused(repo: Path, location: str) -> None:
    before = sorted(repo.rglob("*"))
    checksum = assert_i1(repo)

    with pytest.raises(SnapshotError, match="inside the workspace"):
        SnapshotStore(repo / location).snapshot(repo)

    assert sorted(repo.rglob("*")) == before
    assert assert_i1(repo) == checksum


def test_store_location_is_checked_whatever_its_spelling(tmp_path: Path, ws: Path) -> None:
    (tmp_path / "alias").symlink_to(ws)
    with pytest.raises(SnapshotError, match="inside the workspace"):
        SnapshotStore(tmp_path / "alias" / "store").snapshot(ws)
    if (tmp_path / "WS").exists():  # a case-insensitive filesystem
        with pytest.raises(SnapshotError, match="inside the workspace"):
            SnapshotStore(tmp_path / "WS" / "store").snapshot(ws)
    assert list(ws.iterdir()) == []


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_workspace_must_be_a_directory(tmp_path: Path, store: SnapshotStore, kind: str) -> None:
    if kind == "file":
        write(tmp_path, kind)
    with pytest.raises(SnapshotError, match="isn't a directory"):
        store.snapshot(tmp_path / kind)
    assert not store.git_dir.exists()


# --- Isolation from the user's git settings -------------------------------------


def test_global_config_and_default_hash_are_ignored(
    tmp_path: Path, ws: Path, store: SnapshotStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(ws, "crlf.txt", b"a\r\nb\r\n")
    write(ws, "excluded.log")
    expected = fresh_sha(ws)

    home = tmp_path / "home"
    attributes = write(home, "attributes", b"* text eol=lf\n")
    excludes = write(home, "excludes", b"*.log\n")
    config = (
        "[core]\n\tautocrlf = true\n"
        f"\texcludesFile = {excludes}\n\tattributesFile = {attributes}\n"
        "[init]\n\tdefaultObjectFormat = sha256\n"
    ).encode()
    write(home, ".gitconfig", config)
    write(home, "git/config", config)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("GIT_DEFAULT_HASH", "sha256")

    sha = store.snapshot(ws)

    assert len(sha) == 40
    assert sha == expected


# --- Empty directories (and this step's share of I2) ----------------------------


@pytest.mark.parametrize("empty", ["e", "a/b/c", "full/empty", "new\nline"])
def test_empty_directories_are_part_of_the_tree(ws: Path, store: SnapshotStore, empty: str) -> None:
    write(ws, "full/x")
    write(ws, "top")
    without = store.snapshot(ws)

    (ws / empty).mkdir(parents=True)
    with_empty = store.snapshot(ws)

    assert with_empty != without
    assert tree_entries(store, with_empty)[empty] == ("040000", EMPTY_TREE)
    assert {"full/x", "top"} <= set(tree_entries(store, with_empty))
    assert store.changed_paths(without, with_empty) == Changes((), (), ())
    path = ws / empty
    while path != ws and not any(path.iterdir()):
        path.rmdir()
        path = path.parent
    assert store.snapshot(ws) == without


def test_several_empty_directories(ws: Path, store: SnapshotStore) -> None:
    for name in ("a/b", "a/c/d", "e"):
        (ws / name).mkdir(parents=True)
    entries = tree_entries(store, store.snapshot(ws))
    assert set(entries) == {"a", "a/b", "a/c", "a/c/d", "e"}
    assert [entries[name][1] for name in ("a/b", "a/c/d", "e")] == [EMPTY_TREE] * 3


def test_emptied_directory_stays_in_the_tree(ws: Path, store: SnapshotStore) -> None:
    path = write(ws, "d/x")
    before = store.snapshot(ws)
    path.unlink()
    after = store.snapshot(ws)

    assert tree_entries(store, after) == {"d": ("040000", EMPTY_TREE)}
    assert after == fresh_sha(ws)
    assert store.changed_paths(before, after) == Changes((), (), ("d/x",))


def test_directory_holding_only_excluded_entries_is_empty(ws: Path, store: SnapshotStore) -> None:
    write(ws, "sub/.git/HEAD")
    assert tree_entries(store, store.snapshot(ws)) == {"sub": ("040000", EMPTY_TREE)}


@dataclass(frozen=True)
class File:
    data: bytes
    executable: bool


# A file, a symlink (its target) or a directory.
type Node = File | str | dict[str, Node]

# Case, normalization and characters git or a shell might trip over.
_names = st.text("abAB-._ ~\\\néÉ\u0301ß中😀\u200c", min_size=1, max_size=6).filter(
    lambda name: name not in (".", "..")
)


def _fold(name: str) -> str:
    """Names that fold alike would be one file on a case-insensitive filesystem."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _directories(children: st.SearchStrategy[Node]) -> st.SearchStrategy[dict[str, Node]]:
    pairs = st.lists(st.tuples(_names, children), max_size=4, unique_by=lambda p: _fold(p[0]))
    return pairs.map(dict)


_leaves: st.SearchStrategy[Node] = st.builds(File, st.binary(max_size=64), st.booleans()) | _names
_nodes: st.SearchStrategy[Node] = st.recursive(
    _leaves, lambda children: _leaves | _directories(children), max_leaves=10
)


def build(directory: Path, tree: dict[str, Node]) -> None:
    for name, node in tree.items():
        path = directory / name
        if isinstance(node, File):
            path.write_bytes(node.data)
            path.chmod(0o755 if node.executable else 0o644)
        elif isinstance(node, str):
            os.symlink(node, path)
        else:
            path.mkdir()
            build(path, node)


def describe(directory: Path) -> dict[str, Node]:
    tree: dict[str, Node] = {}
    for path in directory.iterdir():
        if path.is_symlink():
            tree[path.name] = os.readlink(path)
        elif path.is_dir():
            tree[path.name] = describe(path)
        else:
            tree[path.name] = File(path.read_bytes(), bool(path.stat().st_mode & 0o100))
    return tree


def rebuild(store: SnapshotStore, sha: str, directory: Path) -> None:
    """A test-only restore, to show the store holds what `mount` will need."""
    # ls-tree lists a directory before what's in it.
    for name, (mode, object_sha) in tree_entries(store, sha).items():
        path = directory / name
        if mode == "040000":
            path.mkdir()
        elif mode == "120000":
            os.symlink(os.fsdecode(blob(store, object_sha)), path)
        else:
            path.write_bytes(blob(store, object_sha))
            path.chmod(0o755 if mode == "100755" else 0o644)


@settings(deadline=None, max_examples=50)
@given(tree=_directories(_nodes))
def test_any_tree_can_be_rebuilt_from_its_snapshot(tree: dict[str, Node]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        original, copy = Path(directory) / "original", Path(directory) / "copy"
        original.mkdir()
        copy.mkdir()
        build(original, tree)
        store = SnapshotStore(Path(directory) / ".agent-bisect" / "git")

        sha = store.snapshot(original)
        rebuild(store, sha, copy)

        assert describe(copy) == describe(original) == tree
        assert store.snapshot(copy) == sha


# --- Failures and recovery ------------------------------------------------------


def test_fifo(ws: Path, store: SnapshotStore) -> None:
    write(ws, "d/ok")
    os.mkfifo(ws / "d" / "pipe")
    with pytest.raises(SnapshotError, match="d/pipe"):
        store.snapshot(ws)


@pytest.mark.parametrize("snapshotted_before", [False, True])
def test_unreadable_file(ws: Path, store: SnapshotStore, snapshotted_before: bool) -> None:
    path = write(ws, "d/locked")
    if snapshotted_before:
        store.snapshot(ws)
    path.chmod(0)
    try:
        with pytest.raises(SnapshotError, match="d/locked"):
            store.snapshot(ws)
    finally:
        path.chmod(0o644)
    assert files_in(store.git_dir / "tmp") == []


def test_unreadable_directory(ws: Path, store: SnapshotStore) -> None:
    write(ws, "locked/x")
    (ws / "locked").chmod(0)
    try:
        with pytest.raises(SnapshotError, match="locked"):
            store.snapshot(ws)
    finally:
        (ws / "locked").chmod(0o755)


def test_failure_before_the_index_is_saved(
    ws: Path, store: SnapshotStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(ws, "a", b"one")
    store.snapshot(ws)
    write(ws, "a", b"two")
    written: list[bool] = []

    def crash(source: Path, destination: Path) -> None:
        written.append(Path(source).is_file())
        raise OSError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", crash)
        with pytest.raises(OSError, match="injected"):
            store.snapshot(ws)

    assert written == [True]
    assert files_in(store.git_dir / "tmp") == []
    # What a killed process leaves behind doesn't block the next snapshot.
    write(store.git_dir, "tmp/stray.lock")
    assert store.snapshot(ws) == fresh_sha(ws)


def test_concurrent_first_snapshots(ws: Path, store: SnapshotStore) -> None:
    for number in range(20):
        write(ws, f"f{number}", str(number).encode())
    barrier = threading.Barrier(8, timeout=10)
    shas: list[str] = []
    errors: list[BaseException] = []

    def snapshot() -> None:
        try:
            own = SnapshotStore(store.git_dir)
            barrier.wait()
            shas.append(own.snapshot(ws))
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=snapshot) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert shas == [fresh_sha(ws)] * 8
    assert store.git_dir.stat().st_mode & 0o777 == 0o700
    assert [path.name for path in store.git_dir.parent.iterdir()] == ["git"]


def test_something_else_where_the_store_should_be(ws: Path, store: SnapshotStore) -> None:
    write(store.git_dir, "unrelated")
    with pytest.raises(SnapshotError, match="can't create the snapshot store"):
        store.snapshot(ws)
    assert [path.name for path in store.git_dir.parent.iterdir()] == ["git"]
    assert [path.name for path in store.git_dir.iterdir()] == ["unrelated"]


# --- Budget ---------------------------------------------------------------------


@pytest.mark.bench
def test_snapshot_after_a_one_file_change_is_fast(ws: Path, store: SnapshotStore) -> None:
    for number in range(10_000):
        write(ws, f"d{number % 100:02}/f{number}", f"file {number}\n".encode() * 20)
    store.snapshot(ws)

    times: list[float] = []
    for round_ in range(9):
        write(ws, f"d{round_:02}/f{round_}", f"changed {round_}\n".encode())
        start = time.perf_counter()
        store.snapshot(ws)
        times.append(time.perf_counter() - start)

    median = statistics.median(times)
    print(f"\nsnapshot after a one-file change, 10,000 files: median {median * 1000:.0f} ms")
    assert median < 0.2
