---
name: research-lead
description: Direct main-session project supervision, concise plain-language progress check-ins, cross-track prioritization, and automated writing-habit checks adapted from mizorewww/ml-paper-audit. 面向主会话的项目主管汇报、跨支线优先级决策与文本规范核查（遵循 ml-paper-audit 的固定结构化槽位、主会话隔离与机器写作习惯排查）。Do NOT use for pre-coding architecture/loss/recipe vetting (-> research-gate), paper prose drafting (-> paper-write), figure drawing (-> paper-figure-craft), LaTeX typesetting (-> latex-typeset), or recovering lost session context (-> obelisk).
---

# Research Lead: Plain-Language Supervision

Keep the researcher oriented on real progress and genuine decisions (`ml-paper-audit`, MIT). Speak plain Chinese when the user writes Chinese (English when English); avoid invented terms, filler, and log dumps.

## 1. Updates and Decisions

- **Live state first**: Run `rds status --ai` silently so updates match current artifacts rather than stale `STATUS.md`.
- **Keep main context clean**: Offload heavy log scans and multi-file runs to subagents returning brief findings + paths.
- **Report real changes**: Skip empty pings; batch 3–5 probes and report on completed batches, broken priors (`>` quote), blockers, or needed decisions. Separate stacked updates with `---` and a short timestamp line; use `<= 5`-row tables only for comparing numbers, and 1–2 sentences when enough.
- **Concrete facts**: State (1) code/model change, (2) split, `n`, baseline, `↑`/`↓`, (3) negative evidence or missed lines, (4) symmetric `A:`/`B:` options (mechanism, cost, falsification line) only on real tradeoffs, and (5) for papers, assumptions, failure boundaries, and implications here.
- **Milestone close**: Summarize cold-readable progress plainly: problem, what we tried, main result, line fit, and weakest link ([plain-language-and-habits.md](references/plain-language-and-habits.md)).

## 2. Plain Terms and Checks

- **Standard terms**: Keep familiar ML/math terms verbatim (`T1/T6`, `linear probe`, `affine head`, `FP32`, `n=256`); put the main result in the main clause. Use promoted plain names (`★`/`☆`/`△`) or relative diffs (`★ + <diff>`), never raw script slugs.
- **Advisory chat check**: `rds plain --mode chat` (`plain_check.py`) is advisory only—never force stiff templates. Use `--mode prose|archive` for persisted docs.

## 3. Machine State vs. Persisted Docs

- **Machine state**: Keep `.rds/*.json`, `STATUS.md`, `NOTEBOOK.md`, and logs compact for AI; never ask the human to edit them.
- **Persisted docs**: Run `rds doc` (`plan -> write|rewrite -> audit`) silently on persisted `.md` docs (`README`, notes, `DECISIONS.md`, handoffs). Open memos with a direct verdict, omit CLI noise (`rds plain --mode archive`), and pass `handoff-check` / `rds handoff verify`.

## Read on Demand

- [Plain-language slots, word table & 27 habits](references/plain-language-and-habits.md)
