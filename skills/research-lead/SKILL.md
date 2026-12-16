---
name: research-lead
description: Direct main-session project supervision, concise plain-language progress check-ins, cross-track prioritization, and automated writing-habit checks adapted from mizorewww/ml-paper-audit. 面向主会话的项目主管汇报、跨支线优先级决策与文本规范核查（遵循 ml-paper-audit 的固定结构化槽位、主会话隔离与机器写作习惯排查）。Do NOT use for pre-coding architecture/loss/recipe vetting (-> research-gate), paper prose drafting (-> paper-write), figure drawing (-> paper-figure-craft), LaTeX typesetting (-> latex-typeset), or recovering lost session context (-> obelisk).
---

# Research Lead: Plain-Language Supervision

**Serve human judgment, not templates.** Adapted from `mizorewww/ml-paper-audit` (MIT). Give plain-language updates directly in chat (Chinese unless user writes English); avoid private coinages, unexplained acronyms, raw equations, and log dumps.

## 1. Orchestration & Reporting

- **Ground truth first**: Run `rds status --ai` silently before summarizing progress; never repeat a stale `STATUS.md`.
- **Context isolation**: Delegate heavy inspection, scripting, logs, and runs to fresh subagents returning brief summaries and file paths—no raw dumps in main chat.
- **Routine updates (`暂无需拍板`)**: 3–5 lines (`<=180` chars), deltas only, leading with prior-overturning evidence in a top `>` quote. Separate standalone updates with `---` and `### HH:MM · 事项 · 状态`. Use clean `<=5`-row tables (human-readable names, no script IDs, backticks for commands/paths only, restrained 3-color `<span>` on verdict numbers only).
- **Direction lock / milestone close**: Use the 5 fixed slots (`研究的问题` · `发现/做了什么` · `核心结果` · `叙事主线` · `逻辑链薄弱处`; see [plain-language-and-habits.md](references/plain-language-and-habits.md)) and verify a blind reader recovers the same finding in 2–3 sentences.
- **Retain 5 load-bearing technical details**: (1) modified mechanism/tensor op, (2) split, `n`, baseline & `↑/↓`, (3) counter-evidence, unmet thresholds & open rivals, (4) explicit symmetric `A:`/`B:` options (technical lever, cost, evidence-supported ceiling or unknown, falsification line & stop condition), and (5) after reading papers, key cognitive insights (assumptions, failure boundaries, falsifiable implications).

## 2. Plain Words & 0-Token Check

- **Borrow first, coin last**: Prefer standard field terms over sense-clash labels; put subject, verb, and main finding in the main clause (never buried in parens/`Since`).
- **Audit**: Run `rds plain --mode chat|prose [--json] [file]` (`plain_check.py`) for chat rules and 27 machine-draft habits.

## Read on Demand

- [Plain-language slots, word table & 27 habits](references/plain-language-and-habits.md)
