# How agent-bisect is used

> **Status:** This describes the planned v1, which is only partly built. `list` works. `run` checks task files but can't call a model until the Anthropic adapter (Step 13) exists. The other commands, their flags and output formats are proposals. The sample output below is illustrative, not from a real run.

## Who it's for

Someone building an agent that does tasks with a pass/fail check: most often a coding agent graded by tests. They run an eval suite, some runs fail, and the failed runs are 50+ steps long, too long to read through and pin down the cause.

### Prerequisites

- The agent runs through agent-bisect's harness, or later through an adapter that can resume a run from a saved step.
- Each task has an automatic pass/fail check, called the **oracle**: a test suite, type checker, schema validator, or similar.
- The task's environment can be reproduced in a sandbox. A workspace snapshot must be enough to replay a step.

## Workflow

### 1. Record runs

Run tasks through the instrumented harness. This is a normal eval run; recording just adds snapshots.

```bash
agent-bisect run --task tasks/fix_auth_race.json --oracle-cmd "pytest tests/test_auth.py"
# or across a suite
agent-bisect run --suite tasks/ --oracle-cmd "pytest"
```

Every step's conversation and workspace state are saved. Most runs pass, and the failures are kept for analysis.

### 2. Triage failures (cheap)

```bash
agent-bisect list --status FAIL
agent-bisect triage --run-id run_01J9 --reruns 8
```

Triage reruns the task from step 0 several times and reports the pass rate. It's cheap enough to run on every failure. It sorts out failures that happen every time from failures that were just bad luck, so you can decide which ones are worth localizing.

### 3. Localize a failure (expensive, unattended)

```bash
agent-bisect localize --run-id run_01J9 --rollouts 8 --max-replay-tokens 20M
```

The method is chosen from the pass rate measured when rerunning from step 0:

| Rerun pass rate | Method | What the result means |
|---|---|---|
| ~100% | Stop: the failure doesn't reproduce | Most likely a transient environment problem; nothing to bisect |
| Between 0% and 100% | Bisect with the same model, resampling | The step where *this run* became unrecoverable for *this agent* |
| 0% | Bisect with a stronger model | The last step from which a stronger model could still recover the run. This mixes the fault's location with the model's ability, so the result is reported with that caveat. |

Illustrative output:

```
Reproducibility: 3/8 reruns from step 0 pass (38%) → same-model bisection
Replay fidelity: 3/8 replays from step 1 pass (vs 3/8 fresh) → OK

Pass rate when resampling from step k:
  step  1   ████████░░  38%
  step 21   ███████░░░  35%
  step 32   ████████░░  40%
  step 37   ██████░░░░  31%
  step 38   ░░░░░░░░░░   0%   ← point of no return
  step 42   ░░░░░░░░░░   0%

Root step: 38 (sharp cliff: a single decision)
Original action at 38:  edit src/auth/session.py: wrap refresh() in try/except, return None
Passing rollouts at 38: 8/8 edit src/auth/lock.py: hold the lock across read+write
Context ablation at 38: pruned context → 6/8 pass (context-sensitive)
Replays: 26 rollouts, 14.2M tokens (11.8M cache reads)
```

### 4. Inspect the critical step

```bash
agent-bisect show --run-id run_01J9 --step 38
```

This shows what the agent saw at that step: the messages, the recent tool outputs, and the workspace diff. It also shows the original action next to the ones that passed.

### 5. Fix the agent

Typical fixes are a prompt change, a different tool output format, a different way of trimming context, or routing that kind of step to another model. The localization result suggests which one (see below).

### 6. Check the fix where the run failed

```bash
agent-bisect export-golden --run-id run_01J9 --out evals/golden.jsonl
agent-bisect check --fixtures evals/golden.jsonl --agent-version v2
```

`check` restores the saved state from just before the failing step and runs the new agent version from there K times. If the pass rate rises (for example from 0/4 to 4/4), the fix addresses this failure, and the result comes from replays, not guesswork. This is much cheaper than rerunning the whole task, and the fixture stays as a regression test.

## What you learn

1. **Whether the failure is real or just bad luck.** The rerun pass rate tells you whether there's anything to fix. At 90% the failure is probably noise. At 0% it's systematic.
2. **The step where the run became unrecoverable.** This is the *point of no return*. The shape of the pass-rate curve adds more:
   - A sharp cliff means one bad decision.
   - A gradual decline means problems that piled up over several steps.
   - Dips that recover mark earlier mistakes the agent could still recover from.
   - A flat curve (0% from every probed step) means no single step can be named. The tool says so rather than guessing.

   If replays from step 1 pass much less often than fresh reruns, the tool warns that its replays are biased and the curve can't be trusted.
3. **What the agent should have done instead.** The rollouts that pass from the same state at the same step show the alternatives. The explanation is an observed difference (for example, "it patched the symptom instead of the lock"), not an LLM's guess.
4. **Whether the context caused it.** If trimming the context at the critical step fixes the run, the problem is context management, not reasoning, and the fix is different.
5. **For failures that happen every time: whether a stronger model would succeed, and from where.**
   - If it rescues the run only from step 1, the task needs better planning up front.
   - If it rescues the run from late steps, routing hard steps to a stronger model could work.
6. **Whether a fix worked,** tested at the exact moment of failure.
7. **Patterns across many runs,** once enough failures are localized:
   - where in a run failures tend to happen,
   - which tools are involved at the critical step,
   - how often trimming the context rescues the run.

## What it can't tell you

- **The internal "why."** It shows that the agent behaved differently, not why the model chose that action. Interpreting the critical step's context is still the developer's job. The tool narrows the reading to one step instead of the whole run.
- **The first mistake, necessarily.** It finds the point of no return. A bug written at step 5 that only became fatal when the agent deleted the test that would have caught it at step 38 is reported at 38. Step 5 appears as a dip in the curve. Usually this is the useful answer, but it isn't always the original mistake.
- **Anything about tasks without an automatic pass/fail check.** Open-ended writing or research tasks would need an LLM judge, and a noisy judge makes the pass rates noisy.
- **Anything about failures that depend on the environment.** Network calls, the clock and external services can't be restored from a snapshot, so these failures come back as "can't reproduce."

## Cost and when it's worth it

These are rough estimates, still to be validated. Localizing one failure takes roughly 10–30M tokens, mostly cache reads, depending on run length and rollout count. That suits failures that matter:
- recurring failures,
- failures blocking a release,
- failures worth keeping as regression tests.

It doesn't suit every failure in a nightly suite. Triage (step 2) is the cheap pass that runs on everything.

For runs under about 15 steps, reading the log is usually cheaper. The tool earns its cost on long runs, where reading the log doesn't work.
