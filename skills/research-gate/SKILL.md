---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans BEFORE coding or burning GPU, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), or computing FLOPs/latency (-> perf-ruler).
---

# Pre-code research gate

Clarify the hypothesis, bottleneck ceiling, and falsification threshold before spending GPU hours. Keep normal thinking concise and mechanism-first; let deterministic gates handle mechanical enforcement instead of bloating prompts. Project-specific constraints live in `GOAL.md`, `NOTEBOOK.md`, or `.agents/brief.json`.

## Modes (`scripts/bootstrap.py --init-project`)

- **Probe (`probe`)**: Fast native-PyTorch validation of a crisp intuition.
- **Paper (`paper`)**: Single-manuscript setup (`.agents/brief.json` + `paper_gate.json`, zero glue scripts).
- **Program (`program`)**: Long-horizon inquiry tracked in `program.json`, `NOTEBOOK.md`, and knowledge registries.

## Positive Workflow Guidance

1. **Prior art, reuse & bottleneck diagnosis**: Search prior art (`scripts/prior_art_check.py`, `scripts/knowledge.py`), `reference/`, `engine/`, `eval/`, `NOTEBOOK.md` (`<=40` lines, updated in place), and `obelisk` before coding—reuse or parameterize existing modules. Confirm before dropping verified load-bearing components or changing data-sampling policies. For open-ended route changes, state in 3 sentences: active invariant, removable premise, and cheapest 5-minute falsification test.
2. **White-box clarity & plain reporting**: Keep core models in minimal native PyTorch under `reference/` (1–2 clear forward equations, plain tensor names). On redesigns, after `>=2` tweaks, or on handoffs, show a **Model + Training + Inference** Mermaid diagram (shapes + stopgrad boundaries) with plain walkthrough per [Handoff and archive](references/handoff-archive.md). Report paired 95% CIs, metric directions (`↑`/`↓`), zero-action/0-step baselines, and worst slices plainly.
3. **Clear role ownership**:
   - **Lead model owns directly**: `reference/`, per-device kernels in `engine/` (only after `perf-ruler` shows real headroom; requires parity + `>=1.15x` speedup + read-only `independent-reviewer` check), `eval/` entry points, prose (`paper-write`), figures (`paper-figure-craft`), and LaTeX layout (`latex-typeset`).
   - **Delegate to `engineering-worker`** (baselines, ablations, scripts, tests, `scratch/` dual-write parity copies, read-only audits): use `scripts/dispatch_gpt.py` (single-pass) or `--session-begin/--session-accept` + `codexhost delegate` (multi-turn); details in [Parallel playbook](references/multi-agent-parallel-playbook.md).
   - **Swarm & subagents**: Call `swarm` only on the 4 closed events in [Parallel playbook](references/multi-agent-parallel-playbook.md) §8. Keep active workers alive on mid-run user replies (reply directly with at most one message; no `swarm_wait`). Use `Model="flash"` for read-only retrieval/log subagents and never poll background tasks.
4. **Formal runs vs. free exploration**: CPU diagnostics and bug fixes run freely without cards. Ledger/paper numbers require sealed hypothesis, matched-recipe baselines, validation-only tuning, 1-seed screening (`Stage 1`), locked main-table skeleton (`Table 1..N`), then 3-seed FP32 (`Stage 2`; [Reviewer precheck](references/reviewer-precheck-gate.md)).

## Deterministic Gates (Run at Execution Points)

- **Data, OOF, stall & Stage-2 table gate**: `scripts/data_shortcut_probe.py` — checks closed-loop action shortcuts (`--train`/`--eval`), Stage-2 in-sample cache leaks (`--check-oof-gap`), low-gain tuning stalls (`--check-stall-history`), and Stage-2 main-table alignment (`--check-table-plan <card_or_md>`, also enforced by `colab_hub.py submit --stage stage2 --table-plan ...`; `explore`/`stage1` exempt).
- **PyTorch & parity gate**: `scripts/torch_guard.py` — synthetic 1-step forward+backward smoke, `reference/` vs `engine/` parity (`min_signal=1e-3`), CUDA Graph safety.
- **GPU hub & project patches**: `scripts/colab_hub.py` + `scripts/colab_runner.sh` — unified local + Colab queueing (`G4`, `--high-mem`, `--extra-pack`, `--setup-cmd`, `--after`, `--then-eval`, `warm`, `estimate`). Put genuine single-project workflow gaps in `<project>/.agents/patches/` with a `# @rds-patch project=... id=... date=... reason=... promote_if=...` header per [Workflow modification rules](references/workflow-evolution-rules.md).
- **Worker acceptance & sessions**: `scripts/accept_worker_deliverable.py` (scope, protected SHAs, AST quality, parallel wrapper check) + `scripts/sessions.py` (parallel write-scope claims).

## Read on demand

- [GPU & runner ops](references/gpu-and-runner-ops.md) · [Parallel playbook](references/multi-agent-parallel-playbook.md) · [Reviewer precheck](references/reviewer-precheck-gate.md)
- [Research program](references/research-program.md) · [Handoff and archive](references/handoff-archive.md) · [Verification levels](references/formal-verification-pyramid.md) · [Workflow modification rules](references/workflow-evolution-rules.md) · [Evidence ledger](references/agent-workflow-evidence.md)
