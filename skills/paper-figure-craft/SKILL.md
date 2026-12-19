---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

Lead designs, codes, binds (`RESULTS.json` / `numbers/<fig>.json`), and visually verifies all figures, running `rds fig <audit|compose|set|readability|html|tikz>` silently.

## Pre-Plot & Revision Locks

- **5-Line Storyboard + 3-Layout HTML Picker**: Get 30s chat approval before plotting on 5 lines—(1) takeaway, (2) hero/medium (keep 3D/spatial), (3) eye-flow, (4) `<=6` labels, (5) omissions; for diagrams, show 3 layouts in one HTML page and await selection before polishing.
- **Panel-Isolation No-Regress Lock**: Revise only the flagged panel/layer in place; never redraw accepted sibling panels from scratch.
- **2-Reject Visual Circuit Breaker**: After 2 human rejections on one figure, stop tweaking margins/palettes and reset composition or medium in chat.

## Visual Order ([aesthetics & exemplars](references/scientific-aesthetics-and-exemplars.md))

1. **Print legibility**: Readable at final width (`3.3–3.5 in` 1-col; `6.7–7.2 in` 2-col)?
2. **Hierarchy**: One Fig-1 Hero `>=45–55%`, quiet secondary ink?
3. **Reading order**: Consistent eye-flow, colors, strokes ([palettes](references/palettes-and-typography.md))?
4. **Truthfulness**: Exact data/equation parity and `forward()` topology (`<=25%` boxed prose)?

## Rendering, Parity & Cold-Read Gate ([workflow](references/narrative-and-show-workflow.md) · [criteria](references/taste-rubric-and-benchmarks.md))

- **Pure-vector split**: Type I via HTML/SVG (`render_html_svg.py`, `1:1 pt` `viewBox`) or TikZ (`render_tikz.py`, no `<pattern>` / Type-3); Type II/III via Matplotlib `mpl_nature_style.py` + `rds fig compose`.
- **Gate + Mandatory 3s `flash` Cold-Read**: Run `python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> --json` (exits `0` iff `blocking_issues == []`), `rds fig readability`, and `rds fig set`. Before human review of any Hero/Type-I figure, send **PNG-only** (zero prompt/script context) to `Model="flash"` asking: *"3s takeaway? trace gaze path? unclear labels?"*.
