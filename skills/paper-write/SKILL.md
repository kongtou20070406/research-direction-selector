---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Write -> Check -> Review & Freeze`)

The lead model drafts and revises all prose directly in `paper` mode, keeping claims calibrated to verified evidence (`Claim == Evidence`: neither overclaiming nor apologetically underselling).

## 1. Write

1. **Read craft rules**: Open [writing-craft.md](references/writing-craft.md) before drafting or revising.
2. **Pre-writing check**:
   - Lock **one central question** so the Abstract and the Introduction's 3 contributions form one causal chain (never three unrelated drawers).
   - Lead with concrete stakes and why prior metrics or methods fail before introducing equations.
   - Match framing to substance: if the core value is a counterintuitive empirical finding, state it as a finding instead of forcing a `"We propose Method-X"` wrapper.
   - Keep Abstract, Intro contributions (`<= 2` sentences each), and Conclusion crisp with memorable magnitude anchors (`>90%`, `62%`, `4x`); leave 4-decimal walls, 95% CIs, and per-subset splits to Experiments.
3. **Draft modular EN + ZH**: Write standalone `latex/sections_{en,zh}/*.tex` from verified `RESULTS.json` / facts (`% gate-sorry` / `TBD` allowed in early drafts). Write Chinese independently in natural academic prose; never translate English word-for-word. State protocol specs once in Setup and scope limits once in Limitations.

## 2. Check (Hard Facts & Build)

- **Tables & numeric verification**: `python skills/paper-write/scripts/verify_manuscript_formal.py --results-to-tex <RESULTS.json>` (plus `--draft-dir <dir> --ledger-bindings <json>` for numeric bindings, 95% CI direction, and EN/ZH parity).
- **Milestone gate (once per batch)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (add `--no-sorry` at freeze; checks PDF Type 3/path/anonymity hygiene and venue squeeze hacks).
- **BibTeX verification & DBLP formatting**: `python skills/paper-write/scripts/verify_bib.py references.bib [--format-dblp --out clean.bib] [--no-verify]`.
- **Theory & code bindings (when applicable)**: `python skills/paper-write/scripts/theory_gate.py PAPER_ROOT`.
- **Rebuttal QA**: `python skills/paper-write/scripts/check_rebuttal.py check <rebuttal_dir>` (see [rebuttal.md](references/rebuttal.md)).

## 3. Review & Freeze

- **Blank-context bundle & blind 6-point review (1 LLM call default, max 2 rounds)**: `python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --blank-bundle` exports an isolated comment-stripped `paper.tex` + 180-DPI `pages/page-*.png` bundle; run `python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --out-dir <out> [--venue ICML] [--cross-family]` for calibrated blind scoring without shrinking verified claims.
- **Submission freeze**: Run `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --no-sorry`, then `python skills/paper-write/scripts/freeze_review.py --draft-dir <dir> --out-dir <out>`, followed by the 30-second human cold-read on Pages 1–2 ([writing-craft.md](references/writing-craft.md#calm-revision-discipline)).

## Read on Demand

- [Writing craft & before/after examples](references/writing-craft.md)
- [Gate configuration, flags & freeze schema](references/gates-and-freeze.md)
- [Rebuttal workflow & objection check](references/rebuttal.md)
- [ARS provenance](references/ars/VENDORED.md)
