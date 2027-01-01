"""Compatibility re-export shim for Nature/ICML/ICLR figure style helpers (`rds.doc.fig_render`)."""

from __future__ import annotations

from pathlib import Path
import sys

_REPO_ROOT = str(Path(__file__).resolve().parents[3])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from rds.doc.fig_render import (  # noqa: E402, F401
    COLOR_CARDS, PALETTE, PDF_META_CLEAN, W1_IN, W2_IN,
    add_3d_direct_label, add_direct_label, add_panel_letter, apply_nature_rcparams,
    assert_no_text_overlaps, get_color_card, make_field_cmap, plot_ci_ribbon,
    save_clean_pdf, shade_surface_3d, style_3d_manifold_axes,
)
