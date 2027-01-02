---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans before coding or committing GPU compute, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), computing FLOPs/latency (-> perf-ruler), or doing concise project-lead progress check-ins and cross-track prioritization (-> research-lead).
---

# Pre-Code Research Gate

State hypothesis, failure regime, and falsification line before GPU; keep `GOAL.md` clean. Run `rds status --ai`, `rds verify --json`, `rds review --mode code-audit`, `rds program`, `rds ask`/`swarm`, and `rds sync` silently (prompt only on `upgrade_reinit.requires_human`).

## Exploration vs. Paper Evidence

- **`solve` vs. `paper`**: In `solve`, falsify cheaply (`<= 10L` CPU counterexample, 1-seed probe, `Hypothesis`/Z3 via `rds formal --mode solve`, `sorry` ok) plus 1s shortcut check (`data_shortcut_probe.py`). In `paper`, require open benchmarks, matched baselines, val-only selection, `TABLE_PLAN.json`, paired 95% CIs, and 0 `sorry` (`--no-sorry`).
- **Cheap forks first**: Test `<= 15m` 0-GPU forks (`rds paper decide`) and reversible steps with rollback. Ask only on goal/sampling changes, `>= 15m` GPU runs, real tradeoffs, or `>= 2` stalls.
- **Prior art and stalls**: Run `rds frontier check`/`scan` (>14d stale) before new losses; log via `rds frontier add`. After two stalls, stop patching—run `rds zero-to-one`, `--mode method-audit` (`/unify`), or `--mode theory-audit` (`/lakatos`); check cross-domain assumption diffs before transfer.
- **Result labels (`rds program calibrate`)**: `confirmed`, `falsified`, `unproven` (never coerce to `falsified`), `out_of_domain`. Degraded runs (`--degraded-from`/`--degraded-fallback`) never confirm/falsify; flag `--unmatched-stabilizers` and split `mechanism_isolation` vs `system_integration`.

## Execution, State, and Ownership

1. **Runs & handoffs**: `rds program run exec` (`SEALED->ACTIVE->TERMINAL`, TTL leases, eval SHA-256; `< 5m` CPU probes bypass). Log `rds program evolve`; pack/verify handoffs (`rds handoff pack`/`verify`, `handoff-check`).
2. **Goals & compute**: `rds program split` on stalls/`falsified`, `rds program align` (`PROXY_DRIFT`; `>= 2` falsified -> propose goal revision, don't shrink `GOAL.md`), `rds efficiency` (`<= 3x` roofline, `>= 15m`), `torch_guard.py`, `scratch <= 5 GB`.
3. **Graph-default & ownership**: Record claims/assumptions/dead ends/decisions/pivots via `rds memory graph record` (`.rds/context_graph/`) instead of `.md` scratch notes (Markdown only for `.tex`, `README.md`, requested docs); keep `NOTEBOOK.md` (`<= 40L`), `.rds/state.json`, `obelisk --no-refresh`. Own `reference/`, `engine/` ([Verification](references/formal-verification-pyramid.md)), `eval/`, prose, figures, LaTeX; delegate `> 20L` via `dispatch_gpt.py` / `rds swarm` ([Parallel](references/multi-agent-parallel-playbook.md) §5).

## Read on Demand

- [Taste](references/scientific-taste.md) · [Theory](references/theory-construction.md) · [Systems](references/systems-toolkit.md) · [Parallel](references/multi-agent-parallel-playbook.md) · [Handoff](references/handoff-archive.md) · [Verification](references/formal-verification-pyramid.md) · [Workflow](references/workflow-evolution-rules.md)
