---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Status -> Write -> Check -> Review & Freeze`)

The lead model drafts and revises all prose directly (`Claim == Evidence`: readable clinical precision — diagnostic, plain, zero salesmanship, zero opaque jargon; grounded in `skills/research-gate/references/scientific-taste.md`). **AI-first tool belt:** start drafting/revision turns by running `rds status --ai` silently (`g1_pitch`, `gate`, `g2_review`, `locks`), run `rds pitch | gate | review | polish-start | polish-check | bib` in the background, and present only findings, 5-sentence plain-language mirrors, and decision points — never ask the researcher to type commands.

## 1. Write

1. **Read craft rules**: Open [writing-craft.md](references/writing-craft.md) before drafting or revising.
2. **Gate 1 — Pre-writing Pitch (enforced before Gate 2)**:
   - Pick the paper shape (`Discovery`, `Discovery+fix`, `Method`, `Benchmark`, `Theory`, `Negative result`, or `Systems`) and a real opening (quoted belief, anomaly, tension, shared root cause, or missing capability — never a strawman).
   - Lock **one central question** and 3-step causal chain; keep Abstract, Intro contributions (`<= 2` sentences each), and Conclusion crisp with round anchors (`>90%`, `62%`, `4x`).
   - Run `rds pitch [--image fig1.png]` before drafting the full body, deliver the **5-sentence plain-language summary** in chat alongside the reviewer's `plain_essence`, and fix `exhibit_gaps` in experiments first.
3. **Draft modular EN + ZH**: Write standalone `latex/sections_{en,zh}/*.tex` from verified `RESULTS.json` (`% gate-sorry` / `TBD` allowed in early drafts). Draft Chinese independently; state protocol specs once in Setup and scope limits once in Limitations.

## 2. Check (Facts, Narrative Craft & Polish Lock)

- **Tables & numeric verification**: `manuscript_formal.py --results-to-tex <RESULTS.json>` (`--draft-dir <dir> --ledger-bindings <json>` for bindings, 95% CI direction, and EN/ZH parity).
- **Milestone gate**: `rds gate --milestone --fix` (`--no-sorry` at freeze). Mechanically checks bilingual craft, process leaks, PDF/layout hygiene, and rebuttal QA (`paper_gate.py --rebuttal <file>`).
- **Polish lock & optional cadence advisory**: Run `rds polish-start` before pure prose edits (blocked on open Gate 2 `[EVIDENCE]` blockers unless `--allow-with-evidence-blockers`) and `rds polish-check --compare` after edits for 0 drift in tables, display math, citations, or unexplained numbers. Optionally run `rds cadence` (HoloCadence-1D, strictly non-blocking advisory) to locate uniform AI cadence paragraphs or splice seams for targeted pacing polish—never as an Exit-1 gate.
- **BibTeX & theory**: `rds bib --fix-dblp`; `manuscript_formal.py PAPER_ROOT --no-sorry`; `paper_gate.py --rebuttal <file>` ([rebuttal.md](references/rebuttal.md)).

## 3. Review, Human Triage & Freeze (Gates 2–3)

- **Gate 2 — Isolated review & hard triage (max 2 rounds)**: `rds review` requires a Gate 1 `pitch_summary.json` receipt (or `--skip-pitch`); `--blank` exports comment-stripped `paper.tex` + 180-DPI `pages/page-*.png`. Present Bucket A (`[EVIDENCE]` -> return to `research-gate`, freeze prose) vs. Bucket B (`[STORY/PROSE]`) to the human; never paper over evidence gaps with caveats.
- **Gate 3 — Pairwise blind check & freeze**: After pure polish, run `python skills/paper-write/scripts/review_panel.py <new> --compare <old> --out-dir <out> [--n 3]` (random `A/B` + `revert_soundness_regression`; human decides keep/revert). Freeze via `--milestone --no-sorry`, `review_panel.py --mode freeze`, and the 30-second Page 1–2 cold-read.

## Read on Demand

- [Writing craft & before/after examples](references/writing-craft.md)
- [Gate configuration, flags & freeze schema](references/gates-and-freeze.md)
- [Rebuttal workflow & objection check](references/rebuttal.md)
- [ARS provenance](references/ars/VENDORED.md)
