---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (use paper_search), figure drawing (use paper-figure-craft), or pre-coding architecture/idea vetting (use research-gate).
---

# Manuscript writing

The lead model writes and translates all prose directly. Lead with a clear, unified scholarly argument (**motivation → core mechanism → verified hard evidence → honest complementary boundary**) so the academic contribution is unmistakable—**neither overclaiming nor over-defending**. Let deterministic gates enforce mechanical checks instead of writing timidly.

## Positive Drafting Craft

1. **Ground first**: Before drafting Abstract, Introduction, Method, or Theory, read [top-venue-writing-rules.md](references/top-venue-writing-rules.md) and one matching card in [exemplars/index.md](references/exemplars/index.md) (plus [style-dna-anti-autoresearch.md](references/style-dna-anti-autoresearch.md) for framing sections). Run a read-only `independent-reviewer` positioning check against raw tables and code so claims match evidence symmetrically.
2. **Draft cleanly, one shared tree**: Write `latex/sections_en/00..08.tex` and `latex/sections_zh/00..08.tex` under one shared `latex/` root; use `TBD` or `% gate-sorry: <check> — <reason>` during early drafts so flow is never blocked. Generate data-bound tables via `verify_manuscript_formal.py --results-to-tex` with metric direction (`↑`/`↓`), denominator, and seed counts.
3. **Sharp structure & bilingual clarity**: Open with concrete stakes and baseline failure; name the method early; keep Method to the 1–2 equations it genuinely needs and main-text theorems to `<=5` symbols and `<=5` proof steps. Write Chinese independently from claims and evidence (no literal calques). Keep caveats in their canonical homes—protocol conventions once in Setup, trade-offs in Experiments, limits in Limitations—so Abstract ending and Conclusion opening stay anchored on the core contribution.

## Smart Gates & Anti-Oscillation Revision

- **Milestone gate (once per batch)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` — checks bibliography, `chktex`, terms, duplicate equations, venue section order (`Related Work` slot), sentence clarity (`--strict-deai`), process leakage, and audit scars (including piled `zero X` checklists and high-salience Abstract/Conclusion self-sabotage, which hard-blocks on `--no-sorry`).
- **Balanced blind review panel**: `python skills/paper-write/scripts/review_panel.py <paper_dir> --out-dir <out> [--prior-panel <prev/panel_summary.json>]` — runs isolated `fair` + `hostile` reviewers, audits **overclaim vs. over-defense impact on motivation/novelty/contribution**, auto-reroutes hostile caveats out of Abstract/Conclusion to Experiments/Limitations, and enforces a score ratchet (`exit 2` if `fair` drops).
- **Revise & de-scar**: Lock a 3-sentence Story Spine in `NOTEBOOK.md`, cap full revision passes at 2 rounds (`V1 evidence/cuts -> V2 de-scar -> Freeze`), and follow [revision-and-descarring.md](references/revision-and-descarring.md).
- **Submission freeze & rebuttal**: Clear markers with `--no-sorry`, pass `verify_manuscript_formal.py --require-headline-bindings --require-body-bindings`, then run `freeze_review.py` ([LaTeX terminology and evidence](references/latex-terms-and-evidence.md#milestone-gate-and-freeze-review-protocol)). Formal rebuttals with `>=2` reviewers follow [rebuttal.md](references/rebuttal.md) (`swarm` per `research-gate/references/multi-agent-parallel-playbook.md` §8) + `scripts/check_rebuttal.py check`.

## Read on demand

- [Writing exemplars](references/exemplars/index.md) · [LaTeX terminology and evidence](references/latex-terms-and-evidence.md) · [Prose and theorem rules](references/top-venue-writing-rules.md)
- [Claim scope and quantitative framing](references/framing-g1-g3.md) · [Revision and de-scarring](references/revision-and-descarring.md) · [Venue terminology](references/world-model-venue-lexicon.md) · [Style DNA](references/style-dna-anti-autoresearch.md)
- [Titles and introductions](references/ars/academic-paper/references/intro_title_rhetoric_guide.md) · [Abstracts](references/ars/academic-paper/references/abstract_writing_guide.md) · [Process leakage](references/ars/academic-paper/references/anti_leakage_protocol.md)
- [Peer review](references/ars/academic-paper-reviewer/WORKFLOW.md) · [Revision patches](references/ars/academic-paper/references/revision_patch_protocol.md) · [ARS scope](references/ars/VENDORED.md)
