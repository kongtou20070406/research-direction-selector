---
name: latex-typeset
description: Audit and polish LaTeX manuscript layout, tables, multi-line equations, float placement, venue page limits (ICML, NeurIPS, ICLR, arXiv), and XeLaTeX CJK typography via closed-loop PDF diagnosis, prose-preservation verification, and final visual PNG review. 论文 LaTeX 排版与版面视觉审计（溢出定位、三线表、双栏公式折行、浮动体排布、顶会压页与中文 XeLaTeX 排版）。Do NOT use for drafting or rewriting paper prose (-> paper-write) or designing/drawing standalone figures (-> paper-figure-craft).
---

# LaTeX Typesetting and Layout Audit

Run layout and page-limit passes only after claims, tables, and prose are frozen—never squeeze pages during early drafting. Fix overflows, table widths, and float placement in one batched pass without changing wording or numbers.

## Verification Steps

1. Snapshot prose tokens before layout edits (`rds typeset --snapshot`).
2. Collect all overfull boxes, margin violations, and float collisions (`rds typeset --json`), apply fixes together, recompile, and check prose invariance (`rds typeset --verify`).
3. Render preview PNGs (`rds typeset --render`) and inspect pages via a read-only `Model="flash"` subagent returning a compact defect table (`Page | Region | Defect | Fix`); inspect 1–2 focal pages directly only on final sign-off.

## Typography Constraints

- **Use**: `aligned`/`multline` with `\allowbreak`, `xurl`, `booktabs` with `tabularx`/`\small` (captions above tables), `[t]`/`[tp]` floats placed 1–2 paragraphs before first `\ref`, and `\looseness=-1` for 1–3 orphan words only.
- **Avoid**: Negative vertical spacing (`\vspace{-4pt}`, `\vskip`), baseline/margin compression (`\baselinestretch`, `\linespread`), `\tiny`, `\scalebox`/`\resizebox` below `0.80`, vertical table rules (`|c|`), and `[H]` floats.
