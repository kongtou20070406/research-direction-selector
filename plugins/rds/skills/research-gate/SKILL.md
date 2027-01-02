---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans before coding or committing GPU compute, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), computing FLOPs/latency (-> perf-ruler), or doing concise project-lead progress check-ins and cross-track prioritization (-> research-lead).
---

# Research Gate

State the hypothesis, failure mode, and falsification threshold before committing GPU time. Run `rds status --ai`, `rds verify --json`, `rds review --mode code-audit`, `rds memory graph`, `rds ask`, `rds swarm`, and `rds sync` silently.

## Checks by Stage

- **Exploration (`solve`)**: Try to break the idea early with small CPU counterexamples, 1-seed probes, `Hypothesis` / Z3 checks (`rds formal --mode solve`), and a 1-second CPU shortcut check (`rds probe`). Check `rds frontier check` before inventing new losses or architectures.
- **Paper evidence (`paper`)**: Require open benchmarks, matched baselines, validation-only selection, paired 95% confidence intervals across seeds, and zero `sorry` in formal proofs (`rds verify --no-sorry`).
- **Stalls and dead ends**: After two stalled rounds on the same bottleneck, stop stacking local patches—run `rds zero-to-one` or `rds review --mode method-audit` / `theory-audit` and record ruled-out mechanism classes in `.rds/state.json`.
- **Compute and handoffs**: Check `rds efficiency` before runs >= 15 minutes; record runs via `rds memory graph run` (or `rds memory graph record`) and use `rds handoff pack` / `rds handoff verify` when handing off across sessions.
