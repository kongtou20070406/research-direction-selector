"""Track-2 regression tests: evidence placement, anti-blog-tone, guided diagnostics, figure fusion & review rubric."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "paper-figure-craft" / "scripts",
    ROOT / "skills" / "research-lead" / "scripts",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import review_panel as rp  # noqa: E402
from rds.doc import review_rubrics as rrl  # noqa: E402


def test_multifile_rhythm_invariance_and_review_rubric():
    # Multi-file `\input{}` splitting cannot erase NARR-AI-SLOP-RHYTHM
    p1 = "\\section{Intro}\nIt is worth noting that this plays a crucial role in the realm of models.\n"
    p2 = "\\section{Method}\nExtensive experiments demonstrate it serves as a powerful method.\n"
    single = pnc.check_narrative_texts([("main.tex", p1 + "\n" + p2)])
    split = pnc.check_narrative_texts([("s1.tex", p1), ("s2.tex", p2)])
    assert any(w.startswith("NARR-AI-SLOP-RHYTHM") for w in single["warnings"])
    assert any(w.startswith("NARR-AI-SLOP-RHYTHM") for w in split["warnings"])

    # Review rubric, venue calibration & single-pass [missing_inference] + compare prompt
    for v, expected in (("ACL", "Limitations"), ("MLSys", "wall-clock"), ("CVPR", "visual"), ("Nature", "broad scientific")):
        assert expected.lower() in rrl.venue_tradition_clause(v).lower()
    assert "[missing_inference]" in rrl.REVIEW_RUBRIC
    cmp_prompt = rp.build_compare_prompt("A", "B", venue="ACL")
    assert "Evidence-placement tie-break" in cmp_prompt and "Limitations" in cmp_prompt


def test_astra_track2_adversarial_counterexamples(tmp_path: Path):
    # 1. 5-dim subscore preservation: low question_tension/evidence_validity MUST block READY_TO_FREEZE
    bad_ev_reviews = [
        {"ok": True, "persona": f"r{i}", "score_6": 5.8, "subscores": {"method": 6.0, "novelty": 6.0, "exposition": 6.0, "question_tension": 1.0, "evidence_validity": 1.0}}
        for i in range(3)
    ]
    t_ev = rp.build_triage(bad_ev_reviews, freeze=True, panel_complete=True)
    assert t_ev["decision_state"] == "EVIDENCE_BLOCKED"
    assert t_ev["recommended_track"] == "track1_method_upgrade"
    assert t_ev["scoreboard"]["evidence_validity"] == 1.0
    assert t_ev["scoreboard"]["question_tension"] == 1.0
    assert set(t_ev["subscores"].keys()) >= {"method", "novelty", "exposition", "question_tension", "evidence_validity"}

    bad_qt_reviews = [
        {"ok": True, "persona": f"r{i}", "score_6": 5.5, "subscores": {"method": 5.5, "novelty": 5.5, "exposition": 5.5, "question_tension": 2.0, "evidence_validity": 5.5}}
        for i in range(3)
    ]
    t_qt = rp.build_triage(bad_qt_reviews, freeze=True, panel_complete=True)
    assert t_qt["decision_state"] == "STRUCTURE_REVISION"
    assert t_qt["recommended_track"] == "track2_structural_refactor"

    # Missing question_tension or evidence_validity MUST block freeze (INCOMPLETE_PANEL, never READY_TO_FREEZE)
    missing_dim_reviews = [
        {"ok": True, "persona": f"r{i}", "score_6": 6.0, "ai_slop_risk": "low", "subscores": {"method": 6.0, "novelty": 6.0, "exposition": 6.0}}
        for i in range(3)
    ]
    t_miss = rp.build_triage(missing_dim_reviews, freeze=True, panel_complete=True)
    assert t_miss["decision_state"] == "INCOMPLETE_PANEL"

    # 1 reviewer omitting ai_slop_risk MUST NOT freeze; all 5 dims + all low ai_slop_risk freezes cleanly
    partial_ai_reviews = [
        {"ok": True, "persona": "r1", "score_6": 5.2, "ai_slop_risk": "low", "subscores": {"method": 5.2, "novelty": 5.2, "exposition": 5.2, "question_tension": 5.2, "evidence_validity": 5.2}},
        {"ok": True, "persona": "r2", "score_6": 5.2, "subscores": {"method": 5.2, "novelty": 5.2, "exposition": 5.2, "question_tension": 5.2, "evidence_validity": 5.2}},
    ]
    assert rp.build_triage(partial_ai_reviews, freeze=True, panel_complete=True)["decision_state"] != "READY_TO_FREEZE"
    partial_ai_reviews[1]["ai_slop_risk"] = "low"
    assert rp.build_triage(partial_ai_reviews, freeze=True, panel_complete=True)["decision_state"] == "READY_TO_FREEZE"


def test_scientific_figure_craft_and_bilingual_collapsible_html(tmp_path: Path):
    from rds.doc import fig_audit as aft
    from rds.doc import bilingual as bh

    # 1. Native SVG fill-opacity / stroke-opacity, CSS comments, CSS vars & `box-shadow: none` allowed; HTML CSS `opacity: .5`, `50%`, `5e-1`, `box-shadow` blocked
    ok_svg_html = (
        '<html><style>@page{size:17cm 8cm;} /* box-shadow: 0 2px #000; opacity: 0.5; */ :root{--card-box-shadow: 0 2px #000;} '
        '.card{box-shadow: none; filter: none; opacity: 100%;} path.mesh{fill-opacity:.35;stroke-opacity:50%;}</style>'
        '<body><svg viewBox="0 0 480 220"><path class="mesh" d="M0 0 L10 10"/></svg></body></html>'
    )
    _, st_ok = aft._parse_html_nodes(ok_svg_html)
    assert st_ok["has_raster_css"] is False

    for bad_css in (
        '<html><style>.card{opacity:.5;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
        '<html><style>.card{opacity: 50%;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
        '<html><style>.card{opacity: 5e-1;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
        '<html><style>.card{box-shadow:0 2px 6px #000;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
    ):
        _, st_bad = aft._parse_html_nodes(bad_css)
        assert st_bad["has_raster_css"] is True, bad_css

    # 2. Single-column Easy-Read ctexart Chinese PDF builder (real external traversal targets, TeX injection defense, multi-dot stems, verbatim/abstract/pmatrix/paragraph preservation, _easyread exclusion)
    import json as _json, shutil as _shutil, subprocess as _sp
    from unittest import mock as _mock
    from rds.doc import gate as _pg

    # Real external files on disk outside pdir so traversal guards are genuinely tested
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9ccP\x0e\xef\x04\x00\x01\xa4\x01\x04\xf0=m\xc8\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    ext_tex = tmp_path / "outside_secret.tex"
    ext_tex.write_text("TOP_SECRET_LEAK_TOKEN\n", encoding="utf-8")
    ext_png = tmp_path / "outside_secret.png"
    ext_png.write_bytes(png_bytes)
    (tmp_path / "escape.png").write_bytes(png_bytes)

    pdir = tmp_path / "nested" / "easyread_paper"
    pdir.mkdir(parents=True)
    (pdir / "fig1.png").write_bytes(png_bytes)
    (pdir / "fig1.v2.png").write_bytes(png_bytes)
    (pdir / "refs.bib").write_text(
        "@string{cvpr = {CVPR 2016}}\n"
        "@inproceedings{he2016resnet,\n  author={He, Kaiming and Zhang, Xiangyu},\n  title={Deep Residual Learning},\n  booktitle=cvpr,\n  year={2016}\n}\n",
        encoding="utf-8",
    )
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\documentclass[twocolumn]{article}\n\\usepackage[review]{icml2025}\n"
        "\\newcommand{\\baseword}{Manifold}\n\\newcommand{\\ours}{\\baseword Net}\n\\DeclareMathOperator{\\proj}{Proj}\n"
        "\\title{Stable Updates on Manifolds}\n\\author{Test Author \\And Co Author}\n\\begin{document}\n\\maketitle\n"
        "\\begin{abstract}Lead abstract text.\n\\begin{equation}\\label{eq:abs}\nE = m c^2\n\\end{equation}\nTail abstract text.\\end{abstract}\n"
        "\\section{Introduction}\\label{sec:intro}\n"
        f"\\input {{{ext_tex.as_posix()}}}\n\\input {ext_tex.as_posix()}\n"
        "\\paragraph{Setup.}\nExisting models drift off the manifold~\\citep{he2016resnet} with $M = \\begin{pmatrix} 1 & 0 \\\\ 0 & 1 \\end{pmatrix}$ in Eq.~\\eqref{eq:upd}.\n"
        "\\begin{equation}\\label{eq:upd}\nx_{t+1} = \\proj(x_t + \\Delta_t)\n\\end{equation}\n"
        "\\begin{verbatim}\n% keep verbatim comment \\input{nope} \\includegraphics{nope} \\end{document}\n\\end{verbatim}\n"
        "\\begin{proposition}[Contraction]\\label{prop:c}\nStep norm stays bounded for all $t \\ge 1$.\n\\end{proposition}\n"
        "\\begin{itemize}\\item First contribution.\\item Second contribution.\\end{itemize}\n"
        "\\begin{figure*}\\includegraphics{fig1.v2}\\caption{Multi-dot figure stem test.}\\end{figure*}\n"
        f"\\begin{{figure}}\\includegraphics {{{ext_png.as_posix()}}}\\includegraphics*{{../../escape.png}}\\includegraphics{{C:secret.png}}\\caption{{Traversal guard test.}}\\end{{figure}}\n"
        "\\begin{table*}\\caption{Main comparison results.}\\begin{tabular}{lc}\\toprule Method & Acc\\\\\\midrule Base & 64.0\\%\\\\ \\ours & 85.3\\%\\\\\\bottomrule\\end{tabular}\\end{table*}\n"
        "\\bibliography {refs}\n\\end{document}\n",
        encoding="utf-8",
    )
    # Self-overwrite refusal (--out main.tex, --emit-tex main.tex, --emit-tex refs.bib)
    orig_main = main_tex.read_text(encoding="utf-8")
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(main_tex), "--no-compile", "--out", str(main_tex)]) == 2
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--no-compile", "--emit-tex", str(main_tex)]) == 2
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--no-compile", "--emit-tex", str(pdir / "refs.bib")]) == 2
    assert main_tex.read_text(encoding="utf-8") == orig_main

    # --export-pending -> edit JSON in-place (direct round-trip into --apply-zh!) + empty zh stays pending + special chars & TeX injection defense
    pend_p = tmp_path / "er_pending.json"
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--export-pending", str(pend_p)]) == 0
    pend_obj = _json.loads(pend_p.read_text(encoding="utf-8"))
    assert pend_obj["pending_count"] >= 9
    # Populate Chinese prose with &, #, %, ^, ~, $, {, }, _ AND an injection attempt (\typeout, \input, $\write18$) + empty zh entry
    pend_obj["pending"][0]["zh"] = "流形上的稳定更新（\\textbf{模型 A & B 在 #1 任务}）"
    pend_obj["pending"][1]["zh"] = "模型 A & B 在 #1 任务中提升 5%（a_b, x^2, ~100, \\$3, {k}）\\typeout{PWN_CACHE} $\\write18{calc}$"
    pend_obj["pending"][2]["zh"] = ""  # Empty string MUST stay pending!
    # Also translate the \paragraph heading to verify \paragraph{...} survives translated + --bilingual
    for u in pend_obj["pending"]:
        if u["kind"] == "paragraph":
            u["zh"] = "实验设置。"
    pend_p.write_text(_json.dumps(pend_obj, ensure_ascii=False), encoding="utf-8")
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--apply-zh", str(pend_p), "--bilingual", "--no-compile", "--title", "自定义标题 & #1 \\typeout{PWN_TITLE}", "--json"]) == 0
    # Default --no-compile MUST write real file to <paper_root>/_easyread/main_ZH_EasyRead.tex!
    er_tex_path = pdir / "_easyread" / "main_ZH_EasyRead.tex"
    assert er_tex_path.is_file()
    er_tex = er_tex_path.read_text(encoding="utf-8")
    assert "\\documentclass[zihao=5,a4paper,UTF8]{ctexart}" in er_tex and "\\linespread{1.45}" in er_tex and "left=1.8cm,right=1.8cm" in er_tex
    assert "{icml2025}" not in er_tex and "\\begin{figure*}" not in er_tex and "\\begin{table*}" not in er_tex
    assert "TOP_SECRET_LEAK_TOKEN" not in er_tex and ext_tex.as_posix() not in er_tex
    assert ext_png.as_posix() not in er_tex and "../../escape.png" not in er_tex and "C:secret.png" not in er_tex
    assert "\\includegraphics[" in er_tex and "]{fig1.v2}" in er_tex  # multi-dot stem resolved cleanly!
    assert er_tex.count("图件缺失或路径受限") == 3
    assert "E = m c^2" in er_tex and "\\label{eq:abs}" in er_tex  # nested equation inside abstract preserved!
    assert "% keep verbatim comment \\input{nope} \\includegraphics{nope} \\end{document}" in er_tex
    assert "\\begin{pmatrix} 1 & 0 \\\\ 0 & 1 \\end{pmatrix}" in er_tex
    assert "\\paragraph{实验设置。\\ {\\small\\normalfont\\ergray{(Setup.)}}}" in er_tex
    assert "模型 A \\& B 在 \\#1 任务中提升 5\\%" in er_tex
    assert "\\typeout{PWN_CACHE}" not in er_tex and "\\typeout{PWN_TITLE}" not in er_tex and "\\write18{calc}" not in er_tex
    assert "\\textbackslash{}typeout\\{PWN\\_CACHE\\}" in er_tex and "\\textbackslash{}typeout\\{PWN\\_TITLE\\}" in er_tex
    # Empty zh stayed pending and --apply-zh did NOT store pending_count/cache_path as fake hashes
    cache_obj = _json.loads((pdir / "zh_cache.json").read_text(encoding="utf-8"))["blocks"]
    assert "pending_count" not in cache_obj and "cache_path" not in cache_obj and pend_obj["pending"][2]["hash"] not in cache_obj
    # _easyread/*.tex MUST NOT trigger paper_gate single_tex_source!
    cfg_er = _pg.load_config(pdir)
    rep_er = _pg.Report()
    _pg.check_single_tex_source(pdir, _pg.load_sources(pdir, cfg_er), cfg_er, rep_er, allow_sorry=False)
    assert rep_er.errors == [], rep_er.errors

    # CI-always mocked subprocess tests: sandbox flags (-no-shell-escape, openin_any=p, timeout=120), timeout error, bibtex failure & missing bibtex
    seen_calls: list[tuple[list[str], dict]] = []
    def _fake_timeout(cmd, **kw):
        seen_calls.append((cmd, kw))
        raise _sp.TimeoutExpired(cmd, 120)
    with _mock.patch.object(bh.shutil, "which", return_value="/usr/bin/fake"), _mock.patch.object(bh.subprocess, "run", side_effect=_fake_timeout):
        r_to = bh.build_easyread_pdf(main_tex, paper_root=pdir, compile_pdf=True)
        assert r_to["ok"] is False and r_to["compiled"] is False and "timed out" in r_to["error"]
        assert "-no-shell-escape" in seen_calls[0][0] and seen_calls[0][1]["timeout"] == 120
        assert seen_calls[0][1]["env"]["openin_any"] == "p" and seen_calls[0][1]["env"]["openout_any"] == "p"
    def _fake_bad_bib(cmd, **kw):
        cwd = Path(kw["cwd"])
        if cmd[0] == "xelatex":
            (cwd / "paper.aux").write_text("\\citation{he2016resnet}\n\\bibdata{bib_0}\n", encoding="utf-8")
            return _sp.CompletedProcess(cmd, 0, stdout="", stderr="")
        return _sp.CompletedProcess(cmd, 2, stdout="Bad bib syntax", stderr="")
    with _mock.patch.object(bh.shutil, "which", return_value="/usr/bin/fake"), _mock.patch.object(bh.subprocess, "run", side_effect=_fake_bad_bib):
        r_bb = bh.build_easyread_pdf(main_tex, paper_root=pdir, compile_pdf=True)
        assert r_bb["ok"] is False and r_bb["compiled"] is False and "bibtex failed (rc=2)" in r_bb["error"]
    with _mock.patch.object(bh.shutil, "which", side_effect=lambda x: None if x == "bibtex" else "/usr/bin/fake"), _mock.patch.object(bh.subprocess, "run", side_effect=_fake_bad_bib):
        r_mb = bh.build_easyread_pdf(main_tex, paper_root=pdir, compile_pdf=True)
        assert r_mb["ok"] is False and "bibtex not found" in r_mb["error"]

    # Symlink escape check (via real symlink when OS permits, plus direct outside-path unit check)
    sym_dir = tmp_path / "sym_paper"
    sym_dir.mkdir()
    try:
        (sym_dir / "main.tex").symlink_to(ext_tex)
        assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sym_dir), "--no-compile"]) == 2
    except OSError:
        with _mock.patch.object(bh, "_is_within", return_value=False):
            (sym_dir / "main.tex").write_text("\\begin{document}Hi\\end{document}", encoding="utf-8")
            assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sym_dir), "--no-compile"]) == 2

    # R2 HIGHs: --export-pending/--cache/image/hard-link overwrite guards, math injection/currency/allowlist, macro DoS, malformed cache, missing .bib, nested latex/ & parser edge cases
    import os as _os, time as _time
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--export-pending", str(main_tex)]) == 2
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--export-pending", str(pdir / "refs.bib")]) == 2
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--apply-zh", str(pend_p), "--cache", str(pdir / "refs.bib"), "--no-compile"]) == 2
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--apply-zh", str(pend_p), "--cache", str(pdir / "fig1.v2.png"), "--no-compile"]) == 2
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--no-compile", "--emit-tex", str(pdir / "fig1.v2.png")]) == 2
    assert main_tex.read_text(encoding="utf-8") == orig_main
    hard_alias = tmp_path / "hard_alias_main.tex"
    try:
        _os.link(main_tex, hard_alias)
        assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--no-compile", "--emit-tex", str(hard_alias)]) == 2
        assert main_tex.read_text(encoding="utf-8") == orig_main
    except OSError:
        pass
    with _mock.patch.object(bh, "_is_link", return_value=True):
        assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--no-compile"]) == 2
    # Individual TeX math injection, ^^ hex escape, unescaped %, currency $3 & $5, and wildcard *cite* rejection
    for payload, forbidden in (
        ("$\\write18{id}$", "\\write18"), ("$\\openin0=secret.tex$", "\\openin0"),
        ("$\\catcode64=11$", "\\catcode64"), ("$\\@@input{secret}$", "\\@@input"),
        ("$x\\message{hi}$", "\\message"), ("$x\\everymath{bad}$", "\\everymath"),
        ("$x\\in^^70ut{secret}$", "^^70"), ("$95%$", "$95%$"),
        ("$3 & $5", "$3 & $5"), ("\\evilcite{he2016resnet}", "\\evilcite{"),
    ):
        san = bh._sanitize_zh_tex(payload)
        assert forbidden not in san, (payload, san)
    assert bh._sanitize_zh_tex("\\citep{he2016resnet}") == "\\citep{he2016resnet}"
    # Exponential macro bomb DoS guard + 8-deep chain invalidation
    bomb = {f"zz{i}": f"\\zz{i+1}\\zz{i+1}" for i in range(25)}
    bomb["zz25"] = "XX"
    t_b0 = _time.monotonic()
    exp_b = bh._expand_macros("\\zz0", bomb, {})
    assert (_time.monotonic() - t_b0) < 2.0 and len(exp_b) <= 65_536
    chain_a = {f"cm{i}": f"\\cm{i+1}" for i in range(8)}
    chain_a["cm8"] = "ValA"
    chain_b = {**chain_a, "cm8": "ValB"}
    assert bh._block_hash("See \\cm0.", m0=chain_a) != bh._block_hash("See \\cm0.", m0=chain_b)
    # Malformed zh_cache.json MUST fail cleanly without wiping file on --apply-zh
    bad_cache_dir = tmp_path / "bad_cache_paper"
    bad_cache_dir.mkdir()
    (bad_cache_dir / "main.tex").write_text("\\begin{document}Hello world.\\end{document}\n", encoding="utf-8")
    (bad_cache_dir / "zh_cache.json").write_text("{broken json", encoding="utf-8")
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(bad_cache_dir), "--apply-zh", str(pend_p), "--no-compile"]) == 2
    assert (bad_cache_dir / "zh_cache.json").read_text(encoding="utf-8") == "{broken json"
    # Missing .bib when .aux has \citation + \bibdata MUST fail (never silently skip bibtex)
    miss_bib_dir = tmp_path / "miss_bib_paper"
    miss_bib_dir.mkdir()
    (miss_bib_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}Cite~\\cite{ghost}.\\bibliography{missing_db}\\end{document}\n", encoding="utf-8")
    with _mock.patch.object(bh.shutil, "which", return_value="/usr/bin/fake"), _mock.patch.object(bh.subprocess, "run", side_effect=_fake_bad_bib):
        r_nobib = bh.build_easyread_pdf(miss_bib_dir / "main.tex", paper_root=miss_bib_dir, compile_pdf=True)
        assert r_nobib["ok"] is False and "Missing .bib" in r_nobib["error"]
    # Nested paper/latex/main.tex + paper/latex/refs.bib hash parity, listings, \verb|\end{document}|, \(pmatrix\), repeated \input, center+includegraphics
    nest = tmp_path / "nested_root"
    (nest / "latex").mkdir(parents=True)
    (nest / "latex" / "shared.tex").write_text("Shared block text.", encoding="utf-8")
    (nest / "latex" / "figx.png").write_bytes(png_bytes)
    (nest / "latex" / "refs.bib").write_text("@article{k1, author={Ada}, title={T}, year={2025}}\n", encoding="utf-8")
    (nest / "latex" / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "Code \\verb|\\end{document}| keeps going and \\(A=\\begin{pmatrix}1&0\\\\0&1\\end{pmatrix}\\) stays intact~\\cite{k1}.\n\n"
        "\\input{shared}\n\n\\input{shared}\n\n"
        "\\begin{center}\\includegraphics{figx}\\end{center}\n"
        "\\begin{lstlisting}\nx = 1\n\\end{lstlisting}\n"
        "\\bibliography{refs}\\end{document}\n", encoding="utf-8",
    )
    npend = tmp_path / "nest_pend.json"
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(nest), "--export-pending", str(npend)]) == 0
    np_obj = _json.loads(npend.read_text(encoding="utf-8"))
    assert not any("includegraphics" in u["en"] for u in np_obj["pending"])
    assert any("begin{pmatrix}" in u["en"] and "\\end{document}" in u["en"] for u in np_obj["pending"])
    for u in np_obj["pending"]:
        u["zh"] = f"译：{u['kind']}" + ("~\\cite{k1}" if "\\cite{k1}" in u["en"] else "")
    npend.write_text(_json.dumps(np_obj, ensure_ascii=False), encoding="utf-8")
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(nest), "--apply-zh", str(npend), "--no-compile", "--json"]) == 0
    ntex = (nest / "_easyread" / "main_ZH_EasyRead.tex").read_text(encoding="utf-8")
    assert "\\usepackage{listings}" in ntex and ntex.count("译：para") >= 3 and "\\includegraphics[" in ntex and "[待译]" not in ntex

    # Live xelatex compilation (when installed): Chinese &/# prose + multi-dot fig1.v2 + verbatim + abstract eq + inline pmatrix + malformed .bib failure
    if _shutil.which("xelatex"):
        assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(pdir), "--bilingual", "--json"]) == 0
        out_pdf = pdir / "_easyread" / "main_ZH_EasyRead.pdf"
        assert out_pdf.is_file() and out_pdf.stat().st_size > 4000 and out_pdf.read_bytes().startswith(b"%PDF-")
        # Real malformed .bib MUST fail live compilation (never silently pass!)
        bad_bib_dir = tmp_path / "bad_bib_live"
        bad_bib_dir.mkdir()
        (bad_bib_dir / "refs.bib").write_text("@article{badkey, author={A} year={2020}\n", encoding="utf-8")
        (bad_bib_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}See~\\cite{badkey}.\\bibliography{refs}\\end{document}\n", encoding="utf-8")
        assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(bad_bib_dir), "--json"]) == 2


def test_oneshot_brief_cross_checker_dedup_hero_lock_and_single_source_bilingual(tmp_path: Path):
    import json
    from rds.doc import bilingual as bh
    from rds.doc import review_readers as sb

    # 1. Pre-write One-Shot Section Craft Cards (`rds brief`)
    for sec in ("abstract", "intro", "method", "experiments", "conclusion", "figure1", "all"):
        b = sb.build_brief(sec, venue="icml")
        assert b["cards"]
        md = sb.format_brief_markdown(b)
        assert "Pre-AI anchor" in md and "LLM anti-pattern" in md
    assert __import__('rds.doc.review_readers', fromlist=['main_brief']).main_brief(["abstract", "--venue", "acl", "--json"]) == 0

    # 2. paper_gate runs narrative checks cleanly (plain_check runs separately without double-firing AI-slop)
    from rds.doc import gate as pg
    from rds.doc import audit_plain as pc
    gate_rep = pg.Report()
    gate_txt = "\\section{Intro}\nWe delve into manifold drift, and it is slightly lower yet competitive.\n"
    gate_src = pg.Src(rel="m.tex", path=tmp_path / "m.tex", text=gate_txt, orig=gate_txt)
    pg.check_prose_and_leaks([gate_src], {}, gate_rep, allow_sorry=True)
    assert sum(1 for w in gate_rep.warnings if "NARR-AI-SLOP-VOCAB" in w) == 1, gate_rep.warnings
    pc_codes = {f["code"] for f in pc.check_prose(gate_txt, venue="icml")["findings"]}
    assert "RHET-EVASIVE-SPIN" in pc_codes and "NARR-AI-SLOP-VOCAB" not in pc_codes

    # 3. Single-Source EN -> SHA-1 zh_cache.json + .bib author-year + \newcommand expansion + partial invalidation on edit
    sdir = tmp_path / "single_src"
    sdir.mkdir()
    (sdir / "refs.bib").write_text(
        "@inproceedings{he2016resnet,\n  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n  title={Deep Residual Learning},\n  year={2016}\n}\n",
        encoding="utf-8",
    )
    en_tex = sdir / "main.tex"
    en_tex.write_text(
        "\\documentclass{article}\n\\newcommand{\\ours}{Method-X}\n\\begin{document}\n"
        "\\title{Geometry of \\ours}\n"
        "\\begin{abstract}We project latent states via \\ours~\\cite{he2016resnet}.\\end{abstract}\n"
        "\\section{Introduction}\nFirst paragraph stays unchanged.\n\nSecond paragraph will be edited.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    pend_f = sdir / "pending.json"
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sdir), "--export-pending", str(pend_f)]) == 0
    pend = json.loads(pend_f.read_text(encoding="utf-8"))
    assert pend["pending_count"] >= 4
    trans = {u["hash"]: f"中文译文({u['kind']}): {u['en']}" for u in pend["pending"]}
    tr_f = sdir / "zh_batch.json"
    tr_f.write_text(json.dumps(trans, ensure_ascii=False), encoding="utf-8")
    er_single_tex = tmp_path / "single_src_easyread.tex"
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sdir), "--apply-zh", str(tr_f), "--no-compile", "--emit-tex", str(er_single_tex), "--json"]) == 0
    t1 = er_single_tex.read_text(encoding="utf-8")
    assert "中文译文(title)" in t1 and "\\cite{he2016resnet}" in t1 and "\\providecommand{\\ours}{Method-X}" in t1 and "[待译]" not in t1
    import shutil as _shutil2
    if _shutil2.which("xelatex"):
        assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sdir), "--json"]) == 0
        spdf = sdir / "_easyread" / "main_ZH_EasyRead.pdf"
        assert spdf.is_file() and spdf.read_bytes().startswith(b"%PDF-")
    cfg_s = pg.load_config(sdir)
    rep_s = pg.Report()
    pg.check_single_tex_source(sdir, pg.load_sources(sdir, cfg_s), cfg_s, rep_s, allow_sorry=False)
    assert rep_s.errors == [], rep_s.errors

    # Edit ONLY paragraph 2 -> paragraph 1 stays translated (0 drift), ONLY paragraph 2 becomes pending!
    en_tex.write_text(en_tex.read_text(encoding="utf-8").replace("Second paragraph will be edited.", "Second paragraph was revised cleanly."), encoding="utf-8")
    pend2_f = sdir / "pending2.json"
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sdir), "--export-pending", str(pend2_f)]) == 0
    pend2 = json.loads(pend2_f.read_text(encoding="utf-8"))
    assert pend2["pending_count"] == 1 and "revised cleanly" in pend2["pending"][0]["en"]

    # Edit macro (\ours) or chained macro or .bib (@string / @entrytype / year) -> ONLY affected blocks become pending!
    (sdir / "refs.bib").write_text(
        "@article{he2016resnet,\n  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n  title={Deep Residual Learning},\n  year={2016}\n}\n",
        encoding="utf-8",
    )
    pend_bib_f = sdir / "pending_bib.json"
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sdir), "--export-pending", str(pend_bib_f)]) == 0
    pend_bib = json.loads(pend_bib_f.read_text(encoding="utf-8"))
    assert any(u["kind"] == "abstract" for u in pend_bib["pending"]), pend_bib
    assert not any("First paragraph stays unchanged" in u["en"] for u in pend_bib["pending"])

    en_tex.write_text(
        en_tex.read_text(encoding="utf-8").replace("\\newcommand{\\ours}{Method-X}", "\\newcommand{\\base}{Method-Y}\n\\newcommand{\\ours}{\\base}"),
        encoding="utf-8",
    )
    pend_mac_f = sdir / "pending_mac.json"
    assert __import__('rds.doc.cli', fromlist=['main_bilingual']).main_bilingual([str(sdir), "--export-pending", str(pend_mac_f)]) == 0
    pend_mac = json.loads(pend_mac_f.read_text(encoding="utf-8"))
    assert any(u["kind"] == "title" and "Method-Y" in u["en"] for u in pend_mac["pending"]), pend_mac

    # 5. 3D occlusion guards (AST gate blocks comment/string/unused-import/uncalled-def bypasses; pixel gate catches opaque top/bot + 0% FP on vertical gradient)
    from rds.doc import fig_audit as aft
    for idx, bypass_code in enumerate([
        "from mpl_nature_style import style_3d_manifold_axes\nax = fig.add_subplot(111, projection='3d')\nax.plot_surface(U, V, Z)\n",
        "ax = fig.add_subplot(111, projection='3d')\nax.plot_surface(U, V, Z)  # computed_zorder=False\n",
        "ax = fig.add_subplot(111, projection='3d')\nnote = 'style_3d_manifold_axes(ax)'\nax.plot_surface(U, V, Z)\n",
        "def style_3d_manifold_axes(ax):\n    ax.computed_zorder = False\nax = fig.add_subplot(111, projection='3d')\nax.plot_surface(U, V, Z)\n",
        "ax = fig.add_subplot(111, projection='3d')\nif False:\n    ax.computed_zorder = False\nax.plot_surface(U, V, Z)\n",
    ]):
        bp = tmp_path / f"bad3d_{idx}.py"
        bp.write_text(bypass_code, encoding="utf-8")
        src_iss = aft._detect_source_quality_issues(bp, [])
        assert any("mplot3d_zorder_occlusion" in x for x in src_iss), (idx, src_iss)
    good3d_py = tmp_path / "good3d.py"
    good3d_py.write_text("ax = fig.add_subplot(111, projection='3d')\nstyle_3d_manifold_axes(ax)\nax.plot_surface(U, V, Z, zorder=1)\n", encoding="utf-8")
    assert not any("mplot3d_zorder_occlusion" in x for x in aft._detect_source_quality_issues(good3d_py, []))

    # 4-direction translucent + opaque top/bottom/left black occlusion vs lowercase steep vertical gradient (0% FP)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.patches import Rectangle
    from PIL import Image
    for mode, should_flag in (
        ("top_buried", True), ("bottom_buried", True), ("left_buried", True), ("right_buried", True),
        ("top_black", True), ("bottom_black", True), ("bottom_black_16pt_tight", True), ("left_black", True),
        ("clean_h_grad", False), ("clean_v_grad", False), ("clean_v_grad_lower", False), ("clean_straddle", False), ("clean_tight_bar", False),
    ):
        fig_t, ax_t = plt.subplots(figsize=(3.0, 1.4), dpi=180)
        ax_t.set_xlim(0, 1); ax_t.set_ylim(0, 1); ax_t.axis("off")
        if mode == "clean_h_grad":
            grad = np.linspace(0.35, 0.98, 120)[None, :]
            ax_t.imshow(np.repeat(grad, 40, axis=0), cmap="Blues_r", vmin=0.0, vmax=1.0, extent=[0.05, 0.95, 0.2, 0.8], aspect="auto", zorder=1)
            ax_t.text(0.5, 0.5, "Crisp Label", ha="center", va="center", fontsize=12, fontweight="bold", color="#000000", zorder=10)
        elif mode == "clean_v_grad":
            grad = np.linspace(0.35, 0.98, 60)[:, None]
            ax_t.imshow(np.repeat(grad, 120, axis=1), cmap="Blues_r", vmin=0.0, vmax=1.0, extent=[0.05, 0.95, 0.2, 0.8], aspect="auto", zorder=1)
            ax_t.text(0.5, 0.5, "Crisp Label", ha="center", va="center", fontsize=12, fontweight="bold", color="#000000", zorder=10)
        elif mode == "clean_v_grad_lower":
            grad = np.linspace(0.22, 1.0, 80)[:, None]
            ax_t.imshow(np.repeat(grad, 120, axis=1), cmap="gray", vmin=0.0, vmax=1.0, extent=[0.05, 0.95, 0.25, 0.75], aspect="auto", zorder=1)
            ax_t.text(0.5, 0.5, "minimum", ha="center", va="center", fontsize=16, fontfamily="serif", color="#000000", zorder=10)
        elif mode == "clean_straddle":
            ax_t.add_patch(Rectangle((0.05, 0.20), 0.45, 0.60, facecolor="#5DADE2", alpha=1.0, edgecolor="none", zorder=1))
            ax_t.text(0.5, 0.5, "Crisp Label", ha="center", va="center", fontsize=12, color="#000000", zorder=10)
        elif mode == "clean_tight_bar":
            ax_t.add_patch(Rectangle((0.20, 0.10), 0.60, 0.30, facecolor="#1f5a8f", alpha=1.0, edgecolor="none", zorder=1))
            ax_t.text(0.5, 0.5, "85.3%", ha="center", va="center", fontsize=12, color="#000000", zorder=10)
        elif mode == "top_buried":
            ax_t.text(0.5, 0.5, "Top Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.50), 0.8, 0.35, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "bottom_buried":
            ax_t.text(0.5, 0.5, "Bottom Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.15), 0.8, 0.35, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "left_buried":
            ax_t.text(0.5, 0.5, "Left Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.20), 0.40, 0.60, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "right_buried":
            ax_t.text(0.5, 0.5, "Right Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.50, 0.20), 0.40, 0.60, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "top_black":
            ax_t.text(0.5, 0.5, "Opaque Top", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.05, 0.50), 0.90, 0.40, facecolor="#050505", alpha=1.0, edgecolor="none", zorder=5))
        elif mode == "bottom_black":
            ax_t.text(0.5, 0.5, "Opaque Bot", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.05, 0.10), 0.90, 0.40, facecolor="#050505", alpha=1.0, edgecolor="none", zorder=5))
        elif mode == "bottom_black_16pt_tight":
            ax_t.text(0.5, 0.5, "minimum", ha="center", va="center", fontsize=16, color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.25, 0.40), 0.50, 0.13, facecolor="#000000", alpha=1.0, edgecolor="none", zorder=5))
        else:
            ax_t.text(0.5, 0.5, "Dark Cover", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.20), 0.40, 0.60, facecolor="#141414", alpha=1.0, edgecolor="none", zorder=5))
        p_pdf, p_png = tmp_path / f"{mode}.pdf", tmp_path / f"{mode}.png"
        fig_t.savefig(p_pdf, bbox_inches="tight", pad_inches=0.05)
        fig_t.savefig(p_png, dpi=180, bbox_inches="tight", pad_inches=0.05)
        plt.close(fig_t)
        arr_t = np.asarray(Image.open(p_png).convert("RGB"))
        occ = aft._detect_pdf_text_occlusion(p_pdf, arr_t)
        assert bool(occ) is should_flag, f"{mode}: {occ}"

    # Verify 0% FP on 1px-gap non-overlapping bar above/below "85.3%" at both 180 & 300 DPI
    for dpi in (180, 300):
        fig_r, ax_r = plt.subplots(figsize=(3.0, 1.4), dpi=dpi)
        ax_r.set_xlim(0, 1); ax_r.set_ylim(0, 1); ax_r.axis("off")
        ax_r.text(0.5, 0.5, "85.3%", ha="center", va="center", fontsize=12, color="#000000", zorder=1)
        rp = tmp_path / f"ref_gap_{dpi}.png"; fig_r.savefig(rp, dpi=dpi)
        al = (0.2126 * np.asarray(Image.open(rp).convert("RGB"))[:, :, 0] + 0.7152 * np.asarray(Image.open(rp).convert("RGB"))[:, :, 1] + 0.0722 * np.asarray(Image.open(rp).convert("RGB"))[:, :, 2]) / 255.0
        iy = np.flatnonzero(al.min(axis=1) < 0.5)
        inv = ax_r.transData.inverted()
        _, dy_bot = inv.transform((0, al.shape[0] - 1 - int(iy[-1])))
        _, dy_top = inv.transform((0, al.shape[0] - 1 - int(iy[0])))
        px_d = inv.transform((0, 1))[1] - inv.transform((0, 0))[1]
        plt.close(fig_r)
        for side in ("below", "above"):
            fig_g, ax_g = plt.subplots(figsize=(3.0, 1.4), dpi=dpi)
            ax_g.set_xlim(0, 1); ax_g.set_ylim(0, 1); ax_g.axis("off")
            ax_g.text(0.5, 0.5, "85.3%", ha="center", va="center", fontsize=12, color="#000000", zorder=1)
            ye = (dy_bot - 1.6 * px_d) if side == "below" else (dy_top + 1.6 * px_d)
            ax_g.add_patch(Rectangle((0.2, ye - (0.25 if side == "below" else 0.0)), 0.6, 0.25, facecolor="#1f5a8f", alpha=1.0, edgecolor="none", zorder=5))
            gp_pdf, gp_png = tmp_path / f"gap1_{dpi}_{side}.pdf", tmp_path / f"gap1_{dpi}_{side}.png"
            fig_g.savefig(gp_pdf); fig_g.savefig(gp_png, dpi=dpi); plt.close(fig_g)
            assert aft._detect_pdf_text_occlusion(gp_pdf, np.asarray(Image.open(gp_png).convert("RGB"))) == [], (dpi, side)

    # Verify 0% FP on clean white-on-black / white-on-navy inverted-polarity labels AND catch native PDF Times-Roman bottom 70%
    import fitz as _fitz
    for fn, bgc in (("helv", (0, 0, 0)), ("tiro", (0.12, 0.35, 0.56))):
        d_inv = _fitz.open(); p_inv = d_inv.new_page(width=200, height=80)
        p_inv.draw_rect(_fitz.Rect(10, 10, 190, 70), color=None, fill=bgc)
        p_inv.insert_text((40, 50), "White Label 85%", fontname=fn, fontsize=14, color=(1, 1, 1))
        ipdf = tmp_path / f"inv_{fn}.pdf"; d_inv.save(str(ipdf))
        ipix = p_inv.get_pixmap(dpi=180)
        iarr = np.frombuffer(ipix.samples, dtype=np.uint8).reshape(ipix.height, ipix.width, ipix.n)[:, :, :3]
        d_inv.close()
        assert aft._detect_pdf_text_occlusion(ipdf, iarr) == [], fn

    d_ref = _fitz.open(); p_ref = d_ref.new_page(width=200, height=80)
    p_ref.insert_text((40, 50), "minimum", fontname="tiro", fontsize=16, color=(0, 0, 0))
    rpix = p_ref.get_pixmap(dpi=180)
    rarr = np.frombuffer(rpix.samples, dtype=np.uint8).reshape(rpix.height, rpix.width, rpix.n)[:, :, :3]
    rlum = (0.2126 * rarr[:, :, 0] + 0.7152 * rarr[:, :, 1] + 0.0722 * rarr[:, :, 2]) / 255.0
    riy = np.flatnonzero(rlum.min(axis=1) < 0.5); rix = np.flatnonzero(rlum.min(axis=0) < 0.5)
    rsx, rsy = rpix.width / 200.0, rpix.height / 80.0
    ry0, ry1, rx0, rx1 = riy[0] / rsy, (riy[-1] + 1) / rsy, rix[0] / rsx, (rix[-1] + 1) / rsx
    d_ref.close()
    d_b70 = _fitz.open(); p_b70 = d_b70.new_page(width=200, height=80)
    p_b70.insert_text((40, 50), "minimum", fontname="tiro", fontsize=16, color=(0, 0, 0))
    p_b70.draw_rect(_fitz.Rect(rx0 - 2, ry1 - 0.70 * (ry1 - ry0), rx1 + 2, ry1 + 4), color=None, fill=(0, 0, 0))
    b70_pdf = tmp_path / "tiro_b70.pdf"; d_b70.save(str(b70_pdf))
    b70_pix = p_b70.get_pixmap(dpi=180)
    b70_arr = np.frombuffer(b70_pix.samples, dtype=np.uint8).reshape(b70_pix.height, b70_pix.width, b70_pix.n)[:, :, :3]
    d_b70.close()
    assert aft._detect_pdf_text_occlusion(b70_pdf, b70_arr), "tiro 16pt bottom 70% must be caught"

    d_t30 = _fitz.open(); p_t30 = d_t30.new_page(width=200, height=80)
    p_t30.insert_text((40, 50), "minimum", fontname="tiro", fontsize=16, color=(0, 0, 0))
    p_t30.draw_rect(_fitz.Rect(rx0 - 2, ry0 - 4, rx1 + 2, ry0 + 0.30 * (ry1 - ry0)), color=None, fill=(0, 0, 0))
    t30_pdf = tmp_path / "tiro_t30.pdf"; d_t30.save(str(t30_pdf))
    t30_pix = p_t30.get_pixmap(dpi=300)
    t30_arr = np.frombuffer(t30_pix.samples, dtype=np.uint8).reshape(t30_pix.height, t30_pix.width, t30_pix.n)[:, :, :3]
    d_t30.close()
    assert aft._detect_pdf_text_occlusion(t30_pdf, t30_arr), "tiro 16pt top 30% @ 300 DPI must be caught"

    # 6. Meta-chat skip guard blocks workflow/tooling meta-chat while preserving scientific research prompts mentioning writing style
    from rds.memory import frontier_align as rfa
    assert rfa.should_trigger_alignment("帮我优化一下写作风格和科研图美学，减少工作流摩擦") is False
    assert rfa.should_trigger_alignment("improve our paper writing style and figure aesthetics") is False
    assert rfa.should_trigger_alignment("propose a new method to study how writing style affects transformer calibration") is True
    assert rfa.should_trigger_alignment("研究写作风格对 Transformer 校准的影响") is True
    assert rfa.should_trigger_alignment("how does writing style affect transformer calibration?") is True
    pw_trig = json.loads((ROOT / "skills" / "paper-write" / "triggers.json").read_text(encoding="utf-8"))
    rev_sub = next(sr for sr in pw_trig["subroutes"] if sr["id"] == "revise")
    assert "Three-Track" in rev_sub["then"] and "Track 1" in rev_sub["then"] and "Track 2" in rev_sub["then"] and "Track 3" in rev_sub["then"]
