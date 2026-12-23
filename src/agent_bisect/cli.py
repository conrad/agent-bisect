"""Command-line entry point."""

import argparse
import sys
from collections.abc import Sequence

from agent_bisect.gitcheck import GitError, require_git


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="agent-bisect",
        description=(
            "Find the step where a failed LLM agent run became unrecoverable, "
            "by replaying it from saved checkpoints."
        ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    try:
        require_git()
    except GitError as e:
        print(f"agent-bisect: error: {e}", file=sys.stderr)
        return 2
    return 0


def run() -> None:
    """Console-script entry point."""
    sys.exit(main())
