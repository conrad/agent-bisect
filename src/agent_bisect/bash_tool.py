"""The `bash` tool: a model-chosen command, run in the command sandbox.

A failing command isn't a tool error, because failing tests and a `grep` with no match are
ordinary results. As with the file tools, the workspace's own path is kept out of what the
model sees, because a replay mounts the workspace elsewhere. In free-form output that is best
effort: a path glued to other text, or encoded, stays as it is.
"""

import re
from pathlib import Path
from typing import Any

from agent_bisect.interfaces import JsonObject, Observation, Tool, ToolSpec
from agent_bisect.sandbox import (
    DEFAULT_TIMEOUT_S,
    MAX_OUTPUT_BYTES,
    CommandSandbox,
    SandboxResult,
)
from agent_bisect.tool_support import ToolError, error_observation, object_schema, validate_input

MAX_COMMAND_CHARS = 100_000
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


class _BashTool:
    def __init__(self, sandbox: CommandSandbox, spec: ToolSpec, timeout_s: float) -> None:
        self._sandbox = sandbox
        self._spec = spec
        self._timeout_s = timeout_s

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    @property
    def changes_files(self) -> bool:
        return True

    def run(self, tool_input: JsonObject, root: Path) -> Observation:
        try:
            command = self._command(dict(tool_input))
        except ToolError as error:
            return error_observation(error.code, str(error), **error.data)
        # `--`, or bash would read a command that starts with `-` as its own options.
        result = self._sandbox.run(["/bin/bash", "-c", "--", command], root)
        return self._observation(result, root)

    def _command(self, arguments: dict[str, Any]) -> str:
        validate_input(self._spec, arguments)
        command: str = arguments["command"]
        if "\0" in command:
            raise ToolError("invalid_input", "command can't hold a NUL character")
        try:
            command.encode()
        except UnicodeEncodeError:
            raise ToolError("invalid_input", "command can't be encoded as UTF-8") from None
        return command

    def _observation(self, result: SandboxResult, root: Path) -> Observation:
        process = result.process
        # The workspace can show up under the path given or the one it resolves to.
        paths = {
            str(root.resolve()): ".",
            str(root.absolute()): ".",
            str(result.temp_dir): "$TMPDIR",
        }

        def text(output: bytes) -> str:
            return _replace_paths(output.decode(errors="replace"), paths)

        content = text(process.head)
        if process.truncated:
            content = _on_new_line(content) + (
                f"[truncated: showing the first {len(process.head)} and last "
                f"{len(process.tail)} of {process.output_bytes} bytes]\n{text(process.tail)}"
            )
        if process.timed_out:
            status = (
                f"[timed out after {self._timeout_s:g} s; "
                "the command and its child processes were killed]"
            )
        else:
            status = f"[exit code: {process.exit_code}]"
        data: dict[str, Any] = {
            "exit_code": process.exit_code,
            "timed_out": process.timed_out,
            "truncated": process.truncated,
            "output_bytes": process.output_bytes,
        }
        if process.timed_out:
            data["error"] = "timeout"
        return Observation(
            content=_on_new_line(content) + status, is_error=process.timed_out, data=data
        )


def _on_new_line(text: str) -> str:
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


def bash_tool(
    *,
    network: bool = False,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
) -> Tool:
    """The tool for one task. The model can't change the limits set here."""
    access = "it has network access" if network else "there is no network"
    spec = ToolSpec(
        name="bash",
        description=(
            "Run a shell command with bash, in the workspace. It runs in a sandbox: it can "
            f"write only in the workspace and $TMPDIR, and {access}. It is stopped after "
            f"{timeout_s:g} s. Output (stdout and stderr together) over {max_output_bytes} "
            "bytes is cut in the middle. Background processes are killed when the command "
            "ends, and $TMPDIR and $HOME are new and empty for each command."
        ),
        input_schema=object_schema(
            ["command"],
            command={"type": "string", "minLength": 1, "maxLength": MAX_COMMAND_CHARS},
        ),
    )
    sandbox = CommandSandbox(
        network=network, timeout_s=timeout_s, max_output_bytes=max_output_bytes
    )
    return _BashTool(sandbox, spec, timeout_s)
