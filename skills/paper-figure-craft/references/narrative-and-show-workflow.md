# Narrative-to-Object Figure Workflow & Visual Grammar

> Grounded in **Edward R. Tufte** (*Show the data; to clarify, add detail*), **Massimo Vignelli** (*Discipline over dogma; the grid liberates*), **Dieter Rams** (*Less, but better*), **Josef Müller-Brockmann** (*Grid systems and legibility*), and **Nicolas P. Rougier** (*Do not trust defaults; avoid chartjunk; message trumps beauty*).

## Four Universal Axioms

1. **Discipline Over Style Dogma**: Unconstrained LLMs regress to slide-deck card grids and rounded text boxes. Lock one paper-wide design system before coding—one warm/primary accent for *Ours*, one cool partner for the main baseline, neutrals for everything else.
2. **1:1 Print Coordinate Space**: Author at final column width (`3.3–3.5 in` / `8.25–8.5 cm` 1-col; `6.7–7.2 in` / `14.0–17.2 cm` 2-col) with **`1 SVG unit == 1 pt`** (`viewBox="0 0 486 H"` for `17.15 cm`). Never draw a `1040`-unit `viewBox` with `font-size="8"` that shrinks to `3.8 pt` in print.
3. **Redundant Encoding & Monotonic $L^*$**: Pair hue with luminance plus linestyle, marker, or direct label; keep continuous fields monotonic.
4. **Message Trumps Beauty**: Subtract *chartjunk* (frames, shadows, redundant legends, prose paragraphs inside boxes), never outliers, discontinuities, or load-bearing scientific detail.

## Stage 0–1: Storyboard, Figure-1 Payoff & Caption-First Spec

- **5-Line Storyboard + 3-Layout Picker (Stage 0, 30s chat approval)**: Before coding any figure, get human chat approval on 5 lines—(1) takeaway, (2) geometric hero / medium, (3) `eye_flow` path ([contract](scientific-aesthetics-and-exemplars.md#pre-draw-eye-flow-contract)), (4) `<=6` direct labels, (5) omissions—plus one color card ([palettes-and-typography.md](palettes-and-typography.md)) and bound data (`RESULTS.json` / `numbers/<fig>.json`). For HTML/SVG diagrams, render **3 parallel layout options in one page** and wait for human selection before polishing.
- **Figure 1 Default = Composite Payoff**: Across recent NeurIPS/ICLR/ICML/ACL award papers, `8/9` Figure 1s show a decisive empirical result (`5/9` pair a compact mechanism or real example panel with the result panel) and `0/9` are pure boxes-and-arrows pipelines. Put full architecture schematics in §3 unless Figure 1 pairs a compact mechanism contrast with the headline payoff (`templates/html_composite_payoff.html`).
- **Archetype & Height (`fig_spec.md <= 24` lines)**:
  - **Type I (Mechanism / Training Topology)**: Object-first—show tensors, routing, trajectories, timeline strips, and stop-gradient cuts in action.
  - **Type II (Math / Field Geometry)**: Exact numerical densities, vector fields, and trajectories (forbid hand-drawn schematic approximations).
  - **Type III (Empirical / Multimodal)**: Real frames or benchmark results paired with diagnostic observables under a reproducible slice rule.
  - Lock height upfront: **`Compact Strip` (`<= 2.6 in`)** for mid-paper figures vs. **`Full Anchor` (`3.2–4.2 in`, `<= 5` units)** for teasers. Draft the 2–3 sentence caption first so prose, equations (`Eq. N`), and figure symbols match 1-to-1.

## Stage 2: Box-to-Object Conversion & Geometric Primitive Vocabulary

Before coding any Type I figure, write a **Topology Contract** matching `forward()` and run a **Box-to-Object Audit** (**plain text boxes `<= 25%` of active area; `<= 1–3` words or italic serif math symbols inside any shape**, moving all explanatory sentences to the caption):

| Instead of a Generic Text Box… | Draw This Geometric Object |
|---|---|
| `"Thick Prelude"` vs. `"Thin Core"` | **Physical height / width contrast** showing `4.5d` vs. `0.5d` capacity directly + **dashed zoom lines** expanding the core into a micro view (`templates/html_macro_micro_mechanism.html`) |
| `"Frozen KV Cache"` / `"Token Sequence"` | **Capsule tensor strips** with colored RoPE/header caps or **oblique 3D stacked head slices** |
| `"Router / Top-k Gate"` | **12-bar micro-histogram** with a dashed threshold line $\tau$ highlighting selected active bars |
| `"Planner / Search"` | **Candidate trajectory fan** (faded rejected branches + bold selected rollout + terminal bars) |
| `"Training Schedule / TBPTT / no_grad"` | **Horizontal timeline swimlane** with proportional batch-mix bar, `clipPath` vector-hatched detached phase, red `// sg` slashes, and a live gradient skip arc (`templates/html_training_swimlane.html`) |
| `"Loss / Contrastive Objective"` | **Sliced chunk matrix** or **$5\times 5$ diagonal highlight matrix** / open-canvas iso-contours (never boxed equations) |

## Stage 3: Hard Tool Split & Pure-Vector HTML/SVG Safety

- **Type I -> HTML/SVG (`rds fig html` / `rds/doc/fig_render.py`) or LaTeX Ti*k*Z (`rds fig tikz`)**: Never Matplotlib `FancyBboxPatch`. Start from `templates/html_{macro_micro_mechanism,training_swimlane,composite_payoff}.html` and enforce **5 mandatory vector constraints**:
  1. **1:1 `pt` `viewBox`**: Keep printed text `>= 7.0 pt` primary (`>= 5.5 pt` subscripts/dense micro-labels); `render_html_svg.py` probes `getScreenCTM()` printed sizes.
  2. **Zero PDF rasterizers (keep native vector depth)**: Ban SVG `<pattern>` (use `<clipPath>` + parallel `<line>` elements), HTML CSS group `opacity < 1`, `box-shadow`, `text-shadow`, and `filter`—all force Chromium Skia to emit raster `/Image` streams. Native SVG `fill-opacity`/`stroke-opacity` and vector `<linearGradient>`/`<radialGradient>` remain pure vectors and are encouraged for subtle figure-ground depth (see [scientific-aesthetics-and-exemplars.md](scientific-aesthetics-and-exemplars.md)).
  3. **Zero Type-3 bitmap fonts**: Ban SVG `paint-order: stroke` on `<text>`; put a solid white `<rect>` behind labels crossing lines (tag `data-rds-halo="1"`).
  4. **Zero raw code identifiers or ASCII math**: Replace `W_kv`, `L_CE`, `grad_accum`, `<=`, `->` with typeset italic serif math (`<tspan class="m">` / `--katex`) or concise English nouns.
  5. **Visual cleanliness**: `0` text/KPI stickers inside RGB frames, `<= 1` legend (prefer direct labels or a frameless bottom swatch bar), `0` decorative icons/emojis/shadows/card-in-card nesting, restrained palette.
- **Type II / III -> Matplotlib (`templates/mpl_nature_style.py`)**: `pdf.fonttype=42`, `save_clean_pdf()` overlap assertion, never `DejaVu Sans`, pure `#000000` ink, one card from [palettes-and-typography.md](palettes-and-typography.md). For 3D physical manifolds or spatial surfaces, preserve the 3D Hero with `shade_surface_3d()` + `style_3d_manifold_axes()` (`rasterized=True, dpi=450` on the shaded surface only; vector axes, drop-lines, trajectories, and text) rather than flattening into 2D curves.

## Stage 4: Closed Loop, Cold-Read & Panel-Isolation Lock

1. **`v1 -> v2` (Deterministic Physical + Parity Gate)**: Pass `render_html_svg.py` (`0` probe issues) and `audit_figure_taste.py <img.png>` (`blocking_issues == []`: auto-discovers builder script/manifest, enforces `eye_flow`/Hero mass `>=45%`, and checks caption/panel/`Eq. N` parity; see [criteria](taste-rubric-and-benchmarks.md)).
2. **Mandatory Zero-Context 3s `flash` Cold-Read**: Before sending any Hero or Type-I figure for human review, send **PNG-only** (strip all prompt, caption, and script context) to a `Model="flash"` subagent asking: *(a) What is the 3-second takeaway? (b) Trace your exact gaze path across panels. (c) Which labels or equations are unclear?* Fix any gaze-path confusion or illegible label before presenting to the researcher.
3. **Panel-Isolation No-Regress Lock**: When revising a multi-panel figure after review, edit ONLY the targeted panel/layer in place (via panel-scoped helper or SVG `<g>` group)—never regenerate or redraw accepted sibling panels from scratch.
4. **2-Reject Visual Circuit Breaker**: If a figure gets 2 human rejections, stop tweaking palettes, line widths, or margins—step back in chat and reset composition or medium before writing another script; inspect `rds fig set` contact sheet before final sign-off.
