"""Tests for v9.8.5 zero-forward-ref theory exposition & ML codename/bloat gate (0 LLM tokens)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "skills" / "paper-write" / "scripts", ROOT / "scripts", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import paper_narrative_checks as pnc  # noqa: E402
import rds_paper_reader_prompts as rprp  # noqa: E402
import review_rubric_lib as rrl  # noqa: E402
import section_brief as sb  # noqa: E402
import test_doc_hygiene  # noqa: E402
import rds_paper_theory_ml as teg  # noqa: E402


def test_fit_logistic_l2_and_group_loocv_deterministic() -> None:
    rows = [
        ("g1", [0.0, 0.0, 0.1], 0),
        ("g2", [0.1, 0.0, 0.0], 0),
        ("g3", [0.0, 0.1, 0.0], 0),
        ("g4", [0.05, 0.05, 0.05], 0),
        ("g5", [2.0, 1.8, 1.5], 1),
        ("g6", [1.7, 2.2, 1.9], 1),
        ("g7", [2.3, 1.6, 2.1], 1),
        ("g8", [1.9, 2.0, 1.7], 1),
    ]
    model = teg.fit_logistic_l2([r[1] for r in rows], [r[2] for r in rows], l2=0.1, steps=600)
    p_low, _ = teg.predict_logistic([0.0, 0.0, 0.0], model, ("a", "b", "c"))
    p_high, drv = teg.predict_logistic([2.5, 2.0, 1.8], model, ("a", "b", "c"))
    assert p_low < 0.15 and p_high > 0.85
    assert len(drv) == 3 and all(v > 0 for _, v in drv)

    cv = teg.group_loocv_logistic(rows, l2=0.1, steps=600)
    assert len(cv) == len(rows)
    for _, y_true, y_prob in cv:
        assert (y_prob >= 0.5) == bool(y_true)


def test_codename_ml_high_recall_and_zero_fp_on_classic_scholarly_terms() -> None:
    bad_prose = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Analysis}\n"
        "We pass states through SoftmaxCoreBlock before readout. "
        "Compared to Warm-Fixed and Frozen-Core, damping stabilizes under L8. "
        "By CE 4.1 and NS-5, fixed-horizon unrolling hits a floor in S2_G1. "
        "Across three seeds, Arm-2 and Run-7 lag behind phase2_v3.\n"
        "\\end{document}\n"
    )
    hits = teg.scan_codename_leaks(bad_prose)
    found = {h["token"]: h["prob"] for h in hits}
    for must in ("SoftmaxCoreBlock", "Warm-Fixed", "Frozen-Core", "L8", "CE 4.1", "NS-5", "S2_G1", "Arm-2", "Run-7", "phase2_v3"):
        assert must in found and found[must] >= 0.70, (must, found)

    # Deep CamelCase code class stays flagged even when named once in prose
    named_code = "\\begin{document}\nWe introduce a module called SoftmaxCoreBlock for attention.\n\\end{document}\n"
    assert any(h["token"] == "SoftmaxCoreBlock" for h in teg.scan_codename_leaks(named_code))

    # Classical scholarly terms, standard ML names, inline math boundaries, and properly defined tags stay 0-FP
    clean_prose = (
        "\\documentclass{article}\n"
        "\\title{MyMethod: Analysis of Recurrent Dynamics}\n"
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "We analyze MyMethod alongside ResNet, ViT, SwiGLU, LayerNorm, AdamW, and PyTorch on CIFAR-10, "
        "ImageNet, WikiText, and VGG-19 with L1 and L2 penalties and conv3_1 features. "
        "Classical analyses link Fokker-Planck equations, Runge-Kutta integrators, Gauss-Newton steps, "
        "Cucker-Smale flocking, Allen-Cahn flows, and Hessian-Free optimization. "
        "Here KV $= 0.307$ with SE 0.42 across seeds. "
        "This regime is called Edge of Stability (EoS). "
        "We denote the eight-layer baseline by L8 and evaluate a warm-started control (Warm-Fixed).\n"
        "\\end{document}\n"
    )
    assert teg.scan_codename_leaks(clean_prose) == []

    # Config allowlist suppresses explicitly allowed tokens
    allowed_hits = teg.scan_codename_leaks(bad_prose, allow_tokens={"Warm-Fixed", "L8"})
    allowed_toks = {h["token"] for h in allowed_hits}
    assert "Warm-Fixed" not in allowed_toks and "L8" not in allowed_toks
    assert "SoftmaxCoreBlock" in allowed_toks


def test_theory_exposition_deterministic_and_ml_multi_axis_gate() -> None:
    clean_body = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Phenomenon and Minimal Example}\n"
        "When a shared-weight residual block iterates beyond its training horizon, hidden norms either contract "
        "to a fixed point or oscillate. Before stating a general bound, consider a scalar linear recursion driven "
        "by a constant input. Intuitively, any contraction factor strictly below one forces exponential decay of "
        "the initial perturbation, whereas a unit eigenvalue preserves memory indefinitely.\n"
        "\\begin{equation} z_{k+1} = \\alpha z_k + u. \\end{equation}\n"
        "This toy model isolates why spectral radius governs long-horizon stability without introducing attention "
        "mechanics or multi-head coupling. We now state the single-claim bound for this recursion.\n"
        "\\begin{theorem}\n"
        "If $|\\alpha| < 1$, then the iterate $z_k$ converges geometrically to $u / (1 - \\alpha)$ at rate $|\\alpha|^k$.\n"
        "\\end{theorem}\n"
        "\\begin{proof}\n"
        "Subtracting the fixed point gives $z_{k+1} - z^* = \\alpha (z_k - z^*)$, and induction yields the bound.\n"
        "\\end{proof}\n"
        "As an immediate counterexample when $|\\alpha| = 1$, setting $u = 1$ causes linear growth $z_k = z_0 + k$. "
        "Numerical checks across five step sizes match the predicted geometric slope to three significant digits.\n"
        "\\section{Extension to Coupled Layers}\n"
        "Moving from a scalar recursion to a two-dimensional system introduces rotational modes that preserve norm "
        "while rotating phase. The intuition mirrors the scalar case: stability depends on the leading eigenvalue "
        "rather than individual matrix entries, because orthogonal rotations leave energy unchanged across steps.\n"
        "\\begin{equation} h_{k+1} = A h_k + b. \\end{equation}\n"
        "We verify this directly on a two-by-two skew-symmetric perturbation before turning to nonlinear blocks.\n"
        "\\begin{proposition}\n"
        "If the spectral radius of $A$ is strictly less than one, then $h_k$ converges to $(I - A)^{-1} b$.\n"
        "\\end{proposition}\n"
        "The proof follows by applying the Neumann series expansion to $I - A$. "
        "On synthetic linear systems of dimension sixteen, empirical residuals decay along the predicted envelope "
        "across all tested horizons, confirming that the minimal model captures the dominant failure mode.\n"
        "\\end{document}\n"
    )
    res_clean = pnc.check_narrative_texts([("clean.tex", clean_body)])
    new_codes = ("THEOREM-CHECKLIST", "THEOREM-BLOAT", "THEOREM-NO-INTUITION", "THEORY-EQ-RHYTHM", "CODE-RUN-CODENAME", "THEORY-EXPOSITION-RISK")
    assert not any(w.startswith(new_codes) for w in res_clean["warnings"]), res_clean["warnings"]
    assert res_clean["exposition_ml"]["probability"] < 0.25

    # Inverted monolithic draft with checklist theorem, theorem walls, dense inline math soup, and leaked codenames
    long_item = " ".join(["contraction", "stability", "bound", "residual", "spectrum", "horizon", "operator"] * 8)
    math_sent = (
        "Under Warm-Fixed and L8 with $a_1$, $a_2$, $a_3$, $a_4$, $a_5$, $a_6$, $a_7$ we link $x_k$ via SoftmaxCoreBlock "
        "and CE 4.1 across NS-5 where $b_1$, $b_2$, $b_3$, $b_4$, $b_5$, $b_6$ hold without any display equation "
        "and every constant $c_1$, $c_2$, $c_3$, $c_4$ stays buried inside one long running sentence. "
    )
    bad_body = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Main Results}\n"
        "\\begin{theorem}\n"
        "Assume regular weights.\n"
        "\\begin{enumerate}\n"
        f"\\item {long_item}.\n\\item {long_item}.\n\\item {long_item}.\n\\item {long_item}.\n"
        "\\end{enumerate}\n"
        "\\end{theorem}\n"
        "\\begin{theorem}\n"
        f"Moreover, {long_item} and {long_item}.\n"
        "\\end{theorem}\n"
        "\\section{Secondary Bounds}\n"
        "\\begin{proposition}\n"
        f"Finally, {long_item}.\n"
        "\\end{proposition}\n"
        + (math_sent * 14)
        + "\n\\end{document}\n"
    )
    res_bad = pnc.check_narrative_texts([("bad.tex", bad_body)])
    w_codes = {w.split(" ", 1)[0] for w in res_bad["warnings"]}
    for must in new_codes:
        assert must in w_codes, (must, w_codes)
    assert res_bad["exposition_ml"]["probability"] >= 0.75
    assert res_bad["exposition_ml"]["top_drivers"]

    # Multi-axis borderline draft (no single theorem >200w, no checklist, no inm_k>85, yet ML risk catches joint failure)
    med_thm = " ".join(["bound", "operator", "contraction", "horizon", "step", "layer", "margin"] * 22)  # ~154w
    long_p_sent = (
        "In our evaluation of Warm-Fixed under L8 and NS-5 we compare every ablation setting across horizons "
        "(step 12 gives 0.41, step 24 gives 0.52) while tracking stability metrics (ratio 1.18, margin 0.09) "
        "and contrasting with SoftmaxCoreBlock across multiple seeds without breaking the argument into crisp claims. "
    )
    border_body = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Theory}\n"
        "We begin with a brief framing paragraph introducing the operator recursion and notation before stating our result "
        "in the standard finite-depth setting with bounded weights and fixed step size across layers.\n"
        "\\begin{equation} z_{k+1} = F(z_k). \\end{equation}\n"
        f"\\begin{{theorem}}\n{med_thm}.\n\\end{{theorem}}\n"
        "The proof uses a contraction argument deferred to the appendix.\n"
        + (long_p_sent * 10)
        + "\n\\end{document}\n"
    )
    res_border = pnc.check_narrative_texts([("border.tex", border_body)])
    b_codes = {w.split(" ", 1)[0] for w in res_border["warnings"]}
    assert "THEOREM-CHECKLIST" not in b_codes
    assert "THEORY-EQ-RHYTHM" not in b_codes
    assert "THEORY-EXPOSITION-RISK" in b_codes
    assert res_border["exposition_ml"]["probability"] >= 0.65

    # Disable override cleanly suppresses new checks
    res_dis = pnc.check_narrative_texts(
        [("bad.tex", bad_body)],
        cfg={"disable_narrative_checks": ["theory-exposition-risk", "code-run-codename"]},
    )
    dis_codes = {w.split(" ", 1)[0] for w in res_dis["warnings"]}
    assert "THEORY-EXPOSITION-RISK" not in dis_codes and "CODE-RUN-CODENAME" not in dis_codes


def test_section_brief_theory_card_and_prompt_wiring() -> None:
    for alias in ("theory", "theorem", "proof", "analysis"):
        b = sb.build_brief(alias, venue="icml")
        assert [c["section"] for c in b["cards"]] == ["theory"]
        md = sb.format_brief_markdown(b)
        assert "Zero-Forward-Reference Ladder" in md
        assert "Single-Claim Theorem" in md
        assert "Warm-Fixed" in md

    all_secs = [c["section"] for c in sb.build_brief("all", venue="icml")["cards"]]
    assert "theory" in all_secs

    wc = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_text(encoding="utf-8")
    assert "Phenomenon -> Minimal Object -> Intuition -> Single-Claim Theorem" in wc
    assert "codenames" in wc

    expo_tail = rrl.build_tier_prompt_tail("exposition")
    assert "Warm-Fixed" in expo_tail and "inverted theory order" in expo_tail
    cr_prompt = rrl.build_closeread_prompt("Section 2", "body", "manifest")
    assert "inverted theory order" in cr_prompt and "SoftmaxCoreBlock" in cr_prompt

    body_reader = rprp.build_reader_prompt("text", stage="body")
    assert "inverted theory order" in body_reader and "SoftmaxCoreBlock" in body_reader
    sec_reader = rprp.build_section_reader_prompt({"title": "Section 2", "current_text": "body"})
    assert "inverted theory order" in sec_reader and "Warm-Fixed" in sec_reader


def test_charter_caps_and_zero_private_leaks_v985() -> None:
    for rel, max_lines in (
        ("scripts/rds_paper_theory_ml.py", 1_000),
        ("skills/paper-write/scripts/section_brief.py", 243),
        ("skills/paper-write/scripts/paper_narrative_checks.py", 1_000),
        ("skills/paper-write/scripts/review_rubric_lib.py", 1_000),
        ("scripts/rds_paper_reader_prompts.py", 1_000),
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= max_lines, (rel, len(lines), max_lines)

    for rel in (
        "scripts/rds_paper_theory_ml.py",
        "skills/paper-write/scripts/review_rubric_lib.py",
        "scripts/rds_paper_reader_prompts.py",
    ):
        over = [(i + 1, len(ln)) for i, ln in enumerate((ROOT / rel).read_text(encoding="utf-8-sig").splitlines()) if len(ln) > 180]
        assert over == [], f"{rel} has lines >180 chars: {over}"

    craft = ROOT / "skills" / "paper-write" / "references" / "writing-craft.md"
    assert len(craft.read_bytes()) <= 4_608
    assert len(craft.read_text(encoding="utf-8-sig").splitlines()) <= 41
    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []
