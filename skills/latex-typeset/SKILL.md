---
name: latex-typeset
description: Audit and polish LaTeX manuscript layout, tables, multi-line equations, float placement, venue page limits (ICML, NeurIPS, ICLR, arXiv), and XeLaTeX CJK typography via closed-loop PDF diagnosis, prose-preservation verification, and final visual PNG review. 论文 LaTeX 排版与版面视觉审计（溢出定位、三线表、双栏公式折行、浮动体排布、顶会压页与中文 XeLaTeX 排版）。Do NOT use for drafting or rewriting paper prose (-> paper-write) or designing/drawing standalone figures (-> paper-figure-craft).
---

# LaTeX Typesetting and Layout Checks

The lead model fixes overflows, tables, floats, and page budgets directly in one batched pass without altering prose or numbers. **AI-first tool belt:** invoke `scripts/rds_cli.py typeset --snapshot / --verify` silently and report only resolved overflows and page counts — never ask the researcher to type commands.

## Batched Gate Workflow

1. Snapshot prose tokens: `python skills/latex-typeset/scripts/layout_audit.py MAIN_TEX --snapshot-prose SNAP.json`.
2. Collect overflows/collisions once (`layout_audit.py MAIN_TEX --log LOG --pdf PDF --json [--render-annotated]` or `paper_gate.py PAPER_ROOT --fix --layout-check [--render-pages]`), fix in one batch, recompile, and run `--verify-prose`.
3. Inspect preview PNGs (`.gate_cache/typeset_preview/` or `.gate_cache/layout_preview/page_*.png`) on template switches, tight limits, or final delivery (`Model="flash"` subagent if context `>=150k`).

## Layout Craft & Hard Bans

- **Use**: `aligned`/`multline` + `\allowbreak` + `xurl` for wide displays; `booktabs` + `tabularx` / `\small` with captions above tables; `[t]`/`[tp]` floats placed 1–2 paragraphs before mention; `\looseness=-1` for 1–3 trailing orphan words; one shared `latex/sections_{en,zh}/` tree.
- **Disallowed shortcuts**: `\vspace{-4pt}` / negative `\vskip`; `\baselinestretch` / `\linespread` / margin hacks; `\tiny` or `\scalebox`/`\resizebox < 0.80`; vertical rules (`|c|`) or `[H]` floats.

## Read on Demand

- [Venue recipes & XeLaTeX CJK](references/venue-recipes.md) · [LaTeX fix examples](references/fix-cookbook.md)
