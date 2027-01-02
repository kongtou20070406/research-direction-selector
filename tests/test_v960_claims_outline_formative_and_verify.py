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

    # 1. Freeze a claim + lock + voice anchor via `rds.doc.ledger` (`rds issues` CLI retired in PR #551)
    rds_issue_ledger.add_lock(
        pdir, target_kind="title", rule="Keep title verbatim", exact="Anisotropic Elliptical Attention for Retinal Scans"
    )
    rds_paper_claims.add_claim(
        pdir,
        proposition="Elliptical pretraining expands the low-rank physical subspace",
        scope="8.2MP retinal scans",
        comparison_baseline="matched-budget square window",
        condition="during pretraining",
        evidence_ref="Table 1",
        grounding="G3",
        required_patterns=[r"low-rank\s+physical\s+subspace\s+during\s+pretraining"],
    )
    rds_paper_claims.add_voice_anchor(
        pdir,
        scope="conclusion",
        before="A limitation of our method is that it fails when structures are isotropic.",
        after="We pinpoint the exact boundary: gains vanish on isotropic blobs where square windows suffice.",
        note="Frame boundary as discovery, not apology",
    )

    # 2. Explicit claim amendment records auditable diff
    amd = rds_paper_claims.amend_claim(pdir, "CLM-001", reason="Added 3-seed CI provenance in Table 1", grounding="G4")
    assert amd["claim"]["grounding"] == "G4" and amd["claim"]["status"] == "amended"
    assert amd["claim"]["amendments"][0]["diff"]["grounding"] == {"old": "G3", "new": "G4"}

    # 3. `rds.doc.ledger.format_claims_for_prompt` injects frozen claims & voice anchors
    clm_txt = rds_paper_claims.format_claims_for_prompt(rds_issue_ledger.load_ledger(pdir)[0])
    assert "CLM-001" in clm_txt and "during pretraining" in clm_txt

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


def test_ledger_charter_caps() -> None:
    lines = (ROOT / "rds/doc/ledger.py").read_text(encoding="utf-8-sig").splitlines()
    assert len(lines) <= 1_000, f"rds/doc/ledger.py exceeded 1000L: {len(lines)}"
    assert [i + 1 for i, ln in enumerate(lines) if len(ln) > 180] == [], "rds/doc/ledger.py has >180-char lines"
