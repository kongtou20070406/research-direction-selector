---
name: paper-figure-craft
description: Design, render, and audit publication-grade scientific and ML conference figures (NeurIPS, ICML, ICLR, Nature) via TikZ, HTML/SVG, or Matplotlib, including figure taste and physical defect gates. 绘制与审计顶会论文图表。Do NOT use for paper prose drafting (-> paper-write), LaTeX layout or page-limit typesetting (-> latex-typeset), literature search (-> paper_search), or auto-tracing model code into a layer diagram (-> nn-svg-diagram).
---

# Publication Figures

The lead model directly designs, codes, binds (`RESULTS.json` / `figure_manifest.json`), and visually signs off all figures. **AI-first tool belt:** invoke `scripts/rds_cli.py fig <audit|compose|joint|set|readability|html|tikz|views>` silently in the background and present only visual findings or finalized figures — never ask the researcher to type commands.

## Four-Stage Workflow ([full protocol & visual grammar](references/narrative-and-show-workflow.md))

1. **Storyboard, Hook & Shared Manifest (`Stage 0–1`)**: Read Abstract/Intro (or `paper-write` Gate 1 `memorable_hook`) first and lock a shared `figure_manifest.json` (`hook`, `palette`, `symbols`, `headline_numbers` with explicit metric names, and `panels` with `area_share` matching Intro emphasis—never allocate >=30% of Figure 1 to a 1-sentence engineering note). Default **Figure 1** to a **Composite Payoff** visualizing the paper's sharpest contrast (pure pipeline checklists rarely win Figure 1). Author at **1:1 print width** (`3.3–3.5 in` 1-col / `6.7–7.2 in` 2-col) and height budget (`Compact Strip <= 2.6 in` vs. `Full Anchor 3.2–4.2 in`), drafting the caption first.
2. **De-Box & Pre-Drawing Verification (`Stage 2`)**: Type I writes a topology contract matching `forward()` plus a Box-to-Object audit (**`<= 25%` plain text boxes; `1–3` words or italic serif math inside shapes**, moving explanations to the caption). Type II checks equation parity; Type III binds `numbers/<fig>.json`.
3. **Tool Split, Hybrid Composition & Pure-Vector Style (`Stage 3`, [palettes & typography](references/palettes-and-typography.md))**:
   - **Type I diagrams -> HTML/SVG or LaTeX Ti*k*Z** (`scripts/render_html_svg.py` using `1:1 pt` `viewBox` + starters `templates/html_{macro_micro_mechanism,training_swimlane,composite_payoff}.html`, or `scripts/render_tikz.py`; never Matplotlib `FancyBboxPatch`). Ban `<pattern>` (use `clipPath` vector lines), `opacity < 1` / `box-shadow` / `filter` (rasterize in PDF), `paint-order: stroke` (Type 3 bitmap fonts; use `<rect>` halos), and raw code identifiers (`grad_accum`, `W_kv`).
   - **Type II/III plots & Hybrid Hero Composites -> Matplotlib + `rds fig compose`**: Export Matplotlib panels with `apply_nature_rcparams(for_svg_composite=True)` (`svg.fonttype='none'`, `pdf.fonttype=42`, never `DejaVu Sans`, pure `#000000` ink) using the manifest's `palette`, then embed them losslessly alongside HTML/SVG schematics via `rds fig compose` (supports 2-pass `--charts` auto-cell measurement via `cells.json` so Matplotlib renders at exact zero-scale CSS grid dimensions -> `render_html_svg.py` pure-vector PDF + PNG).
4. **Physical Gate + Compiled-Page Readability & Narrative Audit (`Stage 4`)**: Clear every physical/DOM defect in `render_html_svg.py` and `audit_figure_taste.py` (`v1 -> v2`), then run **`rds fig readability <paper.pdf>`** (auto-wired into `rds verify`: 0-token PyMuPDF check for caption wall, margin overflow, microscopic `<5.5pt` labels, badge clutter, and ink coverage) and **`rds fig joint --paper <tex> --pdf <paper.pdf> --page 1`** (zero-memory page-level vision audit checking `self_explanatory >= 80`, `CAPTION_UNREADABLE`, `FACT_OR_AXIS_CONFLICT`, `BADGE_OR_VISUAL_CLUTTER`, `HOOK_WASTE`, `WEIGHT_MISMATCH`, `NAMELESS_METRIC`, `MISSING_CAUSAL_HINT`); run **`rds fig set --paper <tex> --images ...`** via `contact_sheet.png` (`v2 -> v3`).

## Deterministic Physical Defect Gate ([criteria](references/taste-rubric-and-benchmarks.md))

Run before loading any PNG into context:
`python skills/paper-figure-craft/scripts/audit_figure_taste.py <img.png> [--source <src>] [--kind diagram|plot] [--topology-spec "StageA,StageB"] [--views <dir>] [--allow-cjk] [--json]`

Auto-discovers sibling `<stem>.{py,tex,svg,html,pdf}` and `# @topology:` comments; exits `0` (`PASS`) iff `blocking_issues == []`. Inspect only the passing PNG (`Model="flash"` subagent if context `>=150k`).
