# Narrative-to-Object Figure Workflow & Four Universal Axioms

> Grounded in **Edward R. Tufte** (*Show the data; to clarify, add detail*), **Massimo Vignelli** (*Discipline over dogma; the grid liberates*), **Dieter Rams** (*Less, but better*), **Josef Müller-Brockmann** (*Grid systems and legibility*), and **Nicolas P. Rougier** (*Do not trust defaults; avoid chartjunk; message trumps beauty*).

## Four Universal Axioms

1. **Discipline Over Style Dogma**: Avoid generic LLM card grids; lock one domain-fit design system before coding.
2. **1:1 Print Sizing**: Author at final width (`3.3–3.5 in` 1-col, `4.5–5.5 in` 1.5-col, `6.7–7.2 in` 2-col) with `7–8 pt` type—never shrink oversized canvases.
3. **Redundant Encoding & Monotonic $L^*$**: Pair hue with luminance plus linestyle, marker, or direct label; keep continuous fields monotonic.
4. **Message Trumps Beauty**: Subtract *chartjunk* (frames, shadows, redundant legends), never outliers, discontinuities, or load-bearing detail.

## Stage 0–1: Storyboard, Archetype & Caption-First Spec

- **`FIGURE_STORYBOARD.md` (Stage 0)**: Assign each figure one claim, 1–2 reviewer doubts it resolves visually, one color card from [palettes-and-typography.md](palettes-and-typography.md), and bound data (`numbers/<fig>.json` / `RESULTS.json`).
- **Archetype & Height (`fig_spec.md <= 24` lines)**:
  - **Type I (Mechanism)**: Object-first—show states, trajectory fans, timeline strips, and error pulls in action.
  - **Type II (Math/Field Geometry)**: Exact numerical densities, vector fields, and trajectories (no concentric-bullseye caricatures).
  - **Type III (Empirical/Multimodal)**: Raw frames paired with scouted diagnostic metrics under a reproducible slice rule.
  - Lock height upfront: **`Compact Strip` (`<= 2.6 in`)** for mid-paper figures vs. **`Full Anchor` (`3.2–4.2 in`, `<= 5` units)** for teasers. Draft the 2–3 sentence caption first so symbols match prose 1-to-1.

## Stage 2–3: Pre-Drawing Check, Tool Split & De-AI Red Lines

- **Stage 2**: *Type I* writes a topology contract matching `forward()` plus a Box-to-Object audit replacing `"Planner"`/`"Buffer"`/loss boxes with trajectory fans, strips, and open-canvas iso-contours (**plain text boxes `<= 25%`**). *Type II/III* verifies equation parity or exports `numbers/<fig>.json`.
- **Stage 3**: **Type I -> LaTeX Ti*k*Z or HTML/SVG** (`scripts/render_tikz.py`, or `scripts/render_html_svg.py` for flexbox/grid + inline SVG schematics with DOM overflow probing and PDF metadata scrubbing; never Matplotlib `FancyBboxPatch`); **Type II/III -> Matplotlib** (`templates/mpl_nature_style.py` with `pdf.fonttype=42` and `save_clean_pdf()` text-overlap checks; never `DejaVu Sans`). Bind pure `#000000` ink and one card from [palettes-and-typography.md](palettes-and-typography.md).
- **De-AI Red Lines**: (1) `0` text/KPI stickers inside RGB frames (hairline `#B0B0B0` border, external `$o_t$` labels); (2) `<= 1` legend (prefer `0` direct labels); (3) `0` icons, emojis, drop shadows, or boxed equations; (4) `0` redundant bold titles or gratuitous `(a)(b)` headers.

## Stage 4: Closed Loop (`v1 -> v2 -> v3`, Stop Early Once Clean)

1. **`v1 -> v2` (Deterministic Gate)**: Run `scripts/audit_figure_taste.py <img.png> --source <src> --kind <diagram|plot> [--topology-spec ...]` until `blocking_issues == []` ([criteria](taste-rubric-and-benchmarks.md)).
2. **`v2 -> v3` (Subtractive Sign-Off)**: Visually inspect the passing PNG (`read_file`, or `Model="flash"` if context `>= 150k`); strip remaining empty boxes, glosses, or clutter and stop immediately once clean.
