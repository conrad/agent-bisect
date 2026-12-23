# agent-bisect

A tool that finds the step where a failed LLM agent run became unrecoverable, by replaying the run from saved checkpoints.

## Read first

- `docs/design.md`: what v1 is and why it differs from the original spec. This is the source of truth for decisions.
- `docs/plan.md`: the numbered build steps, each with "Done when" criteria, plus the invariants (I1–I9).
- `docs/workflow.md`: how the tool is meant to be used.
- `docs/spec.md`: the original spec, kept for reference. Where it disagrees with `design.md`, `design.md` wins.

## How to work through the plan

- Build **one step at a time**, in order, and only what that step asks for. Don't build ahead.
- Before writing code, re-read the step's "Done when" criteria and the invariants it names. Write the tests for them first, or alongside the code.
- A step is done only when everything under "How each step is verified" in `plan.md` holds. Report failures as they are; don't weaken a criterion to make it pass.
- Commit each step on its own, with a message starting `Step N:`. Don't push without asking.
- If a step can't be done as written, or the design looks wrong, stop and say so. If the user agrees to a change, update `design.md` or `plan.md` in the same commit as the change.

## Commands

- `uv run agent-bisect ...` runs the CLI.
- `scripts/check` runs lint, format check, types and tests with branch coverage (≥ 90%). It skips `slow`, `bench` and `real_model` tests.
- `uv run pytest -m slow`, `-m bench` and `-m e2e` run those layers.
- `uv run pytest -m real_model` spends real tokens. **Never run it without the user confirming a budget first.**

## Rules

- Python 3.14 (via `mise.toml`) and `uv`. Never use pip.
- pyright runs in strict mode. All SQL lives in the repository module.
- Normal tests must never reach the network (`pytest-socket` enforces this).
- Model-chosen commands run only through the command sandbox (Step 9). Never run them directly on the machine, including in tests and scripts.
- Disk on this machine is tight. Mount workspaces as APFS clones, clean up sandboxes, and check `df -h /` before anything that could use more than a few GB.
- `spike/` is throwaway experiment code. It's exempt from `check`, and nothing in `src/` may import from it.
