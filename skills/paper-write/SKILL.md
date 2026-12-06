---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (use paper_search), figure drawing (use paper-figure-craft), or pre-coding architecture/idea vetting (use research-gate).
---

# Manuscript writing

The lead model writes and translates all prose directly in `paper` mode, enforcing **symmetric claim-to-evidence alignment (`Claim == Evidence`)**: neither overclaiming (`Claim > Evidence`) nor **underselling (`Claim < Evidence`, one-vote veto!)**. Lead with **motivation → core mechanism → full verified ceiling → single-home boundary**, with zero lab-diary chronology or apologetic hedging.

## Positive Drafting Craft

1. **Ground first**: Read [top-venue-writing-rules.md](references/top-venue-writing-rules.md) and at most 1 card in [exemplars/index.md](references/exemplars/index.md) (skip missing `papers/`). For full-manuscript framing, also read [style-dna-anti-autoresearch.md](references/style-dna-anti-autoresearch.md).
2. **Bind tables & pitch to ceiling**: Write `latex/sections_{en,zh}/00..08.tex` under one `latex/` root (`TBD` / `% gate-sorry` allowed in early drafts). Render tables and a 0-token **Claim Envelope** via `verify_manuscript_formal.py --results-to-tex <RESULTS.json> [--envelope-out CLAIM_ENVELOPE.md]` (`↑`/`↓`, denominators, seeds); pitch headlines up to that ceiling, and state cross-zero 95% CIs plainly without directional superiority claims.
3. **Canonical homes & crisp structure**: Open with concrete stakes and baseline failure; keep Method to the 1–2 equations needed + `code_ref` bindings; write Chinese independently. Put protocol specs **once** in Setup, trade-offs in Experiments, and limits in Limitations—never in Abstract closing, Conclusion opening, or Fig. 1 caption.

## Algebraic & Anti-Oscillation Gates

- **Algebraic gate**: `python skills/paper-write/scripts/verify_manuscript_formal.py` — verifies numeric bindings, paired 95% CI sign/direction consistency, ratio arithmetic, and `Claim Envelope` ceilings.
- **Milestone & theory gates (once per batch)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (`--no-sorry` at freeze) + `theory_gate.py` — checks bibliography, `chktex`, audit/undersold-pitch scars, `Lean 4` zero-`sorry`, and `reference/` AST bindings.
- **Single-pass 6-point de-packaged review (1 LLM call default, max 2 rounds)**: `python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --out-dir <out> [--venue ICML]` (opt-in multi-persona stress test: `--personas fair,hostile`) — states plain-language essence first, strips packaging to isolate 1–2 load-bearing contributions vs. clutter, scores on the official **1–6** venue scale (`4=Weak Accept, 5=Accept`), **one-vote vetoes (`VETO_UNDERSHRINK`)** claim-shrinking demands, emits `RESTORE_STRENGTH` (`UNDERSOLD_RESTORE_STRENGTH`) when undersold, caps ceiling blockers at `<= 3` + 1 subtraction focus edit, and hard-stops on `CONVERGED_STOP_REVISING`.
- **Submission freeze & rebuttal**: Lock a 3-sentence Story Spine ([revision-and-descarring.md](references/revision-and-descarring.md)), run `paper_gate.py --milestone --no-sorry` + `freeze_review.py` + a **90s Page 1–2 Human Cold-Read**, and verify rebuttals via [rebuttal.md](references/rebuttal.md) + `check_rebuttal.py check`.

## Read on demand

- [Writing exemplars](references/exemplars/index.md) · [LaTeX terminology and evidence](references/latex-terms-and-evidence.md) · [Prose and theorem rules](references/top-venue-writing-rules.md)
- [Claim scope and quantitative framing](references/framing-g1-g3.md) · [Revision and de-scarring](references/revision-and-descarring.md) · [Venue terminology](references/world-model-venue-lexicon.md) · [Style DNA](references/style-dna-anti-autoresearch.md)
- [Titles and introductions](references/ars/academic-paper/references/intro_title_rhetoric_guide.md) · [Process leakage](references/ars/academic-paper/references/anti_leakage_protocol.md)
- [Peer review](references/ars/academic-paper-reviewer/WORKFLOW.md) · [Revision patches](references/ars/academic-paper/references/revision_patch_protocol.md) · [ARS scope](references/ars/VENDORED.md)
