"""Lossless 1:1 print-coordinate Hybrid Figure Compositor (HTML/SVG schematic + Matplotlib SVG panels).

Binds a single shared `figure_manifest.json` (`palette`, `symbols`, `headline_numbers`, `panels`, `hook`)
across both HTML/SVG mechanism diagrams and real Matplotlib data panels, enforces `svg.fonttype='none'`
so Chromium PDF export stays 100% pure-vector with zero Type-3 bitmap fonts and full DOM overlap probing.
"""

from __future__ import annotations

import argparse, json, re, subprocess, sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = SCRIPTS_DIR.parent / "templates"
_SVG_ROOT_RE = re.compile(r"<svg\b([^>]*)>(.*)</svg>", re.S | re.I)
_VIEWBOX_RE = re.compile(r'viewBox="([^"]+)"', re.I)
_ID_DECL_RE = re.compile(r'\bid="([^"]+)"')
_ID_DECL_ANY_RE = re.compile(r"""\bid=(?:"([^"]+)"|'([^']+)')""")
_TOKEN_PALETTE_RE = re.compile(r"\{\{PALETTE:([A-Za-z0-9_.-]+)\}\}")
_TOKEN_PANEL_RE = re.compile(r"\{\{PANEL:([A-Za-z0-9_.-]+)\}\}")
_DATA_MPL_OPEN_RE = re.compile(r"""<div\b[^>]*\bdata-mpl=(?:"([A-Za-z0-9_.-]+)"|'([A-Za-z0-9_.-]+)')[^>]*>""", re.I)
_DIV_TAG_RE = re.compile(r"<(/?)div(?:\s[^>]*|>)", re.I)


_SIMPLE_NS_PREFIX_RE = re.compile(r"^(?:p|mpl)_[A-Za-z0-9]+$")
_SIMPLE_NS_ID_RE = re.compile(r"^[A-Za-z0-9]+$")


def _namespace_svg_ids(body: str, prefix: str) -> str:
    raw = prefix.strip() or "panel"
    enc = re.sub(r"[^A-Za-z0-9]", lambda m: "_u" if m.group(0) == "_" else f"_x{ord(m.group(0)):x}z", raw)
    simple_p = bool(_SIMPLE_NS_PREFIX_RE.fullmatch(raw))
    ids = {a or b for a, b in _ID_DECL_ANY_RE.findall(body) if (a or b)}
    for old_id in sorted(ids, key=len, reverse=True):
        new_id = f"{raw}_{old_id}" if (simple_p and _SIMPLE_NS_ID_RE.fullmatch(old_id)) else f"{enc}__{old_id}"
        for old_tok, new_tok in (
            (f'id="{old_id}"', f'id="{new_id}"'), (f"id='{old_id}'", f"id='{new_id}'"),
            (f"url(#{old_id})", f"url(#{new_id})"), (f"url('#{old_id}')", f"url('#{new_id}')"), (f'url("#{old_id}")', f'url("#{new_id}")'),
            (f'href="#{old_id}"', f'href="#{new_id}"'), (f"href='#{old_id}'", f"href='#{new_id}'"),
            (f'xlink:href="#{old_id}"', f'xlink:href="#{new_id}"'), (f"xlink:href='#{old_id}'", f"xlink:href='#{new_id}'"),
        ):
            body = body.replace(old_tok, new_tok)
    return body


def figure_for_cell(cells_path: str | Path, cell_name: str, *, default_pt: tuple[float, float] = (160.0, 140.0)) -> tuple[float, float]:
    """Return `(width_in, height_in)` for Matplotlib `figsize` from measured `cells.json`."""
    w_pt, h_pt = default_pt
    if (p := Path(cells_path)).is_file():
        try:
            cells = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(cells, dict) and cell_name in cells and len(cells[cell_name]) == 2:
                w_pt, h_pt = float(cells[cell_name][0]), float(cells[cell_name][1])
        except (OSError, ValueError, TypeError): pass
    return (max(0.5, w_pt / 72.0), max(0.5, h_pt / 72.0))


def _cells_converged(old: dict[str, list[float]], new: dict[str, list[float]], tol_pt: float = 1.0) -> bool:
    if not new: return True
    return set(old.keys()) == set(new.keys()) and all(
        abs(float(old[k][0]) - float(new[k][0])) <= tol_pt and abs(float(old[k][1]) - float(new[k][1])) <= tol_pt for k in new
    )


def _find_matching_div_close(html: str, start_after_open: int) -> tuple[int, int] | None:
    depth = 1
    for tm in _DIV_TAG_RE.finditer(html, start_after_open):
        tok = tm.group(0)
        if tm.group(1) == "/":
            depth -= 1
            if depth == 0:
                return tm.start(), tm.end()
        elif not tok.rstrip().endswith("/>"):
            depth += 1
    return None


def inline_data_mpl_divs(html: str, svg_dir: Path) -> tuple[str, int]:
    """Inline `<svg>` from `svg_dir/<name>.svg` into matching `<div data-mpl="name">` slots (balanced nested `<div>`)."""
    out: list[str] = []
    pos, count = 0, 0
    while m := _DATA_MPL_OPEN_RE.search(html, pos):
        span_close = _find_matching_div_close(html, m.end())
        if span_close is None:
            out.append(html[pos : m.end()]); pos = m.end(); continue
        c_start, c_end = span_close
        name = m.group(1) or m.group(2) or ""
        cand = svg_dir / (name if name.lower().endswith(".svg") else f"{name}.svg")
        if not cand.is_file() or not (sm := _SVG_ROOT_RE.search(cand.read_text(encoding="utf-8-sig"))):
            out.append(html[pos:c_end]); pos = c_end; continue
        attrs, body = sm.group(1), _namespace_svg_ids(sm.group(2), f"mpl_{name}")
        vb_attr = f' viewBox="{vb.group(1)}"' if (vb := _VIEWBOX_RE.search(attrs)) else ""
        count += 1
        out.append(html[pos : m.start()])
        out.append(f'{m.group(0)}<svg style="display:block;width:100%;height:100%"{vb_attr} preserveAspectRatio="xMidYMid meet">{body}</svg>{html[c_start:c_end]}')
        pos = c_end
    out.append(html[pos:])
    return "".join(out), count


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Load and lightly validate a shared figure_manifest.json contract."""
    p = Path(path).resolve()
    data = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"figure manifest must be a JSON object: {p}")
    for key, default in (("palette", {}), ("symbols", []), ("headline_numbers", []), ("panels", [])):
        data.setdefault(key, default)
    return data


def embed_svg_panel(svg_path: str | Path, *, x_pt: float, y_pt: float, width_pt: float, height_pt: float, prefix: str) -> str:
    """Wrap a Matplotlib or standalone SVG inside a positioned `<svg>` with collision-free namespaced IDs."""
    if not (m := _SVG_ROOT_RE.search(Path(svg_path).read_text(encoding="utf-8-sig"))):
        raise ValueError(f"Not a valid SVG document: {svg_path}")
    attrs, inner = m.group(1), _namespace_svg_ids(m.group(2), prefix)
    viewbox = vb.group(1) if (vb := _VIEWBOX_RE.search(attrs)) else f"0 0 {width_pt:.2f} {height_pt:.2f}"
    return f'<svg x="{x_pt:.2f}" y="{y_pt:.2f}" width="{width_pt:.2f}" height="{height_pt:.2f}" viewBox="{viewbox}" preserveAspectRatio="xMidYMid meet">{inner}</svg>'


def compose_hybrid_html(template_html: str, panels: dict[str, dict[str, Any]], manifest: dict[str, Any] | None = None) -> str:
    """Substitute `{{PALETTE:key}}` and `{{PANEL:name}}` placeholders into a 1:1 pt HTML/SVG template."""
    pal = (manifest or {}).get("palette") or {}
    def _sub_pal(m: re.Match[str]) -> str:
        if (k := m.group(1)) not in pal: raise KeyError(f"Palette key {k!r} not found in manifest palette: {sorted(pal)}")
        return str(pal[k])
    def _sub_panel(m: re.Match[str]) -> str:
        if (name := m.group(1)) not in panels: raise KeyError(f"Panel placeholder {name!r} has no matching --panel spec")
        s = panels[name]
        return embed_svg_panel(s["path"], x_pt=float(s["x"]), y_pt=float(s["y"]), width_pt=float(s["w"]), height_pt=float(s["h"]), prefix=f"p_{name}")
    return _TOKEN_PANEL_RE.sub(_sub_panel, _TOKEN_PALETTE_RE.sub(_sub_pal, template_html))


def parse_panel_arg(raw: str) -> tuple[str, dict[str, Any]]:
    """Parse `name=path.svg:x,y,w,h` (all coordinates in 1:1 print pt)."""
    if "=" not in raw: raise ValueError(f"Invalid --panel spec {raw!r}; expected name=path.svg:x,y,w,h")
    name, rest = raw.split("=", 1)
    if ":" not in rest: raise ValueError(f"Missing :x,y,w,h coordinates in --panel {raw!r}")
    path_s, coords_s = rest.rsplit(":", 1)
    if len(parts := [p.strip() for p in coords_s.split(",")]) != 4:
        raise ValueError(f"Expected 4 coordinates x,y,w,h in --panel {raw!r}")
    x, y, w, h = (float(v) for v in parts)
    return name.strip(), {"path": Path(path_s), "x": x, "y": y, "w": w, "h": h}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="compose_hybrid_figure.py", description="Compose a 1:1 pure-vector Hero figure combining HTML/SVG and Matplotlib SVG panels.")
    ap.add_argument("--template", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, default=None)
    ap.add_argument("--panel", action="append", default=[])
    ap.add_argument("--charts", type=Path, default=None)
    ap.add_argument("--svg-dir", type=Path, default=None)
    ap.add_argument("--cells-out", type=Path, default=None)
    ap.add_argument("--max-passes", type=int, default=3)
    ap.add_argument("--html-out", type=Path, default=None)
    ap.add_argument("--venue", default="icml", choices=("icml", "neurips", "iclr", "acl"))
    ap.add_argument("--span", default="full", choices=("col", "full"))
    ap.add_argument("--png", action="store_true")
    ap.add_argument("--no-render", action="store_true")
    args = ap.parse_args(argv)

    manifest, panels = (load_manifest(args.manifest) if args.manifest else None), dict(parse_panel_arg(r) for r in args.panel)
    tpl_text, svg_dir = args.template.read_text(encoding="utf-8-sig"), (args.svg_dir or args.template.parent).resolve()
    cells_path = (args.cells_out or (svg_dir / "cells.json")).resolve()
    if str(SCRIPTS_DIR) not in sys.path: sys.path.insert(0, str(SCRIPTS_DIR))
    import render_html_svg

    inlined_count, composed = 0, ""
    for _ in range(max(1, int(args.max_passes)) if args.charts else 1):
        if args.charts:
            subprocess.run([sys.executable, "-E", "-s", "-X", "utf8", "-B", str(args.charts.resolve())], cwd=str(svg_dir), check=True)
        composed, inlined_count = inline_data_mpl_divs(compose_hybrid_html(tpl_text, panels, manifest), svg_dir)
        if not args.charts or args.no_render: break
        measured = render_html_svg.measure_mpl_cells_html(composed.replace("{HEIGHT_CM}", "60.0"))
        old_cells = json.loads(cells_path.read_text(encoding="utf-8-sig")) if cells_path.is_file() else {}
        if measured: cells_path.write_text(json.dumps(measured, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if _cells_converged(old_cells, measured): break

    html_target = args.html_out or (args.out if args.no_render or args.out.suffix.lower() == ".html" else args.out.with_suffix(".composed.html"))
    html_target.parent.mkdir(parents=True, exist_ok=True); html_target.write_text(composed, encoding="utf-8")
    if args.no_render or args.out.suffix.lower() == ".html":
        print(f"[ok] composed hybrid HTML -> {html_target} ({len(panels)} explicit, {inlined_count} data-mpl panel(s))")
        return 0
    return int(render_html_svg.main([str(html_target), "--out", str(args.out), "--venue", args.venue, "--span", args.span, *(["--png"] if args.png else [])]) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
