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

## Four-Stage Pipeline

- **Stage 0**: 1-page `blueprint.md` (Title, 150w Abstract, 5-line Fig 1; 0 `.tex`) + `rds pitch`; get sign-off first.
- **Stage 1**: Follow [writing-craft.md](references/writing-craft.md) & [pre-llm-specimens.md](references/pre-llm-specimens.md); `rds brief <sec>`. Sole EN `.tex`; run `rds verify --compact`, `rds fig audit`, `flash` page audit, and silent `rds review <dir> --mode reader --compact` before handoff.
- **Stage 2**: `rds review --compact` (`[missing_inference]`, canonical-method; Tier 1 code-audit); clean-room rewrite, `rds polish-check`, re-run `--mode reader --compact`. Hard 2-round stop (`exit 2`) -> `--mode freeze` or `--rollback tier1|tier2` ([gates-and-freeze.md](references/gates-and-freeze.md)).
- **Stage 3**: `rds verify --no-sorry --compact` (`single_tex_source`), `rds bib --fix-dblp`, `latex-typeset`, ZH PDF (`rds bilingual <dir> --export-pending p.md` -> `--apply-zh p.md` -> `rds bilingual <dir>`). Rebuttals: [rebuttal.md](references/rebuttal.md).

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
