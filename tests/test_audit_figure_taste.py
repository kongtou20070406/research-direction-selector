"""Positive and negative mutation tests for skills/paper-figure-craft/scripts/audit_figure_taste.py."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AUDIT_SCRIPT = ROOT / "skills" / "paper-figure-craft" / "scripts" / "audit_figure_taste.py"
STYLE_TEMPLATE = ROOT / "skills" / "paper-figure-craft" / "templates" / "mpl_nature_style.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _save_clean_png(path: Path, size: tuple[int, int] = (990, 660)) -> None:
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    im = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([60, 50, size[0] - 60, size[1] - 50], outline=(0, 0, 0), width=2)
    draw.line([80, size[1] // 2, size[0] - 80, size[1] // 3], fill=(46, 107, 158), width=3)
    im.save(path)


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(AUDIT_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )


def test_clean_1col_monochrome_heatmap_and_template_renders_pass(tmp_path: Path) -> None:
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    audit = _load_module("audit_figure_taste", AUDIT_SCRIPT)
    style = _load_module("mpl_nature_style", STYLE_TEMPLATE)

    # 1. Real 1-col (~3.3 in @ 300 dpi) Matplotlib plot built with mpl_nature_style.py + sibling PDF
    style.apply_nature_rcparams()
    card = style.get_color_card("science_steel")
    x = np.linspace(0.0, 10.0, 32)
    y = np.exp(-0.2 * x)
    fig, ax = plt.subplots(figsize=(3.3, 2.2), dpi=300)
    style.plot_ci_ribbon(ax, x, y, y - 0.04, y + 0.04, color=card["ours"], label="Ours")
    ax.plot(x, y * 0.72, "--", color="#222222", label="Baseline")
    ax.set_xlabel("Horizon $H$")
    ax.set_ylabel(r"Score ($R^2$)")
    ax.set_title("Template Curve")
    style.add_direct_label(ax, 7.8, 0.28, "Ours", color=card["ours"])
    fig.tight_layout()
    tpl_png = tmp_path / "fig1_method.png"
    fig.savefig(tpl_png, dpi=300, bbox_inches="tight")
    fig.savefig(tmp_path / "fig1_method.pdf", bbox_inches="tight")
    plt.close(fig)

    tpl_src = tmp_path / "fig1_method.py"
    tpl_src.write_text(
        "# @topology: Ours, Baseline\n"
        "from templates.mpl_nature_style import apply_nature_rcparams\n"
        "apply_nature_rcparams()\n"
        "ax.plot(x, y, label='Ours')\n"
        "ax.plot(x, y2, label='Baseline')\n"
        "ax.set_xlabel('Horizon $H$')\n"
        "ax.set_ylabel(r'Score ($R^2$)')\n"
        "fig.savefig('fig1_method.png', dpi=300, bbox_inches='tight')\n",
        encoding="utf-8",
    )
    proc = _run_cli(str(tpl_png), "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PASS"
    assert payload["blocking_issues"] == []
    # Source extension (.py -> plot) must override filename token ("fig1_method")
    assert payload["kind"] == "plot"
    assert payload["metrics"]["width"] < 1000

    # Template file itself must pass as --source with zero blocking defects
    tpl_check = audit.audit_figure(tpl_png, source_path=STYLE_TEMPLATE)
    assert tpl_check["status"] == "PASS"
    assert tpl_check["blocking_issues"] == []

    # 2. Monochrome 1-col 990px plot passes cleanly
    fig, ax = plt.subplots(figsize=(3.3, 2.1), dpi=300)
    ax.plot(x, np.sin(x), color="#000000", lw=1.0)
    ax.plot(x, np.cos(x), color="#333333", ls="--", lw=0.9)
    ax.set_xlabel("Time $t$")
    ax.set_ylabel("Amplitude")
    fig.tight_layout()
    mono_png = tmp_path / "mono_curve.png"
    fig.savefig(mono_png, dpi=300)
    plt.close(fig)
    (tmp_path / "mono_curve.py").write_text(
        "apply_nature_rcparams()\nax.set_xlabel('Time $t$')\nax.set_ylabel('Amplitude')\n",
        encoding="utf-8",
    )
    mono_res = audit.audit_figure(mono_png)
    assert mono_res["status"] == "PASS"
    assert mono_res["blocking_issues"] == []
    assert mono_res["metrics"]["width"] == 990

    # 3. Full-bleed heatmap / density field passes (no pure_white_ratio false failure)
    fig, ax = plt.subplots(figsize=(3.3, 2.3), dpi=300)
    mat = np.outer(np.linspace(0, 1, 32), np.linspace(1, 0, 32))
    ax.imshow(mat, aspect="auto", cmap=style.make_field_cmap("nature_crameri"))
    ax.set_axis_off()
    fig.subplots_adjust(0, 0, 1, 1)
    hm_png = tmp_path / "density_field.png"
    fig.savefig(hm_png, dpi=300)
    plt.close(fig)
    (tmp_path / "density_field.py").write_text(
        "apply_nature_rcparams()\nax.imshow(density_grid, aspect='auto', cmap='viridis')\n",
        encoding="utf-8",
    )
    hm_res = audit.audit_figure(hm_png)
    assert hm_res["status"] == "PASS"
    assert hm_res["blocking_issues"] == []


def test_negative_mutations_font_aspect_dejavu_gray_and_topology(tmp_path: Path) -> None:
    audit = _load_module("audit_figure_taste", AUDIT_SCRIPT)
    img = tmp_path / "panel.png"
    _save_clean_png(img)

    cases = [
        ("tiny_kw", "ax.set_title('Demo', fontsize=6.5)\n", "tiny_font_pt:"),
        ("tiny_rc", "plt.rcParams['font.size'] = 6.0\n", "tiny_font_pt:"),
        ("tiny_update", "plt.rcParams.update({'axes.labelsize': 6.4})\n", "tiny_font_pt:"),
        ("tiny_rc_call", "plt.rc('font', size=6.2)\n", "tiny_font_pt:"),
        ("aspect_auto", "ax.imshow(rgb_crop, aspect='auto')\n", "aspect_mismatch:"),
        ("dejavu_rc", "plt.rcParams['font.sans-serif'] = ['DejaVu Sans']\n", "dejavu_font:"),
        ("dejavu_kw", "ax.set_title('Demo', fontfamily='DejaVu Sans', fontsize=8)\n", "dejavu_font:"),
        ("gray_rc", "plt.rcParams['text.color'] = '#5C6573'\n", "low_contrast_gray_text:"),
        ("topo_missing", "# @topology: Encoder, Bottleneck\nax.set_title('Encoder', fontsize=8)\n", "topology_missing:"),
    ]
    for name, code, expected_prefix in cases:
        src = tmp_path / f"{name}.py"
        src.write_text(code, encoding="utf-8")
        res = audit.audit_figure(img, source_path=src)
        assert res["status"] == "FAIL", f"{name} unexpectedly passed"
        assert any(b.startswith(expected_prefix) for b in res["blocking_issues"]), (name, res["blocking_issues"])

    # Positive (v8.28.20): per-call mpl_nature_style baseline/muted colors in .text()/add_direct_label() PASS
    per_call_ok = tmp_path / "per_call_gray_ok.py"
    per_call_ok.write_text(
        "ax.text(0.5, 0.5, 'Baseline', color='#7A828A', fontsize=8)\n"
        "add_direct_label(ax, 1.0, 0.2, 'Muted', color='#A0A8B0', fontsize=8)\n",
        encoding="utf-8",
    )
    ok_gray = audit.audit_figure(img, source_path=per_call_ok)
    assert ok_gray["status"] == "PASS", ok_gray["blocking_issues"]

    # TeX negative mutations: \tiny, \fontsize{6}, #64748B, missing % @topology stage
    tex_bad = tmp_path / "diagram.tex"
    tex_bad.write_text(
        "% @topology: Encoder, Decoder\n"
        "\\definecolor{sub}{HTML}{64748B}\n"
        "\\node[font=\\tiny] (e) at (0,0) {Encoder};\n",
        encoding="utf-8",
    )
    tex_res = audit.audit_figure(img, source_path=tex_bad)
    assert tex_res["kind"] == "diagram"
    assert tex_res["status"] == "FAIL"
    assert any(b.startswith("tiny_font_pt:") for b in tex_res["blocking_issues"])
    assert any(b.startswith("topology_missing:") and "Decoder" in b for b in tex_res["blocking_issues"])

    tex_fs = tmp_path / "diagram_fs.tex"
    tex_fs.write_text("\\node[font=\\fontsize{6.2}{7.2}\\selectfont] at (0,0) {Encoder};\n", encoding="utf-8")
    tex_fs_res = audit.audit_figure(img, source_path=tex_fs)
    assert any(b.startswith("tiny_font_pt:") for b in tex_fs_res["blocking_issues"])


def test_ascii_math_leaks_are_blocking_while_latex_math_passes(tmp_path: Path) -> None:
    audit = _load_module("audit_figure_taste", AUDIT_SCRIPT)
    img = tmp_path / "math_check.png"
    _save_clean_png(img)

    for idx, bad_label in enumerate(("Err <= 0.05", "Acc >= 0.9", "k != 0", "Encoder -> Decoder", "R^2 = 0.94", "State h_t", "z_hat error")):
        src = tmp_path / f"bad_math_{idx}.py"
        src.write_text(f"ax.set_title({bad_label!r}, fontsize=8)\n", encoding="utf-8")
        res = audit.audit_figure(img, source_path=src)
        assert res["status"] == "FAIL", bad_label
        assert any(b.startswith("ascii_math:") for b in res["blocking_issues"]), (bad_label, res["blocking_issues"])

    good_src = tmp_path / "good_math.py"
    good_src.write_text(
        "ax.set_title(r'Model_A ($R^2 \\ge 0.90$, $h_t \\to h_{t+1}$)', fontsize=8)\n"
        "ax.set_xlabel(r'Error ($\\Delta x \\le 10^{-3}$)', fontsize=8)\n"
        "ax.set_ylabel('Local K-1 Score', fontsize=8)\n",
        encoding="utf-8",
    )
    good_res = audit.audit_figure(img, source_path=good_src)
    assert good_res["status"] == "PASS", good_res["blocking_issues"]
    assert good_res["metrics"]["ascii_math_violations"] == 0


def test_non_font_geometry_keys_and_scoped_py_consts_no_false_positives(tmp_path: Path) -> None:
    audit = _load_module("audit_figure_taste", AUDIT_SCRIPT)
    img = tmp_path / "scoped.png"
    _save_clean_png(img)

    # 1. Tick & marker geometry sizes < 7.0 must NEVER trigger tiny_font_pt
    geom_src = tmp_path / "geom_keys.py"
    geom_src.write_text(
        "plt.rcParams['xtick.major.size'] = 2.4\n"
        "plt.rcParams['ytick.major.size'] = 2.4\n"
        "plt.rcParams['lines.markersize'] = 2.6\n"
        "plt.rcParams.update({'xtick.major.size': 2.4, 'lines.markersize': 2.6, 'font.size': 7.6})\n"
        "ax.plot(x, y, markersize=2.6)\n"
        "ax.tick_params(length=2.4, labelsize=7.5)\n",
        encoding="utf-8",
    )
    geom_res = audit.audit_figure(img, source_path=geom_src)
    assert geom_res["status"] == "PASS", geom_res["blocking_issues"]
    assert audit._is_font_size_rc_key("font.size") is True
    assert audit._is_font_size_rc_key("xtick.labelsize") is True
    assert audit._is_font_size_rc_key("xtick.major.size") is False
    assert audit._is_font_size_rc_key("lines.markersize") is False

    # 2. Scope isolation: helper-local `FONT_PT = 4.0` must NOT pollute module-level `FONT_PT = 8.0`
    scoped_code = (
        "FONT_PT = 8.0\n"
        "def _unrelated_helper():\n"
        "    FONT_PT = 4.0\n"
        "    return FONT_PT\n"
        "def _shadowed_default(FONT_PT=8.0):\n"
        "    ax.set_xlabel('Shadowed', fontsize=FONT_PT)\n"
        "ax.set_title('Module Level', fontsize=FONT_PT)\n"
    )
    assert audit._build_py_const_map(ast.parse(scoped_code)) == {"FONT_PT": 8.0}
    scoped_src = tmp_path / "scoped_ok.py"
    scoped_src.write_text(scoped_code, encoding="utf-8")
    assert audit.audit_figure(img, source_path=scoped_src)["status"] == "PASS"

    # 3. Real local tiny font inside a function MUST still be caught
    local_bad = tmp_path / "scoped_bad.py"
    local_bad.write_text(
        "FONT_PT = 8.0\n"
        "def draw_bad():\n"
        "    FONT_PT = 5.5\n"
        "    ax.set_title('Too Small', fontsize=FONT_PT)\n",
        encoding="utf-8",
    )
    bad_res = audit.audit_figure(img, source_path=local_bad)
    assert bad_res["status"] == "FAIL"
    assert any(b.startswith("tiny_font_pt:") for b in bad_res["blocking_issues"])


def test_edge_clipping_blank_canvas_and_coincident_overlap(tmp_path: Path) -> None:
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    audit = _load_module("audit_figure_taste", AUDIT_SCRIPT)

    # 1. Dark foreground touching PNG right edge on white canvas -> edge_clip blocking failure
    clipped = tmp_path / "clipped.png"
    im = Image.new("RGB", (800, 400), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([785, 160, 799, 220], fill=(0, 0, 0))
    im.save(clipped)
    clip_res = audit.audit_figure(clipped)
    assert clip_res["status"] == "FAIL"
    assert any(b.startswith("edge_clip:") and "right" in b for b in clip_res["blocking_issues"])

    # 2. Blank canvas -> blank_canvas blocking failure
    blank = tmp_path / "blank.png"
    Image.new("RGB", (800, 400), (255, 255, 255)).save(blank)
    blank_res = audit.audit_figure(blank)
    assert blank_res["status"] == "FAIL"
    assert any(b.startswith("blank_canvas:") for b in blank_res["blocking_issues"])

    # 3. Coincident text placements in .py and .tex -> overlap blocking failure
    clean = tmp_path / "clean.png"
    _save_clean_png(clean)

    py_ov = tmp_path / "py_ov.py"
    py_ov.write_text("ax.text(0.5, 0.5, 'Alpha', fontsize=8)\nax.text(0.5, 0.5, 'Beta', fontsize=8)\n", encoding="utf-8")
    assert any(b.startswith("overlap:") for b in audit.audit_figure(clean, source_path=py_ov)["blocking_issues"])

    tex_ov = tmp_path / "tex_ov.tex"
    tex_ov.write_text("\\node at (2, 1) {Alpha};\n\\node at (2.05, 1.02) {Beta};\n", encoding="utf-8")
    assert any(b.startswith("overlap:") for b in audit.audit_figure(clean, source_path=tex_ov)["blocking_issues"])

    # 4. CLI exit 1 with --topology-spec and --json on missing stage
    cli_fail = _run_cli(str(clean), "--source", str(tex_ov), "--kind", "diagram", "--topology-spec", "Alpha,MissingStage", "--json")
    assert cli_fail.returncode == 1
    out = json.loads(cli_fail.stdout)
    assert out["status"] == "FAIL"
    assert any("MissingStage" in b for b in out["blocking_issues"])
