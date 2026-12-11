---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

The lead model designs, codes, binds (`RESULTS.json` / `figure_manifest.json`), and visually verifies all figures for human readability. Invoke `scripts/rds_cli.py fig <audit|compose|joint|set|readability|html|tikz|views>` silently in the background and present only visual findings or finalized exhibits.

## Four-Stage Visual Protocol ([visual grammar](references/narrative-and-show-workflow.md))

1. **Manifest & Scope Alignment (`Stage 0–1`)**: Read the Stage 0 blueprint or Abstract/Introduction first and lock `figure_manifest.json` (`hook`, `palette`, `symbols`, `headline_numbers` with explicit metric names, and `panels` whose area shares match narrative emphasis; never devote `>= 30%` of Figure 1 to a one-sentence engineering detail). Default **Figure 1** to a concise conceptual or composite contrast comprehensible within three seconds. Author at **1:1 print width** (`3.3–3.5 in` single-column; `6.7–7.2 in` double-column) and draft a brief caption (`<= 60` words) before drawing.
2. **Schematic Restraint & Data Binding (`Stage 2`)**: Architecture schematics (`Type I`) verify topology against `forward()` and minimize plain text boxes (`<= 25%` boxed prose; 1–3 words or italic math symbols inside shapes, delegating explanation to the caption). Use restrained single-point emphasis when close series require visual disambiguation, and avoid repetitive callout badges (`BEST`, `=Oracle` spam). Quantitative plots (`Type II/III`) bind directly to `numbers/<fig>.json`.
3. **Pure-Vector Rendering (`Stage 3`, [palettes & typography](references/palettes-and-typography.md))**:
   - **Schematics (`Type I`)**: Render via HTML/SVG (`scripts/render_html_svg.py`, `1:1 pt` `viewBox`) or LaTeX Ti*k*Z (`scripts/render_tikz.py`), never Matplotlib box patches. Avoid `<pattern>`, `opacity < 1`, `box-shadow`, `filter`, `paint-order: stroke` (Type 3 bitmaps), and raw code identifiers (`grad_accum`, `block_xy`).
   - **Plots & Hybrid Composites (`Type II/III`)**: Export Matplotlib panels with `apply_nature_rcparams(for_svg_composite=True)` (`svg.fonttype='none'`, `pdf.fonttype=42`, pure `#000000` text) and compose losslessly alongside HTML/SVG schematics via `rds fig compose`.
4. **Compiled-Page Readability & Narrative Verification (`Stage 4`)**: Clear physical defects via `render_html_svg.py` and `audit_figure_taste.py`, then run **`rds fig readability <paper.pdf>`** (0-token PyMuPDF check for caption walls, margin overflow, microscopic `< 4.0 pt` labels, repetitive badge clutter, and excessive ink density) and **`rds fig joint --paper <tex> --pdf <paper.pdf> --page 1`** (zero-memory page-level visual audit requiring `self_explanatory >= 80`). Verify cross-figure coherence via `rds fig set --paper <tex> --images ...`.

## Deterministic Physical Defect Gate ([criteria](references/taste-rubric-and-benchmarks.md))

Run before loading any PNG into context:
`python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> [--source <src>] [--kind diagram|plot] [--topology-spec "StageA,StageB"] [--views <dir>] [--allow-cjk] [--json]`

Auto-discovers sibling `<stem>.{py,tex,svg,html,pdf}` and `# @topology:` annotations; exits `0` (`PASS`) iff `blocking_issues == []`. Inspect passing PNGs via a `Model="flash"` subagent when session context exceeds 150k tokens.
