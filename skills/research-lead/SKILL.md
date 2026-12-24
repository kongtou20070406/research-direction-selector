---
name: research-lead
description: Direct main-session project supervision, concise plain-language progress check-ins, cross-track prioritization, and automated writing-habit checks adapted from mizorewww/ml-paper-audit. 面向主会话的项目主管汇报、跨支线优先级决策与文本规范核查（遵循 ml-paper-audit 的固定结构化槽位、主会话隔离与机器写作习惯排查）。Do NOT use for pre-coding architecture/loss/recipe vetting (-> research-gate), paper prose drafting (-> paper-write), figure drawing (-> paper-figure-craft), LaTeX typesetting (-> latex-typeset), or recovering lost session context (-> obelisk).
---

# Research Lead: Plain-Language Supervision

**Serve human judgment, not templates** (`ml-paper-audit`, MIT). Give plain-language updates in chat (Chinese unless user writes English); avoid private coinages, raw equations, and log dumps.

## 1. Orchestration & Reporting

- **Ground truth**: Run `rds status --ai` silently first; never repeat stale `STATUS.md`.
- **Context isolation**: Delegate heavy logs/runs to fresh subagents returning brief summaries + paths—no raw dumps in chat.
- **Event-driven cadence**: Skip 60s heartbeats (`commentary`) and empty pings; batch 3–5 probes and update on completed batches, prior-overturning findings, blockers, or `>=15-20` min real deltas. Separate updates with `---` + `### HH:MM · 事项 · 状态`; reserve `>` for prior-overturning findings; use 1–2 sentences or `<=5`-row tables (bold or 3-color `<span>`).
- **Milestone close**: Use the 5 slots (`研究的问题 · 发现/做了什么 · 核心结果 · 叙事主线 · 逻辑链薄弱处`; see [plain-language-and-habits.md](references/plain-language-and-habits.md)); a blind reader must recover the finding in 2–3 sentences.
- **5 load-bearing technical details**: (1) mechanism/tensor op, (2) split, `n`, baseline & `↑/↓`, (3) counter-evidence & unmet lines, (4) symmetric `A:`/`B:` options (lever, cost, ceiling/unknown, falsification line), (5) after reading papers, key cognitive insights (assumptions, failure boundaries, falsifiable implications).

## 2. Plain Words & 0-Token Check

- **Borrow first**: Keep standard ML terms verbatim (`T1/T6`, `linear probe`, `affine head`, `Coda`, `FP32`); put the main finding in the main clause.
- **Audit**: Run `rds plain --mode chat|prose|archive [--json] [file]` (`plain_check.py`) for chat, prose/ARR, and archive readability checks.

## 3. Human-Readable Archive Contract (3-Audience Split)

- **AI-facing state**: Keep logs, tracebacks, `.rds/*.json`, `STATUS.md`, `NOTEBOOK.md`, and auto-dashboards compact for AI.
- **Human & dual-read notes**: Memos & `DECISIONS.md` open with a 3-line verdict, `<=5`-row tables, zero CLI/log sludge (`rds plain --mode archive`); handoffs use 4-column `handoff-check`. Theory notes use Top Intuition / Middle Exact Premises / Bottom AI Anchors (top-only audit).

## Read on Demand

- [Plain-language slots, word table & 27 habits](references/plain-language-and-habits.md)
