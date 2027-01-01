"""Vector figure rendering, hybrid HTML/SVG+Matplotlib composition, TikZ & Nature styles (`rds.doc.fig_render`).

Unifies `render_html_svg.py`, `compose_hybrid_figure.py`, `render_tikz.py`, and `mpl_nature_style.py`.
Static CSS, DOM/SVG probe JS, color cards, and venue width presets load from `rds/doc/data/figure_styles.json`.
"""

from __future__ import annotations

import html as _html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING, Any, Callable

from rds.doc import tex_parse

if TYPE_CHECKING:
    from matplotlib.colors import LinearSegmentedColormap

W1_IN = 3.35
W2_IN = 6.85
DEFAULT_MIN_PT = 5.5
PDF_META_CLEAN: dict[str, Any] = {
    "CreationDate": None, "ModDate": None, "Producer": "", "Creator": "",
    "Title": "", "Author": "", "Subject": "", "Keywords": "",
}
_INFO_KEYS = rb"(?:CreationDate|ModDate|Producer|Creator|Title|Author|Subject|Keywords)"
_INFO_KEY_RE = re.compile(rb"/" + _INFO_KEYS + rb"\s*")
_PAGE_RE = re.compile(rb"/Type\s*/Page(?!s)\b")
_IMAGE_RE = re.compile(rb"/Subtype\s*/Image\b|/DCTDecode\b")
_TYPE3_RE = re.compile(rb"/Subtype\s*/Type3\b")
_META_LEAK_RE = re.compile(rb"(?:HeadlessChrome|Skia/PDF|/Creator\s*\(\s*(?:Google Chrome|Chromium|Mozilla))")
_AUTHOR_RE = re.compile(rb"/Author\s*\(([^)]{1,200})\)")
_PATH_LEAK_RE = re.compile(rb"(?:/(?:Users|home|private/tmp|var/folders)/[^\s()<>\[\]/\\]{1,80}|[A-Za-z]:\\+Users\\+[^\s()<>\[\]/\\]{1,80})")
_CJK_FONT_RE = re.compile(rb"(?:STSong|Songti|PingFang|Heiti|Kaiti|SimSun|SimHei|MicrosoftYaHei|NotoSansCJK|SourceHan)")

_SVG_ROOT_RE = re.compile(r"<svg\b([^>]*)>(.*)</svg>", re.S | re.I)
_VIEWBOX_RE = re.compile(r'viewBox="([^"]+)"', re.I)
_ID_DECL_ANY_RE = re.compile(r"""\bid=(?:"([^"]+)"|'([^']+)')""")
_TOKEN_PALETTE_RE = re.compile(r"\{\{PALETTE:([A-Za-z0-9_.-]+)\}\}")
_TOKEN_PANEL_RE = re.compile(r"\{\{PANEL:([A-Za-z0-9_.-]+)\}\}")
_DATA_MPL_OPEN_RE = re.compile(r"""<div\b[^>]*\bdata-mpl=(?:"([A-Za-z0-9_.-]+)"|'([A-Za-z0-9_.-]+)')[^>]*>""", re.I)
_DIV_TAG_RE = re.compile(r"<(/?)div(?:\s[^>]*|>)", re.I)
_SIMPLE_NS_PREFIX_RE = re.compile(r"^(?:p|mpl)_[A-Za-z0-9]+$")
_SIMPLE_NS_ID_RE = re.compile(r"^[A-Za-z0-9]+$")

_FIG_DATA_CACHE: dict[str, Any] | None = None


def _fig_data() -> dict[str, Any]:
    global _FIG_DATA_CACHE
    if _FIG_DATA_CACHE is None:
        _FIG_DATA_CACHE = tex_parse.load_doc_data("figure_styles")
    return _FIG_DATA_CACHE


def _get_venue_widths() -> dict[str, dict[str, float]]:
    raw = _fig_data().get("width_presets_cm") or {}
    return raw if isinstance(raw, dict) and raw else {
        "icml": {"col": 8.25, "full": 17.15},
        "neurips": {"col": 6.80, "full": 13.97},
        "iclr": {"col": 6.80, "full": 13.97},
        "acl": {"col": 7.70, "full": 16.00},
    }


VENUE_WIDTHS_CM: dict[str, dict[str, float]] = {
    "icml": {"col": 8.25, "full": 17.15},
    "neurips": {"col": 6.80, "full": 13.97},
    "iclr": {"col": 6.80, "full": 13.97},
    "acl": {"col": 7.70, "full": 16.00},
}


def get_color_cards() -> dict[str, dict[str, Any]]:
    raw = _fig_data().get("color_cards") or {}
    return raw if isinstance(raw, dict) else {}


def _export_palettes() -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    try:
        data = _fig_data()
        cards = dict(data.get("color_cards") or {})
        pal = dict(data.get("palette") or {})
        return cards, pal
    except Exception:
        return {}, {}


COLOR_CARDS: dict[str, dict[str, Any]] = {}
PALETTE: dict[str, str] = {}


def _ensure_palettes() -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    global COLOR_CARDS, PALETTE
    if not COLOR_CARDS:
        cards, pal = _export_palettes()
        COLOR_CARDS.update(cards)
        if pal:
            PALETTE.update(pal)
        elif cards:
            st = cards.get("science_steel") or {}
            ng = cards.get("nature_npg") or {}
            nm = cards.get("neurips_mechanism") or {}
            PALETTE.update({
                "ours_teal": st.get("ours_alt", "#3D8577"), "ours_teal_light": st.get("ours_alt_fill", "#E2F0EC"),
                "ours_blue": st.get("ours", "#2E6B9E"), "ours_blue_light": st.get("ours_fill", "#E3EEF7"),
                "npg_indigo": ng.get("ours", "#3C5488"), "npg_coral": ng.get("focal", "#E64B35"),
                "focal_coral": st.get("focal", "#C85A3B"), "focal_coral_light": st.get("focal_fill", "#F9E8E2"),
                "baseline_slate": st.get("baseline", "#7A828A"), "muted_gray": st.get("muted", "#A0A8B0"),
                "ink": "#000000", "warm_sand_light": nm.get("buffer_fill", "#F5EFE6"),
                "warm_sand_edge": nm.get("buffer_edge", "#8C7A65"),
            })
    return COLOR_CARDS, PALETTE


_ensure_palettes()


def get_color_card(name: str = "science_steel") -> dict[str, Any]:
    """Return a copy of a named curated color card (raises KeyError if unknown)."""
    cards, _ = _ensure_palettes()
    if name not in cards:
        raise KeyError(f"Unknown color card {name!r}; available: {', '.join(cards)}")
    return dict(cards[name])


def make_field_cmap(name: str = "iclr_glacier_field", *, diverging: bool = False) -> LinearSegmentedColormap:
    """Build a perceptually ordered Matplotlib colormap from `iclr_glacier_field` or `nature_crameri`."""
    from matplotlib.colors import LinearSegmentedColormap

    cards, _ = _ensure_palettes()
    card = get_color_card(name)
    key = "diverging_stops" if diverging and "diverging_stops" in card else "cmap_stops"
    stops = card.get(key) or cards["iclr_glacier_field"]["cmap_stops"]
    return LinearSegmentedColormap.from_list(f"{name}_{key}", list(stops))


def apply_nature_rcparams(base_fontsize: float = 7.6, *, for_svg_composite: bool = False) -> None:
    import matplotlib.pyplot as plt

    tick_fs = max(7.0, base_fontsize - 0.6)
    plt.rcParams.update({
        "font.family": "sans-serif", "font.sans-serif": ["Arial", "Helvetica"], "mathtext.fontset": "stix",
        "font.size": base_fontsize, "text.color": "#000000", "axes.titlesize": base_fontsize + 0.6,
        "axes.labelsize": base_fontsize, "axes.labelcolor": "#000000",
        "xtick.labelsize": tick_fs, "ytick.labelsize": tick_fs, "legend.fontsize": tick_fs,
        "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#000000", "axes.linewidth": 0.50,
        "xtick.color": "#000000", "ytick.color": "#000000", "xtick.major.width": 0.50, "ytick.major.width": 0.50,
        "xtick.major.size": 2.4, "ytick.major.size": 2.4, "axes.grid": False,
        "lines.linewidth": 0.95, "lines.markersize": 2.6, "svg.fonttype": ("none" if for_svg_composite else "path"),
        "pdf.fonttype": 42, "ps.fonttype": 42,
        "figure.facecolor": "#FFFFFF", "axes.facecolor": "#FFFFFF",
    })


def assert_no_text_overlaps(fig, name: str = "figure", *, pad_px: float = -1.5, min_pt: float = 7.0) -> None:
    """Assert zero pairwise Text bbox collisions, zero canvas spills, and fontsize >= min_pt."""
    from matplotlib.text import Text

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bbox = fig.bbox
    skip_ids: set[int] = set()
    for ax in fig.axes:
        if not ax.get_visible():
            skip_ids.update(id(t) for t in ax.findobj(Text))
            continue
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        xtol, ytol = max(1e-9, abs(xhi - xlo) * 1e-6), max(1e-9, abs(yhi - ylo) * 1e-6)
        for tick in (*ax.xaxis.get_major_ticks(), *ax.xaxis.get_minor_ticks()):
            loc = tick.get_loc()
            if (not tick.get_visible()) or loc < xlo - xtol or loc > xhi + xtol:
                skip_ids.add(id(tick.label1))
                skip_ids.add(id(tick.label2))
        for tick in (*ax.yaxis.get_major_ticks(), *ax.yaxis.get_minor_ticks()):
            loc = tick.get_loc()
            if (not tick.get_visible()) or loc < ylo - ytol or loc > yhi + ytol:
                skip_ids.add(id(tick.label1))
                skip_ids.add(id(tick.label2))

    boxes: list[tuple[str, Any]] = []
    for txt_obj in fig.findobj(Text):
        if id(txt_obj) in skip_ids or not txt_obj.get_visible():
            continue
        label = txt_obj.get_text().strip()
        if not label:
            continue
        fs = float(txt_obj.get_fontsize())
        if fs < min_pt - 1e-6:
            raise AssertionError(f"[{name}] Text {label!r} fontsize={fs:.1f}pt < {min_pt:g}pt print legibility floor")
        if hasattr(txt_obj, "get_position_3d") and txt_obj.axes is not None and hasattr(txt_obj.axes, "get_proj"):
            from matplotlib.transforms import Bbox
            from mpl_toolkits.mplot3d import proj3d
            x3, y3, z3 = txt_obj.get_position_3d()
            x2d, y2d, _ = proj3d.proj_transform(x3, y3, z3, txt_obj.axes.get_proj())
            disp_x, disp_y = txt_obj.axes.transData.transform((x2d, y2d))
            raw_bb = txt_obj.get_window_extent(renderer=renderer)
            bb = Bbox.from_bounds(disp_x, disp_y, raw_bb.width, raw_bb.height)
        else:
            bb = txt_obj.get_window_extent(renderer=renderer)
        if bb.width < 1.0 or bb.height < 1.0:
            continue
        if bb.x0 < fig_bbox.x0 - 3.0 or bb.y0 < fig_bbox.y0 - 3.0 or bb.x1 > fig_bbox.x1 + 3.0 or bb.y1 > fig_bbox.y1 + 3.0:
            raise AssertionError(f"[{name}] Text {label!r} spills outside figure canvas: bbox={bb.bounds}, canvas={fig_bbox.bounds}")
        boxes.append((label, bb))

    for i, (t1, b1) in enumerate(boxes):
        for t2, b2 in boxes[i + 1 :]:
            ix = min(b1.x1, b2.x1) - max(b1.x0, b2.x0)
            iy = min(b1.y1, b2.y1) - max(b1.y0, b2.y0)
            if ix > -pad_px and iy > -pad_px:
                raise AssertionError(f"[{name}] Text overlap ({ix:.1f}x{iy:.1f}px) between {t1!r} and {t2!r}")


def save_clean_pdf(
    fig, out_pdf: str | Path, *, check_overlaps: bool = True, pad_px: float = -1.5,
    min_pt: float = 7.0, png_dpi: int | None = None, close: bool = True, **savefig_kwargs: Any,
) -> Path:
    """Verify text geometry and write an anonymised TrueType vector PDF (plus optional sibling PNG)."""
    import matplotlib.pyplot as plt

    out = Path(out_pdf).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if check_overlaps:
        assert_no_text_overlaps(fig, out.stem, pad_px=pad_px, min_pt=min_pt)
    pdf_kw = dict(savefig_kwargs)
    pdf_kw.setdefault("metadata", dict(PDF_META_CLEAN))
    fig.savefig(out, format="pdf", **pdf_kw)
    if png_dpi is not None:
        fig.savefig(out.with_suffix(".png"), dpi=png_dpi, **{k: v for k, v in savefig_kwargs.items() if k != "metadata"})
    if close:
        plt.close(fig)
    return out


def plot_ci_ribbon(ax, x, mean, ci_lo, ci_hi, color: str, label: str, marker: str = "o", ls: str = "-", lw: float = 0.95):
    ax.fill_between(x, ci_lo, ci_hi, color=color, alpha=0.08, linewidth=0.25, edgecolor=color)
    return ax.plot(x, mean, linestyle=ls, marker=marker, color=color, linewidth=lw, markersize=2.6, markeredgewidth=0.0, label=label)[0]


def add_direct_label(ax, x: float, y: float, text: str, color: str, ha: str = "left", va: str = "center", fontsize: float = 7.0, bold: bool = False):
    ax.text(x, y, text, color=color, ha=ha, va=va, fontsize=fontsize, fontweight=("bold" if bold else "normal"))


def add_panel_letter(ax, letter: str, x: float = -0.14, y: float = 1.07, fontsize: float = 9.5) -> None:
    ax.text(x, y, letter, transform=ax.transAxes, fontsize=fontsize, fontweight="bold", color="#000000", va="top", ha="left")


def shade_surface_3d(Z, cmap_name: str = "iclr_glacier_field", *, azdeg: float = 315.0, altdeg: float = 45.0, vert_exag: float = 0.6, blend_mode: str = "soft"):
    from matplotlib.colors import LightSource

    return LightSource(azdeg=azdeg, altdeg=altdeg).shade(Z, cmap=make_field_cmap(cmap_name), vert_exag=vert_exag, blend_mode=blend_mode)


def style_3d_manifold_axes(ax, *, elev: float = 24.0, azim: float = -55.0, labelpad: float = 6.0) -> None:
    if hasattr(ax, "computed_zorder"):
        ax.computed_zorder = False
    ax.view_init(elev=elev, azim=azim)
    ax.grid(False)
    for axis in (ax.xaxis, ax.yaxis, ax.zaxis):
        axis.pane.fill = False
        axis.pane.set_edgecolor((1.0, 1.0, 1.0, 0.0))
        axis.line.set_color("#333333")
        axis.line.set_linewidth(0.40)
        axis.labelpad = labelpad
    ax.tick_params(pad=1.5, labelsize=7.0, colors="#000000")


def add_3d_direct_label(
    ax, x: float, y: float, z: float, text: str, color: str, *, offset: tuple[float, float] = (10.0, 8.0),
    fontsize: float = 7.0, bold: bool = True, ha: str = "left", va: str = "bottom", leader: bool = True, zorder: float = 25.0,
):
    from mpl_toolkits.mplot3d import proj3d

    x2d, y2d, _ = proj3d.proj_transform(x, y, z, ax.get_proj())
    arrow = dict(arrowstyle="-", color=color, lw=0.65, shrinkA=1.5, shrinkB=2.5) if leader else None
    return ax.annotate(
        text, xy=(x2d, y2d), xytext=offset, textcoords="offset points", color=color, fontsize=fontsize,
        fontweight=("bold" if bold else "normal"), ha=ha, va=va, zorder=zorder, arrowprops=arrow,
        bbox=dict(facecolor="#FFFFFF", alpha=0.88, edgecolor="none", pad=1.0),
    )


def resolve_width_cm(*, width_cm: float | None = None, venue: str = "", span: str = "col") -> float:
    if width_cm is not None:
        return float(width_cm)
    widths = _get_venue_widths()
    v = (venue or "").strip().lower()
    return widths[v].get(span, widths[v]["col"]) if v in widths else 8.5


def _playwright_chromium_candidates() -> list[Path]:
    if sys.platform == "win32":
        roots = [Path(la) / "ms-playwright"] if (la := os.environ.get("LOCALAPPDATA")) else []
        globs = ("chromium-*/chrome-win64/chrome.exe", "chromium-*/chrome-win/chrome.exe")
    elif sys.platform == "darwin":
        roots = [Path.home() / "Library" / "Caches" / "ms-playwright"]
        globs = ("chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
                 "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium")
    else:
        roots = [Path.home() / ".cache" / "ms-playwright"]
        globs = ("chromium-*/chrome-linux/chrome", "chromium-*/chrome-linux64/chrome")
    return [p for r in roots if r.is_dir() for g in globs for p in sorted(r.glob(g), reverse=True)]


def find_browser() -> str:
    for env_key in ("RDS_BROWSER_BIN", "CHROME_BIN"):
        if (env_val := os.environ.get(env_key, "").strip()) and Path(env_val).is_file():
            return env_val
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        if hit := shutil.which(name):
            return hit
    candidates: list[Path] = []
    if sys.platform == "win32":
        roots = [Path(v) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if (v := os.environ.get(k))]
        candidates = [r / sub for r in roots for sub in ("Google/Chrome/Application/chrome.exe", "Chromium/Application/chrome.exe")]
        candidates.extend(_playwright_chromium_candidates())
        candidates.extend(r / "Microsoft/Edge/Application/msedge.exe" for r in roots)
    elif sys.platform == "darwin":
        app = Path("/Applications")
        candidates = [app / "Google Chrome.app/Contents/MacOS/Google Chrome", app / "Chromium.app/Contents/MacOS/Chromium",
                      *_playwright_chromium_candidates(), app / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    else:
        candidates = _playwright_chromium_candidates()
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    if edge := shutil.which("msedge"):
        return edge
    raise FileNotFoundError("Chrome/Chromium/Edge not found; set RDS_BROWSER_BIN or CHROME_BIN.")


def _find_local_katex() -> Path | None:
    for raw in (os.environ.get("KATEX_DIR", ""), "node_modules/katex/dist"):
        if raw and (p := Path(raw).expanduser()).is_dir() and (p / "katex.min.js").is_file():
            return p.resolve()
    return None


def _inject_katex(html: str) -> str:
    kdir = _find_local_katex()
    if kdir is None:
        raise FileNotFoundError("Local KaTeX not found; set KATEX_DIR or install katex under node_modules/katex/dist.")
    head_snip = (
        f'<link rel="stylesheet" href="{(kdir / "katex.min.css").as_uri()}">'
        f'<script src="{(kdir / "katex.min.js").as_uri()}"></script>'
        f'<script src="{(kdir / "contrib" / "auto-render.min.js").as_uri()}"></script>'
        "<script>window.addEventListener('DOMContentLoaded',function(){"
        "if(window.renderMathInElement)renderMathInElement(document.body,{delimiters:[{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}]});"
        "});</script>"
    )
    return html.replace("</head>", head_snip + "</head>") if "</head>" in html else (head_snip + html)


def _blank_pdf_info_bytes(raw: bytes) -> bytes:
    buf, n = bytearray(raw), len(raw)
    for m in _INFO_KEY_RE.finditer(raw):
        j = m.end()
        if j >= n:
            continue
        if raw[j : j + 1] == b"(":
            depth, j = 1, j + 1
            while j < n and depth > 0:
                b = raw[j]
                if b == 92 and j + 1 < n:
                    j += 2
                    continue
                depth += 1 if b == 40 else (-1 if b == 41 else 0)
                j += 1
            if depth == 0:
                buf[m.start() : j] = b" " * (j - m.start())
        elif raw[j : j + 1] == b"<" and raw[j + 1 : j + 2] != b"<":
            end_hex = raw.find(b">", j + 1)
            if end_hex != -1 and all(c in b"0123456789ABCDEFabcdef \t\r\n" for c in raw[j + 1 : end_hex]):
                buf[m.start() : end_hex + 1] = b" " * (end_hex + 1 - m.start())
    return bytes(buf)


def scrub_pdf_metadata(pdf_fp: Path) -> None:
    """Blank PDF document-info entries in place with equal-length spaces so xref offsets stay exact."""
    raw = pdf_fp.read_bytes()
    clean = _blank_pdf_info_bytes(raw)
    if len(clean) != len(raw):
        raise AssertionError("PDF metadata scrub changed byte length")
    for bad in (b"CreationDate", b"ModDate", b"HeadlessChrome", b"Skia/PDF"):
        if bad in clean:
            raise AssertionError(f"PDF metadata scrub left {bad!r} in {pdf_fp.name}")
    pdf_fp.write_bytes(clean)


def inspect_vector_pdf_bytes(
    data: bytes, name: str = "figure.pdf", *, allow_cjk: bool = False,
    allow_raster: bool = False, check_meta: bool = False, allow_zero_pages: bool = False,
) -> list[str]:
    """Single source of truth for figure PDF byte hygiene (multipage, Type 3, raster, metadata/path, CJK)."""
    issues: list[str] = []
    n_pages = len(_PAGE_RE.findall(data))
    if (n_pages > 1) if allow_zero_pages else (n_pages != 1):
        issues.append(f"multipage_pdf: {name} has {n_pages} page(s) (expected 1); check figure page height")
    if not allow_raster and _IMAGE_RE.search(data):
        issues.append(f"raster_in_vector: {name} embeds raster /Image streams; remove CSS box-shadow/filter/opacity<1 or SVG <pattern>")
    if _TYPE3_RE.search(data):
        issues.append(f"type3_font: {name} embeds Type 3 bitmap fonts (set pdf.fonttype=42; avoid SVG paint-order:stroke)")
    if check_meta:
        if m := _META_LEAK_RE.search(data):
            issues.append(f"pdf_metadata_leak: {name} leaks generator metadata ({m.group(0)[:36].decode('latin-1', errors='replace')!r}); scrub PDF Info")
        if (m := _AUTHOR_RE.search(data)) and (a := m.group(1).decode("latin-1", errors="replace").strip()) and not re.match(r"(?i)^anonymous\b", a):
            issues.append(f"pdf_metadata_leak: {name} leaks non-anonymous Author ({a!r}); clear PDF metadata")
        if m := _PATH_LEAK_RE.search(data):
            issues.append(f"pdf_metadata_leak: {name} leaks host path ({m.group(0)[:40].decode('latin-1', errors='replace')!r})")
    if not allow_cjk and (cjk := _CJK_FONT_RE.search(data)):
        issues.append(f"locale_font_leak: {name} embeds OS CJK fallback font {cjk.group(0).decode('latin-1', errors='replace')!r} (pass --allow-cjk for Chinese figures)")
    return issues


def parse_mpl_cells(dom: str) -> dict[str, list[float]]:
    m = re.search(r'data-mpl-cells="([^"]*)"', dom)
    if not m:
        return {}
    try:
        raw = json.loads(_html.unescape(m.group(1)))
    except ValueError:
        return {}
    return {str(k): [float(v[0]), float(v[1])] for k, v in raw.items() if isinstance(v, list) and len(v) == 2} if isinstance(raw, dict) else {}


def _probe_script(min_pt: float = DEFAULT_MIN_PT) -> str:
    js = str(_fig_data().get("probe_js") or "")
    return js.replace("__MIN_PX__", f"{min_pt * 96.0 / 72.0:.4f}")


def _run_browser(args: list[str], tdp: Path, browser: str | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [
        browser or find_browser(), "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--hide-scrollbars", "--disable-extensions", "--font-render-hinting=none", "--allow-file-access-from-files",
        "--virtual-time-budget=2000", f"--user-data-dir={tdp / 'profile'}", *args,
    ]
    outs = [Path(a.split("=", 1)[1]) for a in args if a.startswith("--print-to-pdf=")]
    last_proc: subprocess.CompletedProcess[str] | None = None
    for _ in range(3):
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        last_proc = proc
        dom_ok = "--dump-dom" not in args or "data-hpx=" in proc.stdout
        pdf_ok = not outs or all(o.is_file() and o.stat().st_size > 0 for o in outs)
        if dom_ok and pdf_ok and (proc.returncode == 0 or ("--dump-dom" in args and "</html>" in proc.stdout) or outs):
            return proc
    assert last_proc is not None
    raise subprocess.CalledProcessError(last_proc.returncode, cmd, last_proc.stdout, last_proc.stderr)


def _dump_probe_dom(html: str, *, browser: str | None = None, min_pt: float = DEFAULT_MIN_PT, prefix: str = "rds_htmlfig_") -> str:
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as td:
        tdp = Path(td)
        src = tdp / "probe.html"
        script = _probe_script(min_pt)
        src.write_text(html.replace("</body>", script + "</body>") if "</body>" in html else (html + script), encoding="utf-8")
        return _run_browser(["--dump-dom", src.as_uri()], tdp, browser=browser).stdout


def measure_mpl_cells_html(html: str, *, browser: str | None = None, min_pt: float = DEFAULT_MIN_PT) -> dict[str, list[float]]:
    return parse_mpl_cells(_dump_probe_dom(html, browser=browser, min_pt=min_pt, prefix="rds_mplcells_"))


def parse_probe_dom(dom: str, label: str = "html_figure") -> float:
    if (mc := re.search(r'data-overflow-count="([0-9]+)"', dom)) and int(mc.group(1)) > 0:
        md = re.search(r'data-overflow="([^"]*)"', dom)
        raise AssertionError(f"[{label}] HTML/SVG layout overflow ({mc.group(1)} issue(s)): {md.group(1) if md else 'unknown overflow'}")
    if not (m := re.search(r'data-hpx="([0-9.]+)"', dom)):
        raise RuntimeError(f"[{label}] Could not measure HTML figure height (missing data-hpx)")
    return float(m.group(1)) * 2.54 / 96.0


def measure_and_verify_html(html: str, label: str = "html_figure", *, browser: str | None = None, min_pt: float = DEFAULT_MIN_PT) -> float:
    return parse_probe_dom(_dump_probe_dom(html, browser=browser, min_pt=min_pt), label=label)


def render_html_pdf(
    build_html: Callable[[float], str], out_pdf: str | Path, *, pad_cm: float = 0.06,
    allow_cjk: bool = False, allow_raster: bool = False, png_dpi: int | None = None,
    browser: str | None = None, min_pt: float = DEFAULT_MIN_PT, use_katex: bool = False,
) -> dict[str, object]:
    fitz_mod = None
    if png_dpi is not None:
        try:
            import fitz as fitz_mod  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError("PyMuPDF (fitz) is required when png_dpi/--png is set (`pip install pymupdf`).") from exc
    out_p = Path(out_pdf).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    _wrap = (lambda h: _inject_katex(build_html(h))) if use_katex else build_html
    h_cm = measure_and_verify_html(_wrap(60.0), label=out_p.name, browser=browser, min_pt=min_pt) + pad_cm
    html = _wrap(h_cm)
    measure_and_verify_html(html, label=out_p.name, browser=browser, min_pt=min_pt)
    with tempfile.TemporaryDirectory(prefix="rds_htmlfig_", ignore_cleanup_errors=True) as td:
        tdp = Path(td)
        src, tmp_pdf = tdp / "figure.html", tdp / "figure.pdf"
        src.write_text(html, encoding="utf-8")
        _run_browser(["--no-pdf-header-footer", f"--print-to-pdf={tmp_pdf}", src.as_uri()], tdp, browser=browser)
        if not tmp_pdf.is_file():
            raise RuntimeError(f"[{out_p.name}] Headless browser did not produce a PDF")
        if issues := inspect_vector_pdf_bytes(tmp_pdf.read_bytes(), out_p.name, allow_cjk=allow_cjk, allow_raster=allow_raster):
            raise AssertionError("; ".join(issues))
        scrub_pdf_metadata(tmp_pdf)
        out_p.write_bytes(tmp_pdf.read_bytes())
    out_png: Path | None = None
    if png_dpi is not None and fitz_mod is not None:
        out_png = out_p.with_suffix(".png")
        with fitz_mod.open(out_p) as doc:
            doc[0].get_pixmap(dpi=png_dpi, alpha=False).save(out_png)
    return {"pdf": str(out_p), "png": str(out_png) if out_png else None, "height_cm": round(h_cm, 3)}


_DEFAULT_BASE_CSS = """
:root {{
  --ours: {ours}; --ours-fill: {ours_fill}; --ours-alt: {ours_alt};
  --focal: {focal}; --focal-fill: {focal_fill}; --baseline: {baseline}; --ink: #000000;
}}
@page {{ size: {width_cm:.2f}cm {height_cm:.2f}cm; margin: 0; }}
* {{ box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
html, body {{ margin: 0; padding: 0; background: #FFFFFF; }}
body {{ width: {width_cm:.2f}cm; font-family: Arial, Helvetica, "Liberation Sans", sans-serif;
        color: var(--ink); font-size: 7.8pt; line-height: 1.2; }}
.rds-grid, .grid-2 {{ display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 6pt; }}
.rds-panel {{ position: relative; background: #FFFFFF; }}
.rds-title {{ font-size: 8.0pt; font-weight: 400; margin: 0 0 3pt 0; }}
.rds-letter {{ font-weight: 700; margin-right: 2pt; }}
.rds-math {{ font-family: "STIXGeneral", "Times New Roman", Georgia, serif; font-style: italic; }}
.rds-halo {{ background: #FFFFFF; padding: 0 1.5pt; }}
.rds-swatch-bar {{ display: flex; flex-wrap: wrap; gap: 10pt; font-size: 7.2pt; padding-top: 3pt; }}
.card {{ border: 0.75pt solid #B0B0B0; border-radius: 3pt; padding: 4pt 5pt; background: #FFFFFF; }}
.pill {{ display: inline-block; border-radius: 3pt; padding: 1pt 4pt; font-size: 7.0pt; font-weight: 700; white-space: nowrap; }}
"""


def base_css(width_cm: float, height_cm: float, *, card_name: str = "science_steel") -> str:
    card = get_color_card(card_name)
    tpl = str(_fig_data().get("base_css") or _DEFAULT_BASE_CSS)
    return tpl.format(
        ours=card.get("ours") or card.get("trainable_edge", "#2E6B9E"),
        ours_fill=card.get("ours_fill") or card.get("trainable_fill", "#E3EEF7"),
        ours_alt=card.get("ours_alt") or card.get("frozen_edge", "#3D8577"),
        focal=card.get("focal", "#C85A3B"), focal_fill=card.get("focal_fill", "#F9E8E2"),
        baseline=card.get("baseline") or card.get("frozen_edge", "#4A525A"),
        width_cm=width_cm, height_cm=height_cm,
    )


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
    w_pt, h_pt = default_pt
    if (p := Path(cells_path)).is_file():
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
    out: list[str] = []
    pos, count = 0, 0
    while m := _DATA_MPL_OPEN_RE.search(html, pos):
        span_close = _find_matching_div_close(html, m.end())
        if span_close is None:
            out.append(html[pos : m.end()])
            pos = m.end()
            continue
        c_start, c_end = span_close
        name = m.group(1) or m.group(2) or ""
        cand = svg_dir / (name if name.lower().endswith(".svg") else f"{name}.svg")
        if not cand.is_file() or not (sm := _SVG_ROOT_RE.search(cand.read_text(encoding="utf-8-sig"))):
            out.append(html[pos:c_end])
            pos = c_end
            continue
        attrs, body = sm.group(1), _namespace_svg_ids(sm.group(2), f"mpl_{name}")
        vb_attr = f' viewBox="{vb.group(1)}"' if (vb := _VIEWBOX_RE.search(attrs)) else ""
        count += 1
        out.extend([html[pos : m.start()], f'{m.group(0)}<svg style="display:block;width:100%;height:100%"{vb_attr} preserveAspectRatio="xMidYMid meet">{body}</svg>{html[c_start:c_end]}'])
        pos = c_end
    out.append(html[pos:])
    return "".join(out), count


def load_manifest(path: str | Path) -> dict[str, Any]:
    p = Path(path).resolve()
    data = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"figure manifest must be a JSON object: {p}")
    for key, default in (("palette", {}), ("symbols", []), ("headline_numbers", []), ("panels", [])):
        data.setdefault(key, default)
    return data


def embed_svg_panel(svg_path: str | Path, *, x_pt: float, y_pt: float, width_pt: float, height_pt: float, prefix: str) -> str:
    if not (m := _SVG_ROOT_RE.search(Path(svg_path).read_text(encoding="utf-8-sig"))):
        raise ValueError(f"Not a valid SVG document: {svg_path}")
    attrs, inner = m.group(1), _namespace_svg_ids(m.group(2), prefix)
    viewbox = vb.group(1) if (vb := _VIEWBOX_RE.search(attrs)) else f"0 0 {width_pt:.2f} {height_pt:.2f}"
    return f'<svg x="{x_pt:.2f}" y="{y_pt:.2f}" width="{width_pt:.2f}" height="{height_pt:.2f}" viewBox="{viewbox}" preserveAspectRatio="xMidYMid meet">{inner}</svg>'


def compose_hybrid_html(template_html: str, panels: dict[str, dict[str, Any]], manifest: dict[str, Any] | None = None) -> str:
    pal = (manifest or {}).get("palette") or {}

    def _sub_pal(m: re.Match[str]) -> str:
        k = m.group(1)
        if k not in pal:
            raise KeyError(f"Palette key {k!r} not found in manifest palette: {sorted(pal)}")
        return str(pal[k])

    def _sub_panel(m: re.Match[str]) -> str:
        name = m.group(1)
        if name not in panels:
            raise KeyError(f"Panel placeholder {name!r} has no matching --panel spec")
        s = panels[name]
        return embed_svg_panel(s["path"], x_pt=float(s["x"]), y_pt=float(s["y"]), width_pt=float(s["w"]), height_pt=float(s["h"]), prefix=f"p_{name}")

    return _TOKEN_PANEL_RE.sub(_sub_panel, _TOKEN_PALETTE_RE.sub(_sub_pal, template_html))


def parse_panel_arg(raw: str) -> tuple[str, dict[str, Any]]:
    if "=" not in raw:
        raise ValueError(f"Invalid --panel spec {raw!r}; expected name=path.svg:x,y,w,h")
    name, rest = raw.split("=", 1)
    if ":" not in rest:
        raise ValueError(f"Missing :x,y,w,h coordinates in --panel {raw!r}")
    path_s, coords_s = rest.rsplit(":", 1)
    parts = [p.strip() for p in coords_s.split(",")]
    if len(parts) != 4:
        raise ValueError(f"Expected 4 coordinates x,y,w,h in --panel {raw!r}")
    x, y, w, h = (float(v) for v in parts)
    return name.strip(), {"path": Path(path_s), "x": x, "y": y, "w": w, "h": h}


def compose_and_render(
    template: Path, out: Path, *, manifest_path: Path | None = None, panel_args: list[str] = (),
    charts: Path | None = None, svg_dir: Path | None = None, cells_out: Path | None = None,
    max_passes: int = 3, html_out: Path | None = None, venue: str = "icml", span: str = "full",
    png: bool = False, no_render: bool = False,
) -> dict[str, Any]:
    if not template.is_file():
        raise FileNotFoundError(f"compose template not found: {template}")
    if charts is not None and not charts.is_file():
        raise FileNotFoundError(f"charts script not found: {charts}")
    manifest = load_manifest(manifest_path) if manifest_path else None
    panels = dict(parse_panel_arg(r) for r in panel_args)
    tpl_text = template.read_text(encoding="utf-8-sig")
    eff_svg_dir = (svg_dir or template.parent).resolve()
    cells_path = (cells_out or (eff_svg_dir / "cells.json")).resolve()
    inlined_count, composed = 0, ""
    for _ in range(max(1, int(max_passes)) if charts else 1):
        if charts:
            proc = subprocess.run([sys.executable, "-E", "-s", "-X", "utf8", "-B", str(charts.resolve())], cwd=str(eff_svg_dir), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"charts script {charts.name} failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[-400:]}")
        composed, inlined_count = inline_data_mpl_divs(compose_hybrid_html(tpl_text, panels, manifest), eff_svg_dir)
        if not charts or no_render:
            break
        measured = measure_mpl_cells_html(composed.replace("{HEIGHT_CM}", "60.0"))
        old_cells = json.loads(cells_path.read_text(encoding="utf-8-sig")) if cells_path.is_file() else {}
        if measured:
            cells_path.write_text(json.dumps(measured, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if _cells_converged(old_cells, measured):
            break
    html_target = html_out or (out if no_render or out.suffix.lower() == ".html" else out.with_suffix(".composed.html"))
    html_target.parent.mkdir(parents=True, exist_ok=True)
    html_target.write_text(composed, encoding="utf-8")
    if no_render or out.suffix.lower() == ".html":
        return {"ok": True, "html": str(html_target), "explicit_panels": len(panels), "inlined_panels": inlined_count}
    eff_w = resolve_width_cm(venue=venue, span=span)

    def _builder(h_cm: float) -> str:
        if "{HEIGHT_CM}" in composed:
            return composed.replace("{HEIGHT_CM}", f"{h_cm:.2f}")
        page_rule = f"<style>@page {{ size: {eff_w:.2f}cm {h_cm:.2f}cm; margin: 0; }}</style>"
        return composed.replace("</head>", page_rule + "</head>") if "</head>" in composed else (page_rule + composed)

    res = render_html_pdf(_builder, out, png_dpi=(300 if png else None))
    return {"ok": True, "html": str(html_target), **res, "width_cm": eff_w}


def compile_tikz(tex_path: str | Path, svg_out: str | Path, png_out: str | Path | None = None, dpi: int = 360) -> dict[str, str | None]:
    """Compile standalone TikZ/PGFPlots .tex files into vector .svg and HiDPI .png via TeX Live."""
    tex_p, svg_p = Path(tex_path).resolve(), Path(svg_out).resolve()
    if not tex_p.is_file():
        raise FileNotFoundError(f"TikZ .tex file not found: {tex_p}")
    pdflatex = shutil.which("pdflatex")
    if not pdflatex:
        raise RuntimeError("missing required binary `pdflatex` on PATH; install TeX Live or MiKTeX")
    pdftocairo, dvisvgm = shutil.which("pdftocairo"), shutil.which("dvisvgm")
    if not (pdftocairo or dvisvgm):
        raise RuntimeError("missing `pdftocairo` and `dvisvgm` on PATH; install poppler or TeX Live")
    pdftoppm = shutil.which("pdftoppm")
    if png_out is not None and not pdftoppm:
        raise RuntimeError("missing `pdftoppm` on PATH required for --png export; install poppler")
    svg_p.parent.mkdir(parents=True, exist_ok=True)

    def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 45) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"{Path(cmd[0]).name} timed out after {timeout}s compiling {tex_p.name}") from exc

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        shutil.copy2(tex_p, tmp / "diagram.tex")
        res = _run([pdflatex, "-interaction=nonstopmode", "-halt-on-error", "diagram.tex"], cwd=tmp, timeout=60)
        pdf_built = tmp / "diagram.pdf"
        if res.returncode != 0 or not pdf_built.exists():
            raise RuntimeError(f"pdflatex failed:\n{res.stdout[-700:]}\n{res.stderr[-400:]}")
        svg_tmp = tmp / "diagram.svg"
        svg_cmd = [pdftocairo, "-svg", str(pdf_built), str(svg_tmp)] if pdftocairo else [str(dvisvgm), "--pdf", "--no-fonts", "-o", str(svg_tmp), str(pdf_built)]
        res_svg = _run(svg_cmd)
        if res_svg.returncode != 0 or not svg_tmp.exists():
            raise RuntimeError(f"{svg_cmd[0]} failed: {res_svg.stderr}")
        shutil.copy2(svg_tmp, svg_p)
        out: dict[str, str | None] = {"svg": str(svg_p), "png": None}
        if png_out is not None:
            png_p = Path(png_out).resolve()
            png_p.parent.mkdir(parents=True, exist_ok=True)
            res_png = _run([str(pdftoppm), "-png", "-r", str(dpi), "-singlefile", str(pdf_built), str(tmp / "page")])
            built_png = tmp / "page.png"
            if res_png.returncode != 0 or not built_png.exists():
                raise RuntimeError(f"pdftoppm failed: {res_png.stderr}")
            shutil.copy2(built_png, png_p)
            out["png"] = str(png_p)
    return out
