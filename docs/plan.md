# Build plan

The spec in [spec.md](spec.md) is broken into small steps here. Each step should be one focused change with its own tests, and should leave the repo green (tests, lint, types). Each step names the spec section it covers.

Assumed stack, still to be confirmed: Python 3.14 via `mise`, `uv`, `pytest`, `ruff`, `pyright`, SQLite through the stdlib `sqlite3`, and `opentelemetry-sdk`.

## Decisions needed before (or during) the build

These are gaps or contradictions in the spec. Each has a proposed default.

1. **External `--agent-cmd` vs. a built-in harness.** Replaying from step *k* (Layer 3) requires control of the model loop: rehydrating messages, swapping the model, injecting actions. An arbitrary external agent command can't be resumed mid-trajectory unless it speaks a protocol we define.
   *Default:* v1 supports only the built-in harness. `--agent-cmd` is deferred until a replay protocol is designed.
2. **Shadow index vs. a separate object store.** `GIT_INDEX_FILE` alone still writes blobs into the user's `.git/objects`, and fails if the workspace isn't a git repo.
   *Default:* use a dedicated `GIT_DIR` at `.agent-bisect/git`, with `GIT_WORK_TREE` pointed at the workspace. The user's repo is never touched.
3. **Timestamps in the M1 acceptance test.** Git trees don't store mtimes, so "timestamps match step 4" can't be met by `write-tree`.
   *Default:* verify file contents, the set of paths, and the executable bit. Drop the mtime check, or record mtimes in a sidecar blob if they turn out to matter.
4. **`post_state_sha NOT NULL` on non-mutating steps.**
   *Default:* carry the previous step's SHA forward.
5. **Workspace + DB state hash.** The spec has one `post_state_sha` column covering both.
   *Default:* while there is no DB, it is the git tree SHA. Once a DB exists, it becomes `sha256(tree_sha || db_sha)`, with a `state_components` blob in the CAS that maps it back to both parts.
6. **Operators and tags don't map one-to-one.** There are 5 operators and 5 tags, but `RETRIEVAL_MISS` and `ENV_TRANSIENT` have no operator, and `do_policy` has no tag.
   *Default:* write an explicit classification table (step 20 below) and add a `MODEL_CEILING` tag for `do_policy`-only rescues.
7. **Determinism.** Real LLMs aren't deterministic, even at temperature 0.
   *Default:* every test runs against a scripted fake model. Pass rates on real models come from rollouts (`--rollouts-per-step`).
8. **Bisection assumes monotonicity.** Once the state is corrupted, every later replay fails. That can break, for example when a later step accidentally repairs the state.
   *Default:* after bisection converges, check *k\** and *k\**−1 directly. If the outcome isn't a clean flip between them, fall back to Phase B.
9. **LLM provider for the real adapter.**
   *Default:* Anthropic (Claude) first, behind a provider-neutral `ModelClient` interface.

## Steps

### Milestone 0: Skeleton
0. **Project scaffold.** Set up `uv init` with the package `agent_bisect`, `mise.toml`, pytest, ruff, pyright, and a `agent-bisect --help` CLI stub (Typer or argparse). Add a CI-style `make check` (or `just`) target.

### Milestone 1: Storage, CAS and checkpointing (spec §2 Layer 1, §3)
1. **SQLite schema and migrations.** Add the §3 DDL, a `schema_version` table, and a `connect()` that sets WAL and foreign keys. *Test:* the tables exist, foreign keys are enforced, and the cascade delete works.
2. **CAS blob store.** Add `put(bytes) -> sha`, `get(sha)`, and `put_json` with canonical JSON (sorted keys, no whitespace). Writes are atomic (temp file + rename) and deduplicated. *Test:* round-trip, dedupe, and the on-disk layout `blobs/ab/abcd…`.
3. **Tree snapshotter.** Add `snapshot(workspace) -> tree_sha` on the dedicated GIT_DIR (decision 2). It excludes `.agent-bisect/` and handles an empty workspace. *Test:* identical contents give the same SHA, and any change gives a different one.
4. **Tree mounter.** Add `mount(tree_sha, dest)` to materialise a tree into a fresh sandbox dir. *Acceptance (M1):* make 10 mutations, rewind to step 4, and check that contents, paths and the exec bit match exactly (decision 3).
5. **DB state capture (optional, deferrable).** Use the SQLite backup API to write a snapshot to the CAS, and add a combined state hash (decision 5).

### Milestone 2: Instrumented agent loop (spec §2 Layer 1, §4 `run`)
6. **Repository layer.** Add `Run` and `Step` dataclasses with insert and query helpers. Keep the SQL in one module.
7. **Model client interface and scripted fake model.** The `ModelClient` protocol covers messages and tools in, and an assistant message with usage out. `ScriptedModel` replays canned responses, keyed by call index or by a prompt hash.
8. **Tools.** Add `read_file`, `write_file`, `apply_patch`, `bash` and `search`, jailed to a sandbox root. Each returns a structured observation and declares whether it mutates.
9. **Agent loop.** Run chat, then tool calls, then execution, then a snapshot on mutation, then persist the step. Add a step cap and a token budget. Every step stores `prompt_messages_hash` and `post_state_sha`.
10. **OTel emission.** Emit `invoke_agent`, `chat`, `execute_tool` and `retrieval` spans with the GenAI attributes. Store the trace and span IDs in the rows. Export to an in-memory exporter in tests and to OTLP/file optionally.
11. **Verification oracle.** Run the oracle command and capture the exit code and stderr. Parse `failing_artifacts`, starting with pytest JUnit XML. Write the results to `runs`.
12. **`agent-bisect run` CLI.** Define the task JSON format and wire up the loop and the oracle. *Acceptance (M2):* a sample task run with `ScriptedModel` where every step has a valid prompt hash and state SHA.
13. **Real model adapter.** Add an Anthropic adapter (decision 9), smoke-tested manually and kept out of the default test run.

### Milestone 3: Provenance DAG and slicing (spec §2 Layer 2)
14. **Resource extractors.** Extract FILE resources from the file tools, and from `bash` on a best-effort basis by parsing common commands. Unknown commands are treated conservatively as "reads/writes everything". Also extract TOOL_CALL_ID and RETRIEVAL_DOC.
15. **Edge builder.** Add READ_AFTER_WRITE, OVERWRITE and INVALIDATE edges, and populate `provenance_edges`.
16. **Seeding from oracle artifacts.** Map failing test files to their imported modules (via Python `ast` import resolution first).
17. **Backward slicer.** Add a reverse BFS from the seeded resources that returns the candidate steps. *Acceptance (M3):* on a 40-step fixture with 25 unrelated reads, at least 60% of steps are pruned and every true ancestor is kept.

### Milestone 4: Replay and localisation (spec §2 Layers 3–4)
18. **Replay branch.** Mount s₍ₖ₋₁₎, rehydrate the messages from the CAS, and resume the loop as a child run linked to a `replay_experiments` row.
19. **Operators, one per commit, deterministic ones first.** The order is `do_action`, `do_observation`, `do_policy`, `do_resample` (K rollouts), then `do_context` (needs a map from messages to steps).
20. **Root-cause classifier.** Write a table from (operators that rescued) to a tag (decision 6).
21. **Binary search scheduler (Phase A),** with the monotonicity check (decision 8).
22. **Shapley fallback (Phase B).** Use stratified permutation sampling under `--max-replay-tokens`.
23. **`agent-bisect localize` CLI and its JSON output** (spec §4). *Acceptance (M4):* inject a stale-context distractor at step 12 of 30, and check that it is found as step 12 with `CONTEXT_ROT` and ΔP = 1.0.

### Milestone 5: Evaluation and export (spec §2 Layer 5, §5)
24. **`export-golden`** writes JSONL fixtures for runs with ΔP ≥ 0.80.
25. **Fault-injection generator,** with a known k_true across every tag.
26. **Metrics suite:** the 7 metrics from §5, with a report.
27. **Organic failure set.** Collect 20 real failing trajectories. This needs real model runs and spends tokens.
