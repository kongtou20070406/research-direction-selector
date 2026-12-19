---
name: abstract
description: "Rewrite or audit a paper abstract along a 4-beat funnel with snapshot anti-regression and EN/ZH diffs."
disable-model-invocation: true
---

# Abstract

Rewrite or audit the target abstract strictly along four beats with one unbroken story (`<=200w` on 2-column venues):

1. **Problem:** State the open scientific or technical problem in field-native terminology.
2. **Motivation / failure of prior work:** Name the core mechanism behind why current approaches fail, not a side survey or bookkeeping list.
3. **What we do:** Present the single core idea or structural mechanism in zero-math plain verbs—stripped of equations, constants, tensor shapes, inference scheduling modes, and hardware trivia.
4. **Results (minimal):** Keep only 0–3 load-bearing anchor numbers plus the honest operating boundary; leave secondary decimals, multi-seed SDs, and full tables to the body.

Rules:
- Enforce zero-math plain verbs and established literature terms; ban coined compound jargon, inference scheduling modes, and lab bookkeeping (clip counts, resampling noise, script internals).
- Keep claims bounded by verified results; never inflate scope or drop negative boundaries.
- **Anti-regression lock:** Run `rds paper-audit <paper_dir> --snapshot <tmp.json>` before rewriting and `rds paper-audit <paper_dir> --diff-baseline <tmp.json>` after to block dropped `\cite`/`\ref`/numbers or cross-metric regressions.
- Show clean English and Chinese diffs (and flag any shifted claim) before overwriting files.
