---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

Design, plot from verified data (`RESULTS.json`), and visually verify figures directly, running `rds fig <audit|compose|set|readability|html|tikz>` silently.

## Planning and Verification

- **Brief alignment before plotting**: Confirm the takeaway, layout, reading order, label cap (`<= 6`), and what stays out before rendering; for architecture diagrams, show 3 rough layouts first.
- **Localized edits**: Fix only the flagged panel instead of redrawing approved panels. After 2 rejections on one figure, reset composition rather than nudging margins.
- **Vector rendering**: Use HTML/SVG (`rds fig html`) or TikZ (`rds fig tikz`) for conceptual diagrams, and Matplotlib with `rds fig compose` for data plots, sized for final print width (`3.3–3.5 in` 1-col; `6.7–7.2 in` 2-col).
- **Visual checks**: Pass `rds fig audit <img.png> --tex-root <paper_dir> --json`, `rds fig readability`, and `rds fig set`. Before asking the researcher to review a main figure, run a PNG-only cold read via a `Model="flash"` subagent and check symbol/arrow parity against the citing prose.
