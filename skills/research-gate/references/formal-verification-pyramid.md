# Verification Levels (Executable 5-Layer Pyramid)

Start with the fastest decidable check before spending `Lean 4` or GPU time: `python skills/research-gate/scripts/formal_check.py --mode solve|paper`.

| Layer | Tooling & Entry Point | Runtime | Catches | `solve` Mode | `paper` Mode |
|---|---|---|---|---|---|
| **1. Property & Tensor Invariants** | `pytest` + `Hypothesis` (`formal_check.py --py-module`) | `< 3s` | Causal leaks (`∂y_t / ∂a_{>t} != 0`), `f(c, 0) != 0`, shape/norm degeneracy, `reference/` vs `engine/` parity | Load-bearing modules (ephemeral `HYPOTHESIS_STORAGE_DIRECTORY` + `database=None`) | Required across `reference/` and `engine/` |
| **2. Symbolic & SMT Counterexamples** | `SymPy` + `Z3` (`formal_check.py --z3-check`) | `< 2s` | Invalid contraction/Lyapunov bounds, sign/domain edge cases, missing premises (`s.model()` witness on `sat`) | Primary tool for `program.py decompose` premise stripping | Required before universal real bounds |
| **3. 0-GPU Hardware, Blueprint & Bench (`Proofline v2.0+`)** | `Proofline` (`formal_check.py --optimize --blueprint --emit-tensorlean --triton-lint --verify-ptx --bench-candidate`) | `< 3s` | `compute`/`memory`/`serial` misdiagnosis, `< 1.15x` headroom rewrites, SMEM/swizzle/PTX/Triton hazards, NCU/ptxas/SASS drift, FP32 paired regressions | 0-GPU bottleneck, fusion & PTX/Triton prechecks (`CUDA_VISIBLE_DEVICES=""`) | Gates `engine/` contracts, hardware reconciliation, paired L2-flushed bench & `--strict` PTX/Triton checks |
| **4. Machine-Checked Proofs & AST Binding** | `Lean 4` (`-DwarningAsError=true`, `formal_check.py --lean --code-ref`) | s–min | Unstated quantifiers, `sorry`/`sorryAx`/`admit`/unverified `axiom` holes, theorem-vs-`reference/*.py` constant drift | `sorry` tracked on deferred lemmas | Hard-fails on any `sorry`/`sorryAx`/`admit`/unverified `axiom` or missing `code_symbols` |
| **5. Concurrent State Machines** | `Hypothesis` `RuleBasedStateMachine` + `Z3` | `< 5s` | Lease-retirement races, artifact drops (`143`/`75`/`76`), stale-PID CAS clobbering | On multi-process/queue transitions | Pinned in CI with mutation tests |

## Pattern A: Hypothesis Property Tests for PyTorch (Zero Disk Residue)

Call `set_hypothesis_home_dir(...)` on an ephemeral temp dir before importing tests, and run pure IEEE FP32 with `@settings(database=None, max_examples=40, deadline=None)`:
```python
import tempfile, torch
from hypothesis import given, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir
set_hypothesis_home_dir(tempfile.mkdtemp(prefix="rds_hyp_"))
@settings(database=None, max_examples=40, deadline=None)
@given(vals=st.lists(st.floats(-20.0, 20.0, allow_nan=False, allow_infinity=False), min_size=12, max_size=12))
def test_causal_blindness_and_zero_residual(vals):
    x = torch.tensor(vals, dtype=torch.float32).view(1, 3, 4).requires_grad_(True)
    ...  # assert exact 0.0 grad wrt future inputs and f(c, 0) == 0
```

## Pattern B: Z3 SMT Negation & Premise Counterexample Search

Assert the **negated** conclusion (`s.check() == z3.unsat`) with constants bound from `reference/` AST; on `z3.sat`, `s.model()` yields a concrete counterexample witness (ideal for `program.py decompose`):
```python
import z3
def test_contraction_ball_invariance():
    gamma, eps, e_t, e_next = z3.Reals("gamma eps e_t e_next")
    s = z3.Solver()
    s.add(gamma > 0, gamma < 1, eps >= 0, e_t >= 0, e_t <= eps / (1 - gamma), e_next <= gamma * e_t + eps, e_next > eps / (1 - gamma))
    assert s.check() == z3.unsat
```

## Pattern C: IEEE-754 Multi-Scale Near-Zero Perturbation (`minimum` vs. `root`)

$O(1)$ random inputs miss $O(\delta^2)$ catastrophic cancellation (e.g., $r - 1 - \log r$ for $|r - 1| < 3.5\times 10^{-4}$ in FP32) and `clamp(min=0)` hides negative values while killing/reversing gradients. Probe $\delta \in \{0, 10^{-7}, 10^{-5}, 10^{-3}, 10^{-1}\}$ vs. FP64/Taylor:
- **`kind: minimum`** (divergences/losses at $p = q$): exact `value == 0` and `grad == 0` at $\delta = 0$, local non-negativity, and FP32/FP64 gradient sign match for $|g_{64}| > 8\,\varepsilon_{32}\cdot\text{scale}$ (prefer $\phi(x) = x - \mathrm{log1p}(x)$ over `clamp(min=0)`).
- **`kind: root`** (zero-residual cancellation $g(c, e) - g(c, 0)$ or zero-init gates): exact `value == 0` at $e = 0$ with **non-zero** Jacobian $\partial/\partial e \neq 0$.

## Pattern D: Zero-GPU Fusion Blueprint, Static `@triton.jit` Lint & TensorLean PTX/Triton Precheck (`CUDA_VISIBLE_DEVICES=""`)

Before landing custom `engine/` kernels, run the **0-GPU-first kernel loop** via `formal_check.py --py-module <ref.py> --proofline-target <Mod> --input-shape <dims> --blueprint --emit-tensorlean --blueprint-out <audit_dir> [--triton-lint <engine_dir>] [--verify-ptx <target>] [--strict]` (override hardware via `--hardware <preset>`):
1. `proofline check` (`CUDA_VISIBLE_DEVICES=""`) confirming `>= 1.15x` Roofline headroom.
2. `--blueprint --emit-tensorlean`: checks `status != "trace_error"`, acyclic quotient DAG, finite metrics (`allow_nan=False`), emitting `<stem>.{mermaid.mmd,blueprint.json,d2k_prompt.md,tensorlean.lean}` (including `fp_error_bound`); blocks under `--strict` on `infeasible`.
3. `--triton-lint` & `--verify-ptx <target> --strict` (TensorLean `arXiv:2612.05654`): static `@triton.jit` wave/SMEM/mask checks plus PTX sync/race/deadlock, Z3 `int32` overflow/TMA bounds, and FP round-off/all-`-inf` Softmax `NaN`/`.ftz` traps; blocks on `fail`/`parse_error`/`inconclusive` or `analysis_complete == False`.
4. `--optimize [--depth graph|kernel|warp|instruction] [--emit-triton]` + `--reconcile-ncu/--reconcile-ptxas/--reconcile-sass/--reconcile-inductor-cache` (Proofline `v2.0+`): layout/SMEM/swizzle planning and hardware-evidence reconciliation.
5. `--bench-candidate <engine.py:fn> [--bench-backend cpu|cuda] [--max-regression-pct PCT]` + `torch_guard.py`: L2-flushed paired FP32 parity & 95% CI (`>= 1.15x` idle-GPU speedup `<= 5%` util) + `proofline gap`.
6. Read-only `independent-reviewer` semantic audit (or `proofline mcp`).
- **Canonical claim boundary**: `proofline blueprint` emits heuristic fusion blueprints and idealized Roofline references, and `proofline verify-ptx` is a static/symbolic precheck plus Lean 4 spec skeleton—never describe them as "physical limits / unbreakable bounds" (禁止写成“物理极限/不可突破”) or "complete formal PTX proofs" (禁止写成“已完成完整 PTX 形式化证明”).

## Anti-Formal-Theater & Statistical Selection Rules

1. **Test real code, never tautologies**: Import the actual Python guard/operator or extract constants from `reference/` AST; never encode `gamma < 1 |- gamma < 1`.
2. **Mandatory negative mutation**: Verify every formal check rejects a broken mutant (future peek `a_{t+1}`, `f(c, 0) = 0.05`, or `gamma = 1.05`) with a concrete witness.
3. **Knob deletion by paired 95% CI**: Compute paired differences (same items/seeds) rather than comparing overlapping error bars; delete any knob whose paired CI covers zero within tolerance, then run one final stripped-vs-full paired check.
4. **Confirm selections (anti winner's curse)**: Confirm any swept/cherry-picked headline config on held-out data or fresh seeds before freezing `RESULTS.json`.
5. **Stage-bound profiling (`rds resources --bench` & `stage_timer`)**: Wrap non-model pipeline slices with `rds_resources.stage_timer()` (`ratio > 3x` flags profiling; strictly Exit-0 diagnostic).
