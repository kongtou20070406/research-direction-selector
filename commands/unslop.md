---
name: unslop
description: "Cut AI tells, table recitation, and patch grafts via snapshot-bracketed whole-paragraph rewrites with causal drive."
disable-model-invocation: true
---

# Unslop

Rewrite the target prose to cut AI tells and restore direct, vivid human writing. Preserve every factual claim, citation, negative result, and boundary—and sharpen why prior work fails and why our mechanism matters.

Cut these patterns (3-tier routing: Main Prose = causal claim + 1–2 anchors; Main Table = primary comparison `<=1` metric/cell; Appendix = full grids/SD/CI/hardware):
- **Table recitation & lawyer-scarring:** Stop reading rows aloud or stacking parenthetical caveats on Page 1. Keep 1–2 load-bearing anchors; move SD/min/CI chains and raw specs to Tables/Appendix.
- **Defensive lab chatter:** Lead each paragraph with conclusion and mechanism—not versions, hardware, run diaries, or rebuttal disclaimers.
- **AI vocabulary and tics:** Cut puffery (`pivotal`, `delve`, `underscore`, `landscape`, `comprehensive`, `foster`, `tapestry`), `"not just X, but Y"`, rules of three, filler `-ing` tails (`highlighting...`, `ensuring...`), synonym cycling, and dash padding (keep legitimate connectives like `although`, `albeit`, `Consequently,`, `Crucially,`).

**Whole-paragraph rewrite:** Ban `search_quote` grafts and semicolon add-ons. Relocate specs/grids first, then rewrite the whole paragraph fresh with plain concrete verbs (`is`, `has`, `cuts`, `fails`).
**Anti-regression & diff PDF:** Bracket edits with `rds paper-audit <paper_dir> --snapshot <tmp.json>` before and `--diff-baseline <tmp.json>` after (`--stage story` for structural trims); emit major revision diffs via `rds revision-pdf <new.pdf> --spec <rev.json>`.
