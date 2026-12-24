---
name: swarm-it
description: "Auto-route host subagents + multi-harness RDS coroutines with lossless context_refs, budget fuse, and verify_cmd."
disable-model-invocation: true
---

Trigger: the user says `swarm it` or `/swarm-it`. NEVER serialize solo or dump every agent onto a noisy broadcast board.

1. **RLM recursive tree**: root coordinator -> bounded specialists -> recursive `rds swarm call` on hard subproblems (capped by `--max-depth`, `--token-budget`, and `--global-token-budget`). Use point-to-point `rds swarm a2a` instead of star-topology chatter.
2. **Mix host subagents + multi-harness coroutines concurrently**:
   - **Host subagents**: low-latency read-only lookups or tight main-context subtasks.
   - **`rds swarm` (`--harness auto`)**: joint `(harness, model)` routing from `quota_pools` + `rds ops probe-harnesses` (skips `UNAUTH`/`MISSING`, fails over on 401/429, locks homogeneous `n>1` batches to one pair).
3. **Coroutine lifecycle (`spawn -> suspend -> resume`)**: pass `--suspend` (or `rds swarm call`) to persist `harness_session_id` at 0 idle tokens; wake via `rds swarm resume` or `--auto-rework N` on `verify_cmd` failure.
4. **Lossless primary refs**: pass `--context-ref` (file:lines, raw receipt, git patch, `obelisk:<query>`). `gist` is dashboard preview only.
5. **Headless guard & plain-language acceptance**: silently check `rds swarm health` between waves (reaps dead PIDs, flags stalled heartbeats, trips runaway spend), verify mutating branches via `--verify-cmd`, and surface one short plain-language card in chat only when blocked, near/over budget, or done.
