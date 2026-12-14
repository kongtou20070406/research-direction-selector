# Scientific Figure Aesthetics & Iconic Exemplars

> Grounded in **Bang Wong** (*Nature Methods* "Points of View": *Salience*, *Gestalt Principles*, *Negative Space*, *Layout*, *Overview Figures*), **Jen Christiansen** (*Building Science Graphics*, Senior Graphics Editor at *Scientific American*), **Nicolas P. Rougier** (*Scientific Visualization: Python + Matplotlib*, *Ten Simple Rules for Better Figures*), and *Nature*/*Science* editorial art direction.

Passing physical defect checks (`0` overlaps, `0` clips, `0` stickers) only guarantees a figure is **not broken**—not that it is visually compelling. Unconstrained LLMs cleaning up defects often regress to the safest ugly local minimum: flat 2D box-and-arrow diagrams paired with equal-sized line plots ("textbook dashboard syndrome").

---

## 1. Five Laws of Publication-Grade Scientific Art

1. **One Unmistakable Visual Hero (`>= 45–55%` Visual Mass)**:
   - Anchor Figure 1 around **one domain-native geometric or physical object** (a real data-driven 3D manifold, spatial trajectory, molecular/tensor structure, or visual input-to-output transformation) rather than 3–4 equal-sized panels competing for attention.
   - Use an asymmetric editorial split—e.g., **Golden Split (left 55% Hero geometry + right 45% two tightly stacked quantitative panels)**—so the reader's eye lands on the primary phenomenon within one second, then confirms generality and boundaries on the right.
   - **Anti-Flattening Rule**: When cleaning stickers or label collisions on a strong 3D/spatial hero figure, **never flatten the geometry into a generic 2D schematic**—fix typography, elevation, and margins while preserving the physical visual anchor.
2. **Pre-Attentive Figure-Ground & Value-Saturation Hierarchy (Wong / Christiansen)**:
   - Never render context, baselines, and focal mechanisms at equal saturation or stroke weight.
   - Push background meshes, reference surfaces, and competing baselines into low-saturation cool neutrals (`alpha 0.15–0.35`, thin strokes `0.25–0.45 pt`).
   - Reserve high chroma and crisp luminance contrast strictly for **1 focal trajectory, mechanism, or failure boundary** (`1.4–2.4 pt` bold stroke). Test on `squint.png` (`1.2 mm` blur): the primary contrast must remain legible when fine text disappears.
3. **Earned Materiality & Spatial Depth (Rougier / *Nature*)**:
   - Flat rectangles with uniform fills and `1 px` black borders read immediately as machine-generated diagrams.
   - **3D Data & Manifolds (Matplotlib)**: Apply directional `LightSource` shading (`shade_surface_3d()` + `style_3d_manifold_axes()` in `templates/mpl_nature_style.py`), subtle surface translucency (`alpha=0.72–0.85`), hairline structural mesh (`0.3–0.4 pt`), and **orthogonal projection drop-lines** onto the base plane so off-manifold height is readable without prose. Keep the 3D surface mesh `rasterized=True` (`dpi=450`) while rendering ALL axes, trajectories, markers, and labels as crisp vector paths.
   - **2D Vector Schematics (HTML/SVG & Ti*k*Z)**: Use **true-vector SVG `fill-opacity`/`stroke-opacity` and `<linearGradient>`/`<radialGradient>`** (never HTML CSS group `opacity < 1`, `box-shadow`, `filter`, or `<pattern>`), clean overlapping layer cuts (`<clipPath>`), and a disciplined **3-tier stroke-weight ladder**: primary data/path `1.4–2.2 pt`, axes/connectors `0.50–0.75 pt`, guides/wireframes/ticks `0.25–0.35 pt`.
4. **Show Geometry, Delete Text Crutches (Tufte / Distill)**:
   - Every floating text callout box explaining *"WORSE: floats in noise"* or *"BEST: snaps to dome"* signals that form, elevation, and color temperature failed to communicate on their own.
   - Replace callout walls with **2–4 word direct labels** placed beside markers/curves, clean elevation drop-lines, and generous **active negative space** separating conceptual zones without enclosing outer borders or card-in-card boxes.
5. **Mineral Editorial Palette & Quiet Typography**:
   - Avoid default `tab10`, `jet`, and saturated neon rainbows unless required by an external benchmark convention. Lock one mineral-muted palette card from [palettes-and-typography.md](palettes-and-typography.md) (1 editorial primary + 1 restrained focal pull + architectural grays).
   - Pair clean sans-serif labels (`Arial`/`Helvetica`, 7–8 pt) with italic serif math (`STIX`), anchor bold lowercase panel letters (**a, b, c**) flush top-left, and avoid promotional stickers (`BEST`, `SOTA`, `=Oracle` spam).

---

## 2. Iconic Pre-AI & Editorial Exemplars (Anatomical Reference)

| Exemplar | Venue | Why Human Readers Remember It Immediately | Transferable Craft Pattern |
|---|---|---|---|
| **AlphaFold 2** (Jumper et al., 2021) | *Nature* | 3D ribbon geometry carries continuous pLDDT confidence color (deep blue -> orange) with zero text boxes on the fold; Evoformer separates cleanly into calm modular lanes. | Encode a continuous scientific quantity directly onto the real 3D object; let negative space group architectural modules instead of heavy frames. |
| **NeRF** (Mildenhall et al., 2020) | ECCV | Real 3D ray marching through a translucent scene connects camera rays, 5D samples, MLP, and volume integration in one left-to-right spatial narrative. | Put the physical domain (rays/scene/manifold) on the left as the Hero object and flow directly into the mathematical operation. |
| **MAE** (He et al., 2022) | CVPR | Visual contrast of 75% masked real image patches entering a large encoder vs. a tiny decoder communicates asymmetric efficiency in 2 seconds with ~8 words total. | Express architectural asymmetry via literal physical size/area contrast and real visual inputs instead of labeled rectangles. |
| **FlashAttention** (Dao et al., 2022) | NeurIPS | Contrasts physical GPU SRAM vs. HBM capacity/bandwidth geometry beside tiled attention blocks and clean wall-clock bars—zero hype text. | Pair a concrete hardware/physical bottleneck diagram with the single decisive systems measurement. |
| **Distill.pub** (Olah et al., 2017–2020) | Distill | Generous margins, calm muted neutral backgrounds, sharp figure-ground separation, and direct inline labels instead of disconnected legends. | Use whitespace as structure; keep labels touching the curve or feature they name. |

## Pre-Draw Eye-Flow Contract

Declare one gaze path in `figure_manifest.json` before composing multi-panel or mechanism figures:

| `eye_flow` | Required center geometry |
|---|---|
| `ltr` | Panel centers move strictly left-to-right in label order. |
| `ttb` | Columns run left-to-right; panels within each column run strictly top-to-bottom. |
| `z_pattern` | Rows run top-to-bottom; panels within each row move strictly left-to-right. |
| `hero_left_stack_right` | Primary hero is left of every supporting panel; supporting panels form one right column stacked top-to-bottom. |

Labels, `reading_path`, caption references, and primary arrows must follow the same `entry -> mechanism -> payoff` sequence. Keep feedback arrows muted and route them around—not backward through—the primary focal path.
