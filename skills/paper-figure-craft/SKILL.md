---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

The lead model designs, codes, binds (`RESULTS.json` / `figure_manifest.json`), and visually verifies all figures, invoking `rds fig <audit|compose|joint|set|readability|html|tikz|views>` silently.

## Scientific Visual Comparison Order

Evaluate every figure strictly in this order ([aesthetics & exemplars](references/scientific-aesthetics-and-exemplars.md)):
1. **Print-size recognizability**: Is the core scientific relationship readable at final print width (`3.3–3.5 in` 1-col; `6.7–7.2 in` 2-col)?
2. **Visual hierarchy**: Do the main result and controls form the right figure-ground hierarchy (one Fig-1 Hero `>=45–55%`; never flatten a real 3D/spatial hero into 2D boxes)?
3. **Reading order**: Do font size, weight, and contrast support `eye_flow` and `reading_path` (`entry -> mechanism -> payoff`)?
4. **Encoding stability**: Do lines, colors, and spacing carry consistent meaning ([palettes & typography](references/palettes-and-typography.md))?
5. **Data truthfulness**: Do local refinements preserve truthful data interpretation?

## Rendering & Verification ([visual grammar](references/narrative-and-show-workflow.md))

- **Spec & restraint**: Lock `figure_manifest.json` + caption (`<=60` words) first. Match Type I topology to `forward()` (`<=25%` boxed prose; no `BEST`/`=Oracle` badges); bind Type II/III directly to `numbers/<fig>.json`.
- **Pure-vector split**: Type I via HTML/SVG (`render_html_svg.py`, `1:1 pt` `viewBox`) or TikZ (`render_tikz.py`), avoiding rasterizing CSS/SVG patterns and Type-3 stroke text; Type II/III via Matplotlib `mpl_nature_style.py` + `rds fig compose`.
- **Gate ([criteria](references/taste-rubric-and-benchmarks.md))**: Run `python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> --json` (exits `0` iff `blocking_issues == []`), then `rds fig readability`, `rds fig joint`, and `rds fig set`. Inspect passing PNGs via a `Model="flash"` subagent when context `>150k` tokens.
