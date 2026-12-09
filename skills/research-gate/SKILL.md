---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans BEFORE coding or burning GPU, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), computing FLOPs/latency (-> perf-ruler), or doing plain-language project-lead progress check-ins and cross-track prioritization (-> research-lead).
---

# Pre-code research gate

Clarify the hypothesis, error regime, and falsification threshold before spending GPU hours. Keep `GOAL.md` pure (scientific north star + ultimate falsification, **no workflow gates**). **AI-first tool belt (Core 5 verbs):** invoke `rds status --ai`, `rds verify --json`, `rds review --mode code-audit`, `rds program`, and `rds ask`/`flow` silently; surface only plain-language findings and choices—never ask the researcher to type commands. Safe minor RDS updates auto-apply silently on `rds sync` / hooks; only prompt the researcher once when `upgrade_reinit.requires_human` is true (major upgrade or missing guardrails).

## Epistemological Split (`solve` vs. `paper`) & Four-State Calibration

- **Internal discovery (`solve`)**: Falsify fast via a `<=10`-line counterexample, 1-seed causal probe, `Hypothesis` invariant, Z3 `unsat` bound, or 0-GPU Proofline floor (`rds formal --mode solve`). Before training on any new synthetic/toy benchmark, run a 1-second CPU trivial-shortcut ceiling check (guess-start, zero-out-degree, 1-hop copy accuracy) so leaky tasks never burn GPU. Skip peer-review ceremony; `sorry` allowed on deferred lemmas.
- **Peer persuasion (`paper`)**: Require open benchmarks, matched-recipe baselines, validation-only selection (`Stage 1`), locked `TABLE_PLAN.json`, paired 95% CIs (`Stage 2`), and zero `sorry` (`rds formal --mode paper`).
- **Four-state outcomes (never conflate `unproven` with `falsified`)**: Map observations via non-blocking `rds program calibrate` into `confirmed`, `falsified`, `unproven` (`untested`/`underpowered` -> run minimal diagnostic probe, never kill the route), or `out_of_domain` (boundary finding -> switch benchmark). Reserve Exit-1 hard interlocks for contamination only (data/causal leaks, numerical parity, sealed pre-run `run_spec`, final paper compile/`--no-sorry`).

## Three Live Loops & Project Modes (`probe` / `paper` / `program`)

1. **GOAL / Stall Decomposition (`rds program split` / `rds flow split`)**: Split `GOAL.md` (cold start) or any stalled/`falsified` leaf via 3-angle read-only parallel audit (mechanism, boundary/confounder, rival) into a mergeable `split_proposal.json`. Replace manual markdown experiment cards on new runs with atomic `rds program seal-run --eval-file <eval.py>` (`run_spec.sealed.json` + `eval_hash` + SHA-256); legacy `cards/` remain read-only.
2. **Proofline 3x Efficiency Loop, Measured Bench & Local Hardware/Storage Guardrails (`rds efficiency` / `rds resources --bench`)**: For runs `>=15 min`, compare smoke step time vs. zero-GPU Proofline `T_stage_train` (and optional `stage_timer` for data/CPU stages); if `>3x` (without `--external-bottleneck`), optimize first (`host_sync_ops`/DataLoader -> vectorize/`B_free`/`torch.compile` -> `engine/`). On local machines, auto-probe hardware & disks (`rds resources`): cap CPU (<=50% threads, >=4 cores free, `BELOW_NORMAL`), cap GPU VRAM (`0.50`, >=4–6 GB free against Windows WDDM stalls via `torch_guard.py`), and keep OS-drive agent `scratch <=5 GB` (zero `.pt/.npz/.tar` blobs; hot weights on non-system SSD, cold archives on HDD/bulk drive).
3. **Paired Knob Deletion, Selection Confirmation & Code Audit**: Judge every deleted hyperparameter/component by the **paired difference 95% CI** (same items & seeds, never overlapping bar CIs), confirm any headline picked from a sweep once on held-out data or fresh seeds, and run `rds review --mode code-audit --code <dir> [--with-paper]` before freezing results. Check `reference/`, `engine/`, `eval/`, `NOTEBOOK.md` (`<=40` lines), `rds kb`, `rds taste`, and `obelisk` before coding; show **Model + Training + Inference** Mermaid diagrams on redesigns ([Handoff and archive](references/handoff-archive.md)); upgrade legacy projects via `rds migrate`.

## Role Ownership & Deterministic Gates

- **Lead model owns directly**: `reference/`, per-device `engine/` kernels (6-step 0-GPU-first loop in [Verification levels](references/formal-verification-pyramid.md)), `eval/` entry points, prose (`paper-write`), figures (`paper-figure-craft`), and LaTeX (`latex-typeset`).
- **Delegate to `engineering-worker` & `independent-reviewer`**: Delegate `>20`-line scripts, baselines, ablations, tests, and packaging to `scripts/dispatch_gpt.py` (or `rds ask` / `codexhost delegate`); use `swarm` only on the 4 closed events in [Parallel playbook](references/multi-agent-parallel-playbook.md) §5; never poll background tasks.
- **Unified gates (`skills/research-gate/scripts/`)**: `formal_check.py` (4-layer + 3x efficiency), `program.py` (`check`, `rollup`, `split`, `seal-run`, `calibrate`, `freeze`, `verify`, `prior-art`), `data_shortcut_probe.py` (`rds probe`), `torch_guard.py`, `symbolic_checks.py`, `accept_worker_deliverable.py`, plus `scripts/doctor.py --retro` & `scripts/rds_migrate.py`.

## Read on demand

- [Scientific Taste Constitution](references/scientific-taste.md) · [Parallel playbook](references/multi-agent-parallel-playbook.md) · [Handoff and archive](references/handoff-archive.md) · [Verification levels](references/formal-verification-pyramid.md) · [Workflow modification rules](references/workflow-evolution-rules.md)
