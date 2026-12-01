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
  - **Before launching Stage-2 multi-seed runs**, draft and freeze the **complete main-text table skeleton (`Table 1..N` rows, columns, baseline families, wall-clock `ms`, and eval-script observation windows)** and clear it with a read-only `independent-reviewer` so missing comparable baselines are caught before compute is spent.
  - Only after Stage 1 passes and the table skeleton is locked: expand to **3 seeds** (`0, 1, 2`), compute/depth-matched wide controls, donor/prefix ablations, and independent CPU audit recomputation.
