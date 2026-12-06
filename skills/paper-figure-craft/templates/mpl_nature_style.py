"""Nature / ICML / ICLR / SIGGRAPH publication style presets & curated color cards (v6.0)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from matplotlib.colors import LinearSegmentedColormap


COLOR_CARDS: dict[str, dict[str, Any]] = {
    "science_steel": {
        "role": "Type III general empirical curves & ablations (GraphCast / SiT)",
        "ours": "#2E6B9E",
        "ours_fill": "#E3EEF7",
        "ours_alt": "#3D8577",
        "ours_alt_fill": "#E2F0EC",
        "focal": "#C85A3B",
        "focal_fill": "#F9E8E2",
        "baseline": "#7A828A",
        "muted": "#A0A8B0",
        "ink": "#000000",
    },
    "nature_npg": {
        "role": "Nature Publishing Group (nrc) editorial-calibrated discrete curves & comparisons",
        "ours": "#3C5488",
        "ours_fill": "#E6EAF2",
        "ours_alt": "#2A8C7E",
        "ours_alt_fill": "#E0F2EF",
        "sky": "#4DBBD5",
        "focal": "#E64B35",
        "focal_fill": "#FCEAE6",
        "peach": "#F39B7F",
        "slate": "#8491B4",
        "baseline": "#7E6148",
        "muted": "#B09C85",
        "ink": "#000000",
    },
    "icml_sage": {
        "role": "Botanical sage & burgundy for ODEs, fixpoints & theory probes (Consistency / Fold2Reason)",
        "ours": "#4A7C6F",
        "ours_fill": "#E5F0EC",
        "ours_alt": "#5B748C",
        "ours_alt_fill": "#E7EDF2",
        "focal": "#A64253",
        "focal_fill": "#F5E4E7",
        "baseline": "#76716C",
        "muted": "#A39E98",
        "ink": "#000000",
    },
    "siggraph_pareto": {
        "role": "Multi-family Pareto frontiers, FLOPs bubbles & spatial grids (Instant-NGP / DiT)",
        "ours": "#337CA0",
        "ours_fill": "#DCEBF2",
        "ours_alt": "#6E9E7A",
        "ours_alt_fill": "#E7F2EA",
        "focal": "#D96B52",
        "focal_fill": "#FBE8E4",
        "ochre": "#C98A2C",
        "ochre_fill": "#FBF1DF",
        "baseline": "#8A929A",
        "muted": "#B2B8BF",
        "ink": "#000000",
    },
    "neurips_mechanism": {
        "role": "Type I LaTeX/TikZ object showcase (trainable vs. frozen vs. stop-grad pull; VAR / Huginn)",
        "trainable_edge": "#2B5B84",
        "trainable_fill": "#E3EEF7",
        "frozen_edge": "#6E7885",
        "frozen_fill": "#F0F2F5",
        "focal": "#C44D2B",
        "buffer_edge": "#8C7A65",
        "buffer_fill": "#F5EFE6",
        "frame_border": "#B0B0B0",
        "ink": "#000000",
    },
    "iclr_glacier_field": {
        "role": "Type II continuous probability density & vector fields on white canvas (Flow Matching)",
        "cmap_stops": ("#FFFFFF", "#EDF4FA", "#C2DCEE", "#7EB2D4", "#3B759E"),
        "focal": "#A63A2B",
        "sample_traj": "#1F2428",
        "vector_field": "#52606D",
        "ink": "#000000",
    },
    "nature_crameri": {
        "role": "Nature Comms (Crameri 2020) perceptually uniform sequential & zero-centered diverging maps",
        "cmap_stops": ("#F9F7F2", "#D5E2C8", "#8AB8A8", "#468396", "#19486A"),
        "diverging_stops": ("#21588E", "#9DC2DC", "#F7F7F7", "#DFB193", "#8E3219"),
        "focal": "#8E3219",
        "ink": "#000000",
    },
    "depth_progression": {
        "role": "Monochromatic ordered step/depth/scale sequence T=1..64 (1000-Layer SSL-RL)",
        "steps": ("#C7E0F0", "#8EC1DE", "#549BC7", "#2A72A3", "#15517E", "#083057"),
        "baseline": "#7A828A",
        "ink": "#000000",
    },
}

# Backward-compatible flat alias using mineral-muted editorial tones (S = 0.45..0.72 instead of S = 1.00)
PALETTE = {
    "ours_teal": "#3D8577",
    "ours_teal_light": "#E2F0EC",
    "ours_blue": "#2E6B9E",
    "ours_blue_light": "#E3EEF7",
    "npg_indigo": "#3C5488",
    "npg_coral": "#E64B35",
    "focal_coral": "#C85A3B",
    "focal_coral_light": "#F9E8E2",
    "baseline_slate": "#7A828A",
    "muted_gray": "#A0A8B0",
    "ink": "#000000",
    "warm_sand_light": "#F5EFE6",
    "warm_sand_edge": "#8C7A65",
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


def apply_nature_rcparams(base_fontsize: float = 7.6) -> None:
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "Helvetica"],
        "mathtext.fontset": "stix",
        "font.size": base_fontsize,
        "text.color": "#000000",
        "axes.titlesize": base_fontsize + 0.6,
        "axes.labelsize": base_fontsize,
        "axes.labelcolor": "#000000",
        "xtick.labelsize": max(7.0, base_fontsize - 0.6),
        "ytick.labelsize": max(7.0, base_fontsize - 0.6),
        "legend.fontsize": max(7.0, base_fontsize - 0.6),
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.edgecolor": "#000000",
        "axes.linewidth": 0.50,
        "xtick.color": "#000000",
        "ytick.color": "#000000",
        "xtick.major.width": 0.50,
        "ytick.major.width": 0.50,
        "xtick.major.size": 2.4,
        "ytick.major.size": 2.4,
        "axes.grid": False,
        "lines.linewidth": 0.95,
        "lines.markersize": 2.6,
        "svg.fonttype": "path",
        "figure.facecolor": "#FFFFFF",
        "axes.facecolor": "#FFFFFF",
    })


def plot_ci_ribbon(ax, x, mean, ci_lo, ci_hi, color: str, label: str, marker: str = "o", ls: str = "-", lw: float = 0.95):
    ax.fill_between(x, ci_lo, ci_hi, color=color, alpha=0.08, linewidth=0.25, edgecolor=color)
    line = ax.plot(x, mean, linestyle=ls, marker=marker, color=color, linewidth=lw,
                   markersize=2.6, markeredgewidth=0.0, label=label)
    return line[0]


def add_direct_label(ax, x: float, y: float, text: str, color: str, ha: str = "left", va: str = "center", fontsize: float = 7.0, bold: bool = False):
    ax.text(x, y, text, color=color, ha=ha, va=va, fontsize=fontsize,
            fontweight=("bold" if bold else "normal"))


def add_panel_letter(ax, letter: str, x: float = -0.14, y: float = 1.07, fontsize: float = 9.5) -> None:
    ax.text(x, y, letter, transform=ax.transAxes, fontsize=fontsize, fontweight="bold",
            color="#000000", va="top", ha="left")
