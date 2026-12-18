---
name: lysis
description: >-
  Orchestrate clean-room reverse-engineering, behavioral specification extraction,
  Organon work-graph execution, ExoKomodo target scaffolding, and differential
  re-implementation with automated contamination scanning and a Black-Box Oracle Proxy.
  Automatically installs lysis (and verifies organon) on the spot if missing.
---

# Lysis Clean-Room REA Skill

Use **Lysis** (`github.com/exokomodo/lysis`) to run end-to-end **Reverse Engineering, Analysis & Clean-Room Re-Implementation (REA)** workflows on top of **Organon** (`github.com/exokomodo/organon`). Lysis turns an existing binary, bytecode/JS/Wasm bundle, CLI/TUI, web app/API, desktop GUI, or file format/protocol into a clean-room behavioral specification, scaffolds a public-domain (`MIT-0` / `CC0-1.0`) ExoKomodo repository from `exokomodo/templates`, compiles atomic internal issues, and drives Room B worker agents through cyclic differential verification against a Black-Box Oracle Proxy.

## 1. On-the-Spot Bootstrap & Health Check

Before starting any REA workflow, ensure both **`lysis`** and **`organon`** are installed and inspect available RE adapters by running the zero-dependency Python 3.11+ bootstrapper shipped alongside this skill:

```bash
python3 <skill_dir>/scripts/bootstrap.py ensure --print-json
```

Useful flags:
- `--workspace <dir>`: Bind the emitted `lysis mcp` configuration snippet to a specific Lysis run workspace.
- `--db <path>`: Forward a custom SQLite database path to `organon`.
- `--no-hub`: Verify `organon` without launching or attaching to the local visualizer hub daemon.
- `--skip-organon`: Bootstrap only `lysis` when Organon is managed separately.
- `--min-version <ver>` / `--tag <tag>`: Enforce a minimum SemVer or pin a Go module/release tag.

To inspect installed binaries, Go toolchain readiness, Organon status, and external RE adapter availability (`ghidra`, `radare2`/`rizin`, `playwright`, `mitmproxy`, `wasm-tools`, `python3`) without installing or launching daemons:

```bash
python3 <skill_dir>/scripts/bootstrap.py doctor --json
```

`bootstrap.py ensure --print-json` executes a deterministic 3-tier resolution chain for `lysis`:
1. Detects an existing `lysis` on `PATH`, `$GOBIN`, `$GOPATH/bin`, `~/go/bin`, or `~/.local/bin/lysis` and checks SemVer via `lysis version --json` (`>= 0.1.0-dev`).
2. **Tier 1 (`go install`):** Installs `github.com/exokomodo/lysis/cmd/lysis@latest` (or `--tag <tag>`) when Go `>= 1.24` is available (`GOTOOLCHAIN=go1.25.0+auto`), linking/copying into `~/.local/bin/lysis` if `$(go env GOPATH)/bin` is not on `PATH`.
3. **Tier 2 (Prebuilt GitHub Release binary):** Downloads the platform archive (`darwin/arm64`, `darwin/amd64`, `linux/arm64`, `linux/amd64`, `windows/amd64`) + `checksums.txt`, **strictly verifies SHA-256** before extraction (aborting on any mismatch), and installs to `~/.local/bin/lysis`.
4. **Tier 3 (Local workspace checkout):** Builds from `$EXOKOMODO_WORKSPACE/repos/lysis` or sibling `lysis` checkouts via `go build -o ~/.local/bin/lysis ./cmd/lysis`.
5. **Organon composition & doctor:** Unless `--skip-organon` is set, invokes sibling `skills/organon/scripts/bootstrap.py ensure --print-json` to ready `organon`, runs `lysis doctor --json` for RE adapter capability probes, and prints `binary_path`, `version`, `install_method`, `organon` status + `visualizer_url` / `db_path`, `adapters`, and ready-to-paste MCP configs for both `lysis mcp` and `organon`.

## 2. Composition with `skills/organon` and `skills/cuj-design`

Lysis does **not** build its own workflow engine or duplicate CUJ authoring conventions—it composes directly with two sibling ExoKomodo skills:

### Composing with `skills/organon`
1. **Bootstrap Organon first:** Run `bootstrap.py ensure --print-json` (which delegates to `skills/organon/scripts/bootstrap.py` automatically) and immediately print the returned `visualizer_url` to the user so they can monitor stages, contamination retries, and approval gates live.
2. **MCP or 1:1 CLI fallback:** Drive work-graph operations (`graph_submit`, `graph_expand`, `graph_status`, `graph_next_work`, `node_claim`, `node_heartbeat`, `node_progress`, `node_complete`, `node_fail`, `gate_request`, `gate_resolve`, `graph_checkpoint`, `graph_rollback`, `graph_events`) using Organon's native MCP tools when loaded, or immediately fall back to Organon's 1:1 parity CLI (`<organon_binary> cli <tool_name> --json '{...}'`) when installed mid-session.
3. **Kernel-enforced clean-room isolation:** Lysis blueprints declare Organon `isolation_policy` (`disjoint_session_compartments: [["room_a", "room_b"]]`, `required_cut_sets: [{"from": "room_a", "to": "room_b", "via": "firewall"}]`) and per-node `compartment`, `reads_state`, and `writes_state` slices.

### Composing with `skills/cuj-design`
- For UI and web application targets (`web_app_api`, `desktop_gui`), Stage 2 extracts functional user journeys (accessibility-tree flows, routes, keyboard/form interactions—never copied proprietary visual styling) and Stage 3 (`lysis scaffold`) generates default **`cuj-design`-compatible** layouts inside the new target repository:
  - `cuj/<slug>/cuj.md` (actor, trigger, happy/alternate paths, Mermaid journey)
  - `cuj/<slug>/spec.md` (and/or `cuj/<slug>/specs/<spec-slug>/spec.md` with measurable acceptance criteria)
- **No Git submodules:** Unlike standalone `cuj-design` multi-repo tracking, Lysis-scaffolded ExoKomodo repositories strictly omit Git submodules (honoring ExoKomodo workspace ADR 0001).

## 3. Non-Negotiable Coordinator Clean-Room Session Hygiene

Every coordinator agent orchestrating a Lysis run MUST enforce these rules without exception:

1. **Always Default to `clean-room` Mode:**
   Initialize every workspace in `clean-room` mode (`lysis init --mode clean-room`, the default). Only use `--mode standard` when the user explicitly requests it for first-party ExoKomodo code, already-public-domain/permissive ports, or read-only analysis not producing a new `MIT-0` re-implementation.
2. **Spawn Separate, Fresh Worker Sessions for Room A vs. Room B:**
   - Every worker MUST register a distinct `session_id` (passed to Organon's `graph_next_work` and `node_claim`).
   - Any `session_id` that claims a `room_a` node is permanently tainted in Organon and hard-rejected from claiming any `room_b` node (`ERR_CLEAN_ROOM_TAINT_VIOLATION`).
   - **NEVER paste raw Room A captures (`room-a/captures/`), target binaries, decompiler output, Ghidra/radare2 pseudocode, disassembly, or raw DOM/JS dumps into the coordinator context or into Room B worker prompts.**
   - Room B workers MUST be fresh sessions hydrated solely from promoted clean artifacts under `room-b/specs/` and `state.room_b_clean`.
3. **Never Bypass the Firewall Cut-Set or Human Gates:**
   - Every directed path from `room_a` to `room_b` MUST pass through `firewall_audit` (`verification`) and `firewall_signoff` (`gate`). Never attempt to patch edges around the firewall cut-set.
   - Always present `visualizer_url` and the relevant review artifacts and wait for **explicit human approval** before resolving:
     - **`firewall_signoff`** (Stage 2: clean-room legal hygiene review of `firewall/contamination-report.json` and `firewall/sanitized-bundle/behavioral-spec.md`)
     - **`architecture_gate`** (Stage 3: feature parity matrix, approved ExoKomodo target language, repo name, and opt-in `sync_github_issues`)
     - **`release_gate`** (Stage 5: full conformance pass, clean-room diff audit, `MIT-0`/`CC0-1.0`/`CODEOWNERS`/DCO compliance, and `provenance-audit.v1.jsonl` hash-chain integrity)
   - **Synthetic CI exception only:** `--auto-approve-clean-audit` is reserved strictly for synthetic CI benchmark runs when the 5-stage Contamination Scanner reports `0` `ERROR` findings. Never use `--auto-approve-clean-audit` to bypass human review on real clean-room re-implementations.
4. **Black-Box Oracle Proxy Only in Room B:**
   Stage 5 Room B verification MUST compare behavior strictly through `lysis oracle-serve` (scrubbed diff responses) or promoted golden fixtures in `room-b/specs/fixtures/`—never by reading `room-a/target/` or inspecting target stack traces.

## 4. End-to-End Stage 1–5 Operational Loop

```text
lysis init -> lysis run (submit Organon graph, print visualizer_url)
  -> Stage 1–2 [Room A worker]: lysis analyze -> [Firewall]: lysis audit -> [Human]: firewall_signoff
  -> Stage 3   [Room B worker]: propose_architecture -> [Human]: architecture_gate -> lysis scaffold
  -> Stage 4   [Room B worker]: lysis compile-issues -> Organon graph_expand
  -> Stage 5   [Room B workers]: git worktrees + lysis oracle-serve / lysis verify -> [Human]: release_gate
```

### Stage 1: Workspace Initialization, Graph Submission & Surface Discovery (`room_a`)
1. Initialize the isolated workspace (`room-a/` `chmod 0700`, `firewall/`, `room-b/`):
   ```bash
   lysis init --workspace <run-dir> --target <target-ref> --mode clean-room
   ```
2. Compile and submit the Stages 1–4 Organon blueprint, then **immediately print `visualizer_url`** to the user:
   ```bash
   lysis run --workspace <run-dir>
   ```
3. Spawn a fresh **Room A worker session** (`session_id="sess-room-a-..."`) to claim `ingest_target` -> `discover_surfaces` -> `ingestion_verify` (`on_fail` `max_traversals: 2`) through checkpoint `cp_stage1_ingested`.

### Stage 2: Parallel Deep Analysis & Clean-Room Firewall (`room_a` -> `firewall`)
1. Within Room A, run built-in Go adapters (`cli-probe`, `binary-static`, `bytecode-bundle`, `web-cuj-playwright`, `protocol-net`, `format-corpus`) and detected `lysis-adapter.v1` subprocess adapters, then run deterministic reducers and ambiguity resolution:
   ```bash
   lysis analyze --workspace <run-dir>
   ```
2. Transition into the `firewall` compartment (`firewall_sanitize` -> `firewall_audit`) to strip Room A paths/internals and execute the 5-stage Contamination Scanner (schema check, code/disassembly leak detection, Winnowing/MinHash n-gram similarity, wire-interoperability constant allowlist, and asset/trademark hygiene; `on_fail` `max_traversals: 3`):
   ```bash
   lysis audit --workspace <run-dir>
   ```
3. Pause at **`firewall_signoff`**. Present `visualizer_url`, `firewall/contamination-report.json`, and `firewall/sanitized-bundle/behavioral-spec.md` to the user and wait for explicit human approval. On approval, promote SHA-256-verified specs into `room-b/specs/`, append to the hash-chained `firewall/provenance-audit.v1.jsonl` (verifiable with `lysis verify-audit`), and checkpoint `cp_stage2_clean_spec`.

### Stage 3: Architecture Gate & ExoKomodo Target Scaffolding (`room_b`)
1. Spawn a **new, clean Room B worker session** (`session_id="sess-room-b-arch-..."`) reading ONLY `room-b/specs/` to claim `propose_architecture`, drafting the feature parity matrix (`must-have`, `should-have`, `drop`, `improve`) and target stack from ExoKomodo's approved languages (`c`, `golang`, `python`, `rust`, `typescript`, or in-tree `summa` Scheme).
2. Pause at **`architecture_gate`** in `visualizer_url` for explicit human sign-off (`on_fail` `max_traversals: 3` to revise scope).
3. Claim `scaffold_project` and run:
   ```bash
   lysis scaffold --workspace <run-dir> --lang <c|golang|python|rust|typescript> --name <target-name>
   ```
   This invokes `exokomodo/templates`, enforces `MIT-0` (`Copyright 2026 ExoKomodo`), `CC0-1.0` docs, `.github/CODEOWNERS` (`* @exokomodo/admins`), generates default `cuj-design`-compatible `cuj/<slug>/cuj.md` + `spec.md` layouts (without Git submodules) for UI/web targets, creates a DCO-signed initial commit (`git commit -s`), verifies build/lint/test in `scaffold_verify`, and checkpoints `cp_stage3_scaffolded`.

### Stage 4: Spec-to-Issue Compilation & Dynamic Graph Expansion (`room_b`)
1. Compile approved features and `CONF-*` test IDs into atomic local issues under `room-b/issues/` with non-overlapping `owned_paths[]` globs and emit `stage5-expand.json`:
   ```bash
   lysis compile-issues --workspace <run-dir>
   ```
2. Validate the acyclic DAG and 100% `must-have` / `required` test coverage (`validate_issue_plan`), run optional `sync_github_issues` only if opted in at `architecture_gate`, and invoke Organon's **`graph_expand`** to materialize per-issue cyclic subgraphs (`sg_iss_XXXX`), `integration_join`, `full_conformance_verify`, `clean_room_and_license_audit`, and `release_gate`, checkpointing `cp_stage4_expanded`.

### Stage 5: Autonomous Room B Execution, Oracle Proxy & Release Gate (`room_b`)
1. Start the isolated **Black-Box Oracle Proxy** (with read/exec access only to `room-a/target/`):
   ```bash
   lysis oracle-serve --workspace <run-dir>
   ```
2. Spawn one or more fresh **Room B worker sessions** (`session_id="sess-room-b-impl-..."`) operating in isolated Git worktrees (`room-b/worktrees/iss-XXXX` on branch `lysis/iss-XXXX`) to run the Organon worker loop (`graph_next_work` -> `node_claim` -> `node_progress` -> `node_complete` / `node_fail`):
   - `implement` -> `unit_test` (`on_fail` `max_traversals: 4`) -> `behavioral_verify` (`lysis verify --workspace <run-dir> ...`, `on_fail` `max_traversals: 4`) -> `review_and_merge` (`MIT-0` check + `git commit -s`, `on_fail` `max_traversals: 2`), escalating to `escalation_gate` if any cycle budget exhausts.
3. Complete `integration_join`, `full_conformance_verify`, and `clean_room_and_license_audit` (full Room B `git diff` contamination scan, license/CODEOWNERS/DCO checks, and `lysis verify-audit`).
4. Pause at **`release_gate`**. Present `visualizer_url` and final audit evidence to the user and wait for explicit human approval before tagging or opening a PR on the target repository.

## 5. Thin MCP Helper Tools (`lysis mcp`)

Lysis provides five thin MCP helper tools that complement (never duplicate) Organon's work-graph MCP server:

| Tool | Purpose |
| --- | --- |
| `lysis_adapter_probe` | List available built-in Go analyzers and detected `lysis-adapter.v1` external RE tools. |
| `lysis_contamination_scan` | Execute the 5-stage Contamination Scanner over a workspace firewall bundle and return structured findings. |
| `lysis_oracle_diff` | Invoke the Black-Box Oracle Proxy for one or more `CONF-*` conformance test IDs and return scrubbed diffs. |
| `lysis_scaffold_target` | Invoke `exokomodo/templates`, emit default `cuj-design` layouts for UI/web targets (no submodules), and verify `MIT-0`/`CC0-1.0`/`CODEOWNERS` hygiene. |
| `lysis_issue_query` | Query or update local `room-b/issues/` records and optional GitHub issue sync links. |

Share the printed `mcp_config` from `bootstrap.py ensure --print-json` so the user can register both servers permanently in Claude Code, Antigravity, Codex, or Cursor:

```json
{
  "lysis": {
    "command": "<lysis_binary_path>",
    "args": ["mcp"]
  },
  "organon": {
    "command": "<organon_binary_path>",
    "args": ["mcp", "--db", "<db_path>", "--ui"]
  }
}
```

---

*Documentation license: `CC0-1.0`. Helper scripts under `scripts/` are licensed under `MIT-0` (`Copyright 2026 ExoKomodo`).*
