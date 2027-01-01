#!/usr/bin/env python3
"""v8.17.0 positive & negative mutation tests for:
1. Auto-cell 2-pass `[data-mpl]` measurement (`render_html_svg.parse_mpl_cells`, `compose_hybrid_figure.figure_for_cell`, `inline_data_mpl_divs`).
2. `contact_sheet.png` figure-set assembly (`rds fig set` -> `audit_figure_taste.py:build_contact_sheet`).
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT, ROOT / "scripts", ROOT / "skills" / "paper-figure-craft" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import fig_render as chf  # noqa: E402
import rds_cli  # noqa: E402
from rds.doc import fig_render as rhs  # noqa: E402


def test_parse_mpl_cells_figure_for_cell_and_inline_data_mpl(tmp_path: Path):
    dom = '<body data-hpx="200" data-mpl-cells="{&quot;loss&quot;:[180.0,126.0],&quot;bar&quot;:[144.0,126.0]}"></body>'
    cells = rhs.parse_mpl_cells(dom)
    assert cells == {"loss": [180.0, 126.0], "bar": [144.0, 126.0]}

    cells_file = tmp_path / "cells.json"
    cells_file.write_text(json.dumps(cells), encoding="utf-8")
    w_in, h_in = chf.figure_for_cell(cells_file, "loss")
    assert abs(w_in - 2.5) < 1e-6 and abs(h_in - 1.75) < 1e-6
    assert chf._cells_converged({"loss": [180.0, 126.0]}, {"loss": [180.5, 125.8]}) is True
    assert chf._cells_converged({"loss": [180.0, 126.0]}, {"loss": [195.0, 126.0]}) is False

    # Inline data-mpl SVG with collision-free ID namespacing
    svg_dir = tmp_path / "figs"
    svg_dir.mkdir()
    (svg_dir / "loss.svg").write_text(
        '<svg viewBox="0 0 180 126"><defs><clipPath id="c0"></clipPath></defs><g clip-path="url(#c0)"></g></svg>',
        encoding="utf-8",
    )
    html = '<div class="grid"><div class="cell" data-mpl="loss"></div></div>'
    inlined, cnt = chf.inline_data_mpl_divs(html, svg_dir)
    assert cnt == 1
    assert 'id="mpl_loss_c0"' in inlined and 'url(#mpl_loss_c0)' in inlined
    assert 'id="c0"' not in inlined


def test_rds_fig_set_contact_sheet(tmp_path: Path):
    im1, im2 = tmp_path / "fig1.png", tmp_path / "fig2.png"
    Image.new("RGB", (320, 180), (240, 245, 250)).save(im1)
    Image.new("RGB", (320, 180), (250, 240, 240)).save(im2)
    sheet = tmp_path / "sheet.png"

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = rds_cli.main(["fig", "set", str(im1), str(im2), "--contact-sheet", str(sheet), "--json"])
    assert rc == 0 and sheet.is_file()
    data = json.loads(out.getvalue())
    assert data["figure_count"] == 2 and data["status"] == "CREATED" and data["audit_performed"] is False
