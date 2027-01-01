---
name: closeread
description: "Hostile whole-repo pre-freeze close-read via full-repo manifest for symbol, grounding, parity, and layering defects."
disable-model-invocation: true
---

# Close-Read

**Whole-repo scope:** Run `rds paper-audit <paper_dir>` and load the full-repo manifest first (never single-file tunnel vision), then close-read each section adversarially (**no 5-item cap**—list every real defect):

1. **Symbols, indices & preconditions:** Undefined/overloaded symbols, index/bound mismatches, missing domains, or unstated preconditions.
2. **First-use grounding & nativeness:** Metrics/shorthand cited before definition, coined compound headings, or non-standard jargon.
3. **Claim-exhibit-appendix parity & confounders:** Check claims vs. tables, figures, and appendix; catch ghost claims, confounders, budget gaps, or unmentioned regularizers.
4. **Abstraction layering:** Premature equations/constants/scheduling in Abstract/Intro/Conclusion; rebuttal tone or appendix specs (SHA-256, bytes, sweeps) in Experiments.
5. **Paragraph unity & whole-paragraph remediation:** Multi-topic paragraphs or caveat grafts; move specs out first, then rewrite full paragraphs fresh.

Output `Location | Class | Exact Quote | Defect | Rewrite Unit`, then `SECTION_VERDICT: PASS|FIX (micro_defects=N)`. A single-section `PASS` does **not** certify global `READY_TO_FREEZE` if 5+ combined cross-section defects across classes 1–4 (symbols/indices, first-use grounding or coined headings, claim-exhibit mismatches, ghost claims/confounders, or layering leaks) accumulate (1 major `presentation` blocker).
