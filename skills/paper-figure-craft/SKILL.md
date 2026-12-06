---
name: paper-figure-craft
description: Design, render, and quantitatively audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ or Matplotlib. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication figures

The lead model directly designs, codes, binds (`RESULTS.json` / `numbers/*.json`), and visually reviews all figures.

## Four-Stage Narrative & Show-Don't-Tell Workflow ([full protocol](references/narrative-and-show-workflow.md))

1. **Storyboard, 1:1 Column Geometry & Style Lock (`Stage 0–1`)**: Map paper-wide Claim–Doubt–Figure roles in `FIGURE_STORYBOARD.md` (one punch per figure, discipline over personal style dogma), route to **Type I** (mechanism/system), **Type II** (math/dynamical geometry), or **Type III** (empirical/multimodal data), set **1:1 physical print width** (`3.3–3.5 in` 1-col / `4.5–5.5 in` 1.5-col / `6.7–7.2 in` 2-col) + height budget (`Compact Strip <= 2.6 in` vs. `Full Anchor 3.2–4.2 in`), and draft the 2–3 sentence caption *before* coding so symbols match prose 1-to-1.
2. **Pre-Drawing Verification & De-Boxing (`Stage 2`)**:
   - *Type I*: Write the causal topology contract + **Box-to-Object audit**—turn planners, replay windows, and loss pulls into concrete visual objects (trajectory fans, cross-episode timeline strips, $\ell_2$ iso-contours with `// sg` pull vectors; atomic layers as slim trapezoids, **plain text boxes `<= 25%`**).
   - *Type II / III*: Run a short pre-plot check verifying exact equation parity and continuous fields over bullseye cartoons (Type II), or pairing a surface observable with a diagnostic observable + objective slice rule exported to `numbers/<fig>.json` (Type III).
3. **Hard Tool Split, [Palette/Typography Binding](references/palettes-and-typography.md) & De-AI Restraint (`Stage 3`)**:
   - **Type I diagrams -> LaTeX Ti*k*Z** (`scripts/render_tikz.py`, `sourcesanspro` + `newtxmath`; **never** Matplotlib `FancyBboxPatch`); **Type II/III plots -> Matplotlib** (`templates/mpl_nature_style.py`, `Arial/Helvetica` or `STIXGeneral` + `stix`/`cm`; **never** `DejaVu Sans`).
   - Sharp `#000000` structural ink (`0.55 pt` axes, never `#64748B` gray subtext), one domain-appropriate card from the neutral [COLOR_CARDS](references/palettes-and-typography.md) toolbox (`science_steel`, `nature_npg`, `icml_sage`, `siggraph_pareto`, `neurips_mechanism`, `iclr_glacier_field`, `nature_crameri`, or `depth_progression`) with **redundant encoding** (luminance + linestyle/marker/direct label) and monotonic-$L^*$ fields; subtract *chartjunk* (`0` frame stickers, `<=1` legend, `0` icons/emojis) while preserving load-bearing micro-detail (*"To clarify, add detail"*).
4. **Subtractive De-AI Audit (`v1 -> v2 -> v3`, stop early once clean) (`Stage 4`)**: Clear physical defects in `audit_figure_taste.py` (`v1 -> v2`), and run a subtractive De-AI pass (`v2 -> v3`) removing boxed equations, floating glosses, redundant grids/legends, and crowded arrows (stop immediately once zero physical defects or chartjunk remain—never invent extra versions just to hit 3 passes).

## Deterministic Figure Gate

Run before loading any PNG into context:
`python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> [--source <src>] --kind <diagram|plot> [--topology-spec "StageA,StageB"]`

Auto-discovers sibling `<stem>.{py,tex,svg}` and `# @topology:` comments; hard-fails on missing stages or `<7 pt` fonts, and flags overlaps, clipping, ASCII-math, `imshow` `aspect="auto"`, and low-contrast gray text. Inspect only the passing PNG (`Model="flash"` subagent if context `>=150k`; `>=82/100` ACCEPT / `>=90/100` ORAL per [nine-axis rubric](references/taste-rubric-and-benchmarks.md)).
