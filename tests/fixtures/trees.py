"""File trees as plain data, to build on disk and to read back."""

import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from hypothesis import strategies as st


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


def directories(children: st.SearchStrategy[Node]) -> st.SearchStrategy[dict[str, Node]]:
    pairs = st.lists(st.tuples(_names, children), max_size=4, unique_by=lambda p: _fold(p[0]))
    return pairs.map(dict)


_leaves: st.SearchStrategy[Node] = st.builds(File, st.binary(max_size=64), st.booleans()) | _names
nodes: st.SearchStrategy[Node] = st.recursive(
    _leaves, lambda children: _leaves | directories(children), max_leaves=10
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
