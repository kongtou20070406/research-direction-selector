---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (use paper_search), figure drawing (use paper-figure-craft), or pre-coding architecture/idea vetting (use research-gate).
---

# Manuscript writing

The lead model writes and translates all prose directly. `paper-write` governs **external peer persuasion (`paper` mode)** once internal discovery (`solve` mode) has settled what holds and where it breaks. Lead with a clear, unified scholarly argument (**motivation → core mechanism → verified hard evidence → honest complementary boundary**)—**neither overclaiming nor over-defending**, and never leaking lab-diary chronology or exploratory trial-and-error into the manuscript. Let algebraic and semantic gates verify fidelity instead of relying on timid prose or brittle word lists.

## Positive Drafting Craft

1. **Ground first**: For single-section or notes-to-prose drafting, read [top-venue-writing-rules.md](references/top-venue-writing-rules.md) and at most 1 matching card in [exemplars/index.md](references/exemplars/index.md) (skip missing `papers/`, no reviewer call). For full-manuscript framing, also read [style-dna-anti-autoresearch.md](references/style-dna-anti-autoresearch.md) and run a read-only `independent-reviewer` check against raw tables and code.
2. **Draft cleanly, bind algebraically**: Write `latex/sections_en/00..08.tex` and `latex/sections_zh/00..08.tex` under one shared `latex/` root; use `TBD` or `% gate-sorry: <check> — <reason>` during early drafts so flow is never blocked. Render data-bound tables via `verify_manuscript_formal.py --results-to-tex` with metric direction (`↑`/`↓`), denominator, and seed counts. When a paired 95% CI `[ci_low, ci_high]` includes zero or is negative, state the honest null/trade-off result plainly rather than claiming directional superiority.
3. **Sharp structure & bilingual clarity**: Open with concrete stakes and baseline failure; name the method early; keep Method to the 1–2 equations it genuinely needs (empirical or 1-equation papers require no padded equations or decorative theorems) and main-text theorems to clear intuition + `code_ref` bindings. Write Chinese independently from claims and evidence (no literal calques). Keep caveats in their canonical homes—protocol conventions once in Setup, trade-offs in Experiments, limits in Limitations.

## Algebraic & Structural Gates (Anti-Oscillation Revision)

- **Algebraic claim-to-evidence gate**: `python skills/paper-write/scripts/verify_manuscript_formal.py` — verifies headline numeric bindings, **paired 95% CI sign & metric-direction consistency** (blocking directional superiority claims when `ci_low <= 0 <= ci_high` while passing honest null/inconclusive statements), and **ratio/saving arithmetic** against bound `RESULTS.json` / `ledger_bindings.json`.
- **Milestone & theory gates (once per batch)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` and `python skills/paper-write/scripts/theory_gate.py PAPER_ROOT [--no-sorry]` — enforce bibliography, `chktex`, equation/section structure, `Lean 4` zero-`sorry`/axiom integrity, and AST `code_symbols` bindings to `reference/` without penalizing honest negative results or empirical papers.
- **Balanced blind review panel**: `python skills/paper-write/scripts/review_panel.py <paper_dir> --out-dir <out>` — runs isolated `fair` + `hostile` reviewers, audits **overclaim vs. over-defense**, auto-reroutes non-fatal caveats out of Abstract/Conclusion, and tracks the `fair` score ratchet (`--prior-panel`).
- **Submission freeze & rebuttal**: Lock a 3-sentence Story Spine in `NOTEBOOK.md` ([revision-and-descarring.md](references/revision-and-descarring.md)), run `paper_gate.py PAPER_ROOT --milestone --no-sorry` + `freeze_review.py` ([LaTeX terminology and evidence](references/latex-terms-and-evidence.md#milestone-gate-and-freeze-review-protocol)), and check formal rebuttals (`>=2` reviewers) with [rebuttal.md](references/rebuttal.md) + `scripts/check_rebuttal.py check`.

## Read on demand

- [Writing exemplars](references/exemplars/index.md) · [LaTeX terminology and evidence](references/latex-terms-and-evidence.md) · [Prose and theorem rules](references/top-venue-writing-rules.md)
- [Claim scope and quantitative framing](references/framing-g1-g3.md) · [Revision and de-scarring](references/revision-and-descarring.md) · [Venue terminology](references/world-model-venue-lexicon.md) · [Style DNA](references/style-dna-anti-autoresearch.md)
- [Titles and introductions](references/ars/academic-paper/references/intro_title_rhetoric_guide.md) · [Process leakage](references/ars/academic-paper/references/anti_leakage_protocol.md)
- [Peer review](references/ars/academic-paper-reviewer/WORKFLOW.md) · [Revision patches](references/ars/academic-paper/references/revision_patch_protocol.md) · [ARS scope](references/ars/VENDORED.md)
