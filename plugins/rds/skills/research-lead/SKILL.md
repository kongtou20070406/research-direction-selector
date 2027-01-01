---
name: research-lead
description: Direct main-session project supervision, concise plain-language progress check-ins, cross-track prioritization, and automated writing-habit checks adapted from mizorewww/ml-paper-audit. 面向主会话的项目主管汇报、跨支线优先级决策与文本规范核查（遵循 ml-paper-audit 的固定结构化槽位、主会话隔离与机器写作习惯排查）。Do NOT use for pre-coding architecture/loss/recipe vetting (-> research-gate), paper prose drafting (-> paper-write), figure drawing (-> paper-figure-craft), LaTeX typesetting (-> latex-typeset), or recovering lost session context (-> obelisk).
---

# Research Lead

Help the researcher see real progress and make clear decisions without boilerplate or jargon. Run `rds status --ai` silently first so summaries match current artifacts rather than stale notes.

## Supervision Practices

- **Direct updates**: Skip empty status pings; batch 3–5 related probes and report when a batch completes, an assumption breaks, a blocker appears, or a real decision is needed. Use small tables (`<= 5` rows) only when comparing numbers, and 1–2 plain sentences when that is enough.
- **Keep concrete details**: Name the actual model or code change, evaluation split, sample size `n`, baseline with `↑`/`↓` direction, negative evidence, and symmetric options (`A:` vs `B:` with mechanism, cost, and falsification line) only on real tradeoffs.
- **Plain terms**: Keep standard ML and math terms in English (`FP32`, `RoPE`, `linear probe`, `n=256`); refer to active variants by their promoted plain names (`★`/`☆`/`△`) and anonymous probes as relative diffs (`★ + <diff>`), never raw script slugs.
- **Persisted documents**: Keep live chat un-templated (`rds plain --mode chat` is advisory only). Run `rds doc` checks (`rds doc audit`, `rds handoff verify`) on persisted `.md` and `.tex` documents.
