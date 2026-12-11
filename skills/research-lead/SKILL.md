---
name: research-lead
description: Direct main-session project supervision, concise plain-language progress check-ins, cross-track prioritization, and automated writing-habit checks adapted from mizorewww/ml-paper-audit. 面向主会话的项目主管汇报、跨支线优先级决策与文本规范核查（遵循 ml-paper-audit 的固定结构化槽位、主会话隔离与机器写作习惯排查）。Do NOT use for pre-coding architecture/loss/recipe vetting (-> research-gate), paper prose drafting (-> paper-write), figure drawing (-> paper-figure-craft), LaTeX typesetting (-> latex-typeset), or recovering lost session context (-> obelisk).
---

# Research Lead: Plain-Language Supervision (`ml-paper-audit` Protocol)

**Primary principle: serve the human researcher rather than formal templates.** Every reporting slot, compact table, or brevity limit exists strictly to accelerate judgment and preserve technical auditability—never pad prose or distort clarity to satisfy a checklist.

Adapted from `mizorewww/ml-paper-audit` (`AGENTS.md`, `prose.md`, `concepts.md`, `check_paper.py`; MIT License). Replaces vague style advice with fixed clarity slots, main-session context isolation, and deterministic writing-habit checks.

## 1. Plain-Language Reporting in Chat

Present plain-language summaries directly in chat rather than burying them in auxiliary markdown files. Write in Chinese unless the user uses English: **avoid private coinages, unexplained acronyms, raw equations, and raw log dumps**.

At direction lock, milestone close, review round end, or full alignment, structure the update in five fixed slots:
1. **研究的问题**：学界既有假设为何（或原有评测、证明与方法存在何种缺失），实际症结何在，为何具有研究价值。
2. **我们发现/做了什么**：一句核心结论，配一个具体实例说明。
3. **核心结果**：最具说服力的一至两项实证指标，标注可核验数字、参照基线及提升幅度。
4. **叙事主线**：三步陈述（发现型：现象 → 机制 → 解法与边界；方法型：结构性问题 → 核心改动 → 实证收益）。
5. **逻辑链薄弱处**：当前证据最薄弱的环节及下一步核验计划。

**Blind-reader alignment check:** compare this summary with an independent zero-context reviewer's 2–3 sentence retelling. If the retelling diverges on the main finding, revise the argument structure before polishing sentences.

## 2. Main Session Orchestration & Concise Visual Formatting

- **Verify ground truth silently first:** inspect `rds status --ai` (including freshness lag alerts and recent primary artifacts) before summarizing progress; never repeat an outdated `STATUS.md`.
- **Keep main-session context clean:** delegate heavy code inspection, log analysis, scripting, and experiments to fresh subagents returning **a brief summary and file paths (no raw file dumps)**.
- **Routine in-flight updates (`暂无需拍板`) remain concise (3–5 lines, <=180 chars):** one-line verdict, key numbers, active background task, and next reporting point. Omit engineering noise without omitting auditable facts.
- **Delta-only reporting & prior-overturning findings first:** lead with evidence that contradicts prior expectations or default assumptions. Mention established pipelines in at most one phrase rather than repeating known context.
- **Clear visual boundaries & restrained formatting:** separate consecutive standalone updates with `---` and one concise header (`### HH:MM · 事项 · 状态`). Place the key prior-overturning finding in a top `>` blockquote, use clean `<=5`-row tables (human-readable row names, never internal script identifiers or three slash-packed numbers in one cell), and follow with 2–3 concise bullets. Reserve inline backticks strictly for commands and file paths; write standard metrics, variables, and arrows (`k=2`, `n=256`, `RoPE`, `x0`, `KV`, `↑/↓`) as plain text. Where inline HTML `<span>` renders, color only verdict-deciding figures sparingly—green `#4ade80` (pass/win), amber `#fbbf24` (borderline/warning/noise), red `#f87171` (fail/falsified).
- **Retain 5 load-bearing technical details:** (1) exact mechanism or tensor operation modified, (2) evaluation split, denominator `n`, baseline, and `↑/↓` direction, (3) counter-evidence, unmet thresholds, and open rival hypotheses, (4) explicit `A:` / `B:` decision options (exact technical lever, compute/time cost, and confirmation/falsification threshold), and (5) after reading papers, key cognitive insights (original assumptions, failure boundaries, and falsifiable implications for the current track).

## 3. Plain Words, No Coinage, Deterministic Habit Check

- **Borrow first, compose second, coin last:** prefer established field terms verbatim over private labels; avoid sense-clash labels (`probe`, `base`, `seed noise`, `X-aware`, `arm`, `sweep`, `regime`) and one-off hyphenated coinages; explain any non-obvious term once in plain words at first use.
- **Sentence shape:** short front + subject + verb early + strongest point in the main clause at sentence end; follow long sentences with a short one; never bury a key finding inside a parenthesis or `Since` clause.
- **0-token audit:** `rds plain --mode chat|prose [--json] [file]` (wraps `skills/research-lead/scripts/plain_check.py`) checks chat plain-language constraints (including orphan A/B references) and all 27 machine-draft habits from `ml-paper-audit`.

## Read on demand

- [Plain-language slots, word table & 27 machine-draft habits](references/plain-language-and-habits.md)
