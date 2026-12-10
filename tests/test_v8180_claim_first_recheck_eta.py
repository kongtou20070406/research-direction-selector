#!/usr/bin/env python3
"""v8.18.0 positive & negative mutation tests for:
1. Claim-before-code review triage (`threatens` auto-demotion, 5-major cap, `cheapest_fix`, repeated-same-claim STOP).
2. Incremental `code-audit --recheck` and explicit `skipped_too_big` (zero silent drops).
3. Narrative spine guards (`NARR-ABS-4DEC`, `NARR-ABS-PVAL`, `SPINE-CONCLUSION-NEW-NUM`, `Let $x$` math-first).
4. First-ETA slip ledger (`rds eta set|done|status` flagging SLIP >10% vs first ETA & OVERDUE).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import paper_narrative_checks as pnc  # noqa: E402
import rds_cli  # noqa: E402
import rds_eta  # noqa: E402
import review_panel as rp  # noqa: E402
import review_triage_lib as rtl  # noqa: E402


def test_claim_before_code_demotion_cap_and_same_claim_stall():
    raw = {
        "score_6": 4.0,
        "summary": "Solid core mechanism but overbroad scope.",
        "blockers": [
            {"severity": "major", "kind": "evidence", "threatens": "", "issue": "Add dataset X", "cheapest_fix": "narrow"},
            *[
                {
                    "severity": "major", "kind": "evidence",
                    "threatens": f"Main claim {i} on multi-hop scaling",
                    "issue": f"Gap {i}", "cheapest_fix": "narrow", "cheapest_fix_why": "Narrow claim to tested depth",
                }
                for i in range(1, 7)
            ],
        ],
    }
    norm = rtl.normalize_review(raw, "fair")
    assert norm is not None
    # Blocker #0 had empty threatens -> demoted; #6 exceeded 5-major cap -> demoted
    assert norm["blockers"][0]["severity"] == "minor" and norm["blockers"][0]["demote_reason"] == "empty_threatens"
    assert norm["blockers"][6]["severity"] == "minor" and norm["blockers"][6]["demote_reason"] == "over_5_cap"
    kept_majors = [b for b in norm["blockers"] if b["severity"] == "major"]
    assert len(kept_majors) == 5

    # All kept majors have non-experiment cheapest_fix -> routes to claim_before_code_triage
    norm["ok"] = True
    triage = rtl.build_triage([norm])
    assert triage["recommended_gate"] == "claim_before_code_triage"
    assert triage["counts"]["claim_first_cheapest_fixes"] == 5

    # Repeated same-claim blocker across consecutive rounds triggers STOP
    prev_summary = {"triage": {"evidence_blockers": [{"severity": "major", "threatens": "Main claim 1 on multi-hop scaling"}]}}
    triage2 = rtl.build_triage([norm], prev_summary=prev_summary)
    assert triage2["same_claim_stall"]["same_claim_stall"] is True
    assert triage2["recommended_gate"] == "stop_rethink_claim"


def test_code_audit_skipped_too_big_and_incremental_recheck(tmp_path: Path):
    code_dir = tmp_path / "exp_code"
    code_dir.mkdir()
    (code_dir / "train.py").write_text("print('ok')\n", encoding="utf-8")
    # Oversized JSON > 512 KB must be explicitly reported, never silently dropped
    (code_dir / "big_dump.json").write_text("x" * (600 * 1024), encoding="utf-8")

    manifest = rp.prepare_code_bundle([code_dir], out_dir=tmp_path / "bundle")
    assert manifest["file_count"] == 1
    assert len(manifest["skipped_too_big"]) == 1
    assert manifest["skipped_too_big"][0]["path"].endswith("big_dump.json")

    prompt = rp.build_code_audit_prompt(file_list=manifest["files"], skipped_too_big=manifest["skipped_too_big"])
    assert "SKIPPED OVER-SIZE FILES" in prompt and "big_dump.json" in prompt

    # Incremental --recheck dry run surfaces prior open findings and sets mode=code-audit-recheck
    prior = tmp_path / "prior_code_audit.json"
    prior.write_text(json.dumps({
        "issues": [{"id": "C1", "severity": "critical", "where": "train.py:1", "summary": "Test leakage"}]
    }), encoding="utf-8")
    res = rp.run_code_audit([code_dir], out_dir=tmp_path / "out", recheck_from=prior, dry_run=True)
    assert res["recheck"] is True and res["mode"] == "code-audit-recheck" and res["prior_open_count"] == 1
    assert len(res["skipped_too_big"]) == 1


def test_narrative_checks_abstract_precision_pval_conclusion_new_num_and_let_math():
    clean_tex = (
        "\\begin{abstract}Our operator lifts accuracy from 5.5\\% to 99.6\\% across unseen depths.\\end{abstract}\n"
        "\\section{Method}To eliminate input pinning, we remove per-step reinjection and keep $x_0$ in the frozen cache.\n"
        "\\section{Results}We obtain 99.6\\% accuracy compared to 5.5\\% baseline.\n"
        "\\section{Conclusion}Across all tests, accuracy rises from 5.5\\% to 99.6\\%.\n"
    )
    ok_res = pnc.check_narrative_texts([("main.tex", clean_tex)])
    assert ok_res["errors"] == [] and ok_res["warnings"] == []

    # Negative mutations
    bad_tex = (
        "\\begin{abstract}Accuracy reaches 0.9961 with $p < 0.001$ over baseline.\\end{abstract}\n"
        "\\section{Method}Let $h_t \\in \\mathbb{R}^d$ denote the hidden state.\n"
        "\\section{Results}We observe 99.6\\% accuracy.\n"
        "\\section{Conclusion}Overall efficiency improves by 4.73x on held-out traces.\n"
    )
    bad_res = pnc.check_narrative_texts([("main.tex", bad_tex)])
    wblob = "\n".join(bad_res["warnings"])
    assert "NARR-ABS-4DEC" in wblob
    assert "NARR-ABS-PVAL" in wblob
    assert "SPINE-MATH-FIRST" in wblob
    assert "SPINE-CONCLUSION-NEW-NUM" in wblob


def test_first_eta_slip_ledger_flags_cumulative_slip_and_overdue(tmp_path: Path):
    t0 = dt.datetime(2026, 12, 10, 10, 0, 0)
    rds_eta.record_eta(tmp_path, "350m-run", "+60m", now=t0)  # first ETA = 11:00 (60m budget)
    # Two small +5m slips = +10m total (>10% of 60m initial budget) -> MUST flag SLIP
    rds_eta.record_eta(tmp_path, "350m-run", "11:05", now=t0 + dt.timedelta(minutes=30))
    rds_eta.record_eta(tmp_path, "350m-run", "11:10", now=t0 + dt.timedelta(minutes=50))

    items = rds_eta.summarize_etas(tmp_path, now=t0 + dt.timedelta(minutes=55))
    assert len(items) == 1
    assert items[0]["slip"] is True and items[0]["overdue"] is False and items[0]["slip_min"] == 10.0

    # Past 11:10 -> flags BOTH SLIP and OVERDUE
    late = rds_eta.summarize_etas(tmp_path, now=t0 + dt.timedelta(minutes=80))
    assert late[0]["slip"] is True and late[0]["overdue"] is True

    # Closing removes it from open milestones
    rds_eta.close_eta(tmp_path, "350m-run", now=t0 + dt.timedelta(minutes=85))
    assert rds_eta.summarize_etas(tmp_path, now=t0 + dt.timedelta(minutes=90)) == []

    # CLI `--help` & `status --json` wired cleanly
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert rds_cli.main(["eta", "status", "--dir", str(tmp_path), "--json"]) == 0
    assert json.loads(out.getvalue()) == []
