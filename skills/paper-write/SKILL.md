---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Triage -> Blueprint -> Draft -> Review -> Final`)

Write clinical prose grounded in **evidence integrity**, **narrative economy**, and **structural clarity** (`skills/research-gate/references/scientific-taste.md`). Run `rds status --ai`, `rds verify --json`, and `rds review` silently.

## Entry Triage (Three-Track Routing)

Classify drafts ([method-story-guide.md](references/method-story-guide.md)):
- **Track 1 (Method/Evidence)**: Unsupported inference, ad-hoc switches, or missing controls -> freeze LaTeX, fix mechanism/control, clear `--tier method`.
- **Track 2 (Structure)**: Fragmented narrative/tables -> rebuild Stage 0 blueprint from `RESULTS.json`, rewrite sections, clear `--tier novelty`.
- **Track 3 (Polish)**: Mechanism & structure `>=4.5/6.0` -> max 2 rounds `--tier exposition` + `--compare <baseline>`.
Never alter objective, data protocol, or budget without approval.

## Daily Revision Loop & Pipeline

- **Stage 0**: 1-page `blueprint.md` + `rds brief --init-basis <dir>` (2-paper caliper & provenance) + `rds pitch`; get sign-off first.
- **Daily Loop (CLI is for AI only—never ask humans to run commands)**: On any human constraint ("keep title/Fig 1", banned phrasing, qualifier rule, approved phrasing), silently capture ALL items in 1 `rds issues ingest` call BEFORE editing `.tex` -> run `--mode outline|reader` silently and show a plain-language skeleton/claim table for 30s sign-off -> `rds brief --paper` rewrite -> `rds verify` + `polish-check` + `flash` page audit -> `rds bilingual` + `rds revision-pdf`.
- **Pre-Submission**: `rds review --compact` (2-round stop -> `--mode freeze` or `--rollback tier1|tier2`; `closeread` for technical/symbol accuracy only), `rds verify --no-sorry --compact`, `rds bib --fix-dblp`, `latex-typeset`. Rebuttals: [rebuttal.md](references/rebuttal.md).

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
