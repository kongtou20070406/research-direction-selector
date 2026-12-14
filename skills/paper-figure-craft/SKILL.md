---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

The lead model designs, codes, binds (`RESULTS.json` / `figure_manifest.json`), and visually verifies all figures for human readability. Invoke `scripts/rds_cli.py fig <audit|compose|joint|set|readability|html|tikz|views>` silently in the background and present only visual findings or finalized exhibits.

## Four-Stage Visual Protocol ([visual grammar](references/narrative-and-show-workflow.md) · [aesthetics & exemplars](references/scientific-aesthetics-and-exemplars.md))

1. **Manifest & Hero Alignment (`Stage 0–1`)**: Read the Stage 0 blueprint or Abstract/Introduction first and lock `figure_manifest.json` (`hook`, `role`, `palette`, `symbols`, `headline_numbers` with explicit metric names, `eye_flow` in `ltr | ttb | z_pattern | hero_left_stack_right`, `reading_path` ordered `entry -> mechanism -> payoff`, and `panels` with `[x, y, w, h]` or `{x, y, w, h}` top-left-origin boxes giving one dominant Hero visual `>= 45–55%` area on Figure 1 rather than equal-weight dashboard tiles; never devote `>= 30%` to a one-sentence detail). Author at **1:1 print width** (`3.3–3.5 in` 1-col; `6.7–7.2 in` 2-col) and draft a brief caption (`<= 60` words) before drawing. Primary arrows follow the dominant gaze direction; secondary feedback loops use muted styling and route around rather than backward through the focal path. Never flatten a real 3D/spatial hero into a generic 2D schematic merely to clean stickers or overlaps.
2. **Schematic Restraint & Data Binding (`Stage 2`)**: Architecture schematics (`Type I`) verify topology against `forward()` and minimize plain text boxes (`<= 25%` boxed prose; 1–3 words or italic math symbols inside shapes, delegating explanation to the caption). Use geometry, elevation drop-lines, and value-saturation contrast rather than floating prose callout boxes or `BEST`/`=Oracle` spam. Quantitative plots (`Type II/III`) bind directly to `numbers/<fig>.json`.
3. **Pure-Vector Rendering & Earned Depth (`Stage 3`, [palettes & typography](references/palettes-and-typography.md))**:
   - **Schematics (`Type I`)**: Render via HTML/SVG (`scripts/render_html_svg.py`, `1:1 pt` `viewBox`) or LaTeX Ti*k*Z (`scripts/render_tikz.py`), never Matplotlib box patches. Ban HTML CSS group `opacity < 1`, `box-shadow`, `filter`, `<pattern>`, `paint-order: stroke`, and raw code tokens (`grad_accum`, `block_xy`), while allowing crisp native SVG `fill-opacity`/`stroke-opacity` and vector `<linearGradient>`/`<radialGradient>`.
   - **Plots, 3D Manifolds & Hybrid Composites (`Type II/III`)**: Export Matplotlib panels with `apply_nature_rcparams(for_svg_composite=True)` (`svg.fonttype='none'`, `pdf.fonttype=42`, pure `#000000` ink); for 3D surfaces use `shade_surface_3d()` + `style_3d_manifold_axes()` (`rasterized=True, dpi=450` on the mesh only, crisp vector trajectories/axes) and compose via `rds fig compose`.
4. **Compiled-Page Readability & Narrative Verification (`Stage 4`)**: Clear physical defects via `render_html_svg.py` and `audit_figure_taste.py`, then run **`rds fig readability <paper.pdf>`** (0-token PyMuPDF check for caption walls, margin overflow, microscopic `< 4.0 pt` labels, repetitive badge clutter, and excessive ink density) and **`rds fig joint --paper <tex> --pdf <paper.pdf> --page 1`** (zero-memory page-level visual audit requiring `self_explanatory >= 80`). Verify cross-figure coherence via `rds fig set --paper <tex> --images ...`.

## Deterministic Physical Defect Gate ([criteria](references/taste-rubric-and-benchmarks.md))

Run before loading any PNG into context:
`python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> [--source <src>] [--manifest <figure_manifest.json>] [--kind diagram|plot] [--topology-spec "StageA,StageB"] [--views <dir>] [--allow-cjk] [--json]`

Auto-discovers sibling `<stem>.{py,tex,svg,html,pdf}` and `# @topology:` annotations; exits `0` (`PASS`) iff `blocking_issues == []`. Inspect passing PNGs via a `Model="flash"` subagent when session context exceeds 150k tokens.
