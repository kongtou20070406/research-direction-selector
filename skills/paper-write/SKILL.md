---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Triage -> Blueprint -> Pilot -> Body -> Review -> Freeze`)

Anchor manuscripts to verified numbers, clear structure, and sequential prose (`skills/research-gate/references/scientific-taste.md`). Run `rds status --ai`, `rds verify --json`, `rds behavior`, and `rds review` silently.

## Entry Triage

Route each draft ([method-story-guide.md](references/method-story-guide.md)):
- **Method/evidence gap**: Freeze LaTeX, test 0-GPU mechanism/proof improvements (`rds paper decide`, strengthen over narrowing), clear `--tier method`.
- **Structure gap**: Clarify the argument (`rds paper curate`), reorganize, clear `--tier novelty`.
- **Polish**: Once method & structure hold (`>= 4.5/6.0` via `--scored`), run `<= 2` rounds of `--tier exposition` + `--compare`.
- **Open research**: Unless `--deadline`/`deadline_freeze: true`, surface `/unify` and `/lakatos` simplifications with edits.

## Staged Drafting (AI-Only CLI; No One-Shot `.tex`)

- **Blueprint (`rds paper curate`)**: Answer open method/proof questions first. Show a short card (contrast, minimal example, Main `3–5`/Appendix split, 1-sentence summary) + `--mode pitch`; record `rds paper grant --scope wave1` before canonical `.tex` edits (stage in `.rds/candidates/`).
- **Pilot (`Abstract` + `§1–§2`)**: Draft `Abstract` (`<= 200w`) & `§1–§2` first (`<= 2` files/turn) via `rds brief --paper`; clear `rds doc audit`, `rds verify --stage wave1`, and `--mode causal --waves wave1` before later sections (`3–8L` theorems).
- **Review & freeze**: Run `rds issues ingest`, `rds verify`, `--mode reader` -> `review_stanford.md` (**never silently delete sentences—ask Keep/Move/Delete**). Cap self-review at 2 rounds per evidence state (`rds review --compact` -> `freeze`/`--rollback`), then clear `rds verify --no-sorry --compact`, `rds bib --fix-dblp`, `latex-typeset`, `rds bilingual`, `rds revision-pdf`.

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
