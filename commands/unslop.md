---
name: unslop
description: "Cut AI tells, table recitation, and patch grafts via snapshot-bracketed whole-paragraph rewrites with causal drive."
disable-model-invocation: true
---

# Unslop

Rewrite target prose to cut AI tells and restore vivid human writing. Preserve every claim, citation, negative result, and boundary while sharpening why prior work fails.

Cut these patterns (3-tier routing: Main Prose = causal claim + 1–2 anchors; Main Table = primary comparison `<=1` metric/cell; Appendix = grids/SD/CI/hardware):
- **Table recitation & lawyer-scarring:** Stop reading rows aloud or stacking Page-1 caveats. Keep 1–2 anchors; move SD/min/CI chains and specs to Tables/Appendix.
- **Defensive lab chatter:** Lead each paragraph with conclusion and mechanism—not versions, hardware, run diaries, or rebuttal disclaimers.
- **AI tics:** Cut puffery (`pivotal`, `delve`, `underscore`, `landscape`, `comprehensive`, `foster`, `tapestry`), `"not just X, but Y"`, rules of three, filler `-ing` tails (`highlighting...`), synonym cycling, and dash padding (keep `although`, `albeit`, `Consequently,`, `Crucially,`).

**Whole-paragraph rewrite contract:** Ban `search_quote` grafts, semicolon add-ons, and repeated table-note disclaimers. Move specs out first, then rewrite the paragraph fresh with plain verbs (`is`, `has`, `cuts`, `fails`).
**Anti-regression lock:** Run `rds paper-audit <paper_dir> --snapshot <tmp.json>` before and `rds paper-audit <paper_dir> --diff-baseline <tmp.json>` after (`--stage story` for trims); emit major diffs via `rds revision-pdf <new.pdf> --spec <rev.json>`.
