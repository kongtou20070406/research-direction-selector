# Narrative-to-Object Figure Workflow (4-Stage Protocol)

Turn manuscript claims into figures that *visually show* the mechanism, geometry, or data in action—avoiding isolated curve dumps, SaaS infographic cards, and empty text-box wiring diagrams.

## Stage 0: Manuscript-Wide Storyboard (`FIGURE_STORYBOARD.md`) & Shared Style

Before coding any single figure, lock the whole paper's figure plan in `FIGURE_STORYBOARD.md`:
1. **Claim–Doubt–Figure Map (One Punch per Figure)**: Assign each figure **one** primary scientific claim, **1–2 specific reviewer doubts** its geometry eliminates without prose crutches, and **cross-figure visual callbacks** (recurring state/trajectory motifs echoed from Fig. 1 to experiments).
2. **Single-Source Visual Dictionary & Numbers**: Lock one paper-wide palette/linestyle module (`style.py`, aligned with [palettes-and-typography.md](palettes-and-typography.md)) and read/emit `numbers/<fig>.json` (or `RESULTS.json`) so figures, captions, and tables never drift.

## Stage 1: Archetype Routing, Page-Height Budget & Caption-First Spec (`fig_spec.md`)

Write a concise `fig_spec.md` (`<= 24` lines) before writing figure code:
1. **Route by Archetype**:
   - **Type I — System / Mechanism Showcase (Object-First, NOT Box-First)**: Show observations, latent states, rollout branches, memory strips, and error-correction pulls *transforming in action*, reducing atomic neural layers to compact secondary symbols.
   - **Type II — Mathematical / Dynamical Geometry**: Exact numerical evaluation of the manuscript equations over full-domain continuous densities, vector fields, and trajectories.
   - **Type III — Empirical / Multimodal Data Story**: Raw observation/simulator frames paired with scouted quantitative observables under an objective slice rule.
2. **Hard Page-Height Budget**: Lock **`Compact Strip` (`<= 2.6 in` tall, single-row punch)** for mid-paper mechanism/math figures vs. **`Full Anchor` (`3.2–4.2 in` tall, `<= 5` primary units)** for opening teasers (expand to `6` only when an added unit carries an irreplaceable geometric proof and surrounding text is trimmed).
3. **Caption-First Symbol Lock**: Draft the 2–3 sentence caption *before* coding so every math symbol matches manuscript prose 1-to-1.

## Stage 2: Mandatory Pre-Drawing Verification ("Compute & De-Box Before Drawing")

- **Type I (`Topology Contract` + `Box-to-Object Conversion Audit`)**:
  1. *Topology Contract*: List exact modules (frozen vs. trainable/persistent), edge tensor symbols, and stop-gradient (`// sg`) or feedback closures matching `forward()` code.
  2. *Box-to-Object Audit*: List every process, search/planner, buffer/sliding window, and loss alignment, and state **what concrete visual object replaces its text box**—e.g., an unrolled candidate trajectory fan (faded rejected branches + highlighted selected rollout + terminal score bars) instead of a `"Planner"` box; a cross-episode timeline strip (`ep. k-1 | ep. k`) with staggered sliding-window brackets instead of a `"Replay Buffer"` box; open-canvas $\ell_2$ iso-contours with `sg(·)` anchor and pull vector instead of a boxed loss formula; slim trapezoids or hairline nodes for atomic encoders/heads. **Hard cap: plain text rectangles occupy `<= 25%` of active figure area**—visualize the paper's core tension directly rather than static wiring.
- **Type II (`scout_math.py`)**: Run a pre-plot script verifying analytical-vs-numerical equation parity, coordinate scaling, and contrast. Render continuous density fields + tangent fields + exact numerical trajectories; **forbid textbook `"concentric bullseye + 8 symmetric arrows"` caricatures**.
- **Type III (`scout_data.py` + `numbers/<fig>.json`)**: Screen candidate observables to pair a *surface-agreement* metric with a *mechanism-diagnostic* metric that exposes baseline failure, lock an objective reproducible non-cherry-picking slice rule (e.g., counterfactual distance threshold + median-error proximity), and export `numbers/<fig>.json` for caption/text verification.

## Stage 3: Hard Tool Split, Typography/Palette Binding & 4 De-AI Red Lines

1. **Mandatory Tool Routing**:
   - **Type I (Architecture / Mechanism)**: Author in **LaTeX Ti*k*Z** (`pdflatex` via `scripts/render_tikz.py`), crisp `{Stealth[length=4.2pt,width=2.8pt]}` arrowheads, native LaTeX math. **Never use Matplotlib `FancyBboxPatch` box diagrams.**
   - **Type II / III (Math / Data)**: Author in **Matplotlib** (`templates/mpl_nature_style.py`), **never default `DejaVu Sans`**.
2. **Strict Binding to [palettes-and-typography.md](palettes-and-typography.md)**:
   - *Typography & sharp `#000000` ink*: Ti*k*Z uses `sourcesanspro` (or venue-matched crisp sans/modern serif) + `newtxmath`; Matplotlib uses `Arial / Helvetica` (or `STIXGeneral` serif on Type II continuous-field geometry) + `mathtext.fontset = "stix"` / `"cm"`. Keep axes (`0.55 pt`), ticks, and body/sub-labels in **pure `#000000` black**—never washed-out `#64748B` / `#5C6573` gray subtext.
   - *Restrained paper-wide palette*: Follow the unified low-saturation 1–2 accent palette (`#007257` Ours, `#D55E00` focal error/intervention, `#666666` baselines on `#FFFFFF` paper); never fall into the cliché LLM `"brick-red + slate/teal rounded card"` template.
3. **Four De-AI Restraint Red Lines**:
   - **Zero text or KPI stickers inside observation/render frames**: Keep raw RGB/simulator frames clean inside hairline `#B0B0B0` (`0.6 pt`) borders with math labels (`$o_t$`) outside; place key slice markers directly on axis ticks instead of floating callout text inside curves.
   - **Zero common-sense legends & `<= 1` legend cap (prefer `0`)**: Never add a legend for obvious arrows (`Forward flow ->`) or dots; use direct line-end or inline math tags.
   - **Zero cartoon icons, emojis, drop shadows, or nested dashed container boxes** (typeset loss equations unboxed on open white canvas aligned with the `// sg` gate).
   - **Zero redundant bold long titles or gratuitous `(a)(b)` headers** when axis labels or regular-weight row/column tags already define the panel.

## Stage 4: Three-Pass Closed Loop (`v1` Render -> `v2` Gate Fix -> `v3` Subtractive De-AI Audit)

1. **`v1 -> v2` (Geometry & Quantitative Gate)**: Render `v1`, run `scripts/audit_figure_taste.py <img.png> --source <src> --kind <diagram|plot> [--topology-spec ...]`, and fix all overlaps, clipping, `< 7 pt` fonts, ASCII-math, aspect distortions, or missing stages to produce `v2`.
2. **`v2 -> v3` (Mandatory Subtractive De-AI Audit)**: Visually inspect `v2` (`read_file`, or `Model="flash"` subagent when context `>= 150k`) and record `fig_critique.md` answering:
   - *Does every core mechanism appear as an active visual object (`<= 25%` plain text boxes), or did any part regress into empty labeled rectangles?*
   - *Which elements can be subtracted—boxed formulas, floating English glosses, redundant grids/legends, crowded arrows, or washed-out gray labels?*
   Subtract clutter, render `v3`, re-confirm `audit_figure_taste.py` (`>= 82` ACCEPT / `>= 90` ORAL per [taste-rubric-and-benchmarks.md](taste-rubric-and-benchmarks.md)), and complete final visual sign-off (`#000000` sharpness, object clarity, typographic & chromatic restraint).
