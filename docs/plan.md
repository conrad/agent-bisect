# Build plan (v1)

This plan builds the v1 described in [design.md](design.md), to be used as described in [workflow.md](workflow.md). Postponed features are listed in design.md, not here. The repo's [CLAUDE.md](../CLAUDE.md) says how to work through these steps.

## How each step is verified

Every step is one focused commit, whose message starts with `Step N:`. A step is done only when all of the following hold:

1. **Its "Done when" criteria pass.** These are written before the code, and each one is checked by an automated test unless it says *manual*.
2. **The invariants the step touches have tests,** and those tests pass.
3. **`check` passes.** It runs tests, lint (ruff), types (pyright, strict mode), and branch coverage of at least 90% on the core modules: blob store, snapshots, sandbox, replay and bisection.
4. **Any performance budgets the step names pass** (`bench` tests).

At the end of each milestone, run `/code-review` on the milestone's diff at a higher effort level, then fix or answer its findings.

Test layers, as pytest markers:

| Marker | What it covers | When it runs |
|---|---|---|
| *(none)* | Unit and integration tests, plus Hypothesis property tests | Every `check` |
| `e2e` | The actual CLI commands on fixture tasks | Every `check`, once they exist |
| `slow` | Statistical tests over many seeds | Before each milestone ends, and on demand |
| `bench` | Performance budgets | Before each milestone ends, and on demand |
| `real_model` | Calls to a real model, which spend tokens | Only at the checkpoints below, after the budget is confirmed |

Network access is blocked in every test except `real_model` (`pytest-socket`), so no other test can call an API by accident.

**Mutation testing.** At the end of Milestones 3 and 4, run `mutmut` on the replay and bisection modules. Each mutant that survives gets a new test or a written reason it doesn't matter.

There's no CI yet. A GitHub Actions workflow that runs `check` comes once the repo is pushed.

## Invariants

These must always hold. Each is tested from the step that introduces the code it covers, and stays in the suite after that.

- **I1. The user's repo is never touched.** The checksum of the workspace's `.git` directory, if it has one, is the same before and after `run`, `triage`, `localize` and `check`. *(Steps 4, 10, 14)*
- **I2. Restoring a snapshot gives back the same snapshot.** `snapshot(mount(sha)) == sha`, and `mount(snapshot(dir))` reproduces `dir`. Both are tested with Hypothesis over randomly generated file trees, including empty dirs, executable bits, unicode names and binary files. *(Steps 4, 5)*
- **I3. Replaying with no change reproduces the run exactly.** Replay from any step *k* with no intervention, using the recorded model outputs (`ScriptedModel`). The replay must give the same actions, the same `post_state_sha` at every step, and the same oracle result as the original run. *(Step 14, re-checked by every later step that changes replay)*
- **I4. Blobs can't be corrupted.** Every blob's file name equals the SHA-256 of its contents. A write that crashes partway leaves no blob behind. *(Step 3)*
- **I5. Token accounting adds up, and budgets hold.** The step token counts sum to the run totals. A replay or localization never spends more than its budget allows, give or take one step. *(Steps 10, 14, 18)*
- **I6. Every run leaves a clean sandbox.** Replay sandboxes are deleted afterwards, even when the run errors. *(Step 14)*
- **I7. Interrupted runs are marked as interrupted.** Killing a run partway (SIGINT, SIGTERM, a crash) leaves it marked `INTERRUPTED`, with every step saved before the kill intact, and never half-saved. *(Steps 10, 14)*
- **I8. Parallel rollouts write to SQLite safely.** Concurrent rollouts writing to the same DB lose no rows and hit no "database is locked" errors. *(Step 14)*
- **I9. Model-chosen commands stay inside the sandbox.** A `bash` command can't:
  - write outside its sandbox directory,
  - read `~/.ssh`, `~/.aws`, or `.env` files outside the sandbox,
  - reach the network unless the task allows it,
  - see secret environment variables.

  *(Step 9, re-checked in Step 14)*

## Step S: Feasibility spike (before Step 0)

- [x] S: Feasibility spike

A throwaway experiment that tests the core assumptions before anything is built. The details are in [spike.md](spike.md).
*Done when:*
- `docs/spike.md` has results for its questions and a go / adjust / stop recommendation.
- You have reviewed the recommendation.

*Outcome (2026-12-22):* **Adjust**, accepted. The pass-rate curve is the main output, rollouts default to 8 per step, and a replay-fidelity check is added (Step 15). The API-backend fidelity test was skipped; Checkpoint A covers it instead.

## Milestone 0: Skeleton

- [x] 0: Project scaffold
- [x] 1: Interfaces, schemas and shared test fixtures

0. **Project scaffold.**
   - Set up `uv init` with the package `agent_bisect` and a `mise.toml` pinning Python 3.14.
   - Add pytest, Hypothesis, pytest-socket, pytest-benchmark, coverage, ruff, pyright (strict) and mutmut.
   - Add an `agent-bisect --help` CLI stub, a `check` target, and a `.gitignore` that covers `.agent-bisect/`.

   *Done when:*
   - `uv run agent-bisect --help` exits 0.
   - `check` runs tests, lint, types and coverage, and passes on a single trivial test.
   - The markers are registered. `slow`, `bench` and `real_model` are skipped by default.
   - A test that opens a socket fails unless it's marked `real_model`.
   - The CLI exits with a clear error if git is older than 2.40.
1. **Interfaces, schemas and shared test fixtures.**
   - Write typed definitions, with no implementations, for `ModelClient`, `Tool`, `Intervention`, `OracleResult`, `Run` and `Step`.
   - Write JSON Schemas for the task file, `localize --json` output and golden fixtures.
   - Add a `tests/fixtures/` package with a tiny sample repo task (a small Python project with a failing test), and builders that create recorded runs for tests.

   *Done when:*
   - pyright strict passes on the interfaces.
   - Example files validate against each schema, and invalid examples are rejected.
   - The sample task's oracle fails on the starting state and passes on a known fix.

## Milestone 1: Storage and snapshots

- [x] 2: SQLite schema and migrations
- [x] 3: Content-addressed blob store
- [x] 4: Tree snapshotter
- [x] 5: Tree mounter

2. **SQLite schema and migrations.** Use the spec §3 DDL with these changes:
   - `runs` gets `parent_run_id` and `replay_from_step`, so replays are runs too.
   - `runs.final_status` also allows `INTERRUPTED` (I7).
   - `replay_experiments.operator` becomes `resample | policy | context`. `shapley_estimate` and `root_cause_tag` are dropped for now.
   - A new `triage_results` table records the rerun pass rate for each run.
   - A `schema_version` table tracks migrations, and `connect()` turns on WAL, foreign keys and a busy timeout.

   *Done when:*
   - Migrating a new DB creates every table and index.
   - Migrating again changes nothing.
   - `PRAGMA foreign_keys` and `journal_mode` read back as on and `wal`.
   - Inserting a step for a run that doesn't exist fails.
   - Deleting a run cascades to its steps and experiments.
   - The CHECK constraints reject bad statuses and operators.
3. **Content-addressed blob store.** Add `put(bytes) -> sha`, `get(sha)`, and `put_json` with canonical JSON. Writes are atomic (temp file + rename) and deduplicated, stored as `blobs/ab/abcd…`.
   *Done when:*
   - Round trips work for bytes and JSON.
   - Putting the same content twice creates one file.
   - Two JSON objects that differ only in key order get the same SHA.
   - `get` of an unknown SHA raises a clear error.
   - I4 holds, including a crash injected between writing the temp file and renaming it.
4. **Tree snapshotter.** Add `snapshot(workspace) -> tree_sha`, using the dedicated `GIT_DIR`. It excludes `.agent-bisect/` and handles an empty workspace. Also add `changed_paths(tree_a, tree_b)`.
   *Done when:*
   - The same contents always give the same SHA, and any change to content, path or executable bit changes it.
   - An empty workspace gives git's empty-tree SHA.
   - `.agent-bisect/` is never included.
   - `changed_paths` correctly reports added, modified and deleted files.
   - It works in a workspace that isn't a git repo and in one that is.
   - I1 holds.
   - *Budget (`bench`):* a snapshot of a 10,000-file workspace after a one-file change takes under 200 ms.
5. **Tree mounter.** Add `mount(tree_sha, dest)`.
   - The first mount of a SHA materializes it into a cache directory.
   - Every mount, including the first, then gets an APFS clone (`cp -cR`) of the cached tree, falling back to a plain copy where clones aren't supported.

   *Done when:*
   - I2 holds (property test).
   - Mounting into a directory that isn't empty fails.
   - Changing a file in one clone never affects the cache or another clone.
   - The fallback to a plain copy is tested.
   - *Budget (`bench`):* mounting a cached 10,000-file tree takes under 1 s, and 8 clones of a 1 GB tree add under 50 MB of disk use.
   - **Milestone 1 acceptance:** make 10 mutations, snapshotting after each. Restore step 4 and check that contents, paths and executable bits match step 4 byte for byte.

## Milestone 2: Harness and recording (`run`, `list`)

- [x] 6: Repository layer
- [x] 7: Test models
- [x] 8: File tools
- [x] 9: Command sandbox and the `bash` tool
- [x] 10: Agent loop
- [ ] 11: Oracle runner
- [ ] 12: `run` and `list` commands
- [ ] 13: Anthropic adapter

6. **Repository layer.** Add the DB helpers for `Run` and `Step`. All SQL lives in one module.
   *Done when:*
   - Every field round-trips through the DB unchanged.
   - Steps come back ordered by `step_index`.
   - No SQL appears outside this module (checked by a grep test).
7. **Test models.**
   - `ScriptedModel` replays canned responses.
   - `SimulatedPolicy` chooses among canned actions with a seeded random generator, and its success odds depend on the workspace state.

   *Done when:*
   - `ScriptedModel` returns its responses in order and fails clearly when it runs out.
   - `SimulatedPolicy` with the same seed and inputs gives the same output.
   - Across 1,000 seeds, its observed pass rate is within ±5 points of its configured rate.
   - A policy configured with a point of no return at step *k* passes from steps before *k* at the configured rate, and never from step *k* onward.
8. **File tools.** Add `read_file`, `write_file`, `apply_patch` and `search`, jailed to the sandbox root. Each returns a structured observation and declares whether it changes files.
   *Done when:*
   - Each tool works on its happy path.
   - `../` paths, absolute paths and symlinks pointing outside the sandbox are rejected.
   - A patch that fails to apply returns a structured error and leaves no partial edit.
   - The "changes files" flag is correct for each tool.
9. **Command sandbox and the `bash` tool.** `bash` runs under `sandbox-exec` with a deny-by-default profile:
   - it can write only to the sandbox directory and a private temp directory,
   - it has no network unless the task allows it,
   - its environment is built from an allowlist of variables,
   - it has a timeout and an output size cap.

   *Done when:*
   - I9 holds, tested with commands that try each forbidden action (write to `$HOME`, `cat ~/.ssh/*`, `curl`, `env`), all of which fail.
   - Normal commands (`python -m pytest`, `ls`, `grep`) work.
   - A timed-out command kills its whole process group.
   - Output over the cap is truncated, with a marker.
10. **Agent loop.** Each step runs the model, executes the tool calls, snapshots the workspace if anything changed, and saves the step. The loop has a step cap and a token budget.
    *Done when:*
    - With `ScriptedModel`, every recorded step has a `prompt_messages_hash` that resolves to the exact messages the model was sent.
    - Every step has a `post_state_sha` that mounts to the workspace as it was after that step.
    - A step that doesn't change files carries the previous SHA forward.
    - The step cap and token budget end the run with `TIMEOUT` or `BUDGET_EXCEEDED`.
    - I1, I5 and I7 hold.
    - *Budget (`bench`):* the harness adds under 50 ms per step on a 1,000-file workspace, with a file changed at every step and the snapshot included, not counting the model and tools.
11. **Oracle runner.** Run the oracle command inside the command sandbox, and capture the exit code and stderr. Parse the failing artifacts, starting with pytest JUnit XML.
    *Done when:* fixture JUnit files with zero failures, several failures, a collection error and an oracle timeout each give the right status and artifacts.
12. **`run` and `list` commands,** with the task file format and `--suite` support.
    *Done when:*
    - An `e2e` test records a passing task and a failing task with `ScriptedModel`, and `list --status FAIL` shows only the failing one.
    - An invalid task file fails with a readable error.
    - **Milestone 2 acceptance:** every step of the recorded runs has a valid prompt hash and state SHA (re-checked through the CLI).
13. **Anthropic adapter,** with prompt caching and cache-hit reporting.
    *Done when:*
    - Unit tests with mocked HTTP responses pass for tool calls, usage counts and cache tokens.
    - *Manual, `real_model`:* one short real task runs end to end, and the second and later calls show cache reads.

## Milestone 3: Replay core (`triage`, `gc`)

- [ ] 25: Export a snapshot once when first mounts happen together (needs 5)
- [ ] 14: Replay from step k (needs 25)
- [ ] 15: `triage` command and replay-fidelity check
- [ ] 16: Interventions
- [ ] 17: `gc` command and disk reporting

**Step 25: Export a snapshot once when first mounts happen together.** Build this before Step 14, whose parallel rollouts mount the same snapshot at the same time. Today every caller that finds no cache entry exports its own full copy, and all but one are thrown away, so 8 first mounts of a 1 GB tree briefly need about 8 GB ([review of PR #7](https://github.com/conrad/agent-bisect/pull/7)).

*Done when:*

- 8 simultaneous first mounts of one snapshot export it once, all succeed, and leave one cache entry and no staging directory.
- This holds both for threads in one process and for separate processes.
- If the caller doing the export fails or is killed, a waiting caller takes over, and none hangs.
- First mounts of different snapshots don't wait for each other.
- A mount that's already cached still runs no git and doesn't wait.

14. **Replay from step *k*.**
    - Mount the workspace state from before step *k*, and restore the conversation from the blob store.
    - Resume the loop as a child run linked to a `replay_experiments` row.
    - Support a replay length cap, parallel rollouts (each in its own clone), and token accounting.
    - Implement the `Intervention` hook.

    *Done when:*
    - **I3 holds for every *k* of a 20-step recorded run.**
    - Parallel rollouts never share a sandbox.
    - The length cap ends replays as configured.
    - I1, I5, I6, I7 and I8 hold (I8 tested with 8 concurrent rollouts).
    - I9 still holds inside replays.
15. **`triage` command and replay-fidelity check.**
    - Rerun from step 0 K times (default 8) and record the pass rate.
    - Then replay from the first model-chosen step K times and compare the two rates (Fisher's exact test, see design.md). Warn when p < 0.05.

    *Done when:*
    - On `SimulatedPolicy` tasks set to pass 0%, 50% and 100% of the time, triage reports rates consistent with those settings over 200 reruns each (`slow`).
    - The result and the fidelity check are stored in `triage_results`.
    - The fidelity check passes for an unbiased `SimulatedPolicy` and warns for one whose replays are made to pass less often (`slow`).
    - **Checkpoint A (*manual, `real_model`*, budget confirmed first):** run triage and the fidelity check on 2–3 real failing tasks with the Anthropic adapter. Confirm that replays run cleanly, that the pass rates match what the spike found, and whether replays are biased (the spike's open question). A person records the results in `docs/checkpoints.md`.
16. **Interventions:** `resample` (same model), `policy` (stronger model) and `context` (the pruning rule in design.md). Each one is its own commit.
    *Done when:*
    - `resample` with `ScriptedModel` is equivalent to the no-change replay (I3).
    - `policy` sends every call from step *k* onward to the configured model, and none before.
    - `context` produces the expected pruned conversation for fixture conversations (a golden-file test), and the pruned conversation is saved in the blob store.
17. **`gc` command and disk reporting.** Remove runs older than a given age (or chosen runs), then blobs, cached trees and git objects that nothing references any more. Report the space freed.
    *Done when:*
    - After `gc`, every remaining run can still be replayed (I3).
    - Nothing a remaining run references is deleted.
    - Unreferenced data is gone.
    - `--dry-run` deletes nothing and reports what would be deleted.

## Milestone 4: Localization (`localize`, `show`)

- [ ] 18: Bisection
- [ ] 19: Explanation
- [ ] 20: `localize` and `show` commands

18. **Bisection.**
    - Pick the method from the triage result, using the table in design.md.
    - Search only over steps where the model chose an action.
    - A step counts as recoverable if any of its K rollouts passes. The remaining rollouts at a step are cancelled once one passes.
    - Probe results are reused for the same step and intervention.
    - After converging, re-probe the step before the critical one and the critical step with all K rollouts.
    - The result is the curve over the probed steps. It names a critical step only when the drop is clean; a flat curve is reported as "no critical step found".
    - Stop at the token budget.

    *Done when:*
    - The method chosen matches the table for each triage outcome.
    - Steps that only executed a tool are never probed.
    - The number of probes is at most ⌈log₂ N⌉ plus the re-probes.
    - Cancellation after a pass and probe reuse are both tested.
    - Running out of budget returns a partial result marked as incomplete.
    - A run that fails from every probed step is reported as "no critical step found", not as step 1.
    - **Statistical test (`slow`):** over 300 `SimulatedPolicy` tasks, with the critical step placed at random and pass rates before it between 20% and 80%, top-1 accuracy is ≥ 90% and the average distance from the true step is ≤ 0.5.
19. **Explanation.**
    - Diff the original action at *k\** against the actions of the rollouts that passed.
    - Run the context ablation at *k\**.
    - Label the curve's shape: a sharp cliff or a gradual decline.

    *Done when:*
    - On fixture runs, the diff shows the original action and each distinct passing action, with duplicates grouped.
    - The context ablation reports a rescue on a task with an injected distractor, and no rescue on a control task without one.
    - Curves built to be sharp or gradual are labelled correctly.
20. **`localize` and `show` commands,** with human-readable output and `--json` output. The curve is shown first, with the fidelity check's result next to it.
    - `localize --estimate` predicts the token use without spending any.
    - The output reports tokens spent, the cache hit rate and the disk used.

    *Done when:*
    - The `--json` output validates against its schema.
    - On `SimulatedPolicy` tasks with known token use, the estimate is within ±30% of the actual.
    - **Milestone 4 acceptance (`e2e`, `SimulatedPolicy`):**
      - A fault at step 12 of 30 is found as step 12.
      - With a distractor in the context, the context ablation reports a rescue.
      - A task that always fails gets the stronger-model method.
      - A failure that doesn't reproduce is reported as such.
    - **Checkpoint B (*manual, `real_model`*, budget confirmed first):** localize 2–3 real failures. A person reads each reported critical step and its diff, and judges whether the answer is right, ambiguous, or wrong. The verdicts go in `docs/checkpoints.md`. A wrong answer becomes a bug or a design question before Milestone 5.

## Milestone 5: Fixtures and evaluation (`export-golden`, `check`)

- [ ] 21: `export-golden`
- [ ] 22: `check`
- [ ] 23: Fault-injection generator
- [ ] 24: Evaluation

21. **`export-golden`.** Write a JSONL fixture containing the task, the state before *k\**, the conversation, the bad action and the passing alternatives.
    *Done when:*
    - The fixture validates against its schema.
    - It is self-contained: it can be loaded and replayed after the original DB and blob store are deleted.
    - Exporting a run with ΔP below 0.80 is refused unless `--force` is given.
22. **`check`.** Replay a given agent version from each fixture K times and report the pass rates.
    *Done when:*
    - Run on its own fixture, the original agent reproduces the failure (0 passes).
    - A `SimulatedPolicy` configured as "fixed" passes.
    - The exit code is non-zero when any fixture falls below a given pass threshold, so it can gate CI.
23. **Fault-injection generator.** Build tasks with a known true step, on top of `SimulatedPolicy` first, then with a real model.
    *Done when:*
    - Every generated task's recorded run actually fails.
    - Its stated true step is the real point of no return, checked by replaying from steps *k*−1 and *k*.
24. **Evaluation.** Measure the three v1 metrics (top-1 accuracy, average distance from the true step, rollouts per localization) on the injected tasks. Then collect and evaluate a set of real failures.
    *Done when:*
    - An evaluation report is generated with all three metrics on both sets.
    - The real-failure set (*`real_model`*, budget confirmed first) has verdicts from a person for each localization.
