"""v7.10.0 tests: unified `rds` cockpit, nested workspace discovery, and Hypothesis invariant proofs.

Encodes historical defects and implicit invariants discovered across RDS v7 as
Hypothesis property tests (derandomized, database=None for zero disk cache residue).
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

_TEST_HYP_TMP = tempfile.TemporaryDirectory(prefix="rds_v710_hyp_")
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = _TEST_HYP_TMP.name
hypothesis = pytest.importorskip("hypothesis")
from hypothesis import configuration as _hc, given, settings, strategies as st  # noqa: E402

_hc.set_hypothesis_home_dir(Path(_TEST_HYP_TMP.name))

ROOT = Path(__file__).resolve().parents[1]
_PROP_SETTINGS = settings(max_examples=60, derandomize=True, database=None, deadline=None)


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


latex_text = _load("skills/paper-write/scripts/latex_text.py", "v710_latex_text")
polish_diff = _load("skills/paper-write/scripts/polish_diff.py", "v710_polish_diff")
verify_bib = _load("skills/paper-write/scripts/verify_bib.py", "v710_verify_bib")
review_panel = _load("skills/paper-write/scripts/review_panel.py", "v710_review_panel")
review_prompts = _load("skills/paper-write/scripts/review_panel_prompts.py", "v710_review_prompts")
render_html_svg = _load("skills/paper-figure-craft/scripts/render_html_svg.py", "v710_render_html_svg")
layout_audit = _load("skills/latex-typeset/scripts/layout_audit.py", "v710_layout_audit")
publish_shared = _load("extras/collab/publish_shared.py", "v710_publish_shared")
rds_workspace = _load("scripts/rds_workspace.py", "v710_rds_workspace")
rds_status = _load("scripts/rds_status.py", "v710_rds_status")
rds_cli = _load("scripts/rds_cli.py", "v710_rds_cli")


def _ref_strip_tex_comment_line(line: str) -> str:
    """Reference char-by-char TeX comment parser: `%` starts comment iff preceding `\\` count is even."""
    bs = 0
    for i, ch in enumerate(line):
        if ch == "\\":
            bs += 1
        elif ch == "%" and (bs % 2 == 0):
            return line[:i]
        else:
            bs = 0
    return line


# ---------------------------------------------------------------------------
# 1. Implicit-invariant & historical-bug Hypothesis property tests
# ---------------------------------------------------------------------------


@_PROP_SETTINGS
@given(st.text(alphabet="\\ab0% \t\n", min_size=0, max_size=80))
def test_prop_tex_comment_parity_strip_and_mask(src: str):
    expected = "\n".join(_ref_strip_tex_comment_line(ln) for ln in src.split("\n"))
    got_strip = latex_text.strip_tex_comments(src)
    assert got_strip == expected
    assert latex_text.strip_tex_comments(got_strip) == got_strip

    got_mask = latex_text.mask_tex_comments(src)
    assert len(got_mask) == len(src)
    assert got_mask.count("\n") == src.count("\n")
    assert latex_text.mask_tex_comments(got_mask) == got_mask
    # Concrete regression for `\\% comment` vs `\\%`
    assert latex_text.strip_tex_comments(r"a & b \\% TODO old 0.50") == r"a & b \\"
    assert latex_text.strip_tex_comments(r"50\% gain % comment") == r"50\% gain "


@_PROP_SETTINGS
@given(st.text(alphabet="\\abc% \n", min_size=0, max_size=80))
def test_prop_review_panel_strip_comments_idempotent(src: str):
    once = review_panel.strip_tex_comments(src)
    twice = review_panel.strip_tex_comments(once)
    assert twice == once
    # Every surviving `%` must be preceded by an odd number of backslashes
    for ln in once.splitlines():
        bs = 0
        for ch in ln:
            if ch == "\\":
                bs += 1
            elif ch == "%":
                assert bs % 2 == 1, f"unescaped % survived in {ln!r}"
                bs = 0
            else:
                bs = 0


@_PROP_SETTINGS
@given(
    raw_int=st.integers(min_value=1050, max_value=9850),
    dec=st.integers(min_value=0, max_value=3),
    dec_pct=st.integers(min_value=0, max_value=2),
    delta=st.floats(min_value=3.0, max_value=25.0, allow_nan=False, allow_infinity=False),
)
def test_prop_polish_diff_rounding_soundness_and_drift_rejection(raw_int: int, dec: int, dec_pct: int, delta: float):
    # Start from an exact 4-decimal source number; rounding cannot invent digits beyond source precision.
    val = raw_int / 10000.0
    old_set = {f"{val:.4f}"}
    rounded = f"{val:.{dec}f}"
    as_pct = f"{val * 100.0:.{dec_pct}f}%"
    assert polish_diff.number_explained_by_old(rounded, old_set) is True
    assert polish_diff.number_explained_by_old(as_pct, old_set) is True
    fabricated = f"{val * 100.0 + delta:.1f}%"
    assert polish_diff.number_explained_by_old(fabricated, old_set) is False


@_PROP_SETTINGS
@given(
    score=st.floats(min_value=0.20, max_value=0.95, allow_nan=False, allow_infinity=False),
    cite_key=st.from_regex(r"[a-z]{4,8}202[0-6]", fullmatch=True),
)
def test_prop_polish_diff_multifile_equivalence(score: float, cite_key: str):
    """Multi-file main.tex + sections/*.tex MUST yield identical facts to a single-file draft."""
    s_txt = f"{score:.4f}"
    body = (
        f"\\section{{Results}}\n"
        f"Prior work \\cite{{{cite_key}}} gets 0.1200; ours gets {s_txt}.\n"
        f"\\begin{{equation}}\ny = x + {s_txt}\n\\end{{equation}}\n"
        f"\\begin{{tabular}}{{lc}}\nOurs & {s_txt} \\\\\n\\end{{tabular}}\n"
    )
    single = f"\\documentclass{{article}}\n\\begin{{document}}\n{body}\n\\end{{document}}\n"
    multi = (
        "\\documentclass{article}\n\\begin{document}\n\\input{sections/res}\n\\end{document}\n"
        + polish_diff._FILE_BOUNDARY
        + body
    )
    assert polish_diff.extract_facts(single) == polish_diff.extract_facts(multi)


@_PROP_SETTINGS
@given(
    year=st.integers(min_value=1990, max_value=2026),
    fake_year=st.integers(min_value=1900, max_value=1989),
    surname=st.from_regex(r"[A-Z][a-z]{3,8}", fullmatch=True),
)
def test_prop_verify_bib_parser_resists_embedded_equals_and_braced_quotes(year: int, fake_year: int, surname: str):
    bib = (
        f'@inproceedings{{k1,\n'
        f'  author = "{surname}, Schr{{\\"o}}dinger",\n'
        f'  url = {{https://example.org/?year={fake_year}&doi=10.0000/fake}},\n'
        f'  title = {{When x = 0 and y = 1 Matter for LLM}},\n'
        f'  booktitle = {{International Conference on Machine Learning}},\n'
        f'  year = {{{year}}}\n'
        f'}}\n'
    )
    entries = verify_bib.parse_bibtex(bib)
    assert len(entries) == 1
    e = entries[0]
    assert e["fields"]["year"] == str(year)
    assert "doi" not in e["fields"]
    assert "Schr" in e["authors"][0] and "dinger" in e["authors"][0]


@_PROP_SETTINGS
@given(
    words=st.lists(
        st.sampled_from(["Attention", "LLM", "RoPE", "2D-CNN", "ResNet-50", "{BERT}", "neural", "x86", "GPT-4:", "a}b"]),
        min_size=1,
        max_size=8,
    )
)
def test_prop_verify_bib_title_casing_and_author_idempotent(words: list[str]):
    title = " ".join(words)
    once = verify_bib._protect_title_casing(title)
    twice = verify_bib._protect_title_casing(once)
    assert twice == once
    assert once.replace("{", "").replace("}", "") == title.strip().replace("{", "").replace("}", "")

    # 3-part BibTeX author "Last, Jr., First" must also be strictly idempotent
    a1 = verify_bib._tex_escape_author("Smith, Jr., John")
    assert verify_bib._tex_escape_author(a1) == a1
    assert "," not in a1


@_PROP_SETTINGS
@given(
    os_note=st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 .;_/-", min_size=1, max_size=24),
    hex_val=st.from_regex(r"[0-9A-Fa-f]{2,20}", fullmatch=True),
)
def test_prop_pdf_metadata_scrub_conserves_length_and_handles_nested_parens(os_note: str, hex_val: str):
    os_b = os_note.encode("ascii")
    raw = (
        b"%PDF-1.4\n1 0 obj << /Creator (Mozilla/5.0 (" + os_b + b") HeadlessChrome/124.0) "
        b"/Producer (Skia/PDF m124 (" + os_b + b")) "
        b"/CreationDate (D:20261207100000+00'00') "
        b"/Title <" + hex_val.encode("ascii") + b"> >> endobj\n"
    )
    clean = render_html_svg._blank_pdf_info_bytes(raw)
    assert len(clean) == len(raw)
    assert render_html_svg._blank_pdf_info_bytes(clean) == clean
    for bad in (b"CreationDate", b"HeadlessChrome", b"Skia/PDF", b"/Creator", b"/Producer", b"/Title"):
        assert bad not in clean


@_PROP_SETTINGS
@given(
    words=st.lists(st.from_regex(r"[a-z]{3,8}", fullmatch=True), min_size=3, max_size=10),
    cmt=st.from_regex(r"[a-z ]{2,15}", fullmatch=True),
)
def test_prop_layout_audit_prose_invariant_to_layout_and_comments(words: list[str], cmt: str):
    plain = " ".join(words)
    decorated = f"\\small\n\\vspace{{-3pt}}\n{words[0]}  {words[1]} \\\\% {cmt}\n" + "   ".join(words[2:]) + f"\n% {cmt}\n"
    assert layout_audit._normalize_prose(decorated) == layout_audit._normalize_prose(plain)
    mutated = plain + " extra"
    assert layout_audit._normalize_prose(mutated) != layout_audit._normalize_prose(plain)


@pytest.mark.parametrize("order", ["AB", "BA"])
@pytest.mark.parametrize("slot", ["A", "B", "tie", "none"])
def test_prop_pairwise_slot_involution_and_triage_invariants(order: str, slot: str):
    def _map(ord_s: str, raw_s: str) -> str:
        if raw_s not in ("A", "B"):
            return raw_s.lower()
        return "new" if raw_s == ("A" if ord_s == "AB" else "B") else "old"

    inv_order = "BA" if order == "AB" else "AB"
    inv_slot = {"A": "B", "B": "A"}.get(slot, slot)
    assert _map(order, slot) == _map(inv_order, inv_slot)

    # Error reviews MUST never masquerade as ready_to_freeze
    assert review_prompts.build_triage([], None)["recommended_gate"] == "review_error"
    assert review_prompts.build_triage([{"ok": False, "error": "timeout"}], None)["recommended_gate"] == "review_error"
    # Any major/fatal evidence blocker MUST force return_to_experiment_loop
    t = review_prompts.build_triage([{
        "ok": True,
        "claim_alignment": "matched",
        "blockers": [
            {"kind": "clarity", "severity": "minor", "location": "§1", "issue": "tighten phrasing"},
            {"kind": "missing_evidence", "severity": "major", "location": "§5", "issue": "add 3-seed baseline"},
        ],
    }])
    assert t["recommended_gate"] == "return_to_experiment_loop"


def test_prop_publish_shared_unc_fast_and_zero_leak(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    inside = (root / "notes/a.md").as_posix()
    t0 = time.perf_counter()
    res = publish_shared._shared_evidence(
        [
            "card/001",
            inside,
            r"\\nonexistent-unc-host\share\secret.md",
            "//nonexistent-unc-host/share/secret2.md",
            "Z:/foreign/secret3.md",
            "/" + "home/alice/secret4.md",
        ],
        root.resolve(),
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 500.0, f"UNC sanitization stalled for {elapsed_ms:.1f} ms"
    assert res == ["card/001", "notes/a.md"]


# ---------------------------------------------------------------------------
# 2. Unified `rds` cockpit & workspace discovery end-to-end tests
# ---------------------------------------------------------------------------


def test_workspace_nested_depth4_discovery_focus_ranking_and_pruning(tmp_path):
    proj = tmp_path / "my_research"
    (proj / ".agents").mkdir(parents=True)
    (proj / ".agents/brief.json").write_text(json.dumps({"name": "demo", "mode": "program"}), encoding="utf-8")
    (proj / "STATUS.md").write_text("- 当前主攻：Paper-Beta world model rollout\n", encoding="utf-8")

    # Distractors that MUST be pruned
    (proj / "lit/other_paper").mkdir(parents=True)
    (proj / "lit/other_paper/main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    (proj / "research_outputs/figures_2026").mkdir(parents=True)
    (proj / "research_outputs/figures_2026/fig1.tex").write_text("\\begin{tikzpicture}\\end{tikzpicture}\n", encoding="utf-8")

    # Two nested depth-3/4 papers: focus mentions Paper-Beta so Paper-Beta MUST win
    p_alpha = proj / "drafts/Paper-Alpha/latex"
    p_beta = proj / "drafts/Paper-Beta/latex"
    for p, name in ((p_alpha, "alpha.tex"), (p_beta, "beta.tex")):
        p.mkdir(parents=True)
        (p / "paper_gate.json").write_text(json.dumps({"main_tex": name}), encoding="utf-8")
        (p / name).write_text("\\documentclass{article}\n\\bibliography{refs}\n\\begin{document}\nHi.\n\\end{document}\n", encoding="utf-8")
        (p / "refs.bib").write_text("@article{a, title={T}, year={2025}}\n", encoding="utf-8")

    ws = rds_workspace.discover_workspace(proj)
    assert Path(ws["paper_dir"]).resolve() == p_beta.resolve()
    assert Path(ws["main_tex"]).name == "beta.tex"
    assert Path(ws["bib"]).name == "refs.bib"

    # Invoking from inside a nested section dir of Paper-Alpha locks onto Paper-Alpha
    sec_dir = p_alpha / "sections_en"
    sec_dir.mkdir()
    ws_sub = rds_workspace.discover_workspace(sec_dir)
    assert Path(ws_sub["paper_dir"]).resolve() == p_alpha.resolve()


def test_rds_cockpit_full_hitl_polish_and_status_transitions(tmp_path, capsys):
    proj = tmp_path / "paper_proj"
    paper = proj / "paper"
    sec = paper / "sections"
    sec.mkdir(parents=True)
    (proj / ".agents").mkdir()
    (proj / ".agents/brief.json").write_text(json.dumps({"name": "paper_proj", "mode": "paper"}), encoding="utf-8")
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")
    (paper / "main.tex").write_text(
        "\\documentclass{article}\n\\title{Clean Paper}\n\\begin{document}\n\\input{sections/body}\n\\bibliography{refs}\n\\end{document}\n",
        encoding="utf-8",
    )
    body_p = sec / "body.tex"
    body_p.write_text(
        "\\section{Introduction}\nOur method achieves 0.6214 accuracy \\cite{smith2024}.\n"
        "\\begin{tabular}{lc}\nOurs & 0.6214 \\\\\n\\end{tabular}\n",
        encoding="utf-8",
    )
    (paper / "refs.bib").write_text(
        "@inproceedings{smith2024,\n  author = {Smith, Alice},\n  title = {Scaling LLM},\n"
        "  booktitle = {International Conference on Machine Learning},\n  year = {2024}\n}\n",
        encoding="utf-8",
    )

    # 1. Initial status -> recommends `rds pitch`
    assert rds_cli.main(["status", str(proj), "--json"]) == 0
    st0 = json.loads(capsys.readouterr().out)
    assert st0["next_action"]["command"] == "rds pitch"

    # 2. Dry-run pitch works with zero explicit --out-dir
    assert rds_cli.main(["pitch", str(proj), "--dry-run"]) == 0
    pitch_dry = json.loads(capsys.readouterr().out)
    assert pitch_dry["mode"] == "pitch"

    # 3. Zero-git polish lock workflow: polish-start -> valid rounding -> gate --polish PASS -> compare dry-run
    assert rds_cli.main(["polish-start", str(proj)]) == 0
    capsys.readouterr()
    assert rds_cli.main(["status", str(proj), "--json"]) == 0
    st_lock = json.loads(capsys.readouterr().out)
    assert st_lock["next_action"]["command"] == "rds polish-check --json"
    assert st_lock["next_action"]["requires_human"] is False

    body_p.write_text(
        "\\section{Introduction}\nOur method achieves 62\\% accuracy \\cite{smith2024}.\n"
        "\\begin{tabular}{lc}\nOurs & 0.6214 \\\\\n\\end{tabular}\n",
        encoding="utf-8",
    )
    assert rds_cli.main(["gate", str(proj), "--polish"]) == 0
    assert "POLISH DIFF [PASS]" in capsys.readouterr().out

    # Zero-arg `rds review --compare --dry-run` auto-uses active polish snapshot!
    assert rds_cli.main(["review", str(proj), "--compare", "--dry-run"]) == 0
    cmp_dry = json.loads(capsys.readouterr().out)
    assert cmp_dry["mode"] == "compare" and cmp_dry["llm_calls_planned"] == 1

    # Negative: silently altering a table number inside sections/ MUST be blocked!
    body_p.write_text(
        "\\section{Introduction}\nOur method achieves 62\\% accuracy \\cite{smith2024}.\n"
        "\\begin{tabular}{lc}\nOurs & 0.9999 \\\\\n\\end{tabular}\n",
        encoding="utf-8",
    )
    assert rds_cli.main(["gate", str(proj), "--polish"]) == 1
    assert "TABLE_ROW_CHANGED" in capsys.readouterr().out

    # Clear polish snapshot
    assert rds_cli.main(["polish-done", str(proj)]) == 0
    assert "POLISH SNAPSHOT CLEARED" in capsys.readouterr().out

    # 4. `rds bib --fix-dblp --offline` + `rds typeset --snapshot` / `--verify`
    assert rds_cli.main(["bib", str(paper / "refs.bib"), "--fix-dblp", "--offline"]) == 0
    capsys.readouterr()
    dblp_out = paper / "refs_dblp.bib"
    assert dblp_out.is_file() and "{ICML}" in dblp_out.read_text(encoding="utf-8")

    assert rds_cli.main(["typeset", str(paper / "main.tex"), "--snapshot"]) == 0
    capsys.readouterr()
    assert rds_cli.main(["typeset", str(paper / "main.tex"), "--verify"]) == 0
    capsys.readouterr()


def test_v710_cockpit_triggers_cross_skill_non_collision():
    """New rds cockpit cues route cleanly to their owning skill with zero cross-skill hijacking."""
    sr = _load("scripts/skill_router.py", "v710_skill_router")
    trig = sr.load_triggers([ROOT / "skills"])
    cases = (
        ("运行 rds pitch 做 Page-1 冷读并跑 polish_diff 检查润色", "paper-write", {"paper-figure-craft", "latex-typeset"}),
        ("用 rds fig html 和 render_html_svg 把机理图导出纯矢量 PDF", "paper-figure-craft", {"paper-write", "latex-typeset"}),
        ("跑 rds typeset 检查双栏排版溢出与三线表", "latex-typeset", {"paper-write", "paper-figure-craft"}),
    )
    for prompt, expected, forbidden in cases:
        skills = [m["skill"] for m in sr.route(prompt, trig)]
        assert expected in skills, (prompt, skills)
        assert not (forbidden & set(skills)), (prompt, skills)
    assert not (ROOT / ".hypothesis").exists()
