---
name: latex-typeset
description: Audit and polish LaTeX manuscript layout, tables, multi-line equations, float placement, venue page limits (ICML, NeurIPS, ICLR, arXiv), and XeLaTeX CJK typography via closed-loop PDF diagnosis, prose-preservation verification, and final visual PNG review. 论文 LaTeX 排版与版面视觉审计（溢出定位、三线表、双栏公式折行、浮动体排布、顶会压页与中文 XeLaTeX 排版）。Do NOT use for drafting or rewriting paper prose (-> paper-write) or designing/drawing standalone figures (-> paper-figure-craft).
---

# LaTeX Typesetting and Layout Audit

Run page-limit and visual typesetting passes only after claims, tables, and prose are frozen—never squeeze pages during early drafting. Fix overflows, table widths, floats, and page limits in one batched pass without changing prose wording or numbers, running `rds typeset --snapshot` and `--verify` silently.

## Batched Verification Steps

1. Snapshot prose tokens: `rds typeset MAIN_TEX --snapshot-prose SNAP.json`.
2. Collect all overfull boxes, float collisions, and margin issues at once (`rds typeset MAIN_TEX --log LOG --pdf PDF --json` or `rds gate PAPER_ROOT --fix --layout-check`), apply fixes in one batch, recompile, and confirm prose invariance (`rds typeset MAIN_TEX --verify-prose SNAP.json`).
3. Visually check rendered page PNGs (`.gate_cache/typeset_preview/` or `.gate_cache/layout_preview/page_*.png`) on template changes, tight page limits, and final delivery using a read-only `Model="flash"` subagent (`<= 300`-word defect table: `Page | Region | Defect | Fix`); inspect 1–2 key pages directly only on final sign-off or contested layouts.

## Typography Rules

- **Use**: `aligned`/`multline` with `\allowbreak`, `xurl`, `booktabs` with `tabularx`/`\small` (captions above tables), `[t]`/`[tp]` floats placed 1–2 paragraphs before first `\ref`, and `\looseness=-1` for 1–3 orphan words only.
- **Avoid**: Negative vertical spacing (`\vspace{-4pt}`, `\vskip`), baseline or margin compression (`\baselinestretch`, `\linespread`), `\tiny`, `\scalebox`/`\resizebox` below `0.80`, vertical rules (`|c|`), and `[H]` floats.

## Read on Demand

- [Venue recipes & XeLaTeX CJK](references/venue-recipes.md) (read on venue templates, page limits, anonymity, camera-ready, or XeLaTeX CJK) · [LaTeX fix examples](references/fix-cookbook.md)
