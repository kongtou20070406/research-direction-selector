import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import paper_gate as gate


def test_approved_aliases_have_the_same_preview_and_fix():
    cfg = {"terms": [["chunk context", "ACC"], ["global chunk context", "Adaptive Chunk Context"],
                     ["legacy exchange", "global chunk context"], ["short name", "Short Name"]],
           "protect_phrases": ["Short Name"]}
    prose = ("Global\nchunk context and legacy exchange. Adaptive Chunk Context. short name.\n"
             r"$chunk context$ \cite{chunk context} \texttt{chunk context} \verb|chunk context| "
             r"\(chunk context\) global $x$ context.")
    src = gate.Src(Path("method.tex"), "body", prose)
    preview = gate.Report()
    gate.fix_terms([src], cfg, preview, False)
    assert src.text == prose and len(preview.errors) == 3
    fixed = gate.Report()
    gate.fix_terms([src], cfg, fixed, True)
    assert fixed.fixes == preview.fixes
    assert src.text.splitlines()[0] == "Adaptive Chunk Context and Adaptive Chunk Context. Adaptive Chunk Context. Short Name."
    assert src.text.splitlines()[-1] == prose.splitlines()[-1]
    again = gate.Report()
    gate.fix_terms([src], cfg, again, True)
    assert not again.fixes


@pytest.mark.parametrize("cfg", [
    {"terms":[["old term","New A"],["Old Term","New B"]]},
    {"terms":[["left","right"],["right","left"]]},
    {"terms":[["old term","New A"]], "term_context":{"old term":{"canonical":"New A","note":"read in context"}}},
])
def test_conflicting_glossary_cannot_write(cfg):
    src = gate.Src(Path("method.tex"),"body","old term left")
    with pytest.raises(ValueError):
        gate.fix_terms([src], cfg, gate.Report(), True)
    assert src.text == "old term left"


def test_reviewed_descriptive_term_reports_context_and_preserves_qualifiers():
    cfg = {"term_context":{"synchronous 2D propagation":{"canonical":"SNP","note":"A property or a module."}}}
    text = "Prior work used synchronous 1D propagation.\nWe study synchronous 2D propagation on a grid."
    src = gate.Src(Path("analysis.tex"), "body", text)
    report = gate.Report()
    gate.fix_terms([src], cfg, report, True)
    assert src.text == text and not report.errors and not report.fixes
    assert len(report.infos) == 1 and "analysis.tex:2" in report.infos[0] and "2D" in report.infos[0]


def test_chktex_delegation_collects_warnings_and_skips_when_missing(tmp_path, monkeypatch):
    (tmp_path / "main.tex").write_text(r"\documentclass{article}\begin{document}Hi\end{document}", encoding="utf-8")
    rep_none = gate.Report()
    monkeypatch.setattr(gate.shutil, "which", lambda _: None)
    gate.check_chktex(tmp_path, {"main_tex": "main.tex"}, rep_none)
    assert rep_none.warnings == []

    rep_hit = gate.Report()
    monkeypatch.setattr(gate.shutil, "which", lambda name: "/usr/bin/chktex" if name == "chktex" else None)
    monkeypatch.setattr(
        gate.subprocess, "run",
        lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="main.tex:1:W9:`)' expected\n"),
    )
    gate.check_chktex(tmp_path, {"main_tex": "main.tex"}, rep_hit)
    assert len(rep_hit.warnings) == 1 and "chktex" in rep_hit.warnings[0]


def test_writer_receipt_tracks_final_passages_and_survives_a_clean_retry(tmp_path, monkeypatch, capsys):
    sections = tmp_path / "sections"
    sections.mkdir()
    (tmp_path / "main.tex").write_text(r"\input{sections/method}", encoding="utf-8")
    src = sections / "method.tex"
    src.write_text("The global\nchunk context is active. A spare name appears here.", encoding="utf-8")
    cfg = {"main_tex":"main.tex", "terms":[["global chunk context","ACC"],["spare name","other name"]],
           "acronyms":{"ACC":"Adaptive Chunk Context"}}
    (tmp_path / "paper_gate.json").write_text(json.dumps(cfg), encoding="utf-8")
    def invoke(*flags):
        monkeypatch.setattr(sys, "argv", ["paper_gate",str(tmp_path),*flags])
        return gate.main(), capsys.readouterr().out
    code, preview = invoke()
    assert code == 1 and "PAPER_GATE_AUTOFIX_APPLIED" not in preview
    code, fixed = invoke("--fix")
    assert code == 0 and fixed.startswith("PAPER_GATE_AUTOFIX_APPLIED")
    assert "撰稿模型请复核本次自动替换" in (tmp_path/"paper_gate_report.md").read_text(encoding="utf-8")
    receipt, = (tmp_path/".gate_backup").glob("*/writer_review.json")
    saved = receipt.read_bytes()
    payload = json.loads(saved)
    assert payload["event"] == "PAPER_GATE_AUTOFIX_APPLIED"
    assert {e["kind"] for e in payload["edits"]} == {"terms","acronym"}
    term = next(e for e in payload["edits"] if e["before"] == "global\nchunk context")
    assert (term["after"],term["file"],term["line"],term["column"]) == ("ACC","sections/method.tex",1,5)
    assert term["context_after"] == "The Adaptive Chunk Context (ACC) is active."
    last = next(e for e in payload["edits"] if e["before"] == "spare name")
    assert src.read_text(encoding="utf-8")[last["column"]-1:].startswith("other name")
    assert last["context_after"] == "A other name appears here."
    code, retry = invoke("--fix")
    assert code == 0 and "PAPER_GATE_AUTOFIX_APPLIED" not in retry and receipt.read_bytes() == saved
    # A subsequent run with an unrelated compile failure must still tell the writer about committed edits.
    src.write_text("One spare name appears here.", encoding="utf-8")
    def fail_compile(paper,cfg,report):
        report.errors.append("compile failed in test")
        return False
    monkeypatch.setattr(gate,"compile_paper",fail_compile)
    code, failed = invoke("--fix","--compile")
    assert code == 1 and failed.startswith("PAPER_GATE_AUTOFIX_APPLIED")
    assert len(list((tmp_path/".gate_backup").glob("*/writer_review.json"))) == 2


def test_audit_scars_flags_high_salience_self_sabotage_and_neg_checklists(tmp_path):
    abs_p = tmp_path / "00_abstract.tex"
    abs_p.write_text(
        "We introduce an 8x8 sparse-block inference method for 1500x1500 segmentation. "
        "However, the CI crosses zero on one benchmark and the rival is faster.\n",
        encoding="utf-8",
    )
    method_p = tmp_path / "03_method.tex"
    method_p.write_text(
        "Our model uses zero EMA / zero halting head / zero step clock. "
        "This is not an end-to-end guarantee. Again, it is not an end-to-end bound.\n",
        encoding="utf-8",
    )
    concl_p = tmp_path / "06_conclusion.tex"
    concl_p.write_text(
        "\\section{Conclusion}\n"
        "Uniform damping already closes most of the schedule gap over BaselineA. "
        "Our sparse block inference runs 5.4x faster on A100.\n",
        encoding="utf-8",
    )
    srcs = [
        gate.Src(abs_p, "abstract", abs_p.read_text(encoding="utf-8")),
        gate.Src(method_p, "body", method_p.read_text(encoding="utf-8")),
        gate.Src(concl_p, "body", concl_p.read_text(encoding="utf-8")),
    ]
    rep = gate.Report()
    gate.check_audit_scars(srcs, {"conclusion_file": "06_conclusion.tex"}, rep)
    joined = "\n".join(rep.warnings)
    assert "high-salience abstract ending" in joined
    assert "high-salience conclusion opening" in joined
    assert "piled non-feature checklist" in joined
    assert "not-an-end-to-end/bound disclaimer" in joined

    # Clean narrative with trade-off kept in Experiments produces zero warnings.
    clean_abs = tmp_path / "clean_abs.tex"
    clean_abs.write_text(
        "We introduce an 8x8 sparse-block inference method for 1500x1500 images, "
        "reaching 5.46x speedup on A100 and +1.19 pp seam F1.\n",
        encoding="utf-8",
    )
    clean_exp = tmp_path / "04_exp.tex"
    clean_exp.write_text(
        "On local roads, fixed-window attention saves 10% latency while smooth decay avoids radius tuning.\n",
        encoding="utf-8",
    )
    clean_concl = tmp_path / "clean_conclusion.tex"
    clean_concl.write_text(
        "\\section{Conclusion}\n"
        "Distance-sparse 8x8 tiling enables full-frame inference without stitching.\n",
        encoding="utf-8",
    )
    rep_clean = gate.Report()
    gate.check_audit_scars(
        [
            gate.Src(clean_abs, "abstract", clean_abs.read_text(encoding="utf-8")),
            gate.Src(clean_exp, "body", clean_exp.read_text(encoding="utf-8")),
            gate.Src(clean_concl, "body", clean_concl.read_text(encoding="utf-8")),
        ],
        {"conclusion_file": "clean_conclusion.tex"},
        rep_clean,
    )
    assert rep_clean.warnings == []

    # Comma-separated non-feature checklist & strict_high_salience error promotion + venue section order.
    comma_p = tmp_path / "01_intro.tex"
    comma_p.write_text(
        "\\section{Method}\nOur design uses zero step-index input, zero halting head, zero EMA.\n"
        "\\section{Related Work}\nPrior work.\n\\section{Experiments}\nResults.\n\\section{Conclusion}\nDone.\n",
        encoding="utf-8",
    )
    rep_strict = gate.Report()
    gate.check_audit_scars(
        [gate.Src(abs_p, "body", abs_p.read_text(encoding="utf-8")),
         gate.Src(comma_p, "body", comma_p.read_text(encoding="utf-8"))],
        {}, rep_strict, strict_high_salience=True,
    )
    gate.check_section_order([gate.Src(comma_p, "body", comma_p.read_text(encoding="utf-8"))], {"venue": "icml"}, rep_strict)
    assert any("high-salience abstract ending" in e for e in rep_strict.errors)
    assert any("piled non-feature checklist" in w for w in rep_strict.warnings)
    assert any("section-order" in w and "Related Work placed between Method and Experiments" in w for w in rep_strict.warnings)


def test_check_bundle_failure_exits_nonzero_even_with_paper_dir(tmp_path, monkeypatch, capsys):
    import io
    import zipfile

    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("\\input{intro}\n", encoding="utf-8")
    (paper / "intro.tex").write_text("\\section{Introduction}\nClean text.\n", encoding="utf-8")
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")

    bad_zip = tmp_path / "bad.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("main.tex", "leaked key sk-proj-1234567890abcdefghij\n")
    bad_zip.write_bytes(buf.getvalue())

    monkeypatch.setattr(sys, "argv", ["paper_gate", str(paper), "--check-bundle", str(bad_zip)])
    code = gate.main()
    out = capsys.readouterr().out
    assert code == 1
    assert json.loads(out)["ok"] is False


def test_high_salience_splitter_cjk_abbreviations_and_passive_rivals(tmp_path):
    # 1. ZH 5-sentence continuous conclusion (no spaces after 。): caveat in sentence #5 must NOT trip conclusion opening.
    zh_concl = tmp_path / "06_conclusion.tex"
    zh_concl.write_text(
        "\\section{结论}\n"
        "第一句总结核心机制。第二句给出主要收益。第三句说明稳定性。第四句概述适用范围。"
        "第五句作为局限说明本文仍落后于端到端稠密基线。\n",
        encoding="utf-8",
    )
    # 2. Passive rival comparisons (EN + ZH) must NOT be flagged under strict_high_salience.
    pos_abs = tmp_path / "00_abstract.tex"
    pos_abs.write_text(
        "Where prior work falls short, our architecture preserves stability. "
        "Existing baselines are outperformed by our method across all five tasks.\n",
        encoding="utf-8",
    )
    pos_zh_abs = tmp_path / "00_abstract_zh.tex"
    pos_zh_abs.write_text(
        "现有方法在长程预测上落后于真实仿真，而本文模型显著降低了累计误差。\n",
        encoding="utf-8",
    )
    rep_ok = gate.Report()
    gate.check_audit_scars(
        [
            gate.Src(zh_concl, "body", zh_concl.read_text(encoding="utf-8")),
            gate.Src(pos_abs, "abstract", pos_abs.read_text(encoding="utf-8")),
            gate.Src(pos_zh_abs, "abstract", pos_zh_abs.read_text(encoding="utf-8")),
        ],
        {"conclusion_file": "06_conclusion.tex"},
        rep_ok,
        strict_high_salience=True,
    )
    assert rep_ok.errors == [] and rep_ok.warnings == []

    # 3. EN caveat with abbreviations (e.g., Tab., Sec., Fig.) and line-wrapped gap MUST still be caught!
    bad_abs = tmp_path / "bad_abstract.tex"
    bad_abs.write_text(
        "We present an iterative state estimator. "
        "However, our method falls short of strong baselines (see e.g. Tab. 2, Sec. 4, and Fig. 3).\n",
        encoding="utf-8",
    )
    bad_concl = tmp_path / "bad_conclusion.tex"
    bad_concl.write_text(
        "\\section{Conclusion}\n"
        "Uniform damping already closes most of the\naccuracy gap over strong baselines.\n",
        encoding="utf-8",
    )
    rep_bad = gate.Report()
    gate.check_audit_scars(
        [
            gate.Src(bad_abs, "abstract", bad_abs.read_text(encoding="utf-8")),
            gate.Src(bad_concl, "body", bad_concl.read_text(encoding="utf-8")),
        ],
        {"conclusion_file": "bad_conclusion.tex"},
        rep_bad,
        strict_high_salience=True,
    )
    assert any("high-salience abstract ending" in e for e in rep_bad.errors)
    assert any("high-salience conclusion opening" in e for e in rep_bad.errors)


def test_section_order_venue_prefix_optional_titles_first_occurrence_and_zh_marker(tmp_path):
    # Venue with year prefix + optional [short] + \textsc{} headings -> catches misplaced Related Work.
    misplaced = tmp_path / "body.tex"
    misplaced.write_text(
        "\\section{\\textsc{Method}}\nM.\n"
        "\\section[Related]{Related Work}\nR.\n"
        "\\section{Experiments}\nE.\n"
        "\\section{Conclusion}\nC.\n",
        encoding="utf-8",
    )
    rep_bad = gate.Report()
    gate.check_section_order([gate.Src(misplaced, "body", misplaced.read_text(encoding="utf-8"))], {"venue": "ICML 2026"}, rep_bad)
    assert any("Related Work placed between Method and Experiments" in w for w in rep_bad.warnings)

    # First occurrence preserved: later "Additional Results" and ZH appendix after zh:main-text-end produce 0 warnings.
    ok_zh = tmp_path / "zh_body.tex"
    ok_zh.write_text(
        "\\section{方法}\nM.\n"
        "\\section{实验}\nE.\n"
        "\\section{相关工作}\nR.\n"
        "\\section{讨论与补充结果}\nD.\n"
        "\\section{结论}\nC.\n"
        "\\label{zh:main-text-end}\n"
        "\\section{附录：补充实验结果}\nA.\n",
        encoding="utf-8",
    )
    rep_ok = gate.Report()
    gate.check_section_order([gate.Src(ok_zh, "body", ok_zh.read_text(encoding="utf-8"))], {"venue": "NeurIPS 2026"}, rep_ok)
    assert rep_ok.warnings == []


def test_flat_bilingual_milestone_auto_bindings_and_dict_schema_freeze(tmp_path):
    import importlib.util
    import subprocess

    paper = tmp_path / "flat_paper"
    for lang, sec_txt, exp_txt in (
        (
            "en",
            "\\section{Abstract}\\label{sec:abs}\nOur method achieves 0.85 accuracy.\n",
            "\\section{Experiments}\\label{sec:exp}\nOur model reaches 0.85 accuracy.\n",
        ),
        (
            "zh",
            "\\section{摘要}\\label{sec:abs}\n本文方法达到0.85准确率。\n",
            "\\section{实验}\\label{sec:exp}\n本文模型达到0.85准确率。\n",
        ),
    ):
        d = paper / f"sections_{lang}"
        d.mkdir(parents=True)
        (d / "00_abstract.tex").write_text(sec_txt, encoding="utf-8")
        (d / "05_experiments.tex").write_text(exp_txt, encoding="utf-8")

    (paper / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\input{sections_en/00_abstract}\n\\input{sections_en/05_experiments}\n\\end{document}\n",
        encoding="utf-8",
    )
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")

    # Emit dict-schema ledger_bindings.json via --results-to-tex --bindings-out
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    res_json = paper / "RESULTS.json"
    res_json.write_text(json.dumps({"evaluations": {"Ours": {"acc": 0.85}}}), encoding="utf-8")
    bindings_json = paper / "ledger_bindings.json"
    r2t = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(scripts_dir / "verify_manuscript_formal.py"),
            "--results-to-tex", str(res_json),
            "--out-tex", str(paper / "auto_table.tex"),
            "--bindings-out", str(bindings_json),
            "--digits", "2",
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert r2t.returncode == 0, r2t.stdout + r2t.stderr

    # Run --milestone --no-compile --no-sorry on flat bilingual layout -> auto-passes ledger_bindings.json & passes!
    ms = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(scripts_dir / "paper_gate.py"),
            str(paper), "--milestone", "--no-compile", "--no-sorry",
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert ms.returncode == 0, ms.stdout + ms.stderr
    assert "MILESTONE PASS" in ms.stdout

    # freeze_review.py accepts dict bindings AND optional --digest (defaults to computed digest)
    fr_proc = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(scripts_dir / "freeze_review.py"),
            "--draft-dir", str(paper),
            "--out-dir", str(tmp_path / "freeze_out"),
            "--bindings", str(bindings_json),
            "--dry-run",
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert fr_proc.returncode == 0, fr_proc.stdout + fr_proc.stderr
    brief_txt = (tmp_path / "freeze_out" / "brief.md").read_text(encoding="utf-8")
    assert "Auto-table ledger bindings" in brief_txt and "0.85" in brief_txt

    # Per-project banned_jargon in paper_gate.json is enforced by verify_manuscript_formal (without private hardcodes)
    (paper / "paper_gate.json").write_text(
        json.dumps({"main_tex": "main.tex", "banned_jargon": ["MagicFlux"]}),
        encoding="utf-8",
    )
    (paper / "sections_en" / "00_abstract.tex").write_text(
        "\\section{Abstract}\\label{sec:abs}\nWe propose MagicFlux with 0.85 accuracy.\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("vmf_priv", scripts_dir / "verify_manuscript_formal.py")
    vmf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vmf)
    errs, _ = vmf.verify_manuscript(paper, bindings_json, require_headline_bindings=True)
    assert any("Banned coined jargon" in e and "MagicFlux" in e for e in errs)


def test_v752_missing_table_source_tbd_draft_honest_null_and_deferred_deliver(tmp_path, monkeypatch):
    import importlib.util
    import subprocess

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    spec = importlib.util.spec_from_file_location("vmf_v752", scripts_dir / "verify_manuscript_formal.py")
    vmf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vmf)

    # 1. P0 #4: Missing RESULTS.json or tampered table binding cell MUST fail and NEVER cover Abstract numbers.
    paper = tmp_path / "p_table"
    runs_sub = tmp_path / "runs" / "exp42"
    runs_sub.mkdir(parents=True)
    res_json = runs_sub / "RESULTS.json"
    res_json.write_text(json.dumps({"evaluations": {"Ours": {"acc": 0.85}}}), encoding="utf-8")
    for lang, abs_t, exp_t in (
        ("en", "\\section{Abstract}\nOur method achieves 0.85 accuracy.\n", "\\section{Experiments}\nResult is 0.85.\n"),
        ("zh", "\\section{摘要}\n本文方法达到0.85准确率。\n", "\\section{实验}\n结果为0.85。\n"),
    ):
        d = paper / f"sections_{lang}"
        d.mkdir(parents=True)
        (d / "00_abstract.tex").write_text(abs_t, encoding="utf-8")
        (d / "05_experiments.tex").write_text(exp_t, encoding="utf-8")
    bindings_json = paper / "ledger_bindings.json"
    vmf.render_results_latex(res_json, paper / "auto_table.tex", digits=2, bindings_out=bindings_json)
    saved_b = json.loads(bindings_json.read_text(encoding="utf-8"))
    assert "source_path" in saved_b["auto_table"] and "runs/exp42/RESULTS.json" in saved_b["auto_table"]["source_path"]
    errs_ok, stats_ok = vmf.verify_manuscript(paper, bindings_json, require_headline_bindings=True)
    assert errs_ok == [] and stats_ok["bindings"] == 1

    # Tampering cell value in ledger_bindings.json while keeping real RESULTS.json + SHA must fail!
    tampered = json.loads(bindings_json.read_text(encoding="utf-8"))
    tampered["auto_table"]["rows"]["Ours"]["acc"] = "0.99"
    bindings_json.write_text(json.dumps(tampered), encoding="utf-8")
    errs_tamper, _ = vmf.verify_manuscript(paper, bindings_json, require_headline_bindings=True)
    assert any("!= source" in e for e in errs_tamper)

    # Restoring cell then deleting RESULTS.json must fail AND withhold headline coverage!
    bindings_json.write_text(json.dumps(saved_b), encoding="utf-8")
    res_json.unlink()
    errs_miss, stats_miss = vmf.verify_manuscript(paper, bindings_json, require_headline_bindings=True)
    assert any("missing source results JSON" in e for e in errs_miss)
    assert any("Unbound headline number '0.85'" in e for e in errs_miss)
    assert stats_miss["bindings"] == 0

    # 2. P1 #2: Draft --milestone allows TBD; --milestone --no-sorry blocks TBD.
    (paper / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\input{sections_en/00_abstract}\n\\input{sections_en/05_experiments}\n\\end{document}\n",
        encoding="utf-8",
    )
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")
    (paper / "sections_en" / "05_experiments.tex").write_text("\\section{Experiments}\nAblation TBD.\n", encoding="utf-8")
    (paper / "sections_zh" / "05_experiments.tex").write_text("\\section{实验}\n消融待补 TBD。\n", encoding="utf-8")
    bindings_json.unlink()
    ms_draft = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(scripts_dir / "paper_gate.py"),
         str(paper), "--milestone", "--no-compile"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert ms_draft.returncode == 0, ms_draft.stdout + ms_draft.stderr
    ms_strict = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(scripts_dir / "paper_gate.py"),
         str(paper), "--milestone", "--no-compile", "--no-sorry"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert ms_strict.returncode == 1 and "Stray placeholder" in ms_strict.stdout

    # 3. P1 #3: Honest negative main result in Abstract is advisory only (0 errors even under strict_high_salience).
    null_abs = tmp_path / "null_abstract.tex"
    null_abs.write_text(
        "We evaluate prior scaling claims on five clinical datasets. "
        "Across all sites, the confidence interval includes zero.\n",
        encoding="utf-8",
    )
    rep_null = gate.Report()
    gate.check_audit_scars([gate.Src(null_abs, "abstract", null_abs.read_text(encoding="utf-8"))], {}, rep_null, strict_high_salience=True)
    assert rep_null.errors == []
    assert any("advisory high-salience" in w for w in rep_null.warnings)

    contra_abs = tmp_path / "contra_abstract.tex"
    contra_abs.write_text(
        "We significantly outperform every baseline, while the confidence interval includes zero.\n",
        encoding="utf-8",
    )
    rep_contra = gate.Report()
    gate.check_audit_scars([gate.Src(contra_abs, "abstract", contra_abs.read_text(encoding="utf-8"))], {}, rep_contra, strict_high_salience=True)
    assert any("high-salience abstract ending" in e for e in rep_contra.errors)

    # 4. P1 #4: deliver_as PDF must NOT be overwritten when --verify-bib fails after compile.
    deliv_paper = tmp_path / "deliv_paper"
    deliv_paper.mkdir()
    (deliv_paper / "main.tex").write_text("\\section{Intro}\nClean text.\n", encoding="utf-8")
    (deliv_paper / "main.pdf").write_bytes(b"NEW_BAD_PDF")
    delivered = tmp_path / "delivered.pdf"
    delivered.write_bytes(b"GOOD_OLD_PDF")
    (deliv_paper / "paper_gate.json").write_text(
        json.dumps({"main_tex": "main.tex", "deliver_as": str(delivered)}), encoding="utf-8"
    )
    monkeypatch.setattr(gate, "compile_paper", lambda paper, cfg, rep: True)
    monkeypatch.setattr(gate, "check_layout", lambda *a, **kw: None)
    monkeypatch.setattr(gate, "check_bibliography", lambda paper, cfg, srcs, rep: rep.errors.append("bib mismatch"))
    monkeypatch.setattr(sys, "argv", ["paper_gate", str(deliv_paper), "--compile", "--verify-bib"])
    rc_deliv = gate.main()
    assert rc_deliv == 1
    assert delivered.read_bytes() == b"GOOD_OLD_PDF"


def test_honest_negative_result_abstract_and_algebraic_ci_ratio_verification(tmp_path):
    import importlib.util

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    spec = importlib.util.spec_from_file_location("vmf_alg", scripts_dir / "verify_manuscript_formal.py")
    vmf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vmf)

    # 1. Honest negative-result study ("our model falls short of the MLP baseline") is advisory under --no-sorry.
    neg_abs = tmp_path / "neg_abstract.tex"
    neg_abs.write_text(
        "We evaluate whether recurrent latent rollouts beat a matched MLP baseline on five tasks. "
        "Under matched compute, our model falls short of the MLP baseline.\n",
        encoding="utf-8",
    )
    rep_neg = gate.Report()
    gate.check_audit_scars([gate.Src(neg_abs, "abstract", neg_abs.read_text(encoding="utf-8"))], {}, rep_neg, strict_high_salience=True)
    assert rep_neg.errors == []
    assert any("advisory high-salience" in w for w in rep_neg.warnings)

    # 2. Algebraic CI crossing zero + directional superiority fails; honest null claim passes.
    paper = tmp_path / "alg_paper"
    for lang in ("en", "zh"):
        (paper / f"sections_{lang}").mkdir(parents=True)
    res_json = paper / "RESULTS.json"
    res_json.write_text(
        json.dumps({
            "main_cmp": {"mean": 0.025, "ci_low": -0.03, "ci_high": 0.08},
            "rmse_abs": {"ours": 0.140, "ci": [0.12, 0.16], "direction": "lower"},
            "rmse_wrong_sign": {"diff": 0.05, "ci_low": 0.03, "ci_high": 0.08, "ci_of": "diff", "diff_order": "ours_minus_base", "direction": "lower"},
            "rmse_right_sign": {"diff": -0.05, "ci_low": -0.08, "ci_high": -0.03, "ci_of": "diff", "diff_order": "ours_minus_base", "direction": "lower"},
            "rmse_base_minus_ours": {"gain": 0.03, "ci": [0.01, 0.05], "ci_of": "diff", "diff_order": "base_minus_ours", "direction": "lower"},
            "rival_wins": {"diff": 0.02, "ci": [0.01, 0.04], "ci_of": "diff", "diff_order": "ours_minus_base", "direction": "lower"},
            "macs": {"baseline": 100.0, "ours": 57.4},
            "latency": {"baseline": 29.7, "ours": 10.0},
        }),
        encoding="utf-8",
    )
    bindings = paper / "ledger_bindings.json"
    (paper / "sections_en" / "00_abstract.tex").write_text(
        "Our estimator significantly outperforms BaselineX (+0.025).\n", encoding="utf-8"
    )
    (paper / "sections_zh" / "00_abstract.tex").write_text(
        "本文估计器显著优于 BaselineX (+0.025)。\n", encoding="utf-8"
    )
    bindings.write_text(
        json.dumps([
            {"file": "sections_en/00_abstract.tex", "display": "+0.025", "ledger": "RESULTS.json", "key": "main_cmp.mean", "round": 3},
            {"file": "sections_zh/00_abstract.tex", "display": "+0.025", "ledger": "RESULTS.json", "key": "main_cmp.mean", "round": 3},
        ]),
        encoding="utf-8",
    )
    errs_ci_bad, _ = vmf.verify_manuscript(paper, bindings)
    assert any("crosses zero" in e for e in errs_ci_bad)

    (paper / "sections_en" / "00_abstract.tex").write_text(
        "The paired difference is +0.025 and the confidence interval includes zero.\n", encoding="utf-8"
    )
    (paper / "sections_zh" / "00_abstract.tex").write_text(
        "配对差值为 +0.025，置信区间包含零。\n", encoding="utf-8"
    )
    errs_ci_null, _ = vmf.verify_manuscript(paper, bindings)
    assert errs_ci_null == []

    # 3. Lower-is-better metric direction sign check + percentage saving / speedup check.
    (paper / "sections_en" / "00_abstract.tex").write_text(
        "Our kernel significantly outperforms BaselineX on RMSE, saves 42.6\\% MACs, and reaches 2.97x speedup.\n",
        encoding="utf-8",
    )
    (paper / "sections_zh" / "00_abstract.tex").write_text(
        "本文算子在 RMSE 上显著优于 BaselineX，节省 42.6\\% 计算量并实现快 2.97 倍。\n",
        encoding="utf-8",
    )
    bindings.write_text(
        json.dumps([
            {"file": "sections_en/00_abstract.tex", "claim": "significantly outperforms BaselineX", "ledger": "RESULTS.json", "ci_key": "rmse_wrong_sign", "direction": "lower"},
            {"file": "sections_en/00_abstract.tex", "claim": "saves 42.6% MACs", "ledger": "RESULTS.json", "baseline_key": "macs.baseline", "our_key": "macs.ours"},
            {"file": "sections_en/00_abstract.tex", "claim": "2.97x speedup", "ledger": "RESULTS.json", "baseline_key": "latency.baseline", "our_key": "latency.ours"},
        ]),
        encoding="utf-8",
    )
    errs_wrong_dir, _ = vmf.verify_manuscript(paper, bindings)
    assert len(errs_wrong_dir) == 1 and "lower-is-better" in errs_wrong_dir[0]

    bindings.write_text(
        json.dumps([
            {"file": "sections_en/00_abstract.tex", "claim": "significantly outperforms BaselineX", "ledger": "RESULTS.json", "ci_key": "rmse_right_sign", "direction": "lower"},
            {"file": "sections_en/00_abstract.tex", "claim": "saves 42.6% MACs", "ledger": "RESULTS.json", "baseline_key": "macs.baseline", "our_key": "macs.ours"},
            {"file": "sections_en/00_abstract.tex", "claim": "2.97x speedup", "ledger": "RESULTS.json", "baseline_key": "latency.baseline", "our_key": "latency.ours"},
        ]),
        encoding="utf-8",
    )
    assert vmf.verify_manuscript(paper, bindings)[0] == []

    # 4. #23.1(A)/(B), #23.2, #23.3: Absolute metric CI, base_minus_ours, honest rival win, dominates/better-than, & typed claim verdict.
    (paper / "sections_en" / "00_abstract.tex").write_text(
        "Ours outperforms GRU with RMSE 0.140. The GRU baseline outperforms our model by 0.02 RMSE.\n",
        encoding="utf-8",
    )
    (paper / "sections_zh" / "00_abstract.tex").write_text(
        "本文模型以 0.140 的误差优于 GRU。基线 GRU 以 0.02 的误差优于本文模型。\n",
        encoding="utf-8",
    )
    bindings.write_text(
        json.dumps([
            {"file": "sections_en/00_abstract.tex", "display": "0.140", "ledger": "RESULTS.json", "key": "rmse_abs.ours", "round": 3},
            {"file": "sections_en/00_abstract.tex", "quote": "Ours outperforms GRU", "ledger": "RESULTS.json", "ci_key": "rmse_base_minus_ours"},
            {"file": "sections_en/00_abstract.tex", "quote": "The GRU baseline outperforms our model", "ledger": "RESULTS.json", "ci_key": "rival_wins"},
        ]),
        encoding="utf-8",
    )
    assert vmf.verify_manuscript(paper, bindings)[0] == []

    # Evasion phrasing ("is [markedly] better than", passive "GRU is outperformed by our model", "dominates") MUST FAIL!
    assert vmf._classify_prose_polarity("Our model is markedly better than GRU by 0.02 RMSE.")[0] == "superior"
    assert vmf._classify_prose_polarity("GRU is outperformed by our model on all tasks.")[0] == "superior"
    assert vmf._classify_prose_polarity("Our model is outperformed by GRU on RMSE.")[0] == "inferior"

    for bad_en, bad_zh in (
        ("Our model is markedly better than GRU by 0.025 RMSE.\n", "本文模型优于 GRU 达 0.025。\n"),
        ("GRU is outperformed by our model (+0.025).\n", "本文模型超越 GRU (+0.025)。\n"),
        ("Our model dominates GRU (+0.025).\n", "本文模型全面领先 GRU (+0.025)。\n"),
    ):
        (paper / "sections_en" / "00_abstract.tex").write_text(bad_en, encoding="utf-8")
        (paper / "sections_zh" / "00_abstract.tex").write_text(bad_zh, encoding="utf-8")
        bindings.write_text(
            json.dumps([{"file": "sections_en/00_abstract.tex", "ci": [-0.05, 0.01]}]),
            encoding="utf-8",
        )
        assert any("crosses zero" in e for e in vmf.verify_manuscript(paper, bindings)[0])

    # Conversely, passive "Our model is outperformed by GRU" passes on `rival_wins` diff CI [0.01, 0.04]!
    (paper / "sections_en" / "00_abstract.tex").write_text("Our model is outperformed by GRU (+0.02).\n", encoding="utf-8")
    (paper / "sections_zh" / "00_abstract.tex").write_text("基线 GRU 优于本文模型 (+0.02)。\n", encoding="utf-8")
    bindings.write_text(
        json.dumps([{"file": "sections_en/00_abstract.tex", "ledger": "RESULTS.json", "ci_key": "rival_wins"}]),
        encoding="utf-8",
    )
    assert vmf.verify_manuscript(paper, bindings)[0] == []

    (paper / "sections_en" / "00_abstract.tex").write_text("Our estimator reduces drift over GRU (+0.025).\n", encoding="utf-8")
    (paper / "sections_zh" / "00_abstract.tex").write_text("本文估计器相对 GRU 降低了漂移 (+0.025)。\n", encoding="utf-8")
    bindings.write_text(
        json.dumps([
            {"file": "sections_en/00_abstract.tex", "quote": "reduces drift over GRU", "claim": "superior", "ci": [-0.05, 0.01]},
        ]),
        encoding="utf-8",
    )
    errs_typed, _ = vmf.verify_manuscript(paper, bindings)
    assert any("declared 'superior' claim contradicts" in e for e in errs_typed)


def test_generalized_check_numbers_multi_metric_and_no_false_positives(tmp_path):
    table_tex = tmp_path / "05_experiments.tex"
    table_tex.write_text(
        "\\section{Experiments}\n"
        "\\begin{tabular}{lcccc}\n"
        "\\toprule\n"
        "Method & $R^2$ & RMSE & Acc (\\%) & Speedup \\\\\n"
        "\\midrule\n"
        "IterNet & 0.8512 & 0.142 & 85.4 & 2.75\\times \\\\\n"
        "PlainNet & 0.7200 & 0.215 & 79.1 & 1.00\\times \\\\\n"
        "\\bottomrule\n"
        "\\end{tabular}\n",
        encoding="utf-8",
    )
    # Positive: consistent claims across R^2 (including 2-decimal rounding), RMSE, %, speedup, plus non-metric/vs./delta/hyperparam clauses -> 0 errors/warnings!
    good_intro = tmp_path / "01_intro.tex"
    good_intro.write_text(
        "IterNet (0.85 $R^2$) and IterNet (85.4\\%) match the table. "
        "IterNet reaches 0.142 RMSE and IterNet (2.75x speedup) holds.\n"
        "IterNet (0.85 vs. 0.72 $R^2$), IterNet (lr=0.001, k=4, 8x8 blocks), and IterNet (+6.3\\%) are skipped.\n",
        encoding="utf-8",
    )
    rep_ok = gate.Report()
    gate.check_numbers(
        [gate.Src(good_intro, "body", good_intro.read_text(encoding="utf-8")),
         gate.Src(table_tex, "body", table_tex.read_text(encoding="utf-8"))],
        rep_ok,
    )
    assert rep_ok.errors == [] and rep_ok.warnings == []

    # Negative mutations: mismatched R^2, RMSE, %, and tabulated speedup MUST all error!
    bad_intro = tmp_path / "01_bad.tex"
    bad_intro.write_text(
        "IterNet (0.810 $R^2$) disagrees with Table 1.\n"
        "IterNet reaches 0.160 RMSE on the benchmark.\n"
        "IterNet (84.0\\%) is stale.\n"
        "IterNet (2.95x speedup) overstates the tabulated multiplier.\n",
        encoding="utf-8",
    )
    rep_bad = gate.Report()
    gate.check_numbers(
        [gate.Src(bad_intro, "body", bad_intro.read_text(encoding="utf-8")),
         gate.Src(table_tex, "body", table_tex.read_text(encoding="utf-8"))],
        rep_bad,
    )
    assert len(rep_bad.errors) == 4, rep_bad.errors
    assert any("0.810" in e for e in rep_bad.errors)
    assert any("0.160" in e for e in rep_bad.errors)
    assert any("84.0" in e for e in rep_bad.errors)
    assert any("2.95" in e for e in rep_bad.errors)

    # Computed speedup ratio when the table has NO multiplier column must NOT falsely collide with a latency column!
    lat_tbl = tmp_path / "lat.tex"
    lat_tbl.write_text("\\begin{tabular}{lc}\nOurs & 3.00 \\\\\n\\end{tabular}\n", encoding="utf-8")
    lat_prose = tmp_path / "lat_p.tex"
    lat_prose.write_text("Ours (2.75x speedup) runs fast.\n", encoding="utf-8")
    rep_lat = gate.Report()
    gate.check_numbers(
        [gate.Src(lat_prose, "body", lat_prose.read_text(encoding="utf-8")),
         gate.Src(lat_tbl, "body", lat_tbl.read_text(encoding="utf-8"))],
        rep_lat,
    )
    assert rep_lat.errors == [] and rep_lat.warnings == []


def test_formal_optional_theory_clean_contrib_headline_magnitudes_and_decimal_advisory(tmp_path):
    import importlib.util

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    spec = importlib.util.spec_from_file_location("vmf_plan_a", scripts_dir / "verify_manuscript_formal.py")
    vmf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vmf)

    # 1. Empirical paper WITHOUT 04_theory.tex MUST pass check_section_order_and_headings!
    emp_en = tmp_path / "emp" / "latex" / "sections_en"
    emp_en.mkdir(parents=True)
    for name, heading in (
        ("00_abstract.tex", "Abstract"),
        ("01_introduction.tex", "Introduction"),
        ("02_setup.tex", "Setup"),
        ("03_method.tex", "Method"),
        ("05_experiments.tex", "Experiments"),
        ("06_related_work.tex", "Related Work"),
        ("07_discussion_limitations.tex", "Limitations"),
        ("08_appendix.tex", "Appendix"),
    ):
        (emp_en / name).write_text(f"\\section{{{heading}}}\nClean prose.\n", encoding="utf-8")
    assert vmf.check_section_order_and_headings(emp_en, "EN", fmt="tex")[0] == []

    # Removing a truly required section (05_experiments.tex) STILL fails.
    (emp_en / "05_experiments.tex").unlink()
    assert any("05_experiments.tex" in e for e in vmf.check_section_order_and_headings(emp_en, "EN", fmt="tex")[0])
    (emp_en / "05_experiments.tex").write_text("\\section{Experiments}\nClean prose.\n", encoding="utf-8")

    # 2. CONTRIB_PADDING_RE allows scientific speedup/Triton/CUDA Graph/protocol bullets, blocks internal process padding.
    (emp_en / "01_introduction.tex").write_text(
        "\\section{Introduction}\n"
        "\\begin{enumerate}\n"
        "\\item A fused Triton kernel and CUDA Graph schedule achieving 4x speedup.\n"
        "\\item A leakage-free evaluation protocol across five domains.\n"
        "\\end{enumerate}\n",
        encoding="utf-8",
    )
    assert vmf.check_contributions_and_banned_jargon(emp_en, fmt="tex")[0] == []
    (emp_en / "01_introduction.tex").write_text(
        "\\section{Introduction}\n\\begin{enumerate}\n\\item Comprehensive unit tests and repository cleanup.\n\\end{enumerate}\n",
        encoding="utf-8",
    )
    assert any("unit tests" in e.lower() for e in vmf.check_contributions_and_banned_jargon(emp_en, fmt="tex")[0])

    # 3. Verified table bindings cover concise headline magnitudes (>90%, 62%, 2.8x, >2.5x, 4x) and reject fabricated (>95%, 5.0x)!
    paper = tmp_path / "mag_paper"
    for lang, abs_t, exp_t in (
        (
            "en",
            "\\section{Abstract}\nOurs reaches >90\\% accuracy (+62\\% over Base) with 2.8x lower VRAM (>2.5x speedup, 4x peak).\n",
            "\\section{Experiments}\nOurs achieves 0.9142 accuracy and 3.0000 VRAM vs Base 0.5640 and 8.2500.\n",
        ),
        (
            "zh",
            "\\section{摘要}\n本文方法达到 >90\\% 准确率（较基线提升 62\\%），显存降低 2.8 倍（加速超 2.5 倍，峰值 4 倍）。\n",
            "\\section{实验}\n本文方法准确率为 0.9142、显存 3.0000，基线为 0.5640 与 8.2500。\n",
        ),
    ):
        d = paper / "latex" / f"sections_{lang}"
        d.mkdir(parents=True)
        (d / "00_abstract.tex").write_text(abs_t, encoding="utf-8")
        (d / "05_experiments.tex").write_text(exp_t, encoding="utf-8")
    res_json = paper / "RESULTS.json"
    res_json.write_text(
        json.dumps({"rows": [{"name": "Ours", "Acc": 0.9142, "VRAM": 3.0}, {"name": "Base", "Acc": 0.5640, "VRAM": 8.25}]}),
        encoding="utf-8",
    )
    bind_path = paper / "ledger_bindings.json"
    env_path = paper / "CLAIM_ENVELOPE.md"
    info = vmf.render_results_latex(res_json, paper / "tab.tex", lower_better={"VRAM"}, digits=4, bindings_out=bind_path, envelope_out=env_path)
    env_txt = env_path.read_text(encoding="utf-8")
    assert "`>90%`" in env_txt and "`+62% rel`" in env_txt and "`2.8×`" in env_txt and info["ok"]

    errs_ok, stats_ok = vmf.verify_manuscript(paper, bind_path, require_headline_bindings=True)
    assert errs_ok == [], errs_ok
    assert stats_ok["advisories"] == []

    # Fabricated >95% or 5.0x MUST fail even with verified table bindings!
    (paper / "latex" / "sections_en" / "00_abstract.tex").write_text(
        "\\section{Abstract}\nOurs reaches >95\\% accuracy with 5.0x speedup.\n", encoding="utf-8",
    )
    (paper / "latex" / "sections_zh" / "00_abstract.tex").write_text(
        "\\section{摘要}\n本文方法达到 >95\\% 准确率，实现 5.0 倍加速。\n", encoding="utf-8",
    )
    errs_fab, _ = vmf.check_headline_binding_coverage(paper, bind_path)
    assert any("95%" in e for e in errs_fab) and any("5.0" in e for e in errs_fab)

    # 4. Four-decimal wall in Abstract triggers a light non-blocking advisory (0 errors).
    (paper / "latex" / "sections_en" / "00_abstract.tex").write_text(
        "\\section{Abstract}\nScores are 0.9142, 0.5640, 3.0000, and 8.2500.\n", encoding="utf-8",
    )
    (paper / "latex" / "sections_zh" / "00_abstract.tex").write_text(
        "\\section{摘要}\n结果为 0.9142、0.5640、3.0000 与 8.2500。\n", encoding="utf-8",
    )
    errs_wall, stats_wall = vmf.verify_manuscript(paper, bind_path, require_headline_bindings=True)
    assert errs_wall == []
    assert len(stats_wall["advisories"]) == 2 and all("four-decimal" in a for a in stats_wall["advisories"])


def test_milestone_clarity_is_advisory_in_draft_and_blocks_leaks_only_on_no_sorry(tmp_path):
    import os
    import subprocess

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    paper = tmp_path / "ms_paper"
    paper.mkdir()
    (paper / "main.tex").write_text("\\documentclass{article}\\begin{document}\\input{01_intro}\\end{document}\n", encoding="utf-8")
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")
    # Mild stylistic phrasing ("To address...", "leverage", 18-word sentences, 4 commas) + draft Card 4 leak.
    (paper / "01_intro.tex").write_text(
        "\\section{Introduction}\n"
        "To address long-horizon error, we leverage A, B, C, D, and E in Card 4.\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    base = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(scripts_dir / "paper_gate.py"), str(paper), "--milestone", "--no-compile"]
    # Draft mode: clarity runs advisory (no --submission-mode, no --strict-deai) -> passes!
    draft = subprocess.run(base, capture_output=True, text=True, encoding="utf-8", env=env)
    assert draft.returncode == 0, draft.stdout + draft.stderr

    # Freeze (--no-sorry): clarity adds --submission-mode -> catches Card 4!
    freeze_bad = subprocess.run([*base, "--no-sorry"], capture_output=True, text=True, encoding="utf-8", env=env)
    assert freeze_bad.returncode == 1 and "Card 4" in freeze_bad.stdout

    # Remove Card 4 while keeping stylistic advisories ("To address...", "leverage", 4 commas) -> freeze PASSES (no forced --strict-deai)!
    (paper / "01_intro.tex").write_text(
        "\\section{Introduction}\n"
        "To address long-horizon error, we leverage A, B, C, D, and E cleanly.\n",
        encoding="utf-8",
    )
    freeze_ok = subprocess.run([*base, "--no-sorry"], capture_output=True, text=True, encoding="utf-8", env=env)
    assert freeze_ok.returncode == 0, freeze_ok.stdout + freeze_ok.stderr
