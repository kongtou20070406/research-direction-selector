# Deterministic Physical & Contract Figure Gate

`scripts/audit_figure_taste.py` returns `PASS` / `FAIL` JSON (`blocking_issues`, `warnings`, `metrics`) and exits `1` iff `blocking_issues` is non-empty (zero 0–100 pixel heuristics).

## Blocking Checks (Exit 1 -> `FAIL`)

| # | Prefix | Deterministic Trigger |
|---|---|---|
| 1 | `tiny_font_pt:` | `< 7.0 pt` in `.py` font keys (`font.size`, `*fontsize`, `*labelsize`, `*titlesize`, `rc("font", size=...)`), `.tex` (`\tiny`, `\fontsize{<7}`), or `.svg` |
| 2 | `clip:` / `edge_clip:` | Text bbox outside `.svg` `viewBox` or sibling `.pdf` page rect, or dark foreground touching the 1 px outer border of a white-canvas PNG |
| 3 | `overlap:` | Colliding text bboxes (`.svg` / sibling `.pdf`) or coincident coordinate placements (`.tex` `\node at (x,y)` / `.py` `text()` on same axes) |
| 4 | `ascii_math:` | Raw `<=`, `>=`, `!=`, `->`, `<-`, `=>`, `R^2`, `h_t`, `z_hat` outside `$...$` math mode |
| 5 | `aspect_mismatch:` / `dejavu_font:` / `low_contrast_gray_text:` | `imshow(..., aspect="auto")` on non-heatmap images; explicit `DejaVu Sans`; washed-out gray/`#64748B`/`#5C6573` ink |
| 6 | `topology_missing:` / `blank_canvas:` | Required `# @topology:` / `% @topology:` / `--topology-spec` stage absent from labels, or blank PNG (`std < 1.0`) |
| 7 | `type3_font:` / `multipage_pdf:` / `pdf_metadata_leak:` / `locale_font_leak:` | Sibling `.pdf` has `>1` page, Type 3 bitmap fonts, leaked generator/`Author`/host-path metadata, or OS CJK fallback font on English figures (`--allow-cjk` exempts Chinese figures) |

## Advisory Warnings (Exit 0) & Guaranteed Non-Errors

- **Warnings**: `tight_margin:` (`>0.25` ink in outer 1% white-canvas rim), `implicit_default_font:` (`savefig` without font config), `no_source:`, `low_resolution:` (`<600 px`).
- **Zero False Positives**: 1-col `990 px` (`3.3 in @ 300 dpi`) plots, monochrome figures, heatmaps/density fields/RGB panels, and non-font geometry keys (`xtick.major.size=2.4`, `lines.markersize=2.6`) always pass. Scope-aware AST checks isolate helper-function locals. Complete final visual sign-off (`v2 -> v3`) after `PASS`.
