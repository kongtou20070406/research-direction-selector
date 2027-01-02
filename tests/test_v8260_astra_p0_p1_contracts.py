"""End-to-end negative & cross-module contract tests for v8.26.0 Astra P0/P1 fixes and --pure ask."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "paper-figure-craft" / "scripts",
    ROOT / "skills" / "latex-typeset" / "scripts",
    ROOT / "skills" / "research-gate" / "scripts",
    ROOT / "extras" / "ops",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import accept_worker_deliverable as awd  # noqa: E402
import dispatch_gpt  # noqa: E402
import doctor  # noqa: E402
from rds.doc import layout as layout_audit  # noqa: E402
from rds.doc import gate as paper_gate  # noqa: E402
from rds.doc import review as rp  # noqa: E402
import rds_cli  # noqa: E402
from rds.memory import frontier as rds_frontier  # noqa: E402
from rds.memory import frontier_align as fa  # noqa: E402
from rds.memory import frontier_align as fw  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402


# ── Batch 1: Deterministic Gate Integrity & CLI P1s ───────────────────────────

def test_batch1_verify_layout_bindings_offline_ask_and_doctor(tmp_path: Path, monkeypatch, capsys) -> None:
    # A1: nonexistent explicit target -> exit 2, ok=False; empty dir -> exit 1, ok=False
    rc_missing = rds_cli.main(["verify", str(tmp_path / "_does_not_exist_.tex"), "--no-sorry", "--json"])
    assert rc_missing == 2
    out_m = json.loads(capsys.readouterr().out)
    assert out_m["ok"] is False and out_m["checks_run"] == []

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    rc_empty = rds_cli.main(["verify", str(empty_dir), "--json"])
    assert rc_empty == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # A2: `rds ask --write a.py,b.py` expands repeated `--allow` flags
    seen_argv: list[list[str]] = []
    fake_mod = type("M", (), {"main": staticmethod(lambda a: (seen_argv.append(list(a)) or 0))})()
    monkeypatch.setattr(__import__("rds.compute.dispatch", fromlist=["main"]), "main", fake_mod.main)
    assert rds_cli.main(["ask", "--write", "one.py,two.py", "--repo", str(tmp_path), "edit both"]) == 0
    assert seen_argv and seen_argv[0].count("--allow") == 2
    a1_i = seen_argv[0].index("--allow")
    assert seen_argv[0][a1_i + 1] == "one.py" and seen_argv[0][a1_i + 3] == "two.py"

    # A6: `doctor --json` emits pure JSON and NEVER mutates profile.json
    prof_p = tmp_path / "profile.json"
    prof_p.write_text(json.dumps({"rds_version": "8.0.0"}), encoding="utf-8")
    before_txt = prof_p.read_text(encoding="utf-8")
    monkeypatch.setattr(rds_profile, "resolve_profile_path", lambda *a, **k: prof_p)
    capsys.readouterr()
    doctor.main(["--no-tasks", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert isinstance(rows, list) and any(r["check"] == "skills" for r in rows)
    assert prof_p.read_text(encoding="utf-8") == before_txt

    # C6: paper_gate properly consumes list[dict] from layout_audit.audit_pdf() and fails on PAGE_LIMIT error
    pdir = tmp_path / "paper_c6"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Intro}\nHello world.\n", encoding="utf-8")
    (pdir / "main.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setitem(sys.modules, "layout_audit", layout_audit)
    monkeypatch.setattr(layout_audit, "audit_pdf", lambda *a, **k: [{"severity": "error", "kind": "PAGE_LIMIT", "message": "11 > 8 pages"}])
    rc_pg = paper_gate.main([str(pdir), "--layout-check"])
    assert rc_pg == 1
    assert "PAGE_LIMIT" in (pdir / "paper_gate_report.md").read_text(encoding="utf-8")

    # C7: `rds verify` auto-discovers bindings.json and catches cross-zero CI overclaim
    pdir7 = tmp_path / "paper_c7"
    pdir7.mkdir()
    (pdir7 / "main.tex").write_text("\\section{Results}\nOurs significantly outperforms Baseline on Acc.\n", encoding="utf-8")
    (pdir7 / "bindings.json").write_text(json.dumps([{"method": "Ours", "metric": "Acc", "value": 0.5, "ci95": [-0.2, 0.4]}]), encoding="utf-8")
    capsys.readouterr()
    rc_c7 = rds_cli.main(["verify", str(pdir7), "--json"])
    assert rc_c7 == 1
    out_c7 = json.loads(capsys.readouterr().out)
    assert any("Algebraic CI contradiction" in e for e in out_c7["errors"])

    # C9 + C11: readability 10-year short caption vs 3pt 3-letter labels, layout `^` preservation
    assert layout_audit._normalize_prose("$x^2$") != layout_audit._normalize_prose("$x 2$")

    fitz = pytest.importorskip("fitz")
    from rds.doc import pdf_visual as pvr

    yr_pdf = tmp_path / "years.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    pg.insert_textbox(fitz.Rect(72, 200, 540, 230), "Figure 1. Annual results from 2010, 2011, 2012, 2013, 2014, 2015, 2016, 2017, 2018, 2019.", fontsize=9)
    doc.save(yr_pdf); doc.close()
    r_yr = pvr.check_pdf_readability(yr_pdf, check_ink=False)
    assert r_yr["ok"] is True and not r_yr["errors"]

    tiny_pdf = tmp_path / "tiny.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    for i, lbl in enumerate(["MLP", "CNN", "FFN", "RNN", "GRU", "SVD", "PCA", "KLN"]):
        pg.insert_text((80 + i * 35, 200), lbl, fontsize=3.0)
    doc.save(tiny_pdf); doc.close()
    r_tiny = pvr.check_pdf_readability(tiny_pdf, check_ink=False)
    assert r_tiny["ok"] is False and any("PDF_MICRO_FIGURE_TEXT" in e for e in r_tiny["errors"])


# ── Batch 2: Tiered Review State Machine, Freeze, Compare, Code Audit, A5 ────

def test_batch2_code_audit_and_dry_run(tmp_path: Path) -> None:
    pdir = tmp_path / "paper_c3"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Method}\nPlain method.\n", encoding="utf-8")
    # C8: Code audit on missing/empty dir or minimal non-schema response NEVER returns clean=True
    ca_empty = rp.run_code_audit([tmp_path / "no_such_code_dir"], out_dir=tmp_path / "ca_miss", llm_caller=lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not invoke reviewer")))
    assert ca_empty["ok"] is False and ca_empty["clean"] is False
    code_ok = tmp_path / "src_ok"; code_ok.mkdir(); (code_ok / "m.py").write_text("x=1\n", encoding="utf-8")
    ca_pseudo = rp.run_code_audit([code_ok], out_dir=tmp_path / "ca_ps", llm_caller=lambda *a, **k: (False, None, '{"summary": "looks fine"}', "mock", "schema_validation_failed"))
    assert ca_pseudo["ok"] is False and ca_pseudo["clean"] is False
    assert rds_cli.main(["review", str(pdir), "--mode", "review", "--dry-run"]) == 0
    assert rds_cli.main(["review", str(pdir), "--mode", "freeze", "--dry-run"]) == 0


# ── Batch 3: Pure-Reasoning Ask (`fleet`/`gpuhub` retired in PR #551) ──────

def test_batch3_pure_ask(tmp_path: Path) -> None:
    # Pure-reasoning zero-browse ask + `--context` file inlining
    repo = tmp_path / "ask_repo"
    repo.mkdir()
    ctx_f = repo / "model.py"
    ctx_f.write_text("def forward(x): return x * 2\n", encoding="utf-8")
    seen_cwd: list[Path] = []
    seen_prompt: list[str] = []
    def fake_ask_runner(cmd, **kw):
        seen_cwd.append(Path(kw["cwd"]).resolve())
        seen_prompt.append(str(kw.get("input") or ""))
        return subprocess.CompletedProcess(cmd, 0, "DERIVED_PROOF", "")
    dres = dispatch_gpt.dispatch_worker(
        repo=repo, task_id="pure1", prompt="Derive gradient.", model="openai/o3-pro",
        sandbox="read-only", context_files=[ctx_f], pure_reasoning=True, runner=fake_ask_runner,
    )
    assert dres["ok"] is True and seen_cwd and seen_cwd[0] != repo.resolve()
    assert "def forward(x): return x * 2" in seen_prompt[0]
    assert "Do NOT invoke shell/file-browsing commands" in seen_prompt[0]


# ── Batch 4: Evidence Seal, Frontier, Joint Figure Audit, Hooks ──────────────

def test_batch4_frontier_hallucination_and_jsonl_integrity(tmp_path: Path, monkeypatch) -> None:
    # D2 + D3: frontier fallback reads `new_papers`, respects max_papers, blocks hallucinated IDs everywhere
    monkeypatch.setattr(rds_frontier, "fetch_arxiv_recent", lambda *a, **k: [])
    monkeypatch.setattr(rds_frontier, "fetch_openalex_recent", lambda *a, **k: [])
    monkeypatch.setattr(rds_frontier, "scan_external_frontier", lambda *a, **k: {
        "new_papers": [{"id": "arXiv:2601.12345", "title": "Real Paper", "date": "2026-01-10", "abstract": "real", "url": "https://arxiv.org/abs/2601.12345"}],
        "known_total": 0,
    })
    def hallu_caller(prompt, target, **kw):
        if '"queries"' in prompt:
            return json.dumps({"queries": ["looped world model"]}), ""
        return json.dumps({
            "sota_horizon": "arXiv:2601.12345 leads.",
            "field_relation": "extendable",
            "prior_weaknesses_and_our_edge": [
                {"paper_id": "arXiv:9999.99999", "weakness": "fake", "how_we_beat_it": "fake"},
                {"paper_id": "arXiv:2601.12345", "weakness": "slow", "how_we_beat_it": "fast"},
            ],
            "must_cite_baselines": [{"id": "arXiv:9999.99999", "title": "Fake"}, {"id": "arXiv:2601.12345", "title": "Wrong"}],
            "open_gap_to_win": "real gap",
            "new_papers_to_save": [{"id": "arXiv:9999.99999", "finding": "fake"}],
        }), ""
    al = fa.align_frontier("new architecture", project_root=tmp_path, max_papers=4, auto_save=True, caller=hallu_caller, allow_network=True, profile={"vault": None})
    assert al["papers_considered"] == 1
    assert [w["paper_id"] for w in al["alignment"]["prior_weaknesses_and_our_edge"]] == ["arXiv:2601.12345"]
    assert [b["id"] for b in al["alignment"]["must_cite_baselines"]] == ["arxiv:2601.12345"]
    assert al["alignment"]["must_cite_baselines"][0]["title"] == "Real Paper"
    assert "arxiv:9999.99999" in al["rejected_hallucinated_ids"]

    # D3 in digest_frontier: hallucinated paper ID must NOT be persisted
    dig = fw.digest_frontier(
        "test", project_root=tmp_path, dry_run=False, profile={"vault": None},
        fetcher=lambda *a, **k: [{"id": "arXiv:2601.12345", "title": "Real Paper", "date": "2026-01-10", "abstract": "a", "url": "u"}],
        llm_caller=lambda *a, **k: json.dumps([{"id": "arXiv:9999.99999", "title": "Ghost", "finding": "Ghost finding"}]),
    )
    assert dig["saved_count"] == 0 and dig["entries"] == []

    # D4: corrupt JSONL refuses to overwrite
    bad_jsonl = tmp_path / "corrupt.jsonl"
    bad_jsonl.write_text('{"id":"ok"}\n{BROKEN JSON\n', encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt JSONL"):
        rds_frontier.add_frontier_entry(bad_jsonl, paper_id="arXiv:2601.00001", title="T", finding="F")
