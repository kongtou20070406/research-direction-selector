---
name: swarm-it
description: "Auto-route parallel host subagents + multi-harness RDS coroutines (codex/claude/pi/gemini) with lossless context_refs and verify_cmd."
disable-model-invocation: true
---

Trigger: the user says `swarm it` or `/swarm-it`. NEVER serialize solo or dump every agent onto one noisy broadcast board.

1. **Decompose into an RLM recursive tree** (root coordinator -> bounded specialist nodes -> recursive `rds swarm call` if a node hits a hard subproblem, capped by `--max-depth` and `--token-budget`). Use point-to-point `rds swarm a2a` instead of star-topology board chatter.
2. **Mix host subagents + multi-harness coroutines concurrently**:
   - **Host native subagents**: low-latency read-only lookups, multi-angle checks, or tight main-context subtasks.
   - **`rds swarm` (`--harness auto`)**: joint `(harness, model)` routing from profile `quota_pools` + auth-verified `rds ops probe-harnesses` (skips `UNAUTH`/`MISSING`, fails over on 401/429, locks homogeneous `n>1` batches to one pair to avoid confounding).
3. **Coroutine lifecycle (`spawn -> suspend -> resume`)**: pass `--suspend` (or `rds swarm call`) so finished turns persist native `harness_session_id` at 0 idle tokens; wake in-place via `rds swarm resume` (or `--auto-rework N` on `verify_cmd` failure, auto-pruning exhausted paths into `tombstones`).
4. **Lossless primary references + Code-as-Query**: pass `--context-ref` (file:lines, raw JSON receipt, git patch, `obelisk:<query>`). `gist` is dashboard preview only—never sole downstream input.
5. **Deterministic acceptance**: verify every mutating branch via `--verify-cmd`, synthesize primary evidence, and reply to the user with one concise plain-language decision card.
