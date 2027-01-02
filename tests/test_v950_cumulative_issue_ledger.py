"""Zero-token tests for RDS v9.5.0: monotonic cumulative issue ledger & immutable author locks (PR #551 API)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.doc import ledger as rds_issue_ledger  # noqa: E402
from rds.doc import review_readers as section_brief  # noqa: E402


def _make_paper(tmp_path: Path, *, title: str = "Anisotropic Elliptical Window Attention", body_extra: str = "") -> Path:
    pdir = tmp_path / "paper"
    pdir.mkdir(parents=True, exist_ok=True)
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        f"\\title{{{title}}}\n"
        "\\begin{abstract}\n" + ("We segment thin structures accurately with elliptical windows. " * 10) + "\n\\end{abstract}\n"
        "\\section{Introduction}\n" + ("Existing fixed square windows miss elongated structures. " * 14) + "\n"
        "\\section{Method}\n" + ("Mapping each ellipse to a unit circle turns overlap into a one-step radius test. " * 16) + f" {body_extra}\n"
        "\\section{Experiments}\n" + ("On 8.2MP retinal scans, our method accelerates attention without losing F1. " * 14) + "\n"
        "\\section{Conclusion}\n" + ("Elliptical windows align attention geometry with thin structures. " * 10) + "\n"
        "\\appendix\n\\section{Appendix}\nAfter warmup isotropic circular baseline table.\n\\end{document}\n",
        encoding="utf-8",
    )
    return main_tex


def test_deterministic_ledger_locks_regressions_and_fail_closed(tmp_path: Path) -> None:
    main_tex = _make_paper(tmp_path, body_extra="% isotropic circular comment should be ignored\n")
    pdir = main_tex.parent

    rds_issue_ledger.add_lock(
        pdir, target_kind="title", rule="Keep paper title verbatim", exact="Anisotropic Elliptical Window Attention"
    )
    rds_issue_ledger.add_issue(
        pdir,
        summary="Stop calling baseline isotropic circular window",
        kind="framing",
        scope="global",
        family_key="isotropic_circular_strawman",
        forbidden_patterns=[r"\bisotropic\s+circular\b"],
        required_patterns=[r"one-step\s+radius\s+test"],
    )
    rds_issue_ledger.mark_issue(pdir, "ISS-001", "verified_closed", note="fixed in v2")

    chk_ok = rds_issue_ledger.check_ledger_deterministic(pdir)
    assert chk_ok["ok"] is True and chk_ok["checked_locks"] == 1 and chk_ok["checked_issues"] == 1

    _make_paper(tmp_path, title="Changed Wrong Title", body_extra="Unlike an isotropic circular window, we adapt.")
    chk_bad = rds_issue_ledger.check_ledger_deterministic(pdir)
    assert chk_bad["ok"] is False
    assert [b["id"] for b in chk_bad["lock_breaches"]] == ["LOCK-001"]
    assert [r["id"] for r in chk_bad["regressions"]] == ["ISS-001"]

    ledger, lpath, existed = rds_issue_ledger.load_ledger(pdir)
    assert existed is True

    ledger_prompt = rds_issue_ledger.format_ledger_for_reader_prompt(ledger)
    assert "LOCK-001" in ledger_prompt and "ISS-001" in ledger_prompt
    brief_md = section_brief.format_brief_markdown(section_brief.build_brief("method", venue="icme", paper_dir=pdir))
    assert "One-Shot Drafting Brief (ICME)" in brief_md

    lpath.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(ValueError, match="Corrupt issue ledger"):
        rds_issue_ledger.load_ledger(pdir)
    assert lpath.read_text(encoding="utf-8") == "{corrupt json"


def test_v950_charter_caps() -> None:
    for rel, max_lines in (("rds/doc/ledger.py", 1_000), ("rds/doc/review_readers.py", 1_000)):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= max_lines, f"{rel} has {len(lines)} lines (> {max_lines})"
        assert [i + 1 for i, ln in enumerate(lines) if len(ln) > 180] == [], f"{rel} has >180-char line"

    sk_raw = (ROOT / "skills" / "paper-write" / "SKILL.md").read_bytes()
    wc_raw = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_bytes()
    wc_crlf = wc_raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    assert len(sk_raw) <= 2_816
    assert len(wc_raw) <= 4_608 and len(wc_crlf) <= 4_570
