---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Entry Triage -> Blueprint -> Draft -> Tiered Revision -> Final Edition`)

Draft and revise prose directly for human readers (`Claim == Evidence`: clinical exposition grounded in `skills/research-gate/references/scientific-taste.md`). Run `rds status --ai`, `rds verify --json`, and `rds review` silently; report only verified findings and decisions.

## Existing-Manuscript Entry Protocol (Three-Track Routing)

For an existing draft, classify the primary bottleneck before editing `.tex` (or follow `recommended_track` from `rds review`; details in [method-story-guide.md](references/method-story-guide.md)):
- **Track 1 (Method & Evidence Upgrade)**: Ad-hoc switches, legacy tasks, or missing controls -> freeze LaTeX (archive baseline), unify the algorithm and run decisive controls, then clear `rds review --tier method`.
- **Track 2 (Structural Refactoring)**: Method converged, but narrative or table hierarchy is fragmented -> rebuild the Stage 0 blueprint from `RESULTS.json`, rewrite affected sections, then clear `rds review --tier novelty`.
- **Track 3 (Bounded Polish)**: Method and structure locked (`>= 4.5 / 6.0` baseline) -> run at most 2 rounds of `rds review --tier exposition` verified by `rds review --compare <baseline>`.

## Stage 0 — Bilingual Scope Blueprint (EN + ZH in One Markdown; Approval Required)

Before writing LaTeX or figures, submit a single **bilingual (Chinese + English) Markdown blueprint** ([method-story-guide.md](references/method-story-guide.md)) locking: (1) core claim and switch-free unified method (`<= 4` plain sentences); (2) preconditions and failure scope; (3) exclusion list of superseded experiments and variants; (4) exhibit skeleton (Figure 1, one Main Results table, one Ablation table, optional Efficiency/Scaling table — one question per table); (5) one-sentence thesis per section. Await author approval and run `rds pitch --archetype auto` on Page 1.

## Stage 1 — Primary-Language Draft & Compiled-Page Self-Audit

Read [writing-craft.md](references/writing-craft.md) and [pre-llm-specimens.md](references/pre-llm-specimens.md). Draft English from `RESULTS.json`; defer venue page squeezing and the standalone Chinese edition to Stage 3. Before sharing or blind review, run `rds verify --json` and `rds fig joint --paper <tex> --pdf <paper.pdf> --page 1`, then render and inspect all main-body PDF pages as a first-time reader.

## Stage 2 — Automated Tiered Loop & Rollback (Max 2 Rounds/Tier)

Advance automatically inside an approved tier (`revise -> verify -> page self-audit -> cold rds review --tier <active>`), reporting a unified 1–6 **`scoreboard`** (`overall_score_6` / `composite_score_6` vs. `best_score_6` plus `method`, `novelty`, `exposition`):
- **Tier 1 (`--tier method`) -> Tier 2** when `method >= 4.5` with zero major blockers (run `--mode code-audit --code <dir> --with-paper` once, then `--recheck`).
- **Tier 2 (`--tier novelty`) -> Tier 3** when `novelty >= 4.5` with zero structural blockers.
- **Tier 3 (`--tier exposition`) -> Stage 3** when `exposition >= 4.5`, `ai_slop_risk == low`, and `--compare <baseline>` clears. Quarantine caveats in Limitations/Appendix; rewrite paragraphs cleanly rather than swapping punctuation.
- **Controlled Rollback**: Tier 3 never runs ad-hoc experiments alone; if `escalation_needed` (`rollback_to_tier2|rollback_to_tier1`), `SCORE_REGRESSION_REVERT`, or `REVIEW_ROUND_CAP` fires, halt for author decision (`rds review <target> --rollback tier1|tier2`). Preserve drafts `>= 4.5` for `--compare`.

## Stage 3 — Final Typesetting & Standalone Chinese Edition

After all three tiers clear (`--tier all` / `--mode freeze`): run `rds verify --no-sorry` and `rds bib --fix-dblp`; finalize layout via `latex-typeset`; then draft `latex/sections_zh/*.tex` independently in formal academic Chinese (retaining standard ML terms in English). Rebuttals: [rebuttal.md](references/rebuttal.md).

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story guide](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
