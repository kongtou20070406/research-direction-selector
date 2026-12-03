# Pre-Experiment Baseline Check and Two-Stage Runs

Check baseline comparability, metric symmetry, and table structure before spending GPU hours.

## 1. Five Questions Before Launching GPU Runs

Before writing training scripts or spending GPU hours, run a read-only `independent-reviewer` (`-s read-only`) check on these 5 questions against the planned experiment matrix:

1. **Standard Full-Schedule Benchmark?** Are we evaluating on the community-accepted standard dataset + full training protocol (not a diagnostic toy or truncated short schedule)?
2. **Direct Published Alignment (`Table 1..N`)?** Can every planned main table place our numbers side-by-side against matched-supervision and published SOTA rows without reinterpreting metrics or eval observation windows?
3. **Matched Supervision and Compute?** Across `Table 1..N`, does the proposed method establish a clear win against **same-supervision peers** at matched cumulative compute/depth (`E[T]`) and end-to-end wall-clock latency (`ms`), plus real-environment zero-action baselines (with small incremental deltas tucked into ablations)?
4. **Claims Bounded by Evidence?** Does the title, abstract, and contribution list claim *strictly what the planned tables directly prove*—using standard community terminology (`world-model-venue-lexicon.md`) with zero jargon inflation?
5. **Clear Figure 1 and Direct Prose?** Does Figure 1 show clearly how the mechanism differs from the baseline, and is the accompanying text written in short one-idea sentences?

## 2. Single-Seed Screening Before Multi-Seed Runs

Run a single-seed screen before committing multi-seed GPU budgets:

- **Stage 1 (single-seed screen)**:
  - Run **1 deterministic seed** (e.g. `seed 42` or official repo `seed 0`).
  - Match official preprocessing / frozen visual features / public benchmark protocol so published SOTA rows are copied cleanly for reference; locally train **only** our candidate method + **1 parameter-matched `T=1` control** (plus $\lambda=0$ ablation when isolating loss terms).
  - Require pre-registered Stage-1 pass criteria (plus `perf-ruler v2` Z3 formal speed-limit pre-check if latency/throughput is a core claim) before escalating.
- **Stage 2 (lock main-table layout, then run multiple seeds)**:
  - **Before launching Stage-2 multi-seed runs**, draft and freeze the **complete main-text table skeleton (`Table 1..N` rows, columns, baseline families, wall-clock `ms`, and eval-script observation windows)** and clear it with a read-only `independent-reviewer` so missing comparable baselines are caught before compute is spent. Enforce mechanically via `python skills/research-gate/scripts/data_shortcut_probe.py --check-table-plan <card_or_TABLE_PLAN.md>` or `colab_hub.py submit --stage stage2 --table-plan <path>` (`explore` and `stage1` stay exempt).
  - Only after Stage 1 passes and the table skeleton is locked: expand to **3 seeds** (`0, 1, 2`), compute/depth-matched wide controls, donor/prefix ablations, and independent CPU audit recomputation.

## 3. External Result Citation Tiers & Local GPU Timing Gate

- **Tier 1 (direct same-protocol citation):** Published numbers sharing identical dataset split, observation window, and metric may be quoted directly with a citation marker (`†`).
- **Tier 2 (background reference only):** Same environment with different metrics or splits belongs in background comparison only, never bolded head-to-head.
- **Tier 3 (local matched rerun required):** Key control protocols and headline comparisons must be retrained locally with matched recipe across 3 seeds.
- **Idle local GPU rule:** Before collecting any local latency/throughput benchmark, verify via `nvidia-smi` (or `colab_hub.py --gpus LOCAL`) that utilization `<= 5%` and no background training occupies VRAM.

## 4. L0 / L0.5 Semantic Invariants Before GPU Launch

Verify deterministically on CPU before spending GPU hours:
1. **Causal blindness:** Inject `NaN` into future actions/tokens (`> t`) and assert outputs at step `<= t` stay identical (`∂ŷ_t / ∂a_{>t} == 0`).
2. **Prime-dimension & cross-sample isolation:** Run non-power-of-two batch/channel shapes and perturb sample `i` to assert sample `j != i` outputs are bitwise unchanged.
3. **Evaluation purity & zero step-clock:** Assert eval code never calls `backward()` or `optimizer.step()`, and scan model state dicts / forward signatures for hidden step-index embeddings when testing weight-shared recurrence.
4. **Non-degenerate parity & anti-tautology:** Pair forward+backward numerical parity (`torch_guard.assert_numerical_parity(min_signal=1e-3)`) with at least one negative mutant test that breaks the target invariant and confirms the test fails.

## 5. Optional Blind Reviewer #2 Attack Template

Use when auditing a completed multi-arm table without biasing the reviewer with narrative conclusions:

```text
Role: Reviewer #2 (read-only). Identify the sharpest ways this data could mislead a reader; skip praise and generic "run more experiments" advice.
[Goal] {external downstream task & primary metric}
[Preregistered bar] {sealed threshold}
[Arms] A/B/C (anonymized) + recipe diff table {params | steps | batch | lr | precision | seeds | schedule}
[Raw metrics] {per-arm metrics with N, 95% paired CI, and worst-case slice}
[Last 5 runs] {id | one-line change | primary delta}
Step 1 (blind read): From numbers alone, state which arm actually wins on external metrics.
Step 2 (attack): Check (1) undeclared recipe confounds, (2) proxy vs downstream metric, (3) delta vs seed/CI noise, (4) incremental polishing without mechanism gain, (5) plain-language essence after stripping method names.
Return strict JSON:
{"blind_conclusion": "...", "verdict": "SUPPORTED|CONFOUNDED|PROXY_ONLY|UNDERPOWERED|REFRAME",
 "objections": [{"issue": "...", "kill_exp": "<=30min concrete test", "kills_claim_if": "numeric threshold"}],
 "plain_essence": "one sentence"}
```
