---
name: unify
description: "Upstream method unity & subtraction audit: cut patchwork switches, diagnose hard gaps, and verify scale before scaling or writing."
disable-model-invocation: true
---

# Unify

Audit the **method itself** (not paper prose). Stop stacking switches, auxiliary heads, and special-case patches.

1. **Run isolated blind method audit (read-only):** Run `rds review <project_or_file> --mode method-audit --compact` (add `--code <model.py>` to pin the real `forward()` file, or `--cross` for dual-family blind review).
2. **Enforce subtraction before addition:** For every `amputate_candidates` item whose removal loses <1% on paired 95% CI (or acts only as training-time regularization), propose deleting it instead of keeping dead scaffolding.
3. **Separate recipe noise from structural ceiling:** For each `structural_gaps` item, run the single cheapest `<=5`-minute falsification probe with an explicit pass/falsify line before committing GPU hours or writing caveats.
4. **Return 3-line verdict + <=5-row table + max 2 decisions:** State the irreducible 1-sentence core mechanism, top cuts/probes, and 5–10x hardware/memory risk (`proofline`), then wait for confirmation before deleting verified components.
