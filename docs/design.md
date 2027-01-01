# Design notes: v1 scope

This note records how v1 differs from the original [spec](spec.md), why, and what's been postponed. [workflow.md](workflow.md) describes how the tool is used. [plan.md](plan.md) is the build order.

## The question v1 answers

> In this failed run, at which step did the run become unrecoverable, and what did the agent do there that the successful alternatives didn't?

v1 answers it by experiment:
1. Save the workspace and the conversation at every step.
2. Replay from step *k* several times.
3. Check each replay with the task's oracle.
4. Binary-search over *k* for the point where the pass rate drops to zero.
5. Report the pass rate at each probed step (the **curve**) as the main output. The critical step is named only when the curve drops cleanly; when it's flat or declines gradually, the tool says so instead of naming a step.

The [spike](spike.md) showed why the curve comes first: one real failure had a clean drop at the step that wrote the bad file, and another was at 0% from every probed step, so there was no single step to name.

## Kept from the spec

- Workspace snapshots at each step as git trees, plus a content-addressed blob store for conversations and payloads.
- Replaying from step *k* by restoring the saved workspace and conversation, then changing one thing (an **intervention**).
- Binary search over steps.
- A deterministic oracle that returns pass/fail plus the failing artifacts.
- Exporting a golden fixture so the failure becomes a regression test.
- The SQLite schema, with the changes listed under step 1 of the plan.

## Changes from the spec, and why

1. **The bisection method depends on how reproducible the failure is.** The tool first reruns the task from step 0 K times:
   - ~100% pass: the failure doesn't reproduce. Stop.
   - Between 0% and 100%: bisect by resampling with the **same** model.
   - 0%: bisect with a **stronger** model, and report that the answer means "the last step a stronger model could recover from".

   *Why:* the spec always bisects with a stronger model. A stronger model can repair earlier damage, so the search mixes up where the fault is with how capable the model is. Holding the model constant finds where *this* agent's run went wrong. The stronger model is needed only when the same model never succeeds.
2. **The explanation is a diff, not a category tag.** At the critical step, the tool shows the original action next to the actions of the rollouts that passed. *Why:* the difference is observed directly, costs nothing extra, and is concrete. The spec's operators and tags don't map one-to-one (two tags have no operator; `do_policy` has no tag), and with a few rollouts, classifying by which operator rescued the run is weak evidence.
3. **The context ablation runs only at the critical step.** `do_context` is the one spec operator kept beyond resample and policy. It runs only at the critical step, to separate "the context threw it off" from "the agent reasoned badly". *Why:* it's the most useful diagnostic, and at one step it costs only a few rollouts.
4. **No pruning of steps by file dependencies.** *Why:* every step of an LLM agent sees the whole conversation, so a step with no file overlap can still have caused the failure through the context. Pruning by file reads and writes can discard the real cause. It also saves only about 2–3 probes, because binary search is already logarithmic.
5. **Realistic replay budgets.** One rollout of a long coding run can use over a million tokens. Defaults are sized accordingly. Prompt caching, parallel rollouts and capped replay length are part of v1.
6. **A built-in harness only.** *Why:* replay needs control of the model loop (restoring the conversation, swapping the model). An arbitrary `--agent-cmd` can't be resumed partway through. The replay core is built behind an interface so adapters for other frameworks can be added later.
7. **A cheap `triage` command.** It reruns from step 0 to report the pass rate and nothing else. It can run on every failure. Full localization runs only on the failures someone picks.
8. **A replay-fidelity check.** Before trusting a curve, the tool replays from the first step (before the agent has acted) K times and compares that pass rate with triage's fresh reruns. If they differ, it warns that replays are biased and the curve can't be trusted. *Why:* in the spike, replays through the Pro-plan backend passed 1/16 from an early step against 7/16 for fresh runs. The cause wasn't settled (likely the extra resume message that backend needs), so the tool must detect such a bias rather than assume it away.
9. **A `check` command for fixes.** It replays a new agent version from a golden fixture. This closes the loop: localize, fix, then verify at the step that failed.

## Implementation decisions

| Topic | Decision |
|---|---|
| Snapshot storage | A dedicated `GIT_DIR` at `.agent-bisect/git` with `GIT_WORK_TREE` set to the workspace. A shadow `GIT_INDEX_FILE` alone would still write objects into the user's `.git`. A snapshot holds every file and symlink, including those `.gitignore` excludes (so secrets such as `.env` reach the store), with exact bytes and the executable bit, and records empty directories as entries for git's empty tree. Entries named `.git` or `.agent-bisect` are left out at any depth; a FIFO, socket, device or unreadable entry makes the snapshot fail. git is given an explicit list of paths, never `git add -A`, which drops or misses some. |
| File timestamps | Not restored, because git trees don't store them. Contents, paths and the executable bit are restored exactly. |
| `post_state_sha` on steps that don't change files | Copied from the previous step. |
| Determinism in tests | Tests run against a scripted or simulated model only. Real-model pass rates come from rollouts. |
| Noisy probes | K = 8 rollouts per step by default; the spike found smaller K too noisy. During the search, a step counts as recoverable if any of its rollouts passes, and its remaining rollouts are cancelled (so its rate is shown as a lower bound). After the search converges, re-probe the step before the critical one and the critical step with all K rollouts. If the drop isn't clean, report the curve and name no step. |
| Replay fidelity | Replay restores the exact recorded conversation and sends nothing extra (no "continue" message). The fidelity check compares replays from the first step with fresh reruns using Fisher's exact test, and warns at p < 0.05. |
| Which steps can be the critical step | Only steps where the model chose an action. Steps that only executed a tool can't be resampled on their own. |
| What `do_context` prunes | v1 rule: keep the system prompt, the task and the last N turns, and replace older tool outputs with a short stub. A smarter selection is postponed. |
| Model provider | Anthropic first, behind a provider-neutral `ModelClient`. |
| Language and tooling | Python 3.14 (mise), uv, pytest, Hypothesis, ruff, pyright (strict). Confirmed. |
| Running model-chosen commands | `bash` runs under macOS `sandbox-exec` with a deny-by-default profile. It can write only inside the sandbox directory, has no network unless the task allows it, and gets an environment with secrets removed (an allowlist of variables). Path checks alone only cover the file tools. Reads are an allowlist too: the workspace, a private temp directory, the system directories and the Python that runs agent-bisect (so `python` is that Python, and packages elsewhere aren't supported yet). Everything else, the rest of the home folder included, is unreadable, though file metadata stays readable because path lookup needs it. The environment is fixed and nothing is inherited: `PATH`, `HOME`, `TMPDIR`, `LANG`, `TERM` and `PYTHONDONTWRITEBYTECODE` (a `.pyc` holds a timestamp, which would change `post_state_sha` in a replay). `HOME` and `TMPDIR` are one directory, new for each command and deleted after it, because snapshots don't include it; if part of it can't be deleted, or deleting it takes more than 30 s (a process that survived the kill can keep adding to it), what's left stays behind with a warning, and the command's result is kept. Other processes' environments can't be read (the harness's holds the API key). Network, when allowed, means IP and name lookup, not Unix sockets. A command's process group is killed when the command ends, not only on a timeout. A process that starts its own session survives that kill: it keeps its sandbox limits, but could still change the workspace after its snapshot. Hard links and clones are refused. Named POSIX semaphores are allowed, for Python's `multiprocessing` locks, queues and pools; they're shared by the whole machine. Its managers need Unix sockets, so they don't work. pytest looks for its settings in every parent folder and can see, but not read, what's there, so a `pyproject.toml` above the workspace makes it fail with `PermissionError` before any test runs, unless the workspace has pytest settings of its own. So commands must not run in a folder under the user's project (`.agent-bisect/` included), or under any folder holding such a file; whatever chooses where sandboxes go (Steps 10 and 14) has to keep to this. The workspace's own path in output becomes `.`, and the temp directory's `$TMPDIR`. This is best effort: a path right after a compiler-style flag (`-I`), a colour code or a written-out escape such as `\n` is replaced, but one that ends a longer path, is glued to other text or is encoded stays as it is. A command can take away the owner's access in the workspace (`chmod -R 644 .`), and then it couldn't be snapshotted, or no later command could even start there. So when each command ends, the owner gets `rwx` back on every folder and read access on every file and link, without following links; a snapshot records none of this, only a file's executable bit. This gives up with a warning after 30 s, and what it couldn't restore can still make the next snapshot fail. If the sandbox can't start, the tool raises and never runs the command directly. macOS can't start a sandbox inside another one, so there the I9 tests are skipped and I9 is unverified. |
| File tools | `read_file`, `write_file`, `apply_patch` and `search` run in the harness process, so their path checks are all that confines them. A path must be relative, with no `..`. Symlinks are followed only while they stay inside the root, and an absolute target is refused even if it points inside, because a replay mounts the workspace elsewhere. Each component is then opened without following links. `.git` and `.agent-bisect` are refused at any depth, in any letter case, since snapshots leave them out. `apply_patch` takes exact `old`/`new` replacements in one existing file: each `old` must occur exactly once, and the file is replaced by one rename, so a failed patch changes nothing. `search` matches literal, case-sensitive text (a model-written regex could hang the harness) and skips symlinks and binary files. `read_file` shows at most 100,000 bytes, and `search` at most 200 matches of 500 characters each, both marking what they cut. |
| Restoring workspaces for rollouts | Each snapshot is materialized once into a cache directory, `.agent-bisect/trees/<sha>`. Each rollout then gets an APFS clone of it (`cp -cR`), which is near-instant and uses no extra disk until files change. On filesystems without clones, it falls back to a plain copy: `cp -c` does so itself, and if `cp -cR` fails anyway, the destination is emptied and `cp -R` is run. |
| Platform | macOS first, because the sandbox and clones are macOS features. |
| Disk use | A `gc` command removes old runs, unreferenced blobs, cached trees and unreachable git objects. `localize` reports the disk it used. |
| Token cost | `localize --estimate` predicts token use from the recorded run before spending anything. Rollouts at a step stop once one passes. Probe results are reused. The cache hit rate is reported. |
| Agent loop | One step is one model call and all the tool calls in its response (`operation_name` `chat`). A run is inserted as `INTERRUPTED`, and each step is saved in one transaction with its tokens, so no kill, SIGKILL included, can leave a wrong record. Only reaching a limit (or, later, the oracle) changes the status: a run the model finishes stays `INTERRUPTED` until it's judged. `action_payload` is the golden schema's `action`. `observation_payload` is `{"results": [{"tool_use_id", "content", "is_error", "data"}]}` in call order, or null without calls, and `tool_name` is set only when there was exactly one call. A call that can't be stored still gets an error result and the run goes on: with NaN or an infinity in its input the tool isn't run and the number is recorded as a string, and a lone surrogate in a tool name is recorded as its escape. Prompt blobs keep the key order of tool inputs, as a replay must send the exact conversation. Cache reads and writes count as input tokens, in the step, the totals and the budget. After a step is saved, the checks are, in order: no tool call (finished), budget reached (`BUDGET_EXCEEDED`), step cap reached (`TIMEOUT`). During a run on the main thread, SIGTERM raises `SystemExit(143)` if nobody else has set a handler, so that a running command is killed and the sandbox deleted. Sandboxes go in `$TMPDIR`; a temp folder under the workspace, `.agent-bisect/`'s project or a pytest settings file is an error, with no fallback. |
| Oracle | The oracle command runs in the command sandbox, in a throwaway copy of the workspace, with `oracle.timeout_s` (default 300 s). Network is off unless the caller turns it on. A timeout is `TIMEOUT`, and any other non-zero exit, a signal included, is `FAIL`, collection errors too, as their usual cause is code the agent broke. Exit 0 is `PASS` if the task names no `junit_xml`. If it names one, exit 0 is `PASS` only if the report shows no failure, at least one passing test and no nameless testcase, which `pytest.exit` in a test's body leaves behind; it's `FAIL` if the report lists failures, and otherwise `ERROR`: the command claimed success but the report doesn't back it up. Failing artifacts are `classname::name` from pytest's JUnit XML (the name alone for a module that couldn't be collected), each once and sorted; a timeout has none, since its report may be incomplete. A report already in the workspace is deleted before the command runs, so a stale or planted one is never read. The report is untrusted: a link, a FIFO, one over 20 MB or one with a `DOCTYPE` is unusable. Only stderr is kept (pytest prints its failures to stdout, so they show in the artifacts), with the bash tool's 30,000-byte cut and path replacement. Known limits: the code under test runs in the same process as the tests, so it can still forge a passing report or exit code on purpose; and `pytest.exit(returncode=0)` in a fixture's setup or teardown leaves a report that doesn't show that later tests never ran, so that run is a `PASS`. |
| `run` and `list` | Both use `.agent-bisect/` in the current directory (`traces.db`, `git/`, `blobs/`, `trees/`), made with mode `0700`; there's no flag for it. A task file is checked in full before anything runs, and one without an oracle (in the file or from `--oracle-cmd`) is refused, as recording costs tokens. `--oracle-cmd` is one string, split with `shlex.split` and not run through a shell; it replaces only `oracle.command`, and works for a task with no `oracle`. `--suite` takes the `*.json` files directly in the directory, by name: if any is invalid, all problems are reported and nothing runs, while a harness error in one run doesn't stop the rest. An oracle `PASS`, `FAIL` or `TIMEOUT` becomes the run status of the same name, so `TIMEOUT` is also the step cap (`oracle_stderr` is null only if the oracle didn't run). An oracle `ERROR` is no verdict: the run stays `INTERRUPTED`, with the oracle's output stored. Runs ended by a limit aren't judged. The task's `network` is for `bash` only. `run` exits 0 if every run ended with a verdict or a limit, whatever the verdict, and 2 after any error. The task document, with defaults filled in and `--oracle-cmd` applied (`workspace` as written), is stored as a blob whose SHA-256 is `task_spec_hash`; `list` reads the task id from it and shows `?` if it can't. The agent version is `agent-bisect-<package version>`, with 16,000 output tokens per model call. Until there's a model adapter (Step 13), the installed `run` checks the task files and then stops; tests pass `ScriptedModel` to `main()`. |

## What v1 gives up

- **One unified design** of five operators feeding a root-cause taxonomy. v1 is more pragmatic and less tidy.
- **The spec's seven target metrics.** v1 measures three:
  - top-1 accuracy,
  - average distance between the found step and the true one,
  - rollouts needed per localization.
- **Attribution for failures with several causes.** A gradual decline in the pass-rate curve shows that several steps contributed, but v1 doesn't split the blame among them.
- **Failures that depend on the environment** (network, clock, external services, packages installed outside the workspace). They come back as "can't reproduce".

## Postponed, in the order to add them back

Everything below uses the v1 replay core and its intervention interface, so none of it needs a redesign.

1. **Manual interventions:**
   - `do_observation`: replay with a hand-cleaned tool output, to test a tool-format fix.
   - `do_action`: replay with a hand-written action, to test a hypothesis.
2. **Ranking candidate steps with an LLM before bisecting.** An LLM reads only the steps around the drop and proposes likely culprits, and a few replays confirm. This is cheaper than a full bisection when its guesses are good.
3. **Root-cause tags.** An LLM labels each localization's diff, so results can be summed up across many failures.
4. **OTel span export**, for observability tools.
5. **Adapters for external agent frameworks.**
6. **Database snapshots**, for agents that modify a database.
7. **Shapley attribution for failures with several causes**, under a token budget.
8. **The full metrics suite and the 50-trajectory benchmark** from spec §5.
9. **Linux support,** using bubblewrap for the command sandbox and reflink copies where the filesystem supports them.
