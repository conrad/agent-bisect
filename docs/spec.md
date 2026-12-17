# Project Specification: Execution-Trace Fault Localizer (`agent-bisect`)

> **Document Purpose:** Implementation-ready engineering specification for an autonomous coding agent or systems engineer. Build a deterministic, causal fault-localization and counterfactual replay engine for multi-step LLM agent trajectories.

---

## 1. Problem Statement & Core Thesis

Multi-step LLM agents suffer from severe **long-horizon error compounding**: once an agent makes one erroneous decision or ingests corrupted context at step $k$, downstream steps become **11x to 14x more likely to fail**, creating cascading state drift. Meanwhile, asking a frontier LLM to diagnose a raw 100-step execution log yields ~14% step-level attribution accuracy due to **context rot** and mid-context distraction.

**Core Engineering Thesis:** Replace correlational LLM log-reading with **deterministic causal replay** (`git bisect` for agent trajectories):
1. Capture content-addressed workspace/database state checkpoints at every mutating tool boundary.
2. Construct a read/write provenance DAG to slice away steps outside the backward cone of influence of the failing assertion.
3. Run $O(\log N)$ binary-search counterfactual interventions from step $k-1$ against a deterministic verification oracle until the outcome flips from `FAIL` to `PASS`.

---

## 2. System Architecture

Build the system as **five decoupled layers** around a raw model/tool execution loop (avoid heavy orchestration wrappers so state serialization, token boundaries, and replay branching remain strictly under your control).

```text
+-------------------------------------------------------------------------+
| 5. Deterministic Verification Oracle & CI Golden Dataset Exporter       |
|    (pytest / tsc / JSON Schema / SQL invariants -> PASS | FAIL)         |
+------------------------------------+------------------------------------+
                                     ^
                                     | Outcome Flip Detection
+------------------------------------+------------------------------------+
| 4. Bisection & Budget-Bounded Shapley Scheduler                         |
|    (O(log N) binary search for single-cause; coalition sampling for 2+) |
+------------------------------------+------------------------------------+
                                     ^
                                     | Candidate Step Indices
+------------------------------------+------------------------------------+
| 3. Counterfactual Intervention Engine (Causal Replay Layer)             |
|    Operators: do_resample | do_context | do_observation | do_action | do_policy
+------------------------------------+------------------------------------+
                                     ^
                                     | Pruned Dependency Subgraph
+------------------------------------+------------------------------------+
| 2. Provenance & Dependency DAG Builder (Static Slicing Layer)           |
|    (Read/Write set extraction -> Backward Cone-of-Influence Pruning)    |
+------------------------------------+------------------------------------+
                                     ^
                                     | OpenTelemetry Spans + State SHAs
+------------------------------------+------------------------------------+
| 1. OTel-Compatible Trace & Snapshot Interceptor (Capture Layer)         |
|    (git write-tree SHAs + SQLite/Postgres savepoints + CAS Blob Store)  |
+-------------------------------------------------------------------------+
```

### Layer 1: OTel-Compatible Trace & Snapshot Interceptor
* **Standardized Span Hierarchy:** Emit spans adhering to OpenTelemetry GenAI Semantic Conventions:
  * `invoke_agent` (root span per run)
  * `chat` (model inference turn)
  * `execute_tool` (tool invocation and environment mutation)
  * `retrieval` (vector/keyword/document lookup)
* **Required Attributes:** `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons`, `gen_ai.tool.name`, `gen_ai.tool.call.id`.
* **Content-Addressed State Checkpoints:**
  * Before step $1$ and immediately after every mutating `execute_tool` span, capture an immutable state handle (`post_state_sha`).
  * **Filesystem:** Execute `git add -A && git write-tree` inside an isolated shadow git index (`GIT_INDEX_FILE`) so the user's working git history is untouched while every step gets an $O(1)$ mountable tree SHA.
  * **Database (if applicable):** Capture a content hash or SQLite backup/savepoint file keyed by SHA-256.
  * **CAS Blob Store:** Store serialized `prompt_messages`, `action_payload`, and `observation_payload` in a local SHA-256 content-addressed directory (`.agent-bisect/blobs/<sha256[:2]>/<sha256>`) to deduplicate shared prompt prefixes across replay branches.

### Layer 2: Provenance & Dependency DAG Builder
* **Resource Dependency Extraction:** Inspect each step's `action_payload` and `observation_payload` to extract normalized resource keys:
  * `FILE`: Normalized relative file paths read or written (e.g., via `read_file`, `write_file`, `apply_patch`, `bash` commands).
  * `DB_ROW`: Table/primary-key identifiers touched by SQL queries.
  * `TOOL_CALL_ID`: Explicit linkage between assistant `tool_call` and subsequent `tool_result`.
  * `RETRIEVAL_DOC`: Document/chunk IDs surfaced by retrieval tools.
* **Edge Construction:**
  * `READ_AFTER_WRITE`: Step $j$ reads resource $R$ last written by step $i$ ($i < j$).
  * `OVERWRITE`: Step $j$ overwrites resource $R$ previously written by step $i$.
  * `INVALIDATE`: Step $j$ deletes or drops resource $R$ created by step $i$.
* **Backward Cone-of-Influence Pruning:**
  * Identify the failing assertions from the verification oracle (e.g., failing test file `tests/test_auth.py` and its imported modules).
  * Perform a reverse BFS/DFS over `provenance_edges` starting from the resources implicated in the failure.
  * Discard all steps $k$ with no directed path to the failing state. *(Target: 60%–85% step reduction prior to replay).*

### Layer 3: Counterfactual Intervention Engine
To replay from step $k$:
1. Mount `steps[k - 1].post_state_sha` into a clean ephemeral sandbox directory (`git read-tree --reset -u <sha>`).
2. Rehydrate exact conversation context `s_{k-1}` from `steps[k].prompt_messages_hash`.
3. Apply one of **five causal intervention operators** at step $k$, then resume standard agent execution until termination or budget cap:

| Operator | Signature | Target Failure Mode | Mechanism |
| :--- | :--- | :--- | :--- |
| **`do_resample`** | `do_resample(run_id, k, K=5)` | Stochastic Policy Variance | Re-sample $a_k \sim \pi(\cdot \mid s_{k-1})$ at temperature $> 0$ across $K$ parallel rollouts without modifying context. |
| **`do_context`** | `do_context(run_id, k, pruned_msg_ids)` | **Context Rot** / Distractor Interference | Strip non-dependent historical messages/observations outside step $k$'s backward provenance slice before calling the model. |
| **`do_observation`** | `do_observation(run_id, k, clean_obs)` | **Tool Ergonomics** / Schema Ambiguity | Replace noisy, truncated, or unparsed tool output $o_k$ with clean, schema-validated structured output and resume from $k+1$. |
| **`do_action`** | `do_action(run_id, k, patched_action)` | **Reasoning Drift** / Bad Tool Call | Inject a corrected tool call or oracle decision $a'_k$ at step $k$, execute it in the sandbox, and resume downstream steps. |
| **`do_policy`** | `do_policy(run_id, k, frontier_model)` | Model Reasoning Ceiling | Keep $s_{k-1}$ intact, switch `gen_ai.request.model` to a stronger reference model from step $k$ onward. |

### Layer 4: Bisection & Budget-Bounded Shapley Scheduler
* **Phase A — Monotonic Binary Search ($O(\log N)$):**
  * Given pruned candidate steps $C = [c_1, c_2, \dots, c_m]$ ordered chronologically:
  * Test midpoint $c_{\text{mid}}$ using `do_policy` (or `do_context` + `do_policy`) to establish an upper-bound oracle fix.
  * If replaying from $c_{\text{mid}}$ **PASSES**, the root-cause corruption occurred at or after $c_{\text{mid}}$ ($\text{low} = \text{mid}$).
  * If replaying from $c_{\text{mid}}$ **FAILS**, irreversible state corruption already occurred before $c_{\text{mid}}$ ($\text{high} = \text{mid} - 1$).
  * Converge on transition boundary $k^*$, then run targeted ablation operators (`do_context`, `do_observation`, `do_resample`, `do_action`) at $k^*$ to classify the exact root-cause taxonomy tag.
* **Phase B — Multi-Cause Fallback (Budget-Bounded Shapley Attribution):**
  * If no single-step intervention rescues the trajectory ($\max_k \Delta P_{\text{pass}}(k) < 0.5$), the failure stems from interacting multi-step errors.
  * Allocate a strict replay token budget $B_{\text{max}}$ across stratified random permutations of candidate steps in $C$ to estimate each step's marginal causal contribution $\phi_k \in [-1.0, 1.0]$.

### Layer 5: Deterministic Verification Oracle & CI Exporter
* **Verification Oracle Contract:** Every task must define a deterministic shell/programmatic verifier returning:
  * `exit_code`: `0` (`PASS`) or non-zero (`FAIL`)
  * `failing_artifacts`: Structured list of failing test paths, line numbers, or schema paths (used to seed Layer 2 backward slicing).
* **CI Golden Dataset Export:** Once $k^*$ is localized with $\Delta P_{\text{pass}} \ge 0.80$, export a self-contained JSONL regression fixture containing `{task_spec, state_sha_before: s_{k*-1}, prompt_messages: s_{k*-1}, bad_action: a_{k*}, expected_root_cause_tag}` so future prompt/model updates are gated against the exact historical failure mode.

---

## 3. Relational Data Schema (SQLite / PostgreSQL)

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Top-level agent execution run (maps to OTel `invoke_agent` root span)
CREATE TABLE runs (
    run_id              TEXT PRIMARY KEY,
    trace_id            TEXT NOT NULL UNIQUE, -- OTel 128-bit trace ID
    agent_version       TEXT NOT NULL,
    task_spec_hash      TEXT NOT NULL,
    initial_tree_sha    TEXT NOT NULL,        -- git write-tree SHA at t=0
    final_status        TEXT NOT NULL CHECK (final_status IN ('PASS', 'FAIL', 'TIMEOUT', 'BUDGET_EXCEEDED')),
    oracle_exit_code    INTEGER,
    oracle_stderr       TEXT,
    failing_artifacts   TEXT,                 -- JSON array of file/resource keys from oracle
    total_input_tokens  INTEGER NOT NULL DEFAULT 0,
    total_output_tokens INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Individual decision + environment transition: (s_{k-1}, a_k, o_k) -> s_k
CREATE TABLE steps (
    step_id              TEXT PRIMARY KEY,
    run_id               TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    step_index           INTEGER NOT NULL,     -- 1-indexed sequential position k
    span_id              TEXT NOT NULL,        -- OTel 64-bit span ID
    operation_name       TEXT NOT NULL CHECK (operation_name IN ('chat', 'execute_tool', 'retrieval', 'plan')),
    model_name           TEXT,                 -- gen_ai.request.model
    tool_name            TEXT,                 -- gen_ai.tool.name
    prompt_messages_hash TEXT NOT NULL,        -- SHA-256 pointer into CAS blob store for exact s_{k-1}
    action_payload       TEXT NOT NULL,        -- JSON: assistant tool_call or reasoning output a_k
    observation_payload  TEXT,                 -- JSON: tool return or retrieval result o_k
    post_state_sha       TEXT NOT NULL,        -- Workspace + DB state hash after step k executes
    input_tokens         INTEGER NOT NULL DEFAULT 0,
    output_tokens        INTEGER NOT NULL DEFAULT 0,
    latency_ms           INTEGER NOT NULL,
    UNIQUE (run_id, step_index)
);

-- Causal read/write provenance edges for backward DAG slicing
CREATE TABLE provenance_edges (
    edge_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    producer_step_idx INTEGER NOT NULL,
    consumer_step_idx INTEGER NOT NULL,
    resource_type     TEXT NOT NULL CHECK (resource_type IN ('FILE', 'DB_ROW', 'TOOL_CALL_ID', 'RETRIEVAL_DOC')),
    resource_key      TEXT NOT NULL,        -- e.g., "src/auth/session.ts" or "call_98a7f"
    edge_type         TEXT NOT NULL CHECK (edge_type IN ('READ_AFTER_WRITE', 'OVERWRITE', 'INVALIDATE')),
    FOREIGN KEY (run_id, producer_step_idx) REFERENCES steps(run_id, step_index),
    FOREIGN KEY (run_id, consumer_step_idx) REFERENCES steps(run_id, step_index)
);

-- Counterfactual replay experiments executed by the fault localizer
CREATE TABLE replay_experiments (
    experiment_id     TEXT PRIMARY KEY,
    source_run_id     TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    intervened_step   INTEGER NOT NULL,     -- Target step index k
    operator          TEXT NOT NULL CHECK (operator IN ('do_resample', 'do_context', 'do_observation', 'do_action', 'do_policy')),
    intervention_diff TEXT NOT NULL,        -- JSON patch applied to s_{k-1}, a_k, o_k, or policy
    rollout_count     INTEGER NOT NULL DEFAULT 1,
    pass_count        INTEGER NOT NULL DEFAULT 0,
    replay_tokens     INTEGER NOT NULL DEFAULT 0,
    shapley_estimate  REAL,                 -- Marginal causal credit phi_k in [-1.0, 1.0]
    root_cause_tag    TEXT CHECK (root_cause_tag IN ('CONTEXT_ROT', 'TOOL_ERGONOMICS', 'RETRIEVAL_MISS', 'REASONING_DRIFT', 'ENV_TRANSIENT')),
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX idx_steps_run_idx ON steps(run_id, step_index);
CREATE INDEX idx_prov_consumer ON provenance_edges(run_id, consumer_step_idx);
CREATE INDEX idx_replay_run ON replay_experiments(source_run_id, intervened_step);
```

---

## 4. CLI & Programmatic Interface Specification

Implement a clean CLI (`agent-bisect`) and core library module so both humans and CI pipelines can invoke localization:

```bash
# 1. Run an instrumented agent task and capture OTel spans + git tree snapshots
agent-bisect run \
  --task ./tasks/fix_auth_race.json \
  --agent-cmd "python -m my_agent.cli" \
  --oracle-cmd "pytest tests/test_auth.py" \
  --db .agent-bisect/traces.db

# 2. Localize the root-cause step of a failed run using DAG slicing + binary search replay
agent-bisect localize \
  --run-id run_01J9X8K2M4 \
  --max-replay-tokens 150000 \
  --rollouts-per-step 3 \
  --db .agent-bisect/traces.db

# 3. Export the localized failure prefix as a deterministic CI regression test
agent-bisect export-golden \
  --run-id run_01J9X8K2M4 \
  --out ./evals/golden_failures.jsonl
```

### Expected JSON Output of `agent-bisect localize`
```json
{
  "source_run_id": "run_01J9X8K2M4",
  "total_steps": 84,
  "pruned_candidate_steps": 14,
  "replay_rollouts_executed": 12,
  "replay_tokens_spent": 48210,
  "localization": {
    "mode": "SINGLE_CAUSE_BISECTION",
    "root_cause_step": 19,
    "root_cause_tag": "CONTEXT_ROT",
    "winning_operator": "do_context",
    "baseline_pass_rate": 0.0,
    "counterfactual_pass_rate": 1.0,
    "delta_p_pass": 1.0,
    "summary": "Step 19 ignored the updated SessionConfig interface defined at Step 4 after 14k tokens of unrelated log output accumulated in context; pruning non-dependent turns restored 3/3 passing rollouts."
  }
}
```

---

## 5. Evaluation Benchmark & Target Metrics

Construct a benchmark dataset of **50+ multi-step failing trajectories** (30 synthetic fault-injected trajectories with known ground-truth $k_{\text{true}}$ across all 5 `root_cause_tag` categories + 20 organic multi-step agent failures) and evaluate against the following thresholds:

| Metric | Mathematical Definition | Target Threshold | Engineering Purpose |
| :--- | :--- | :--- | :--- |
| **Top-1 / Top-3 Attribution Accuracy** | $\frac{1}{M}\sum_{i=1}^{M} \mathbb{I}(k_{\text{true}}^{(i)} \in \hat{K}_{1\text{ or }3}^{(i)})$ | **> 75% Top-1** (vs. ~14% LLM-judge baseline) | Verifies the engine pinpoints the actual root cause rather than blaming downstream cascading symptoms. |
| **Counterfactual Rescue Rate ($\Delta P_{\text{pass}}$)** | $P(Y=1 \mid \text{do}(k^*)) - P(Y=1 \mid \tau_{\text{orig}})$ | **> 0.80** on single-cause runs | Proves causal sufficiency: intervening at $k^*$ genuinely repairs the downstream trajectory. |
| **Mean Step Localization Offset** | $\frac{1}{M}\sum_{i=1}^{M} \|k^{*(i)} - k_{\text{true}}^{(i)}\|$ | **< 1.5 steps** | Distinguishes harmless adjacent-turn ambiguity (`chat` vs. `execute_tool`) from localization drift. |
| **Bisection Replay Compression Ratio** | $\frac{\text{Total trajectory steps } N}{\text{Executed replay rollouts } C}$ | **> 4.0x** on 50+ step trajectories | Confirms DAG slicing + binary search avoids linear brute-force replay costs. |
| **Context Slicing Token Reduction** | $1 - \frac{\text{Tokens after DAG pruning}}{\text{Raw trace prompt tokens}}$ | **60%–85%** with zero drop in $\Delta P_{\text{pass}}$ | Validates that stripping non-dependent steps cures context rot without starving required state. |
| **Failure Taxonomy Macro-F1** | Macro-F1 across the 5 `root_cause_tag` classes | **> 0.85** | Ensures localized faults map cleanly to concrete engineering remedies (schema fix vs. pruning vs. model routing). |
| **Multi-Cause Calibration (Brier Score)** | $\frac{1}{M}\sum_{i=1}^{M} (p_{\text{single}}^{(i)} - y_{\text{single}}^{(i)})^2$ | **< 0.12** | Penalizes false single-step certainty when a run failed due to irreducible multi-step compounding. |

---

## 6. Recommended Phased Build Order (For Local Agent Execution)

1. **Milestone 1 — Storage, CAS Blob Store & Git Tree Checkpointer:**
   * Implement SQLite schema migrations, SHA-256 CAS blob reader/writer, and shadow `GIT_INDEX_FILE` tree snapshotting/mounting.
   * *Acceptance test:* Capture 10 file mutations, rewind to step 4, verify exact file contents and timestamps match step 4.
2. **Milestone 2 — Raw Instrumented Agent Loop & OTel Emitter:**
   * Build a minimal tool-calling agent harness (file read/write/patch, bash, search) emitting OpenTelemetry spans and writing `runs` + `steps` rows.
   * *Acceptance test:* Run a sample coding task and verify every step has a valid `prompt_messages_hash` and `post_state_sha`.
3. **Milestone 3 — Static Provenance DAG & Backward Slicer:**
   * Implement resource read/write extractors, populate `provenance_edges`, and write the reverse-BFS backward slicer from oracle `failing_artifacts`.
   * *Acceptance test:* On a 40-step run with 25 unrelated file reads, verify backward slicing prunes at least 60% of steps while retaining all true causal ancestors.
4. **Milestone 4 — Counterfactual Replay Operators & Binary Search Scheduler:**
   * Implement sandbox remounting from `s_{k-1}`, the 5 `do_*` intervention operators, and $O(\log N)$ binary search + Shapley fallback.
   * *Acceptance test:* Inject a deliberate stale-context distractor at step 12 of a 30-step task; verify `agent-bisect localize` identifies step 12 with `CONTEXT_ROT` and $\Delta P_{\text{pass}} = 1.0$.
5. **Milestone 5 — Evaluation Suite & CI Exporter:**
   * Build the synthetic fault-injection generator (creating runs with known $k_{\text{true}}$), run the 7-metric evaluation suite, and implement `export-golden`.