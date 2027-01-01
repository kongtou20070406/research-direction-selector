---
name: paper-write
description: Draft, revise, frame, review, or finalize top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese sections, abstracts, introductions, theory, or rebuttals. 起草、改写、润色、审稿或定稿顶会中英文论文、摘要、引言与审稿回复。Do NOT use for casual partner chat (follow AGENTS.md), literature search (-> paper_search), figure drawing (-> paper-figure-craft), LaTeX layout, overflow, or typesetting (-> latex-typeset), or pre-coding architecture/idea vetting (-> research-gate).
---

# Paper Writing

Keep manuscript claims matched to verified evidence, written in clear sequential prose without AI clichés. Run `rds status --ai`, `rds verify --json`, `rds behavior`, and `rds review` silently.

## Workflow

- **Triage first**: Fix missing baselines or proof gaps before drafting prose (`rds paper decide`). Fix broken narrative structure (`rds paper curate`) before sentence-level polish.
- **Staged drafting**: Start with a short blueprint (`rds paper curate` + `rds pitch`) and draft `Abstract` + `§1–§2` first (`rds brief --paper`), verifying sequential readability (`rds doc audit`, `rds review --mode causal`) and fact locks (`rds verify --stage wave1`) before expanding later sections.
- **Review and freeze**: Keep self-review within 2 rounds per unchanged evidence state (`rds review --compact`). Never delete sentences silently during edits—list deletions for the researcher to keep, move, or drop (`rds polish-check`). Before submission, clear `rds verify --no-sorry --compact`, `rds bib --fix-dblp`, `rds typeset`, `rds bilingual`, and `rds revision-pdf`.
