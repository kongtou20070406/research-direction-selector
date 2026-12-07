"""Positive, negative mutation, and Best-Paper zero-FP tests for v7.9.0 HITL paper-experiment loop."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLISH_DIFF = ROOT / "skills" / "paper-write" / "scripts" / "polish_diff.py"
PAPER_GATE = ROOT / "skills" / "paper-write" / "scripts" / "paper_gate.py"
REVIEW_PANEL = ROOT / "skills" / "paper-write" / "scripts" / "review_panel.py"
LAYOUT_AUDIT = ROOT / "skills" / "latex-typeset" / "scripts" / "layout_audit.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. Polish-stage fact-lock diff guard (polish_diff.py + paper_gate --polish-diff)
# ---------------------------------------------------------------------------
def test_polish_diff_allows_valid_rounding_and_blocks_fact_drift(tmp_path: Path) -> None:
    pd = _load("polish_diff", POLISH_DIFF)

    old_tex = r"""\documentclass{article}
\begin{document}
\begin{abstract}
Our method reduces rollout error by 0.6214 while trailing the oracle by 0.074 dB and running 3.87x faster~\cite{smith2024,lee2025}.
\end{abstract}
\section{Method}
\begin{equation}
h_{k+1} = h_k + \gamma (g(h_k, r_k) - g(h_k, 0))
\end{equation}
\section{Experiments}
\begin{tabular}{lcc}
\toprule
Model & Error & Speed \\
\midrule
Baseline & 0.412 & 1.0x \\
Ours & 0.156 & 3.87x \\
\bottomrule
\end{tabular}
\section{Limitations}
Our evaluation covers smooth continuous dynamics.
\end{document}
"""

    # Positive: de-stuffing 4-decimal numbers into clean rounded anchors (0.6214 -> 62%, 0.074 -> 0.07, 3.87 -> 4) passes!
    good_polish = r"""\documentclass{article}
\begin{document}
\begin{abstract}
Our method cuts rollout error by 62\% while staying about 0.07 dB below the oracle at nearly 4x speed~\cite{smith2024,lee2025}.
\end{abstract}
\section{Method}
\begin{equation}
h_{k+1} = h_k + \gamma (g(h_k, r_k) - g(h_k, 0))
\end{equation}
\section{Experiments}
\begin{tabular}{lcc}
\toprule
Model & Error & Speed \\
\midrule
Baseline & 0.412 & 1.0x \\
Ours & 0.156 & 3.87x \\
\bottomrule
\end{tabular}
\section{Limitations}
Our evaluation covers smooth continuous dynamics.
\end{document}
"""
    ok = pd.compare_texts(old_tex, good_polish)
    assert ok["passed"] is True, ok["errors"]
    assert ok["warnings"] == []

    # Negative 1: invented / drifted number in prose fails
    bad_num = good_polish.replace("62\\%", "85\\%")
    r_num = pd.compare_texts(old_tex, bad_num)
    assert not r_num["passed"] and any("PROSE_NEW_UNEXPLAINED_NUM" in e for e in r_num["errors"])

    # Negative 2: altered table cell fails
    bad_tab = good_polish.replace("0.156", "0.112")
    r_tab = pd.compare_texts(old_tex, bad_tab)
    assert not r_tab["passed"] and any("TABLE_ROW_CHANGED" in e for e in r_tab["errors"])

    # Negative 3: altered display equation fails unless allow_math_changes=True
    bad_eq = good_polish.replace(r"\gamma (g(h_k, r_k) - g(h_k, 0))", r"\beta g(h_k, r_k)")
    r_eq = pd.compare_texts(old_tex, bad_eq)
    assert not r_eq["passed"] and any("MATH_CHANGED" in e for e in r_eq["errors"])
    assert pd.compare_texts(old_tex, bad_eq, allow_math_changes=True)["passed"] is True

    # Negative 4: dropped/added citation fails unless allow_cite_changes=True
    bad_cite = good_polish.replace("smith2024,lee2025", "smith2024,extra2026")
    r_cite = pd.compare_texts(old_tex, bad_cite)
    assert not r_cite["passed"] and any("CITE_CHANGED" in e for e in r_cite["errors"])
    assert pd.compare_texts(old_tex, bad_cite, allow_cite_changes=True)["passed"] is True

    # Negative 5: defensive hedge inflation (EN + ZH) + Limitations bloat triggers warnings
    bloated = good_polish.replace(
        "Our evaluation covers smooth continuous dynamics.",
        "Although this works in our tested setting, we acknowledge that it may not generalize, "
        "to some extent this does not imply universal validity, 尽管如此，仅在本文设置下我们不声称普遍成立。"
        + (" We note further scope caveats regarding additional environments and sensors." * 12),
    )
    r_bloat = pd.compare_texts(old_tex, bloated)
    assert r_bloat["passed"] is True  # advisory warnings, not word-police exit 1
    assert any("HEDGE_INCREASE" in w for w in r_bloat["warnings"])
    assert any("LIMITATIONS_BLOAT" in w for w in r_bloat["warnings"])

    # End-to-end git integration via paper_gate.py --polish-diff HEAD
    repo = tmp_path / "paper_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
    (repo / "main.tex").write_text(old_tex, encoding="utf-8")
    subprocess.run(["git", "add", "main.tex"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "v1"], cwd=repo, check=True)

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    (repo / "main.tex").write_text(good_polish, encoding="utf-8")
    p_ok = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(repo), "--polish-diff", "HEAD"],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert p_ok.returncode == 0, p_ok.stdout + p_ok.stderr

    (repo / "main.tex").write_text(bad_tab, encoding="utf-8")
    p_bad = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(repo), "--polish-diff", "HEAD"],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert p_bad.returncode == 1


# ---------------------------------------------------------------------------
# 2. Gate 1 Pitch Mode (--mode pitch) & Page-1 Excerpting
# ---------------------------------------------------------------------------
def test_review_panel_gate1_pitch_mode_truncates_and_renders_card(tmp_path: Path, capsys, monkeypatch) -> None:
    rp = _load("review_panel", REVIEW_PANEL)
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "none.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    rp.rds_profile._load_cached.cache_clear()

    paper = tmp_path / "main.tex"
    paper.write_text(
        "\\documentclass{article}\n"
        "\\title{Evaluating Action Ranking Under Hidden Physics}\n"
        "\\begin{document}\n"
        "\\begin{abstract}\nUniform drift inflates standard metrics.\n\\end{abstract}\n"
        "\\section{Introduction}\nWe ask whether standard displacement metrics preserve action order.\n"
        "\\begin{figure}[t]\\caption{Figure 1 contrast of uniform drift vs relative action ranking.}\\end{figure}\n"
        "\\section{Experiments}\n" + ("SECRET_BODY_ONLY_MARKER " * 300) + "\n\\end{document}\n",
        encoding="utf-8",
    )
    excerpt = rp.extract_pitch_excerpt(paper.read_text(encoding="utf-8"))
    assert "Evaluating Action Ranking" in excerpt
    assert "Uniform drift inflates" in excerpt
    assert "Figure 1 contrast" in excerpt
    assert "SECRET_BODY_ONLY_MARKER" not in excerpt

    # Dry-run checks 1 planned call
    out_dir = tmp_path / "pitch_out"
    assert rp.main([str(paper), "--mode", "pitch", "--out-dir", str(out_dir), "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["mode"] == "pitch" and plan["llm_calls_planned"] == 1

    # Mock runner returns valid Gate-1 pitch JSON
    def fake_runner(cmd, *, input, **kwargs):
        assert "SECRET_BODY_ONLY_MARKER" not in input
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text(json.dumps({
            "mode": "pitch",
            "plain_essence": "Standard displacement metrics reward uniform offset that leaves action rankings unchanged.",
            "core_bet": "Challenges raw displacement MSE as a proxy for counterfactual planning quality.",
            "exhibit_gaps": ["Add a synthetic uniform-offset sanity check in Figure 1."],
            "packaging_risk": "none",
            "ready_to_draft": True,
            "top_fix_before_drafting": "State the single headline percentage in sentence 2 of the Abstract.",
        }), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--mode", "pitch", "--out-dir", str(out_dir), "--venue", "ICML"], runner=fake_runner) == 0
    md = (out_dir / "pitch_summary.md").read_text(encoding="utf-8")
    assert "Gate 1 Pitch Cold-Read" in md and "Cold-Reader Mirror" in md and "Exhibit Gaps" in md


# ---------------------------------------------------------------------------
# 3. Gate 2 Hard Triage ([EVIDENCE] vs [STORY/PROSE])
# ---------------------------------------------------------------------------
def test_review_panel_gate2_triage_splits_evidence_and_prose() -> None:
    rp = _load("review_panel", REVIEW_PANEL)

    ev_reviews = [{
        "ok": True,
        "persona": "calibrated",
        "claim_alignment": "matched",
        "blockers": [
            {"kind": "missing_evidence", "severity": "major", "location": "Table 2", "issue": "Missing matched-FLOPs baseline."},
            {"kind": "clarity", "severity": "minor", "location": "§2", "issue": "Define notation before Eq. 1."},
        ],
    }]
    tri_ev = rp.build_triage(ev_reviews)
    assert len(tri_ev["evidence_blockers"]) == 1 and len(tri_ev["story_prose_blockers"]) == 1
    assert tri_ev["recommended_gate"] == "return_to_experiment_loop"

    prose_only = [{
        "ok": True,
        "persona": "calibrated",
        "claim_alignment": "matched",
        "blockers": [{"kind": "clarity", "severity": "major", "location": "Abstract", "issue": "Trim nested brackets."}],
    }]
    assert rp.build_triage(prose_only)["recommended_gate"] == "polish_only"

    clean = [{"ok": True, "persona": "calibrated", "claim_alignment": "matched", "blockers": []}]
    assert rp.build_triage(clean)["recommended_gate"] == "ready_to_freeze"


# ---------------------------------------------------------------------------
# 4. Gate 3 Random-Order Pairwise Compare (--compare --n 3) + Overclaim Guard
# ---------------------------------------------------------------------------
def test_review_panel_gate3_compare_maps_ab_ba_and_flags_soundness_regression(tmp_path: Path, monkeypatch) -> None:
    rp = _load("review_panel", REVIEW_PANEL)
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "none.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    rp.rds_profile._load_cached.cache_clear()

    old_f = tmp_path / "old.tex"
    new_f = tmp_path / "new.tex"
    old_f.write_text("% secret old memo\nOLD_BODY_TOKEN baseline draft.\n", encoding="utf-8")
    new_f.write_text("% secret new memo\nNEW_BODY_TOKEN polished draft.\n", encoding="utf-8")

    # Case A: All 3 judges prefer whichever slot holds NEW_BODY_TOKEN, with zero soundness regressions
    seen_orders: list[str] = []

    def runner_prefer_new(cmd, *, input, **kwargs):
        assert "secret old memo" not in input and "secret new memo" not in input
        a_block = input.split("=== DRAFT A START ===")[1].split("=== DRAFT A END ===")[0]
        new_slot = "A" if "NEW_BODY_TOKEN" in a_block else "B"
        seen_orders.append("AB" if new_slot == "A" else "BA")
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text(json.dumps({
            "mode": "compare",
            "preferred": new_slot,
            "soundness_regression": "none",
            "confidence_5": 4,
            "essence_a": "Essence of A",
            "essence_b": "Essence of B",
            "reasons": ["Cleaner central question without dropping controls."],
            "human_decision_note": "Keep the revised draft.",
        }), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    out_ok = tmp_path / "cmp_ok"
    rc = rp.main(
        [str(new_f), "--compare", str(old_f), "--n", "3", "--seed", "7", "--out-dir", str(out_ok), "--venue", "ICML"],
        runner=runner_prefer_new,
    )
    assert rc == 0
    assert "AB" in seen_orders and "BA" in seen_orders  # balanced position randomization
    s_ok = json.loads((out_ok / "compare_summary.json").read_text(encoding="utf-8"))
    assert s_ok["votes"] == {"total": 3, "new_wins": 3, "old_wins": 0, "ties": 0, "new_soundness_regressions": 0}
    assert s_ok["recommended_action"] == "keep_new"
    assert "Gate 3 Pairwise Blind Decision Card" in (out_ok / "compare_summary.md").read_text(encoding="utf-8")

    # Case B: Candidate sounds nicer but majority flag soundness_regression on NEW -> discard_overclaim
    def runner_overclaim(cmd, *, input, **kwargs):
        a_block = input.split("=== DRAFT A START ===")[1].split("=== DRAFT A END ===")[0]
        new_slot = "A" if "NEW_BODY_TOKEN" in a_block else "B"
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text(json.dumps({
            "mode": "compare",
            "preferred": new_slot,
            "soundness_regression": new_slot,
            "confidence_5": 5,
            "essence_a": "Essence A",
            "essence_b": "Essence B",
            "reasons": ["Dropped scope qualification while making a broader claim."],
            "human_decision_note": "Revert the overclaimed paragraph.",
        }), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    out_reg = tmp_path / "cmp_reg"
    rc2 = rp.main(
        [str(new_f), "--compare", str(old_f), "--n", "3", "--seed", "11", "--out-dir", str(out_reg)],
        runner=runner_overclaim,
    )
    assert rc2 == 0
    s_reg = json.loads((out_reg / "compare_summary.json").read_text(encoding="utf-8"))
    assert s_reg["votes"]["new_soundness_regressions"] == 3
    assert s_reg["recommended_action"] == "discard_overclaim"


# ---------------------------------------------------------------------------
# 5. Best-Paper-Archetype Zero-False-Positive Regression Fixture
# ---------------------------------------------------------------------------
def test_best_paper_archetypes_trigger_zero_errors_in_layout_and_paper_gate(tmp_path: Path) -> None:
    la = _load("layout_audit", LAYOUT_AUDIT)

    # Representative clean conference manuscripts across Discovery, Method, and Discovery+Fix shapes
    archetypes = {
        "discovery": (
            "\\begin{abstract}\n"
            "Nonlinear metrics can create apparent phase transitions even when per-token error decreases smoothly. "
            "Re-scoring fixed model outputs with continuous edit distance eliminates over 90\\% of reported jumps.\n"
            "\\end{abstract}\n"
            "\\section{Introduction}\n"
            "Recent surveys argue that capability jumps emerge abruptly with scale~\\cite{prior2023}. "
            "We ask whether the discontinuity lies in model representations or in the evaluation metric.\n"
        ),
        "method": (
            "\\begin{abstract}\n"
            "Optimizing preferences under KL regularization admits a closed-form reparameterization without a separate reward model. "
            "Across two alignment benchmarks, this cuts training memory by 2x while matching or improving reward-KL frontiers.\n"
            "\\end{abstract}\n"
            "\\section{Introduction}\n"
            "Standard reinforcement learning pipelines fit a separate reward network and optimize it with online rollouts~\\cite{rlhf2022}.\n"
        ),
        "discovery_fix": (
            "\\begin{abstract}\n"
            "Vision backbones repurpose background patch tokens to store global summaries, producing high-norm artifacts. "
            "Appending four register tokens removes these artifacts and improves dense prediction accuracy.\n"
            "\\end{abstract}\n"
            "\\section{Introduction}\n"
            "Unlike earlier self-supervised vision models, larger backbones exhibit isolated high-norm tokens in background patches~\\cite{dino2023}.\n"
        ),
    }

    for name, body in archetypes.items():
        pdir = tmp_path / f"proj_{name}" / "paper"
        pdir.mkdir(parents=True)
        (pdir / "sec.tex").write_text(
            body
            + "\\section{Experiments}\n"
            + "\\begin{table}[t]\n\\caption{Main comparison ($\\downarrow$ lower is better).}\n"
            + "\\begin{tabular}{lc}\n\\toprule\nMethod & Error \\\\\n\\midrule\nBaseline & 0.42 \\\\\nOurs & 0.19 \\\\\n\\bottomrule\n\\end{tabular}\n\\end{table}\n"
            + "\\section{Limitations}\nResults are scoped to the evaluated benchmarks.\n",
            encoding="utf-8",
        )
        main_tex = pdir / "main.tex"
        main_tex.write_text(
            "\\documentclass{article}\n\\begin{document}\n\\input{sec.tex}\n\\end{document}\n",
            encoding="utf-8",
        )
        (pdir / "paper_gate.json").write_text(
            json.dumps({"main_tex": "main.tex", "venue": "icml"}),
            encoding="utf-8",
        )
        # 1. layout_audit.scan_tex_sources must report 0 errors on clean Best-Paper style
        la_errs = [f for f in la.scan_tex_sources([main_tex], venue="icml", root=pdir) if f["severity"] == "error"]
        assert la_errs == [], f"{name}: {la_errs}"
        # 2. paper_gate.py must exit 0 with 0 errors
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run(
            [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(PAPER_GATE), str(pdir)],
            capture_output=True, text=True, encoding="utf-8", env=env, check=False,
        )
        assert proc.returncode == 0, f"{name} failed paper_gate:\n{proc.stdout}\n{proc.stderr}"
