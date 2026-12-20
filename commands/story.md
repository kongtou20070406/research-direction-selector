---
name: story
description: "Calibrate 2-paper venue anchors, 5-link causal contrast, taxonomy honesty, and 3-layer narrative spine."
disable-model-invocation: true
---

# Story

Check whether accumulated edits or reviewer patches have dulled the core insight, leaked abstraction layers, or blurred why the closest prior fails.

1. **2-paper target-venue caliper:** Read 2 recent (`<=3y`) venue papers to extract 3 skeleton anchors into `blueprint.md` (first-use grounding before numbers, 1-question paragraphs, 1:1 main-claim tables); never copy phrasing.
2. **State the positive 5-link causal spine:** `Closest Prior (where it works + exact failure regime) -> Verified Evidence/Control -> Core Insight & Mechanism -> Key Inversion/Boundary -> Verified Payoff`.
3. **Audit Taxonomy Honesty & 3-layer Abstraction Layering:**
   - **Taxonomy Honesty:** Keep an `established_prior_excluded` leg (prior citation + same operator channel + design note + no false discovery claim) cleanly scoped; cut only decorative bloat or unsupported claims.
   - **Abstract / Intro / Conclusion:** Plain concrete verbs; zero premature equations, tuning constants, or scheduling modes.
   - **Method / Experiments / Related:** Plain field-native headings with dedicated Inference/Caching subsection; Experiments state conclusions & boundaries with zero rebuttal tone; group Related Work by mechanism.
4. **Verify & present cleanly:** Bracket structural rewrites with `rds paper-audit <dir> --snapshot <tmp.json>` before and `--diff-baseline <tmp.json> --stage story` after; present major revisions as a lossless annotated PDF via `rds revision-pdf <new.pdf> --spec <rev.json>`.
