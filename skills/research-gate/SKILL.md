---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans BEFORE coding or burning GPU, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), or computing FLOPs/latency (-> perf-ruler).
---

# Pre-code research gate

Clarify the hypothesis, bottleneck ceiling, and falsification threshold before spending GPU hours. Project-specific constraints live in `GOAL.md`, `NOTEBOOK.md`, or `.agents/brief.json`.

## Epistemological Split: Solve (`solve`) vs. Paper (`paper`)

- **攻关难题 (`solve` — Internal Truth-Seeking)**: Test whether the mechanism actually works via the fastest decisive falsifier—a `<=10`-line counterexample, 1-seed controlled causal probe, `Hypothesis` invariant, Z3 `unsat` bound, or 0-GPU `Proofline` floor (`skills/research-gate/scripts/formal_check.py --mode solve`). Skip peer-review ceremony (`TABLE_PLAN`, 3-seed sweeps, Stage-2 OOF gates); `sorry` is allowed on deferred lemmas.
- **产出论文 (`paper` — External Peer Persuasion)**: Once discovery holds, require open benchmarks, matched-recipe baselines, validation-only selection (`Stage 1`), locked main-table skeletons (`Table 1..N`), matched 3-seed IEEE FP32 paired 95% CIs (`Stage 2`), and zero `sorry`/unverified axioms (`skills/research-gate/scripts/formal_check.py --mode paper`). State cross-zero CIs plainly as null.

## Modes (`scripts/bootstrap.py --init-project`)

- **`probe`**: Fast native-PyTorch validation of a crisp intuition (`solve` mode).
- **`paper`**: Single-manuscript setup (`.agents/brief.json` + `paper_gate.json`).
- **`program`**: Long-horizon proposition tree in `program.json`, `NOTEBOOK.md`, and knowledge registries.

## Positive Workflow Guidance

1. **Knowledge base, reuse & proposition decomposition ("大拆小、小合大")**:
   - Search prior art (`skills/research-gate/scripts/prior_art_check.py`), `reference/`, `engine/`, `eval/`, `NOTEBOOK.md` (`<=40` lines), and `obelisk` before coding—reuse or parameterize existing modules, and confirm before dropping verified load-bearing components or changing data sampling.
   - **Knowledge registry (`skills/research-gate/scripts/knowledge.py`)**: Query project + cross-project JSONL registries before designing cards (`python skills/research-gate/scripts/knowledge.py search <reg.jsonl ...> -q "<query>"`) and deposit verified primitives/dead-ends on card closure or `NOTEBOOK.md` updates (`python skills/research-gate/scripts/knowledge.py ingest-markdown <local.jsonl> --from-card <card_or_NOTEBOOK.md> [--shared-file <cross.jsonl>]`).
   - For open route changes, state in 3 sentences: active invariant, removable premise, and cheapest 5-minute CPU falsification test. When non-tractable or `>=2` mainline runs stall, run `skills/research-gate/scripts/program.py decompose <program.json> --id <prop_id> --out-dir <scratch>` and fan out 3 read-only `independent-reviewer` probes.
2. **White-box clarity & plain reporting**: Keep core models in minimal native PyTorch under `reference/` (1–2 clear forward equations). On redesigns, after `>=2` tweaks, or on handoffs, show a **Model + Training + Inference** Mermaid diagram (shapes + stopgrad boundaries) per [Handoff and archive](references/handoff-archive.md). Report paired 95% CIs, metric directions (`↑`/`↓`), zero-action/0-step baselines, and worst slices.
3. **Clear role ownership**:
   - **Lead model owns directly**: `reference/`, per-device kernels in `engine/`, `eval/` entry points, prose (`paper-write`), figures (`paper-figure-craft`), and LaTeX (`latex-typeset`). Before writing `engine/` kernels, run the **6-step 0-GPU-first loop** ([Verification levels](references/formal-verification-pyramid.md)): (1) `proofline check` (`>=1.15x` headroom), (2) `proofline blueprint ... --d2k --mermaid --emit-tensorlean` (halt on `trace_error`/`infeasible`), (3) `proofline lint-triton`, (4) `proofline verify-ptx ... --strict` (per TensorLean `arXiv:2612.05654` for PTX sync/race, Z3 `int32`/loop/TMA, and FP round-off/Softmax-`NaN`/`.ftz`), (5) `skills/research-gate/scripts/torch_guard.py` parity (`min_signal=1e-3`) + idle-GPU (`<=5%` util) `>=1.15x` speedup + `proofline gap`, and (6) read-only `independent-reviewer` audit. *Claim boundary*: never describe `proofline blueprint` or `verify-ptx` as "physical limits / unbreakable bounds" (禁止写成“物理极限/不可突破”) or "complete formal PTX proofs" (禁止写成“已完成完整 PTX 形式化证明”).
   - **Delegate to `engineering-worker` & `independent-reviewer`**: Use repo-root `scripts/dispatch_gpt.py` or `--session-begin/--session-accept` + `codexhost delegate`; call `swarm` only on the 4 closed events in [Parallel playbook](references/multi-agent-parallel-playbook.md) §5, use `Model="flash"` for read-only retrieval subagents, and never poll background tasks.

## Deterministic & Formal Gates

- **Formal verification**: `skills/research-gate/scripts/formal_check.py` (`--mode solve|paper`, `--py-module`, `--blueprint`, `--emit-tensorlean`, `--blueprint-out`, `--triton-lint`, `--verify-ptx`, `--strict`, `--z3-check`, `--lean`, `--code-ref`).
- **Proposition ladder**: `skills/research-gate/scripts/program.py` (`check`, `review`, `decompose <program.json> --id <prop_id> [--apply]`).
- **Data, stall & Stage-2 table gate**: `skills/research-gate/scripts/data_shortcut_probe.py` (`--train`/`--eval`, `--check-stall-history`, `--mode solve|paper`, `--check-oof-gap`, `--check-table-plan`).
- **Parity, GPU hub & worker gates**: skill-local `skills/research-gate/scripts/{torch_guard.py,colab_hub.py,colab_runner.sh,accept_worker_deliverable.py}` (`--stage explore|stage1|stage2 [--table-plan <file>]`, `$COLAB_CACHE_DIR`, `# @rds-patch` in `.agents/patches/`) · repo-root `scripts/{sessions.py,doctor.py --retro}`.

## Read on demand

- [Parallel playbook](references/multi-agent-parallel-playbook.md) · [Handoff and archive](references/handoff-archive.md) · [Verification levels](references/formal-verification-pyramid.md) · [Workflow modification rules](references/workflow-evolution-rules.md)
