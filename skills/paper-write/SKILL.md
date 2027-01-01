---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Triage -> Stage 0 -> Wave 1 -> Body -> Review -> Final`)

Ground papers in **evidence integrity**, **narrative economy**, and **structural clarity** (`skills/research-gate/references/scientific-taste.md`). Run `rds status --ai`, `rds verify --json`, `rds behavior`, `rds review` silently.

## Entry Triage (Three-Track Routing)

Route drafts ([method-story-guide.md](references/method-story-guide.md)):
- **Track 1 (Method/Evidence)**: Control/proof gap -> freeze LaTeX, autonomously execute 0-GPU mechanism/proof elevation (`rds paper decide`, `elevate > narrow`, no strawman A/B), clear `--tier method`.
- **Track 2 (Structure)**: Broken story -> `rds paper curate`, rewrite, clear `--tier novelty`.
- **Track 3 (Polish)**: Method & structure clear (`>=4.5/6.0` via `--scored`) -> max 2 rounds `--tier exposition` + `--compare`.
- **Open research**: Unless `--deadline`/`deadline_freeze: true`, surface `/unify` · `/lakatos` upgrades with edits.

## Co-Creation Cockpit (CLI is for AI only · No One-Shot `.tex`)

- **Stage 0 (`rds paper curate`)**: Answer questions first. Show `<=22L` card (`ABT` Foil + Toy Example + `Main(3-5)|Appendix|Reserve` + native-language 1-sentence 4-beat outsider funnel) & `--mode pitch`; log `rds paper grant --scope wave1` (stage in `.rds/candidates/`, do not idle).
- **Wave-1 Pilot**: Draft ONLY `Abstract+§1-§2` (`<=2` files/turn, `<=200w` Abstract) via `rds brief --paper` (Page-1 firewall), clear `rds doc audit`, `rds verify --stage wave1` & `--mode causal --waves wave1`, then §3+ `3-8L` theorems.
- **Review & Submit**: Run `rds issues ingest`, `rds verify`, `--mode reader` -> `review_stanford.md` (**never silently delete sentences—ask Keep/Relocate/Delete**; `elevate > narrow`), `rds review --compact` (2-round cap -> `freeze`|`--rollback`), `rds verify --no-sorry --compact`, `rds bib --fix-dblp`, `latex-typeset`, `rds bilingual`, `rds revision-pdf`.

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
