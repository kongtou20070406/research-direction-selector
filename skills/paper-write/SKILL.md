---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (use paper_search), figure drawing (use paper-figure-craft), or pre-coding architecture/idea vetting (use research-gate).
---

# Manuscript writing

The lead model writes and translates all manuscript prose directly. Keep pre-code checklists out of drafting.

**Drafting vs. submission freeze.** Never let formatting checks stall early drafting: mark pending numbers or known gaps with `TBD` or `% gate-sorry: <check> — <reason>` so PDFs build while gaps stay counted. Clear every marker before submission with `--no-sorry` and `--require-headline-bindings`.

## Before writing

1. Read [top-venue-writing-rules.md](references/top-venue-writing-rules.md) in full (and [style-dna-anti-autoresearch.md](references/style-dna-anti-autoresearch.md) before drafting/rewriting Abstract, Introduction, Theory narrative, or Conclusion).
2. For an abstract, introduction, or theorem narrative, read [exemplars/index.md](references/exemplars/index.md), then one matching card and its original passage.
3. **Positioning check before Abstract, Introduction, or Method**: Run a read-only `independent-reviewer` check against the fact ledger and eval code to verify: (a) equal-budget ablation (do not claim "unification" without evidence of joint gain), (b) premise-to-code binding (exact code line + measurement for each theorem premise and whether lower bounds cover the coded baseline), and (c) comparability & wall-clock symmetry (same-supervision baselines, end-to-end `ms`, and real-env zero-action controls). Narrow any claim lacking evidence.
4. Lock facts, table column budgets, and equation line-breaks upfront, batch-edit `sections_en/`, `sections_zh/`, and `paper_gate.json` together, then run `paper_gate.py PAPER_ROOT --milestone --fix` once per milestone. Passing `paper_gate.py` proves build/format consistency, not scientific validity.

## Draft

- **Single shared source tree**: Write `latex/sections_en/00..08.tex` and `latex/sections_zh/00..08.tex` included by `latex/main_en.tex` / `main_zh.tex` (and venue wrappers inside `latex/`). Never clone `sections_*` into separate folders. Default layout is single-column arXiv (`"venue": "arxiv"`); on venue switches run `paper_gate.py --compile --layout-check --render-pages` and visually check rendered PNGs.
- **Data-bound tables**: Generate `\input{tables/auto_*.tex}` from `RESULTS.json` via `verify_manuscript_formal.py --results-to-tex` instead of hand-copying numbers. Give every metric its direction (↑/↓), denominator, seed count, and precision; keep 3-seed main tables separate from single-seed appendix tables; use plain type for numbers, hyperparameters, and model names.
- **Structure & equations**: Use Abstract → Introduction → Setup → Method → [Optional Theory] → Experiments → Related Work → Discussion & Limitations → Appendix (omit Theory or extra tables rather than padding weak claims). Open Abstract/Intro with concrete problem, stakes, and baseline failure, naming the method by abstract sentence 3. Keep internal module lists out of Abstract; cut lab tags, repo paths, workflow slogans, plans/schedules, and proxy-metric padding. Write only the equations Method genuinely needs (1–2 clear equations beat padding to 4; no coined parenthetical equation titles); give each main-text theorem 1–2 intuition sentences, `<=5` active symbols, and `<=5` proof steps.
- **Clarity & bilingual prose**: One idea per sentence, linked by cause and consequence. `check_sentence_clarity.py --submission-mode --strict-deai --draft-dir <dir>` flags EN `>25` words (`max 35`, `>3` commas/semicolons) and ZH `>42` Han chars (`max 60`, `>2` commas/semicolons)—untangle logic rather than chopping into fragments, and avoid `>=3` `的` or nested `在…中通过…以…`. Draft Chinese independently from claims and evidence; cut calques (`记分反事实查询`, `对称排版`, `零点归零门控`, `学得X`) and check EN/ZH claim parity.
- **Division of work**: The lead model directly owns prose, framing, figure scripts, LaTeX layout, and final visual PNG review; keep raw worker commentary out of the writing context (draft from manuscript evidence and `lead_action_brief.md`). Offload counterexamples, Lean↔LaTeX checks, and read-only audits to `independent-reviewer`. Put scope caveats in Limitations, protocol conventions once in Experimental Setup, and per-sample extremes in Appendix—never staple defensive parentheticals onto Abstract, Intro, or Fig. 1.

## Revise and de-scar

When editing a populated manuscript, closing audit fixes, resolving `audit-scar` warnings, or preparing `--no-sorry` / `freeze_review.py`, follow [revision-and-descarring.md](references/revision-and-descarring.md):
- **Three-bucket triage**: Cut internal audit scars (`locally archived`, pre-Method disclaimers in early captions, inline outliers already in Appendix, apologetic phrasing), consolidate repeated protocol tags once in Experimental Setup, and keep load-bearing anchors intact (speedup/slowdown ratios, resolution tags, unrounded table arithmetic).
- **Dual read-only cross-audit & stress-test panel**: Propose a read-only edit list first, then run `dispatch_gpt.py -m independent-reviewer -s read-only` (table arithmetic, cost symmetry, scope) in parallel with a cold-reader `research` subagent (repetition scars, reviewer flow) before syncing EN and ZH. For pre-submission neutral + hostile (`fair,hostile`) reviewer stress-testing, run `python skills/paper-write/scripts/review_panel.py <paper_dir> --out-dir <out>` instead of hand-writing scratch reviewer prompts.

## Assemble and freeze

- **Milestone gate**: Run `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` once per batch (runs `verify_bib.py`, `chktex`, registered alias/acronym fixes, duplicate-equation/table-number/float/scope checks, and copies passing PDFs to `deliver_as`; review `writer_review.json` when `PAPER_GATE_AUTOFIX_APPLIED` fires). Background `paper_gate_watch.py` checks on save without `--fix`.
- **Tier 1 & Tier 2 freeze**: Before submission, clear all markers (`--no-sorry`), pass `verify_manuscript_formal.py --require-headline-bindings --require-body-bindings`, bilingual `check_sentence_clarity.py --submission-mode`, and `paper_gate.py --compile --verify-bib --check-bundle <archive>`. Then run `freeze_review.py` (with `build_review_brief.py` and `--prior-audit-json` on re-reviews) to dispatch independent read-only `independent-reviewer` and `editorial-reviewer` passes in parallel against staged hashes; any surviving blocking finding stops the freeze. Full schemas and CLI details: [LaTeX terminology and evidence](references/latex-terms-and-evidence.md#milestone-gate-and-freeze-review-protocol).

## Rebuttal

Follow [rebuttal and revision](references/rebuttal.md) (for formal rebuttals with `>=2` reviewers, this skill explicitly instructs calling `swarm` per `research-gate/references/multi-agent-parallel-playbook.md` §8): snapshot submitted source, keep one verbatim-quote comment ledger, tag every reply paragraph with its comment id, bind every number, pass `scripts/check_rebuttal.py check`, and send reviewers only `QA.json`, ledger, replies, and reviews.

## Read on demand

- [Writing exemplars](references/exemplars/index.md) · [LaTeX terminology and evidence](references/latex-terms-and-evidence.md) · [Prose and theorem rules](references/top-venue-writing-rules.md)
- [Claim scope and quantitative framing](references/framing-g1-g3.md) · [Revision and de-scarring](references/revision-and-descarring.md) · [Venue terminology](references/world-model-venue-lexicon.md) · [Style DNA](references/style-dna-anti-autoresearch.md)
- [Titles and introductions](references/ars/academic-paper/references/intro_title_rhetoric_guide.md) · [Abstracts](references/ars/academic-paper/references/abstract_writing_guide.md) · [Process leakage](references/ars/academic-paper/references/anti_leakage_protocol.md)
- [Peer review](references/ars/academic-paper-reviewer/WORKFLOW.md) · [Revision patches](references/ars/academic-paper/references/revision_patch_protocol.md) · [ARS scope](references/ars/VENDORED.md)
