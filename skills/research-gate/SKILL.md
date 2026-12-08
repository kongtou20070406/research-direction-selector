---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans BEFORE coding or burning GPU, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), or computing FLOPs/latency (-> perf-ruler).
---

# Pre-code research gate

Clarify the hypothesis, bottleneck ceiling, and falsification threshold before spending GPU hours. Project-specific constraints live in `GOAL.md`, `NOTEBOOK.md`, or `.agents/brief.json`. **AI-first tool belt:** invoke `scripts/rds_cli.py` (`status --ai`, `formal`, `kb`, `session`, `handoff`) silently in the background and present only plain-language findings, counterexamples, and decision options — never ask the researcher to type commands.

## Epistemological Split: `solve` vs. `paper`

- **Internal discovery (`solve`)**: Falsify the mechanism as fast as possible via a `<=10`-line counterexample, 1-seed controlled causal probe, `Hypothesis` invariant, Z3 `unsat` bound, or 0-GPU `Proofline` floor (`skills/research-gate/scripts/formal_check.py --mode solve`). Skip peer-review ceremony (`TABLE_PLAN`, multi-seed sweeps, Stage-2 OOF gates); `sorry` is allowed on deferred lemmas.
- **Peer persuasion (`paper`)**: Require open benchmarks, matched-recipe baselines, validation-only selection (`Stage 1`), locked main-table skeletons (`TABLE_PLAN.json` declaring precision/seeds), paired 95% CIs (`Stage 2`), and zero `sorry`/unverified axioms (`skills/research-gate/scripts/formal_check.py --mode paper`). State cross-zero CIs plainly as null.

## Project Modes (`scripts/bootstrap.py --init-project`)

- **`probe`**: Fast native-PyTorch validation of a single intuition (`solve` mode).
- **`paper`**: Single-manuscript setup (`.agents/brief.json` + `paper_gate.json`).
- **`program`**: Long-horizon proposition tree in `program.json`, `NOTEBOOK.md`, and knowledge registries.

## Positive Workflow Guidance

1. **Prior art, reuse & decomposition**:
   - Check prior art (`skills/research-gate/scripts/program.py prior-art`), `reference/`, `engine/`, `eval/`, `BELIEFS.md`/`NOTEBOOK.md` (`<=40` lines), and `obelisk` before coding. Reuse or parameterize existing modules; confirm before dropping verified load-bearing components or changing data sampling.
   - Query and update JSONL knowledge registries via `skills/research-gate/scripts/knowledge.py` (`search`, `add`, `check`); keep scientific priors grounded in [Scientific Taste Constitution](references/scientific-taste.md) (`rds taste`).
   - For route changes, state active invariant, removable premise, and cheapest 5-minute CPU falsifier. Before locking main tables, prefer bidirectional causal controls (both eliminating and inducing the target effect) and a knob-deletion pass (drop extra hyperparameters/modules whose gain falls within noise). When stalled (`>=2` low-gain runs), run `skills/research-gate/scripts/program.py decompose` and fan out 3 read-only `independent-reviewer` probes.
2. **White-box clarity & plain reporting**: Keep core models in minimal native PyTorch under `reference/` (1–2 equations). On redesigns, after `>=2` tweaks, or on handoffs, present a **Model + Training + Inference** Mermaid diagram (shapes + stopgrad boundaries) per [Handoff and archive](references/handoff-archive.md). Report paired 95% CIs, metric directions (`↑`/`↓`), baselines, and worst slices.
3. **Role ownership & kernel precheck**:
   - **Lead model owns directly**: `reference/`, per-device kernels in `engine/`, `eval/` entry points, prose (`paper-write`), figures (`paper-figure-craft`), and LaTeX (`latex-typeset`). Before landing `engine/` kernels, run the 6-step 0-GPU-first loop and follow the claim boundary in [Verification levels](references/formal-verification-pyramid.md).
   - **Delegate to `engineering-worker` & `independent-reviewer`**: Delegate `>20`-line scripts, baselines, ablations, tests, and packaging to `scripts/dispatch_gpt.py` (or `--session-begin`/`--session-accept` + `codexhost delegate`; trivial `<=20`-line flag tweaks may stay inline); verify paper/baseline parity before changing default precision (`FP32`/`TF32`/`BF16`), sampling, or resume contracts; use `swarm` only on the 4 closed events in [Parallel playbook](references/multi-agent-parallel-playbook.md) §5, use a lightweight model tier for read-only retrieval subagents, and never poll background tasks.

## Deterministic & Formal Gates

- **Core methodology (`skills/research-gate/scripts/`)**:
  - `formal_check.py`: 4-layer gate (`--mode solve|paper`, `--py-module`, `--z3-check`, `--lean`, `--code-ref`, `--strict`, `--hardware`).
  - `program.py`: proposition ladder (`check`, `decompose`, `freeze`, `verify`, `prior-art`).
  - `data_shortcut_probe.py`: RL trajectory shortcut probe (`--train`/`--eval`), tuning-stall check (`--check-stall-history`), Stage-2 OOF & `TABLE_PLAN` gate (`--check-oof-gap`, `--check-table-plan`, `--dtype`).
  - `torch_guard.py`, `symbolic_checks.py`, `accept_worker_deliverable.py`: parity/smoke, Lean/Z3/AST, and worker scope/residue verification.
- **Cross-skill & unified local ops**: repo-root `scripts/` (`bootstrap.py`, `dispatch_gpt.py`, `sessions.py`, `doctor.py`, `rds_taste.py`); unified single-page local hub (`extras/ops/research_hub.py`) & GPU hub (`extras/ops/colab_hub.py`).

## Read on demand

- [Scientific Taste Constitution](references/scientific-taste.md) · [Parallel playbook](references/multi-agent-parallel-playbook.md) · [Handoff and archive](references/handoff-archive.md) · [Verification levels](references/formal-verification-pyramid.md) · [Workflow modification rules](references/workflow-evolution-rules.md)
