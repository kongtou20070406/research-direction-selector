# Verification Levels (Executable 4-Layer Pyramid)

Start with the fastest decidable check that can falsify a broken assumption before spending `Lean 4` or GPU time. Run unified checks via `python skills/research-gate/scripts/formal_check.py --mode solve|paper`.

| Layer | Tooling & Entry Point | Runtime | What It Catches Best | `solve` Mode (Internal Discovery) | `paper` Mode (Peer Proof) |
|---|---|---|---|---|---|
| **1. Property-Based & Tensor Invariants** | `pytest` + `Hypothesis` (`formal_check.py --py-module`) | `< 3s` | Future-action causal leaks (`∂y_t / ∂a_{>t} != 0`), non-zero residual bias (`f(c, 0) != 0`), shape/norm degeneracy, `reference/` vs `engine/` parity | Required on load-bearing modules (zero `.hypothesis` dir via temp `HYPOTHESIS_STORAGE_DIRECTORY` + `database=None`) | Required across `reference/` and `engine/` |
| **2. Symbolic & SMT Counterexamples** | `SymPy` + `Z3` (`formal_check.py --z3-check` / `prove_unsat`) | `< 2s` | Invalid contraction/Lyapunov bounds, hidden sign/domain edge cases, missing premises (returns concrete `s.model()` counterexample on `sat`) | Primary tool for `program.py decompose` premise stripping & step-bound checks | Required before claiming universal real-valued bounds |
| **3. Zero-GPU Hardware, Optimizer, Blueprint & Paired Bench (`Proofline v2.0+`)** | `Proofline` (`formal_check.py --optimize --depth warp --blueprint --emit-tensorlean --reconcile-ncu --bench-candidate --triton-lint --verify-ptx`) | `< 3s` | `compute`/`memory`/`serial` misdiagnosis, `< 1.15x` headroom kernel rewrites, layout/32-bank SMEM/CuTe XOR swizzle & persistent-megakernel hazards, NCU/SASS/ptxas/Inductor hardware mismatch, paired FP32 parity & 95% CI regressions, `@triton.jit` & PTX sync/race/Z3/FP traps | Guides 0-GPU bottleneck (`diagnose`), 4-layer optimization (`optimize_module`), fusion & PTX/Triton prechecks (`CUDA_VISIBLE_DEVICES=""`) | Gates `engine/` kernel contracts, hardware reconciliation, paired L2-flushed benchmark (`benchmark_pair`), static Triton lint & `verify-ptx` (`--strict`) |
| **4. Machine-Checked Proofs & AST Binding** | `Lean 4` (`-DwarningAsError=true`, `formal_check.py --lean --code-ref`) | Seconds–Minutes | Unstated quantifiers, `sorry`/`sorryAx`/`admit`/custom `axiom` holes, drift between theorem constants and `reference/*.py` AST | `sorry` allowed & tracked on deferred lemmas while isolating core bottlenecks | Hard-fails on any `sorry`/`admit`/unverified axiom or missing `code_symbols` |
| **5. Concurrent State Machines** | `Hypothesis` `RuleBasedStateMachine` + `Z3` (optional `TLA+`) | `< 5s` | Scheduler lease-retirement races, artifact-preservation drops (`143`/`75`/`76`), stale-PID CAS clobbering | Whenever multi-process/queue protocols add state transitions |Pinned in CI with mutation tests |

## Pattern A: Hypothesis Property Tests for PyTorch (Zero Disk Residue)

Call `set_hypothesis_home_dir(...)` on an ephemeral temp directory (`pytest` loads the Hypothesis plugin before module body `os.environ` assignments) and pass `@settings(database=None, max_examples=40, deadline=None)` in pure IEEE FP32 when asserting exact `0.0` causal blindness or zero-residual fixpoints:

```python
import tempfile
from hypothesis import given, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir
import torch

set_hypothesis_home_dir(tempfile.mkdtemp(prefix="rds_hyp_"))

@settings(database=None, max_examples=40, deadline=None)
@given(vals=st.lists(st.floats(-20.0, 20.0, allow_nan=False, allow_infinity=False), min_size=12, max_size=12))
def test_causal_blindness_and_zero_residual(vals):
    x = torch.tensor(vals, dtype=torch.float32).view(1, 3, 4).requires_grad_(True)
    ...
```

## Pattern B: Z3 SMT Negation & Premise Counterexample Search

Prove universally quantified bounds by asserting the **negation** of the target conclusion (`s.check() == z3.unsat`). Bind numeric constants from `reference/` AST rather than restating the conclusion as an assumption:

```python
import z3

def test_contraction_ball_invariance():
    gamma, eps, e_t, e_next = z3.Reals("gamma eps e_t e_next")
    s = z3.Solver()
    s.add(gamma > 0, gamma < 1, eps >= 0)
    s.add(e_t >= 0, e_t <= eps / (1 - gamma), e_next <= gamma * e_t + eps)
    s.add(e_next > eps / (1 - gamma))  # Negated conclusion
    assert s.check() == z3.unsat
```

If `s.check() == z3.sat`, `s.model()` immediately yields an explicit counterexample witness—ideal for Angle 1 of `program.py decompose` when stripping premises one by one.

## Pattern C: IEEE-754 Multi-Scale Near-Zero Perturbation (`minimum` vs. `root`)

Real-number identities ($\mathbb{R}$) do not imply IEEE-754 FP32/BF16 stability: $O(1)$ random `Hypothesis` inputs miss $O(\delta^2)$ catastrophic cancellation (e.g., $r - 1 - \log r$ for $|r - 1| < 3.5\times 10^{-4}$ in FP32) and `clamp(min=0)` masks negative values while leaving dead or reversed gradients. Probe $\delta \in \{0, 10^{-7}, 10^{-5}, 10^{-3}, 10^{-1}\}$ against an FP64 / Taylor reference and declare operator kind explicitly:
- **`kind: minimum`** (divergences/losses at $p = q$): require exact `value == 0`, exact `grad == 0` at $\delta = 0$, non-negativity nearby, and FP32-vs-FP64 gradient sign agreement whenever $|g_{64}| > 8\,\varepsilon_{32}\cdot\text{scale}$ (prefer Taylor-compensated $\phi(x) = x - \mathrm{log1p}(x)$ over `clamp(min=0)`).
- **`kind: root`** (zero-residual cancellation $g(c, e) - g(c, 0)$ or zero-init affine gates): require exact `value == 0` at $e = 0$ while preserving **non-zero** Jacobian $\partial/\partial e \neq 0$ so first-step gradients flow cleanly.

## Pattern D: Zero-GPU Fusion Blueprint, Static `@triton.jit` Lint & TensorLean PTX/Triton Precheck (`CUDA_VISIBLE_DEVICES=""`)

Before writing or landing custom `engine/` kernels, run the **6-step 0-GPU-first kernel loop** via `formal_check.py --py-module <ref.py> --proofline-target <Mod> --input-shape <dims> --blueprint --emit-tensorlean --blueprint-out <audit_dir> [--triton-lint <engine_dir>] [--verify-ptx <target>] [--strict]` (hardware defaults to `RDS_DEFAULT_HARDWARE` or a neutral generic preset; override with `--hardware <preset>`):
1. `proofline check` (`CUDA_VISIBLE_DEVICES=""`) confirming `>= 1.15x` Roofline headroom;
2. `--blueprint --emit-tensorlean`: verifies `bp["status"] != "trace_error"`, acyclic fused-kernel quotient DAG, and strict finite metrics (`allow_nan=False`), writing `<stem>.mermaid.mmd`, `<stem>.blueprint.json` (`kernels` with `fp_error_bound`), `<stem>.d2k_prompt.md`, and optional `<stem>.tensorlean.lean` (`Spec.KernelSpec` skeleton); warns (or blocks under `--strict`) on `status == "infeasible"`;
3. `--triton-lint`: static `@triton.jit` wave, power-of-2, SMEM, atomic, and mask checks;
4. `--verify-ptx <path_or_target> --strict` (per TensorLean `arXiv:2612.05654`): audits `.ptx` files (`verify_ptx_kernel`) or `file.py:kernel` / `engine/` `@triton.jit` kernels (`verify_triton_kernel`) for PTX sync/race/deadlock hazards, Z3 symbolic `int32` offset overflow / loop non-termination / unaligned 2D TMA overwrites, and inductive FP round-off bounds / all-`-inf` Softmax `NaN` / `.ftz` subnormal traps; blocks under `--strict` when `status in ("fail", "parse_error", "inconclusive")` or `analysis_complete == False`;
5. `--optimize [--depth graph|kernel|warp|instruction] [--emit-triton]` + `--reconcile-ncu/--reconcile-ptxas/--reconcile-sass/--reconcile-inductor-cache` (Proofline `v2.0+`): multi-layer layout/SMEM/CuTe-swizzle/non-GEMM/megakernel planning and hardware-evidence reconciliation (`STATIC`/`DERIVED`/`ESTIMATED`/`COMPILED`/`MEASURED` provenance);
6. `--bench-candidate <engine.py:fn> [--bench-backend cpu|cuda] [--max-regression-pct PCT]` + `torch_guard.py`: interleaved L2-flushed paired timing with FP32 numerical parity & 95% bootstrap CI (`>= 1.15x` end-to-end speedup on idle GPU `<= 5%` util) + `proofline gap`;
7. Read-only `independent-reviewer` semantic audit (or 12-tool `proofline mcp` server).
- **Canonical claim boundary**: `proofline blueprint` emits heuristic fusion blueprints and idealized Roofline lower-bound references, and `proofline verify-ptx` is a static/symbolic rule precheck plus Lean 4 specification skeleton (not a full automated PTX machine proof)—never describe them in reports or manuscripts as "physical limits / unbreakable bounds" (禁止写成“物理极限/不可突破”) or "complete formal PTX proofs" (禁止写成“已完成完整 PTX 形式化证明”).

## Anti-Formal-Theater & Statistical Selection Rules

1. **Test the real implementation, never a hand-copied tautology**: Import the actual Python guard/operator or extract constants from `reference/` AST; never encode `gamma < 1 |- gamma < 1`.
2. **Mandatory negative mutation check**: Every formal check must be verified against a deliberately broken mutant (e.g., future-action peek `a_{t+1}`, non-zero residual `f(c, 0) = 0.05`, or `gamma = 1.05`) and reject it with a concrete witness.
3. **Knob deletion on paired differences**: Never judge component/hyperparameter ablations by whether two independent error bars overlap; compute the **paired difference** (same items and seeds) and its 95% CI, deleting any knob whose paired CI covers zero within pre-set tolerance, then run one final paired check comparing the stripped configuration against the full original.
4. **Confirm what was picked (anti winner's curse)**: Whenever a headline configuration is selected among several swept variants or kept edits on the same validation data, confirm it once on held-out data or fresh seeds before freezing `RESULTS.json`, and report the confirmation value.
5. **Measured throughput & stage-bound profiling (`rds resources --bench` & `stage_timer`)**: For non-model pipeline bottlenecks (data loading, CPU bootstrap, post-processing), wrap timed slices with `rds_resources.stage_timer()` and summarize ratios against measured hardware throughput (`ratio > 3x` triggers profiling; strictly Exit-0 diagnostic, never a blocker).
