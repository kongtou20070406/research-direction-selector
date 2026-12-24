---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Triage -> Blueprint -> Draft -> Review -> Final`)

Write clinical prose grounded in **evidence integrity**, **narrative economy**, and **structural clarity** (`skills/research-gate/references/scientific-taste.md`). Run `rds status --ai`, `rds verify --json`, and `rds review` silently.

## Entry Triage (Three-Track Routing)

Classify drafts ([method-story-guide.md](references/method-story-guide.md)):
- **Track 1 (Method/Evidence)**: Unsupported inference or missing controls -> freeze LaTeX, fix mechanism/control, clear `--tier method`.
- **Track 2 (Structure)**: Fragmented narrative/tables -> rebuild Stage 0 blueprint from `RESULTS.json`, rewrite sections, clear `--tier novelty`.
- **Track 3 (Polish)**: Mechanism & structure `>=4.5/6.0` -> max 2 rounds `--tier exposition` + `--compare <baseline>`.
Never alter objective, data protocol, or budget without approval.

## Daily Revision Loop & Pipeline

- **Stage 0 & Logic**: 1-page `blueprint.md` + `rds brief --init-basis <dir>` + `rds pitch`; then lock a **native-language 1-sentence-per-paragraph plan** (1 plain sentence + "excluded" per para) with the human BEFORE EN `.tex` (AI translates & polishes).
- **Daily Loop (CLI is for AI only)**: Silently log all constraints in 1 `rds issues ingest` call -> `--mode outline|reader` -> update the native-language 1-sentence para plan first (Page-1 firewall: route complexity/norms/rebuttals to §2/§4/Appendix; over page limit = evict details, never word-squeeze) -> 30s sign-off -> `rds brief --paper` rewrite -> `rds verify` + `polish-check` + `flash` audit -> `rds bilingual` + `rds revision-pdf`.
- **Pre-Submission**: `rds review --compact` (2-round stop -> `--mode freeze` or `--rollback tier1|tier2`; `closeread` for symbols/proofs), `rds verify --no-sorry --compact`, `rds bib --fix-dblp`, `latex-typeset`. Rebuttals: [rebuttal.md](references/rebuttal.md).

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
