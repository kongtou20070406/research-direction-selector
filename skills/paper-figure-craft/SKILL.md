---
name: paper-figure-craft
description: Design, render, and quantitatively audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML+SVG, or Matplotlib. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication figures

The lead model directly designs, codes, binds (`RESULTS.json`), and visually reviews all figures.

## Positive Visual Craft

- **3-line mechanism contract before drawing**: Lock (a) the 2–3 physical/tensor causal flows matching the actual model code topology, (b) every mandatory arrow, and (c) metric direction tags (`↑`/`↓`).
- **Diagrams (`scripts/render_tikz.py`)**: White `#FFFFFF` canvas, `#000000` ink, `<=2` accents (`#D55E00` focal path), `<=12` labels, one job per panel, symbols matched 1-to-1 with caption and main text.
- **Plots (`templates/mpl_nature_style.py`)**: Export PNG + SVG with black `0.55 pt` axes, no grid, `#666666` baselines, `#007257` Ours, direct line-end labels, and `aspect="equal"` for 2D crops/trajectories.

## Deterministic Figure Gate

Run before loading any PNG into context:
`python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> [--source <src>] --kind <diagram|plot> [--topology-spec "StageA,StageB"]`

Auto-discovers sibling `<stem>.{py,tex,svg,html}` and `# @topology:` comments; hard-fails on missing stages or `<7 pt` fonts, and flags overlaps, clipping, ASCII-math, `imshow` `aspect="auto"`, and low-contrast gray text. Inspect only the passing PNG once (`Model="flash"` subagent if context `>=150k`; `>=82/100` ACCEPT / `>=90/100` ORAL per [nine-axis rubric](references/taste-rubric-and-benchmarks.md)).
