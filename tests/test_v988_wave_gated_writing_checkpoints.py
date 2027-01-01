"""Dual positive & negative regression suite for v9.8.8 Wave-Gated Writing Checkpoints & Stage-0/Wave-1 Gates."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_narrative as pnc  # noqa: E402
import rds_cli  # noqa: E402
from rds.doc import audit_theory as rptm  # noqa: E402
from rds.doc import review_panel as rp  # noqa: E402
import skill_router  # noqa: E402
import test_doc_hygiene as tdh  # noqa: E402
from test_plain_check_calibration import PRE_AI_ABSTRACTS  # noqa: E402


def test_abstract_math_soup_shopping_list_and_theorem_overload_gates() -> None:
    # 1. Abstract math soup + Intro Beat-4 shopping list + conference main-body theorem overload
    bad_abs = (
        "We iterate $h^{(t+1)} = (1-\\alpha)h^{(t)} + \\alpha F(h^{(t)}, x)$ under $\\max_i q_i < 1$ and "
        "$R = K/(1-q)$, showing $\\Phi_{q,K}(\\xi) = \\ln R - \\xi D_{\\mathrm{KL}}(1/\\xi \\| 1-q) \\le 0$ "
        "and $\\theta_{\\mathrm{DS}}^* \\ge y/(1-q^T)$ across recurrent depth."
    )
    bad_intro_beat4 = (
        "We unify eight sequence mixers under three operator coordinates: "
        "on the forward axis, we prove global contraction criteria, non-smooth wavefront coalescence, "
        "circuit complexity transitions, and fixed-margin fat-shattering bounds; "
        "on the backward axis, we establish cone-preserving estimator lower bounds, local-versus-global "
        "conditioning decoupling, and arbitrary-order critical curvature sign flips; "
        "on the identification axis, we show trajectory unidentifiability, Jacobian penalty blindness, "
        "deep-supervision overshoot, and fiber-invariant spectral recovery."
    )
    filler_para = (
        "Before stating the bound, consider a two-state linear recursion driven by a fixed input so the reader "
        "can see why spectral contraction governs memory decay across long horizons without extra notation. "
        "\\begin{equation} z_{k+1} = \\alpha z_k + u. \\end{equation}\n"
    )
    thm_blocks = "\n".join(
        f"{filler_para}\\begin{{theorem}}\nIf $|\\alpha| < 1$, iterate $z_k$ converges to $u/(1-\\alpha)$ for case {i}.\n\\end{{theorem}}\n"
        "The proof subtracts the fixed point and applies induction on step index $k$.\n"
        for i in range(10)
    )
    bad_tex = (
        "\\documentclass{article}\\begin{document}\n"
        f"\\begin{{abstract}}\n{bad_abs}\n\\end{{abstract}}\n"
        f"\\section{{Introduction}}\nIterating a shared block raises fundamental stability questions. {bad_intro_beat4}\n"
        f"\\section{{Main Results}}\n{thm_blocks}\n"
        "\\end{document}\n"
    )
    res_bad = pnc.check_narrative_texts([("main.tex", bad_tex)])
    w_codes = {w.split(" ", 1)[0] for w in res_bad["warnings"]}
    assert "NARR-ABS-MATH-SOUP" in w_codes, res_bad["warnings"]
    assert "INTRO-SHOPPING-LIST" in w_codes, res_bad["warnings"]
    assert "THEOREM-MAIN-OVERLOAD" in w_codes, res_bad["warnings"]
    assert any(u["kind"] == "prune_main_spine" for u in res_bad["upstream_suggestions"])

    # Chinese Beat-4 12-item shopping list is also caught deterministically
    zh_beat4 = (
        "我们用三个算子坐标统一八类公开因果序列混合器："
        "前向给出全局吸引充要条件、非光滑波前律、八类混合器的复杂度跳变及固定裕度泛化相变；"
        "反向给出保锥五估计器下界、局部与全局条件数解耦及任意高阶临界曲率变号律；"
        "识别侧证明轨迹监督与雅可比惩罚的不可识别性及深度监督平衡态过冲，并用可观商投影实现谱半径恢复。"
    )
    assert rptm.scan_shopping_list_sentences(zh_beat4) != []

    # Negative: 0% FP across all 12 pre-AI abstracts + clean 4-theorem conference paper
    for name, txt in PRE_AI_ABSTRACTS.items():
        assert rptm.scan_abstract_math_soup(txt) == "", name
        assert rptm.scan_shopping_list_sentences(txt) == [], name

    clean_thms = "\n".join(
        f"{filler_para * 3}\\begin{{theorem}}\nIf $|\\alpha| < 1$, iterate $z_k$ contracts geometrically in setting {i}.\n\\end{{theorem}}\n"
        "Subtracting the equilibrium yields the contraction ratio directly, matching numerical sweeps.\n"
        for i in range(4)
    )
    clean_tex = (
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}\nIterating a shared sequence layer trades compute for depth, yet long rollouts often "
        "destabilize training. Prior equilibrium analyses assume global contraction across all coordinates, which "
        "erases long-range memory. We show that triangular input-driven systems remain globally stable while "
        "preserving finite-margin memory whenever diagonal contraction exceeds cross-position gain, matching "
        "empirical phase boundaries across three mixer families.\n\\end{abstract}\n"
        "\\section{Introduction}\nShared-weight sequence models decouple parameter count from computation depth. "
        "We characterize their stability, generalization, and identifiability through three headline theorems, "
        "deferring boundary extensions to the appendix.\n"
        f"\\section{{Theory}}\n{clean_thms}\n"
        "\\end{document}\n"
    )
    res_clean = pnc.check_narrative_texts([("clean.tex", clean_tex)])
    clean_codes = {w.split(" ", 1)[0] for w in res_clean["warnings"]}
    for must_absent in ("NARR-ABS-MATH-SOUP", "INTRO-SHOPPING-LIST", "THEOREM-MAIN-OVERLOAD"):
        assert must_absent not in clean_codes, res_clean["warnings"]


def test_stage0_pitch_receipt_and_wave1_pilot_cli_gate(tmp_path: Path) -> None:
    pdir = tmp_path / "paper_pilot"
    pdir.mkdir()
    bp = pdir / "blueprint.md"

    # 1. Blueprint with Beat-4 shopping list + 4-claim Figure 1 takeaway triggers BLUEPRINT-SHOPPING-LIST
    bp.write_text(
        "# Stage 0 Blueprint\n"
        "- Beat 4: 前向给出全局吸引充要条件、非光滑波前律、复杂度跳变及固定裕度相变；"
        "反向给出保锥下界、条件数解耦及高阶临界曲率变号律；"
        "识别侧证明轨迹不可识别性、雅可比失明及深度监督过冲，并用可观商恢复谱半径。\n"
        "- Figure 1 一眼结论：离散波前收敛到连续波，四类混合器在二阶坍缩并在四阶翻转为负曲率，同矩球面重启呈双边指数分离，且梯度方差指数爆炸。\n",
        encoding="utf-8",
    )
    bp_chk = rptm.scan_blueprint_hygiene(pdir)
    assert len(bp_chk["warnings"]) == 2
    assert all(c == "BLUEPRINT-SHOPPING-LIST" for c, _ in bp_chk["warnings"])

    # Clean up blueprint, write Wave-1 `.tex`, but omit `.rds/pitch_receipt.json` -> `--stage wave1` hard-blocks!
    bp.write_text(
        "# Stage 0 Blueprint\n"
        "- Beat 4: We characterize triangular equilibrium stability, critical gradient curvature, and Kalman observable probing in three main theorems (secondary closures routed to Appendix).\n"
        "- Figure 1 takeaway: Critical loss curvature flips sign at degeneracy order four across mixer families.\n",
        encoding="utf-8",
    )
    clean_wave1 = (
        "\\documentclass{article}\n\\title{Equilibrium Stability in Triangular Sequence Models}\n\\begin{document}\n"
        "\\begin{abstract}\nIterating a shared sequence block trades compute for parameter count, yet training often "
        "collapses near the stability boundary. Prior analyses assume joint global contraction, erasing long-range "
        "context. We prove that triangular sequence operators admit a unique global attractor without erasing memory "
        "below a sharp gain threshold, verified across three sequence benchmarks.\n\\end{abstract}\n"
        "\\section{Introduction}\nRecurrent depth reuses one block across variable steps. Existing particle and "
        "contraction theories miss the triangular causal regime where diagonal damping coexists with cross-token gain. "
        "We establish three main theorems covering forward stability, critical gradient curvature, and observable probing.\n"
        "\\section{Setup and Toy Recursion}\nBefore general mixers, consider a two-token scalar recursion driven by a "
        "fixed input to see why diagonal contraction governs stability.\n"
        "\\begin{equation} z_{k+1} = q z_k + u. \\end{equation}\n"
        "When $|q| < 1$, perturbations decay geometrically without restricting upstream gain.\n"
        "\\end{document}\n"
    )
    (pdir / "main.tex").write_text(clean_wave1, encoding="utf-8")
    assert rds_cli.main(["verify", str(pdir), "--stage", "wave1"]) == 1

    # 2. Run mocked `--mode pitch` (`ready_to_draft: true`) -> stamps `.rds/pitch_receipt.json` -> `--stage wave1` PASSES!
    good_pitch = json.dumps({
        "open_problem": "When do weight-tied causal sequence layers stay globally stable without erasing long-range memory?",
        "why_prior_fail": "Joint contraction erases memory while unanchored self-attention collapses to rank one.",
        "one_change": "Formulate causal depth as an input-driven triangular system on the Kalman observable quotient.",
        "lab_bookkeeping": [],
        "ready_to_draft": True,
    })

    def _pitch_runner(cmd, input="", timeout=None, **kw):
        if "-o" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_text(good_pitch, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=good_pitch, stderr="")

    rp.run_pitch(bp, out_dir=tmp_path / "pitch_out", venue="COLT", model="codex", effort="medium", runner=_pitch_runner)
    assert (pdir / ".rds" / "pitch_receipt.json").is_file()
    assert rds_cli.main(["verify", str(pdir), "--stage", "wave1"]) == 0

    # 3. Modifying `blueprint.md` after `pitch_receipt.json` triggers `STAGE0-PITCH-STALE` under `--stage wave1`
    st = bp.stat()
    os.utime(bp, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert rds_cli.main(["verify", str(pdir), "--stage", "wave1"]) == 1

    # Refresh receipt, then inject Abstract math soup -> `--stage wave1` hard-fails (`exit 1`)!
    rp.run_pitch(bp, out_dir=tmp_path / "pitch_out2", venue="COLT", model="codex", effort="medium", runner=_pitch_runner)
    assert rds_cli.main(["verify", str(pdir), "--stage", "wave1"]) == 0
    soup_wave1 = clean_wave1.replace(
        "Iterating a shared sequence block",
        "Iterating $h_{t+1}=F(h_t,x)$ under $\\max_i q_i < 1$, $R=K/(1-q)$, $\\Phi(\\xi)=\\ln R - \\xi D(1/\\xi\\|1-q)\\le 0$, and $\\theta^* \\ge y/(1-q^T)$",
    )
    (pdir / "main.tex").write_text(soup_wave1, encoding="utf-8")
    assert rds_cli.main(["verify", str(pdir), "--stage", "wave1"]) == 1


def test_colloquial_start_writing_triggers_and_charter_caps() -> None:
    for prompt in ("可以开写吧", "开始写吧", "动手写论文"):
        matched = [m["skill"] for m in skill_router.match_skills(prompt, cwd=ROOT)]
        assert "paper-write" in matched, (prompt, matched)

    assert tdh.check_skill_lean_byte_caps(ROOT) == []
    assert tdh.check_skill_context_budgets(ROOT) == []
    assert tdh.check_skill_total_loc_budget(ROOT) == []

    for rel, cap in (
        ("rds/doc/audit_theory.py", 1_000),
        ("rds/kernel/cli_ops.py", 830),
        ("rds/doc/audit_narrative.py", 1_000),
        ("rds/doc/review_modes.py", 1_000),
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= cap, (rel, len(lines), cap)

    over = [
        (i + 1, len(ln))
        for i, ln in enumerate((ROOT / "rds" / "doc" / "audit_theory.py").read_text(encoding="utf-8-sig").splitlines())
        if len(ln) > 180
    ]
    assert over == [], f"rds/doc/audit_theory.py lines >180c: {over}"
