---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

Lead designs, codes, binds (`RESULTS.json` / `numbers/<fig>.json`), and visually verifies all figures, running `rds fig <audit|compose|set|readability|html|tikz>` silently.

## Pre-Plot Human Locks (No JSON Manifest Theater)

- **5-Line Conceptual Storyboard (30s chat approval before plotting)**: Propose 5 lines in chat before coding: (1) takeaway, (2) geometric hero / medium (keep real 3D/spatial heroes; never flatten to 2D boxes), (3) eye-flow (`entry -> mechanism -> payoff`), (4) `<=6` direct labels, (5) explicit omissions (no formula walls or `BEST`/`=Oracle` badges).
- **2-Reject Visual Circuit Breaker**: After 2 human rejections on one figure, stop tweaking palettes/margins and reset composition or medium in chat instead of grinding iterations.

## Visual Comparison Order ([aesthetics & exemplars](references/scientific-aesthetics-and-exemplars.md))

1. **Print-size legibility**: Readable at final width (`3.3–3.5 in` 1-col; `6.7–7.2 in` 2-col)?
2. **Hierarchy**: Clear figure-ground contrast (one Fig-1 Hero `>=45–55%`, quiet secondary ink)?
3. **Reading order & encoding**: Consistent eye-flow, colors, and strokes ([palettes & typography](references/palettes-and-typography.md))?
4. **Truthfulness**: Exact data bindings and `forward()` topology (`<=25%` boxed prose)?

## Rendering & Gate ([visual grammar](references/narrative-and-show-workflow.md) · [criteria](references/taste-rubric-and-benchmarks.md))

- **Pure-vector split**: Type I via HTML/SVG (`render_html_svg.py`, `1:1 pt` `viewBox`) or TikZ (`render_tikz.py`, no `<pattern>` / Type-3 text); Type II/III via Matplotlib `mpl_nature_style.py` + `rds fig compose`.
- **Gate**: Run `python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> --json` (exits `0` iff `blocking_issues == []`), plus `rds fig readability` and `rds fig set`. Inspect passing PNGs via a `Model="flash"` subagent when context `>150k` tokens.
