#!/usr/bin/env python3
"""v8.17.0 positive & negative mutation tests for:
1. Auto-cell 2-pass `[data-mpl]` measurement (`render_html_svg.parse_mpl_cells`, `compose_hybrid_figure.figure_for_cell`, `inline_data_mpl_divs`).
2. Caption word-budget guard (`CAPTION_TOO_LONG`), `self_explanatory < 80` & `action=redraw` blocking, and `contact_sheet.png` figure-set review (`rds fig set`).
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts", ROOT / "skills" / "paper-figure-craft" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import compose_hybrid_figure as chf  # noqa: E402
import joint_figure_audit as jfa  # noqa: E402
import rds_cli  # noqa: E402
import render_html_svg as rhs  # noqa: E402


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


def test_caption_budget_self_explanatory_redraw_and_contact_sheet(tmp_path: Path, monkeypatch):
    # 1. Caption budget guard: <=60 words passes, 75 words warns
    short_tex = r"\caption{Matrix stepping lifts 10-hop accuracy from 5.5\% to 100.0\% ($n=256$).}"
    assert jfa.check_caption_budget(short_tex, max_words=60) == []
    long_cap = r"\caption{" + " ".join(["word"] * 75) + "}"
    warns = jfa.check_caption_budget(long_cap, max_words=60)
    assert len(warns) == 1 and "CAPTION_TOO_LONG" in warns[0]

    # 2. Contact sheet generation + offline `rds fig set`
    im1, im2 = tmp_path / "fig1.png", tmp_path / "fig2.png"
    Image.new("RGB", (320, 180), (240, 245, 250)).save(im1)
    Image.new("RGB", (320, 180), (250, 240, 240)).save(im2)
    tex = tmp_path / "abstract.tex"
    tex.write_text("Abstract text here.\n" + short_tex, encoding="utf-8")
    sheet = tmp_path / "sheet.png"

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = rds_cli.main(["fig", "set", "--paper", str(tex), "--images", str(im1), str(im2), "--contact-sheet", str(sheet), "--offline", "--json"])
    assert rc == 0 and sheet.is_file()
    data = json.loads(out.getvalue())
    assert data["figure_set_audit"]["figure_count"] == 2

    # 3. Negative mutation: self_explanatory < 80 or action == "redraw" MUST exit 1 even if verdict/flags say PASS!
    class _FakeResp:
        def __init__(self, body: bytes):
            self._body = body
        def read(self) -> bytes:
            return self._body
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=90):
        resp_obj = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "score_0_100": 75,
                        "self_explanatory": 65,
                        "action": "redraw",
                        "verdict": "PASS",
                        "could_not_work_out": ["Undefined y-axis"],
                        "flags": {"HOOK_WASTE": False, "WEIGHT_MISMATCH": False, "NAMELESS_METRIC": False, "MISSING_CAUSAL_HINT": False},
                        "findings": ["Reader cannot parse chart from abstract alone."],
                        "minimal_fix": "Redraw with direct labels and title-as-finding.",
                    })
                }
            }]
        }
        return _FakeResp(json.dumps(resp_obj).encode("utf-8"))

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    out2 = io.StringIO()
    with contextlib.redirect_stdout(out2):
        rc2 = rds_cli.main(["fig", "joint", "--paper", str(tex), "--image", str(im1), "--json"])
    assert rc2 == 1
    d2 = json.loads(out2.getvalue())
    assert d2["ok"] is False and d2["vision_audit"]["self_explanatory"] == 65 and d2["vision_audit"]["action"] == "redraw"
