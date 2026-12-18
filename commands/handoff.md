---
name: handoff
description: "Pack a single self-contained handoff block for a new session plus plain-language open decisions."
disable-model-invocation: true
---

# Handoff

Produce a concise handoff so a fresh session can resume immediately without re-reading the old transcript.

Output **one** self-contained fenced code block containing only load-bearing state:
1. **Goal and current focus:** Active repo, branch, and exact files in flight.
2. **Verified facts and negative results:** Concrete numbers with sample size `n`, baseline, direction (`↑`/`↓`), and what was ruled out.
3. **Active background work:** Running jobs, timers, or pending checks (or `none`).
4. **Exact next step:** The first concrete action to execute next.

Outside the code block, list any open decisions waiting on the user in 2–3 plain sentences (omit hashes, raw logs, and internal script codenames unless needed to act).
