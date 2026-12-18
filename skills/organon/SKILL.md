---
name: organon
description: >-
  Submit, track, and verify multi-step AI agent work using a persistent directed cyclic
  work graph with bounded verification loops, typed state reducers, MCP tools, and a live
  web visualizer. Automatically installs organon on the spot if missing.
---

# Organon Work-Graph Skill

Use **Organon** (`github.com/exokomodo/organon`) to externalize multi-step AI agent workflows into a persistent, ACID-backed Directed Cyclic Graph (DCG) stored in SQLite WAL, with bounded verification loops (`on_fail` back-edges + `max_traversals`), deterministic typed state reducers, multi-agent lease fencing, human-in-the-loop (HITL) approval gates, MCP tools/resources, 1:1 JSON CLI parity, and a live embedded web visualizer.

## 1. On-the-Spot Bootstrap & Health Check

Before starting any multi-step workflow, ensure the `organon` binary and local visualizer hub are available by running the zero-dependency Python 3.11+ bootstrapper shipped alongside this skill:

```bash
python3 <skill_dir>/scripts/bootstrap.py ensure --print-json
# Pass --allow-local-validators to opt into local code-check validator execution:
python3 <skill_dir>/scripts/bootstrap.py ensure --allow-local-validators --print-json
```

To inspect your environment without installing binaries or launching a hub daemon:

```bash
python3 <skill_dir>/scripts/bootstrap.py doctor --json
```

`bootstrap.py ensure --print-json` follows a deterministic resolution chain:
1. Detects an existing `organon` on `PATH`, `$GOPATH/bin`, `~/go/bin`, or `~/.local/bin/organon` and checks SemVer via `organon version --json`.
2. **Tier 1 (`go install`):** Installs `github.com/exokomodo/organon/cmd/organon@latest` (or `--tag <tag>`) when Go `>= 1.24` is available (using `GOTOOLCHAIN=go1.25.0+auto`), linking/copying into `~/.local/bin/organon` if `$(go env GOPATH)/bin` is not in `PATH`.
3. **Tier 2 (GitHub Release binary):** Downloads the matching platform archive + `checksums.txt`, strictly verifies its SHA-256 digest before extraction, and installs to `~/.local/bin/organon`.
4. **Tier 3 (Local workspace checkout):** Builds from `$EXOKOMODO_WORKSPACE/repos/organon` or sibling `organon` checkouts when Go is available.
5. Launches or attaches to the local hub via `<binary_path> hub ensure --json` (unless `--no-hub` is passed) and returns `binary_path`, `version`, `install_method`, `db_path`, `visualizer_url`, `mcp_config`, and `cli_fallback_example`.

## 2. MCP vs. Mid-Session CLI Parity Fallback

- **When `organon` MCP tools are already loaded in your session:** Call the native MCP tools directly (`graph_submit`, `graph_expand`, `graph_patch`, `graph_status`, `graph_next_work`, `node_claim`, `node_heartbeat`, `node_progress`, `node_complete`, `node_fail`, `gate_request`, `gate_resolve`, `graph_checkpoint`, `graph_rollback`, `graph_events`).
- **When `organon` was just installed mid-session (MCP tools not yet registered in the current host session):** Do **not** stall or ask the user to restart before continuing work. Immediately invoke the 1:1 parity CLI using the `binary_path` from `bootstrap.py`:

```bash
<binary_path> cli <tool_name> --json '{...}'
```

The CLI executes the exact same engine handlers, returns identical JSON envelopes, shares the exact same XDG-scoped SQLite WAL database (`db_path`), and pushes live SSE updates to the exact same web visualizer (`visualizer_url`).

At the same time, share the printed `mcp_config` snippet with the user so they can register `organon` permanently in Claude Code, Antigravity, Codex, or Cursor:

```json
{
  "command": "<binary_path>",
  "args": ["mcp", "--db", "<db_path>", "--ui"]
}
```

## 3. Five Non-Negotiable Playbook Rules

Every agent using Organon MUST follow these five rules without exception:

1. **Always Externalize Multi-Step Work (`graph_submit`):**
   Before editing code on a complex or multi-step task, submit an explicit work graph via `graph_submit` that separates `task` nodes from `verification` nodes and models retry loops with explicit `on_fail` cyclic back-edges carrying finite `max_traversals` (default `3`) and node `max_retries`.
2. **Print `visualizer_url` Immediately:**
   Right after `graph_submit` (or `hub ensure`), print the returned `visualizer_url` prominently to the user so they have live real-time visibility into graph execution, cycle budgets, logs, and gates.
3. **Execute the Strict Work Loop (`graph_next_work` -> `node_claim` -> `node_progress` -> `node_complete` / `node_fail`):**
   - Query runnable work with `graph_next_work`.
   - Claim a node atomically with `node_claim` to acquire a fenced `lease_id`.
   - Report milestones and refresh leases on long-running steps with `node_progress` (or `node_heartbeat`).
   - Call `node_complete` with output artifacts, `state_updates`, and `criteria_results` **only when checks genuinely pass**.
   - **Never claim `passed` when checks fail!** Call `node_fail` with structured `error_summary`, `failure_class`, `diagnostics`, and `failing_criteria` so Organon routes the failure across the bounded `on_fail` cycle with preserved attempt history.
4. **Expand Dynamically After Discovery (`graph_expand` + `state_schema`):**
   Start unknown-scope tasks with a discovery `subgraph` or `task` node. Once discovery reveals the real modules, files, or issues, call `graph_expand` (with `expected_revision`) to materialize concrete per-module/per-issue subgraphs and declare typed `state_schema` reducers (`append`, `set_union`, `merge_map`, `counter_add`, `last_write_versioned`, `replace`, `max`, `min`) before parallel workers claim branches.
   *(Exception: when a run has `locked_topology: true`, follow the pre-submitted topology strictly—do not call `graph_expand` or `graph_patch`, which reject with `ERR_TOPOLOGY_LOCKED`.)*
5. **Never Self-Approve Human Gates (`gate_resolve`):**
   When a `gate` node activates or a run enters `waiting_gate`, stop advancing downstream work, present the `visualizer_url` and gate prompt/artifacts to the user, and wait. **Never call `gate_resolve` without explicit human approval.**

## 4. Clean-Room `isolation_policy` (Optional Compartments)

For workflows requiring strict clean-room separation (such as `exokomodo/lysis` Room A / Firewall / Room B pipelines), declare `isolation_policy` on `graph_submit` and annotate nodes with:

- `compartment`: Logical security boundary (e.g., `"room_a"`, `"firewall"`, `"room_b"`).
- `reads_state` / `writes_state`: Explicit top-level state key projections; `graph_next_work` and `node_claim` hydrate only `reads_state`, and mutations outside `writes_state` fail with `ERR_ISOLATION_VIOLATION`.
- `session_id`: Pass the worker's distinct `session_id` on `graph_next_work` and `node_claim`. When `isolation_policy.disjoint_session_compartments` lists `[["room_a", "room_b"]]`, any session that touched `room_a` is hard-rejected from claiming `room_b` nodes (`ERR_CLEAN_ROOM_TAINT_VIOLATION`).
- `required_cut_sets`: Declare `[{"from": "room_a", "to": "room_b", "via": "firewall"}]` so `graph_submit`, `graph_patch`, and `graph_expand` statically reject any edge bypassing the barrier compartment.

Ordinary graphs omit `isolation_policy` with zero overhead.

## 5. Post-Compaction Re-Hydration (`organon://` Resources)

Because graph state lives in SQLite WAL rather than volatile conversation memory, recover immediately after context compaction, crashes, or worker handoffs by reading Organon's MCP resources (or querying `graph_status` / `graph_events` via CLI):

| Resource URI | Purpose |
| --- | --- |
| `organon://runs` | List active and historical runs in the current SQLite database. |
| `organon://runs/{run_id}/summary` | Concise status digest of counts, active cycles, open gates, and ready nodes for fast re-hydration. |
| `organon://runs/{run_id}/nodes/{node_id}` | Full node definition, attempt history, progress logs, failure context, and artifacts. |
| `organon://runs/{run_id}/state` | Current materialized shared state alongside the `state_schema` reducer table. |
| `organon://runs/{run_id}/events?after_seq={n}` | Tail of the append-only audit log for incremental catch-up. |

Use `graph_checkpoint` before risky refactors and `graph_rollback` (`in_place` or `fork`) if you need to rewind cleanly without losing event history.

## 6. Upfront Locked Graphs & Code-Check Validators

Humans or outer orchestrators can pre-author a deterministic workflow JSON file, lock its topology, and gate node completion on machine-enforced local checks before handing `run_id` to an AI worker. See the ready-to-submit example at [`examples/locked-validated-workflow.json`](./examples/locked-validated-workflow.json).

1. **Submit a Locked Graph Upfront (`--file` / `-f`):**
   Set `"locked_topology": true` in your `GraphSubmitRequest` JSON so `graph_expand` and `graph_patch` return `ERR_TOPOLOGY_LOCKED` (`403`), preventing agents from deleting checks, loosening cycle budgets, or altering gates:

   ```bash
   organon hub ensure --allow-local-validators --json
   organon cli graph_submit --file <skill_dir>/examples/locked-validated-workflow.json
   ```

2. **Gate Nodes with Machine-Enforced `validators`:**
   Any `task` or `verification` node may declare `"validators": [...]` using four built-in check kinds (plus `work_dir` and `timeout_seconds`, max `300`s, 64 KB stdout/stderr capture):
   - `"command"` (`command`, `args[]` without a shell)
   - `"shell"` (`sh -c <command>` / `cmd /C` on Windows)
   - `"file_exists"` (`path` is a regular file)
   - `"file_contains"` (`path` contains substring `contains`)

3. **Enable Enforcement with `--allow-local-validators`:**
   Pass `--allow-local-validators` to `bootstrap.py ensure --allow-local-validators --print-json`, `organon mcp --ui --allow-local-validators`, `organon hub ensure --allow-local-validators`, `organon serve --allow-local-validators`, or `organon cli node_complete --allow-local-validators`.
   When enabled, `node_complete` runs every declared validator outside the SQLite write lock before marking the node `passed`. If any check fails, `node_complete` rejects `passed` and routes automatically through `node_fail` (`failure_class: "validator_failed"` with full `validator_results` stdout/stderr/exit codes), firing any bounded `on_fail` back-edge or escalating to a human `gate`.

4. **Prompt for Attached Locked Execution:**

   > Attach to Organon run `<run_id>` (DB: `<db_path>`, locked topology enabled). Loop `graph_next_work` -> `node_claim` -> `node_progress` -> `node_complete`/`node_fail` strictly along the pre-submitted graph until the run completes or stops at an open human `gate`.

## 7. Test Workflow Prompt & Sample Cyclic Graph

To smoke-test Organon end-to-end in its live web visualizer, a companion fixture is shipped at [`examples/demo-workflow.json`](./examples/demo-workflow.json). Send this **Test Graph Prompt** to any agent with the `organon` skill enabled:

> Load the `organon` skill, run `bootstrap.py ensure --print-json`, and submit [`examples/demo-workflow.json`](./examples/demo-workflow.json) (`graph_submit`) in a temporary `--db` (or the current workspace DB), printing `visualizer_url` right away. Walk the full graph lifecycle using Organon (`cli` or MCP):
> 1. Complete `discover` and `fanout_work`, then call `graph_expand` on `sg_parser` using the `expand` payload from `demo-workflow.json`.
> 2. Complete `docs_audit` and `sg_parser.impl` (Attempt 1), then intentionally call `node_fail` on `sg_parser.verify` with structured diagnostics so the bounded `on_fail` back-edge triggers (`1/3`) and re-opens `sg_parser.impl`.
> 3. Re-claim `sg_parser.impl` (Attempt 2), report progress via `node_progress`, complete `sg_parser.impl` and `sg_parser.verify` (`on_pass`), create a `pre-release-gate` checkpoint, and stop at `gate_release` (`waiting_gate`) with the live `visualizer_url` so a human can inspect the cycle loop and click **Approve** before `publish` finishes.

---

*Documentation license: `CC0-1.0`. Helper scripts under `scripts/` are licensed under `MIT-0` (`Copyright 2026 ExoKomodo`).*
