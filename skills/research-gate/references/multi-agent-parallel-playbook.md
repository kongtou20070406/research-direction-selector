# Multi-Agent Task Split and Verification

Dispatch parallel workers only when all three hold: (a) disjoint mutable state, (b) a mechanical acceptance test per piece, and (c) centralized verification without redoing the work. Keep sequential derivations and debugging in one agent.

## 1. Role Boundaries

- **Lead model only**: Research framing, `reference/` canonical native PyTorch, per-device `engine/` kernels, `eval/` entry points and raw failure-sample probes, manuscript prose (`paper-write`), figure code and final PNG sign-off (`paper-figure-craft`), and LaTeX layout (`latex-typeset`). Run background CLI tools directly without asking the researcher to type commands.
- **Coding workers (`engineering-worker`)**: Lock evaluation semantics and protected test SHAs first, then delegate baselines, ablations, data/training plumbing, utility scripts, regression tests, and independent `scratch/` shadow dual-writes via `scripts/dispatch_gpt.py` (single-pass) or `--session-begin` / `codexhost delegate` / `--session-accept` (multi-turn). Use 0-token Python for file/metric scans; pass `Model="flash"` explicitly on read-only retrieval/visual subagents.
- **Read-only reviewers (`independent-reviewer` / `editorial-reviewer`, `-s read-only`)**:
  - *Bounded analytical checks*: Fan out 2–3 concurrent read-only sessions on proofs, counterexamples, spectral/gradient bounds, or prior-art checks; verify every output mechanically.
  - *Full-repo red-team checkpoints*: Run open-context read-only reviews (withholding producer verdicts) at direction start and before numbers enter a main table or `--freeze`.
  - *Editorial pre-freeze check*: Audit `§3 -> §4` alignment, symbol collisions, `RESULTS.json` fidelity, and 3-tier external citations without writing prose.

### 1.1 Reference Implementation and 6-Step Per-Device Kernel Loop

Keep `<pkg>/reference/` minimal (1–2 equations, zero coined titles) with `tests/test_reference_engine_parity.py`, then follow [formal-verification-pyramid.md](formal-verification-pyramid.md) Pattern D before landing `<pkg>/engine/` kernels:
1. `proofline check` (`CUDA_VISIBLE_DEVICES=""`) confirming `>= 1.15x` headroom;
2. `proofline blueprint ... --d2k --mermaid --emit-tensorlean` (fix `trace_error`/`infeasible` before coding);
3. `proofline lint-triton` on `@triton.jit` kernels;
4. `proofline verify-ptx ... --strict` (per TensorLean `arXiv:2612.05654` for PTX sync/race/deadlock, Z3 `int32`/loop/TMA counterexamples, and FP round-off/Softmax-`NaN`/`.ftz` traps);
5. `scripts/torch_guard.py` forward+backward parity (`min_signal=1e-3`) + idle-GPU (`<= 5%` util) `>= 1.15x` end-to-end speedup + `proofline gap`;
6. Read-only `independent-reviewer` semantic audit.
- *Wording guardrail*: Never describe `proofline blueprint` or `verify-ptx` as "physical limits / unbreakable bounds" (禁止写成“物理极限/不可突破”) or "complete formal PTX proofs" (禁止写成“已完成完整 PTX 形式化证明”).

## 2. Task Scope, Concurrency, and Acceptance Gate

1. Define disjoint `--allow` write scopes, active-branch assertions in `--protect` tests, and snapshot before dispatch via `skills/research-gate/scripts/accept_worker_deliverable.py --snapshot-out <scratch>/base.json --protect tests`.
2. Launch concurrent workers asynchronously (`WaitMsBeforeAsync=500`, single `NotificationTimeoutSeconds=300..600`; **never poll** with `schedule` or `sleep` loops).
3. Verify each worker against `--baseline <scratch>/base.json` (`--exclude` sibling scopes): rejects scope creep, `--protect` edits (`conftest.py` included), syntax/pytest/holdout failures, `.pyc`/`__pycache__`/`.hypothesis`/`.pytest_cache` residue, and logs `false_claim` on rejected `PASS` claims in `ledger/gpt_experience.jsonl`.

## 3. Blind Review, Rule Hygiene, and Compaction Continuity

- **Independent blind votes**: Supply raw diffs/logs/ledger rows while withholding the producer's verdict; run reviewers in parallel without debate rounds; one mechanically confirmed blocker stops `--freeze`; the authoring model family never approves its own draft.
- **Rule changes**: Propose itemized rule deltas backed by failure-mode evidence for human approval; never auto-rewrite a whole `SKILL.md`.
- **Compaction / resume**: Treat summaries as indices, re-verify primary files on conflict, and check whether side-effecting runs/submissions already completed before repeating them.

## 4. Parallel Conversations (`scripts/sessions.py`)

1. Claim disjoint write scopes and GPUs (`python scripts/sessions.py claim <id> --project <repo> --task "..." --scope <paths>`) and release when done.
2. Put concurrent code-editing conversations in sibling `git worktree`s; in shared checkouts, stage only claimed paths (`git add <claimed_paths>`, never `git add -A`).
3. Check `sessions.py` + `nvidia-smi` before local GPU runs; pass cross-session context via repo files, `handoff.py`, or `obelisk`.

## 5. Multi-Agent Swarm Rules (`<= 3–4` Active Workers)

1. Keep sequential reasoning, narrative, and figures inline in Lead; workers write verbose logs to disk and post `<= 12`-line gists with explicit 2-retry stop budgets.
2. Isolate authoring workers in `workspace:"share"` / `git worktree`s (`sessions.py claim <worker> --owner <lead>`), and verify + land branches BEFORE `swarm(action="kill")` + `sessions.py release <lead> --cascade`.
3. **Four closed events authorizing native `swarm`**: (a) explicit `/swarm` or cross-family request, (b) before locking main-table metrics/baselines, (c) formal rebuttal with `>= 2` reviewer files, or (d) assumption review after 2 consecutive cards miss their bar (never at `--freeze`). Spawn read-only `reviewer-sim` (Claude Opus), `premise-auditor` (Gemini), and flash `monitor` alongside read-only `dispatch_gpt.py`. Preempt waiting on mid-run user messages (at most 1 `post_message`, reply directly, no `swarm_wait`).
4. **Zero-waste board discipline**: Pin `monitor`/verifiers to flash; (a) never call `read_board` right after `swarm_wait` wakeup when messages are returned, (b) pair `post_message` + `swarm_wait` in one turn, (c) never call `swarm_wait` when replying to the user, and (d) never use `@all` unless reassigning everyone.
