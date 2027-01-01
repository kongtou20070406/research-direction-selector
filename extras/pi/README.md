# RDS `pi` Multi-Agent Pack (`extras/pi/`)

Multi-agent dispatch and orchestration built on [`@earendil-works/pi-coding-agent`](https://github.com/earendil-works/pi):

1. **Interactive `pi` native subagents (`extensions/subagent/` + `agents/*.md`)**:
   - Bounded `subagent` tool (`single`, `parallel`, `chain` with `{previous}`).
   - Per-task wall-clock timeout (`timeoutSec`, default 180s, max 600s), `--offline --no-themes` startup, and `--no-mcp` isolation by default (`noMcp: false` opts in).
   - Supports frontmatter fields `tools`, `model`, `thinking`, `timeoutSec`, `noMcp`, `noSkills`, `noContextFiles`, compact gist return (`<= 24 KB`/task), and Windows-safe spawning (`shell: false`, `windowsHide: true`).
2. **Multi-harness orchestration (`rds swarm` / `rds ask` / `rds swarm mcp` / `extensions/swarm/`)**:
   - Decouples capability tier (`bulk-free | workhorse | flagship | redteam`) from harness transport (`rds/compute/harness.py`, `rds/compute/harness_route.py`).
   - Supports `--harness auto|pi|agy|codex|claude|gemini|<custom>` (plus declarative `~/.rds/harnesses.json` for ACP, CLI-JSONL, and OpenAI-compatible backends).
   - `pi` is a first-class harness for both free/bulk models and configured OpenAI/Codex workhorse/flagship models with automatic 429/401 failover to `codex`. Gemini models stay strictly on official `agy` or `gemini` CLIs (never unofficial bridges on `pi`).
   - Coroutine `spawn -> suspend -> resume` (persisting native `harness_session_id` at 0 idle tokens), recursive `call`, point-to-point `a2a` with lossless `context_refs`, bounded `verify_cmd` auto-rework, automatic tier escalation, and SQLite WAL tombstones.
   - Workspace modes: `inherit` (read-only), `share` (shared worktree), and `branch` (per-worker Git worktree + `.rds-swarm/parents/<name>.patch`).
   - MCP exposure via `rds swarm mcp` (default 4-tool slim mode or `--profile full` 17-tool mode).

## Install into `~/.pi/agent/`

```bash
rds swarm install-pi
```

## Workflow Example

```bash
rds ops probe-harnesses
rds ask --tier bulk-free --write src/module.py --protect tests/ --verify "pytest -q" --auto-escalate "Implement change"
rds swarm init --title "Hypothesis Hunt" --project-root . --workspace-mode branch --verify-cmd "pytest -q"
rds swarm add <swarm_id> --name hunt --n 2 --harness auto --task "Probe hypothesis A" --task "Probe hypothesis B" --write
rds swarm status <swarm_id>
rds swarm prune <swarm_id> --worker hunt-2 --reason "Shortcut fails OOD" --evidence "val_r2=0.11" --cleanup
rds swarm expand <swarm_id> --from hunt --name wave2 --brief "Build on hunt without repeating pruned shortcuts" --write
rds swarm finalize <swarm_id> --cleanup
```
