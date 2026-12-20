# Feasibility spike

**Budget approved: 25M input-token hard cap.**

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

**Chosen: tasks written for the spike** (option B; the user chose it over supplying real tasks). They're in `spike/tasks/`: `invoices`, `ratelimit`, `confload`, `jobgraph` and `csvql`. Each is a multi-file Python library (about 250–700 lines) whose specification is split across `README.md` and `docs/`. Each task has:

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

The script's hard cap is set at 25M input tokens. Disk use is small, under 1 GB, since the workspaces are APFS clones of small repos.

## Decision rule

- **Go:** at least 2 of the 4 tasks pass between 10% and 90% of the time, and at least one of the 2 resampled runs shows a clear drop to 0% between two neighbouring probed steps, and replays carry on sensibly.
- **Adjust:** pass rates are in that range, but the drop is gradual everywhere. Then make the pass-rate curve the main output instead of a single step, raise the default rollouts, and re-plan Milestone 4.
- **Stop and rethink:** every task is near 0% or near 100%, or replays don't carry on sensibly after the restore. The core method doesn't hold, and the design needs revisiting.

## Status (paused 2026-12-17): the tasks are too easy

**Where things stand.** Procedure step 1 (reruns from the start) has been done twice. Steps 2–5 (resampling, transcripts, stronger model) haven't started, because the "Go" rule needs at least 2 tasks with pass rates between 10% and 90%, and only csvql has one.

All runs used Claude Haiku 5.5 on the `pro` backend, 8 fresh runs per task:

| Task | v1 (~100 lines, 3–5 bugs) | v2 (250–400 lines, 16–18 bugs) | Steps per run (v2) | Input tokens per run (v2) |
|---|---|---|---|---|
| invoices | 8/8 | 8/8 | 5–8 | 50–86k |
| ratelimit | 8/8 | 8/8 | 5–9 | 44–91k |
| confload | 8/8 | 8/8 | 5–9 | 58–143k |
| jobgraph | 8/8 | 8/8 | 5–7 | 43–74k |
| csvql (~700 lines, 17 bugs) | n/a | **6/8** | 5–9 | 121–262k |

Tokens used so far: 5.3M input (4.1M of them cache reads) of the 25M cap, plus 0.85M output. The v2 batch of 32 runs took about 2.3M input tokens and didn't approach the plan's usage limit.

The two failed csvql runs, `run-172063` and `run-b4bfa9`, both missed `test_and_binds_tighter_than_or` (operator precedence). They are the only candidates so far for procedure step 2.

**Why the tasks are too easy (diagnosis, not yet tested).** The v2 specifications give the bugs away. Nearly every bug corresponds to one explicit sentence in `README.md` or `docs/`, often in bold ("**at least**", "**more than**", "the **last line with a net amount**"), and several have a worked example right next to the rule. Haiku reads the documents, compares the code with them rule by rule, and fixes everything in one pass. csvql differs in two ways: it has more code, and its rules interact (precedence, NULL logic, type inference), so fixing one part doesn't make the others obvious.

**A second problem: runs are short.** A step in the `pro` backend is one model call, and Haiku batches several reads or writes into one call, so runs take 5–9 steps. The plan assumed about 25 steps. With so few, "4 evenly spaced decision steps" covers almost every step, so a sharp drop between neighbouring probed steps says little about bisecting real 20–30-step runs. Changing the tasks alone may not fix this.

**Recommendations, in order:**

1. **Take the hints out of the specifications (cheap, try first).** In each v2 task's `README.md` and `docs/`: remove the bold, remove examples that sit next to a buggy rule (keep one overall example per document), remove "note that…" sentences, and state each rule once in plain prose, in the order a reader would meet it rather than one rule per bug. Keep everything the hidden tests check stated somewhere; the tasks must stay fair. Then run **3 calibration runs per task** (about 0.3M tokens) before spending 8.
2. **If a task still passes 3/3, rebuild it at csvql size.** About 600–700 lines, with rules that interact, so that a fix in one module changes behaviour that another rule depends on. csvql is the only design with evidence that it works (6/8).
3. **If tasks alone don't do it, change the agent. This is the user's call, not a default.** Options are a lower `EFFORT` for Haiku, or the `api` backend (where one step is one tool round, which may give more steps per run). Either changes what the spike measures, so record the decision here and don't mix results across agent settings or backends.
4. **Fallback for the "Go" rule:** csvql with different `bugs.py --skip` sets could give a second task in range, but it's the same codebase, so it's weak evidence. Use it only together with at least one other task.

**How to pick up:**

- Every v2 task is built the same way. Edit `spike/tasks/<task>/solution/` or `bugs.py`, then rebuild the starting code with `uv run spike/tasks/<task>/bugs.py [--skip IDS]`. Edit `repo/README.md`, `repo/docs/` and `repo/tests/` directly; `bugs.py` only rewrites `repo/<package>/`.
- After any change, run `uv run spike/bugcheck.py spike/tasks/<task>`, which checks that the solution passes and that each bug alone is caught, by the visible tests exactly for those labelled "visible". Then run `uv run spike/spike.py verify-tasks`.
- Before calibrating a changed task, move its old runs aside (e.g. to `spike/runs/_v2/<task>/`), so `report` counts only the current version. v1 runs are already in `spike/runs/_v1/`.
- Runs: `uv run spike/spike.py runs --task <task> --n 3 --backend pro`. Results: `uv run spike/spike.py report`.

## Results

*To be filled in after the spike runs: pass rates, curves, transcript notes, token use, and the recommendation.*
