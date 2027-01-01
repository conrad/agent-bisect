"""A sandboxed command's output, made into text that is the same in every sandbox.

The workspace's own path and the temp directory's are taken out, because a replay mounts the
workspace elsewhere. In free-form output that is best effort: a path glued to other text, or
encoded, stays as it is.
"""

import re
from pathlib import Path

from agent_bisect.sandbox import SandboxResult

# What can carry a file name on, so that `/a/root` isn't found in `/a/root2` or `/b/a/root`.
_NAME_CHAR = r"[\w\-~+@%]"
# A colour code or a `\n`, real or written out. It ends in a letter or digit that isn't part
# of a name.
_ESCAPE = (
    r"(?:(?:\x1b|\\x1b|\\033|\\u001b|\\e)\[[0-9;]*[A-Za-z]"
    r"|\\(?:[abfnrtv]|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}))"
)
# A compiler's `-I` and the like.
_FLAG = r"-{1,2}[A-Za-z][\w\-]*"
# What can come right before a path, as opposed to the front of a longer one.
_PATH_START = re.compile(rf"(?:{_ESCAPE}(?:{_FLAG})?|(?<![\w\-~+@%./]){_FLAG}|(?<!{_NAME_CHAR}))\Z")
# How far back to look for it, which keeps long output quick.
_LOOK_BACK = 64


def clean_paths(text: str, result: SandboxResult, root: Path) -> str:
    """`text` with the workspace's path as `.` and the temp directory's as `$TMPDIR`."""
    # The workspace can show up under the path given or the one it resolves to.
    paths = {
        str(root.resolve()): ".",
        str(root.absolute()): ".",
        str(result.temp_dir): "$TMPDIR",
    }
    return _replace_paths(text, paths)


def output_text(result: SandboxResult, root: Path) -> str:
    """The captured output, with its paths cleaned and a marker where it was cut."""
    process = result.process

    def text(output: bytes) -> str:
        return clean_paths(output.decode(errors="replace"), result, root)

    content = text(process.head)
    if process.truncated:
        content = on_new_line(content) + (
            f"[truncated: showing the first {len(process.head)} and last "
            f"{len(process.tail)} of {process.output_bytes} bytes]\n{text(process.tail)}"
        )
    return content


def on_new_line(text: str) -> str:
    return text if not text or text.endswith("\n") else f"{text}\n"


def _starts_a_path(text: str, at: int) -> bool:
    return _PATH_START.search(text, max(0, at - _LOOK_BACK), at) is not None


def _replace_paths(text: str, paths: dict[str, str]) -> str:
    # Longest first, in case one path is inside another.
    for path in sorted(paths, key=len, reverse=True):
        # A dot carries the name on only if more of it follows: `root.bak`, not `root.`.
        pattern = rf"{re.escape(path)}(?!{_NAME_CHAR}|\.{_NAME_CHAR})"
        text = re.sub(
            pattern,
            lambda found, name=paths[path]: (
                name if _starts_a_path(found.string, found.start()) else found[0]
            ),
            text,
        )
    return text
