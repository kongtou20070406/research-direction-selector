---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

The lead model directly designs, codes, binds (`RESULTS.json` / `numbers/*.json`), and visually signs off all figures. **AI-first tool belt:** invoke `scripts/rds_cli.py fig <audit|html|tikz>` silently in the background and present only visual findings or finalized figures to the researcher — never ask them to type commands.

## Four-Stage Workflow ([full protocol](references/narrative-and-show-workflow.md))

1. **Storyboard & Geometry (`Stage 0–1`)**: Lock Claim–Doubt–Figure roles in `FIGURE_STORYBOARD.md`, route to **Type I** (mechanism), **Type II** (math/field geometry), or **Type III** (empirical/multimodal), author at **1:1 print width** (`3.3–3.5 in` 1-col / `6.7–7.2 in` 2-col) and height budget (`Compact Strip <= 2.6 in` vs. `Full Anchor 3.2–4.2 in`), and draft the caption first so symbols match prose 1-to-1.
2. **Pre-Drawing Verification (`Stage 2`)**: Type I writes a topology contract + Box-to-Object audit (`<= 25%` plain text boxes); Type II checks exact equation parity; Type III pairs a surface metric with a diagnostic observable exported to `numbers/<fig>.json`.
3. **Tool Split & Style Binding (`Stage 3`, [palettes & typography](references/palettes-and-typography.md))**:
   - **Type I diagrams -> LaTeX Ti*k*Z or HTML/SVG** (`scripts/render_tikz.py` or `scripts/render_html_svg.py` with DOM overflow probe & metadata scrubbing; never Matplotlib `FancyBboxPatch`).
   - **Type II/III plots -> Matplotlib** (`templates/mpl_nature_style.py` with `pdf.fonttype=42` and `save_clean_pdf()` render-time text-overlap assertion; never `DejaVu Sans`, pure `#000000` ink, one paper-wide color card).
4. **Gate & Subtractive De-AI Pass (`Stage 4`)**: Clear all blocking defects in `audit_figure_taste.py` (`v1 -> v2`), then inspect the passing PNG (`v2 -> v3`, stop early once clean) to remove chartjunk (`0` frame stickers, `<= 1` legend, `0` boxed equations).

## Deterministic Physical Defect Gate ([criteria](references/taste-rubric-and-benchmarks.md))

Run before loading any PNG into context:
`python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> [--source <src>] [--kind diagram|plot] [--topology-spec "StageA,StageB"] [--allow-cjk] [--json]`

Auto-discovers sibling `<stem>.{py,tex,svg,pdf}` and `# @topology:` comments; exits `0` (`PASS`) iff `blocking_issues == []` (hard-fails on `<7 pt` fonts, clipping, text overlaps, raw ASCII math, `imshow aspect="auto"`, `DejaVu Sans`, washed-out `#64748B` gray ink, missing topology stages, or sibling PDF Type 3 / multipage / metadata / English-mode CJK fallback leaks). Inspect only the passing PNG (`Model="flash"` subagent if context `>=150k`).
