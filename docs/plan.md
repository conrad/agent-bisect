# Build plan (v1)

This plan builds the v1 described in [design.md](design.md), to be used as described in [workflow.md](workflow.md). Each step is one focused commit with its own tests, and leaves the repo green (tests, lint, types). Postponed features are listed in design.md, not here.

## Milestone 0: Skeleton

0. **Project scaffold.** Set up `uv init` with the package `agent_bisect` and a `mise.toml` pinning Python 3.14. Add pytest, ruff and pyright, an `agent-bisect --help` CLI stub, and a single `check` target that runs tests, lint and types.

## Milestone 1: Storage and snapshots

1. **SQLite schema and migrations.** Use the spec §3 DDL with these changes:
   - `runs` gets `parent_run_id` and `replay_from_step`, so replays are runs too.
   - `replay_experiments.operator` becomes `resample | policy | context`. `shapley_estimate` and `root_cause_tag` are dropped for now.
   - A new `triage_results` table records the rerun pass rate for each run.
   - A `schema_version` table tracks migrations, and `connect()` turns on WAL and foreign keys.

   *Test:* the tables exist, foreign keys are enforced, and the cascade delete works.
2. **Content-addressed blob store.** Add `put(bytes) -> sha`, `get(sha)`, and `put_json` with canonical JSON. Writes are atomic (temp file + rename) and deduplicated, stored as `blobs/ab/abcd…`.
3. **Tree snapshotter.** Add `snapshot(workspace) -> tree_sha`, using the dedicated `GIT_DIR`. It excludes `.agent-bisect/` and handles an empty workspace. Also add `changed_paths(tree_a, tree_b)`.
4. **Tree mounter.** Add `mount(tree_sha, dest)`, which restores a snapshot into a fresh sandbox directory.
   *Acceptance (M1):* make 10 mutations, restore step 4, and check that contents, paths and executable bits match exactly.

## Milestone 2: Harness and recording (`run`, `list`)

5. **Repository layer.** Add `Run` and `Step` dataclasses with insert and query helpers. All SQL lives in one module.
6. **`ModelClient` and test models.** The protocol takes messages and tools, and returns an assistant message with token usage. Two test models:
   - `ScriptedModel` replays canned responses.
   - `SimulatedPolicy` chooses among canned actions with a seeded random generator, and its success odds depend on the workspace state. This lets tests build tasks with a known pass rate and a known point of no return. Milestones 3–5 are tested against it.
7. **Tools.** Add `read_file`, `write_file`, `apply_patch`, `bash` and `search`, jailed to the sandbox root. Each returns a structured observation and declares whether it changes files.
8. **Agent loop.** Each step runs the model, executes the tool calls, snapshots the workspace if anything changed, and saves the step. Every step stores `prompt_messages_hash` and `post_state_sha`. The loop has a step cap and a token budget.
9. **Oracle runner.** Run the oracle command and capture the exit code and stderr. Parse the failing artifacts, starting with pytest JUnit XML.
10. **`run` and `list` commands.** Define the task JSON format, and support `--suite`.
    *Acceptance (M2):* a sample task recorded with `ScriptedModel`, where every step has a valid prompt hash and state SHA.
11. **Anthropic adapter,** with prompt caching. Smoke-test it by hand, and keep it out of the default test run.

## Milestone 3: Replay core (`triage`)

12. **Replay from step *k*.**
    - Restore the workspace to its state before step *k* and the conversation from the blob store.
    - Resume the loop as a child run linked to a `replay_experiments` row.
    - Support a replay length cap, parallel rollouts, and token accounting.
    - Define the intervention interface: a hook that may change the conversation or the model before resuming.
13. **`triage` command.** Rerun from step 0 K times (default 8) and record the pass rate.
14. **Interventions:** `resample` (same model), `policy` (stronger model) and `context` (the pruning rule in design.md). Each one is its own commit.

## Milestone 4: Localization (`localize`, `show`)

15. **Bisection.**
    - Pick the method from the triage result, using the table in design.md.
    - Search only over steps where the model chose an action.
    - A step counts as recoverable if any of its K rollouts passes.
    - After converging, re-probe the step before the critical one and the critical step. If the drop isn't clean, report the curve.
    - Stop at the token budget.
16. **Explanation.**
    - Diff the original action at *k\** against the actions of the rollouts that passed.
    - Run the context ablation at *k\**.
    - Label the curve's shape: a sharp cliff or a gradual decline.
17. **`localize` and `show` commands,** with human-readable output and `--json` output.
    *Acceptance (M4), all with `SimulatedPolicy`:*
    - A fault at step 12 of 30 is found as step 12.
    - With a distractor placed in the context, the context ablation reports a rescue.
    - A task that always fails gets the stronger-model method.
    - A failure that doesn't reproduce is reported as such.

## Milestone 5: Fixtures and evaluation (`export-golden`, `check`)

18. **`export-golden`.** Write a JSONL fixture containing the task, the state before *k\**, the conversation, the bad action and the passing alternatives.
19. **`check`.** Replay a given agent version from each fixture K times and report the pass rates.
20. **Fault-injection generator.** Build tasks with a known true step, on top of `SimulatedPolicy` first, then with a real model.
21. **Evaluation.** Measure the three v1 metrics (top-1 accuracy, average distance from the true step, rollouts per localization) on the injected tasks. Then collect and evaluate a set of real failures. That last part spends real tokens, so confirm the budget first.
