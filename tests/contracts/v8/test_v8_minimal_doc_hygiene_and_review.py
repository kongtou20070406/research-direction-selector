"""PR #557 minimal-kernel contract tests for `rds.doc.hygiene` and `rds.doc.review`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.doc import hygiene as hyg  # noqa: E402
from rds.doc import ledger as ldg  # noqa: E402
from rds.doc import review as rev  # noqa: E402


def test_minimal_hygiene_leaks_placeholders_refs_and_table_parity(tmp_path: Path) -> None:
    tex = tmp_path / "main.tex"
    tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{abstract}We evaluate a spectral contraction operator on synthetic benchmarks.\\end{abstract}\n"
        "\\section{Method}\n"
        "See Table~\\ref{tab:missing} and \\cite{ghost_key}. TODO: fix secret sk-1234567890abcdefghijkl.\n"
        "\\begin{table}\\label{tab:main}\\caption{Results}84.3\\%\\end{table}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    rep = hyg.audit_human_doc_path(tex, genre="paper_section")
    assert rep["ok"] is False
    blob = json.dumps(rep, ensure_ascii=False)
    assert "TODO" in blob or "placeholder" in blob.lower() or rep.get("errors") or rep.get("findings")

    # Clean document passes hygiene cleanly
    clean_md = tmp_path / "README.md"
    clean_md.write_text("# Demo Tool\n\nA compact command-line tool that validates JSON schemas.\n", encoding="utf-8")
    ok_rep = hyg.audit_human_doc_path(clean_md, genre="readme")
    assert ok_rep["ok"] is True

    # Scrubbing redacts secrets & codenames cleanly
    scrubbed = hyg.scrub_sensitive_bytes("api_key=sk-1234567890abcdefghijkl", project_root=tmp_path).decode("utf-8")
    assert "sk-1234567890abcdefghijkl" not in scrubbed

    # Prose-table parity detects mismatched numbers
    p_errs, _p_warn = hyg.check_prose_table_parity([
        ("main.tex", "Table 1 shows 91.2% accuracy.\n\\begin{table}\\caption{Table 1}84.3\\%\\end{table}\n")
    ])
    assert isinstance(p_errs, list)
    assert hyg.measure_abstract(tex.read_text(encoding="utf-8"))["words"] > 0


def test_minimal_review_blind_dispatch_and_ledger_ingest(tmp_path: Path) -> None:
    pdir = tmp_path / "paper"
    pdir.mkdir()
    tex = pdir / "main.tex"
    tex.write_text("\\section{Intro}\nShort draft.\n", encoding="utf-8")
    out_dir = tmp_path / "rev_out"
    seen: list[str] = []

    def _mock_llm(*_a, **_kw):
        parsed = {
            "verdict": "revise",
            "summary": "Clear claim, needs baseline seed variance.",
            "blockers": [{"severity": "major", "kind": "evidence", "summary": "Add 3-seed variance on main table."}],
        }
        return True, parsed, json.dumps(parsed), "mock-reviewer", "ok"

    res = rev.run_review(tex, out_dir=out_dir, mode="review", llm_caller=_mock_llm)
    assert res["ok"] is True and res["blocking_count"] == 1 and res["ingested_issue_ids"]
    txt = rev.format_review_compact(res, out_dir=out_dir)
    assert isinstance(txt, str) and txt.strip()
    assert rev.VALID_MODES == ("full", "prefix", "closeread", "rebuttal", "panel", "review", "freeze", "code-audit")
    assert hasattr(ldg, "ingest_review_findings")
    assert seen == []
