"""Zero-token tests for RDS v9.4.0: section-parallel outsider reader, defect families, and paper basis."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import review_readers as rds_paper_reader  # noqa: E402
from rds.doc import review_core as review_format_lib  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402
from rds.doc import review_readers as section_brief  # noqa: E402


def _sample_paper_tex() -> str:
    return (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Elliptical Window Attention for Thin Structures}\n"
        "\\begin{abstract}\n" + ("We speed up retinal segmentation with 8 heads and 69 samples. " * 12) + "\n\\end{abstract}\n"
        "\\section{Introduction}\n" + ("Existing circular windows are short. We use 8 heads. " * 16) + "\n"
        "\\section{Method}\n" + ("SECRET_METHOD_UNIT_CIRCLE_XYZ We map ellipses to unit circles with stride 8. " * 25) + "\n"
        "\\section{Experiments}\n" + ("SECRET_EXPERIMENTS_FLEX_XYZ Warmed-up L4 runs 8.2MP scans faster than FlexAttention. " * 25) + "\n"
        "\\section{Conclusion}\n" + ("Summary of elliptical attention boundaries. " * 12) + "\n"
        "\\appendix\n\\section{Appendix Proofs}\nSECRET_APPENDIX_LEAK_XYZ\n\\end{document}\n"
    )


def test_section_partition_strict_zero_lookahead() -> None:
    secs = rds_paper_reader.partition_reader_sections(_sample_paper_tex(), review_panel)
    assert len(secs) >= 3
    front = secs[0]
    assert front["is_front"] is True and front["prior_text"] == ""
    assert "SECRET_METHOD_UNIT_CIRCLE_XYZ" not in front["current_text"]
    assert "SECRET_EXPERIMENTS_FLEX_XYZ" not in front["current_text"]
    assert "SECRET_APPENDIX_LEAK_XYZ" not in front["current_text"]

    method_sec = next(s for s in secs if "Method" in s["title"])
    assert "SECRET_METHOD_UNIT_CIRCLE_XYZ" in method_sec["current_text"]
    assert "SECRET_EXPERIMENTS_FLEX_XYZ" not in method_sec["prior_text"]
    assert "SECRET_EXPERIMENTS_FLEX_XYZ" not in method_sec["current_text"]
    assert "SECRET_APPENDIX_LEAK_XYZ" not in method_sec["current_text"]

    exp_sec = next(s for s in secs if "Experiments" in s["title"])
    assert "SECRET_METHOD_UNIT_CIRCLE_XYZ" in exp_sec["prior_text"]
    assert "SECRET_EXPERIMENTS_FLEX_XYZ" in exp_sec["current_text"]
    assert "SECRET_APPENDIX_LEAK_XYZ" not in exp_sec["current_text"]


def test_section_parallel_reader_uncapped_families_basis_and_digest(tmp_path: Path) -> None:
    pdir = tmp_path / "paper"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(_sample_paper_tex(), encoding="utf-8")
    (pdir / "number_provenance.json").write_text(
        json.dumps([{"metric": "HRF_F1", "value": "81.59", "source": "eval_hrf.json"}]),
        encoding="utf-8",
    )

    # 1. Paper basis scaffolding & non-destructive preservation
    init1 = section_brief.init_paper_basis(pdir, venue="icme")
    assert init1["ok"] and init1["created"] is True and init1["seeded_provenance"] == 1
    init2 = section_brief.init_paper_basis(pdir, venue="icme")
    assert init2["ok"] and init2["created"] is False

    basis_p = Path(init1["path"])
    basis_obj = json.loads(basis_p.read_text(encoding="utf-8"))
    basis_obj["venue_caliper"]["anchors"][0]["title"] = "ICME Reference 2025"
    basis_obj["venue_caliper"]["anchors"][0]["year"] = "2025"
    basis_obj["venue_caliper"]["anchors"][0]["intro_share"] = "22%"
    basis_obj["provenance"].append(
        {
            "name": "sample_budget",
            "value": "69",
            "role": "prior_budget",
            "rationale_kind": "unresolved",
            "source": "",
            "status": "unresolved",
        }
    )
    basis_p.write_text(json.dumps(basis_obj, indent=2), encoding="utf-8")

    brief_md = section_brief.format_brief_markdown(section_brief.build_brief("method", venue="icme", paper_dir=pdir))
    assert "ICME Reference 2025" in brief_md and "UNRESOLVED provenance (1" in brief_md and "sample_budget=69" in brief_md

    # 2. Section-parallel reader with >10 uncapped findings + Stage 2 Global Editor consolidation
    seen_prompts: list[str] = []

    def _mock_runner(cmd, **kw):
        pin = kw.get("input", "")
        seen_prompts.append(pin)
        if "WHOLE-PAPER editorial audit" in pin:
            assert "PAPER BASIS" in pin and "ICME Reference 2025" in pin
            assert "STAGE 1 LOCAL SECTION FINDINGS" in pin
            payload = {
                "global_verdict": {
                    "narrative_spine": "Causal thread breaks at unit-circle step and lab-report setup.",
                    "patch_scar_level": "high",
                    "proportion_note": "Intro is half the caliper share.",
                    "ready_for_human": False,
                },
                "global_findings": [
                    {
                        "id": "G01",
                        "location": "Intro / Global",
                        "kind": "patch_scar",
                        "impact": "block",
                        "anchor": "8 heads and 69 samples",
                        "reader_question": "Why are setup caveats repeated across Intro and Method?",
                        "missing": "Clean-room rewrite unifying design provenance once.",
                        "action": "rewrite_section",
                    }
                ],
                "defect_families": [
                    {
                        "family": "design_provenance",
                        "kind": "setup",
                        "impact": "block",
                        "summary": "Head count, 69 budget, and stride lack provenance.",
                        "finding_ids": ["S01", "S02", "G01"],
                        "sections": ["Front (Abstract & Intro)", "Method"],
                        "action": "verify_source",
                    },
                    {
                        "family": "unit_circle_bridge",
                        "kind": "bridge",
                        "impact": "block",
                        "summary": "Missing 1-step distance test between unit circle and tile skipping.",
                        "finding_ids": ["S03"],
                        "sections": ["Method"],
                        "action": "rewrite_section",
                    },
                ],
                "rewrite_plan": [
                    {
                        "section": "Method",
                        "finding_count": 6,
                        "families": ["design_provenance", "unit_circle_bridge"],
                        "action": "rewrite_section",
                        "target_scope": "Sec 3.1-3.2",
                        "guidance": "State inherited 69 budget and 1-step radius overlap test.",
                    },
                    {
                        "section": "Experiments",
                        "finding_count": 5,
                        "families": ["lab_register"],
                        "action": "rewrite_section",
                        "target_scope": "Sec 4.1",
                        "guidance": "Explain HRF dataset and FlexAttention role before speedups.",
                    },
                ],
                "unresolved_provenance": [
                    {"item": "69-sample budget", "location": "Method", "needed": "verify prior citation"},
                    {"item": "100k tokens", "location": "Intro", "needed": "verify or delete"},
                ],
            }
        else:
            findings = [
                {
                    "id": f"F{i:02d}",
                    "location": f"para {i}",
                    "kind": "setup" if i % 2 else "bridge",
                    "impact": "block" if i == 1 else "friction",
                    "anchor": f"phrase {i}",
                    "reader_question": f"Why choice {i}?",
                    "missing": f"Explain origin {i}.",
                    "action": "verify_source" if i % 2 else "rewrite_paragraph",
                }
                for i in range(1, 5)
            ]
            payload = {
                "scope": "Section",
                "verdict": {
                    "summary": "Multiple ungrounded constants",
                    "feels_like_lab_report": True,
                    "can_follow_without_peeking": False,
                },
                "findings": findings,
            }
        out_f = next((Path(cmd[i + 1]) for i, tok in enumerate(cmd) if tok in ("-o", "--output-last-message") and i + 1 < len(cmd)), None)
        if out_f is not None:
            out_f.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    out_dir = tmp_path / "out_sec"
    res = review_panel.run_reader(main_tex, out_dir=out_dir, focus="why 8 heads?", runner=_mock_runner)
    assert res["ok"] is True and res["complete"] is True
    assert res["granularity"] == "section" and res["paper_basis_loaded"] is True
    assert res["stall_count"] >= 13
    assert len(res["defect_families"]) == 2 and len(res["rewrite_plan"]) == 2
    assert len(res["unresolved_provenance"]) == 2
    assert any("why 8 heads?" in p for p in seen_prompts)

    digest = review_format_lib.format_review_compact(res, out_dir=out_dir)
    assert "READER_DIGEST [PASS]" in digest and "families=2" in digest
    assert "PATCH_SCARS=high" in digest
    assert "rewrite_section (Sec 3.1-3.2)" in digest
    assert "UNRESOLVED_PROVENANCE (2): 69-sample budget, 100k tokens" in digest


def test_section_reader_fail_closed_incomplete_on_worker_failure(tmp_path: Path) -> None:
    pdir = tmp_path / "paper_fail"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(_sample_paper_tex(), encoding="utf-8")

    def _failing_runner(cmd, **kw):
        pin = kw.get("input", "")
        if "CURRENT SECTION TO AUDIT: Experiments" in pin:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="simulated worker crash")
        if "WHOLE-PAPER editorial audit" in pin:
            payload = {
                "global_verdict": {"narrative_spine": "ok", "patch_scar_level": "low", "proportion_note": "ok", "ready_for_human": True},
                "global_findings": [],
                "defect_families": [],
                "rewrite_plan": [],
                "unresolved_provenance": [],
            }
        else:
            payload = {
                "scope": "Section",
                "verdict": {"summary": "clean", "feels_like_lab_report": False, "can_follow_without_peeking": True},
                "findings": [],
            }
        out_f = next((Path(cmd[i + 1]) for i, tok in enumerate(cmd) if tok in ("-o", "--output-last-message") and i + 1 < len(cmd)), None)
        if out_f is not None:
            out_f.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    res = review_panel.run_reader(main_tex, out_dir=tmp_path / "out_fail", runner=_failing_runner)
    assert res["ok"] is False and res["complete"] is False
    digest = review_format_lib.format_review_compact(res)
    assert "READER_DIGEST [FAIL INCOMPLETE]" in digest


def test_v940_cli_routing_and_charter_caps(tmp_path: Path, capsys) -> None:
    pdir = tmp_path / "paper_cli"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(_sample_paper_tex(), encoding="utf-8")

    rc = review_panel.main([str(main_tex), "--mode", "reader", "--granularity", "section", "--dry-run", "--out-dir", str(tmp_path / "dry")])
    out = capsys.readouterr().out
    assert rc == 0
    data = json.loads(out)
    assert data["granularity"] == "section" and data["complete"] is True and len(data["sections"]) >= 3

    reader_lines = (ROOT / "rds" / "doc" / "review_readers.py").read_text(encoding="utf-8-sig").splitlines()
    advisor_lines = (ROOT / "rds" / "doc" / "review_advisor.py").read_text(encoding="utf-8-sig").splitlines()
    assert len(reader_lines) <= 1_000
    assert [i + 1 for i, ln in enumerate(reader_lines) if len(ln) > 180] == []
    assert len(advisor_lines) <= 950
    assert len((ROOT / "skills" / "paper-write" / "SKILL.md").read_bytes()) <= 2_816
    assert len((ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_bytes()) <= 4_608

    # Regression: large Stage 1 findings (120 items across 5 sections) NEVER mid-string slice JSON handed to Stage 2
    big_secs = [
        {
            "title": f"Section {s}",
            "ok": True,
            "verdict": {"summary": "s"},
            "findings": [
                {
                    "id": f"S{s}-{i:02d}",
                    "location": f"para {i}",
                    "kind": "setup",
                    "impact": "block" if i == 1 else "friction",
                    "anchor": "x" * 120,
                    "reader_question": "Why does this constant appear without provenance?" * 3,
                    "missing": "Cite prior work or state fixed setting." * 3,
                    "action": "verify_source",
                }
                for i in range(1, 25)
            ],
        }
        for s in range(1, 6)
    ]
    serialized = rds_paper_reader._serialize_local_findings_lossless(big_secs, max_chars=20_000)
    parsed_back = json.loads(serialized)
    assert len(parsed_back) == 5
    assert sum(len(s["findings"]) for s in parsed_back) == 120

