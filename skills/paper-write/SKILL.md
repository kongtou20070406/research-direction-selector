---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Manuscript Writing (`Write -> Check -> Review & Freeze`)

The lead model drafts and revises all prose directly in `paper` mode, keeping claims calibrated to verified evidence (`Claim == Evidence`: neither overclaiming nor apologetically underselling). **AI-first tool belt:** invoke `scripts/rds_cli.py` (`rds status --ai | pitch | review | polish-start | polish-check | gate | bib`) silently in the background and present only findings, evidence, and decision points in plain conversation — never ask the researcher to type commands.

## 1. Write

1. **Read craft rules**: Open [writing-craft.md](references/writing-craft.md) before drafting or revising.
2. **Gate 1 — Pre-writing Pitch (Human-in-the-Loop)**:
   - Pick the paper shape (`Discovery`, `Discovery+fix`, `Method`, `Benchmark`, `Theory`, `Negative result`, or `Systems`) and a real opening (quoted belief, anomaly, tension, shared root cause, or missing capability — never an invented strawman).
   - Lock **one central question** and 3-step causal chain; keep Abstract, Intro contributions (`<= 2` sentences each), and Conclusion crisp with round magnitude anchors (`>90%`, `62%`, `4x`).
   - Before drafting the full body, run `python skills/paper-write/scripts/review_panel.py <target> --mode pitch --out-dir <out>` and compare the Lead's 4-sentence summary against the reviewer's `plain_essence`; fix `exhibit_gaps` in experiments first.
3. **Draft modular EN + ZH**: Write standalone `latex/sections_{en,zh}/*.tex` from verified `RESULTS.json` (`% gate-sorry` / `TBD` allowed in early drafts). Write Chinese independently; state protocol specs once in Setup and scope limits once in Limitations.

## 2. Check (Hard Facts & Polish Diff Lock)

- **Tables & numeric verification**: `python skills/paper-write/scripts/verify_manuscript_formal.py --results-to-tex <RESULTS.json>` (plus `--draft-dir <dir> --ledger-bindings <json>` for numeric bindings, 95% CI direction, and EN/ZH parity).
- **Milestone gate (once per batch)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (add `--no-sorry` at freeze; checks PDF Type 3/path/anonymity hygiene and venue squeeze hacks).
- **Pure-polish fact lock**: After any story/language polish pass, run `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --polish-diff <git_ref>` (or `polish_diff.py`) to verify zero unintended drift in tables, display math, citations, or unexplained numbers.
- **BibTeX & theory**: `python skills/paper-write/scripts/verify_bib.py references.bib [--format-dblp --out clean.bib] [--no-verify]`; `python skills/paper-write/scripts/theory_gate.py PAPER_ROOT`; `python skills/paper-write/scripts/check_rebuttal.py check <rebuttal_dir>` ([rebuttal.md](references/rebuttal.md)).

## 3. Review, Human Triage & Freeze (Gates 2–3)

- **Gate 2 — Isolated review & hard triage (max 2 rounds)**: `python skills/paper-write/scripts/review_panel.py <target> --blank-bundle` exports comment-stripped `paper.tex` + 180-DPI `pages/page-*.png`; run `python skills/paper-write/scripts/review_panel.py <target> --out-dir <out> [--venue ICML] [--cross-family]`. Present Bucket A (`[EVIDENCE]` -> return to `research-gate`, freeze prose) vs. Bucket B (`[STORY/PROSE]`) to the human before editing; never paper over evidence gaps with caveats.
- **Gate 3 — Pairwise blind check & freeze**: After pure polish, run `python skills/paper-write/scripts/review_panel.py <new> --compare <old> --out-dir <out> [--n 1|3]` (random `DRAFT A/B` + `soundness_regression`; human decides keep/revert, never auto `git reset`). Freeze via `--milestone --no-sorry`, `freeze_review.py`, and the 30-second Page 1–2 cold-read.

## Read on Demand

- [Writing craft & before/after examples](references/writing-craft.md)
- [Gate configuration, flags & freeze schema](references/gates-and-freeze.md)
- [Rebuttal workflow & objection check](references/rebuttal.md)
- [ARS provenance](references/ars/VENDORED.md)
