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
- **No model fallbacks:** server-side refusal fallbacks are deliberately left off, because a fallback to another model would mix two models' behaviour in the measurements. A refusal ends the run and is recorded as such.

## Tasks

The spike needs 4 tasks. Each is a small Python repo with a test-verified fix, hard enough that the agent sometimes fails.

**Chosen: tasks written for the spike** (option B; the user chose it over supplying real tasks). They're in `spike/tasks/`: `invoices`, `ratelimit`, `confload` and `jobgraph`. Each is a small multi-file Python library with a README specification and several bugs. Each task has:

- **`repo/`**: the starting state the agent sees. Its `tests/` cover only one or two of the bugs.
- **`hidden/`**: tests for the rest of the specification. The agent never sees them. The oracle runs pristine copies of the visible tests plus the hidden tests on a copy of the final workspace.
- **`solution/`**: a reference fix. `spike.py verify-tasks` checks that the oracle fails at the start and passes with the solution.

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

## Results

*To be filled in after the spike runs: pass rates, curves, transcript notes, token use, and the recommendation.*
