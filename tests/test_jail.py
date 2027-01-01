"""Step 8: the jail that confines the file tools to the sandbox root."""

import os
import socket
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent_bisect.file_tools import READ_FILE, WRITE_FILE
from agent_bisect.jail import Jail, NotAFileError, PathRejectedError
from fixtures.trees import File, Node, build, describe

SECRET = "TOP-SECRET-7f3a"


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    path = tmp_path / "outside"
    path.mkdir()
    (path / "secret.txt").write_text(SECRET)
    return path


@pytest.fixture
def root(tmp_path: Path, outside: Path) -> Path:
    path = tmp_path / "root"
    path.mkdir()
    build(
        path,
        {
            "a.txt": File(b"a\n", False),
            "dir": {"b.txt": File(b"b\n", False)},
            "out": "../outside",
            "out_file": "../outside/secret.txt",
            "dangling": "../outside/new.txt",
        },
    )
    return path


# --- The open layer holds on its own ---------------------------------------------


@pytest.mark.parametrize(
    "parts",
    [("out", "secret.txt"), ("out_file",), ("dangling",), ("out",)],
    ids=["through-link", "link-to-file", "dangling", "link-to-dir"],
)
def test_open_file_never_follows_a_link(root: Path, parts: tuple[str, ...]) -> None:
    with Jail(root) as jail, pytest.raises(OSError):
        jail.open_file(parts)


@pytest.mark.parametrize("parts", [("out",), ("out", "new"), ("dangling",)])
def test_open_dir_never_follows_a_link(root: Path, outside: Path, parts: tuple[str, ...]) -> None:
    before = describe(outside)
    with Jail(root) as jail, pytest.raises(OSError):
        jail.open_dir(parts, create=True)
    assert describe(outside) == before


@pytest.mark.parametrize(
    ("parts", "error"),
    [
        (("out", "secret.txt"), OSError),
        (("out", "new", "file"), OSError),
        (("out_file",), NotAFileError),
        (("dangling",), NotAFileError),
        (("out",), NotAFileError),
    ],
)
def test_replace_file_never_follows_a_link(
    root: Path, outside: Path, parts: tuple[str, ...], error: type[Exception]
) -> None:
    before = describe(root), describe(outside)
    with Jail(root) as jail, pytest.raises(error):
        jail.replace_file(parts, b"changed")
    assert (describe(root), describe(outside)) == before


@pytest.mark.parametrize(
    "parts",
    [("..", "outside", "secret.txt"), ("dir/../out_file",), ("/etc", "hosts"), (".",), ("",)],
)
def test_the_open_layer_takes_plain_names_only(
    root: Path, outside: Path, parts: tuple[str, ...]
) -> None:
    before = describe(outside)
    with Jail(root) as jail:
        with pytest.raises(PathRejectedError):
            jail.open_file(parts)
        with pytest.raises(PathRejectedError):
            jail.open_dir(parts, create=True)
        with pytest.raises(PathRejectedError):
            jail.replace_file(parts, b"changed")
    assert describe(outside) == before


@pytest.mark.usefixtures("socket_enabled")
def test_a_socket_is_not_a_file(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Bound by a relative name: a socket's full path has a low length limit.
    monkeypatch.chdir(root)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("socket")
        with Jail(root) as jail, pytest.raises(NotAFileError):
            jail.open_file(("socket",))


# --- Removing --------------------------------------------------------------------


def test_remove_deletes_a_file(root: Path) -> None:
    with Jail(root) as jail:
        jail.remove(("dir", "b.txt"))
    assert not (root / "dir" / "b.txt").exists()


@pytest.mark.parametrize("name", ["out_file", "out", "dangling"])
def test_remove_deletes_a_link_and_not_its_target(root: Path, outside: Path, name: str) -> None:
    before = describe(outside)
    with Jail(root) as jail:
        jail.remove((name,))
    assert not os.path.lexists(root / name)
    assert describe(outside) == before


@pytest.mark.parametrize("parts", [("nothing",), ("no", "such"), ("dir", "nothing")])
def test_remove_ignores_what_is_not_there(root: Path, parts: tuple[str, ...]) -> None:
    before = describe(root)
    with Jail(root) as jail:
        jail.remove(parts)
    assert describe(root) == before


@pytest.mark.parametrize(
    ("parts", "error"),
    [
        (("dir",), OSError),
        (("a.txt", "x"), OSError),
        (("out", "secret.txt"), OSError),
        ((), NotAFileError),
        (("..", "outside", "secret.txt"), PathRejectedError),
    ],
)
def test_remove_refuses(
    root: Path, outside: Path, parts: tuple[str, ...], error: type[Exception]
) -> None:
    before = describe(root), describe(outside)
    with Jail(root) as jail, pytest.raises(error):
        jail.remove(parts)
    assert (describe(root), describe(outside)) == before


# --- Resolving -------------------------------------------------------------------


def test_chains_of_relative_links_resolve(root: Path) -> None:
    build(root, {"one": "two", "two": "three", "three": "dir"})
    with Jail(root) as jail:
        assert jail.resolve("one/b.txt") == ("dir", "b.txt")


def test_a_link_with_dot_dot_that_stays_inside_resolves(root: Path) -> None:
    (root / "dir" / "up").symlink_to("../a.txt")
    (root / "dir" / "round").symlink_to("./../dir//b.txt")
    with Jail(root) as jail:
        assert jail.resolve("dir/up") == ("a.txt",)
        assert jail.resolve("./dir//round") == ("dir", "b.txt")
        assert jail.resolve(".") == ()


@pytest.mark.parametrize("path", ["loop", "ping", "ping/x"])
def test_a_link_loop_is_rejected(root: Path, path: str) -> None:
    build(root, {"loop": "loop", "ping": "pong", "pong": "ping"})
    with Jail(root) as jail, pytest.raises(PathRejectedError, match="links"):
        jail.resolve(path)


def test_entering_a_root_that_is_not_a_directory_raises(root: Path) -> None:
    with pytest.raises(OSError), Jail(root / "a.txt"):
        pass


# --- Walking ---------------------------------------------------------------------


def test_walk_lists_regular_files_in_order(root: Path) -> None:
    build(root, {"z": File(b"", False), "c": {"y": File(b"", False)}, ".git": {"x": "y"}})
    os.mkfifo(root / "fifo")
    with Jail(root) as jail:
        assert list(jail.walk_files(())) == [("a.txt",), ("z",), ("c", "y"), ("dir", "b.txt")]
        assert list(jail.walk_files(("dir",))) == [("dir", "b.txt")]


def test_walk_skips_a_subdirectory_it_cannot_open(root: Path) -> None:
    (root / "dir").chmod(0)
    try:
        with Jail(root) as jail:
            assert list(jail.walk_files(())) == [("a.txt",)]
            with pytest.raises(PermissionError):
                list(jail.walk_files(("dir",)))
    finally:
        (root / "dir").chmod(0o755)


# --- No leaks --------------------------------------------------------------------


def test_every_descriptor_is_closed(root: Path) -> None:
    os.mkfifo(root / "fifo")
    before = len(os.listdir("/dev/fd"))
    for path in ["a.txt", "dir/b.txt", "dir", "fifo", "no/such", "a.txt/x", "out_file"]:
        READ_FILE.run({"path": path}, root)
        WRITE_FILE.run({"path": path, "content": "x"}, root)
    with Jail(root) as jail:
        list(jail.walk_files(()))
    assert len(os.listdir("/dev/fd")) == before


# --- Property: nothing outside the root is read or changed -------------------------

_PIECES = ["a", "d", "l0", "l1", "l2", "new", "..", ".", "", "outside", "secret.txt"]
_paths = st.lists(st.sampled_from(_PIECES), min_size=1, max_size=5).map("/".join)
# None stands for the absolute path of the outside directory or of the secret in it.
_targets = _paths.filter(bool) | st.sampled_from([None, "../outside", "../outside/secret.txt"])


@settings(max_examples=300, deadline=None)
@given(
    targets=st.tuples(_targets, _targets, _targets),
    absolute=st.sampled_from(["", "secret.txt"]),
    paths=st.lists(_paths, min_size=1, max_size=4),
)
def test_no_links_and_paths_reach_outside(
    targets: tuple[str | None, str | None, str | None], absolute: str, paths: list[str]
) -> None:
    with tempfile.TemporaryDirectory() as directory:
        top = Path(directory)
        outside = top / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text(SECRET)
        l0, l1, l2 = (str(outside / absolute) if t is None else t for t in targets)
        root = top / "root"
        root.mkdir()
        tree: dict[str, Node] = {
            "a": File(b"a", False),
            "d": {"a": File(b"d/a", False), "l2": l2},
            "l0": l0,
            "l1": l1,
        }
        build(root, tree)
        before = describe(outside)

        for path in paths:
            for observation in (
                READ_FILE.run({"path": path}, root),
                WRITE_FILE.run({"path": path, "content": "x"}, root),
                READ_FILE.run({"path": path}, root),
            ):
                assert SECRET not in observation.content
                assert SECRET not in str(observation.data)

        assert describe(outside) == before
        assert sorted(p.name for p in top.iterdir()) == ["outside", "root"]
