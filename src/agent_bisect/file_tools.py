"""The file tools: `read_file`, `write_file`, `apply_patch` and `search`.

Each one works inside the sandbox root, through `Jail`. Anything the model can put
right comes back as an error observation, with `data["error"]` naming the kind.
Observations never add the root's own path: a replay mounts the workspace elsewhere,
and has to see the same results.
"""

import codecs
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_bisect.interfaces import JsonObject, Observation, Tool, ToolSpec
from agent_bisect.jail import Jail, NotAFileError, Parts, PathRejectedError
from agent_bisect.tool_support import ToolError, error_observation, object_schema, validate_input

MAX_READ_BYTES = 100_000
MAX_MATCHES = 200
MAX_LINE_CHARS = 500
# git's rule for a binary file: a NUL byte this near the start.
_BINARY_CHECK_BYTES = 8192


type _Function = Callable[[Jail, dict[str, Any]], Observation]


class _FileTool:
    def __init__(self, spec: ToolSpec, changes_files: bool, function: _Function) -> None:
        self._spec = spec
        self._changes_files = changes_files
        self._function = function

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    @property
    def changes_files(self) -> bool:
        return self._changes_files

    def run(self, tool_input: JsonObject, root: Path) -> Observation:
        # Outside the `try`: a bad root is the harness's fault, so it raises.
        with Jail(root) as jail:
            arguments: dict[str, Any] = dict(tool_input)
            path = arguments.get("path", ".")
            try:
                validate_input(self._spec, arguments)
                return self._function(jail, arguments)
            except ToolError as error:
                return error_observation(error.code, str(error), **error.data)
            except PathRejectedError as error:
                return error_observation("path_rejected", str(error))
            except NotAFileError as error:
                return error_observation("not_a_file", f"{error}: {path!r}")
            except FileNotFoundError:
                return error_observation("not_found", f"no such file or directory: {path!r}")
            except OSError as error:
                # Not `str(error)`, which can hold the root's path.
                return error_observation("io_error", f"{error.strerror}: {path!r}")


def _encode(text: str, name: str) -> bytes:
    try:
        return text.encode()
    except UnicodeEncodeError:
        raise ToolError("invalid_input", f"{name} can't be encoded as UTF-8") from None


_PATH: JsonObject = {
    "type": "string",
    "minLength": 1,
    "description": "Relative to the workspace, without '..'.",
}


def _read_file(jail: Jail, arguments: dict[str, Any]) -> Observation:
    parts = jail.resolve(arguments["path"], file=True)
    with jail.open_file(parts) as file:
        size = os.fstat(file.fileno()).st_size
        data = file.read(MAX_READ_BYTES + 1)
    truncated = len(data) > MAX_READ_BYTES
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        # Not final when cut, so a character split by the cap is dropped.
        text = decoder.decode(data[:MAX_READ_BYTES], final=not truncated)
    except UnicodeDecodeError:
        raise ToolError("not_text", f"not a UTF-8 text file: {arguments['path']!r}") from None
    if truncated:
        newline = "" if text.endswith("\n") else "\n"
        text += f"{newline}[truncated: showing the first {MAX_READ_BYTES} of {size} bytes]"
    return Observation(
        content=text,
        data={"path": "/".join(parts), "size_bytes": size, "truncated": truncated},
    )


def _write_file(jail: Jail, arguments: dict[str, Any]) -> Observation:
    # Encoded before the disk is touched, so text that can't be leaves no trace.
    data = _encode(arguments["content"], "content")
    parts = jail.resolve(arguments["path"], file=True)
    created = jail.replace_file(parts, data)
    path = "/".join(parts)
    verb = "Created" if created else "Overwrote"
    return Observation(
        content=f"{verb} {path!r} ({len(data)} bytes).",
        data={"path": path, "bytes_written": len(data), "created": created},
    )


def _apply_patch(jail: Jail, arguments: dict[str, Any]) -> Observation:
    parts = jail.resolve(arguments["path"], file=True)
    edits = [(_encode(e["old"], "old"), _encode(e["new"], "new")) for e in arguments["edits"]]
    with jail.open_file(parts) as file:
        data = file.read()
    # All in memory, so an edit that fails leaves the file as it was.
    for index, (old, new) in enumerate(edits):
        start = data.find(old)
        if start == -1:
            raise ToolError(
                "edit_not_found",
                f"edit {index}: `old` isn't in the file. No edit was applied.",
                edit=index,
            )
        # From the next byte, so that overlapping matches count.
        if data.find(old, start + 1) != -1:
            raise ToolError(
                "edit_ambiguous",
                f"edit {index}: `old` occurs more than once, so include more of the "
                "surrounding text. No edit was applied.",
                edit=index,
            )
        data = data[:start] + new + data[start + len(old) :]
    jail.replace_file(parts, data)
    path = "/".join(parts)
    return Observation(
        content=f"Applied {len(edits)} edit(s) to {path!r}.",
        data={"path": path, "edits_applied": len(edits)},
    )


def _search(jail: Jail, arguments: dict[str, Any]) -> Observation:
    query: str = arguments["query"]
    if "\n" in query or "\r" in query:
        raise ToolError("invalid_input", "query must be a single line")
    needle = _encode(query, "query")
    start = jail.resolve(arguments.get("path", "."))
    try:
        jail.open_file(start).close()
    except NotAFileError:
        files = jail.walk_files(start)
    else:
        files = iter([start])

    matches: list[tuple[str, int, str]] = []
    truncated = False
    for parts in files:
        try:
            for number, line in _matching_lines(jail, parts, needle):
                if len(matches) == MAX_MATCHES:
                    truncated = True
                    break
                matches.append(("/".join(parts), number, line))
        except OSError, NotAFileError:
            # Only an error on the path that was asked for is worth reporting.
            if parts == start:
                raise
        if truncated:
            break

    lines = [f"{path}:{number}: {text}" for path, number, text in matches]
    if truncated:
        lines.append(f"[truncated: showing the first {MAX_MATCHES} matches]")
    return Observation(
        content="\n".join(lines) or "No matches.",
        data={
            "matches": [{"path": p, "line": n, "text": t} for p, n, t in matches],
            "truncated": truncated,
        },
    )


def _matching_lines(jail: Jail, parts: Parts, needle: bytes) -> list[tuple[int, str]]:
    """The numbers and texts of the lines holding `needle`, one more than the cap at most."""
    found: list[tuple[int, str]] = []
    with jail.open_file(parts) as file:
        if b"\0" in file.read(_BINARY_CHECK_BYTES):
            return found
        file.seek(0)
        for number, line in enumerate(file, 1):
            line = line.removesuffix(b"\n").removesuffix(b"\r")
            if needle in line:
                text = line.decode(errors="replace")
                if len(text) > MAX_LINE_CHARS:
                    text = text[:MAX_LINE_CHARS] + "…"
                found.append((number, text))
                if len(found) > MAX_MATCHES:
                    break
    return found


READ_FILE: Tool = _FileTool(
    ToolSpec(
        name="read_file",
        description=(
            "Read a UTF-8 text file in the workspace. "
            f"Only the first {MAX_READ_BYTES} bytes of a bigger file are shown."
        ),
        input_schema=object_schema(["path"], path=_PATH),
    ),
    changes_files=False,
    function=_read_file,
)

WRITE_FILE: Tool = _FileTool(
    ToolSpec(
        name="write_file",
        description=(
            "Create a file in the workspace, or replace all of its contents. "
            "Missing parent directories are created."
        ),
        input_schema=object_schema(["path", "content"], path=_PATH, content={"type": "string"}),
    ),
    changes_files=True,
    function=_write_file,
)

APPLY_PATCH: Tool = _FileTool(
    ToolSpec(
        name="apply_patch",
        description=(
            "Edit one existing file by replacing exact text. Edits apply in order, and each "
            "`old` must occur exactly once. If any edit fails, the file isn't changed."
        ),
        input_schema=object_schema(
            ["path", "edits"],
            path=_PATH,
            edits={
                "type": "array",
                "minItems": 1,
                "items": object_schema(
                    ["old", "new"],
                    old={"type": "string", "minLength": 1},
                    new={"type": "string"},
                ),
            },
        ),
    ),
    changes_files=True,
    function=_apply_patch,
)

SEARCH: Tool = _FileTool(
    ToolSpec(
        name="search",
        description=(
            "Find lines containing `query` (literal, case-sensitive text) in a file, or in the "
            "files under a directory. Symlinks, binary files, .git and .agent-bisect are "
            f"skipped. At most {MAX_MATCHES} matches are shown."
        ),
        input_schema=object_schema(["query"], query={"type": "string", "minLength": 1}, path=_PATH),
    ),
    changes_files=False,
    function=_search,
)
