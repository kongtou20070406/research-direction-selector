---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans before coding or committing GPU compute, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), computing FLOPs/latency (-> perf-ruler), or doing concise project-lead progress check-ins and cross-track prioritization (-> research-lead).
---

# Pre-Code Research Gate

Define hypothesis, error regime, and falsification threshold before GPU compute. Keep `GOAL.md` scientific (no workflow gates). Run `rds status --ai`, `rds verify --json`, `rds review --mode code-audit`, `rds program`, `rds ask`/`flow`, and `rds sync` silently (prompt only on `upgrade_reinit.requires_human`).

## Epistemic Split & 4-State Calibration

- **`solve` vs. `paper`**: In `solve`, falsify early (`<=10`-line counterexample, 1-seed probe, `Hypothesis`, Z3 `unsat`, 0-GPU Proofline via `rds formal --mode solve`; `sorry` allowed on deferred lemmas) and run a 1-second CPU trivial-shortcut ceiling check (`data_shortcut_probe.py`) on new synthetic tasks. In `paper`, require open benchmarks, matched baselines, validation-only selection, `TABLE_PLAN.json`, paired 95% CIs, and zero `sorry`.
- **Anti-reinvention**: Run `rds frontier check`/`scan` (`>14d` stale) before proposing architectures/losses/benchmarks, state delta vs. 2–3 recent papers, reuse scripts (`rds kb`/`rds timeline`), log papers via `rds frontier add`.
- **4-state calibration (`rds program calibrate`)**: Map to `confirmed`, `falsified`, `unproven` (never conflate with `falsified`), or `out_of_domain`. Reserve Exit-1 locks for contamination, parity, sealed `run_spec`, and `--no-sorry`/compile.
- **Fidelity & confounders**: Degraded runs (`--degraded-from`/`--degraded-fallback`) cannot confirm/falsify their target; `--unmatched-stabilizers` confounds attribution; separate `mechanism_isolation` and `system_integration` propositions pending independent integration.

## Execution, Resources & Ownership

1. **North star**: `rds program split` on stalls/`falsified` leaves; `rds program seal-run` on new runs; `rds program align` (`PROXY_DRIFT`; `>=2` falsified siblings -> human-approved `REVISE_GOAL_PROPOSAL`, never shrink `GOAL.md`).
2. **Compute & storage**: `rds resources preflight --reserve --json` before GPU/heavy-CPU runs; check `<=3x` Proofline floor (`rds efficiency`) for `>=15m` runs; enforce `torch_guard.py` caps and `scratch <=5 GB`.
3. **Attribution & ownership**: Judge deletions by paired 95% CI, confirm sweeps on held-out/fresh seeds, check `NOTEBOOK.md` (`<=40L`) & `obelisk`, draw Mermaid data-flow diagrams on redesigns. Lead owns `reference/`, `engine/` kernels ([Verification](references/formal-verification-pyramid.md)), `eval/`, prose, figures, LaTeX; delegate `>20`-line scripts/tests via `dispatch_gpt.py`; `swarm` per [Parallel playbook](references/multi-agent-parallel-playbook.md) §5; never poll tasks.

## Read on Demand

- [Scientific Taste](references/scientific-taste.md) · [Theory](references/theory-construction.md) · [Parallel playbook](references/multi-agent-parallel-playbook.md) · [Handoff](references/handoff-archive.md) · [Verification](references/formal-verification-pyramid.md) · [Workflow rules](references/workflow-evolution-rules.md)
