---
name: latex-typeset
description: Audit and polish LaTeX manuscript layout, tables, multi-line equations, float placement, venue page limits (ICML, NeurIPS, ICLR, arXiv), and XeLaTeX CJK typography via closed-loop PDF diagnosis, prose-preservation verification, and final visual PNG review. 论文 LaTeX 排版与版面视觉审计（溢出定位、三线表、双栏公式折行、浮动体排布、顶会压页与中文 XeLaTeX 排版）。Do NOT use for drafting or rewriting paper prose (-> paper-write) or designing/drawing standalone figures (-> paper-figure-craft).
---

# LaTeX Typesetting and Layout Verification

Run final page-limit layout and visual typesetting in **Stage 3 (after claims, tables, and prose are frozen)** — do not repeatedly squeeze page limits or maintain dual-language layout during early drafting or structural revisions. The lead model resolves overflows, table geometry, float placement, and page budgets in one batched pass without altering prose or numerical values. Invoke `scripts/rds_cli.py typeset --snapshot / --verify` silently in the background.

## Batched Verification Protocol

1. Capture a prose-token snapshot: `python skills/latex-typeset/scripts/layout_audit.py MAIN_TEX --snapshot-prose SNAP.json`.
2. Collect all overfull boxes, float collisions, and margin violations once (`layout_audit.py MAIN_TEX --log LOG --pdf PDF --json [--render-annotated]` or `paper_gate.py PAPER_ROOT --fix --layout-check [--render-pages]`), apply layout fixes in one batch, recompile, and verify prose invariance (`--verify-prose`).
3. Render and visually inspect preview PNGs (`.gate_cache/typeset_preview/` or `.gate_cache/layout_preview/page_*.png`) on template changes, strict page limits, and final delivery: offload multi-page PNG inspection to a read-only `Model="flash"` visual subagent returning a <=300-word text defect table (`Page | Region | Defect | Fix`) so bulk images never bloat main context (inspect 1–2 focal pages directly only on final sign-off or contested visuals).

## Typography Standards & Prohibited Shortcuts

- **Preferred practice**: `aligned`/`multline` with `\allowbreak` and `xurl` for wide displays; `booktabs` with `tabularx` or `\small` and captions placed above tables; `[t]`/`[tp]` floats positioned 1–2 paragraphs before first reference; `\looseness=-1` only for 1–3 trailing orphan words; shared `latex/sections_{en,zh}/` layout structure once the Chinese edition is drafted in Stage 3.
- **Prohibited shortcuts**: Negative vertical spacing (`\vspace{-4pt}`, `\vskip`), baseline or margin compression (`\baselinestretch`, `\linespread`), `\tiny` or `\scalebox`/`\resizebox < 0.80`, vertical table rules (`|c|`), and `[H]` float overrides.

## Read on Demand

- [Venue recipes & XeLaTeX CJK](references/venue-recipes.md) · [LaTeX fix examples](references/fix-cookbook.md)
