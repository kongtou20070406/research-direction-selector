# Figure Palettes, Curated Color Cards, and Typography

## 1. Black Structural Ink & Saturation Discipline

- **Pure `#000000` Structural Ink**: Always use `#000000` for axis spines (`0.50–0.55 pt`), tick labels, captions, and body text—never washed-out `#5C6573` / `#64748B` slate copy.
- **No Gridlines & Ghosted Baselines**: Set `axes.grid = False`, `lines.linewidth = 0.95–1.3 pt`, `markersize = 2.6–3.5 pt` (no white marker halos). When comparing many curves/variants, ghost background families at `alpha = 0.12–0.25` instead of adding rainbow hues.
- **Avoid `S = 1.00` Clipped Screen Primaries**: Raw RGB-clipped colors (`#007257`, `#005AB5`, `#D55E00`, `#FF0000`) look harsh on white paper. Keep line strokes in **mineral-muted `S = 0.35–0.75`** and fill/ribbon tints in **`S = 0.08–0.18`**. Lock **one** card per paper in `FIGURE_STORYBOARD.md` (`templates/mpl_nature_style.py` `COLOR_CARDS`) and sync *Ours* across Fig. 1, plots, and appendix.

## 2. Curated 8-Card Library (`get_color_card(name)` / `make_field_cmap(name)`)

| Card Key | Target Archetype & Venue Exemplars | Primary *Ours* (Stroke / Fill) | Secondary / Aux | Focal / Error / Pull | Baselines / Neutral |
|---|---|---|---|---|---|
| `science_steel` *(default)* | Type III empirical curves (*GraphCast*, *SiT*) | `#2E6B9E` / `#E3EEF7` | `#3D8577` / `#E2F0EC` | `#C85A3B` / `#F9E8E2` | `#7A828A` / `#A0A8B0` |
| `nature_npg` | *Nature* (`nrc`) discrete comparisons & bars/dots | `#3C5488` / `#E6EAF2` | `#2A8C7E` · `#4DBBD5` | `#E64B35` / `#FCEAE6` | `#7E6148` · `#B09C85` |
| `icml_sage` | ODEs, fixpoints & theory probes (*Consistency*, *Fold2Reason*) | `#4A7C6F` / `#E5F0EC` | `#5B748C` / `#E7EDF2` | `#A64253` / `#F5E4E7` | `#76716C` / `#A39E98` |
| `siggraph_pareto` | Pareto frontiers, FLOPs bubbles & grids (*Instant-NGP*, *DiT*) | `#337CA0` / `#DCEBF2` | `#6E9E7A` · `#C98A2C` | `#D96B52` / `#FBE8E4` | `#8A929A` / `#B2B8BF` |
| `neurips_mechanism` | Type I Ti*k*Z object showcase (*VAR*, *MAE*, *Huginn*) | Trainable `#2B5B84` / `#E3EEF7` | Frozen `#6E7885` / `#F0F2F5` | `// sg` pull `#C44D2B` | Buffer `#F5EFE6` (`#8C7A65`) |
| `iclr_glacier_field` | Type II continuous density & tangent fields (*Flow Matching*) | Ramp `#FFFFFF -> #EDF4FA -> #C2DCEE -> #7EB2D4 -> #3B759E` | Sample `#1F2428` (`0.65 pt`) | Mean path `#A63A2B` | Field `#52606D` |
| `nature_crameri` | *Nature Comms* (Crameri) uniform heatmaps & diverging maps | Seq `#F9F7F2 -> #D5E2C8 -> #8AB8A8 -> #468396 -> #19486A` | Div `#21588E <-> #F7F7F7 <-> #8E3219` | `#8E3219` | `#6E7885` |
| `depth_progression` | Monochromatic step/scale $T = 1 \to 64$ (*1000-Layer SSL-RL*) | `#C7E0F0 -> #8EC1DE -> #549BC7 -> #2A72A3 -> #15517E -> #083057` | — | — | `#7A828A` dashed |

## 3. Physical Column Geometry, Redundant Encoding & Typography

- **1:1 Print Column Widths**: Author directly at final print width—**Single-column `3.3–3.5 in`**, **1.5-column `4.5–5.5 in`**, **Double-column `6.7–7.2 in`**—never oversized canvases scaled down in LaTeX. Lock height class upfront: **`Compact Strip <= 2.6 in`** (single-row mid-paper figure) vs. **`Full Anchor 3.2–4.2 in`** (opening teaser).
- **Redundant Encoding & $L^*$ Monotonicity**: Combine hue with luminance contrast + linestyle/marker/direct label for B/W and CVD legibility; use monotonic-$L^*$ ramps (`iclr_glacier_field`, `nature_crameri`, `depth_progression`) rather than rainbow/jet maps. Choose the card from `COLOR_CARDS` that fits the paper's domain rather than enforcing a single personal color preference.
- **LaTeX/Ti*k*Z (mandatory for Type I architecture/mechanism diagrams; never Matplotlib `FancyBboxPatch`)**: `\usepackage[default,scale=0.88]{sourcesanspro}` (or venue-matched crisp sans/modern serif) + `\usepackage{newtxmath}` with `#000000` ink—never fall back to unstyled default Computer Modern gray labels or cliché LLM `"brick-red + slate/teal rounded card"` templates.
- **Matplotlib (Type II/III math & data plots; never default `DejaVu Sans`)**: `Arial / Helvetica`, `7–8 pt`, `mathtext.fontset = "stix"`, `axes.linewidth = 0.55`, pure `#000000` ink. For Type II mathematical/continuous-field geometry, `STIXGeneral` serif + `mathtext.fontset = "stix"` / `"cm"` paired with low-saturation continuous colormaps (`S_95 <= 0.25`, flat-ended colorbars flush with the axes box) is explicitly supported.

## 4. Truthfulness and Consistency Checks

1. **Message Trumps Beauty**: Zero number mismatch between plot annotations and manuscript tables, and zero cherry-picking, baseline truncation, or artificial smoothing of real discontinuities.
2. Keep the same model's color, marker, and linestyle identical across all panels and figures.
3. Use `set_aspect("equal", adjustable="box")` on any 2D physical spatial plot (never distort trajectories with unequal `x/y` scaling).
4. Use dot/dumbbell plots (or overlay raw seed/trial points) instead of arbitrary-baseline log bar charts.
5. Subtract *chartjunk* (decorative frames, prose paragraphs, redundant legends), while keeping structured micro-detail whenever complexity clarifies the mechanism (*"To clarify, add detail"*).
