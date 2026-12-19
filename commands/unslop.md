---
name: unslop
description: "Cut AI tells, table recitation, and patch grafts via snapshot-bracketed whole-paragraph rewrites."
disable-model-invocation: true
---

# Unslop

Rewrite the target prose to cut AI tells and restore direct, big-picture human writing. Preserve every factual claim, citation, negative result, and honest boundary.

Cut these patterns (3-tier routing: Main Prose = claim + 1–2 anchors; Main Table = primary comparison `<=1` metric/cell; Appendix = full grids/SD/CI/hardware):
- **Table recitation:** Stop reading rows aloud in prose. Keep 1–2 load-bearing anchors per claim; route SD/min/CI chains and raw specs to Tables/Appendix.
- **Defensive parentheses & lab chatter:** Lead each paragraph with conclusion and mechanism—not versions, hardware names, run diaries, or stacked parenthetical caveats.
- **AI vocabulary and tics:** Cut puffery (`crucial`, `pivotal`, `delve`, `underscore`, `landscape`, `comprehensive`, `foster`, `tapestry`), `"not just X, but Y"`, rules of three, filler `-ing` tails (`highlighting...`, `ensuring...`), synonym cycling, and dash padding.

**Whole-paragraph rewrite contract:** Ban `search_quote` grafts, semicolon add-ons, and repeated table-note disclaimers. Move specs/grids out first, then rewrite the entire paragraph fresh with plain direct verbs (`is`, `has`, `cuts`, `fails`).
**Anti-regression lock (mandatory):** Bracket edits with `rds paper-audit <paper_dir> --snapshot <tmp.json>` before rewriting and `rds paper-audit <paper_dir> --diff-baseline <tmp.json>` after, blocking dropped `\cite`/`\ref`/numbers or cross-metric regressions.
