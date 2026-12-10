"""Lossless 1:1 print-coordinate Hybrid Figure Compositor (HTML/SVG schematic + Matplotlib SVG panels).

Binds a single shared `figure_manifest.json` (`palette`, `symbols`, `headline_numbers`, `panels`, `hook`)
across both HTML/SVG mechanism diagrams and real Matplotlib data panels, enforces `svg.fonttype='none'`
so Chromium PDF export stays 100% pure-vector with zero Type-3 bitmap fonts and full DOM overlap probing,
and optionally renders final 1:1 PDF + 300 DPI PNG via `render_html_svg.py`.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = SCRIPTS_DIR.parent / "templates"

_SVG_ROOT_RE = re.compile(r"<svg\b([^>]*)>(.*)</svg>", re.S | re.I)
_VIEWBOX_RE = re.compile(r'viewBox="([^"]+)"', re.I)
_ID_DECL_RE = re.compile(r'\bid="([^"]+)"')
_TOKEN_PALETTE_RE = re.compile(r"\{\{PALETTE:([A-Za-z0-9_.-]+)\}\}")
_TOKEN_PANEL_RE = re.compile(r"\{\{PANEL:([A-Za-z0-9_.-]+)\}\}")
_DATA_MPL_DIV_RE = re.compile(
    r'(<div\b[^>]*\bdata-mpl="([A-Za-z0-9_.-]+)"[^>]*>)(.*?)(</div>)',
    re.S | re.I,
)


def figure_for_cell(
    cells_path: str | Path,
    cell_name: str,
    *,
    default_pt: tuple[float, float] = (160.0, 140.0),
) -> tuple[float, float]:
    """Return `(width_in, height_in)` for Matplotlib `figsize` from measured `cells.json`."""
    p = Path(cells_path)
    w_pt, h_pt = default_pt
    if p.is_file():
        try:
            cells = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(cells, dict) and cell_name in cells and len(cells[cell_name]) == 2:
                w_pt, h_pt = float(cells[cell_name][0]), float(cells[cell_name][1])
        except (OSError, ValueError, TypeError):
            pass
    return (max(0.5, w_pt / 72.0), max(0.5, h_pt / 72.0))


def _cells_converged(old: dict[str, list[float]], new: dict[str, list[float]], tol_pt: float = 1.0) -> bool:
    if not new:
        return True
    if set(old.keys()) != set(new.keys()):
        return False
    return all(
        abs(float(old[k][0]) - float(new[k][0])) <= tol_pt and abs(float(old[k][1]) - float(new[k][1])) <= tol_pt
        for k in new
    )


def inline_data_mpl_divs(html: str, svg_dir: Path) -> tuple[str, int]:
    """Inline `<svg>` from `svg_dir/<name>.svg` into matching `<div data-mpl="name">` slots."""
    count = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal count
        open_tag, name, inner, close_tag = match.groups()
        cand = svg_dir / f"{name}.svg"
        if not cand.is_file():
            return match.group(0)
        raw = cand.read_text(encoding="utf-8-sig")
        m = _SVG_ROOT_RE.search(raw)
        if not m:
            return match.group(0)
        attrs, body = m.group(1), m.group(2)
        vb_m = _VIEWBOX_RE.search(attrs)
        vb_attr = f' viewBox="{vb_m.group(1)}"' if vb_m else ""
        clean_prefix = re.sub(r"[^A-Za-z0-9_]", "_", f"mpl_{name}")
        for old_id in sorted(set(_ID_DECL_RE.findall(body)), key=len, reverse=True):
            new_id = f"{clean_prefix}_{old_id}"
            body = body.replace(f'id="{old_id}"', f'id="{new_id}"')
            body = body.replace(f"url(#{old_id})", f"url(#{new_id})")
            body = body.replace(f'href="#{old_id}"', f'href="#{new_id}"')
            body = body.replace(f'xlink:href="#{old_id}"', f'xlink:href="#{new_id}"')
        count += 1
        return f'{open_tag}<svg style="display:block;width:100%;height:100%"{vb_attr} preserveAspectRatio="xMidYMid meet">{body}</svg>{close_tag}'

    return _DATA_MPL_DIV_RE.sub(_sub, html), count


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Load and lightly validate a shared figure_manifest.json contract."""
    p = Path(path).resolve()
    data = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"figure manifest must be a JSON object: {p}")
    data.setdefault("palette", {})
    data.setdefault("symbols", [])
    data.setdefault("headline_numbers", [])
    data.setdefault("panels", [])
    return data


def apply_manifest_mpl_style(manifest: dict[str, Any] | None = None, *, base_fontsize: float = 7.2) -> dict[str, str]:
    """Apply Nature/ICML Matplotlib rcParams with `svg.fonttype='none'` for pure-vector SVG embedding.

    Returns the manifest's `palette` dict (or empty dict if omitted) so Matplotlib plots share exact hex codes
    with sibling HTML/SVG schematics.
    """
    if str(TEMPLATES_DIR) not in sys.path:
        sys.path.insert(0, str(TEMPLATES_DIR))
    import mpl_nature_style as mns

    mns.apply_nature_rcparams(base_fontsize=base_fontsize, for_svg_composite=True)
    pal = (manifest or {}).get("palette")
    return dict(pal) if isinstance(pal, dict) else {}


def embed_svg_panel(
    svg_path: str | Path,
    *,
    x_pt: float,
    y_pt: float,
    width_pt: float,
    height_pt: float,
    prefix: str,
) -> str:
    """Wrap a Matplotlib or standalone SVG inside a positioned `<svg>` with collision-free namespaced IDs."""
    raw = Path(svg_path).read_text(encoding="utf-8-sig")
    m = _SVG_ROOT_RE.search(raw)
    if not m:
        raise ValueError(f"Not a valid SVG document: {svg_path}")
    attrs, inner = m.group(1), m.group(2)
    vb_m = _VIEWBOX_RE.search(attrs)
    viewbox = vb_m.group(1) if vb_m else f"0 0 {width_pt:.2f} {height_pt:.2f}"

    clean_prefix = re.sub(r"[^A-Za-z0-9_]", "_", prefix.strip() or "panel")
    ids = sorted(set(_ID_DECL_RE.findall(inner)), key=len, reverse=True)
    for old_id in ids:
        new_id = f"{clean_prefix}_{old_id}"
        inner = inner.replace(f'id="{old_id}"', f'id="{new_id}"')
        inner = inner.replace(f"url(#{old_id})", f"url(#{new_id})")
        inner = inner.replace(f'href="#{old_id}"', f'href="#{new_id}"')
        inner = inner.replace(f'xlink:href="#{old_id}"', f'xlink:href="#{new_id}"')

    return (
        f'<svg x="{x_pt:.2f}" y="{y_pt:.2f}" width="{width_pt:.2f}" height="{height_pt:.2f}" '
        f'viewBox="{viewbox}" preserveAspectRatio="xMidYMid meet">{inner}</svg>'
    )


def compose_hybrid_html(
    template_html: str,
    panels: dict[str, dict[str, Any]],
    manifest: dict[str, Any] | None = None,
) -> str:
    """Substitute `{{PALETTE:key}}` and `{{PANEL:name}}` placeholders into a 1:1 pt HTML/SVG template."""
    pal = (manifest or {}).get("palette") or {}

    def _sub_pal(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in pal:
            raise KeyError(f"Palette key {key!r} not found in manifest palette: {sorted(pal)}")
        return str(pal[key])

    out = _TOKEN_PALETTE_RE.sub(_sub_pal, template_html)

    def _sub_panel(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in panels:
            raise KeyError(f"Panel placeholder {name!r} has no matching --panel spec")
        spec = panels[name]
        return embed_svg_panel(
            spec["path"],
            x_pt=float(spec["x"]),
            y_pt=float(spec["y"]),
            width_pt=float(spec["w"]),
            height_pt=float(spec["h"]),
            prefix=f"p_{name}",
        )

    return _TOKEN_PANEL_RE.sub(_sub_panel, out)


def parse_panel_arg(raw: str) -> tuple[str, dict[str, Any]]:
    """Parse `name=path.svg:x,y,w,h` (all coordinates in 1:1 print pt)."""
    if "=" not in raw:
        raise ValueError(f"Invalid --panel spec {raw!r}; expected name=path.svg:x,y,w,h")
    name, rest = raw.split("=", 1)
    if ":" not in rest:
        raise ValueError(f"Missing :x,y,w,h coordinates in --panel {raw!r}")
    # rsplit on ':' once to preserve Windows drive letters like C:\path\file.svg:174,8,158,152
    path_s, coords_s = rest.rsplit(":", 1)
    parts = [p.strip() for p in coords_s.split(",")]
    if len(parts) != 4:
        raise ValueError(f"Expected 4 coordinates x,y,w,h in --panel {raw!r}")
    x, y, w, h = (float(v) for v in parts)
    return name.strip(), {"path": Path(path_s), "x": x, "y": y, "w": w, "h": h}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="compose_hybrid_figure.py",
        description="Compose a 1:1 pure-vector Hero figure combining an HTML/SVG schematic template and Matplotlib SVG panels via a shared figure_manifest.json.",
    )
    ap.add_argument("--template", type=Path, required=True, help="Base HTML/SVG template with {{PALETTE:...}} / {{PANEL:...}} tokens.")
    ap.add_argument("--out", type=Path, required=True, help="Output PDF path (or HTML path when --no-render is set).")
    ap.add_argument("--manifest", type=Path, default=None, help="Optional shared figure_manifest.json providing palette & metadata.")
    ap.add_argument("--panel", action="append", default=[], help="Embedded SVG panel spec: name=path.svg:x,y,w,h (in pt; repeatable).")
    ap.add_argument("--charts", type=Path, default=None, help="Optional Matplotlib script run in 2-pass auto-cell convergence using measured cells.json.")
    ap.add_argument("--svg-dir", type=Path, default=None, help="Directory containing `<cell>.svg` outputs for `[data-mpl]` slots (defaults to template parent).")
    ap.add_argument("--cells-out", type=Path, default=None, help="Path for measured `cells.json` (defaults to `<svg-dir>/cells.json`).")
    ap.add_argument("--max-passes", type=int, default=3, help="Max auto-cell measurement passes when --charts is used (default 3).")
    ap.add_argument("--html-out", type=Path, default=None, help="Optional path to save the composed intermediate HTML.")
    ap.add_argument("--venue", default="icml", choices=("icml", "neurips", "iclr", "acl"), help="Venue print width for PDF rendering.")
    ap.add_argument("--span", default="full", choices=("col", "full"), help="Column span for PDF rendering.")
    ap.add_argument("--png", action="store_true", help="Also export a 300 DPI preview PNG next to the output PDF.")
    ap.add_argument("--no-render", action="store_true", help="Write composed HTML only without invoking headless Chromium.")
    args = ap.parse_args(argv)

    manifest = load_manifest(args.manifest) if args.manifest else None
    panels: dict[str, dict[str, Any]] = {}
    for raw in args.panel:
        k, spec = parse_panel_arg(raw)
        panels[k] = spec

    tpl_text = args.template.read_text(encoding="utf-8-sig")
    svg_dir = (args.svg_dir or args.template.parent).resolve()
    cells_path = (args.cells_out or (svg_dir / "cells.json")).resolve()

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import render_html_svg

    inlined_count = 0
    passes = max(1, int(args.max_passes)) if args.charts else 1
    composed = ""
    for _pass in range(passes):
        if args.charts:
            subprocess.run(
                [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(args.charts.resolve())],
                cwd=str(svg_dir),
                check=True,
            )
        composed = compose_hybrid_html(tpl_text, panels, manifest)
        composed, inlined_count = inline_data_mpl_divs(composed, svg_dir)
        if not args.charts or args.no_render:
            break
        measured = render_html_svg.measure_mpl_cells_html(composed.replace("{HEIGHT_CM}", "60.0"))
        old_cells = json.loads(cells_path.read_text(encoding="utf-8-sig")) if cells_path.is_file() else {}
        if measured:
            cells_path.write_text(json.dumps(measured, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if _cells_converged(old_cells, measured):
            break

    html_target = args.html_out or (args.out if args.no_render or args.out.suffix.lower() == ".html" else args.out.with_suffix(".composed.html"))
    html_target.parent.mkdir(parents=True, exist_ok=True)
    html_target.write_text(composed, encoding="utf-8")

    if args.no_render or args.out.suffix.lower() == ".html":
        print(f"[ok] composed hybrid HTML -> {html_target} ({len(panels)} explicit, {inlined_count} data-mpl panel(s))")
        return 0

    r_argv = [str(html_target), "--out", str(args.out), "--venue", args.venue, "--span", args.span]
    if args.png:
        r_argv.append("--png")
    return int(render_html_svg.main(r_argv) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
