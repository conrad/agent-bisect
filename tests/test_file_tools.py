"""Step 8: the file tools."""

import errno
import json
import os
from collections.abc import Mapping
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from agent_bisect.file_tools import (
    APPLY_PATCH,
    MAX_LINE_CHARS,
    MAX_MATCHES,
    MAX_READ_BYTES,
    READ_FILE,
    SEARCH,
    WRITE_FILE,
)
from agent_bisect.interfaces import JsonObject, JsonValue, Observation, Tool
from fixtures.trees import File, build, describe

TOOLS: list[Tool] = [READ_FILE, WRITE_FILE, APPLY_PATCH, SEARCH]
SECRET = "TOP-SECRET-7f3a"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "root"
    path.mkdir()
    build(
        path,
        {
            "a.txt": File(b"one\ntwo\n", False),
            "sub": {"b.txt": File(b"three\nnone\n", False)},
        },
    )
    return path


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    path = tmp_path / "outside"
    path.mkdir()
    (path / "secret.txt").write_text(SECRET)
    return path


def read(root: Path, path: str) -> Observation:
    return READ_FILE.run({"path": path}, root)


def write(root: Path, path: str, content: str) -> Observation:
    return WRITE_FILE.run({"path": path, "content": content}, root)


def patch(root: Path, path: str, *edits: tuple[str, str]) -> Observation:
    items: list[JsonValue] = [{"old": old, "new": new} for old, new in edits]
    return APPLY_PATCH.run({"path": path, "edits": items}, root)


def search(root: Path, query: str, path: str | None = None) -> Observation:
    arguments = {"query": query} if path is None else {"query": query, "path": path}
    return SEARCH.run(arguments, root)


def call(tool: Tool, path: str, root: Path) -> Observation:
    """A call that would succeed on an ordinary one-line file at `path`."""
    inputs: dict[str, JsonObject] = {
        "read_file": {"path": path},
        "write_file": {"path": path, "content": "changed\n"},
        "apply_patch": {"path": path, "edits": [{"old": SECRET, "new": "changed"}]},
        "search": {"query": "TOP", "path": path},
    }
    return tool.run(inputs[tool.spec.name], root)


def assert_error(observation: Observation, code: str) -> None:
    assert observation.is_error, observation.content
    assert observation.data["error"] == code, observation.content
    assert observation.content


def assert_ok(observation: Observation) -> None:
    assert not observation.is_error, observation.content


def matched(observation: Observation) -> object:
    assert_ok(observation)
    return observation.data["matches"]


def tool_name(tool: object) -> str:
    return getattr(getattr(tool, "spec", None), "name", "")


# --- The protocol ----------------------------------------------------------------


def test_names_and_schemas() -> None:
    assert [tool.spec.name for tool in TOOLS] == [
        "read_file",
        "write_file",
        "apply_patch",
        "search",
    ]
    for tool in TOOLS:
        assert tool.spec.description
        assert tool.spec.input_schema["additionalProperties"] is False
        Draft202012Validator.check_schema(tool.spec.input_schema)


@pytest.mark.parametrize(
    ("tool", "changes"),
    [(READ_FILE, False), (WRITE_FILE, True), (APPLY_PATCH, True), (SEARCH, False)],
    ids=tool_name,
)
def test_changes_files(root: Path, tool: Tool, changes: bool) -> None:
    assert tool.changes_files is changes
    (root / "a.txt").write_text(SECRET)
    before = describe(root)

    assert_ok(call(tool, "a.txt", root))

    assert (describe(root) != before) is changes


# --- read_file -------------------------------------------------------------------


def test_read(root: Path) -> None:
    observation = read(root, "sub/b.txt")

    assert observation == Observation(
        content="three\nnone\n",
        data={"path": "sub/b.txt", "size_bytes": 11, "truncated": False},
    )


@pytest.mark.parametrize(
    "data", [b"a\r\nb\r\n", "é 中 😀\n".encode(), b""], ids=["crlf", "non-ascii", "empty"]
)
def test_read_returns_the_exact_text(root: Path, data: bytes) -> None:
    (root / "f").write_bytes(data)

    observation = read(root, "f")

    assert_ok(observation)
    assert observation.content.encode() == data


def test_read_follows_a_link_inside_the_root(root: Path) -> None:
    (root / "link").symlink_to("sub/b.txt")

    observation = read(root, "./link")

    assert observation.content == "three\nnone\n"
    assert observation.data["path"] == "sub/b.txt"


def test_read_cuts_a_big_file(root: Path) -> None:
    (root / "big").write_bytes(b"x" * (MAX_READ_BYTES + 5))

    observation = read(root, "big")

    marker = f"[truncated: showing the first {MAX_READ_BYTES} of {MAX_READ_BYTES + 5} bytes]"
    assert observation.content == "x" * MAX_READ_BYTES + "\n" + marker
    assert observation.data == {"path": "big", "size_bytes": MAX_READ_BYTES + 5, "truncated": True}


def test_read_drops_a_character_split_by_the_cap(root: Path) -> None:
    (root / "big").write_bytes(b"x" * (MAX_READ_BYTES - 1) + "é\n".encode())

    observation = read(root, "big")

    assert_ok(observation)
    assert observation.content.startswith("x" * (MAX_READ_BYTES - 1) + "\n[truncated:")


def test_read_does_not_cut_a_file_at_the_cap(root: Path) -> None:
    (root / "big").write_bytes(b"x" * MAX_READ_BYTES)

    observation = read(root, "big")

    assert observation.content == "x" * MAX_READ_BYTES
    assert observation.data["truncated"] is False


@pytest.mark.parametrize("data", [b"\xff\xfe", b"ok\xc3"], ids=["invalid", "cut-short"])
def test_read_refuses_a_file_that_is_not_utf8(root: Path, data: bytes) -> None:
    (root / "f").write_bytes(data)

    assert_error(read(root, "f"), "not_text")


# --- write_file ------------------------------------------------------------------


def test_write_creates_a_file_and_its_parents(root: Path) -> None:
    observation = write(root, "new/deeper/f.txt", "é\n")

    assert_ok(observation)
    assert observation.data == {"path": "new/deeper/f.txt", "bytes_written": 3, "created": True}
    assert (root / "new/deeper/f.txt").read_bytes() == "é\n".encode()


def test_write_overwrites_and_keeps_the_mode(root: Path) -> None:
    (root / "a.txt").chmod(0o755)

    observation = write(root, "a.txt", "new\r\n")

    assert observation.data == {"path": "a.txt", "bytes_written": 5, "created": False}
    assert describe(root)["a.txt"] == File(b"new\r\n", True)
    assert (root / "a.txt").stat().st_mode & 0o777 == 0o755
    assert sorted(p.name for p in root.iterdir()) == ["a.txt", "sub"]


def test_write_replaces_a_read_only_file(root: Path) -> None:
    (root / "a.txt").chmod(0o444)

    assert_ok(write(root, "a.txt", "new"))

    assert (root / "a.txt").read_bytes() == b"new"
    assert (root / "a.txt").stat().st_mode & 0o777 == 0o444


def test_write_through_a_link_changes_the_target(root: Path) -> None:
    (root / "link").symlink_to("sub/b.txt")

    assert_ok(write(root, "link", "new"))

    assert (root / "link").readlink() == Path("sub/b.txt")
    assert (root / "sub/b.txt").read_bytes() == b"new"


def test_write_leaves_the_file_alone_if_content_cannot_be_encoded(root: Path) -> None:
    before = describe(root)

    assert_error(write(root, "a.txt", "ok\ud800"), "invalid_input")
    assert_error(write(root, "new/f", "ok\ud800"), "invalid_input")

    assert describe(root) == before


@pytest.mark.parametrize("tool", [READ_FILE, WRITE_FILE, APPLY_PATCH], ids=tool_name)
@pytest.mark.parametrize(
    "path", ["notes/", "notes/.", "a.txt/", "a.txt/.", "new/notes/", "to_missing", "to_file"]
)
def test_a_path_naming_a_directory_is_not_a_file(root: Path, tool: Tool, path: str) -> None:
    (root / "a.txt").write_text(SECRET)
    (root / "to_missing").symlink_to("notes/")
    (root / "to_file").symlink_to("a.txt/")
    before = describe(root)

    assert_error(call(tool, path, root), "not_a_file")

    assert describe(root) == before


# --- apply_patch -----------------------------------------------------------------


def test_patch_one_edit(root: Path) -> None:
    observation = patch(root, "a.txt", ("two", "2"))

    assert_ok(observation)
    assert observation.data == {"path": "a.txt", "edits_applied": 1}
    assert (root / "a.txt").read_bytes() == b"one\n2\n"


def test_patch_edits_apply_in_order(root: Path) -> None:
    observation = patch(root, "a.txt", ("one", "first"), ("first\ntwo", "both"), ("\n", ""))

    assert observation.data == {"path": "a.txt", "edits_applied": 3}
    assert (root / "a.txt").read_bytes() == b"both"


def test_patch_keeps_everything_else(root: Path) -> None:
    (root / "f").write_bytes(b"\xff\r\nold\r\n\x00")
    (root / "f").chmod(0o755)

    assert_ok(patch(root, "f", ("old", "né")))

    assert describe(root)["f"] == File(b"\xff\r\n" + "né".encode() + b"\r\n\x00", True)


@pytest.mark.parametrize(
    ("text", "old", "code"),
    [
        ("abc", "z", "edit_not_found"),
        ("ab ab", "ab", "edit_ambiguous"),
        ("aaa", "aa", "edit_ambiguous"),
    ],
    ids=["missing", "twice", "overlapping"],
)
def test_patch_that_does_not_apply(root: Path, text: str, old: str, code: str) -> None:
    (root / "f").write_text("head " + text)
    before = describe(root)

    # The first edit is fine, so a partial patch would show.
    observation = patch(root, "f", ("head", "changed"), (old, "new"))

    assert_error(observation, code)
    assert observation.data == {"error": code, "edit": 1}
    assert describe(root) == before


@pytest.mark.parametrize("edit", [("one\ud800", "x"), ("one", "\ud800")], ids=["old", "new"])
def test_patch_that_cannot_be_encoded(root: Path, edit: tuple[str, str]) -> None:
    before = describe(root)

    assert_error(patch(root, "a.txt", ("two", "2"), edit), "invalid_input")

    assert describe(root) == before


def test_patch_of_a_missing_file(root: Path) -> None:
    before = describe(root)

    assert_error(patch(root, "new/f", ("a", "b")), "not_found")

    assert describe(root) == before


def test_patch_that_fails_to_write(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(root))

    monkeypatch.setattr(os, "rename", full)
    before = describe(root)

    observation = patch(root, "a.txt", ("one", "1"))

    assert_error(observation, "io_error")
    assert str(root) not in observation.content
    assert describe(root) == before


def test_patch_that_is_interrupted(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "rename", interrupt)
    before = describe(root)

    with pytest.raises(KeyboardInterrupt):
        patch(root, "a.txt", ("one", "1"))

    assert describe(root) == before


# --- search ----------------------------------------------------------------------


def test_search(root: Path) -> None:
    build(root, {"z.txt": File(b"bone\r\n", False), "c": {"d": File(b"x\none", False)}})

    observation = search(root, "one")

    assert matched(observation) == [
        {"path": "a.txt", "line": 1, "text": "one"},
        {"path": "z.txt", "line": 1, "text": "bone"},
        {"path": "c/d", "line": 2, "text": "one"},
        {"path": "sub/b.txt", "line": 2, "text": "none"},
    ]
    assert observation.data["truncated"] is False
    assert observation.content == "a.txt:1: one\nz.txt:1: bone\nc/d:2: one\nsub/b.txt:2: none"


@pytest.mark.parametrize("path", ["sub", "sub/b.txt"])
def test_search_under_a_path(root: Path, path: str) -> None:
    assert matched(search(root, "one", path)) == [{"path": "sub/b.txt", "line": 2, "text": "none"}]


def test_search_finds_nothing(root: Path) -> None:
    observation = search(root, "ONE")

    assert observation == Observation(
        content="No matches.", data={"matches": [], "truncated": False}
    )


def test_search_is_literal(root: Path) -> None:
    (root / "f").write_text("axb\na.b (\n")

    assert matched(search(root, "a.b (")) == [{"path": "f", "line": 2, "text": "a.b ("}]


def test_search_skips_binary_files(root: Path) -> None:
    (root / "bin").write_bytes(b"one\0")
    (root / "late").write_bytes(b"one\n" + b"x" * 10_000 + b"\0")
    (root / "latin1").write_bytes(b"one \xff\n")

    assert matched(search(root, "one")) == [
        {"path": "a.txt", "line": 1, "text": "one"},
        {"path": "late", "line": 1, "text": "one"},
        {"path": "latin1", "line": 1, "text": "one \ufffd"},
        {"path": "sub/b.txt", "line": 2, "text": "none"},
    ]


@pytest.mark.parametrize("count", [MAX_MATCHES, MAX_MATCHES + 1])
def test_search_caps_the_matches(root: Path, count: int) -> None:
    (root / "many").write_text("hit\n" * count)

    observation = search(root, "hit")

    matches = matched(observation)
    assert isinstance(matches, list)
    assert len(matches) == MAX_MATCHES  # pyright: ignore[reportUnknownArgumentType]
    truncated = count > MAX_MATCHES
    assert observation.data["truncated"] is truncated
    assert observation.content.splitlines()[-1].startswith("[truncated:") is truncated


def test_search_cuts_long_lines(root: Path) -> None:
    (root / "f").write_text("y" * MAX_LINE_CHARS + "\n" + "y" * (MAX_LINE_CHARS + 1) + "\n")

    assert matched(search(root, "y")) == [
        {"path": "f", "line": 1, "text": "y" * MAX_LINE_CHARS},
        {"path": "f", "line": 2, "text": "y" * MAX_LINE_CHARS + "…"},
    ]


def test_search_skips_a_file_it_cannot_read_unless_asked_for_it(root: Path) -> None:
    (root / "a.txt").chmod(0)

    assert matched(search(root, "one")) == [{"path": "sub/b.txt", "line": 2, "text": "none"}]
    assert_error(search(root, "one", "a.txt"), "io_error")


def test_search_reads_nothing_outside(root: Path, outside: Path) -> None:
    (root / "file").symlink_to("../outside/secret.txt")
    (root / "dir").symlink_to(outside)
    (root / "here").write_text("TOP\n")

    observation = search(root, "TOP")

    assert matched(observation) == [{"path": "here", "line": 1, "text": "TOP"}]
    assert SECRET not in observation.content


@pytest.mark.parametrize("query", ["one\ntwo", "one\r", "\ud800"])
def test_search_refuses_a_bad_query(root: Path, query: str) -> None:
    assert_error(search(root, query), "invalid_input")


# --- Paths -----------------------------------------------------------------------


@pytest.mark.parametrize("tool", TOOLS, ids=tool_name)
@pytest.mark.parametrize(
    "path",
    [
        "../outside/secret.txt",
        "sub/../../outside/secret.txt",
        "sub/../a.txt",
        "{outside}/secret.txt",
        "{root}/a.txt",
        "file_link",
        "dir_link/secret.txt",
        "dir_link",
        "dangling",
        "climbing",
        "absolute_inside",
    ],
)
def test_paths_that_are_rejected(root: Path, outside: Path, tool: Tool, path: str) -> None:
    build(
        root,
        {
            "file_link": str(outside / "secret.txt"),
            "dir_link": "../outside",
            "dangling": "../outside/new.txt",
            "climbing": "sub/../../outside/secret.txt",
            "absolute_inside": str(root / "a.txt"),
        },
    )
    before = describe(root), describe(outside)

    observation = call(tool, path.format(root=root, outside=outside), root)

    assert_error(observation, "path_rejected")
    assert observation.data == {"error": "path_rejected"}
    assert SECRET not in observation.content
    assert str(root) not in observation.content
    assert (describe(root), describe(outside)) == before


@pytest.mark.parametrize("tool", TOOLS, ids=tool_name)
@pytest.mark.parametrize(
    "path",
    [".git/config", ".GIT/config", "sub/.agent-bisect/x", "into_git", "into_git_dir/config"],
)
def test_excluded_directories_are_refused(root: Path, tool: Tool, path: str) -> None:
    build(root, {".git": {"config": File(SECRET.encode(), False)}, "into_git": ".git/config"})
    build(root, {"into_git_dir": ".git"})
    build(root / "sub", {".agent-bisect": {"x": File(SECRET.encode(), False)}})
    before = describe(root)

    observation = call(tool, path, root)

    assert_error(observation, "path_rejected")
    assert SECRET not in observation.content
    assert describe(root) == before


def test_search_skips_excluded_directories(root: Path) -> None:
    build(root, {".git": {"config": File(b"TOP", False)}, ".gitignore": File(b"TOP", False)})
    build(root / "sub", {".Agent-Bisect": {"x": File(b"TOP", False)}})

    assert matched(search(root, "TOP")) == [{"path": ".gitignore", "line": 1, "text": "TOP"}]
    assert_ok(read(root, ".gitignore"))


# --- Bad input -------------------------------------------------------------------

VALID: dict[str, JsonObject] = {
    "read_file": {"path": "a.txt"},
    "write_file": {"path": "a.txt", "content": "x"},
    "apply_patch": {"path": "a.txt", "edits": [{"old": "one", "new": "1"}]},
    "search": {"query": "one", "path": "a.txt"},
}


def bad_inputs() -> list[tuple[Tool, Mapping[str, JsonValue], str]]:
    cases: list[tuple[Tool, Mapping[str, JsonValue], str]] = []
    for tool in TOOLS:
        valid = VALID[tool.spec.name]
        cases += [
            (tool, {}, "invalid_input"),
            (tool, {**valid, "extra": 1}, "invalid_input"),
            (tool, {**valid, "path": ""}, "invalid_input"),
            (tool, {**valid, "path": "a\0b"}, "path_rejected"),
            (tool, {**valid, "path": "a\ud800"}, "path_rejected"),
        ]
        cases += [(tool, {**valid, key: 5}, "invalid_input") for key in valid]
        # write_file creates a missing file, and search takes a directory.
        if tool is not WRITE_FILE:
            cases.append((tool, {**valid, "path": "nowhere"}, "not_found"))
        if tool is not SEARCH:
            cases += [
                (tool, {**valid, "path": "sub"}, "not_a_file"),
                (tool, {**valid, "path": "."}, "not_a_file"),
            ]
        cases.append((tool, {**valid, "path": "fifo"}, "not_a_file"))
        cases.append((tool, {**valid, "path": "a.txt/x"}, "io_error"))
    cases += [
        (APPLY_PATCH, {"path": "a.txt", "edits": []}, "invalid_input"),
        (APPLY_PATCH, {"path": "a.txt", "edits": [{"old": "", "new": "x"}]}, "invalid_input"),
        (APPLY_PATCH, {"path": "a.txt", "edits": [{"old": "one"}]}, "invalid_input"),
        (APPLY_PATCH, {"path": "a.txt", "edits": [{"old": "one", "new": 1}]}, "invalid_input"),
        (SEARCH, {"query": ""}, "invalid_input"),
    ]
    return cases


@pytest.mark.parametrize(("tool", "tool_input", "code"), bad_inputs(), ids=tool_name)
def test_bad_input_is_an_error_observation(
    root: Path, tool: Tool, tool_input: JsonObject, code: str
) -> None:
    os.mkfifo(root / "fifo")  # opening one must not block
    before = sorted(root.rglob("*")), (root / "a.txt").read_bytes()

    observation = tool.run(tool_input, root)

    assert_error(observation, code)
    assert observation.data == {"error": code}
    assert str(root) not in observation.content
    assert (sorted(root.rglob("*")), (root / "a.txt").read_bytes()) == before


HUGE = "x" * 50_000


@pytest.mark.parametrize(
    ("tool", "tool_input", "mentions"),
    [
        (APPLY_PATCH, {"path": "a.txt", "edits": HUGE}, ["edits", "'array'"]),
        (WRITE_FILE, {"path": "a.txt", "content": {"k": HUGE}}, ["content", "'string'"]),
        (READ_FILE, {"path": "a.txt", HUGE: 1}, ["Additional properties", "unexpected"]),
        (READ_FILE, {"path": HUGE}, ["xxx"]),
    ],
    ids=["edits-string", "content-object", "unknown-argument", "long-path"],
)
def test_errors_do_not_repeat_a_huge_input(
    root: Path, tool: Tool, tool_input: JsonObject, mentions: list[str]
) -> None:
    observation = tool.run(tool_input, root)

    assert observation.is_error
    assert len(observation.content) < 1000
    for text in mentions:
        assert text in observation.content


# --- Observations ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "keys"),
    [
        (READ_FILE, {"path", "size_bytes", "truncated"}),
        (WRITE_FILE, {"path", "bytes_written", "created"}),
        (APPLY_PATCH, {"path", "edits_applied"}),
        (SEARCH, {"matches", "truncated"}),
    ],
    ids=tool_name,
)
def test_observations_are_structured(root: Path, tool: Tool, keys: set[str]) -> None:
    ok = tool.run(VALID[tool.spec.name], root)
    failed = tool.run({**VALID[tool.spec.name], "path": "../x"}, root)

    assert_ok(ok)
    assert set(ok.data) == keys
    assert_error(failed, "path_rejected")
    assert set(failed.data) == {"error"}
    for observation in (ok, failed):
        assert json.loads(json.dumps(observation.data)) == observation.data


def test_observations_do_not_depend_on_where_the_root_is(tmp_path: Path) -> None:
    calls: list[tuple[Tool, JsonObject]] = [(tool, VALID[tool.spec.name]) for tool in TOOLS]
    calls += [
        (READ_FILE, {"path": "nowhere"}),
        (READ_FILE, {"path": "dir"}),
        (READ_FILE, {"path": "a.txt/x"}),
        (READ_FILE, {"path": "locked"}),
        (READ_FILE, {"path": "absolute"}),
        (READ_FILE, {"path": "/etc/hosts"}),
        (WRITE_FILE, {"path": "new/f", "content": "x"}),
        (APPLY_PATCH, {"path": "a.txt", "edits": [{"old": "zzz", "new": ""}]}),
        (SEARCH, {"query": "o"}),
    ]
    results: list[list[Observation]] = []
    roots = [tmp_path / "first", tmp_path / "second" / "deeper"]
    for root in roots:
        root.mkdir(parents=True)
        build(
            root,
            {
                "a.txt": File(b"one\n", False),
                "dir": {},
                "locked": File(b"", False),
                "absolute": str(root / "a.txt"),
            },
        )
        (root / "locked").chmod(0)
        results.append([tool.run(tool_input, root) for tool, tool_input in calls])

    assert results[0] == results[1]
    for observation in results[0]:
        assert str(tmp_path) not in observation.content + json.dumps(observation.data)


@pytest.mark.parametrize("tool", TOOLS, ids=tool_name)
def test_a_missing_root_raises(tmp_path: Path, tool: Tool) -> None:
    with pytest.raises(OSError):
        tool.run(VALID[tool.spec.name], tmp_path / "missing")
