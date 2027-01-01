---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

Design figures directly, plot from verified data (`RESULTS.json` / `numbers/<fig>.json`), and visually verify outputs. Run `rds fig <audit|compose|set|readability|html|tikz>` silently.

## Alignment and Revision Rules

- **Quick brief before plotting**: Confirm 5 items in chat—(1) takeaway, (2) main visual and medium (keep 3D/spatial where helpful), (3) reading order, (4) `<= 6` labels, (5) omissions. For diagrams, show 3 rough layouts in one HTML page first.
- **Edit only what failed**: Fix only the flagged panel in place; never redraw approved sibling panels.
- **Reset after two rejections**: After 2 human rejections on one figure, stop nudging margins/colors and rethink the layout or medium.

## Visual Checks ([aesthetics & exemplars](references/scientific-aesthetics-and-exemplars.md))

1. **Print size**: Legible at final width (`3.3–3.5 in` 1-col; `6.7–7.2 in` 2-col).
2. **Focus**: One dominant element in Figure 1 (`>= 45–55%` weight), quiet secondary ink.
3. **Consistency**: Steady reading order, shared colors, clear strokes ([palettes](references/palettes-and-typography.md)).
4. **Accuracy**: Exact parity with `RESULTS.json`, equations, and `forward()` (`<= 25%` boxed text).

## Rendering and Cold-Read Checks ([workflow](references/narrative-and-show-workflow.md) · [criteria](references/taste-rubric-and-benchmarks.md))

- **Vector split**: Diagrams in HTML/SVG (`render_html_svg.py`, `1:1 pt` `viewBox`) or TikZ (`render_tikz.py`, no `<pattern>`/Type-3); data plots in Matplotlib (`mpl_nature_style.py` + `rds fig compose`).
- **Audit + cold read**: Clear `rds fig audit <img.png> --tex-root <paper_dir> --json` (`blocking_issues == []`), `rds fig readability`, and `rds fig set`. Before showing a main figure, send **PNG-only** to `Model="flash"` (*"3s takeaway? eye path? unclear labels?"*) and check symbol/arrow parity against citing prose.
