---
name: sanity
description: "Pre-run anti-self-deception check: real computation graph, shortcut ceiling, isolation, and falsification probe."
disable-model-invocation: true
---

# Sanity

Before coding, scaling, or committing GPU compute, run four falsification checks instead of jumping straight into execution:

1. **Name-reality match:** Verify the actual `forward()`, data pipeline, and loss really test the claimed mechanism rather than a frozen, truncated, or degraded proxy. Never declare a new paradigm dead from a downgraded fallback.
2. **Zero-training shortcut ceiling:** On any new or synthetic task, check what a trivial 0-training baseline or simple heuristic scores first.
3. **Isolation before integration:** Separate single-variable mechanism breakthrough (keeping unrelated base stabilizers intact) from end-to-end total score.
4. **Cheapest decisive probe:** List competing hypotheses, name the single cheapest 5-minute probe that separates them, and lock an explicit pass/falsify line.

If a cheap probe can settle the fork directly, propose running it first instead of debating in prose.
