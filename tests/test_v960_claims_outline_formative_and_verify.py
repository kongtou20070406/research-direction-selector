"""Zero-token tests for RDS v9.6.0: Freeze-the-Claim, 30s Reverse Outline, Prior-Art Dossier, Formative Review, and Verify Hook."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import rds_cli  # noqa: E402
from rds.doc import ledger as rds_issue_ledger  # noqa: E402
from rds.doc import ledger as rds_paper_claims  # noqa: E402
from rds.doc import review_core as review_format_lib  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402
from rds.doc import review_readers as section_brief  # noqa: E402


def _make_paper(tmp_path: Path, *, title: str = "Anisotropic Elliptical Attention for Retinal Scans", body: str = "") -> Path:
    pdir = tmp_path / "paper"
    pdir.mkdir(parents=True, exist_ok=True)
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        f"\\title{{{title}}}\n"
        "\\begin{abstract}\n" + ("We accelerate elliptical attention for retinal vessel segmentation. " * 8) + "\n\\end{abstract}\n"
        "\\section{Introduction}\n" + ("Fixed square windows waste samples on thin vessels. " * 12) + "\n"
        "\\section{Method}\n" + ("Mapping each ellipse to a unit circle turns overlap into a one-step radius test. " * 14) + f" {body}\n"
        "\\section{Experiments}\n" + ("Table 1 compares matched-budget baselines across 8.2MP retinal scans during pretraining. " * 12) + "\n"
        "\\section{Conclusion}\n" + ("Elliptical attention aligns receptive geometry with thin structures. " * 8) + "\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    return main_tex


def _mock_proc(cmd: list[str], payload: dict) -> subprocess.CompletedProcess:
    out_f = next(
        (Path(cmd[i + 1]) for i, tok in enumerate(cmd) if tok in ("-o", "--output-last-message") and i + 1 < len(cmd)),
        None,
    )
    if out_f is not None:
        out_f.write_text(json.dumps(payload), encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")


def test_frozen_claims_amendments_voice_anchors_and_verify_auto_hook(tmp_path: Path, capsys) -> None:
    main_tex = _make_paper(tmp_path, body="This expands the low-rank physical subspace during pretraining.")
    pdir = main_tex.parent

    # 1. Freeze a claim + lock + voice anchor via CLI `rds issues`
    assert rds_cli.main([
        "issues", "lock", str(pdir), "--target", "title",
        "--rule", "Keep title verbatim", "--exact", "Anisotropic Elliptical Attention for Retinal Scans",
    ]) == 0
    assert rds_cli.main([
        "issues", "claim-add", str(pdir),
        "--prop", "Elliptical pretraining expands the low-rank physical subspace",
        "--scope", "8.2MP retinal scans", "--baseline", "matched-budget square window",
        "--condition", "during pretraining", "--evidence", "Table 1", "--grounding", "G3",
        "--require", r"low-rank\s+physical\s+subspace\s+during\s+pretraining",
    ]) == 0
    assert rds_cli.main([
        "issues", "voice-add", str(pdir), "--scope", "conclusion",
        "--before", "A limitation of our method is that it fails when structures are isotropic.",
        "--after", "We pinpoint the exact boundary: gains vanish on isotropic blobs where square windows suffice.",
        "--note", "Frame boundary as discovery, not apology",
    ]) == 0
    capsys.readouterr()

    # 2. Explicit claim amendment records auditable diff
    assert rds_cli.main([
        "issues", "claim-amend", str(pdir), "--id", "CLM-001",
        "--reason", "Added 3-seed CI provenance in Table 1", "--grounding", "G4", "--json",
    ]) == 0
    amd = json.loads(capsys.readouterr().out)
    assert amd["claim"]["grounding"] == "G4" and amd["claim"]["status"] == "amended"
    assert amd["claim"]["amendments"][0]["diff"]["grounding"] == {"old": "G3", "new": "G4"}

    # 3. `rds brief --paper` injects frozen claims AND voice anchors
    brief_md = section_brief.format_brief_markdown(section_brief.build_brief("conclusion", venue="icml", paper_dir=pdir))
    assert "Frozen Claim-Evidence Contracts" in brief_md and "CLM-001" in brief_md and "during pretraining" in brief_md
    assert "Author Voice & Framing Anchors" in brief_md and "exact boundary" in brief_md

    # 4. `rds verify` automatically runs 0-token `issue_ledger` check (PASS on clean, FAIL on silent qualifier deletion!)
    assert rds_cli.main(["verify", str(pdir), "--json"]) == 0
    v_ok = json.loads(capsys.readouterr().out)
    assert "issue_ledger" in v_ok["checks_run"] and v_ok["check_statuses"]["issue_ledger"] == "PASS"

    # Simulate Obelisk ICML 12-23 14:31 Verification-Target Drift (silently drops required qualifier phrase!)
    _make_paper(tmp_path, body="The model learns useful representations.")
    assert rds_cli.main(["verify", str(pdir), "--json"]) == 1
    v_bad = json.loads(capsys.readouterr().out)
    assert v_bad["check_statuses"]["issue_ledger"] == "FAIL"
    assert any("claim_breach[CLM-001]" in e for e in v_bad["errors"])


def test_outline_mode_prior_art_dossier_and_anti_paper_laundering(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / ".rds").mkdir(parents=True)
    (proj / ".rds" / "frontier.jsonl").write_text(
        json.dumps({
            "id": "arxiv:2504.12345",
            "title": "Deformable Elliptical Attention for Thin Retinal Vessels",
            "date": "2025-04-12",
            "finding": "Uses 9x9 circular baselines and 64-sample deformable kernels on HRF.",
        }) + "\n",
        encoding="utf-8",
    )
    main_tex = _make_paper(proj, body="This expands the low-rank physical subspace during pretraining.")
    pdir = main_tex.parent
    rds_paper_claims.add_claim(
        pdir,
        proposition="Elliptical mapping accelerates attention on thin vessels without losing F1",
        scope="8.2MP retinal scans",
        comparison_baseline="matched-budget square window",
        condition="during pretraining",
        evidence_ref="Table 1",
        grounding="G3",
    )

    seen_prompts: list[str] = []

    def _run_outline(payload: dict) -> dict:
        def _runner(cmd, **kw):
            pin = kw.get("input", "")
            seen_prompts.append(pin)
            if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
                return _mock_proc(
                    cmd,
                    {
                        "front_verdict": {"readable_cold": True, "zip_archive_risk": "low", "top_front_friction": "none"},
                        "undefined_forward_refs": [],
                        "page1_evictions": [],
                        "zip_paragraphs": [],
                    },
                )
            assert "GROUNDED PRIOR-ART DOSSIER" in pin and "arxiv:2504.12345" in pin
            assert "FROZEN CLAIM-EVIDENCE CONTRACTS" in pin and "CLM-001" in pin
            return _mock_proc(cmd, payload)

        return review_panel.run_outline(
            main_tex, out_dir=tmp_path / f"out_{id(payload)}", history_dir=tmp_path / f"h_{id(payload)}", runner=_runner
        )

    # Case A: Clean outline + CLM-001 supported at G3 -> PASS
    clean_p = {
        "outline_verdict": {"spine_coherent": True, "top_structural_defect": "none", "laundering_risk": "low", "ready_to_rewrite_prose": True},
        "reverse_outline": [
            {"section": "Intro", "para": 1, "actual_argument": "Square windows waste samples on thin vessels.", "bridge_to_next": "Motivates elliptical windows.", "flag": "ok"},
            {"section": "Method", "para": 2, "actual_argument": "Unit-circle mapping enables one-step radius test.", "bridge_to_next": "Evaluated in Exp.", "flag": "ok"},
        ],
        "claim_evidence_matrix": [
            {
                "claim_id": "CLM-001", "location": "Abstract",
                "proposition": "Elliptical mapping accelerates attention without losing F1",
                "qualifiers": {"scope": "8.2MP retinal scans", "comparison_baseline": "matched-budget square window", "condition": "during pretraining"},
                "evidence_ref": "Table 1", "grounding": "G3", "verdict": "supported", "note": "Anchored in Table 1.",
            }
        ],
    }
    res_ok = _run_outline(clean_p)
    assert res_ok["ok"] is True and res_ok["complete"] is True and res_ok["prior_art_count"] == 1
    assert "OUTLINE_DIGEST [PASS]" in review_format_lib.format_review_compact(res_ok)

    # Case B: Paper Laundering + Grounding Downgrade (G3 -> G1) + Missing Bridge -> FAIL CLOSED
    drift_p = {
        "outline_verdict": {"spine_coherent": False, "top_structural_defect": "Unit-circle bridge missing; smooth prose hides G1 claim.", "laundering_risk": "high", "ready_to_rewrite_prose": False},
        "reverse_outline": [
            {"section": "Method", "para": 2, "actual_argument": "Applies affine transform to ellipse.", "bridge_to_next": "MISSING", "flag": "missing_bridge"},
        ],
        "claim_evidence_matrix": [
            {
                "claim_id": "CLM-001", "location": "Abstract",
                "proposition": "Elliptical mapping improves general vision tasks",
                "qualifiers": {"scope": "dropped", "comparison_baseline": "missing", "condition": "dropped"},
                "evidence_ref": "narrative only", "grounding": "G1", "verdict": "qualifier_drifted",
                "note": "Dropped pretraining condition & matched-budget qualifier.",
            },
            {
                "claim_id": "NEW-01", "location": "Method",
                "proposition": "69-sample budget is theoretically optimal",
                "qualifiers": {}, "evidence_ref": "MISSING", "grounding": "G0", "verdict": "unsupported",
                "note": "Unverified constant rationale.",
            },
        ],
    }
    res_bad = _run_outline(drift_p)
    assert res_bad["ok"] is False and res_bad["drifted_claim_count"] == 1 and res_bad["unsupported_claim_count"] == 2
    assert res_bad["claim_audit"]["grounding_downgrades"] == [{"id": "CLM-001", "floor": "G3", "observed": "G1"}]
    dig = review_format_lib.format_review_compact(res_bad)
    assert "OUTLINE_DIGEST [FAIL]" in dig and "CLAIM_DRIFT: ['CLM-001']" in dig
    assert "LAUNDERING_RISK=high" in dig and "[OUTLINE/missing_bridge]" in dig

    # Case C: Silent omission of frozen CLM-001 -> FAIL CLOSED INCOMPLETE
    omit_p = {**clean_p, "claim_evidence_matrix": []}
    res_omit = _run_outline(omit_p)
    assert res_omit["ok"] is False and res_omit["complete"] is False
    assert res_omit["claim_audit"]["missing_claim_ids"] == ["CLM-001"]


def test_formative_no_score_review_cli_default_and_charter_caps(tmp_path: Path, capsys) -> None:
    main_tex = _make_paper(tmp_path)
    pdir = main_tex.parent

    # 1. `rds review` CLI defaults to AAAI-26 score-free formative diagnostics; `--scored` restores 1-6 scores
    assert rds_cli.main(["review", str(pdir), "--dry-run"]) == 0
    dry_form = json.loads(capsys.readouterr().out)
    assert dry_form["scoring_mode"] == "formative"

    assert rds_cli.main(["review", str(pdir), "--scored", "--dry-run"]) == 0
    dry_sc = json.loads(capsys.readouterr().out)
    assert dry_sc["scoring_mode"] == "scored"

    # 2. Even if an LLM leaks `score_6: 5.5` in formative mode, normalizer strips scores completely
    def _leaking_runner(cmd, **kw):
        assert "AAAI-26 NO-SCORE FORMATIVE DIAGNOSTIC MODE" in kw.get("input", "")
        return _mock_proc(
            cmd,
            {
                "score_6": 5.5,
                "subscores": {"method": 5.5, "novelty": 5.0, "exposition": 6.0},
                "confidence": 4,
                "claim_alignment": "partial",
                "summary": "Polished prose but missing unit-circle overlap derivation.",
                "strengths": ["Clear problem motivation"],
                "weaknesses": ["Missing overlap bridge"],
                "blockers": [
                    {
                        "severity": "major", "kind": "evidence", "destination": "method",
                        "threatens": "efficiency claim", "cheapest_fix": "reword-definition",
                        "location": "Method §3.2", "search_quote": "Mapping each ellipse",
                        "issue": "Missing radius check step", "fix": "State 1-step unit-circle distance check",
                    }
                ],
                "claim_evidence_matrix": [
                    {
                        "claim_id": "NEW-01", "location": "Abstract", "proposition": "Accelerates retinal segmentation",
                        "qualifiers": {"scope": "8.2MP"}, "evidence_ref": "Table 1", "grounding": "G3", "verdict": "supported",
                    }
                ],
                "sources_consulted": [],
            },
        )

    res = review_panel.run_panel(main_tex, out_dir=tmp_path / "out_form", formative=True, runner=_leaking_runner, history_dir=tmp_path / "hist")
    assert res["ok"] is True and res["scoring_mode"] == "formative"
    assert res["consensus_score_6"] is None and res["reviews"][0]["score_6"] is None and res["subscores"] == {}
    dig = review_format_lib.format_review_compact(res)
    assert "(formative/no-score)" in dig and "overall=" not in dig

    # 3. Charter caps across ALL touched modules
    for rel in ("rds/doc/ledger.py", "rds/doc/ledger.py", "rds/doc/review_readers.py", "rds/doc/review_panel.py"):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= 1_000, f"{rel} exceeded 1000L: {len(lines)}"
        assert [i + 1 for i, ln in enumerate(lines) if len(ln) > 180] == [], f"{rel} has >180-char lines"


def test_ai_single_shot_ingest_atomicity_dedupe_and_silent_reflex(tmp_path: Path, capsys) -> None:
    main_tex = _make_paper(tmp_path, body="This expands the low-rank physical subspace during pretraining.")
    pdir = main_tex.parent
    batch_file = tmp_path / "turn_batch.json"
    batch_payload = {
        "locks": [{"target": "title", "rule": "Keep title verbatim", "exact": "Anisotropic Elliptical Attention for Retinal Scans"}],
        "issues": [{"summary": "Ban isotropic circular strawman", "kind": "framing", "family_key": "iso_ban", "forbid": [r"\bisotropic\s+circular\b"]}],
        "claims": [{"prop": "Expands low-rank physical subspace during pretraining", "scope": "Reacher", "condition": "during pretraining", "grounding": "G3"}],
        "voice_anchors": [{"before": "A limitation is...", "after": "We pinpoint the exact boundary...", "note": "Positive boundary"}],
    }
    batch_file.write_text(json.dumps(batch_payload), encoding="utf-8")

    # 1. Single-shot atomic ingest via CLI `--file`
    assert rds_cli.main(["issues", "ingest", str(pdir), "--file", str(batch_file), "--json"]) == 0
    r1 = json.loads(capsys.readouterr().out)
    assert r1["ok"] is True and r1["added"] == {"locks": ["LOCK-001"], "issues": ["ISS-001"], "claims": ["CLM-001"], "voice_anchors": ["VA-001"]}

    # 2. Repeat ingest is idempotent (no duplicate LOCK/CLM/VA)
    assert rds_cli.main(["issues", "ingest", str(pdir), "--file", str(batch_file), "--json"]) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["skipped_duplicates"] >= 3 and r2["added"]["locks"] == [] and r2["added"]["claims"] == []

    # 3. Atomic fail-closed: bad regex on item 2 leaves disk untouched (ZERO partial writes!)
    before_bytes = (pdir / ".rds" / "issue_ledger.json").read_bytes()
    bad_file = tmp_path / "bad_batch.json"
    bad_file.write_text(
        json.dumps({
            "locks": [{"target": "figure", "rule": "Keep Fig 1"}],
            "issues": [{"summary": "Bad regex", "forbid": ["[unclosed"]}],
        }),
        encoding="utf-8",
    )
    assert rds_cli.main(["issues", "ingest", str(pdir), "--file", str(bad_file)]) == 2
    assert (pdir / ".rds" / "issue_ledger.json").read_bytes() == before_bytes

    # 4. AI reflex rules present in SKILL.md & triggers.json
    sk = (ROOT / "skills" / "paper-write" / "SKILL.md").read_text(encoding="utf-8")
    tr = (ROOT / "skills" / "paper-write" / "triggers.json").read_text(encoding="utf-8")
    assert "rds issues ingest" in sk and "CLI is for AI only" in sk
    assert "rds issues ingest" in tr and "plain outline/claim table" in tr
