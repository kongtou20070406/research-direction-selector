---
name: story
description: "Calibrate 2-paper venue anchors, 5-link causal contrast, canonical terms, and 3-layer narrative spine."
disable-model-invocation: true
---

# Story

Check if edits or patches dulled the core insight, coined homemade jargon, leaked layers, or blurred why the closest prior fails.

1. **2-paper target-venue caliper:** Read 2 recent (`<=3y`) venue papers into `blueprint.md` & `rds brief --init-basis <dir>` (proportions, setup, provenance—never copy phrasing or invent numbers).
2. **State the positive 5-link causal spine:** `Closest Prior (where it works + failure regime) -> Verified Evidence -> Core Insight & Mechanism -> Key Boundary -> Verified Payoff`.
3. **Audit Taxonomy Honesty, Canonical-Term Rosetta & 3-layer Abstraction Layering:**
   - **Taxonomy Honesty:** Keep an `established_prior_excluded` leg (prior citation + same operator channel + design note + no false discovery claim) scoped; cut only bloat.
   - **Canonical-Term Rosetta (Zero Coinage):** Map candidate names/classes to ML, dynamical-systems, control, and signal textbooks; cut coined metaphors & `\mathcal{U}_0` letter classes.
   - **Abstract / Intro / Conclusion:** Plain concrete verbs; zero premature equations, tuning constants, or scheduling modes.
   - **Method / Experiments / Related:** Plain headings with Inference / KV Caching subsection; Experiments state conclusions & boundaries with zero rebuttal tone; group Related Work by mechanism.
4. **Verify & present:** Bracket rewrites with `rds paper-audit <dir> --snapshot <tmp.json>` and `--diff-baseline <tmp.json> --stage story`; emit walkthroughs via `rds revision-pdf <new.pdf> --spec <rev.json>`.
