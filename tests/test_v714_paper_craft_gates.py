"""v7.14.4 tests: bilingual narrative craft gates, milestone visibility, and Gate 1-3 mechanical interlocks."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "skills" / "paper-write" / "scripts"
PAPER_GATE = SCRIPTS_DIR / "paper_gate.py"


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


rds_cli = _load("scripts/rds_cli.py", "v7144_rds_cli")
rds_status = _load("scripts/rds_status.py", "v7144_rds_status")
clarity = _load("skills/paper-write/scripts/check_sentence_clarity.py", "v7144_clarity")
pgc = _load("skills/paper-write/scripts/paper_gate_checks.py", "v7144_pgc")
pnc = _load("skills/paper-write/scripts/paper_narrative_checks.py", "v7144_pnc")
rp = _load("skills/paper-write/scripts/review_panel.py", "v7144_rp")


def test_narrative_craft_en_and_zh_catches_v20_defects_and_blocks_freeze(tmp_path: Path) -> None:
    # Bad English draft combining every V20 failure mode
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\title{Beyond Standard World Models}\n\\begin{document}\n\\end{document}\n",
        encoding="utf-8",
    )
    bad_en = pgc.Src(
        path=tmp_path / "00_abstract.tex",
        scope="abstract",
        text=(
            "\\begin{abstract}\n"
            "Our method reaches 0.8142 (95\\% CI [0.8091, 0.8193]) with p < 0.001 "
            "(unlike prior baselines (which fail under noise)) (note that this only holds locally) "
            "(extra note one) (extra note two).\n"
            "It succeeds on 95% of runs.\n"
            "\\end{abstract}\n"
        ),
    )
    bad_intro = pgc.Src(
        path=tmp_path / "01_intro.tex",
        scope="body",
        text=(
            "\\section{Introduction}\n"
            "Our main contributions are threefold:\n"
            "\\begin{itemize}\n"
            "\\item \\textbf{Diagnosis.} While standard MLP already drives most of the gain, our model adds a small fix. "
            "It reaches 0.7123 with 95\\% CI [0.70, 0.72]. It also includes a third sentence here.\n"
            "\\item \\textbf{Method.} A short second bullet.\n"
            "\\item \\textbf{Experiments.} A short third bullet.\n"
            "\\item \\textbf{Boundaries.} A fourth drawer.\n"
            "\\end{itemize}\n"
            "\\section{Method}\n"
            "Let $x_t$ be the latent state vector at step $t$.\n"
            "\\section{Limitations}\n"
            + ("This scope caveat explains one narrow boundary condition in our evaluation. " * 40)
            + "\n"
        ),
    )

    rep_draft = pgc.Report()
    pnc.check_narrative_craft([bad_en, bad_intro], {"main_tex": "main.tex"}, tmp_path, rep_draft, strict_freeze=False)
    assert rep_draft.errors == []
    warn_joined = "\n".join(rep_draft.warnings)
    for expected_tag in (
        "title-guardrail", "unescaped-percent", "narr-abs-ci", "narr-4dec",
        "narr-nested-brackets", "narr-paren-bomb", "story-contrib-count",
        "story-toc-header", "story-defensive-contrib", "story-contrib-bloat",
        "spine-math-first", "limitations-bloat", "disclaim-story-hedge",
    ):
        assert expected_tag in warn_joined, f"missing {expected_tag} in warnings:\n{warn_joined}"

    rep_freeze = pgc.Report()
    pnc.check_narrative_craft([bad_en, bad_intro], {"main_tex": "main.tex"}, tmp_path, rep_freeze, strict_freeze=True)
    err_joined = "\n".join(rep_freeze.errors)
    for hard_tag in ("unescaped-percent", "narr-abs-ci", "narr-4dec", "narr-nested-brackets", "narr-paren-bomb", "story-defensive-contrib", "story-contrib-bloat"):
        assert hard_tag in err_joined, f"expected {hard_tag} as freeze error:\n{err_joined}"

    # Bad Chinese draft: 4-decimal + CI + nested CJK parens + TOC label + >2 sentences
    bad_zh = pgc.Src(
        path=tmp_path / "01_intro_zh.tex",
        scope="body",
        text=(
            "\\begin{abstract}\n"
            "我们的方法在测试集上达到 0.8142（置信区间 [0.80, 0.82]）（且对比基线（在噪声下失效）提升明显）。\n"
            "\\end{abstract}\n"
            "\\section{引言}\n"
            "本文的主要贡献如下：\n"
            "\\begin{itemize}\n"
            "\\item \\textbf{诊断。}虽然简单基线已足够覆盖大部分场景，但我们提出改进。第一句说明现象。第二句补充细节。第三句继续展开。\n"
            "\\end{itemize}\n"
        ),
    )
    rep_zh = pgc.Report()
    pnc.check_narrative_craft([bad_zh], {}, tmp_path, rep_zh, strict_freeze=True)
    zh_errs = "\n".join(rep_zh.errors)
    zh_warns = "\n".join(rep_zh.warnings)
    assert "narr-abs-ci" in zh_errs and "narr-4dec" in zh_errs and "narr-nested-brackets" in zh_errs
    assert "story-defensive-contrib" in zh_errs and "story-contrib-bloat" in zh_errs
    assert "story-toc-header" in zh_warns


def test_narrative_craft_zero_false_positives_on_clean_best_paper_style(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\title{Shared Drift and One-Step Calibration in World Models}\n\\begin{document}\n\\end{document}\n",
        encoding="utf-8",
    )
    clean_abs = pgc.Src(
        path=tmp_path / "00_abstract.tex",
        scope="abstract",
        text=(
            "\\begin{abstract}\n"
            "Learned rollout models drift over multi-week horizons as per-step offsets compound. "
            "Subtracting the zero-residual offset anchors every equilibrium state and cuts 128-day error by 44\\% "
            "over strong recurrent baselines at 4x lower runtime on A100 GPUs.\n"
            "\\end{abstract}\n"
        ),
    )
    clean_body = pgc.Src(
        path=tmp_path / "01_intro.tex",
        scope="body",
        text=(
            "\\section{Introduction}\n"
            "We consider two defining properties of stable rollouts:\n"
            "\\begin{itemize}\n"
            "\\item \\textbf{Fixed points.} Zero-residual states remain invariant across rollout steps.\n"
            "\\item \\textbf{Bounded drift.} Small perturbations contract rather than compound.\n"
            "\\end{itemize}\n"
            "Our main contributions are:\n"
            "\\begin{itemize}\n"
            "\\item \\textbf{Zero-residual bias drives long-horizon drift.} Controlled ablations show removing the bias eliminates runaway error (Section~\\ref{sec:exp}).\n"
            "\\item \\textbf{One-step calibration restores action ranking.} Across five environments, calibrated rollouts raise ranking accuracy by 18\\% (Table~\\ref{tab:main}).\n"
            "\\end{itemize}\n"
            "\\section{Method}\n"
            "Removing equilibrium drift requires each update to vanish whenever the input residual is zero.\n"
            "\\begin{equation}\nh_{k+1} = h_k + \\gamma (g(h_k, r_k) - g(h_k, 0))\n\\end{equation}\n"
            "\\section{Limitations}\n"
            "Our evaluation covers continuous control tasks with known action spaces.\n"
        ),
    )
    rep = pgc.Report()
    pnc.check_narrative_craft([clean_abs, clean_body], {"main_tex": "main.tex"}, tmp_path, rep, strict_freeze=True)
    assert rep.errors == [], rep.errors
    assert rep.warnings == [], rep.warnings


def test_clarity_escalates_zh_literal_translationese_in_submission_mode() -> None:
    zh_bad = (
        "我们学得全局表征（global representation）与局部特征（local feature）。\n\n"
        "在多步滚动环境下通过引入残差门控以实现误差的持续的稳定的明显的抑制。\n"
    )
    draft = clarity._audit_text(Path("zh.tex"), zh_bad, submission_mode=False)
    assert not draft["violations"]
    assert len(draft["advisories"]) >= 2

    freeze = clarity._audit_text(Path("zh.tex"), zh_bad, submission_mode=True)
    reasons = [r for v in freeze["violations"] for r in v["reasons"]]
    assert any(r.startswith("translationese=") for r in reasons)
    assert any(r.startswith("zh_en_echo=") for r in reasons)
    assert any(r == "nested_zh_chain" for r in reasons)
    assert any(r.startswith("stacked_de=") for r in reasons)


def test_milestone_surfaces_both_en_zh_summaries_warnings_and_pitch_status(tmp_path: Path) -> None:
    latex = tmp_path / "latex"
    (latex / "sections_en").mkdir(parents=True)
    (latex / "sections_zh").mkdir(parents=True)
    (latex / "main_en.tex").write_text(
        "\\documentclass{article}\n\\title{Beyond Drift}\n\\begin{document}\n\\input{sections_en/00_abstract}\n\\end{document}\n",
        encoding="utf-8",
    )
    (latex / "sections_en/00_abstract.tex").write_text(
        "\\begin{abstract}\nOur method cuts rollout error by 44\\% with score 0.8142.\n\\end{abstract}\n",
        encoding="utf-8",
    )
    (latex / "sections_zh/00_abstract.tex").write_text(
        "\\begin{abstract}\n我们学得动态参数以降低滚动误差 44\\%，得分为 0.8142。\n\\end{abstract}\n",
        encoding="utf-8",
    )
    (latex / "paper_gate.json").write_text(
        json.dumps({"main_tex": "main_en.tex", "sections": [{"path": "sections_en/00_abstract.tex", "scope": "abstract"}]}),
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(tmp_path), "--milestone", "--no-compile"],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "[WARN] gate1_pitch: missing" in proc.stdout
    assert "title-guardrail" in proc.stdout and "narr-4dec" in proc.stdout
    assert "[sections_en]" in proc.stdout and "[sections_zh]" in proc.stdout
    assert "Advisory [ZH]" in proc.stdout


def test_gate_interlocks_pitch_image_and_status_checklist(tmp_path: Path, capsys) -> None:
    proj = tmp_path / "paper_proj"
    paper = proj / "paper"
    sec = paper / "sections"
    sec.mkdir(parents=True)
    (proj / ".agents").mkdir()
    (proj / ".agents/brief.json").write_text(json.dumps({"name": "paper_proj", "mode": "paper"}), encoding="utf-8")
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")
    (paper / "main.tex").write_text(
        "\\documentclass{article}\n\\title{Clean Title}\n\\begin{document}\n\\begin{abstract}\nClean abstract.\n\\end{abstract}\n\\section{Introduction}\nClean intro.\n\\end{document}\n",
        encoding="utf-8",
    )
    fig1 = paper / "fig1.png"
    fig1.write_bytes(b"\x89PNG\r\n\x1a\n")

    # 1. rds pitch --image wires figure into dry-run plan and render_pitch_md includes 5-sentence check
    assert rds_cli.main(["pitch", str(proj), "--image", str(fig1), "--dry-run"]) == 0
    pitch_plan = json.loads(capsys.readouterr().out)
    assert pitch_plan["image"] == str(fig1.resolve())
    md = rp.render_pitch_md({
        "venue": "ICML", "target": "main.tex", "manuscript_sha": "abc123", "model": "m",
        "image": str(fig1), "pitch": {"plain_essence": "E", "core_bet": "B", "ready_to_draft": True, "exhibit_gaps": []},
    })
    assert "5-Sentence Plain-Language Check" in md and str(fig1) in md

    # 2. Gate 2 `rds review` blocks when Gate 1 pitch_summary.json is missing (unless --skip-pitch)
    rc_no_pitch = rds_cli.main(["review", str(proj)])
    err_txt = capsys.readouterr().err
    assert rc_no_pitch == 2 and "GATE 1 REQUIRED" in err_txt

    # 3. Real paper_gate_report.md `## ERROR` bullets are extracted into rds status --ai top_defects,
    #    and checklist stays compact (<2KB) while explicitly marking g1_pitch=missing even when g2 exists
    (paper / "paper_gate_report.md").write_text(
        "# paper_gate  paper  2026-12-07 21:00\nerrors 1 | sorry 0 | warnings 0\n\n## ERROR\n- narr-4dec  00_abstract.tex:3: 4+ decimal number '0.8142'\n",
        encoding="utf-8",
    )
    rev_dir = paper / ".gate_cache" / "rds_runs" / "review_20261207_210000"
    rev_dir.mkdir(parents=True)
    (rev_dir / "panel_summary.json").write_text(
        json.dumps({
            "stop_signal": {"round_number": 1, "ready_to_freeze": False},
            "triage": {
                "recommended_gate": "return_to_experiment_loop",
                "evidence_blockers": [{"severity": "major", "kind": "missing_evidence", "location": "Table 1", "issue": "Need matched-FLOPs control"}],
                "story_prose_blockers": [],
            },
            "reviews": [{"ok": True, "persona": "calibrated", "score_6": 3}],
        }),
        encoding="utf-8",
    )
    assert rds_cli.main(["status", str(proj), "--ai"]) == 0
    raw_ai = capsys.readouterr().out
    assert len(raw_ai.encode("utf-8")) < 2048
    st_ai = json.loads(raw_ai)
    assert st_ai["checklist"]["g1_pitch"] == "missing"
    assert st_ai["checklist"]["gate"] == "err"
    assert st_ai["checklist"]["g2_review"] == "evidence_blocked"
    assert any("narr-4dec" in d for d in st_ai["top_defects"])

    brief_lns = rds_status.brief_paper_lines(proj, prompt="帮我改论文摘要")
    assert brief_lns and "G1=MISSING" in brief_lns[0]

    # 4. `rds polish-start` blocks when Gate 2 has open [EVIDENCE] blockers, passes with explicit override
    assert rds_cli.main(["polish-start", str(proj)]) == 2
    assert "GATE 2 BLOCK" in capsys.readouterr().err
    assert rds_cli.main(["polish-start", str(proj), "--allow-with-evidence-blockers"]) == 0
    capsys.readouterr()

    # 5. Writing a failing Gate 1 pitch (ready_to_draft=False + exhibit_gaps) still blocks Gate 2
    p_dir = paper / ".gate_cache" / "rds_runs" / "pitch_20261207_210100"
    p_dir.mkdir(parents=True)
    (p_dir / "pitch_summary.json").write_text(
        json.dumps({"pitch": {"ready_to_draft": False, "exhibit_gaps": ["Missing Fig 1 control"]}}),
        encoding="utf-8",
    )
    assert rds_cli.main(["review", str(proj)]) == 2
    assert "GATE 1 OPEN" in capsys.readouterr().err
