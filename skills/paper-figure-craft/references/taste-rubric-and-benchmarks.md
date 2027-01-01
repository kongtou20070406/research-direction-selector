# Deterministic Physical & Contract Figure Gate

`rds fig audit` (`rds/doc/fig_audit.py`) returns `PASS` / `FAIL` JSON (`blocking_issues`, `warnings`, `metrics`) and exits `1` iff `blocking_issues` is non-empty (zero 0–100 pixel heuristics).

## Blocking Checks (Exit 1 -> `FAIL`)

| # | Prefix | Deterministic Trigger |
|---|---|---|
| 1 | `tiny_font_pt:` | `< 7.0 pt` in `.py` font keys / `.tex` (`\tiny`, `\fontsize{<7}`) / `.svg`, or `< 5.5 pt` printed size in `.html` inline `<svg>` after `viewBox`-to-print-width scaling (live `getScreenCTM()` in `render_html_svg.py`) |
| 2 | `clip:` / `edge_clip:` | Text bbox outside `.svg` `viewBox` or sibling `.pdf` page rect, or dark foreground touching the 1 px outer border of a white-canvas PNG |
| 3 | `overlap:` / `text_on_mark:` | Colliding text bboxes (`.svg` / `.html` / sibling `.pdf`), coincident `.tex`/`.py` placements, or strokes/shapes crossing un-haloed labels in `render_html_svg.py` |
| 4 | `ascii_math:` | Raw `<=`, `>=`, `!=`, `->`, `<-`, `=>`, `R^2`, `W_kv`, `L_CE`, `h_t`, `z_hat` outside math mode in `.py`/`.tex`/`.svg`/`.html` |
| 5 | `aspect_mismatch:` / `dejavu_font:` / `low_contrast_gray_text:` | `imshow(..., aspect="auto")` on non-heatmap images; explicit `DejaVu Sans`; washed-out gray `rcParams` axis/tick/spine ink (`text.color`, `axes.labelcolor`, `xtick.color`, `ytick.color`, `axes.edgecolor`) — per-call secondary/baseline label colors from `mpl_nature_style.py` are allowed |
| 6 | `svg_pattern_raster:` / `svg_paint_order_type3:` / `raster_css:` | `.html`/`.svg` using `<pattern>` (rasterizes in PDF), `paint-order: stroke` on `<text>` (Type 3 font), or HTML CSS `box-shadow`/`filter`/group `opacity<1` (native vector SVG `fill-opacity`/`stroke-opacity` and gradients are allowed) |
| 7 | `topology_missing:` / `blank_canvas:` | Required `# @topology:` / `% @topology:` / `<!-- @topology: -->` / `--topology-spec` stage absent from labels, or blank PNG (`std < 1.0`) |
| 8 | `type3_font:` / `multipage_pdf:` / `pdf_metadata_leak:` / `locale_font_leak:` | Sibling `.pdf` has `>1` page, Type 3 bitmap fonts, leaked generator/`Author`/host-path metadata, or OS CJK fallback font on English figures (`--allow-cjk` exempts Chinese figures) |
| 9 | `mplot3d_zorder_occlusion:` / `text_occluded_by_mark:` | 3D `plot_surface` without `computed_zorder=False` / `style_3d_manifold_axes(ax)`, or sibling PDF text spans buried behind opaque/translucent marks |

## Advisory Warnings, Contact Sheet & Human Locks (Exit 0)

- **Framing & Font Advisories**: Reports `tight_margin:`, `excess_margin:`, `implicit_default_font:`, `low_resolution:` (`< 600 px`), and `no_source:`. Never penalizes 3D shading or warm palettes.
- **Cross-Figure Contact Sheet (`--contact-sheet <out.png>` / `rds fig set`)**: Assembles main-body figure PNGs onto one labeled white sheet via `audit_figure_taste.build_contact_sheet` for human visual consistency review.
- **Human-in-Chat Workflow**: Lock a **5-line Conceptual Storyboard** in chat (takeaway, geometric hero, eye-flow, `<=6` labels, explicit omissions) for 30s approval before coding; if a figure receives **2 human rejections**, trip the **Visual Circuit Breaker** and reset composition or medium in chat instead of grinding minor style tweaks.
