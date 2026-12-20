---
name: abstract
description: "Rewrite or audit a paper abstract along a 4-beat causal funnel with snapshot anti-regression and EN/ZH diffs."
disable-model-invocation: true
---

# Abstract

Rewrite or audit the target abstract strictly along four beats with one unbroken causal story (`<=200w` on 2-column venues):

1. **Problem:** State the concrete unsolved scientific or technical problem in field-native terminology.
2. **Causal motivation (why closest prior fails):** Credit where the closest prior works, then pinpoint the exact mechanism or regime where it breaks—never a side survey or bookkeeping list.
3. **Core insight & mechanism:** State the single unifying insight and operational change in zero-math plain verbs—stripped of equations, constants, tensor shapes, inference scheduling modes, and hardware trivia.
4. **Results (minimal, load-bearing):** Keep only 0–3 decisive anchor numbers plus the honest operating boundary; leave secondary decimals, multi-seed SDs, and full grids to Tables/Body.

Rules:
- Lead with verified insight and concrete verbs; ban coined compound jargon, lawyer-caveat padding, inference scheduling modes, and lab bookkeeping.
- Keep claims bounded by verified results; never inflate scope, strawman baselines, or drop negative boundaries.
- **Anti-regression lock:** Run `rds paper-audit <paper_dir> --snapshot <tmp.json>` before rewriting and `--diff-baseline <tmp.json> --stage story` (or default `language` for tight copyedits) after.
- Show clean English/Chinese diffs (flagging any shifted claim) before overwriting, and emit full-draft revision walkthroughs via `rds revision-pdf <new.pdf> --spec <rev.json>`.
