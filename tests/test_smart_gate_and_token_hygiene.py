"""Regression tests for programmatic gate auto-fixes, milestone runner, SVG collision geometry, and token hygiene."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from scripts import experience_brief, skill_router

ROOT = Path(__file__).resolve().parents[1]
PAPER_GATE = ROOT / "skills" / "paper-write" / "scripts" / "paper_gate.py"
FIG_AUDIT = ROOT / "skills" / "paper-figure-craft" / "scripts" / "audit_figure_taste.py"


def test_paper_gate_autofixes_invisible_chars_and_float_h_spec(tmp_path: Path) -> None:
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\n\\input{intro}\n\\end{document}\n", encoding="utf-8")
    intro = paper / "intro.tex"
    intro.write_text("Clean\u200b word.\n\\begin{table}[H]\n\\caption{Demo}\n\\end{table}\n", encoding="utf-8")
    (paper / "paper_gate.json").write_text(
        json.dumps({"main_tex": "main.tex", "sections": [{"path": "intro.tex", "scope": "body"}]}),
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(paper), "--fix"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PAPER_GATE_AUTOFIX_APPLIED  edits=2" in proc.stdout
    fixed = intro.read_text(encoding="utf-8")
    assert "\u200b" not in fixed
    assert "Clean word." in fixed
    assert "\\begin{table}[tp]" in fixed


def test_paper_gate_overfull_hbox_reports_exact_tex_file_and_line(tmp_path: Path) -> None:
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\n\\input{04_experiments}\n\\end{document}\n", encoding="utf-8")
    (paper / "04_experiments.tex").write_text("Wide table text.\n", encoding="utf-8")
    (paper / "main.log").write_text(
        "(./main.tex (./sections_en/04_experiments.tex\n"
        "Overfull \\hbox (14.2pt too wide) in paragraph at lines 42--45\n"
        "[]\\OT1/cmr/m/n/10 wide ...\n"
        "))\n",
        encoding="utf-8",
    )
    (paper / "paper_gate.json").write_text(
        json.dumps({"main_tex": "main.tex", "venue": "icml", "sections": [{"path": "04_experiments.tex", "scope": "body"}]}),
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(paper), "--layout-check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 1
    assert "04_experiments.tex:L42-45 (main.log): Overfull \\hbox (14.2pt too wide)" in proc.stdout


def test_paper_gate_milestone_single_command_pipeline(tmp_path: Path) -> None:
    latex_dir = tmp_path / "latex"
    latex_dir.mkdir()
    (latex_dir / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\n\\input{01_intro}\n\\end{document}\n", encoding="utf-8")
    sec = latex_dir / "01_intro.tex"
    sec.write_text(
        "\\section{Introduction}\n"
        "Recurrent dynamics reduce trajectory drift under contact shifts.\n"
        "\\begin{figure}[!H]\n\\caption{Overview.}\n\\end{figure}\n",
        encoding="utf-8",
    )
    (latex_dir / "paper_gate.json").write_text(
        json.dumps({"main_tex": "main.tex", "sections": [{"path": "01_intro.tex", "scope": "body"}]}),
        encoding="utf-8",
    )

    # Pass PAPER_ROOT (parent of latex/) -- milestone resolves latex/paper_gate.json, auto-fixes [!H], and runs clarity
    ok_proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(tmp_path), "--milestone", "--no-compile", "--fix"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert ok_proc.returncode == 0, ok_proc.stdout + ok_proc.stderr
    assert "MILESTONE PASS" in ok_proc.stdout
    assert "\\begin{figure}[tp]" in sec.read_text(encoding="utf-8")

    # Introduce a clarity violation (AI-slop word "delve") -> milestone catches it in the same single command
    sec.write_text("\\section{Introduction}\nWe delve into recurrent dynamics.\n", encoding="utf-8")
    bad_proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(tmp_path), "--milestone", "--no-compile"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert bad_proc.returncode == 1
    assert "MILESTONE FAILED" in bad_proc.stdout
    assert "sentence_clarity" in bad_proc.stdout


def test_audit_figure_taste_catches_svg_label_overlap_and_clipping(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("audit_figure_taste", FIG_AUDIT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    svg_path = tmp_path / "fig1_method.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200">'
        '<rect x="0" y="0" width="400" height="200" fill="#ffffff"/>'
        '<circle cx="80" cy="80" r="15" stroke="#000" fill="none"/>'
        '<text x="100" y="80" font-size="14">Residual Encoder</text>'
        '<text x="108" y="82" font-size="14">Decoder Head</text>'
        '<text x="382" y="50" font-size="14">ClippedRightLabel</text>'
        '<g transform="translate(20, 160)"><text x="0" y="0" font-size="12">LeftPanel</text></g>'
        '<g transform="translate(240, 160)"><text x="0" y="0" font-size="12">RightPanel</text></g>'
        "</svg>",
        encoding="utf-8",
    )

    nodes, svg_stats = mod._extract_source_text_nodes(svg_path)
    direct_issues = mod._detect_svg_geometry_issues(nodes, svg_stats)
    assert len(direct_issues) == 2, direct_issues
    assert any(s.startswith("overlap:") and "Residual Encoder" in s for s in direct_issues)
    assert any(s.startswith("clip:") and "ClippedRightLabel" in s for s in direct_issues)
    assert not any("LeftPanel" in s or "RightPanel" in s for s in direct_issues)

    try:
        from PIL import Image, ImageDraw
        import numpy  # noqa: F401
    except ImportError:
        return

    img_path = tmp_path / "fig1_method.png"
    im = Image.new("RGB", (800, 300), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([40, 40, 760, 260], outline=(0, 0, 0), width=3)
    draw.line([60, 150, 740, 150], fill=(213, 94, 0), width=4)
    im.save(img_path)

    res = mod.audit_figure(img_path, source_path=svg_path, figure_kind="diagram")
    assert res["metrics"]["geometry_issues"] == 2

    py_bad = tmp_path / "bad_fig.py"
    py_bad.write_text(
        "ax.imshow(crop, aspect='auto')\n"
        "ax.set_title('Local K-1', fontsize=5.5, color='lightgray')\n"
        "ax.text(0, 0, 'Branch Gate')\n",
        encoding="utf-8",
    )
    nodes_py, _ = mod._extract_source_text_nodes(py_bad)
    src_issues = mod._detect_source_quality_issues(py_bad, nodes_py, topology_stages=["Local K-1", "Branch Gate", "ACC"])
    assert any("aspect_mismatch" in s for s in src_issues)
    assert any("tiny_font_pt" in s for s in src_issues)
    assert any("low_contrast_gray_text" in s for s in src_issues)
    assert any("topology_missing" in s and "ACC" in s for s in src_issues)
    assert not any("Branch Gate" in s for s in src_issues)

    # Positive & negative checks: Okabe-Ito #D55E00, plain imshow(crop), and heatmap aspect='auto' must NOT falsely trigger
    py_good = tmp_path / "good_fig.py"
    py_good.write_text(
        "# @topology: Encoder, Decoder\n"
        "ax.imshow(crop)\n"
        "ax2.imshow(corr_matrix, aspect='auto', cmap='viridis')\n"
        "ax.set_title('Encoder', fontsize=9, color='#D55E00')\n"
        "ax.annotate('Decoder', xy=(0, 1), color='#cc3311', fontsize=8)\n",
        encoding="utf-8",
    )
    nodes_good, _ = mod._extract_source_text_nodes(py_good)
    assert mod._detect_source_quality_issues(py_good, nodes_good, topology_stages=["Encoder", "Decoder"]) == []

    # Annotate with light gray (#e0e0e0) after xy=(...) tuple MUST be caught
    py_gray = tmp_path / "gray_annot.py"
    py_gray.write_text(
        "ax.annotate('Note', xy=(0, 1), color='#e0e0e0', fontsize=9)\n",
        encoding="utf-8",
    )
    assert any("low_contrast_gray_text" in s for s in mod._detect_source_quality_issues(py_gray, []))

    # TikZ node with `at (x,y)` must extract node labels cleanly
    tikz = tmp_path / "arch.tex"
    tikz.write_text(
        "\\node[box] (enc) at (0,0) {Encoder};\n"
        "\\node[box] (dec) at (3,0) {Decoder};\n",
        encoding="utf-8",
    )
    tikz_nodes, _ = mod._extract_source_text_nodes(tikz)
    assert [n["text"] for n in tikz_nodes] == ["Encoder", "Decoder"]
    assert mod._detect_source_quality_issues(tikz, tikz_nodes, topology_stages=["Encoder", "Decoder"]) == []

    # Sibling source auto-discovery + inline `# @topology:` + hard CLI exit 1 on missing stage / <7pt font
    auto_png = tmp_path / "auto_fig.png"
    im.save(auto_png)
    (tmp_path / "auto_fig.py").write_text(
        "# @topology: StageA, StageB\n"
        "ax.set_title('StageA', fontsize=9, color='#D55E00')\n",
        encoding="utf-8",
    )
    auto_res = mod.audit_figure(auto_png)
    assert auto_res["source"] == str(tmp_path / "auto_fig.py")
    assert auto_res["grade"] == "REJECT"
    assert any("topology_missing" in b and "StageB" in b for b in auto_res["blocking_issues"])
    cli_fail = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(FIG_AUDIT), str(auto_png)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert cli_fail.returncode == 1 and "StageB" in cli_fail.stdout


def test_experience_brief_strips_file_paths_and_skips_superseded_decisions(tmp_path: Path) -> None:
    (tmp_path / "DECISIONS.md").write_text(
        "| 日期 | 研究者原话 | 含义 |\n"
        "|---|---|---|\n"
        "| 2026-11-19 | 检查 /D:/workspace/demo_repo/DECISIONS.md 停训 | 暂停旧卡 004 |\n"
        "| 2026-11-24 | 旧分工 | [已取代] 旧版引擎分工 |\n"
        "| 2026-12-02 | 新分工 | 现行有效引擎分工 |\n",
        encoding="utf-8",
    )
    cfg = {"file": "DECISIONS.md", "recent": 0, "match": 2}
    tok = experience_brief._knowledge()._tokens
    assert experience_brief._decision_rows(cfg, tmp_path, tok("/D:/workspace/demo_repo/DECISIONS.md")) == []
    hits = experience_brief._decision_rows(cfg, tmp_path, tok("引擎分工"))
    assert len(hits) == 1
    assert "2026-12-02" in hits[0] and "现行有效引擎分工" in hits[0]


def test_watermark_warns_at_250k_and_keeps_tool_steps_silent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "state.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    skill_router.rds_profile.set_cli_profile(None)

    tr = tmp_path / "transcript.jsonl"
    tr.write_bytes(b'{"step_index":1,"type":"PLANNER_RESPONSE","input_tokens":10000,"cache_read_tokens":225000,"output_tokens":500}\n')
    assert skill_router.agy_hook({"conversationId": "c-250k", "transcriptPath": str(tr), "lastUserInput": "继续", "invocationNum": "0"}) == {}

    tr.write_bytes(b'{"step_index":2,"type":"PLANNER_RESPONSE","input_tokens":10000,"cache_read_tokens":245000,"output_tokens":500}\n')
    # Tool execution steps (invocationNum > 0) stay 100% silent to preserve prefix cache alignment
    assert skill_router.agy_hook({"conversationId": "c-250k", "transcriptPath": str(tr), "lastUserInput": "继续", "invocationNum": "1"}) == {}

    out = skill_router.agy_hook({"conversationId": "c-250k", "transcriptPath": str(tr), "lastUserInput": "继续", "invocationNum": "0"})
    assert "250k" in out["injectSteps"][0]["systemMessage"]["systemMessage"]
