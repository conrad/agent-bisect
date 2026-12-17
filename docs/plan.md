# Build plan (v1)

This plan builds the v1 described in [design.md](design.md), to be used as described in [workflow.md](workflow.md). Postponed features are listed in design.md, not here.

## How each step is verified

Every step is one focused commit. A step is done only when all of the following hold:

1. **Its "Done when" criteria pass.** These are written before the code, and each one is checked by an automated test unless it says *manual*.
2. **The rules under "Invariants" that the step touches have tests,** and those tests pass.
3. **`check` passes:** tests, lint (ruff) and types (pyright).
4. **Optionally, `/code-review` has been run on the step's diff** and its findings fixed or answered.

Test layers, as pytest markers:

| Marker | What it covers | When it runs |
|---|---|---|
| *(none)* | Unit and integration tests, plus Hypothesis property tests | Every `check` |
| `slow` | Statistical tests of the search over many seeds | Before each milestone ends, and on demand |
| `e2e` | The actual CLI commands on fixture tasks | Every `check`, once they exist |
| `real_model` | Calls to a real model, which spend tokens | Only at the checkpoints below, after the budget is confirmed |

There's no CI yet. A GitHub Actions workflow that runs `check` comes once the repo is pushed.

## Invariants

These must always hold. Each is tested from the step that introduces the code it covers, and stays in the suite after that.

- **I1. The user's repo is never touched.** The checksum of the workspace's `.git` directory, if it has one, is the same before and after `run`, `triage`, `localize` and `check`. *(Steps 3, 8, 12)*
- **I2. Restoring a snapshot gives back the same snapshot.** `snapshot(mount(sha)) == sha`, and `mount(snapshot(dir))` reproduces `dir`. Both are tested with Hypothesis over randomly generated file trees, including empty dirs, executable bits, unicode names and binary files. *(Steps 3, 4)*
- **I3. Replaying with no change reproduces the run exactly.** Replay from any step *k* with no intervention, using the recorded model outputs (`ScriptedModel`). The replay must give the same actions, the same `post_state_sha` at every step, and the same oracle result as the original run. *(Step 12, re-checked by every later step that changes replay)*
- **I4. Blobs can't be corrupted.** Every blob's file name equals the SHA-256 of its contents. A write that crashes partway leaves no blob behind. *(Step 2)*
- **I5. Token accounting adds up, and budgets hold.** The step token counts sum to the run totals. A replay or localization never spends more than its budget allows, give or take one step. *(Steps 8, 12, 15)*
- **I6. Every run leaves a clean sandbox.** Replay sandboxes are deleted afterwards, even when the run errors, so temp directories don't pile up. *(Step 12)*

## Milestone 0: Skeleton

0. **Project scaffold.** Set up `uv init` with the package `agent_bisect` and a `mise.toml` pinning Python 3.14. Add pytest, Hypothesis, ruff and pyright, an `agent-bisect --help` CLI stub, and a `check` target.
   *Done when:*
   - `uv run agent-bisect --help` exits 0.
   - `check` runs tests, lint and types, and passes on a single trivial test.
   - The pytest markers `slow`, `e2e` and `real_model` are registered, and `slow` and `real_model` tests are skipped by default.

## Milestone 1: Storage and snapshots

1. **SQLite schema and migrations.** Use the spec §3 DDL with these changes:
   - `runs` gets `parent_run_id` and `replay_from_step`, so replays are runs too.
   - `replay_experiments.operator` becomes `resample | policy | context`. `shapley_estimate` and `root_cause_tag` are dropped for now.
   - A new `triage_results` table records the rerun pass rate for each run.
   - A `schema_version` table tracks migrations, and `connect()` turns on WAL and foreign keys.

   *Done when:*
   - Migrating a new DB creates every table and index.
   - Migrating again changes nothing.
   - `PRAGMA foreign_keys` and `journal_mode` read back as on and `wal`.
   - Inserting a step for a run that doesn't exist fails.
   - Deleting a run cascades to its steps and experiments.
   - The CHECK constraints reject bad statuses and operators.
2. **Content-addressed blob store.** Add `put(bytes) -> sha`, `get(sha)`, and `put_json` with canonical JSON. Writes are atomic (temp file + rename) and deduplicated, stored as `blobs/ab/abcd…`.
   *Done when:*
   - Round trips work for bytes and JSON.
   - Putting the same content twice creates one file.
   - Two JSON objects that differ only in key order get the same SHA.
   - `get` of an unknown SHA raises a clear error.
   - I4 holds, including a crash injected between writing the temp file and renaming it.
3. **Tree snapshotter.** Add `snapshot(workspace) -> tree_sha`, using the dedicated `GIT_DIR`. It excludes `.agent-bisect/` and handles an empty workspace. Also add `changed_paths(tree_a, tree_b)`.
   *Done when:*
   - The same contents always give the same SHA, and any change to content, path or executable bit changes it.
   - An empty workspace gives git's empty-tree SHA.
   - `.agent-bisect/` is never included.
   - `changed_paths` correctly reports added, modified and deleted files.
   - It works in a workspace that isn't a git repo and in one that is.
   - I1 holds.
4. **Tree mounter.** Add `mount(tree_sha, dest)`, which restores a snapshot into a fresh sandbox directory.
   *Done when:*
   - I2 holds (property test).
   - Mounting into a directory that isn't empty fails.
   - **Milestone 1 acceptance:** make 10 mutations, snapshotting after each. Restore step 4 and check that contents, paths and executable bits match step 4 byte for byte.

## Milestone 2: Harness and recording (`run`, `list`)

5. **Repository layer.** Add `Run` and `Step` dataclasses with insert and query helpers. All SQL lives in one module.
   *Done when:*
   - Every field round-trips through the DB unchanged.
   - Steps come back ordered by `step_index`.
   - No SQL appears outside this module (checked by a grep test).
6. **`ModelClient` and test models.** The protocol takes messages and tools, and returns an assistant message with token usage.
   - `ScriptedModel` replays canned responses.
   - `SimulatedPolicy` chooses among canned actions with a seeded random generator, and its success odds depend on the workspace state.

   *Done when:*
   - `ScriptedModel` returns its responses in order and fails clearly when it runs out.
   - `SimulatedPolicy` with the same seed and inputs gives the same output.
   - Across 1,000 seeds, its observed pass rate is within ±5 points of its configured rate.
   - A policy configured with a point of no return at step *k* passes from steps before *k* at the configured rate, and never from step *k* onward.
7. **Tools.** Add `read_file`, `write_file`, `apply_patch`, `bash` and `search`, jailed to the sandbox root. Each returns a structured observation and declares whether it changes files.
   *Done when:*
   - Each tool works on its happy path.
   - `../` paths, absolute paths and symlinks pointing outside the sandbox are rejected.
   - `bash` runs with the sandbox as its working directory and has a timeout.
   - A patch that fails to apply returns a structured error and leaves no partial edit.
   - The "changes files" flag is correct for each tool.
8. **Agent loop.** Each step runs the model, executes the tool calls, snapshots the workspace if anything changed, and saves the step. The loop has a step cap and a token budget.
   *Done when:*
   - With `ScriptedModel`, every recorded step has a `prompt_messages_hash` that resolves to the exact messages the model was sent.
   - Every step has a `post_state_sha` that mounts to the workspace as it was after that step.
   - A step that doesn't change files carries the previous SHA forward.
   - The step cap and token budget end the run with `TIMEOUT` or `BUDGET_EXCEEDED`.
   - I1 and I5 hold.
9. **Oracle runner.** Run the oracle command and capture the exit code and stderr. Parse the failing artifacts, starting with pytest JUnit XML.
   *Done when:* fixture JUnit files with zero failures, several failures, a collection error and an oracle timeout each give the right status and artifacts.
10. **`run` and `list` commands,** with the task JSON format and `--suite` support.
    *Done when:*
    - An `e2e` test records a passing task and a failing task with `ScriptedModel`, and `list --status FAIL` shows only the failing one.
    - An invalid task file fails with a readable error.
    - **Milestone 2 acceptance:** every step of the recorded runs has a valid prompt hash and state SHA (re-checked through the CLI).
11. **Anthropic adapter,** with prompt caching.
    *Done when:*
    - Unit tests with mocked HTTP responses pass for tool calls, usage counts and cache tokens.
    - *Manual, `real_model`:* one short real task runs end to end, and the second and later calls show cache reads.

## Milestone 3: Replay core (`triage`)

12. **Replay from step *k*.**
    - Restore the workspace to its state before step *k* and the conversation from the blob store.
    - Resume the loop as a child run linked to a `replay_experiments` row.
    - Support a replay length cap, parallel rollouts, and token accounting.
    - Define the intervention interface: a hook that may change the conversation or the model before resuming.

    *Done when:*
    - **I3 holds for every *k* of a 20-step recorded run.**
    - Parallel rollouts don't share or clobber each other's sandboxes.
    - The length cap ends replays as configured.
    - I5 and I6 hold.
13. **`triage` command.** Rerun from step 0 K times (default 8) and record the pass rate.
    *Done when:*
    - On `SimulatedPolicy` tasks set to pass 0%, 50% and 100% of the time, triage reports rates consistent with those settings over 200 reruns each (`slow`).
    - The result is stored in `triage_results`.
    - **Checkpoint A (*manual, `real_model`*, budget confirmed first):** run triage on 2–3 real failing tasks with the Anthropic adapter. Confirm that replays run cleanly and that the pass rates are usable, meaning neither always 0 nor always 100. A person records the results in `docs/checkpoints.md`. If real agents don't produce usable pass rates, stop and revisit the design before Milestone 4.
14. **Interventions:** `resample` (same model), `policy` (stronger model) and `context` (the pruning rule in design.md). Each one is its own commit.
    *Done when:*
    - `resample` with `ScriptedModel` is equivalent to the no-change replay (I3).
    - `policy` sends every call from step *k* onward to the configured model, and none before.
    - `context` produces the expected pruned conversation for fixture conversations (a golden-file test), and the pruned conversation is saved in the blob store.

## Milestone 4: Localization (`localize`, `show`)

15. **Bisection.**
    - Pick the method from the triage result, using the table in design.md.
    - Search only over steps where the model chose an action.
    - A step counts as recoverable if any of its K rollouts passes.
    - After converging, re-probe the step before the critical one and the critical step. If the drop isn't clean, report the curve.
    - Stop at the token budget.

    *Done when:*
    - The method chosen matches the table for each triage outcome.
    - Steps that only executed a tool are never probed.
    - The number of probes is at most ⌈log₂ N⌉ plus the re-probes.
    - Running out of budget returns a partial result marked as incomplete.
    - **Statistical test (`slow`):** over 300 `SimulatedPolicy` tasks, with the critical step placed at random and pass rates before it between 20% and 80%, top-1 accuracy is ≥ 90% and the average distance from the true step is ≤ 0.5.
16. **Explanation.**
    - Diff the original action at *k\** against the actions of the rollouts that passed.
    - Run the context ablation at *k\**.
    - Label the curve's shape: a sharp cliff or a gradual decline.

    *Done when:*
    - On fixture runs, the diff shows the original action and each distinct passing action, with duplicates grouped.
    - The context ablation reports a rescue on a task with an injected distractor, and no rescue on a control task without one.
    - Curves built to be sharp or gradual are labelled correctly.
17. **`localize` and `show` commands,** with human-readable output and `--json` output.
    *Done when:*
    - The `--json` output validates against a JSON Schema checked into the repo.
    - **Milestone 4 acceptance (`e2e`, `SimulatedPolicy`):**
      - A fault at step 12 of 30 is found as step 12.
      - With a distractor in the context, the context ablation reports a rescue.
      - A task that always fails gets the stronger-model method.
      - A failure that doesn't reproduce is reported as such.
    - **Checkpoint B (*manual, `real_model`*, budget confirmed first):** localize 2–3 real failures. A person reads each reported critical step and its diff, and judges whether the answer is right, ambiguous, or wrong. The verdicts go in `docs/checkpoints.md`. A wrong answer becomes a bug or a design question before Milestone 5.

## Milestone 5: Fixtures and evaluation (`export-golden`, `check`)

18. **`export-golden`.** Write a JSONL fixture containing the task, the state before *k\**, the conversation, the bad action and the passing alternatives.
    *Done when:*
    - The fixture validates against a JSON Schema.
    - It is self-contained: it can be loaded and replayed after the original DB and blob store are deleted.
    - Exporting a run with ΔP below 0.80 is refused unless `--force` is given.
19. **`check`.** Replay a given agent version from each fixture K times and report the pass rates.
    *Done when:*
    - Run on its own fixture, the original agent reproduces the failure (0 passes).
    - A `SimulatedPolicy` configured as "fixed" passes.
    - The exit code is non-zero when any fixture falls below a given pass threshold, so it can gate CI.
20. **Fault-injection generator.** Build tasks with a known true step, on top of `SimulatedPolicy` first, then with a real model.
    *Done when:*
    - Every generated task's recorded run actually fails.
    - Its stated true step is the real point of no return, checked by replaying from steps *k*−1 and *k*.
21. **Evaluation.** Measure the three v1 metrics (top-1 accuracy, average distance from the true step, rollouts per localization) on the injected tasks. Then collect and evaluate a set of real failures.
    *Done when:*
    - An evaluation report is generated with all three metrics on both sets.
    - The real-failure set (*`real_model`*, budget confirmed first) has verdicts from a person for each localization.
