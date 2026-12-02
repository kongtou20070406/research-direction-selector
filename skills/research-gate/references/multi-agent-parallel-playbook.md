# Multi-Agent Task Split and Verification

Maximize throughput cleanly while keeping academic prose coherent and preventing merge conflicts. Evidence for each rule: [agent-workflow-evidence.md](agent-workflow-evidence.md).

## 0. When to Run Parallel Workers

Dispatch parallel workers only when all three hold: (a) the pieces share no mutable state or intermediate result, (b) each piece has its own mechanical acceptance test, and (c) the lead can verify each piece without redoing it. Keep sequential chains (debugging, iterative derivation, a proof whose steps depend on each other) in one agent. Under matched budgets, multi-agent setups lost 39–70% on a sequential benchmark and gained 81% on a decomposable one (E1).

## 1. Role Boundaries

- **Lead model only**: Research framing, `reference/` canonical implementation, per-device operator optimizations, `eval/` entry points and raw failure probes, manuscript prose (`paper-write`), figure coding and **final visual PNG review** (`paper-figure-craft`), LaTeX layout/typesetting (`latex-typeset`), open-ended research design, and final synthesis. Do not delegate manuscript prose, figure scripts, or `.tex` typesetting to coding workers. Never ask the researcher to type CLI commands or flags; run background tools directly from conversation and surface only decisions that need human input, each with a recommendation.
- **Evaluation entry points and raw failure checks**: The Lead writes and owns the `eval/` entry points (what the model or planner observes, which observation window and target slice, how wall-clock time is measured, and which baseline class each result is compared against) and inspects raw failure samples itself (worst trajectories, real-simulator vs. in-model error gaps, zero-action controls) before any number enters a table. Never delegate these to an engineering worker; a worker that only sees aggregated `RESULTS.json` cannot catch a mis-pointed slice or a drifted mask.
- **Tasks to delegate to coding workers (`engineering-worker`)**:
  - *Baselines, ablation variants, data loading & training scripts (`engine/`, `scripts/`)* → lock evaluation semantics and protected test SHAs first, then delegate to `engineering-worker`.
  - *General utility scripts & regression tests* → delegate to `engineering-worker` with `--protect` on untouched suites and `skills/research-gate/scripts/accept_worker_deliverable.py` verification.
  - *Independent shadow dual-write for complex modules/operators* → keep canonical `reference/` and kernel ownership in the Lead, and ask `engineering-worker` to implement an independent version in `scratch/` from the same equation spec to run forward+backward differential parity tests (`allclose`) on edge-case shapes/inputs.
  - *Single-pass vs. multi-turn execution channels*: use `scripts/dispatch_gpt.py` for bounded tasks completable in one pass; when a task needs iterative run-inspect-fix debugging, snapshot first (`accept_worker_deliverable.py --snapshot-out <scratch>/base.json --protect ...`), run an interactive persistent child thread via `codexhost delegate` (`codexhost-delegation`), and run `accept_worker_deliverable.py --baseline <scratch>/base.json` before landing.
  - *Large codebase, ledger, or literature searches* → run deterministic metric/hash/file checks in 0-token local Python instead of spawning an LLM subagent; when a read-only subagent (`invoke_subagent`) is genuinely needed for multi-step retrieval, log triage, or `>=150k` visual coordinate checks, pass `Model="flash"` explicitly (never leave `Model` on `inherit` when the Lead runs a frontier reasoning model) and return `<=12`-line gists with file/citation pointers.
- **Read-only independent checks (`independent-reviewer`, `-s read-only`)**:
  - **Bounded analytical checks (no GPU)**: Fan out 2–3 independent read-only `independent-reviewer` sessions concurrently on non-experimental semi-open problems that carry a deterministic check (Lean 4/SymPy proof patch or 10-line Python counterexample, operator derivation with spectral/gradient bounds + CPU test, competing root-cause CPU probes, cited prior art with scope limits, or reviewer objection checks). The lead model verifies every output mechanically and surfaces only decisions that need human input; the reviewer never sets the research direction or writes final prose.
  - **Full-repo independent review at two checkpoints (decoupled from routine card closure)**: Run open-context, full-repo review passes at two points: project/direction start (before the first sizable GPU commitment) and before numbers enter a main table or a freeze. Give two independent sessions the repository, eval code, and raw results without conclusion hints, and ask what the result reduces to in plain words, the strongest baseline-comparability critique, unstated theorem premises, and the fastest falsification check. Their findings are evidence the lead model weighs and may answer with evidence, not an automatic gate verdict. Use `independent-reviewer` for proof checking (symbol collisions, missing hypotheses, clear theorem presentation) at any time. Whenever empirical findings arbitrate a divergence, update the hypothesis directly; if a sub-branch conflicts with core constraints, quarantine it and keep advancing the clean line.
- **Editorial & Evidence-Consistency Advisor (`editorial-reviewer`, read-only)**: Before freezing a manuscript version, run a read-only `codex exec -m editorial-reviewer -s read-only` (resolved via profile) review to audit academic restraint, `§3 -> §4` causal alignment, cross-section symbol collisions, prose-vs-ledger numerical fidelity, and 3-tier external citation discipline. Stop it after its report. Never let it write manuscript prose.
- **Cross-Family Consultation (explicit skill authorization)**: On the four closed events defined in §8, this skill explicitly instructs calling `swarm` to bring in cross-family models (e.g., Claude Opus) under read-only raw-evidence rules.
- **Direct Dispatch over Relay**: Call `scripts/dispatch_gpt.py` directly from the Lead rather than inserting intermediate relay hops; relays (when used in a native swarm) post file paths and raw output, never their own summaries.
- **Closed Implementation Tasks -> Contract + Parallel Workers (`engineering-worker`)**: Once the evaluation semantics, specification, math equations, file ownership, and acceptance-test SHAs are locked down, dispatch cleanly scoped, mutually exclusive mechanical deliverables (scripts, `tests/`, non-kernel pipeline/adapter plumbing, same-recipe baselines, formatters) concurrently.

### 1.1 Reference Implementation and Per-Device Kernels

1. **Reference (`<pkg>/reference/`)**: The lead model writes minimal, device-agnostic native PyTorch—using only the forward equations the mechanism actually needs (if 1–2 equations state it cleanly, do not split or pad them to 4, and do not attach coined parenthetical titles to equations or modules)—locks `recipe.lock.json`, and writes `tests/test_reference_engine_parity.py` (forward output + backward gradient `allclose`, shape/mask/blindness invariants, and fallback behavior).
2. **Bottleneck Check**: Run `perf-ruler` on the target GPU. For small quick screens or compute-saturated runs where `reference/` is already near the floor, skip hand-written kernels and run `reference/` directly.
3. **Per-Device Operator Optimization (`<pkg>/engine/`)**: When memory-bandwidth or launch-bound, the **Lead model** directly authors and tunes the per-device fused kernels (`Triton`/`CUDA`/`torch.compile`) targeting the specific GPU architecture (e.g., Colab T4/L4, A100/H100, RTX 5090) with graceful fallback to `reference/` on unsupported devices, while **`independent-reviewer` (`-s read-only`)** acts strictly as a fault-finding auditor (hunting numerical/gradient/boundary/aliasing/race/benchmark-fairness flaws). **Scope limit**: this Lead-authoring + read-only auditor split applies **only** to operator/kernel performance optimization; non-kernel closed engineering (data/checkpoint plumbing, Colab batch runs, same-recipe baselines, scripts/tests) still goes to `engineering-worker` via `scripts/dispatch_gpt.py`.
4. **Parity & Gain Gate**: Host runs the locked parity test plus wall-clock/VRAM check; reject or silently fall back to `reference/` if mathematical semantics shift or speedup is `<1.15x`, and report one summary line (speedup + max numerical diff).

## 2. Task Scope and Acceptance Checks

Every worker dispatch MUST define:
1. Exact **disjoint write scope** (one file or one directory per worker).
2. Explicit **deliverable contract & invariants** (exact symbols, zero cache artifacts, expected test pass, and at least one **active-branch / operator-execution assertion** in protected tests so a worker cannot pass by falling back to a naive or flat path).
3. **Automated acceptance check** (never accept by reading prose summary alone; a worker's PASS is a claim, not an observation, E6): snapshot before dispatch with `scripts/accept_worker_deliverable.py --snapshot-out <scratch>/base.json --protect tests`, then accept with `--baseline <scratch>/base.json` (or project-level `scripts/accept_gpt_deliverable.py --record`). The gate verifies:
   - Scope: only paths changed since the snapshot count, so a dirty tree works; any change outside `--allow` rejects (strict by default; `--lenient-scope` only reports);
   - Protected paths: any add, edit or delete under `--protect`, including a new `conftest.py`, is `test_tampering` (E5);
   - AST syntax parse + `pytest -p no:cacheprovider` pass, re-run by the gate itself; optional `--holdout-tests` the worker never saw catch special-cased fixes;
   - Zero `.pyc`, `__pycache__/`, `.hypothesis/`, or `.pytest_cache/` residue;
   - Append one JSON row to `ledger/gpt_experience.jsonl` with `failure_modes` derived from the failed checks, `worker_claim`, `lesson` and `evidence`. A claimed PASS that the gate rejects is logged as `false_claim`.

## 3. Running Workers Concurrently

1. Write separate task contracts into an out-of-repo scratch directory and take one snapshot (`--snapshot-out`, `--protect`) before any worker starts.
2. Launch disjoint workers concurrently with short async wait (`WaitMsBeforeAsync=500`) while the lead agent writes prose or analysis directly. **Never poll background commands or subagents with `schedule` timers or shell `sleep` loops**: the host wakes the Lead automatically on completion; use only a single generous `NotificationTimeoutSeconds` (300–600s) as a stall guard. Repeated 25s–60s polling timers re-read the entire context for zero progress.
3. Run the automated acceptance gate on every finished worker output against the shared snapshot, passing the other workers' scopes as `--exclude`, and log the distilled lesson before integrating downstream work.

## 4. Review Aggregation (Independent Votes, Not Debate)

- Give each reviewer the artifact plus raw evidence (diff, logs, ledger rows, `run_meta.json`). Withhold the producer's verdict and summary; auditors adopt a stated conclusion even when it is wrong (E7).
- Two-phase blind review: the reviewer writes its own reading of what the evidence supports, then opens `claim.sealed` and reports the gap.
- Reviewers run in parallel and never see each other's reports. Do not run debate rounds; voting carries most of the gain and debate can suppress a correct minority (E8).
- The aggregator copies every blocking finding verbatim. One blocking finding that survives a mechanical recheck stops the freeze, whatever the other reviewers say.
- The model family that wrote an artifact never approves it (E9).

## 5. From Lessons to Rules

- A lesson becomes a candidate rule only with an id, a `failure_mode`, an evidence pointer and a count of recurrences. Track how often each rule helped or misfired (E4).
- Agents propose rule deltas; the researcher approves the merge into a SKILL.md. Agents never rewrite a whole SKILL.md, and self-written skills are not trusted without that review (E3).
- Retire a rule when newer evidence contradicts it or it has not fired across recent cards; record the retirement next to the rule's evidence.
- Before a SKILL.md change ships, run a small smoke comparison: same model and budget, one fresh context per task, old versus new skill files. A script checks literal anchors (numbers, citation keys, terms); a reader who sees anonymized outputs judges meaning. Claim no gain when the reader cannot tell the versions apart. A character count is not a token measurement. (Adapted from CCFA-Skills `evaluation/behavioral`, whose own smoke found no writing difference.)

## 6. Resuming After Compaction or Handoff

- Separate proposed, executed and verified. A plan is not a change, and a finished tool call is not a valid deliverable; check the artifact before trusting a completion statement (E6).
- A summary or task-state file is an index, not evidence. When it conflicts with the current instruction or a primary source, suspend that conclusion and the decisions built on it, and re-derive the facts from the source.
- Before repeating a side-effecting step (a training run, push, message or submission), check whether its result already exists. Resuming does not authorize a new external action.
- Match a late worker deliverable to the current goal and file versions. Reuse what still applies; refresh the rest instead of applying stale edits.

Sections 5–6 adapt CCFA-Skills (`ccf-common/references/continuity.md`, MIT) to this workflow.

## 7. Parallel Conversations on One Large Project

When multiple independent conversations work on the same large project simultaneously (for example, one running training cards while another drafts the manuscript or refactors an engine), keep them from colliding with five rules:

1. **Claim disjoint scope & hardware silently (`scripts/sessions.py`)**: Register each active conversation's write scope and hardware (`sessions.py claim <id> --task "..." --scope <paths> --resource <gpu:0>`) and release it when done. `experience_brief.py` automatically surfaces active sibling sessions and `⚠ CONFLICT` warnings every turn at 0 LLM tokens.
2. **Use a sibling `git worktree` for parallel code edits**: If two conversations edit code in the same repo, put the second conversation in a sibling `git worktree` instead of sharing one working tree; share one working tree only when write scopes are strictly disjoint (e.g., `latex/` vs. `src/`). Linked worktrees automatically share the main checkout's `.agents/sessions.json` board.
3. **Scoped commits only**: In a shared checkout, stage only your claimed paths (`git add <claimed_paths>`)—never `git add -A` or `git commit -a`. Keep shared logs (`STATUS.md`, `DECISIONS.md`, `ledger/*.jsonl`) append-only or single-owner.
4. **GPU mutual exclusion**: Before touching a local GPU, check `sessions.py check --resource gpu:0` alongside actual device occupancy; route secondary conversations to CPU or cloud GPUs when the local GPU is claimed.
5. **Cross-conversation memory**: Never assume another conversation's chat history. Pass facts through project files, `handoff.py` bundles, or `obelisk` search.

## 8. Running a Multi-Agent Swarm

When a Lead conversation spins up a swarm of workers on a large task, prevent runaway churn and context pollution with seven rules:

1. **Worker cap (`<=3–4` active workers)**: Use a swarm only for coverage, independent verification, or scale beyond one context; keep sequential reasoning, core narrative, and visual design inline in the Lead.
2. **Keep raw logs on disk, return a short summary**: Workers write full logs, diffs, and tables to disk and return only a compact structured gist (`<=12` lines: artifact paths, exit status, exact metrics/hashes, blockers). Never dump raw worker chatter to the researcher.
3. **Stop budgets and incremental verification**: Every worker brief sets an explicit stop budget (max tool/retry rounds; stop after 2 failed attempts instead of looping). Harvest and verify workers as each completes instead of blocking on one straggler; inspect age on `sessions.py` and intervene or cancel if stalled.
4. **Isolated worktrees & owner-scoped claims**: Authoring workers edit inside isolated `workspace:"share"` / `git worktree`s and register with `sessions.py claim <worker> --owner <lead> --scope <slice> --worktree <path>`, blocking sibling-worker and cross-conversation collisions while allowing the Lead to slice its own scope. Readers and verifiers stay read-only.
5. **Verify and land before cleanup**: Run deterministic verification (`accept_worker_deliverable.py` / tests / parity) and land each finished worker's branch one at a time BEFORE killing its worktree; release finished workers (or `sessions.py release <lead> --cascade` at wave end) so zombie workers and stale claims never accumulate.
6. **Explicit native `swarm` authorization, mid-run steering & completion teardown**: Only on four observable events—(a) explicit `/swarm` or multi-model consultation request, (b) before locking the main-text table metrics and baselines, (c) a formal rebuttal with `>=2` reviewer files, or (d) an assumption review after two consecutive sealed cards miss their threshold (never at `--freeze`, where `freeze_review.py` already runs)—this skill explicitly instructs calling `swarm` (`action="add"`): spawn read-only `reviewer-sim` (Claude Opus), fresh-context `premise-auditor` (Gemini), and `monitor` (pinned to the configured low-cost flash monitor model), alongside one parallel read-only `dispatch_gpt.py -m independent-reviewer -s read-only` call. Round 1 requires each worker to write its report to scratch before reading the board and post `@coordinator [done-r1]`; Round 2 allows only owners of challenged items to reply once (`<=100` words) with `file:line` evidence or withdraw. Mid-run researcher messages always preempt waiting: if the researcher speaks while workers are running or parked, forward any updated instruction with at most one `post_message`, reply directly to the researcher (surfacing open disagreements candidly), and end the turn without calling `swarm_wait` or killing active workers (ending the turn already parks the coordinator for reactive wakeup). Switch models via `swarm(action="model")` on 429, and call `swarm(action="kill")` on all workers and the monitor when the overall swarm task is complete.
7. **Zero-waste board & model-tier discipline**: Pin `monitor` and any mechanical/status verifier in the swarm to the configured low-cost flash monitor model (never inheriting a heavy reasoning model). Include four board rules in every worker brief: (a) `swarm_wait` already returns every message posted since `since` upon wakeup—never burn an extra turn calling `read_board` right after waking; (b) whenever posting and continuing to wait, call `post_message` and `swarm_wait` **together in the same turn** rather than parking in a separate follow-up turn; (c) the coordinator never calls `swarm_wait` when answering the researcher directly (ending the turn already parks it); and (d) never use `@all` unless reassigning every active worker.
