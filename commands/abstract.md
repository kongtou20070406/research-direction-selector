---
name: abstract
description: "Rewrite or audit a paper abstract along a 4-beat causal funnel with snapshot anti-regression and EN/ZH diffs."
disable-model-invocation: true
---

# Abstract

Rewrite or audit the target abstract along four beats in one unbroken paragraph (`130–190w` target, `<=200w` ceiling across 1-col & 2-col venues, `4–6` sentences, max sentence `<=42w`, `<=1,920` arXiv chars):

1. **Problem:** State the concrete unsolved problem in field-native terminology.
2. **Causal motivation:** Credit where the closest prior works, then pinpoint why it breaks—never a side survey or bookkeeping list.
3. **Core insight & mechanism:** State the unifying insight and operational change in zero-math plain verbs—no equations, constants, tensor shapes, inference scheduling modes, or hardware trivia.
4. **Results (minimal):** Keep only 0–3 load-bearing anchor numbers plus the honest boundary; leave secondary decimals, multi-seed SDs, and full tables to the body.

Rules:
- Lead with verified insight and concrete verbs; ban coined compound jargon, `(including ...)` side-extension stuffing, lawyer-caveat padding, inference scheduling modes, and lab bookkeeping (relocate sub-extensions to §1/Body).
- Keep claims bounded by verified results; never inflate scope, strawman baselines, or drop negative boundaries.
- **Anti-regression lock:** Run `rds paper-audit <paper_dir> --snapshot <tmp.json>` before rewriting and `rds paper-audit <paper_dir> --diff-baseline <tmp.json>` after (add `--stage story` when trimming).
- Show clean EN/ZH diffs before overwriting, and emit full revision walkthroughs via `rds revision-pdf <new.pdf> --spec <rev.json>`.
