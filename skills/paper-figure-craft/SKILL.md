---
name: paper-figure-craft
description: Design, render, and quantitatively audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML+SVG, or Matplotlib. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication figures

- **Lead-direct figure authoring and visual review**: The lead model directly designs and writes the TikZ, HTML+SVG, or Matplotlib figure code, binds numbers from `RESULTS.json`, runs `scripts/audit_figure_taste.py`, and performs the **final visual PNG review**—do not delegate figure scripts to coding workers.
- **3-line pre-draw mechanism contract (prevent blind redraws)**: Before coding any architecture/mechanism diagram or Fig. 1, lock in 3 lines: (a) the 2–3 physical or tensor causal links the reader must grasp in 3 seconds, (b) every mandatory flow arrow and coupling edge that cannot be omitted, and (c) metric direction tags (`↑`/`↓`) for any plotted numbers. Verify the final rendered PNG directly against those 3 lines.
- Render architecture diagrams with `scripts/render_tikz.py` (`sourcesanspro`, `newtxmath`). Export SVG and 360 DPI PNG. Use `#000000` structural ink and ≤2 accents.
- Give Fig. 1 one focal point visible in three seconds. Highlight the core feedback loop with one `#D55E00` arrow. Use ≤12 labels, ≤1 short equation and a `same weights` callout for shared predictors.

## Multi-panel layout

- Give each panel one job. Use clean, equal-sized blocks in the overview. Move nested sub-blocks and equations to the corresponding zoomed panels.
- Enlarge core primitives until readable at final print size. Remove micro-text, bottom equation lines, domain superscripts and qualifiers such as `\in C^{m\times g}` and `(zero-DC)`.
- Delete redundant gray wire labels (`input injection`, `output scaling`, `parallel from f`) and repetitive step or shape tags (`(k=1)`, `C/2 pairs`, vertical `Conv 1x1`).
- Match symbols one-to-one across figure, caption and main text. Check whether each depicted operator is `\phi_{1,1}` or `\phi_{\beta,\gamma}` and use its exact form in all three places.

## Plots and acceptance

- Use `templates/mpl_nature_style.py`. Export PNG and SVG with black ticks, labels and 0.55 pt axes, no grid, bold lowercase panel letters, 1.0–1.3 pt curves, CI ribbons at α=0.10 and direct line-end labels. Keep baselines `#666666` and Ours `#007257` across figures.
- Set `set_aspect("equal", adjustable="box")` for physical 2D trajectories. Use dot or dumbbell plots for log-scale comparisons.
- Check each arrow endpoint, percentage and ratio against source JSON and manuscript tables. Verify the condition as well as the value (`+0.231` at `T=8`).
- Render at final column width and print DPI, then run `python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> --source <src> --kind <diagram|plot>` first to clear all 0-token ASCII-math, label-overlap/clipping, whitespace, and contrast issues before loading any PNG into LLM context. When main context exceeds 150k tokens, delegate intermediate visual checks to a clean-context subagent and inspect only the final passing PNG once at final size. Require ≥85/100 for ACCEPT or ≥90/100 for ORAL under the [nine-axis rubric](references/taste-rubric-and-benchmarks.md).
