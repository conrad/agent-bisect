"""Whether `sandbox-exec` can run here at all: macOS refuses it inside another sandbox."""

import subprocess

NESTED_REASON = "I9 NOT VERIFIED: already inside a sandbox"


def is_nested_refusal(exit_code: int, stderr: str) -> bool:
    return exit_code == 71 and "sandbox_apply: Operation not permitted" in stderr


def nested_sandbox_reason() -> str | None:
    """Why sandbox tests must be skipped, or None. Any other failure to start raises."""
    result = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode == 0:
        return None
    if is_nested_refusal(result.returncode, result.stderr):
        return NESTED_REASON
    raise RuntimeError(f"sandbox-exec failed (exit {result.returncode}): {result.stderr}")
