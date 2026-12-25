# Multi-Agent Task Split and Verification

Dispatch parallel workers only when all three hold: (a) disjoint mutable state, (b) a mechanical acceptance test per piece, and (c) centralized verification without redoing the work. Keep sequential derivations and debugging in one agent.

## 1. Role Boundaries

- **Lead model only**: Framing, `<pkg>/reference/` minimal native PyTorch (1–2 equations, zero coined titles, `tests/test_reference_engine_parity.py`), `<pkg>/engine/` kernels (follow [formal-verification-pyramid.md](formal-verification-pyramid.md) Pattern D + `skills/research-gate/scripts/torch_guard.py`), `eval/` probes, prose, figures, and LaTeX. Run background CLIs silently.
- **Coding workers (`engineering-worker`)**: Lock eval semantics and protected test SHAs first; delegate baselines, ablations, plumbing, regression tests, and `scratch/` dual-writes via `scripts/dispatch_gpt.py` (or `--session-begin` / `codexhost delegate` / `--session-accept`). Use 0-token Python for scans and lightweight models for read-only retrieval.
- **Read-only reviewers (`-s read-only`)**: Fan out 2–3 concurrent sessions for bounded analytical/counterexample/prior-art checks (verify outputs mechanically), full-repo red-team audits at direction start and pre-freeze, and pre-freeze editorial checks (`§3 -> §4`, symbols, `RESULTS.json`, citations) without writing prose.

## 2. Task Scope, Concurrency, and Acceptance Gate

1. Assign disjoint `--allow` write scopes, put active-branch checks in `--protect` tests, and snapshot before dispatch via `skills/research-gate/scripts/accept_worker_deliverable.py --snapshot-out <scratch>/base.json --protect tests`.
2. Launch workers asynchronously (`WaitMsBeforeAsync=500`, `NotificationTimeoutSeconds=300..600`; **never poll** with `schedule`/`sleep`).
3. Accept against `--baseline <scratch>/base.json` (`--exclude` sibling scopes): rejects scope creep, `--protect`/`conftest.py` edits, syntax/pytest/holdout failures, and `.pyc`/cache residue; logs `false_claim` on rejected `PASS` claims in `ledger/gpt_experience.jsonl`.

## 3. Blind Review, Rule Hygiene, and Compaction Continuity

- **Blind votes**: Supply raw diffs/logs/ledger rows without the producer's verdict; run reviewers in parallel with no debate rounds; one mechanically confirmed blocker stops `--freeze`; authoring family never approves its own draft.
- **Rule hygiene & resume**: Propose itemized rule deltas backed by failure evidence (never auto-rewrite `SKILL.md`); treat compaction summaries as indices, re-verify primary files on conflict, and check completed runs before repeating side-effecting jobs.

## 4. Parallel Conversations (`scripts/sessions.py`)

1. Claim disjoint scopes/GPUs (`python scripts/sessions.py claim <id> --project <repo> --task "..." --scope <paths>`) and release when done.
2. Isolate concurrent code-editing sessions in sibling `git worktree`s; on shared checkouts stage only claimed paths (never `git add -A`).
3. Check `sessions.py` + `nvidia-smi` before local GPU runs; pass cross-session state via repo files, `rds program handoff-check`, or `obelisk`.

## 5. Lean Native Swarm & Burn-Rate Quota Pacing

1. **Right-size native `/swarm` & proactively offload via CLI `rds swarm` / `rds ask`:** Host `/swarm` requires explicit user invocation and burns host burst concurrency—keep it sized to disjoint work. By contrast, CLI `rds swarm --harness auto` and read-only `rds ask` (running non-Codex analysts via headless `pi` with read-only Python + `obelisk`) need **no user permission**: autonomously offload whenever facing `>3` files or `>50 KB` of raw logs/JSONs, a 2-turn stall, `>=2` disjoint tracks, or a long session where raw reads would bloat Lead context. Keep sequential derivations, prose, and figures inline in Lead.
2. **Quota pacing (`quota_router.py`):** Default `quota_routing: false` preserves quality-floor models. `rds quota --ai [--history]` surfaces actionable `CONSERVE | BALANCED | SURPLUS` pace alerts; same-tier `429` failover stays on; opt into surplus routing explicitly via `scripts/dispatch_gpt.py --model auto:coding|review|fast|math`.
3. **Isolation, teardown & board discipline:** Isolate authoring workers in `workspace:"share"` / `git worktree`s (`sessions.py claim <worker> --owner <lead>`), write logs to disk, cap retry loops at 2, and verify + land branches BEFORE `swarm(action="kill")` + `sessions.py release <lead> --cascade`. Preempt cleanly on mid-run user messages (at most 1 `post_message`, reply directly, no `swarm_wait`). Never call `read_board` right after `swarm_wait` returns messages, pair `post_message` + `swarm_wait` in one turn, never call `swarm_wait` when replying to the user, and avoid idle `@all`.
