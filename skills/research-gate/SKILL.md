---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans before coding or committing GPU compute, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), computing FLOPs/latency (-> perf-ruler), or doing concise project-lead progress check-ins and cross-track prioritization (-> research-lead).
---

# Pre-Code Research Gate

Define hypothesis, error regime, and falsification threshold before compute. Keep `GOAL.md` gate-free. Run `rds status --ai`, `rds verify --json`, `rds review --mode code-audit`, `rds program`, `rds ask`/`swarm`, and `rds sync` silently (prompt only on `upgrade_reinit.requires_human`).

## Epistemic Split & Calibration

- **`solve` vs `paper`**: In `solve`, falsify early (`<=10`L counterexample, 1-seed probe, `Hypothesis`, Z3 `unsat`, 0-GPU Proofline via `rds formal --mode solve`; `sorry` ok) and run a 1-second CPU trivial-shortcut ceiling check (`data_shortcut_probe.py`). In `paper`, require open benchmarks, matched baselines, val-only selection, `TABLE_PLAN.json`, paired 95% CIs, zero `sorry`.
- **Decision agency (`rds paper decide`)**: Probe `<=15m` 0-GPU forks first and execute reversible dominating steps with a rollback line (ban strawman A/B; escalate only goal/sampling, `>=15m` GPU, or `>=2` stalls).
- **Method/theory audits**: `--mode method-audit` (`/unify`) cuts patchwork switches; `--mode theory-audit` (`/lakatos`) elevates objects.
- **Anti-reinvention**: `rds frontier check`/`scan` (`>14d` stale) before new designs/losses; note delta vs 2–3 papers; log via `rds frontier add`.
- **4-state calibration (`rds program calibrate`)**: `confirmed`, `falsified`, `unproven` (never `falsified`), `out_of_domain`. Exit-1 locks: contamination, parity, seal/eval integrity, leases, `--no-sorry`/compile.
- **Fidelity**: Degraded runs (`--degraded-from`/`--degraded-fallback`) cannot confirm/falsify; `--unmatched-stabilizers` confounds attribution; split `mechanism_isolation` vs `system_integration`.

## Runtime, North Star & Ownership

1. **Runtime**: `rds program run exec` (3-state `SEALED->ACTIVE->TERMINAL`, TTL lease, eval SHA-256; `<5m` CPU probes bypass); log `rds program evolve` & `handoff-check`.
2. **North star & compute**: `rds program split` on stalls/`falsified`; `rds program align` (`PROXY_DRIFT`; `>=2` falsified -> human `REVISE_GOAL_PROPOSAL`, never shrink `GOAL.md`); check `<=3x` Proofline (`rds efficiency`, `>=15m`), `torch_guard.py`, `scratch <=5 GB`.
3. **Ownership**: Judge cuts by paired 95% CI, check `NOTEBOOK.md` (`<=40L`) & `obelisk`, draw Mermaid data-flow on redesigns. Lead owns `reference/`, `engine/` kernels ([Verification](references/formal-verification-pyramid.md)), `eval/`, prose/figures/LaTeX; delegate `>20`L scripts via `dispatch_gpt.py`; `swarm` per [Parallel](references/multi-agent-parallel-playbook.md) §5; zero polling.

## Read on Demand

- [Taste](references/scientific-taste.md) · [Theory](references/theory-construction.md) · [Systems](references/systems-toolkit.md) · [Parallel](references/multi-agent-parallel-playbook.md) · [Handoff](references/handoff-archive.md) · [Verification](references/formal-verification-pyramid.md) · [Workflow](references/workflow-evolution-rules.md)
