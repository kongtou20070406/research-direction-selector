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
