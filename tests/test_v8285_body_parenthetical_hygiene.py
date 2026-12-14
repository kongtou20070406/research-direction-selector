"""Regression gates for v8.28.5 body parenthetical hygiene, info layering, findings framing, and eye-flow."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
PFC_SCRIPTS = ROOT / "skills" / "paper-figure-craft" / "scripts"
for _p in (PW_SCRIPTS, PFC_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import audit_figure_taste  # noqa: E402
import joint_figure_audit  # noqa: E402
import paper_narrative_checks as nc  # noqa: E402
import paper_numeric_profile as pnp  # noqa: E402
import section_brief  # noqa: E402


def _run(tex: str) -> dict:
    return nc.check_narrative_texts([("main.tex", tex)])


def _codes(result: dict, code: str) -> list[dict]:
    return [item for item in result["diagnostics"] if item["code"] == code]


def _assert_guided(diag: dict) -> None:
    required = {"code", "severity", "observed", "move_to", "rewrite_move", "guardrail", "location"}
    assert required <= diag.keys()
    assert diag["severity"] == "warning"
    assert diag["observed"] and diag["rewrite_move"] and diag["guardrail"] and diag["location"]


def test_nested_parenthetical_reports_complete_outer_span() -> None:
    tex = r"""
\documentclass{article}
\begin{document}
\section{Introduction}
Legal (see Eq. (2)), (Smith et al. (2018)), (Grave et al., 2017b), and (e.g., $k=2$) stay quiet.
We use a buffer (with a small cache (n=256)) to stabilize training.
\end{document}
"""
    nested = _codes(_run(tex), "NARR-NESTED-BRACKETS")
    assert len(nested) == 1
    assert "small cache" in nested[0]["observed"]
    assert "#paren:" in nested[0]["location"]


def test_math_mask_preserves_offsets_and_newlines() -> None:
    raw = "a $x(y)$ b\n\\(z(w)\\) c \\[q(r)\\] d $$s(t)$$"
    masked = nc._mask_math_preserve(raw)
    assert len(masked) == len(raw)
    assert [i for i, ch in enumerate(masked) if ch == "\n"] == [i for i, ch in enumerate(raw) if ch == "\n"]
    assert "(" not in masked and ")" not in masked


def test_semicolon_stuff_flags_stats_but_exempts_multi_citations() -> None:
    tex = r"""
\section{Experiments}
Prior work explored memory (Smith, 2018; Jones, 2019; Grave et al., 2017b) and caching (\cite{a}; \cite{b}).
Our model drops error sharply (A/D=9.01 for SS2D; 1.80 for RS8; worst case 0.42).
"""
    hits = _codes(_run(tex), "NARR-PAREN-SEMICOLON-STUFF")
    assert len(hits) == 1
    _assert_guided(hits[0])
    assert "SS2D" in hits[0]["observed"]


def test_para_stack_flags_four_clutter_parens_in_one_paragraph() -> None:
    tex = r"""
\section{Introduction}
We observe five issues (first caveat about setup), (second caveat about width),
(third caveat about depth), and (fourth caveat about schedule) in one paragraph.
"""
    hits = _codes(_run(tex), "NARR-PAREN-PARA-STACK")
    assert len(hits) == 1
    _assert_guided(hits[0])


@pytest.mark.parametrize(
    "inner",
    [
        "ACR", "ViTs", "a", "left", "1", "87.8%", "n=200", "p < 0.05", "95% CI 1.2–1.4", "95% CI [0.1, 0.4]",
        "Eq. 2", "Table~3", "Sec.~4",
        "Appendix~A", "see Appendix A", "see Eq. (2)", "Appendix A",
        "Smith et al. (2018)", "Grave et al., 2017b", "e.g., Swin Transformers",
    ],
)
def test_parenthetical_whitelist(inner: str) -> None:
    assert nc._paren_kind(inner) != "clutter"


def test_structural_segments_do_not_cross_headings_or_blank_lines() -> None:
    tex = r"""
\documentclass{article}
\usepackage{amsmath}
\begin{document}
\section{Intro}
\paragraph{One} alpha \(x(y)\) \paragraph{Two} beta

gamma \par delta
\end{document}
"""
    paragraphs = nc._extract_body_paragraphs(tex, "main.tex")
    assert len(paragraphs) == 4
    assert [p["text"] for p in paragraphs] == ["alpha", "beta", "gamma", "delta"]


def test_body_scope_excludes_nonbody_regions_and_appendix() -> None:
    tex = r"""
\documentclass{article}
\usepackage{amsmath}
\begin{document}
\begin{abstract}
(abstract clutter)
\end{abstract}
\section{Intro}
Body (real clutter).
\begin{figure}
(float clutter)
\caption{(caption clutter)}
\end{figure}
\begin{table}
(table clutter)
\end{table}
\begin{equation}
(equation clutter)
\end{equation}
\begin{proof}
(proof clutter)
\end{proof}
\begin{verbatim}
(code clutter)
\end{verbatim}
\appendix
\section{Extra}
(appendix clutter)
\end{document}
"""
    paragraphs = nc._extract_body_paragraphs(tex, "main.tex")
    main = [item for item in paragraphs if not item["in_appendix"]]
    profile = nc._profile_body_parentheticals(main)
    assert profile["count"] == 1
    assert profile["hits"][0]["inner"] == "real clutter"


def test_multifile_aggregation_and_no_double_counting(tmp_path: Path) -> None:
    res = nc.check_narrative_texts([
        ("a.tex", "\\section{Intro}\nA paragraph (unclosed"),
        ("b.tex", "continuation) B paragraph (closed)."),
    ])
    assert res["checked_files"] == 2
    assert res["parse_coverage"]["body_parenthetical_profile"]["eligible_count"] == 1

    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\section{Intro}\n\\input{part}\n\\end{document}\n",
        encoding="utf-8",
    )
    dense = "word " * 1000 + " ".join(f"(clutter {i})" for i in range(20))
    (tmp_path / "part.tex").write_text(dense, encoding="utf-8")
    res_dir = nc.check_paper_dir(tmp_path)
    assert res_dir["checked_files"] == 1
    assert res_dir["parse_coverage"]["body_parenthetical_profile"]["eligible_count"] == 20


def test_dense_body_threshold_and_evidence_saved_on_pass_and_fail() -> None:
    body_fail = "word " * 1000 + " ".join(f"(clutter {i})" for i in range(20))
    res_fail = _run("\\section{Intro}\n" + body_fail)
    dense = _codes(res_fail, "NARR-PAREN-DENSE-BODY")
    assert len(dense) == 1
    _assert_guided(dense[0])
    assert "20" in dense[0]["observed"] and "/1k" in dense[0]["observed"]
    prof_fail = res_fail["parse_coverage"]["body_parenthetical_profile"]
    assert prof_fail["eligible_count"] == 20 and prof_fail["density_per_1k"] >= 15.0 and prof_fail["positions"]

    body_pass = "word " * 1000 + " ".join(f"(clutter {i})" for i in range(14))
    res_pass = _run("\\section{Intro}\n" + body_pass)
    assert not _codes(res_pass, "NARR-PAREN-DENSE-BODY")
    prof_pass = res_pass["parse_coverage"]["body_parenthetical_profile"]
    assert prof_pass["eligible_count"] == 14 and prof_pass["density_per_1k"] < 15.0


def test_spec_clutter_flags_inventory_even_alongside_n_and_ci_but_never_flags_n_or_ci_alone() -> None:
    tex_mixed = r"""
\section{Experiments}
With n=75 and 95\% CI [0.12, 0.34], we ran MuJoCo 3.2.7 and PyTorch 2.4.1 on an exclusive A100-80GB
with a 196x384 DINOv2 patch + proprio stack, yielding +17/-5 wins across runs.
"""
    diags = _codes(_run(tex_mixed), "NARR-PROSE-SPEC-CLUTTER")
    assert len(diags) == 1
    _assert_guided(diags[0])
    assert "software_pin" in diags[0]["observed"] and "gpu_sku" in diags[0]["observed"]
    assert "Never remove sample size n" in diags[0]["guardrail"]

    tex_stats_only = r"""
\section{Experiments}
With n=12, the 95\% CI [-0.4, 0.2] crosses zero and marks a clear failure boundary where the baseline wins.
We minimize L4 loss and track L4 norm regularization across iterations.
"""
    assert not _codes(_run(tex_stats_only), "NARR-PROSE-SPEC-CLUTTER")


@pytest.mark.parametrize(
    "tex",
    [
        "\\section{Experiments}\n\\subsection{Implementation Details}\nMuJoCo 3.2.7 and PyTorch 2.4.1 on A100-80GB.\n",
        "\\section{Experiments}\n\\appendix\nMuJoCo 3.2.7 and PyTorch 2.4.1 on A100-80GB.\n",
        "\\section{Experiments}\n\\begin{table}\nMuJoCo 3.2.7 and PyTorch 2.4.1 on A100-80GB.\n\\end{table}\n",
        "\\section{Experiments}\n\\begin{verbatim}\nMuJoCo 3.2.7 and PyTorch 2.4.1 on A100-80GB.\n\\end{verbatim}\n",
    ],
)
def test_spec_clutter_hard_exemptions(tex: str) -> None:
    assert not _codes(_run(tex), "NARR-PROSE-SPEC-CLUTTER")


def _contrib_case(lead_in: str, headline: str) -> str:
    return rf"""
\section{{Introduction}}
{lead_in}
\begin{{itemize}}
\item \textbf{{{headline}}}: we study the regime.
\end{{itemize}}
\end{{document}}
"""


def test_contrib_boundary_headline_lead_in_gating_and_findings_exemption() -> None:
    bad = _contrib_case("Our main contributions are as follows.", "Ranking reversal under distribution shift")
    diags = _codes(_run(bad), "NARR-CONTRIB-BOUNDARY-HEADLINE")
    assert len(diags) == 1
    _assert_guided(diags[0])
    assert "diagnoses prior methods" in diags[0]["guardrail"]

    exempt_en = _contrib_case("Our analysis establishes three main findings.", "Ranking reversal under distribution shift")
    assert not _codes(_run(exempt_en), "NARR-CONTRIB-BOUNDARY-HEADLINE")

    exempt_zh = _contrib_case("本文建立三项核心发现如下。", "排序反转与失效边界")
    assert not _codes(_run(exempt_zh), "NARR-CONTRIB-BOUNDARY-HEADLINE")

    bad_zh = _contrib_case("本文贡献如下。", "排序反转与失效边界")
    assert len(_codes(_run(bad_zh), "NARR-CONTRIB-BOUNDARY-HEADLINE")) == 1

    positive = _contrib_case("Our main contributions are as follows.", "A residual operator for stable long-horizon rollout")
    assert not _codes(_run(positive), "NARR-CONTRIB-BOUNDARY-HEADLINE")

    domain_boundary = _contrib_case("Our main contributions are as follows.", "Boundary-preserving image restoration via time-reversal symmetry")
    assert not _codes(_run(domain_boundary), "NARR-CONTRIB-BOUNDARY-HEADLINE")


def test_dedupe_merges_exact_span_and_preserves_specific_guidance() -> None:
    loc = "main.tex:4:1-4:80"
    generic = pnp.make_diagnostic("NARR-PROSE-CLUTTER", "warning", "dense paragraph", rewrite_move="Tighten.", guardrail="Keep data.", location=loc)
    specific = pnp.make_diagnostic("NARR-PROSE-SPEC-CLUTTER", "warning", "software pins", location=loc)
    merged = pnp.dedupe_cross_checker_diagnostics([generic, specific])
    assert len(merged) == 1
    assert set(merged[0]["merged_codes"]) == {"NARR-PROSE-CLUTTER", "NARR-PROSE-SPEC-CLUTTER"}
    assert merged[0]["code"] == "NARR-PROSE-SPEC-CLUTTER"
    assert merged[0]["rewrite_move"] == specific["rewrite_move"]
    assert merged[0]["guardrail"] == specific["guardrail"]

    other = pnp.make_diagnostic("NARR-PROSE-SPEC-CLUTTER", "warning", "dense paragraph", location="main.tex:9:1-9:80")
    assert len(pnp.dedupe_cross_checker_diagnostics([generic, other])) == 2


def test_section_brief_contains_layering_framing_and_eyeflow_rules() -> None:
    for sec in ("abstract", "intro", "method", "experiments"):
        assert any("Layering:" in m for m in section_brief.build_brief(sec)["cards"][0]["moves"])
    assert any("Contributions vs findings" in m for m in section_brief.build_brief("intro")["cards"][0]["moves"])
    assert any("Eye-flow:" in m for m in section_brief.build_brief("figure1")["cards"][0]["moves"])


def test_pre_ai_12_classics_zero_false_positives() -> None:
    cal_path = ROOT / "tests" / "test_plain_check_calibration.py"
    spec = importlib.util.spec_from_file_location("_cal_pre_ai", cal_path)
    assert spec and spec.loader
    cal = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cal)
    assert len(cal.PRE_AI_ABSTRACTS) == 12
    guarded = {
        "NARR-PAREN-SEMICOLON-STUFF",
        "NARR-PAREN-PARA-STACK",
        "NARR-PAREN-DENSE-BODY",
        "NARR-PROSE-SPEC-CLUTTER",
        "NARR-CONTRIB-BOUNDARY-HEADLINE",
    }
    for name, passage in cal.PRE_AI_ABSTRACTS.items():
        tex = f"\\documentclass{{article}}\n\\begin{{document}}\n\\section{{Introduction}}\n{passage}\n\\end{{document}}\n"
        res = _run(tex)
        hits = [d for d in res["diagnostics"] if d["code"] in guarded]
        assert not hits, f"False positive on pre-AI classic {name}: {hits}"


# ── Visual Eye-Flow (视觉动线) 0-token gate tests ────────────────────────────

EYEFLOW_CHECKERS = (
    audit_figure_taste.check_manifest_eye_flow,
    joint_figure_audit.check_manifest_eye_flow,
)


def _manifest(eye_flow, boxes, *, dict_bbox: bool = False):
    labels = "abcd"
    panels = []
    for i, box in enumerate(boxes):
        b = {"x": box[0], "y": box[1], "w": box[2], "h": box[3]} if dict_bbox else box
        panels.append({"label": labels[i], "bbox": b})
    m = {"panels": panels}
    if eye_flow is not None:
        m["eye_flow"] = eye_flow
    return m


VALID_LAYOUTS = (
    pytest.param("ltr", [[0, 0, 1, 1], [2, 0, 1, 1], [4, 0, 1, 1]], id="ltr"),
    pytest.param("ttb", [[0, 0, 1, 1], [0, 2, 1, 1], [0, 4, 1, 1]], id="ttb"),
    pytest.param("z_pattern", [[0, 0, 1, 1], [2, 0, 1, 1], [0, 2, 1, 1], [2, 2, 1, 1]], id="z-pattern"),
    pytest.param("hero_left_stack_right", [[0, 0, 4, 4], [5, 0, 2, 1], [5, 3, 2, 1]], id="hero-left-stack-right"),
    pytest.param("hero_left_stack_right", [[0, 0, 55, 100], [60, 0, 38, 45], [60, 55, 34, 45]], id="hero-colorbar-shift"),
)


@pytest.mark.parametrize("checker", EYEFLOW_CHECKERS)
@pytest.mark.parametrize("eye_flow,boxes", VALID_LAYOUTS)
def test_eyeflow_valid_layouts_have_zero_warnings(checker, eye_flow, boxes) -> None:
    assert checker(_manifest(eye_flow, boxes)) == []
    assert checker(_manifest(eye_flow, boxes, dict_bbox=True)) == []


@pytest.mark.parametrize("checker", EYEFLOW_CHECKERS)
def test_eyeflow_inversions_and_undeclared_broken_layout(checker) -> None:
    inv_hero = checker(_manifest("hero_left_stack_right", [[0, 0, 4, 4], [5, 3, 2, 1], [5, 0, 2, 1]]))
    order = next(d for d in inv_hero if d["code"] == "FIG-EYEFLOW-ORDER")
    assert order["severity"] == "warning" and "b -> c" in order["observed"]
    assert "Move panel c below panel b" in order["rewrite_move"] and "swapping b and c" in order["rewrite_move"]

    inv_ltr = checker(_manifest("ltr", [[2, 0, 1, 1], [0, 0, 1, 1]]))
    ltr_ord = next(d for d in inv_ltr if d["code"] == "FIG-EYEFLOW-ORDER")
    assert "a -> b" in ltr_ord["observed"] and "Move panel b to the right of panel a" in ltr_ord["rewrite_move"]

    # Undeclared with valid inferred flow -> only UNDECLARED
    undec_ok = checker(_manifest(None, [[0, 0, 1, 1], [2, 0, 1, 1]]))
    assert [d["code"] for d in undec_ok] == ["FIG-EYEFLOW-UNDECLARED"]
    assert "inferred 'ltr'" in undec_ok[0]["observed"]

    # Undeclared with broken layout (reverse-order LTR/TTB) -> BOTH UNDECLARED and ORDER
    undec_bad = checker(_manifest(None, [[4, 4, 1, 1], [0, 0, 1, 1]]))
    assert {d["code"] for d in undec_bad} == {"FIG-EYEFLOW-UNDECLARED", "FIG-EYEFLOW-ORDER"}

    # Diagonal staircase is NOT a valid z_pattern grid
    diag_z = checker(_manifest("z_pattern", [[0, 0, 1, 1], [2, 2, 1, 1], [4, 4, 1, 1], [6, 6, 1, 1]]))
    assert any(d["code"] == "FIG-EYEFLOW-ORDER" for d in diag_z)

    # Single panel or missing panels -> silent
    assert checker(_manifest(None, [[0, 0, 1, 1]])) == []
    assert checker({"hook": {"statement": "No geometry"}}) == []


def test_eyeflow_wired_into_joint_manifest_sync_nonblocking() -> None:
    manifest = _manifest("ltr", [[2, 0, 1, 1], [0, 0, 1, 1]])
    res = joint_figure_audit.check_manifest_prose_sync(manifest, "Plain intro text.")
    assert res["ok"] is True
    assert any(d["code"] == "FIG-EYEFLOW-ORDER" for d in res["diagnostics"])
    assert any("FIG-EYEFLOW-ORDER" in w for w in res["warnings"])


def test_eyeflow_wired_into_audit_figure_manifest_arg(tmp_path: Path) -> None:
    from PIL import Image, ImageDraw

    img_p = tmp_path / "fig1.png"
    im = Image.new("RGB", (600, 400), (255, 255, 255))
    ImageDraw.Draw(im).rectangle((100, 100, 500, 300), fill=(30, 60, 120))
    im.save(img_p)
    mp = tmp_path / "figure_manifest.json"
    mp.write_text(json.dumps(_manifest("ltr", [[2, 0, 1, 1], [0, 0, 1, 1]])), encoding="utf-8")
    res = audit_figure_taste.audit_figure(img_p, manifest_path=mp)
    assert res["status"] == "PASS"
    assert any(d["code"] == "FIG-EYEFLOW-ORDER" for d in res["diagnostics"])
    assert any("FIG-EYEFLOW-ORDER" in w for w in res["warnings"])
