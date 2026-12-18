---
name: abstract
description: "Rewrite or audit a paper abstract along a 4-beat funnel and show EN/ZH diffs before editing."
disable-model-invocation: true
---

# Abstract

Rewrite or audit the target abstract strictly along four beats with one unbroken story:

1. **Problem:** State the open scientific or technical problem in field-native terminology.
2. **Motivation / failure of prior work:** Name the core mechanism behind why current approaches fail, not a side survey or bookkeeping list.
3. **What we do:** Present the single core idea or structural mechanism, stripped of tensor shapes, hardware specs, and implementation trivia.
4. **Results (minimal):** Keep only 2–3 load-bearing anchor numbers plus the honest operating boundary; leave secondary decimals, multi-seed SDs, and full tables to the body.

Rules:
- Never open with lab bookkeeping (clip counts, resampling noise, or script internals).
- Keep claims bounded by verified results; never inflate scope or drop negative boundaries.
- Show clean English and Chinese diffs (and flag any shifted claim) before overwriting files.
