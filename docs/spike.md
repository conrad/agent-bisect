# Feasibility spike

**Budget approved: 25M input-token hard cap, raised to 32M on 2026-12-20 for a second resample.**

A throwaway experiment, run before Step 0, to test whether the core assumptions in [design.md](design.md) hold for real agents. If they don't, we change the design before building on it.

## Questions

1. **Do real agents give pass rates that are neither always 0% nor always 100%?** Same-model bisection needs a task the agent sometimes passes. *Measured by:* rerunning each task from the start 8 times.
2. **Is there a point of no return that can be found?** In a failed run, does the pass rate from step *k* drop to zero at some step, and is the drop sharp enough to locate? *Measured by:* resampling from several steps of 2 failed runs.
3. **Does replay work in practice?** After the workspace and conversation are restored, does the agent carry on sensibly, or does it get confused? *Measured by:* reading replay transcripts.
4. **What does a rollout really cost?** Tokens per rollout and the cache hit rate, to set realistic budgets and check the 10–30M token estimate in workflow.md.
5. *(Optional)* **Does a stronger model rescue a task that always fails, and from which step?**

## Setup

- **Code:** a single throwaway script in `spike/`, about 300 lines, run with `uv run`. It isn't held to `check` and won't be reused. The real build starts clean at Step 0.
- **Agent loop:** a minimal Anthropic SDK tool-use loop. After every step it saves the message list as JSON and an APFS clone of the workspace (`cp -cR`).
- **Tools:** `read_file`, `write_file`, `list_files` and `run_tests` only. `run_tests` runs the task's oracle command. There's **no general `bash` tool**, so no command sandbox is needed yet. Model-chosen commands never run on the machine.
- **Replay:** clone the saved workspace from step *k*−1, load the saved messages, and continue the loop.
- **Models:**
  - The agent under test is Claude Haiku 5.5 (`claude-haiku-5-5`). It's cheaper and fails more often than larger models, which makes pass rates between 0% and 100% more likely.
  - The stronger model for question 5 is Claude Sonnet 5.5 (`claude-sonnet-5-5`).
  - Both are checked against the Anthropic docs before the script is written.
- **Safety cap:** the script tracks tokens and stops at a hard total budget.
- **Test sandbox:** `run_tests` and the oracle execute code the model wrote, so pytest runs under `sandbox-exec`:
  - writes only inside the workspace and a private temp directory,
  - no network,
  - no reads of `~/.ssh`, `~/.aws`, `~/.config` and similar,
  - a minimal environment with no API keys.

  `spike.py sandbox-check` checks these.
- **Two backends**, chosen with `runs --backend api|pro`. A replay always uses the backend of the run it starts from.
  - `api` (default): calls the Messages API with `ANTHROPIC_API_KEY`, billed per token. The script controls the exact message list.
  - `pro`: runs the same agent through the Claude Agent SDK (`spike/pro.py`), using the Claude Code login, so it counts against a Pro or Max plan's usage limits and needs no API key. All of Claude Code's own tools, settings, hooks, MCP servers and skills are turned off, the system prompt is the spike's, and the model sees only the same 4 tools, which run in the script through the same sandbox. Each run is a Claude Code session. Replay forks the session at the transcript entry just before step *k* (`resume_session_at`).
  - **Known difference:** a forked session needs a new user message before it continues, so a `pro` replay from step *k* > 1 adds one user message, `Continue.`, after the restored history. The `api` backend adds nothing. Results from the two backends are reported separately and shouldn't be mixed.
  - Hitting the plan's usage limit ends the batch early: the run that hit it is marked `rate_limited`, isn't counted, and no more runs start. Rerun later for the rest.
- **One tool call per step** (`SERIAL_TOOLS` in `spike.py`, decided 2026-12-20). The agent may make one tool call per model call: the `api` backend sets `disable_parallel_tool_use`, and the `pro` backend refuses any extra call in the same response with a message telling the model to make it next time; the system prompt says so too. Without it, Haiku read every file in one or two steps and runs were 5–9 steps long, too few checkpoints to test bisection. `MAX_STEPS` went from 40 to 80 to match. Runs record `serial_tools`, `report` lists them separately, and earlier results (all without it) aren't comparable.
- **No model fallbacks:** server-side refusal fallbacks are deliberately left off, because a fallback to another model would mix two models' behaviour in the measurements. A refusal ends the run and is recorded as such.

## Tasks

The spike needs at least 4 tasks. Each is a small Python repo with a test-verified fix, hard enough that the agent sometimes fails.

**Chosen: tasks written for the spike** (option B; the user chose it over supplying real tasks). They're in `spike/tasks/`: `invoices`, `ratelimit`, `confload`, `jobgraph`, `csvql` and the feature task `csvjoin` (see Status). Each is a multi-file Python library (about 250–700 lines) whose specification is split across `README.md` and `docs/`. Each task has:

- **`repo/`**: the starting state the agent sees. Its `tests/` catch only 2 of the bugs.
- **`hidden/`**: tests for the rest of the specification, at least one per bug. The agent never sees them. The oracle runs pristine copies of the visible tests plus the hidden tests on a copy of the final workspace.
- **`solution/`**: the full reference library. `spike.py verify-tasks` checks that the oracle fails at the start and passes with the solution.
- **`bugs.py`**: builds `repo/<package>` from `solution/<package>` by applying 16–18 independent bugs (`--skip` leaves some out to make a task easier). Each bug is caught by the hidden tests when applied alone.

**Revision (2026-12-17).** The first versions of `invoices`, `ratelimit`, `confload` and `jobgraph` were ~100-line libraries with 3–5 bugs. Haiku 5.5 passed all four 8/8 in 4–6 steps, so they couldn't meet the decision rule. They were rebuilt in the `csvql` style above, which passed 6/8 in calibration. The runs of the old versions are kept, locally only, in `spike/runs/_v1/` and aren't counted.

This mirrors a common real failure: the agent fixes what the visible tests show, stops, and misses the rest of the specification. The known risk is that tasks written by the person testing the method may be tuned, without meaning to, to suit it. Treat the spike as a check on whether the mechanism works, not as evidence of how often real failures can be localized.

Options not taken: real tasks from your own agents (most realistic, but none were available), and SWE-bench tasks (each needs its own environment build, several GB of disk).

## Procedure

1. Run each task 8 times from the start, and record the pass rates and tokens (question 1 and part of question 4).
2. Pick 2 failed runs from tasks with pass rates between 10% and 90%.
3. For each, resample with the same model from 4 evenly spaced decision steps, 4 rollouts each, and plot the pass rate against the step (questions 2 and 4).
4. Read 3–4 replay transcripts and check that they carry on sensibly after the restore (question 3).
5. *(Optional)* For one task that always fails, replay with the stronger model from 3 steps (question 5).

## Budget estimate

This is rough and depends on task size. All figures are input tokens, most of them cache reads.

| Part | Rollouts | Input tokens |
|---|---|---|
| Reruns from the start (4 tasks × 8) | 32 full runs, ~25 steps each | ~10M |
| Resampling (2 runs × 4 steps × 4) | 32 partial runs, ~15 steps each | ~7M |
| Stronger model *(optional)* | ~12 partial runs | ~3M |
| **Total** | | **~15–20M**, plus ~1M output |

The script's hard cap is set at 32M input tokens (25M until 2026-12-20). Disk use is small, under 1 GB, since the workspaces are APFS clones of small repos.

## Decision rule

- **Go:** at least 2 of the 4 tasks pass between 10% and 90% of the time, and at least one of the 2 resampled runs shows a clear drop to 0% between two neighbouring probed steps, and replays carry on sensibly.
- **Adjust:** pass rates are in that range, but the drop is gradual everywhere. Then make the pass-rate curve the main output instead of a single step, raise the default rollouts, and re-plan Milestone 4.
- **Stop and rethink:** every task is near 0% or near 100%, or replays don't carry on sensibly after the restore. The core method doesn't hold, and the design needs revisiting.

## Status (2026-12-20): run, awaiting review

The spike has run. It used 29.6M of the 32M input-token cap (raised from 25M for a second resample), on the Pro plan. Results and a recommendation are below. **Step 0 waits for the user's review.**

How the setup changed on the way, in order (each change is recorded on the runs it applies to, and `report` keeps them apart):

1. **v2 tasks** (2026-12-17): the four small tasks were rebuilt at 250–400 lines with 16–18 bugs; `csvql` was added at ~700 lines. Haiku 5.5 still passed nearly everything.
2. **One tool call per step** (see Setup). Runs went from 5–9 steps to 15–28.
3. **Specs without hints**: the four v2 specs were rewritten so no rule is bolded, repeated or illustrated next to the bug it exposes.
4. **Haiku 5.5 at `low` effort** instead of `medium`.
5. **A feature task, `csvjoin`**: start from the correct `csvql` engine and implement aliases, qualified names, `INNER`/`LEFT JOIN`, `t.*` and `HAVING` from `docs/joins.md` (85 tests in all). Tasks can now set their own prompt in `task.json`.
6. **Claude Haiku 4.5 (`claude-haiku-4-5`) as the agent**, because Haiku 5.5 passed everything; and **`jobgraph` and `ratelimit` rebuilt without the bugs Haiku 4.5 missed in every run** (`J16`; `R8 R9 R17`, recorded as `built_with_skip` in `task.json`).

Superseded runs are kept locally under `spike/runs/_v1`, `_v2`, `_v3_serial_medium` and `_v4_untuned`.

## Results

### 1. Pass rates (question 1)

Fresh runs on the `pro` backend:

| Agent setting | invoices | ratelimit | confload | jobgraph | csvql | csvjoin |
|---|---|---|---|---|---|---|
| Haiku 5.5, medium, parallel tools (v2 tasks) | 8/8 | 8/8 | 8/8 | 8/8 | 6/8 | |
| Haiku 5.5, medium, one tool per step, unhinted specs | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | |
| Haiku 5.5, low, one tool per step | 3/3 | 3/3 | 2/3 | 3/3 | 3/3 | 3/3 |
| Haiku 4.5, one tool per step | 0/2 | 0/2 | 0/2 | 0/2 | 0/2 | 0/3 |
| Haiku 4.5, tuned tasks | | **4/8** | | **3/8** | | |

- **Haiku 5.5 is too strong for tasks of this size.** It reads every file, checks the code against the spec rule by rule, and fixes or builds everything in one pass, even with no hints in the spec and at low effort. It implemented the whole `csvjoin` feature correctly in all 3 runs.
- **Haiku 4.5 is on the other side of a cliff**: 0/13 untuned, but often close (1–4 hidden tests failing out of 23–85). Removing the 1–3 bugs it missed in every run put `jobgraph` and `ratelimit` in range.
- So the "Go" precondition (2 tasks between 10% and 90%) is **met, but only with a weaker model and tasks tuned to it, and on 8 runs per task.

### 2. Is there a point of no return? (question 2)

Two failed runs were resampled with Haiku 4.5, 8 rollouts per step. The "fresh" column is the task's pass rate from scratch (8 runs).

`jobgraph` `run-433a2b` (17 steps; failed one hidden test, `test_resource_held_by_running_job`). Steps 1–11 read the docs and code, step 12 ran the tests, **step 13 rewrote `scheduler.py` without fixing that bug**, steps 14–15 fixed the other files, step 16 saw the visible tests pass, step 17 stopped.

| From step | fresh | 6 | 11 | 13 | 14 | 16 |
|---|---|---|---|---|---|---|
| Pass rate | 3/8 | 1/8 | 3/8 | 0/8 | 0/8 | 0/8 |

`ratelimit` `run-225a44` (19 steps; failed two hidden tests, both about `SlidingLog` in `window.py`). Steps 1–13 read and ran tests, steps 14–17 rewrote the four modules (**`window.py` at step 15**), step 18 ran the tests, step 19 stopped.

| From step | fresh | 6 | 11 | 14 | 15 | 16 |
|---|---|---|---|---|---|---|
| Pass rate | 4/8 | 0/8 | 0/8 | 0/8 | 0/8 | 0/8 |

- **`jobgraph` shows a findable boundary.** The rate is about the fresh rate up to step 11 (3/8) and 0/24 from step 13, the step that wrote the file with the missed bug. A bisection between steps 11 and 13 finds it.
- **`ratelimit` shows no boundary: 0/40 from every step**, including step 6, although fresh runs pass 4/8. The same bug (`R12`, `SlidingLog.retry_after`) was missed in 39 of 40 replays. In 22 of them the agent also broke correct code (the idle-timeout boundary, a bug removed from this task when it was tuned).
- **Replays from early steps pass much less often than fresh runs.** Steps 1–5 are identical in every run of both tasks (the same files read in the same order), so a replay from step 6 starts from almost the same place as a fresh run. Yet replays from step 6 passed **1/16**, against **7/16** for fresh runs (Fisher exact p ≈ 0.04). The replays' behaviour looks the same on the surface (similar numbers of reads, writes and test runs). Possible causes: chance; the extra `Continue.` user message that `pro` replays add; or something else in how a forked Claude Code session resumes. **This wasn't resolved.** It matters, because a replay bias pushes every pass rate down and would make the tool place the point of no return too early.

### 3. Does replay work? (question 3)

Mechanically, yes: all 60 replays carried on from the restored history and workspace without confusion; after `Continue.` they picked up the next file or test run, and none restarted the task. One bug was fixed on the way (a relative `--run` path crashed the usage logger).

But see the last point under question 2: replays from early steps of the `pro` backend pass less often than fresh runs, so **replay fidelity is not yet established**. The `api` backend, which restores the exact message list and adds no message, wasn't run (it needs an API key).

### 4. Cost (question 4)

- Input tokens are 85–92% cache reads in every setting.
- Per fresh run: Haiku 4.5 on `jobgraph`/`ratelimit` 0.1–0.2M input; Haiku 5.5 on the v2 tasks 0.1–0.2M, on `csvql` 0.4–0.5M, on `csvjoin` 0.45–0.75M.
- Per replay: 28–200k input, falling with the start step. Resampling one 17–19-step run at 5 steps × 8 rollouts took about 3.5M input.
- The 10–30M estimate in workflow.md is reasonable for 25–40-step runs with 8 rollouts per step.
- Total for the spike: 29.6M input (most of it cache reads), 2.3M output, on the Pro plan, across two 5-hour usage windows; no money spent.

### 5. Stronger model (question 5)

Not run (budget).

### Recommendation: Adjust, and check replay fidelity first

- **Replay works mechanically** and is cheap enough.
- **Same-model pass rates between 0% and 100% exist but are fragile.** With hand-written tasks they took a weaker model (Haiku 4.5) and tasks tuned to it. Current models pass well-specified, few-hundred-line tasks almost every time. Real failures will come from bigger, messier tasks, and the tool should expect them.
- **A point of no return can be found in some runs, not all.** `jobgraph` had a clear one at the step that wrote the bad file; `ratelimit` was at 0% from every probed step. The tool should report the pass-rate curve as its main output, say plainly when the curve is flat (no step found), and use at least 8 rollouts per step. That is the decision rule's "Adjust": make the curve the main output, raise the default rollouts, and re-plan Milestone 4.
- **New requirement: a replay-fidelity check.** Replays from early steps passed 1/16 against 7/16 for fresh runs. Before trusting any curve, the tool must compare the pass rate from an early step (where the agent hasn't yet acted) with fresh runs, and warn when they differ. This belongs in the design as a check the tool runs, and it should be built early (around the replay engine), using the API backend's exact restore rather than a resume message.
- **Needs the user's decision before Step 0:** accept this and update `design.md`/`plan.md` (curve as main output, 8 rollouts by default, a replay-fidelity check), or first test fidelity directly on the `api` backend (about 16 fresh runs and 16 early-step replays of `jobgraph`/`ratelimit` with Haiku 4.5: roughly 3–4M input tokens; about $2 at Haiku 4.5 API prices of $1/MTok input, $0.10 cache hits, $5 output, though the minimum credit purchase is $5).

**Decision (2026-12-22):** the user accepted Adjust without the API test. `design.md` and `plan.md` now make the curve the main output, default to 8 rollouts and add the replay-fidelity check (Step 15, checked on real runs at Checkpoint A).

**How to pick up:** tasks are built and checked as before (`bugs.py [--skip]`, `bugcheck.py`, `verify-tasks`). The agent model is chosen with `--model` (`claude-haiku-4-5` for the in-range tasks). A fidelity test on the API: `runs --task jobgraph --n 8 --backend api --model claude-haiku-4-5`, then `replay --run <a failed run> --step 6 --n 8 --model claude-haiku-4-5`.
