"""Nature / ICML / ICLR / SIGGRAPH publication style presets & curated color cards (v6.0)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from matplotlib.colors import LinearSegmentedColormap

W1_IN = 3.35  # 1-column conference print width (~8.5 cm)
W2_IN = 6.85  # 2-column conference print width (~17.4 cm)

PDF_META_CLEAN: dict[str, Any] = {
    "CreationDate": None,
    "ModDate": None,
    "Producer": "",
    "Creator": "",
    "Title": "",
    "Author": "",
    "Subject": "",
    "Keywords": "",
}

COLOR_CARDS: dict[str, dict[str, Any]] = {
    "science_steel": {
        "role": "Type III general empirical curves & ablations (GraphCast / SiT)",
        "ours": "#2E6B9E", "ours_fill": "#E3EEF7", "ours_alt": "#3D8577", "ours_alt_fill": "#E2F0EC",
        "focal": "#C85A3B", "focal_fill": "#F9E8E2", "baseline": "#7A828A", "muted": "#A0A8B0", "ink": "#000000",
    },
    "nature_npg": {
        "role": "Nature Publishing Group (nrc) editorial-calibrated discrete curves & comparisons",
        "ours": "#3C5488", "ours_fill": "#E6EAF2", "ours_alt": "#2A8C7E", "ours_alt_fill": "#E0F2EF",
        "sky": "#4DBBD5", "focal": "#E64B35", "focal_fill": "#FCEAE6", "peach": "#F39B7F",
        "slate": "#8491B4", "baseline": "#7E6148", "muted": "#B09C85", "ink": "#000000",
    },
    "icml_sage": {
        "role": "Botanical sage & burgundy for ODEs, fixpoints & theory probes (Consistency / Fold2Reason)",
        "ours": "#4A7C6F", "ours_fill": "#E5F0EC", "ours_alt": "#5B748C", "ours_alt_fill": "#E7EDF2",
        "focal": "#A64253", "focal_fill": "#F5E4E7", "baseline": "#76716C", "muted": "#A39E98", "ink": "#000000",
    },
    "siggraph_pareto": {
        "role": "Multi-family Pareto frontiers, FLOPs bubbles & spatial grids (Instant-NGP / DiT)",
        "ours": "#337CA0", "ours_fill": "#DCEBF2", "ours_alt": "#6E9E7A", "ours_alt_fill": "#E7F2EA",
        "focal": "#D96B52", "focal_fill": "#FBE8E4", "ochre": "#C98A2C", "ochre_fill": "#FBF1DF",
        "baseline": "#8A929A", "muted": "#B2B8BF", "ink": "#000000",
    },
    "neurips_mechanism": {
        "role": "Type I LaTeX/TikZ object showcase (trainable vs. frozen vs. stop-grad pull; VAR / Huginn)",
        "trainable_edge": "#2B5B84", "trainable_fill": "#E3EEF7", "frozen_edge": "#6E7885", "frozen_fill": "#F0F2F5",
        "focal": "#C44D2B", "buffer_edge": "#8C7A65", "buffer_fill": "#F5EFE6", "frame_border": "#B0B0B0", "ink": "#000000",
    },
    "iclr_glacier_field": {
        "role": "Type II continuous probability density & vector fields on white canvas (Flow Matching)",
        "cmap_stops": ("#FFFFFF", "#EDF4FA", "#C2DCEE", "#7EB2D4", "#3B759E"),
        "focal": "#A63A2B", "sample_traj": "#1F2428", "vector_field": "#52606D", "ink": "#000000",
    },
    "nature_crameri": {
        "role": "Nature Comms (Crameri 2020) perceptually uniform sequential & zero-centered diverging maps",
        "cmap_stops": ("#F9F7F2", "#D5E2C8", "#8AB8A8", "#468396", "#19486A"),
        "diverging_stops": ("#21588E", "#9DC2DC", "#F7F7F7", "#DFB193", "#8E3219"),
        "focal": "#8E3219", "ink": "#000000",
    },
    "depth_progression": {
        "role": "Monochromatic ordered step/depth/scale sequence T=1..64 (1000-Layer SSL-RL)",
        "steps": ("#C7E0F0", "#8EC1DE", "#549BC7", "#2A72A3", "#15517E", "#083057"),
        "baseline": "#7A828A", "ink": "#000000",
    },
}

PALETTE = {
    "ours_teal": "#3D8577", "ours_teal_light": "#E2F0EC", "ours_blue": "#2E6B9E", "ours_blue_light": "#E3EEF7",
    "npg_indigo": "#3C5488", "npg_coral": "#E64B35", "focal_coral": "#C85A3B", "focal_coral_light": "#F9E8E2",
    "baseline_slate": "#7A828A", "muted_gray": "#A0A8B0", "ink": "#000000",
    "warm_sand_light": "#F5EFE6", "warm_sand_edge": "#8C7A65",
}


def get_color_card(name: str = "science_steel") -> dict[str, Any]:
    """Return a copy of a named curated color card (raises KeyError if unknown)."""
    if name not in COLOR_CARDS:
        raise KeyError(f"Unknown color card {name!r}; available: {', '.join(COLOR_CARDS)}")
    return dict(COLOR_CARDS[name])


def make_field_cmap(name: str = "iclr_glacier_field", *, diverging: bool = False) -> LinearSegmentedColormap:
    """Build a perceptually ordered Matplotlib colormap from `iclr_glacier_field` or `nature_crameri`."""
    from matplotlib.colors import LinearSegmentedColormap

    card = get_color_card(name)
    key = "diverging_stops" if diverging and "diverging_stops" in card else "cmap_stops"
    stops = card.get(key) or COLOR_CARDS["iclr_glacier_field"]["cmap_stops"]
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


def assert_no_text_overlaps(
    fig,
    name: str = "figure",
    *,
    pad_px: float = -1.5,
    min_pt: float = 7.0,
) -> None:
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
        xtol = max(1e-9, abs(xhi - xlo) * 1e-6)
        ytol = max(1e-9, abs(yhi - ylo) * 1e-6)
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
        # Matplotlib Text3D.get_window_extent uses unprojected 2D transData; project via proj3d first
        if hasattr(txt_obj, "get_position_3d") and txt_obj.axes is not None and hasattr(txt_obj.axes, "get_proj"):
            from mpl_toolkits.mplot3d import proj3d
            from matplotlib.transforms import Bbox
            x3, y3, z3 = txt_obj.get_position_3d()
            x2d, y2d, _ = proj3d.proj_transform(x3, y3, z3, txt_obj.axes.get_proj())
            disp_x, disp_y = txt_obj.axes.transData.transform((x2d, y2d))
            raw_bb = txt_obj.get_window_extent(renderer=renderer)
            bb = Bbox.from_bounds(disp_x, disp_y, raw_bb.width, raw_bb.height)
        else:
            bb = txt_obj.get_window_extent(renderer=renderer)
        if bb.width < 1.0 or bb.height < 1.0:
            continue
        if (
            bb.x0 < fig_bbox.x0 - 3.0
            or bb.y0 < fig_bbox.y0 - 3.0
            or bb.x1 > fig_bbox.x1 + 3.0
            or bb.y1 > fig_bbox.y1 + 3.0
        ):
            raise AssertionError(
                f"[{name}] Text {label!r} spills outside figure canvas: bbox={bb.bounds}, canvas={fig_bbox.bounds}"
            )
        boxes.append((label, bb))

    for i, (t1, b1) in enumerate(boxes):
        for t2, b2 in boxes[i + 1 :]:
            ix = min(b1.x1, b2.x1) - max(b1.x0, b2.x0)
            iy = min(b1.y1, b2.y1) - max(b1.y0, b2.y0)
            if ix > -pad_px and iy > -pad_px:
                raise AssertionError(f"[{name}] Text overlap ({ix:.1f}x{iy:.1f}px) between {t1!r} and {t2!r}")


def save_clean_pdf(
    fig,
    out_pdf: str | Path,
    *,
    check_overlaps: bool = True,
    pad_px: float = -1.5,
    min_pt: float = 7.0,
    png_dpi: int | None = None,
    close: bool = True,
    **savefig_kwargs: Any,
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
        png_kw = {k: v for k, v in savefig_kwargs.items() if k != "metadata"}
        fig.savefig(out.with_suffix(".png"), dpi=png_dpi, **png_kw)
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


def shade_surface_3d(
    Z,
    cmap_name: str = "iclr_glacier_field",
    *,
    azdeg: float = 315.0,
    altdeg: float = 45.0,
    vert_exag: float = 0.6,
    blend_mode: str = "soft",
):
    """Return directional LightSource-shaded RGBA facecolors for Rougier/Nature-grade 3D manifolds."""
    from matplotlib.colors import LightSource

    cmap = make_field_cmap(cmap_name)
    ls = LightSource(azdeg=azdeg, altdeg=altdeg)
    return ls.shade(Z, cmap=cmap, vert_exag=vert_exag, blend_mode=blend_mode)


def style_3d_manifold_axes(ax, *, elev: float = 24.0, azim: float = -55.0, labelpad: float = 6.0) -> None:
    """Apply clean editorial 3D styling: disable painter-algorithm zorder override, invisible panes, hairline 0.4pt axes."""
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
    ax,
    x: float,
    y: float,
    z: float,
    text: str,
    color: str,
    *,
    offset: tuple[float, float] = (10.0, 8.0),
    fontsize: float = 7.0,
    bold: bool = True,
    ha: str = "left",
    va: str = "bottom",
    leader: bool = True,
    zorder: float = 25.0,
):
    """Place a 2D projected direct label with white halo on a 3D axes so surfaces can never occlude text."""
    from mpl_toolkits.mplot3d import proj3d

    x2d, y2d, _ = proj3d.proj_transform(x, y, z, ax.get_proj())
    arrow = dict(arrowstyle="-", color=color, lw=0.65, shrinkA=1.5, shrinkB=2.5) if leader else None
    return ax.annotate(
        text,
        xy=(x2d, y2d),
        xytext=offset,
        textcoords="offset points",
        color=color,
        fontsize=fontsize,
        fontweight=("bold" if bold else "normal"),
        ha=ha,
        va=va,
        zorder=zorder,
        arrowprops=arrow,
        bbox=dict(facecolor="#FFFFFF", alpha=0.88, edgecolor="none", pad=1.0),
    )
