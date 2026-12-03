---
name: research-gate
description: Vet ML/AI research proposals, model architectures, loss functions, training recipes, evaluation metrics, and formal verification plans BEFORE coding or burning GPU, and pack research handoffs or stage archives. 立项评审、架构设计、损失函数、训练配方或正式实验前的假设、基线与判定标准检查，以及科研交接与阶段归档。Do NOT use while drafting or polishing paper prose (-> paper-write), searching papers (-> paper_search), or computing FLOPs/latency (-> perf-ruler).
---

# Pre-code research gate

Clarify the hypothesis, bottleneck ceiling, and falsification threshold before spending GPU hours. Keep normal thinking concise and mechanism-first; let decidable formal gates handle verification instead of bloating prompts with word lists. Project-specific constraints live in `GOAL.md`, `NOTEBOOK.md`, or `.agents/brief.json`.

## Epistemological Split: Solve for Ourselves (`solve`) vs. Prove to Peers (`paper`)

- **攻关难题 (`solve` — Internal Truth-Seeking, convincing to ourselves)**: Test whether the mechanism actually works using the fastest decisive check—a `<=10`-line counterexample, a minimal controlled causal probe (with vs. without mechanism on a clean toy or 1-seed setup), a `Hypothesis` invariant test, a Z3 `unsat` step bound, or a 0-GPU `Proofline` Roofline floor (`scripts/formal_check.py --mode solve`). Never impose peer-review ceremony (`TABLE_PLAN`, multi-seed tables, external baseline matrices, Stage-2 OOF gates, or framing anxiety) during discovery; `sorry` is allowed on deferred lemmas.
- **产出论文 (`paper` — External Peer Persuasion, convincing to skeptical peers)**: Once discovery succeeds, assemble external proof—open benchmarks, matched-recipe baselines, validation-only selection (`Stage 1`), locked main-table skeleton (`Table 1..N`), matched 3-seed pure IEEE FP32 paired 95% CIs (`Stage 2`; [Reviewer precheck](references/reviewer-precheck-gate.md)), and zero `sorry`/unverified axioms (`scripts/formal_check.py --mode paper`). Report null or boundary results plainly when a paired 95% CI includes zero.

## Modes (`scripts/bootstrap.py --init-project`)

- **Probe (`probe`)**: Fast native-PyTorch validation of a crisp intuition (`solve` mode).
- **Paper (`paper`)**: Single-manuscript setup (`.agents/brief.json` + `paper_gate.json`, zero glue scripts).
- **Program (`program`)**: Long-horizon proposition tree in `program.json`, `NOTEBOOK.md`, and knowledge registries.

## Positive Workflow Guidance

1. **Prior art, reuse & proposition decomposition ("大拆小、小合大")**: Search prior art (`scripts/prior_art_check.py`, `scripts/knowledge.py`), `reference/`, `engine/`, `eval/`, `NOTEBOOK.md` (`<=40` lines), and `obelisk` before coding—reuse or parameterize existing modules. Confirm before dropping verified load-bearing components or changing data-sampling policies. For open-ended route changes, state in 3 sentences: active invariant, removable premise, and cheapest 5-minute CPU falsification test. When a proposition is non-tractable or `>=2` mainline attempts stall, run `scripts/program.py decompose <program.json> --id <prop_id> --out-dir <scratch>` to split into composable child rungs (`<id>.1`, `<id>.2`) and fan out 3 read-only `independent-reviewer` tasks (premise counterexample, weakened lemma split, `Proofline`/CPU bottleneck probe) instead of a 3rd local tweak.
2. **White-box clarity & plain reporting**: Keep core models in minimal native PyTorch under `reference/` (1–2 clear forward equations, plain tensor names). On redesigns, after `>=2` tweaks, or on handoffs, show a **Model + Training + Inference** Mermaid diagram (shapes + stopgrad boundaries) with plain walkthrough per [Handoff and archive](references/handoff-archive.md). Report paired 95% CIs, metric directions (`↑`/`↓`), zero-action/0-step baselines, and worst slices plainly.
3. **Clear role ownership**:
   - **Lead model owns directly**: `reference/`, per-device kernels in `engine/`, `eval/` entry points, prose (`paper-write`), figures (`paper-figure-craft`), and LaTeX layout (`latex-typeset`). Before writing any `engine/` device operator, follow the **5-step zero-GPU-first closed loop**:
     1. **Headroom & wall check (0-GPU)**: Run `proofline check <file:factory> --input <shape> --gpu <preset> --dtype <dtype> --json` on `reference/` to confirm theoretical speedup headroom `>= 1.15x` and identify the binding wall (HBM bandwidth / compute / serial launch).
     2. **Fusion blueprint (0-GPU)**: Run `proofline blueprint <file:factory> --input <shape> --gpu <preset> --dtype <dtype> --d2k --mermaid` (add `--train` for training forward; `--max-regs <N>` when register-sensitive), using the emitted SM resource contracts, Mermaid topology, and D2K L1/L2/L3 prompt as the sole design input for handwritten Triton/CUDA kernels. If `status == "infeasible"` or `trace_error` is non-empty, do not write kernels blindly—retile or fix model traceability first.
     3. **Pre-GPU static kernel lint (0-GPU)**: After writing `@triton.jit` kernels in `engine/`, call `proofline.lint_triton_kernel(...)` (`proofline lint-triton`) to check register/SMEM/bank/wave-quantization risks before touching a GPU.
     4. **Parity & idle-GPU benchmark**: Pass `scripts/torch_guard.py` forward+backward numerical parity (`reference/` vs. `engine/`, `min_signal=1e-3`) and CUDA Graph safety; confirm `nvidia-smi` idle GPU (`<=5%` util), verify end-to-end speedup `>= 1.15x`, and run `proofline gap` / `analyze_inductor_gap` against the Roofline reference and TorchInductor.
     5. **Read-only independent audit**: Hand the `blueprint` contract, `lint_triton_kernel` report, `torch_guard.py` parity results, and measured table to `independent-reviewer` (`--sandbox read-only`) to check for semantic drift (causal mask alignment, GQA head grouping, in-place writes, broadcast shapes) before landing.
     - *Claim boundary*: `proofline blueprint` produces heuristic fusion plans and lower-bound references under an idealized Roofline and hardware-capacity model—never describe them in reports or manuscripts as "physical limits" or "unbreakable bounds" (禁止写成“物理极限/不可突破”).
   - **Delegate to `engineering-worker`** (baselines, ablations, scripts, tests, `scratch/` dual-write parity copies) and **`independent-reviewer`** (`--sandbox read-only` proofs, counterexamples, full-repo audits): use `scripts/dispatch_gpt.py` or `--session-begin/--session-accept` + `codexhost delegate`; details in [Parallel playbook](references/multi-agent-parallel-playbook.md).
   - **Swarm & subagents**: Call `swarm` only on the 4 closed events in [Parallel playbook](references/multi-agent-parallel-playbook.md) §8. Keep active workers alive on mid-run user replies (reply directly with at most one message; no `swarm_wait`). Use `Model="flash"` for read-only retrieval/log subagents and never poll background tasks.

## Deterministic & Formal Gates (Run at Execution Points)

- **4-layer formal verification gate**: `scripts/formal_check.py` (`--mode solve|paper`, `--py-module`, `--blueprint`, `--blueprint-out`, `--triton-lint`, `--strict`, `--z3-check`, `--lean`, `--code-ref`) — runs `Hypothesis` property falsification (causal blindness, zero-residual fixpoint, parity), `SymPy`/`Z3` counterexample search (`unsat` or explicit `sat` witness), `Lean 4` + AST `code_ref` binding, and 0-GPU `Proofline` Roofline headroom + fusion blueprint + static `@triton.jit` kernel lint ([Verification levels](references/formal-verification-pyramid.md)).
- **Proposition ladder & decomposition**: `scripts/program.py` (`check`, `review`, `decompose <program.json> --id <prop_id> [--apply]`) — checks conjunctive/disjunctive proposition splits and generates 3-angle read-only `independent-reviewer` formal attack packs.
- **Data, stall & Stage-2 paper gate**: `scripts/data_shortcut_probe.py` — checks policy-inversion & future-action shortcuts (`--train`/`--eval`), mainline tuning stalls with decomposition hooks (`--check-stall-history --program <program.json> --prop-id <id>`), and paper-only Stage-2 OOF & typed/Markdown table gates (`--mode solve|paper`, `--check-oof-gap`, `--check-table-plan`; automatically exempt in `solve`/`explore`).
- **PyTorch & parity gate**: `scripts/torch_guard.py` — synthetic 1-step forward+backward smoke, `reference/` vs `engine/` parity (`min_signal=1e-3`), CUDA Graph safety.
- **GPU hub & project patches**: `scripts/colab_hub.py` + `scripts/colab_runner.sh` — unified local + Colab queueing (`--stage explore|stage1|stage2 [--table-plan <file>]`, `Proofline` workload admission, `warm`, `estimate`). Put single-project workflow gaps in `<project>/.agents/patches/` with `# @rds-patch` per [Workflow modification rules](references/workflow-evolution-rules.md).
- **Worker acceptance & telemetry**: `scripts/accept_worker_deliverable.py` (scope, protected SHAs, AST quality) + `scripts/sessions.py` + `scripts/doctor.py --retro` (formal coverage & proposition tree health).

## Read on demand

- [GPU & runner ops](references/gpu-and-runner-ops.md) · [Parallel playbook](references/multi-agent-parallel-playbook.md) · [Reviewer precheck](references/reviewer-precheck-gate.md)
- [Research program](references/research-program.md) · [Handoff and archive](references/handoff-archive.md) · [Verification levels](references/formal-verification-pyramid.md) · [Workflow modification rules](references/workflow-evolution-rules.md) · [Evidence ledger](references/agent-workflow-evidence.md)
