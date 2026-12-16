---
name: latex-typeset
description: Audit and polish LaTeX manuscript layout, tables, multi-line equations, float placement, venue page limits (ICML, NeurIPS, ICLR, arXiv), and XeLaTeX CJK typography via closed-loop PDF diagnosis, prose-preservation verification, and final visual PNG review. 论文 LaTeX 排版与版面视觉审计（溢出定位、三线表、双栏公式折行、浮动体排布、顶会压页与中文 XeLaTeX 排版）。Do NOT use for drafting or rewriting paper prose (-> paper-write) or designing/drawing standalone figures (-> paper-figure-craft).
---

# LaTeX Typesetting and Layout Verification

Run page-limit layout and visual typesetting in **Stage 3 (after claims, tables, and prose freeze)**—never squeeze pages during early drafting. The lead model resolves overflows, table geometry, floats, and page limits in one batched pass without altering prose or numbers, invoking `rds typeset --snapshot` / `--verify` silently.

## Batched Verification Protocol

1. Snapshot prose tokens: `python skills/latex-typeset/scripts/layout_audit.py MAIN_TEX --snapshot-prose SNAP.json`.
2. Collect all overflows, float collisions, and margin violations once (`layout_audit.py MAIN_TEX --log LOG --pdf PDF --json` or `paper_gate.py PAPER_ROOT --fix --layout-check`), fix in one batch, recompile, and verify prose invariance (`--verify-prose`).
3. Visually inspect rendered PNGs (`.gate_cache/typeset_preview/` or `.gate_cache/layout_preview/page_*.png`) on template changes, tight page limits, and final delivery via a read-only `Model="flash"` visual subagent (`<=300`-word defect table: `Page | Region | Defect | Fix`); inspect 1–2 focal pages directly only on final sign-off or contested visuals.

## Typography Rules & Prohibited Shortcuts

- **Use**: `aligned`/`multline` with `\allowbreak`, `xurl`, `booktabs` + `tabularx`/`\small` (captions above tables), `[t]`/`[tp]` floats placed 1–2 paragraphs before first `\ref`, and `\looseness=-1` for 1–3 orphan words only.
- **Ban**: Negative vertical spacing (`\vspace{-4pt}`, `\vskip`), baseline/margin compression (`\baselinestretch`, `\linespread`), `\tiny`, `\scalebox`/`\resizebox < 0.80`, vertical rules (`|c|`), and `[H]` floats.

## Read on Demand

- [Venue recipes & XeLaTeX CJK](references/venue-recipes.md) (mandatory on venue templates, page limits, anonymity, camera-ready, or XeLaTeX CJK) · [LaTeX fix examples](references/fix-cookbook.md)
