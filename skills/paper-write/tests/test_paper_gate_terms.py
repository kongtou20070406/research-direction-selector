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
