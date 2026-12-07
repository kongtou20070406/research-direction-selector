"""v7.11.0 tests: AI-first tool belt, zero-command conversation contract, and automatic brief paper pulse."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(rel: str, name: str):
    path = ROOT / rel
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


rds_cli = _load("scripts/rds_cli.py", "v711_rds_cli")
rds_status = _load("scripts/rds_status.py", "v711_rds_status")
experience_brief = _load("scripts/experience_brief.py", "v711_experience_brief")
skill_router = _load("scripts/skill_router.py", "v711_skill_router")


def _make_paper_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    proj = tmp_path / "ai_first_proj"
    paper = proj / "paper"
    sec = paper / "sections"
    sec.mkdir(parents=True)
    (proj / ".agents").mkdir()
    (proj / ".agents/brief.json").write_text(
        json.dumps({"name": "ai_first_proj", "mode": "paper"}),
        encoding="utf-8",
    )
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")
    (paper / "main.tex").write_text(
        "\\documentclass{article}\n\\title{Clean}\n\\begin{document}\n\\input{sections/intro}\n\\end{document}\n",
        encoding="utf-8",
    )
    intro = sec / "intro.tex"
    intro.write_text(
        "\\section{Intro}\nOur model reaches 0.7520 accuracy \\cite{a2025}.\n"
        "\\begin{tabular}{lc}\nOurs & 0.7520 \\\\\n\\end{tabular}\n",
        encoding="utf-8",
    )
    return proj, paper, intro


def test_rds_status_ai_compact_defects_and_requires_human_matrix(tmp_path, capsys):
    proj, paper, _ = _make_paper_project(tmp_path)

    # 1. Blocking paper_gate_report -> requires_human=False (AI fixes silently) + top_defects extracted
    (paper / "paper_gate_report.md").write_text(
        "# Paper Gate Report\nerrors 2 | sorry 0 | warnings 1\n"
        "- **ERROR** `sections/intro.tex:12`: undefined citation `missing2025`\n"
        "- **ERROR** `sections/intro.tex:18`: overfull hbox 14.2pt\n",
        encoding="utf-8",
    )
    assert rds_cli.main(["status", str(proj), "--ai"]) == 0
    raw = capsys.readouterr().out
    assert len(raw.encode("utf-8")) < 2048
    ai_st = json.loads(raw)
    assert ai_st["runner"]
    assert ai_st["next"]["requires_human"] is False
    assert ai_st["next"]["command"] == "rds gate --fix --compile"
    assert len(ai_st["top_defects"]) == 2
    assert "missing2025" in ai_st["top_defects"][0]

    # 2. Clear gate errors + add Gate 2 [EVIDENCE] blocker -> requires_human=True + blocker surfaced
    (paper / "paper_gate_report.md").write_text("# Paper Gate Report\nerrors 0 | sorry 0 | warnings 0\n", encoding="utf-8")
    rev_dir = paper / ".gate_cache" / "rds_runs" / "review_20261207_110000"
    rev_dir.mkdir(parents=True)
    (rev_dir / "panel_summary.json").write_text(
        json.dumps({
            "stop_signal": {"round_number": 1, "ready_to_freeze": False},
            "triage": {
                "recommended_gate": "return_to_experiment_loop",
                "evidence_blockers": [{"severity": "major", "kind": "missing_evidence", "location": "§5", "issue": "Add 3-seed control baseline"}],
                "story_prose_blockers": [],
            },
            "reviews": [{"ok": True, "persona": "calibrated", "score_6": 3}],
        }),
        encoding="utf-8",
    )
    assert rds_cli.main(["status", str(proj), "--ai"]) == 0
    ai_ev = json.loads(capsys.readouterr().out)
    assert ai_ev["next"]["requires_human"] is True
    assert ai_ev["next"]["human_prompt"]
    assert any("3-seed control baseline" in d for d in ai_ev["top_defects"])


def test_rds_polish_check_single_call_pass_and_drift_block(tmp_path, capsys):
    proj, _, intro = _make_paper_project(tmp_path)
    assert rds_cli.main(["polish-start", str(proj)]) == 0
    capsys.readouterr()

    # Valid prose rounding (`0.7520 -> 75%`) passes fact lock + supports --compare --dry-run in 1 call
    intro.write_text(
        "\\section{Intro}\nOur model reaches 75\\% accuracy \\cite{a2025}.\n"
        "\\begin{tabular}{lc}\nOurs & 0.7520 \\\\\n\\end{tabular}\n",
        encoding="utf-8",
    )
    assert rds_cli.main(["polish-check", str(proj), "--compare", "--dry-run", "--json"]) == 0
    # First stdout object may be compare dry-run JSON followed by polish-check JSON
    out_txt = capsys.readouterr().out
    assert '"fact_lock_ok": true' in out_txt
    assert '"dry_run": true' in out_txt

    # Accidental table mutation -> exit 1, fact_lock_ok=False, requires_human=False (AI fixes silently)
    intro.write_text(
        "\\section{Intro}\nOur model reaches 75\\% accuracy \\cite{a2025}.\n"
        "\\begin{tabular}{lc}\nOurs & 0.9100 \\\\\n\\end{tabular}\n",
        encoding="utf-8",
    )
    assert rds_cli.main(["polish-check", str(proj), "--json"]) == 1
    bad = json.loads(capsys.readouterr().out)
    assert bad["fact_lock_ok"] is False
    assert bad["requires_human"] is False
    assert any("TABLE_ROW_CHANGED" in e for e in bad["errors"])


def test_experience_brief_injects_paper_pulse_only_when_paper_exists_and_router_adds_silent_tool_belt(tmp_path):
    # 1. Paper project -> brief automatically includes 1-line AI-first paper pulse
    proj, _, _ = _make_paper_project(tmp_path)
    assert rds_cli.main(["polish-start", str(proj)]) == 0
    brief_paper = experience_brief.build("帮我顺一下引言", proj)
    assert "论文门禁：" in brief_paper
    assert "polish_snapshot" in brief_paper
    assert "勿让研究者敲命令" in brief_paper

    # 2. Pure probe project without paper -> zero paper-gate clutter in brief
    probe = tmp_path / "pure_probe"
    (probe / ".agents").mkdir(parents=True)
    (probe / ".agents/brief.json").write_text(json.dumps({"name": "pure_probe", "mode": "probe"}), encoding="utf-8")
    brief_probe = experience_brief.build("先写一个最小反例", probe)
    assert "论文门禁：" not in brief_probe

    # 3. Skill router injects runnable AI tool-belt line & keeps PLAIN_STYLE_NOTE last on non-manuscript skills
    trig = skill_router.load_triggers([ROOT / "skills"])
    msg_paper = skill_router.message(skill_router.route("帮我润色摘要", trig))
    assert "AI tool belt (run silently; never ask the researcher to type commands):" in msg_paper
    assert "polish-check" in msg_paper
    msg_rg = skill_router.message(skill_router.route("帮我跑个实验试试这个想法", trig))
    assert "AI tool belt (run silently; never ask the researcher to type commands):" in msg_rg
    assert msg_rg.splitlines()[-1] == skill_router.PLAIN_STYLE_NOTE
