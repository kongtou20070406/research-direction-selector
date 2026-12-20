# RDS `pi` Multi-Agent Pack (`extras/pi/`)

Dual-mode multi-agent orchestration built on top of [`@earendil-works/pi-coding-agent`](https://github.com/earendil-works/pi):

1. **Interactive `pi` native subagents (`extensions/subagent/` + `agents/*.md`)**:
   - Bounded `subagent` tool (`single`, `parallel`, `chain` with `{previous}`)
   - Hard per-subagent wall-clock timeout (`timeoutSec`, default 180s, max 600s)
   - Strict per-role isolation (`tools`, `noMcp`, `noSkills`, `noContextFiles`) and compact gist return (`<= 24 KB`/task)
   - Windows-safe subprocess spawning (`stdio: ["ignore", "pipe", "pipe"]`, `shell: false`)
2. **Headless outer workflows (`rds flow <falsify|verify|panel|map>`)**:
   - Runs isolated `pi -p --mode json --no-session` workers from Python (`extras/ops/pi_flow.py`)
   - Deterministic barriers, JSON extraction, code-level test gates, randomized AB/BA slot de-mapping, and resumable run directories (`.gate_cache/pi_flows/<run_id>/`)

3. **User-triggered RLM Coroutine & Multi-Harness Swarm orchestration (`rds swarm` / `rds swarm mcp` / `extensions/swarm/`)**:
   - Explicitly user-triggered RLM recursive tree (`call`), coroutine `spawn -> suspend -> resume` (persisting native `harness_session_id` at 0 idle tokens), point-to-point `a2a` with lossless `context_refs`, bounded `verify_cmd` auto-rework + automatic `tombstones` pruning, backed by SQLite WAL (`.gate_cache/pi_swarm/swarm.db`).
   - Pluggable multi-harness driver (`scripts/rds_harness.py`): supports `--harness auto|pi|codex|claude|gemini` with role-affinity + quota-aware routing and `rds ops probe-harnesses` / `rds swarm harnesses`.
   - Workspace modes: `inherit` (read-only), `share` (shared worktree), and `branch` (per-worker Git worktree + `.rds-swarm/parents/<name>.patch` + archive zip cleanup).
   - Cross-agent MCP support via `rds swarm mcp` (`rds-swarm`, 16 `swarm_*` tools) or `rds peer-mcp --with-swarm` (shared backend).

## Install into `~/.pi/agent/`

```bash
rds flow install-pi
# or:
rds swarm install-pi
```

## Swarm Workflow Example (Explore -> Prune Tombstone -> Wave-2 Expand)

```bash
rds swarm init --title "Hypothesis Hunt" --project-root . --workspace-mode branch --verify-cmd "pytest -q"
rds swarm add <swarm_id> --name hunt --n 2 --task "Probe hypothesis A" --task "Probe hypothesis B" --write
rds swarm status <swarm_id>
rds swarm prune <swarm_id> --worker hunt-2 --reason "Shortcut fails OOD" --evidence "val_r2=0.11" --cleanup
rds swarm expand <swarm_id> --from hunt --name wave2 --brief "Build on hunt without repeating pruned shortcuts" --write
rds swarm finalize <swarm_id> --cleanup
```

## Headless Workflow Examples

```bash
# 1. Strong-inference 3-angle falsification (rival-hypothesis + code-auditor + prior-art -> synthesis)
rds flow falsify "Does gating residual updates improve long-horizon stability?" --cwd .

# 2. Implement -> deterministic test gate -> blind adversarial verifier (with 1 fix retry)
rds flow verify --task "Add bounded LRU cache to parser" --cwd . --verify-cmd "pytest -q tests/test_parser.py"

# 3. Blind comment-stripped paper panel (single draft or n=3 random AB/BA compare)
rds flow panel path/to/paper --venue ICML
rds flow panel path/to/new.tex --compare path/to/old.tex --n 3 --venue ICML

# 4. Bounded parallel map-reduce across files
rds flow map --items "scripts/*.py" --prompt "Audit CLI error handling and return JSON findings" --concurrency 3
```
