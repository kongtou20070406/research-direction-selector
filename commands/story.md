---
name: story
description: "Audit single-thread paper narrative alignment and field-native terminology across sections."
disable-model-invocation: true
---

# Story

Check whether accumulated edits or reviewer patches have bent the paper into a different story or smuggled non-standard phrasing.

1. **State the one-line spine:** `Problem -> Failure Mechanism -> Core Idea -> Key Inversion/Boundary -> Payoff`.
2. **Audit drift across sections:** Check the Abstract, Introduction, Method, Experiments, and Conclusion against that single spine. Flag any sentence or paragraph that drags the reader into a side topic (such as turning a mechanism paper into a systems or compression paper) or stacks patch-on-patch caveats.
3. **Audit terminology nativeness:** Flag local or invented phrases that top venues in this subfield do not use, and replace them with established literature terms.
4. **Align before editing:** Return a compact diagnosis table (location, drift or term issue, proposed fix) plus the aligned rewrite of the key narrative bridge; wait for confirmation before broad edits unless the user asked to apply immediately.
