---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Status -> Write -> Verify -> Review & Freeze`)

The lead model drafts and revises all prose directly (`Claim == Evidence`: readable clinical precision, grounded in `skills/research-gate/references/scientific-taste.md`). Start with `rds status --ai`, run `rds verify --json` and `rds review`, and present only findings and decisions.

## 1. Write

1. **Read craft rules**: Open [writing-craft.md](references/writing-craft.md); for method papers open [method-story-guide.md](references/method-story-guide.md); anchor prose/captions on [pre-llm-specimens.md](references/pre-llm-specimens.md).
2. **Gate 1 — Pitch**: Match framing to shape (`Method`/`Discovery`/`Benchmark`/`Theory`/`Negative`/`Systems`). **Method** papers build the 3-step `STORY` table + 1-to-1 rope (`failure <-> component <-> ablation`), put the method name in a clinical title (`Name: Mechanism...`), and ban checklist questions and internal slogans. **Discovery** papers lock phenomenon -> rival control -> boundary. Run `rds pitch --archetype auto [--author-claim "..."] [--image fig1.png]`.
3. **Draft EN + ZH**: Write standalone `latex/sections_{en,zh}/*.tex` from `RESULTS.json`; draft Chinese independently (keep standard ML terms in English). State protocol once in Setup and limits once in Limitations.

## 2. Verify (Facts, Stage Lock & Cadence)

- **One-shot verify (`rds verify --json`)**: Runs `paper_gate`, `manuscript_formal` (CI bounds, stale `results/*.json`, bilingual & Lean `--no-sorry`), `figure_manifest` 0-token sync, and `rds gate --milestone --fix`. Run `rds fig joint --paper <tex> --image fig1.png` before Gate 2 so Figure 1 and Intro share one spine.
- **Stage discipline & cadence**: Enforce `science -> story -> language -> visual` via `rds polish-check --stage <stage>` (blocks unbacked `[science]` caveats and `[story|language|visual]` fact drift). `rds cadence` is non-blocking advisory.
- **BibTeX & rebuttal**: `rds bib --fix-dblp`; `paper_gate.py --rebuttal <file>` ([rebuttal.md](references/rebuttal.md)).

## 3. Review, Code Audit & Freeze (Gates 2–3)

- **Gate 2 — Isolated review & code-audit (max 2 rounds)**: `rds review --archetype auto` runs in an isolated bundle (`paper.tex` + `.bib`, `rw_sha256`). **Zero-memory reviews only (`禁熟脸复评`)**: never re-score a revised draft by messaging an earlier reviewer subagent (anchoring inflates scores and hides fatal bugs); every round must run cold via `rds review` or a brand-new zero-history reviewer. Major blockers require `threatens` (<=5 kept) and `cheapest_fix` (`change-premise|narrow|delete|reword-definition|reaggregate|experiment`; `--prior-summary` flags stalls). Run `rds review --mode code-audit --code <dir> --with-paper` once, then `--recheck <prior.json>`. Triage **amplification (`amplify_moves`/`buried_assets`/`undersold` first)** then **blockers**.
- **Gate 3 — 3->5 pairwise ratchet & freeze**: Run `rds review --compare [old]` (`wins - losses >= 2`, escalates `3 -> 5`, blocks `revert_soundness_regression` and `revert_contribution_dilution`; human decides). Freeze via `rds verify --no-sorry`, `rds review --mode freeze`, and 30s Page 1–2 cold-read.

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Method story guide](references/method-story-guide.md) · [Pre-AI specimens](references/pre-llm-specimens.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
