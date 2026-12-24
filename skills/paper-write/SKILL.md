---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Triage -> Blueprint -> Draft -> Review -> Final`)

Write insight-led papers for zero-background readers grounded in **evidence integrity**, **narrative economy**, and **structural clarity** (`skills/research-gate/references/scientific-taste.md`). Run `rds status --ai`, `rds verify --json`, `rds behavior`, `rds review` silently.

## Entry Triage (Three-Track Routing)

Classify drafts ([method-story-guide.md](references/method-story-guide.md)):
- **Track 1 (Method/Evidence)**: Missing controls/inference -> freeze LaTeX, fix mechanism, clear `--tier method`.
- **Track 2 (Structure)**: Fragmented narrative -> rebuild silent `blueprint.md` from `RESULTS.json`, rewrite, clear `--tier novelty`.
- **Track 3 (Polish)**: Method & structure `>=4.5/6.0` -> max 2 rounds `--tier exposition` + `--compare <baseline>`.
Never alter objective, data protocol, or budget without approval.

## Daily Loop (Zero Paperwork · CLI is for AI only)

- **Framing (<=30s sign-off)**: Humans never fill `blueprint.md`/`paper_basis.json` (silent AI state: `--init-basis`, `rds pitch`). Propose A/B bet + **native-language 1-sentence/para §1 plan** via **4-beat outsider funnel** (`Importance -> Prior -> Pain Point -> What We Solve`) BEFORE EN `.tex`.
- **Loop**: Silently run `rds issues ingest`, `rds behavior`, `--mode outline|reader` (2-pass causal challenger) -> `review_stanford.md` (AI auto-fixes vs `<=2` human decisions). Enforce **Page-1 firewall** (evict complexity/norms/rebuttals; relocate/cut before squeezing). Rewrite via `rds brief --paper`; check `rds verify` (+ advisory `--with-cadence`), `polish-check`, `rds bilingual`, `rds revision-pdf`.
- **Submit**: `rds review --compact` (2-round stop -> `--mode freeze`|`--rollback tier1|tier2`; `closeread`), `rds verify --no-sorry --compact`, `rds bib --fix-dblp`, `latex-typeset`. Rebuttals: [rebuttal.md](references/rebuttal.md).

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
