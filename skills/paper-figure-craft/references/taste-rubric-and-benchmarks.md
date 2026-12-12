# Deterministic Physical & Contract Figure Gate

`scripts/audit_figure_taste.py` returns `PASS` / `FAIL` JSON (`blocking_issues`, `warnings`, `metrics`) and exits `1` iff `blocking_issues` is non-empty (zero 0–100 pixel heuristics).

## Blocking Checks (Exit 1 -> `FAIL`)

| # | Prefix | Deterministic Trigger |
|---|---|---|
| 1 | `tiny_font_pt:` | `< 7.0 pt` in `.py` font keys / `.tex` (`\tiny`, `\fontsize{<7}`) / `.svg`, or `< 5.5 pt` printed size in `.html` inline `<svg>` after `viewBox`-to-print-width scaling (live `getScreenCTM()` in `render_html_svg.py`) |
| 2 | `clip:` / `edge_clip:` | Text bbox outside `.svg` `viewBox` or sibling `.pdf` page rect, or dark foreground touching the 1 px outer border of a white-canvas PNG |
| 3 | `overlap:` / `text_on_mark:` | Colliding text bboxes (`.svg` / `.html` / sibling `.pdf`), coincident `.tex`/`.py` placements, or strokes/shapes crossing un-haloed labels in `render_html_svg.py` |
| 4 | `ascii_math:` | Raw `<=`, `>=`, `!=`, `->`, `<-`, `=>`, `R^2`, `W_kv`, `L_CE`, `h_t`, `z_hat` outside math mode in `.py`/`.tex`/`.svg`/`.html` |
| 5 | `aspect_mismatch:` / `dejavu_font:` / `low_contrast_gray_text:` | `imshow(..., aspect="auto")` on non-heatmap images; explicit `DejaVu Sans`; washed-out `#64748B` / `#5C6573` gray text |
| 6 | `svg_pattern_raster:` / `svg_paint_order_type3:` / `raster_css:` | `.html`/`.svg` using `<pattern>` (rasterizes in PDF), `paint-order: stroke` on `<text>` (Type 3 font), or HTML CSS `box-shadow`/`filter`/group `opacity<1` (native vector SVG `fill-opacity`/`stroke-opacity` and gradients are allowed) |
| 7 | `topology_missing:` / `blank_canvas:` | Required `# @topology:` / `% @topology:` / `<!-- @topology: -->` / `--topology-spec` stage absent from labels, or blank PNG (`std < 1.0`) |
| 8 | `type3_font:` / `multipage_pdf:` / `pdf_metadata_leak:` / `locale_font_leak:` | Sibling `.pdf` has `>1` page, Type 3 bitmap fonts, leaked generator/`Author`/host-path metadata, or OS CJK fallback font on English figures (`--allow-cjk` exempts Chinese figures) |

## Advisory Warnings & Diagnostic Views (Exit 0)

- **Colour & Framing Advisories (`figure_views.py`)**: On clean white-canvas figures, reports `white_share` (warn `< 0.72`), `hue_families` (warn `> 3`), `earthy_share` (warn `> 0.05`), plus `tight_margin:`, `excess_margin:`, `implicit_default_font:`, `low_resolution:` (`< 600 px`). Never hard-fails RGB/heatmap panels.
- **Visual Sign-Off Views (`--views <dir>`)**: Generates `squint.png` (`1.2 mm` Gaussian blur at actual PNG DPI to test visual hierarchy) and `panel_1.png..panel_k.png` (recursive XY-cut panel crops preserving titles/letters) for `v2 -> v3` inspection.
