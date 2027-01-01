#!/usr/bin/env python3
"""v8.16.0 positive & negative mutation tests for `compose_hybrid_figure.py` (`rds fig compose`)."""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT, ROOT / "scripts", ROOT / "skills" / "paper-figure-craft" / "scripts", ROOT / "skills" / "paper-figure-craft" / "templates"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import fig_render as chf  # noqa: E402
import rds_cli  # noqa: E402


def test_compose_hybrid_figure_namespaces_ids_and_binds_palette(tmp_path: Path):
    manifest_p = tmp_path / "figure_manifest.json"
    manifest_p.write_text(
        json.dumps({"figure_id": "fig1", "palette": {"ours": "#2E6B9E", "base": "#7A828A"}}),
        encoding="utf-8",
    )
    svg_a = tmp_path / "panel_a.svg"
    svg_b = tmp_path / "panel_b.svg"
    sample_svg = (
        '<?xml version="1.0"?><svg viewBox="0 0 100 80" xmlns="http://www.w3.org/2000/svg">'
        '<defs><clipPath id="p0"><rect x="0" y="0" width="100" height="80"/></clipPath></defs>'
        '<g clip-path="url(#p0)"><rect width="50" height="40" fill="#2E6B9E"/></g></svg>'
    )
    svg_a.write_text(sample_svg, encoding="utf-8")
    svg_b.write_text(sample_svg, encoding="utf-8")

    tpl = tmp_path / "hero.html"
    tpl.write_text(
        '<svg width="486pt" height="160pt" viewBox="0 0 486 160">'
        '<rect fill="{{PALETTE:ours}}" width="10" height="10"/>'
        '{{PANEL:b}}{{PANEL:c}}</svg>',
        encoding="utf-8",
    )
    out_html = tmp_path / "composed.html"
    rc = rds_cli.main([
        "fig", "compose",
        "--template", str(tpl),
        "--manifest", str(manifest_p),
        "--panel", f"b={svg_a}:170,8,150,140",
        "--panel", f"c={svg_b}:325,8,150,140",
        "--out", str(out_html),
        "--no-render",
    ])
    assert rc == 0
    txt = out_html.read_text(encoding="utf-8")
    assert 'fill="#2E6B9E"' in txt
    assert 'id="p_b_p0"' in txt and 'url(#p_b_p0)' in txt
    assert 'id="p_c_p0"' in txt and 'url(#p_c_p0)' in txt
    # Both panels must NOT share an un-namespaced id="p0"
    assert 'id="p0"' not in txt

    # CLI --help safe
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc_h = rds_cli.main(["fig", "compose", "--help"])
        except SystemExit as exc:
            rc_h = int(exc.code or 0)
    assert rc_h == 0
