# Figure Palettes, Curated Color Cards & Typography

## 1. Ink, Saturation & Typography Rules

- **Pure `#000000` Ink, Round Ticks & No Diagram Bold**: Use `#000000` for spines (`0.50–0.55 pt`), ticks, labels, and arrows—never washed-out `#64748B`/`#5C6573` gray. Set manual round Y-axis ticks (never auto-decimals like `30.3 / 50.8`) and avoid category-wide bolding in diagrams (bold single emphasis words at most). Keep `axes.grid = False`, `lines.linewidth = 0.95–1.3 pt`, `markersize = 2.6–3.5 pt` (ghost baselines `alpha = 0.12–0.25`).
- **Mineral-Muted Color**: Avoid clipped `S = 1.00` primaries; keep strokes in `S = 0.35–0.75` and fill ribbons in `S = 0.08–0.18`. Lock **one** card per paper (`templates/mpl_nature_style.py`) and sync *Ours* color/marker/linestyle across all figures.
- **Ti*k*Z (Type I diagrams; never Matplotlib `FancyBboxPatch`)**: `sourcesanspro` (scale `0.88`) + `newtxmath`, crisp `{Stealth[length=4.2pt,width=2.8pt]}` arrows, `#000000` ink.
- **Matplotlib (Type II/III plots; never `DejaVu Sans`)**: `Arial / Helvetica` (`7–8 pt`, `mathtext.fontset = "stix"`), or `STIXGeneral` serif + `stix`/`cm` for Type II continuous-field geometry with monotonic-$L^*$ colormaps.

## 2. Curated 8-Card Library (`get_color_card` / `make_field_cmap`)

| Card Key | Archetype / Exemplars | Primary *Ours* (Stroke / Fill) | Secondary / Aux | Focal / Pull | Neutral |
|---|---|---|---|---|---|
| `science_steel` *(default)* | Type III empirical curves (*GraphCast*, *SiT*) | `#2E6B9E` / `#E3EEF7` | `#3D8577` / `#E2F0EC` | `#C85A3B` / `#F9E8E2` | `#7A828A` · `#A0A8B0` |
| `nature_npg` | *Nature* discrete comparisons & dots | `#3C5488` / `#E6EAF2` | `#2A8C7E` · `#4DBBD5` | `#E64B35` / `#FCEAE6` | `#7E6148` · `#B09C85` |
| `icml_sage` | ODEs, fixpoints & theory probes | `#4A7C6F` / `#E5F0EC` | `#5B748C` / `#E7EDF2` | `#A64253` / `#F5E4E7` | `#76716C` · `#A39E98` |
| `siggraph_pareto` | Pareto frontiers & FLOPs grids (*DiT*) | `#337CA0` / `#DCEBF2` | `#6E9E7A` · `#C98A2C` | `#D96B52` / `#FBE8E4` | `#8A929A` · `#B2B8BF` |
| `neurips_mechanism` | Type I Ti*k*Z objects (*VAR*, *MAE*, *Huginn*) | Train `#2B5B84` / `#E3EEF7` | Frozen `#6E7885` / `#F0F2F5` | `// sg` `#C44D2B` | Buffer `#F5EFE6` (`#8C7A65`) |
| `iclr_glacier_field` | Type II continuous density & tangent fields | `#FFFFFF -> #EDF4FA -> #C2DCEE -> #7EB2D4 -> #3B759E` | Sample `#1F2428` | Mean `#A63A2B` | Field `#52606D` |
| `nature_crameri` | Uniform heatmaps & diverging maps (Crameri) | `#F9F7F2 -> #D5E2C8 -> #8AB8A8 -> #468396 -> #19486A` | Div `#21588E <-> #F7F7F7 <-> #8E3219` | `#8E3219` | `#6E7885` |
| `depth_progression` | Monochromatic scale $T = 1 \to 64$ | `#C7E0F0 -> #8EC1DE -> #549BC7 -> #2A72A3 -> #15517E -> #083057` | — | — | `#7A828A` dashed |

## 3. Truthfulness & Geometry Invariants

- Match every annotated number 1-to-1 with manuscript tables; never truncate baselines or smooth real discontinuities.
- Enforce `set_aspect("equal", adjustable="box")` on 2D physical/spatial plots; center the visual gutter and align baselines across side-by-side subfigures (never let left y-labels shove panels off-center).
- Prefer dot/dumbbell plots or raw trial overlays over arbitrary-baseline log bar charts.
