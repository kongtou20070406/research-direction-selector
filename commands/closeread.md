---
name: closeread
description: "Hostile single-section pre-freeze close-read for symbol, grounding, parity, and layering defects."
disable-model-invocation: true
---

# Close-Read

Run an adversarial single-section close-read before freeze (one section per pass; **no 5-item cap**—list every real defect):

1. **Symbols, indices & preconditions:** Flag undefined/overloaded symbols, index or bound mismatches, missing domains, or unstated preconditions.
2. **First-use grounding & nativeness:** Flag metrics, ablations, or shorthand cited before definition, and coined compound headings or non-standard jargon over field-native terms.
3. **Claim-exhibit-appendix parity & confounders:** Check every prose claim against tables, figures, and appendix; surface ghost claims, hidden confounders, budget gaps, or unmentioned regularizers.
4. **Abstraction layering:** Flag premature equations, constants, or scheduling modes in Abstract/Intro/Conclusion, and rebuttal tone or appendix specs (SHA-256, bytes, mask sweeps) in Experiments.
5. **Paragraph unity & whole-paragraph remediation:** Flag multi-topic paragraphs and caveat grafts; logic/symbol/scope fixes move specs out first, then rewrite the full paragraph fresh.

Output `Location | Class | Exact Quote | Defect | Rewrite Unit`, then `SECTION_VERDICT: PASS|FIX (micro_defects=N)`. A single-section `PASS` does **not** certify global `READY_TO_FREEZE` if 5+ combined cross-section defects across classes 1–4 (symbols/indices, first-use grounding or coined headings, claim-exhibit mismatches, ghost claims/confounders, or abstraction-layering leaks) accumulate (1 major `presentation` blocker).
