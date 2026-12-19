# Scientific Figure Aesthetics & Iconic Exemplars

> Grounded in **Bang Wong** (*Nature Methods* "Points of View": *Salience*, *Gestalt Principles*, *Negative Space*, *Layout*, *Overview Figures*), **Jen Christiansen** (*Building Science Graphics*), **Nicolas P. Rougier** (*Scientific Visualization: Python + Matplotlib*), and *Nature*/*Science* editorial art direction.

Passing physical defect checks (`0` overlaps, `0` clips, `0` stickers) only guarantees a figure is **not broken**—not visually compelling. Unconstrained LLMs cleaning up defects regress to flat 2D box-and-arrow diagrams paired with equal-sized line plots ("textbook dashboard syndrome").

## 1. Five Laws of Publication-Grade Scientific Art

1. **One Unmistakable Visual Hero (`>= 45–55%` Visual Mass)**:
   - Anchor Figure 1 around **one domain-native geometric or physical object** (3D manifold, spatial trajectory, tensor/molecular structure, or input-to-output transformation) using an asymmetric editorial split (e.g., left 55% Hero + right 45% stacked quantitative panels) rather than equal-sized boxes competing for attention.
   - **Anti-Flattening Rule**: When fixing stickers or collisions on a strong 3D/spatial hero, fix typography, elevation, and margins—never flatten the geometry into a generic 2D schematic.
2. **Pre-Attentive Figure-Ground & Value-Saturation Hierarchy (Wong / Christiansen)**:
   - Push background meshes, reference surfaces, and competing baselines into low-saturation cool neutrals (`alpha 0.15–0.35`, `0.25–0.45 pt`). Reserve high chroma and crisp luminance contrast strictly for **1 focal trajectory, mechanism, or failure boundary** (`1.4–2.4 pt` bold stroke) that remains legible at thumbnail squint.
3. **Earned Materiality & Spatial Depth (Rougier / *Nature*)**:
   - **3D Data & Manifolds (Matplotlib)**: Apply directional `LightSource` shading (`shade_surface_3d()` + `style_3d_manifold_axes()` in `templates/mpl_nature_style.py`), subtle surface translucency (`alpha=0.72–0.85`), hairline mesh (`0.3–0.4 pt`), and **orthogonal projection drop-lines** onto the base plane (`rasterized=True, dpi=450` on surface mesh only; vector axes, trajectories, and text).
   - **2D Vector Schematics (HTML/SVG & Ti*k*Z)**: Use **true-vector SVG `fill-opacity`/`stroke-opacity` and `<linearGradient>`/`<radialGradient>`** (never HTML CSS `opacity < 1`, `box-shadow`, `filter`, or `<pattern>`), clean `<clipPath>` cuts, and a **3-tier stroke ladder**: primary data `1.4–2.2 pt`, axes/connectors `0.50–0.75 pt`, guides/ticks `0.25–0.35 pt`.
4. **Show Geometry, Delete Text Crutches (Tufte / Distill)**:
   - Replace floating callout walls (*"WORSE: floats in noise"*) with **2–4 word direct labels** beside markers/curves, elevation drop-lines, and generous **active negative space** without enclosing card-in-card borders.
5. **Mineral Editorial Palette & Quiet Typography**:
   - Lock one mineral-muted palette card from [palettes-and-typography.md](palettes-and-typography.md) (1 editorial primary + 1 restrained focal pull + architectural grays), sans-serif labels (`Arial`/`Helvetica`, 7–8 pt) paired with italic serif math (`STIX`), bold lowercase panel letters (**a, b, c**) top-left, zero promotional stickers (`BEST`, `SOTA`).

## 2. Iconic Pre-AI & Editorial Exemplars (Anatomical Reference)

| Exemplar | Venue | Why Human Readers Remember It Immediately | Transferable Craft Pattern |
|---|---|---|---|
| **AlphaFold 2** (Jumper et al., 2021) | *Nature* | 3D ribbon carries continuous pLDDT confidence color with zero text boxes on the fold; Evoformer separates into calm lanes. | Encode continuous quantity directly onto the 3D object; let negative space group modules. |
| **NeRF** (Mildenhall et al., 2020) | ECCV | Real 3D ray marching through a translucent scene connects camera rays, 5D samples, MLP, and volume integration left-to-right. | Place the physical domain on the left as the Hero object and flow directly into the math. |
| **MAE** (He et al., 2022) | CVPR | Visual contrast of 75% masked real patches entering a large encoder vs. tiny decoder communicates efficiency in 2s (~8 words). | Express asymmetry via literal physical size/area contrast and real inputs, not rectangles. |
| **FlashAttention** (Dao et al., 2022) | NeurIPS | Contrasts physical GPU SRAM vs. HBM geometry beside tiled attention blocks and clean wall-clock bars—zero hype text. | Pair a concrete hardware/physical bottleneck diagram with one decisive measurement. |
| **Distill.pub** (Olah et al., 2017–2020) | Distill | Generous margins, muted neutral backgrounds, sharp figure-ground separation, and direct inline labels. | Use whitespace as structure; keep labels touching the curve or feature they name. |

## Pre-Draw Eye-Flow Contract

Declare one gaze path in your 5-line chat storyboard and figure manifest before composing multi-panel or mechanism figures (mechanically validated by `audit_figure_taste.py`):

| `eye_flow` | Required center geometry |
|---|---|
| `ltr` | Panel centers move strictly left-to-right in label order. |
| `ttb` | Columns run left-to-right; panels within each column run strictly top-to-bottom. |
| `z_pattern` | Rows run top-to-bottom; panels within each row move strictly left-to-right. |
| `hero_left_stack_right` | Primary hero (`>=45%` panel area) is left of every supporting panel; supporting panels stack top-to-bottom on the right. |

Labels, `reading_path`, caption references, and primary arrows must follow the same `entry -> mechanism -> payoff` sequence. Keep feedback arrows muted and route them around—not backward through—the primary focal path.
