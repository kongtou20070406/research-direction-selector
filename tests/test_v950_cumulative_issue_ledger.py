"""Zero-token tests for RDS v9.5.0: monotonic cumulative issue ledger & immutable author locks."""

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
from rds.doc import review_core as review_format_lib  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402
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


def _write_mock_payload(cmd: list[str], payload: dict) -> subprocess.CompletedProcess:
    out_f = next(
        (Path(cmd[i + 1]) for i, tok in enumerate(cmd) if tok in ("-o", "--output-last-message") and i + 1 < len(cmd)),
        None,
    )
    if out_f is not None:
        out_f.write_text(json.dumps(payload), encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")


def test_deterministic_ledger_locks_regressions_and_fail_closed(tmp_path: Path, capsys) -> None:
    main_tex = _make_paper(tmp_path, body_extra="% isotropic circular comment should be ignored\n")
    pdir = main_tex.parent

    # 1. Add author lock + issue via CLI `rds issues`
    assert rds_cli.main([
        "issues", "lock", str(pdir), "--target", "title",
        "--rule", "Keep paper title verbatim",
        "--exact", "Anisotropic Elliptical Window Attention",
    ]) == 0
    assert rds_cli.main([
        "issues", "add", str(pdir),
        "--summary", "Stop calling baseline isotropic circular window",
        "--kind", "framing", "--scope", "global", "--family", "isotropic_circular_strawman",
        "--forbid", r"\bisotropic\s+circular\b",
        "--require", r"one-step\s+radius\s+test",
    ]) == 0
    capsys.readouterr()

    # 2. Clean text passes deterministic check (comment & appendix excluded by default)
    assert rds_cli.main(["issues", "check", str(pdir), "--json"]) == 0
    chk_ok = json.loads(capsys.readouterr().out)
    assert chk_ok["ok"] is True and chk_ok["checked_locks"] == 1 and chk_ok["checked_issues"] == 1

    # 3. Mark issue verified_closed, then re-introduce forbidden phrase -> deterministic regression flips status & recurrence
    assert rds_cli.main(["issues", "mark", str(pdir), "--id", "ISS-001", "--status", "verified_closed", "--note", "fixed in v2"]) == 0
    capsys.readouterr()

    _make_paper(tmp_path, title="Changed Wrong Title", body_extra="Unlike an isotropic circular window, we adapt.")
    assert rds_cli.main(["issues", "check", str(pdir), "--update", "--json"]) == 1
    chk_bad = json.loads(capsys.readouterr().out)
    assert chk_bad["ok"] is False
    assert [b["id"] for b in chk_bad["lock_breaches"]] == ["LOCK-001"]
    assert [r["id"] for r in chk_bad["regressions"]] == ["ISS-001"]

    ledger, lpath, existed = rds_issue_ledger.load_ledger(pdir)
    assert existed is True
    assert ledger["issues"][0]["status"] == "regressed"
    assert ledger["issues"][0]["recurrence_count"] == 1

    # 4. section_brief --paper injects locks + regressed issues before rewrites
    brief_md = section_brief.format_brief_markdown(section_brief.build_brief("method", venue="icme", paper_dir=pdir))
    assert "Cumulative Anti-Regression Ledger" in brief_md
    assert "LOCK-001" in brief_md and "Keep paper title verbatim" in brief_md
    assert "ISS-001" in brief_md and "REGRESSED x1" in brief_md

    # 5. Corrupt ledger fails closed (NEVER silently overwritten)
    lpath.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(ValueError, match="Corrupt issue ledger"):
        rds_issue_ledger.load_ledger(pdir)
    assert rds_cli.main(["issues", "check", str(pdir)]) == 2
    assert lpath.read_text(encoding="utf-8") == "{corrupt json"


def test_reader_stage2_cumulative_ledger_pass_regression_omission_and_false_closure(tmp_path: Path) -> None:
    main_tex = _make_paper(tmp_path, body_extra="after warmup latency is low.")
    pdir = main_tex.parent

    rds_issue_ledger.add_lock(
        pdir, target_kind="title", rule="Keep title unchanged", exact="Anisotropic Elliptical Window Attention"
    )
    rds_issue_ledger.add_issue(
        pdir,
        summary="Bridge ellipse-to-unit-circle to one-step overlap check",
        kind="bridge",
        scope="Method",
        family_key="unit_circle_bridge",
        required_patterns=[r"one-step\s+radius\s+test"],
    )
    rds_issue_ledger.mark_issue(pdir, "ISS-001", "verified_closed", note="verified earlier")
    rds_issue_ledger.add_issue(
        pdir,
        summary="Remove lab jargon 'after warmup'",
        kind="register",
        scope="Experiments",
        family_key="warmup_jargon",
        forbidden_patterns=[r"\bafter\s+warmup\b"],
    )

    def _run_with_global_payload(global_payload: dict, *, sync_ledger: bool = True) -> dict:
        def _runner(cmd, **kw):
            pin = kw.get("input", "")
            if "WHOLE-PAPER editorial audit" in pin:
                assert "CUMULATIVE ISSUE LEDGER & AUTHOR LOCKS" in pin
                assert "ISS-001" in pin and "ISS-002" in pin and "LOCK-001" in pin
                return _write_mock_payload(cmd, global_payload)
            return _write_mock_payload(
                cmd,
                {
                    "scope": "Section",
                    "verdict": {"summary": "ok", "feels_like_lab_report": False, "can_follow_without_peeking": True},
                    "findings": [],
                },
            )

        return review_panel.run_reader(
            main_tex, out_dir=tmp_path / f"out_{id(global_payload)}", history_dir=tmp_path / f"h_{id(global_payload)}",
            runner=_runner, sync_ledger=sync_ledger,
        )

    # Case A: LLM falsely claims ISS-002 ("after warmup") is fixed, but 0-token guard still matches -> override prevents false closure!
    base_global = {
        "global_verdict": {"narrative_spine": "clean", "patch_scar_level": "low", "proportion_note": "ok", "ready_for_human": True},
        "global_findings": [],
        "defect_families": [],
        "rewrite_plan": [],
        "unresolved_provenance": [],
        "ledger_verdicts": [
            {"id": "ISS-001", "verdict": "holds", "evidence": "radius test explicit"},
            {"id": "ISS-002", "verdict": "fixed", "evidence": "removed warmup"},
        ],
        "lock_verdicts": [{"id": "LOCK-001", "verdict": "holds", "evidence": "title exact"}],
    }
    res_override = _run_with_global_payload(base_global)
    assert res_override["ok"] is True and res_override["complete"] is True
    assert res_override["ledger_audit"]["false_closure_overrides"] == ["ISS-002"]
    ledger_now, _, _ = rds_issue_ledger.load_ledger(pdir)
    assert ledger_now["issues"][1]["status"] == "open"  # NOT falsely closed!

    # Case B: Silent omission of ISS-002 -> fail-closed incomplete!
    omit_global = {
        **base_global,
        "ledger_verdicts": [{"id": "ISS-001", "verdict": "holds", "evidence": "ok"}],
    }
    res_omit = _run_with_global_payload(omit_global, sync_ledger=False)
    assert res_omit["ok"] is False and res_omit["complete"] is False
    assert res_omit["ledger_audit"]["missing_ledger_ids"] == ["ISS-002"]
    dig_omit = review_format_lib.format_review_compact(res_omit)
    assert "READER_DIGEST [FAIL INCOMPLETE]" in dig_omit and "LEDGER_OMITTED" in dig_omit

    # Case C: Read-only `--no-ledger-sync` detects family_key regression WITHOUT mutating disk
    fam_reg_global = {
        **base_global,
        "defect_families": [
            {
                "family": "unit_circle_bridge",
                "kind": "bridge",
                "impact": "block",
                "summary": "Unit-circle overlap bridge regressed.",
                "finding_ids": ["G01"],
                "sections": ["Method"],
                "action": "rewrite_section",
            }
        ],
    }
    res_ro = _run_with_global_payload(fam_reg_global, sync_ledger=False)
    assert res_ro["ok"] is False and res_ro["regressed_count"] == 1
    assert res_ro["ledger_audit"]["regressed_ids"] == ["ISS-001"]
    assert rds_issue_ledger.load_ledger(pdir)[0]["issues"][0]["status"] == "verified_closed"

    # Case D: Semantic regression + lock breach with sync_ledger=True -> increments recurrence on disk + surfaces in digest
    reg_global = {
        **base_global,
        "ledger_verdicts": [
            {"id": "ISS-001", "verdict": "regressed", "evidence": "bridge dropped again"},
            {"id": "ISS-002", "verdict": "still_open", "evidence": "still says after warmup"},
        ],
        "lock_verdicts": [{"id": "LOCK-001", "verdict": "violated", "evidence": "title altered"}],
    }
    res_reg = _run_with_global_payload(reg_global, sync_ledger=True)
    assert res_reg["ok"] is False and res_reg["regressed_count"] == 1 and res_reg["lock_breach_count"] == 1
    dig_reg = review_format_lib.format_review_compact(res_reg)
    assert "REGRESSIONS=1 ['ISS-001']" in dig_reg and "LOCK_BREACH=1 ['LOCK-001']" in dig_reg
    after_reg, _, _ = rds_issue_ledger.load_ledger(pdir)
    assert after_reg["issues"][0]["status"] == "regressed" and after_reg["issues"][0]["recurrence_count"] == 1

    # Case E: Clean manuscript + all issues fixed + new family auto-upserted -> PASS and monotonically stored
    _make_paper(tmp_path, body_extra="steady-state latency is measured cleanly.")
    clean_global = {
        **base_global,
        "defect_families": [
            {
                "family": "fig3_overlap",
                "kind": "exhibit",
                "impact": "friction",
                "summary": "Figure 3 axis labels overlap.",
                "finding_ids": ["S01"],
                "sections": ["Experiments"],
                "action": "fix_exhibit",
            }
        ],
        "ledger_verdicts": [
            {"id": "ISS-001", "verdict": "fixed", "evidence": "bridge restored"},
            {"id": "ISS-002", "verdict": "fixed", "evidence": "steady-state used"},
        ],
        "lock_verdicts": [{"id": "LOCK-001", "verdict": "holds", "evidence": "exact title"}],
    }
    res_clean = _run_with_global_payload(clean_global, sync_ledger=True)
    assert res_clean["ok"] is True and res_clean["complete"] is True
    assert set(res_clean["ledger_audit"]["closed_ids"]) == {"ISS-001", "ISS-002"}
    assert res_clean["ledger_audit"]["upserted_ids"] == ["ISS-003"]
    final_ledger, _, _ = rds_issue_ledger.load_ledger(pdir)
    assert [i["status"] for i in final_ledger["issues"]] == ["verified_closed", "verified_closed", "open"]


def test_v950_charter_caps_and_cli_route() -> None:
    assert "issues" in rds_cli._ROUTES
    for rel, max_lines in (("rds/doc/ledger.py", 1_000), ("rds/doc/review_readers.py", 1_000)):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= max_lines, f"{rel} has {len(lines)} lines (> {max_lines})"
        assert [i + 1 for i, ln in enumerate(lines) if len(ln) > 180] == [], f"{rel} has >180-char line"

    sk_raw = (ROOT / "skills" / "paper-write" / "SKILL.md").read_bytes()
    wc_raw = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_bytes()
    wc_crlf = wc_raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    assert len(sk_raw) <= 2_816
    assert len(wc_raw) <= 4_608 and len(wc_crlf) <= 4_570
