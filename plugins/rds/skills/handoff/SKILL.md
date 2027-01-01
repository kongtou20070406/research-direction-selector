---
name: handoff
description: "Pack a 4-column anti-fossilization handoff block for a new session plus plain-language open decisions."
disable-model-invocation: true
---

# Handoff

Produce a concise 4-column handoff so a fresh session resumes immediately without turning guesses into facts.

Output **one** self-contained fenced markdown block with active repo/branch and these exact 4 `##` headings:
1. `## Verified Facts`: Observed numbers (`n`, baseline, `↑`/`↓`), active jobs, and ruled-out dead ends; **every bullet MUST carry a raw pointer** (`file:line`, `run_id`/receipt, `RESULTS.json`, or `obelisk:`). Never assert `LOCKED` without a pointer.
2. `## Agent Inferences`: Working hypotheses, untested causes, and draft plans — never promoted into `Verified Facts` by repetition without new evidence.
3. `## Open Conflicts`: Unresolved contradictions or active `challenges` edges in `program.json` (or `none`).
4. `## Unverified Criteria` + `Exact Next Step`: Unrun acceptance/falsification checks, then the single concrete next action.

Verify silently with `rds program handoff-check <handoff.md> [--prev <prev.md>] [--root .]` (which automatically enforces `rds doc audit` sequential readability and zero AI smell). Outside the code block, list open user decisions in 2–3 plain sentences (no hashes, raw logs, or internal script codenames).
