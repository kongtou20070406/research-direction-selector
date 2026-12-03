# Verification Levels (Executable 4-Layer Pyramid)

Start with the fastest decidable check that can falsify a broken assumption before spending `Lean 4` or GPU time. Run unified checks via `python skills/research-gate/scripts/formal_check.py --mode solve|paper`.

| Layer | Tooling & Entry Point | Runtime | What It Catches Best | `solve` Mode (Internal Discovery) | `paper` Mode (Peer Proof) |
|---|---|---|---|---|---|
| **1. Property-Based & Tensor Invariants** | `pytest` + `Hypothesis` (`formal_check.py --py-module`) | `< 3s` | Future-action causal leaks (`∂y_t / ∂a_{>t} != 0`), non-zero residual bias (`f(c, 0) != 0`), shape/norm degeneracy, `reference/` vs `engine/` parity | Required on load-bearing modules (zero `.hypothesis` dir via temp `HYPOTHESIS_STORAGE_DIRECTORY` + `database=None`) | Required across `reference/` and `engine/` |
| **2. Symbolic & SMT Counterexamples** | `SymPy` + `Z3` (`formal_check.py --z3-check` / `prove_unsat`) | `< 2s` | Invalid contraction/Lyapunov bounds, hidden sign/domain edge cases, missing premises (returns concrete `s.model()` counterexample on `sat`) | Primary tool for `program.py decompose` premise stripping & step-bound checks | Required before claiming universal real-valued bounds |
| **3. Zero-GPU Hardware Floor** | `Proofline` (`formal_check.py` / `colab_hub_planning.py`) | `< 2s` | `compute` vs. `memory` vs. `serial` bottleneck misdiagnosis, pointless kernel rewrites (`< 1.15x` Roofline headroom), co-packing VRAM overflow | Guides bottleneck diagnosis without touching a GPU | Gates `engine/` speedup claims and exclusive timing runs |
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

## Anti-Formal-Theater Rules

1. **Test the real implementation, never a hand-copied tautology**: Import the actual Python guard/operator or extract constants from `reference/` AST; never encode `gamma < 1 |- gamma < 1`.
2. **Mandatory negative mutation check**: Every formal check must be verified against a deliberately broken mutant (e.g., future-action peek `a_{t+1}`, non-zero residual `f(c, 0) = 0.05`, or `gamma = 1.05`) and reject it with a concrete witness.
