---
name: lakatos
description: "Upstream Lakatos & object-elevation theory audit: hunt minimal counterexamples, elevate the mathematical object, and prune baroque lemmas."
disable-model-invocation: true
---

# Lakatos

Audit the **mathematical object and claims themselves** BEFORE writing long proofs, batching Lean lemmas, or drafting a theory paper.

1. **Run isolated blind theory audit (read-only):** Run `rds review <memo_or_theory_dir> --mode theory-audit --compact` (add `--cross` for dual-family blind review).
2. **Counterexamples before long proofs:** Attack each headline claim on a 4-point, 2x2 matrix, degenerate, or non-normal toy witness first; explicitly separate `proof_counterexample` (missing hypothesis) from `claim_counterexample` (false claim).
3. **Elevate the object & prune ruthlessly:** If 3+ theorems patch a low-level computation interface, propose the higher-order unifying object and delete tangential lemmas from the main line (never treat raw Lean theorem count as depth).
4. **Return to empirical reality:** Pair every surviving theorem with one concrete numerical/checkpoint check and an explicit **"What this does NOT prove"** list.
5. **Canonical-term Rosetta (zero coinage):** Build a `Draft Term -> Canonical Textbook Term -> Discipline & Primary Citation` table across ML, dynamical systems, control/system-ID, optimization, and signal/circuit theory; replace homemade metaphors and `\mathcal{U}_0/\mathcal{U}_{>0}/\mathcal{U}_\infty` letter classes with textbook names.
