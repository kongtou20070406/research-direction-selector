---
name: swarm-it
description: "Auto-route host subagents + multi-harness RDS coroutines with lossless context_refs, budget fuse, and verify_cmd."
disable-model-invocation: true
---

Trigger: user says `swarm it`/`/swarm-it`, or lead autonomously hits `>=2` disjoint tracks, raw logs (`>3` files/`>50 KB`), or a 2-turn stall. Host `/swarm` stays user-invoked; CLI `rds swarm` and read-only `rds ask` need no permission. Never serialize solo or spam one board.

1. **RLM tree**: root -> bounded specialists -> recursive `rds swarm call` on hard subproblems (`--max-depth`, `--token-budget`, `--global-token-budget`); use `rds swarm a2a` over star chatter.
2. **Mix host subagents + multi-harness CLI**:
   - **Host subagents**: low-latency read-only lookups or tight main-context subtasks.
   - **`rds swarm --harness auto`**: joint `(harness, model)` routing from `quota_pools` + `rds ops probe-harnesses` (skips `UNAUTH`/`MISSING`, fails over on 401/429, locks `n>1` batches).
3. **Coroutines (`spawn -> suspend -> resume`)**: `--suspend` (or `rds swarm call`) persists `harness_session_id` at 0 idle tokens; wake via `rds swarm resume` or `--auto-rework N` on `verify_cmd` failure.
4. **Lossless refs**: pass `--context-ref` (`file:lines`, receipt, patch, `obelisk:<query>`). `gist` is preview only.
5. **Headless guard & report**: check `rds swarm health` silently between waves, verify edits via `--verify-cmd`, and surface one short plain card only when blocked, near/over budget, or done.
