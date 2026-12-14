---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Entry Triage -> Blueprint -> Draft -> Tiered Revision -> Final Edition`)

Draft for human peers under three standards: **evidence integrity**, **narrative economy**, and **structural clarity** (clinical prose; `skills/research-gate/references/scientific-taste.md`). Run `rds status --ai`, `rds verify --json`, and `rds review` silently; report only verified findings and decisions.

## Existing-Manuscript Entry Protocol (Three-Track Routing)

Classify the bottleneck before editing `.tex` (or follow `recommended_track` from `rds review`; [method-story-guide.md](references/method-story-guide.md)):
- **Track 1 (Method & Evidence Upgrade)**: Unsupported inference, ad-hoc switches, dead tricks, or missing controls -> freeze LaTeX, simplify/unify mechanism or run a minimal discriminating test, clear `rds review --tier method`.
- **Track 2 (Structural Refactoring)**: Mechanism converged, but narrative, evidence placement, or table hierarchy is fragmented -> rebuild Stage 0 blueprint from `RESULTS.json`, rewrite affected sections, clear `rds review --tier novelty`.
- **Track 3 (Bounded Polish)**: Mechanism and structure locked (`>= 4.5 / 6.0`) -> max 2 rounds of `rds review --tier exposition` verified by `rds review --compare <baseline>`.
Do not change research objective, data protocol, or experiment budget without authorization.

## Stage 0 — Bilingual Scope Blueprint (EN + ZH in One Markdown; Approval Required)

Submit one bilingual (ZH + EN) blueprint ([method-story-guide.md](references/method-story-guide.md)) and run `rds pitch --archetype auto`: state the unresolved discrepancy, switch-free operation, expected consequence, nearest rival, preconditions, failure scope, exclusion list, exhibit skeleton (1 question/table; 1 role/major figure), and section theses. Await approval.

## Stage 1 — Primary-Language Draft & Compiled-Page Self-Audit

Read [writing-craft.md](references/writing-craft.md) and [pre-llm-specimens.md](references/pre-llm-specimens.md); pull section cards via `rds brief <section>`. Draft English as sole authoritative `.tex` source (`rds bilingual <dir>` builds collapsible ZH/EN HTML anytime); defer page squeezing to Stage 3.
- Keep prose clinical (zero blog tone, badges, or result ledgers); keep abstract selective, body parens `< 15/1k`, spec clutter in Setup/Appendix, and exact `contributions` vs `findings` lead-ins ([gates-and-freeze.md](references/gates-and-freeze.md)).
- Run `rds verify --compact` and `rds fig joint --paper <tex> --pdf <paper.pdf> --page 1`, then inspect compiled pages via a read-only `flash` visual subagent (<=300-word defect table).

## Stage 2 — Automated Tiered Loop, Subagent Revision & Rollback (Max 2 Rounds/Tier)

Advance inside an approved tier (`revise -> verify --compact -> flash page audit -> cold rds review --tier <active> --compact`), freezing blind reconstructions first and tracking the 1–6 `scoreboard`:
- **Tier 1 (`--tier method`) -> Tier 2** (`method >= 4.5`, 0 major blockers; run `--mode code-audit --code <dir> --with-paper` once, then `--recheck`).
- **Tier 2 (`--tier novelty`) -> Tier 3** (`novelty >= 4.5`, 0 structural blockers).
- **Tier 3 (`--tier exposition`) -> Stage 3** (`exposition >= 4.5`, `ai_slop_risk == low`, `--compare <baseline>` passes without diluting counterevidence).
- **Subagent Isolation & Rollback**: Keep the main session as chief editor—pack dirty sections via `rds brief <sec> --paper <dir> --out` for same-tier (`self`/`inherit`) section subagents (parallel on disjoint `.tex` files, serial on shared files), hand off windows via `rds brief --handoff <dir>`, and halt on `escalation_needed != none` / `SCORE_REGRESSION_REVERT` / `REVIEW_ROUND_CAP` (`--rollback tier1|tier2`).

## Stage 3 — Final Typesetting & Single-Source Bilingual HTML

After all tiers clear (`--tier all` / `--mode freeze`): run `rds verify --no-sorry --compact` and `rds bib --fix-dblp`; polish layout via `latex-typeset`; refresh `paper_bilingual_zh_en.html` via `rds bilingual <dir>` (skip standalone ZH PDF unless targeting a Chinese venue). Rebuttals: [rebuttal.md](references/rebuttal.md).

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story guide](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
