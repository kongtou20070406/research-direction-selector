#!/usr/bin/env python3
"""v8.16.0 positive & negative mutation tests for:
1. `compose_hybrid_figure.py` (`rds fig compose`): shared manifest palette, SVG ID namespacing, `svg.fonttype='none'`.
2. `joint_figure_audit.py` (`rds fig joint` + `rds verify` 0-token bridge): manifest-prose sync & context-coupled vision audit.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts", ROOT / "skills" / "paper-figure-craft" / "scripts", ROOT / "skills" / "paper-figure-craft" / "templates"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import compose_hybrid_figure as chf  # noqa: E402
import joint_figure_audit as jfa  # noqa: E402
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


def test_joint_figure_audit_zero_token_sync_and_rds_verify_wiring(tmp_path: Path, monkeypatch):
    paper = tmp_path / "paper"
    paper.mkdir()
    tex = paper / "main.tex"
    tex.write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Introduction}\n"
        "Matrix stepping with $W_h$ lifts unseen 10-hop accuracy to 100.0\\% vs 5.5\\% residual baseline.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    clean_manifest = {
        "figure_id": "fig1",
        "hook": {"statement": "Unseen 10-hop jumps 5.5% -> 100.0% via W_h."},
        "symbols": ["W_h"],
        "headline_numbers": [
            {"label": "Ours 10-hop", "value": "100.0%", "metric": "Accuracy"},
            {"label": "Res 10-hop", "value": "5.5%", "metric": "Accuracy"},
        ],
        "panels": [
            {"id": "a", "area_share": 0.35, "intro_lines": 10},
            {"id": "b", "area_share": 0.65, "intro_lines": 15},
        ],
    }
    res_ok = jfa.check_manifest_prose_sync(clean_manifest, tex.read_text(encoding="utf-8"))
    assert res_ok["ok"] is True and res_ok["errors"] == []

    # Negative mutations: number drift + nameless metric + symbol drift + 44% area vs 1-line Intro weight mismatch
    bad_manifest = {
        "figure_id": "fig1",
        "symbols": ["W_h", "G_9"],
        "headline_numbers": [{"label": "Phantom", "value": "88.8%", "metric": ""}],
        "panels": [
            {"id": "a", "area_share": 0.44, "intro_lines": 1},
            {"id": "b", "area_share": 0.56, "intro_lines": 20},
        ],
    }
    res_bad = jfa.check_manifest_prose_sync(bad_manifest, tex.read_text(encoding="utf-8"))
    assert res_bad["ok"] is False
    err_blob = "\n".join(res_bad["errors"])
    warn_blob = "\n".join(res_bad["warnings"])
    assert "MANIFEST_NAMELESS_METRIC" in err_blob
    assert "MANIFEST_NUMBER_DRIFT" in err_blob
    assert "MANIFEST_WEIGHT_MISMATCH" in err_blob
    assert "MANIFEST_SYMBOL_DRIFT" in warn_blob
    assert "MANIFEST_MISSING_HOOK" in warn_blob

    # Verify automatic wiring inside `rds verify` when figure_manifest.json exists
    (paper / "figure_manifest.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc_v = rds_cli.main(["verify", str(paper), "--json"])
    assert rc_v != 0
    payload = json.loads(out.getvalue())
    assert "figure_manifest" in payload["checks_run"]
    assert any("MANIFEST_WEIGHT_MISMATCH" in e for e in payload["errors"])

    # Mocked urllib response verifies full `rds fig joint` -> `run_joint_vision_audit()` path sends BOTH prose + image and REVISE exits 1
    fake_img = tmp_path / "fig1.png"
    fake_img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    captured: dict = {}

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
        req_body = json.loads(req.data.decode("utf-8"))
        user_parts = req_body["messages"][1]["content"]
        captured["has_prose"] = "100.0" in user_parts[0]["text"]
        captured["has_img"] = user_parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
        resp_obj = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "score_0_100": 25,
                        "verdict": "REVISE",
                        "flags": {"HOOK_WASTE": True, "WEIGHT_MISMATCH": True, "NAMELESS_METRIC": True, "MISSING_CAUSAL_HINT": True},
                        "findings": ["Hook missing and kernel panel overweight."],
                        "minimal_fix": "Shrink kernel panel and plot 10-hop contrast.",
                    })
                }
            }]
        }
        return _FakeResp(json.dumps(resp_obj).encode("utf-8"))

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    (paper / "figure_manifest.json").write_text(json.dumps(clean_manifest), encoding="utf-8")
    out2 = io.StringIO()
    with contextlib.redirect_stdout(out2):
        rc_j = rds_cli.main(["fig", "joint", "--paper", str(tex), "--image", str(fake_img), "--manifest", str(paper / "figure_manifest.json"), "--json"])
    assert rc_j == 1
    assert captured["has_prose"] is True and captured["has_img"] is True
    j_out = json.loads(out2.getvalue())
    assert j_out["ok"] is False and j_out["vision_audit"]["flags"]["HOOK_WASTE"] is True
