---
name: paper-figure-craft
description: Design, render, and quantitatively audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML+SVG, or Matplotlib. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication figures

The lead model directly designs, codes, binds (`RESULTS.json` / `numbers/*.json`), and visually reviews all figures.

## Four-Stage Narrative & Show-Don't-Tell Workflow ([full protocol](references/narrative-and-show-workflow.md))

1. **Storyboard & Style Lock (`Stage 0–1`)**: Map paper-wide Claim–Doubt–Figure roles in `FIGURE_STORYBOARD.md` (one punch per figure, shared visual dictionary), route to **Type I** (mechanism/system), **Type II** (math/dynamical geometry), or **Type III** (empirical/multimodal data), lock height budget (`Compact Strip <= 2.6 in` vs. `Full Anchor 3.2–4.2 in`), and draft the 2–3 sentence caption *before* coding so symbols match prose 1-to-1.
2. **Pre-Drawing Verification & De-Boxing (`Stage 2`)**:
   - *Type I*: Write the causal topology contract + **Box-to-Object audit**—turn planners, replay windows, and loss pulls into concrete visual objects (trajectory fans, cross-episode timeline strips, $\ell_2$ iso-contours with `// sg` pull vectors; atomic layers as slim trapezoids, **plain text boxes `<= 25%`**).
   - *Type II / III*: Run `scout_math.py` (exact equation parity, continuous fields over bullseye cartoons) or `scout_data.py` (surface vs. diagnostic observable + objective slice rule + `numbers/<fig>.json`).
3. **Hard Tool Split, [Palette/Typography Binding](references/palettes-and-typography.md) & De-AI Restraint (`Stage 3`)**:
   - **Type I diagrams -> LaTeX Ti*k*Z** (`scripts/render_tikz.py`, `sourcesanspro` + `newtxmath`; **never** Matplotlib `FancyBboxPatch`); **Type II/III plots -> Matplotlib** (`templates/mpl_nature_style.py`, `Arial/Helvetica` or `STIXGeneral` + `stix`/`cm`; **never** `DejaVu Sans`).
   - Pure `#FFFFFF` canvas, sharp `#000000` ink (`0.55 pt` axes, never `#64748B` gray subtext), unified low-saturation 1–2 accents (`#007257` Ours, `#D55E00` focal path, `#666666` baselines; no LLM brick-red/teal SaaS cards), `0` text/KPI stickers inside frames (`#B0B0B0` border), `<=1` legend (prefer `0`, zero common-sense legends), `0` icons/emojis, `aspect="equal"` on 2D trajectories/crops.
4. **Three-Pass Loop: `v1` Render -> `v2` Gate Fix -> `v3` Subtractive De-AI Audit (`Stage 4`)**: Clear `audit_figure_taste.py` (`v1 -> v2`), then run a mandatory **subtractive De-AI pass (`v2 -> v3`)** removing boxed equations, floating English glosses, redundant grids/legends, and crowded arrows.

## Deterministic Figure Gate

Run before loading any PNG into context:
`python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> [--source <src>] --kind <diagram|plot> [--topology-spec "StageA,StageB"]`

Auto-discovers sibling `<stem>.{py,tex,svg,html}` and `# @topology:` comments; hard-fails on missing stages or `<7 pt` fonts, and flags overlaps, clipping, ASCII-math, `imshow` `aspect="auto"`, and low-contrast gray text. Inspect only the passing PNG (`Model="flash"` subagent if context `>=150k`; `>=82/100` ACCEPT / `>=90/100` ORAL per [nine-axis rubric](references/taste-rubric-and-benchmarks.md)).
