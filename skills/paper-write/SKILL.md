---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Status -> Write -> Verify -> Review & Freeze`)

The lead model drafts and revises all prose directly (`Claim == Evidence`: readable clinical precision, grounded in `skills/research-gate/references/scientific-taste.md`). **AI-first tool belt:** start with `rds status --ai`, run `rds verify --json` (deterministic gates) and `rds review` (true-isolated blind checks), and present only findings and decisions.

## 1. Write

1. **Read craft rules**: Open [writing-craft.md](references/writing-craft.md) before drafting or revising.
2. **Gate 1 — Pre-writing Pitch**: Pick the paper shape (`Discovery`/`Method`/`Benchmark`/`Theory`/`Negative`/`Systems`) and a real opening (never a strawman). Lock one central question and 3-step causal chain with round anchors (`>90%`, `4x`). Run `rds pitch [--author-claim "..."] [--image fig1.png]`, compare your 1-sentence claim against the isolated reviewer's `plain_essence`, and close `exhibit_gaps` first.
3. **Draft modular EN + ZH**: Write standalone `latex/sections_{en,zh}/*.tex` from verified `RESULTS.json` (`% gate-sorry`/`TBD` allowed early). Draft Chinese independently; state protocol once in Setup and scope limits once in Limitations.

## 2. Verify (Facts, Stage Lock & Cadence)

- **One-shot verify (`rds verify --json`)**: Runs `paper_gate` (refs/cites, unescaped `%`, comment host-path & process leaks), `manuscript_formal` (CI envelope `lo <= point <= hi`, stale `results/*.json` warnings, bilingual & Lean `--no-sorry`), `figure_manifest` 0-token sync (when `figure_manifest.json` exists: numbers, symbols, metric names, panel area-vs-Intro weight), and stage-locked diff (`rds gate --milestone --fix`). Run `rds fig joint --paper <tex> --image fig1.png` before Gate 2 so Figure 1 and Intro share one narrative spine.
- **Stage discipline & cadence**: Enforce `science -> story -> language -> visual` via `rds polish-check --stage <stage>` (blocks `[science]` caveats without evidence changes, and blocks `[story|language|visual]` fact/hedge drift). Optional `rds cadence` (HoloCadence-1D) is strictly non-blocking advisory.
- **BibTeX & rebuttal**: `rds bib --fix-dblp`; `paper_gate.py --rebuttal <file>` ([rebuttal.md](references/rebuttal.md)).

## 3. Review, Code Audit & Freeze (Gates 2–3)

- **Gate 2 — True-isolated review, claim-before-code & code-audit (max 2 rounds)**: `rds review` runs inside an isolated temp bundle (`paper.tex` + `.bib`) and stamps `rw_sha256` (`--check-rw-reuse`). Every critical/major blocker names `threatens` (blank or >5 auto-demotes to minor) and `cheapest_fix` (`change-premise|narrow|delete|reword-definition|reaggregate|experiment`—prefer narrowing/rewording before running new experiments; pass `--prior-summary` to flag repeated same-claim stalls). Run `rds review --mode code-audit --code <dir> --with-paper` once, then `--recheck <prior.json>` incrementally (skipped oversized files are reported explicitly). Triage **amplification (`amplify_moves` / `buried_assets` / `undersold` first)** and **blockers** with the human.
- **Gate 3 — 3->5 pairwise ratchet & freeze**: Run `rds review --compare [old]` (random `A/B`, keeps on `wins - losses >= 2`, auto-escalates `3 -> 5`, blocks both `revert_soundness_regression` and `revert_contribution_dilution`, salience/simplicity tie-break at 5 with 0 regressions/dilutions; human decides). Freeze via `rds verify --no-sorry`, `rds review --mode freeze`, and 30s Page 1–2 cold-read.

## Read on Demand

- [Writing craft](references/writing-craft.md) · [Gates & freeze](references/gates-and-freeze.md) · [Rebuttal](references/rebuttal.md) · [ARS provenance](references/ars/VENDORED.md)
