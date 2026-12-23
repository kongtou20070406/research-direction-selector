#!/usr/bin/env python3
"""Dual positive & negative regression suite for v8.28.28 bird's-eye advisor, /elevate, and reward re-alignment."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import rds_cli  # noqa: E402
import rds_commands  # noqa: E402
import rds_paper_advisor as rpa  # noqa: E402
import review_panel as rp  # noqa: E402
import review_rubric_lib as rrl  # noqa: E402
import review_triage_lib as rtl  # noqa: E402


def _valid_advisor_json(verdict: str = "STOP_PATCHING_REBUILD_SPINE", n_reframes: int = 2) -> dict:
    reframes = [
        {
            "label": f"Option {i}: {'0-GPU Structural Surgery' if i == 1 else 'Ambition Upgrade'}",
            "kind": "zero_gpu_surgery" if i == 1 else "ambition_upgrade",
            "proposed_title": f"Clean Field-Native Title {i}",
            "opening_hook_2sent": f"Existing looped models collapse past training depth {i}. We anchor residual updates to bound token drift without losing multi-hop state.",
            "one_line_spine": f"Named Prior fails on regime X{i} -> Core insight Y{i} -> Mechanism Z{i} -> Verified gain (Scope)",
            "claims_kept": ["Entry RMSNorm suppresses hidden token-level drift"],
            "claims_cut": ["Unproven 3-clock universal taxonomy"],
            "exhibit_reorg": ["Promote 2x2 factorial to Table 2"],
            "evidence_refs": ["Table 2", "Sec 4.2"],
            "soundness_risk": "Preserve S4 reversal and rolling-decoding gap in Limitations.",
            "realistic_ceiling_6": 5.0 if i == 1 else 5.5,
        }
        for i in range(1, n_reframes + 1)
    ]
    return {
        "patch_verdict": verdict,
        "verdict_reason": "Three rounds of local narrowing scarred the abstract without fixing the half-dead 3-clock framing.",
        "taxonomy_audit": [
            {
                "leg": "Clock 1 (explicit step indexing)",
                "status": "established_prior_excluded",
                "citation": "Csordas et al. (2021)",
                "operator_channel": "step-index injection into shared loop block",
                "evidence_ref": "Appendix Table 18 robustness probe",
                "headline_attribution_ok": True,
            },
            {
                "leg": "Clock 2 (unanchored residual drift)",
                "status": "verified_active",
                "citation": "",
                "operator_channel": "unanchored residual scale accumulation",
                "evidence_ref": "Table 2 (17x tail drift reduction)",
                "headline_attribution_ok": True,
            },
        ],
        "human_reader_verdict": {
            "prior_failure_bite": 4.0,
            "core_insight_clarity": 3.0,
            "scoped_verified_advantage": 4.0,
            "defensive_scarring": "high",
            "scarring_quotes": ["explicit step indexing already shown to hurt unanchored generalization"],
            "coffee_test_one_liner": "Entry RMSNorm stabilizes loop drift while a static-plus-local dual bank enables bounded-memory state tracking.",
        },
        "amputate_list": [
            {
                "what_to_cut": "Three-clock umbrella framing with untested Clock 1 leg",
                "where_it_lives": "Title, Abstract, Sec 2, Conclusion",
                "why_patching_hurts_spine": "Defensive disclaimers turn Page 1 into a lawyer ledger.",
                "claims_cut": ["Eliminates all three implicit clocks"],
                "exhibits_changed": ["Remove legacy Clock 1 slot from Sec 2 taxonomy"],
                "evidence_refs": ["Table 1", "Sec 4.2"],
                "soundness_risk": "Keep the anchored-loop robustness probe as a concise appendix note.",
            }
        ],
        "reframe_options": reframes,
        "high_leverage_bets": [
            {
                "action": "Add unanchored Step-Clocked 50M control",
                "compute_cost": "0.5 day on 1x GPU",
                "unlocks_claim": "Causal isolation of explicit step indexing",
                "ceiling_jump": "4.5 -> 5.5/6",
                "vs_amputate_tradeoff": "Run only if keeping the 3-clock taxonomy; otherwise amputate cleanly at 0 GPU.",
            }
        ],
        "amputation_manifest": {
            "safe_story_stage_cuts": ["Drop Clock 1 from Title/Abstract/Sec 2"],
            "preserved_failure_regimes": ["S4 length-16 reversal", "350M free-running rolling gap (2/8)"],
        },
        "sources_consulted": [],
    }


def test_elevate_command_contract_and_dispatch() -> None:
    assert rds_commands.validate_commands(ROOT) == []
    cmds = rds_commands.list_commands(ROOT / "commands")
    assert "elevate" in cmds
    el_path = ROOT / "commands" / "elevate.md"
    raw = el_path.read_text(encoding="utf-8")
    assert len(raw.splitlines()) <= rds_commands.COMMAND_MAX_LINES
    assert len(raw.encode("utf-8")) <= rds_commands.COMMAND_MAX_BYTES
    assert "--mode advisor" in raw and "STOP_PATCHING_REBUILD_SPINE" in raw and "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB" in raw
    readme_txt = (ROOT / "commands" / "README.md").read_text(encoding="utf-8")
    assert "| `/elevate` |" in readme_txt

    # Positive & negative leading-command matching
    hit_en = rds_commands.match_leading_command("/elevate paper/main.tex")
    assert hit_en is not None and hit_en[0]["name"] == "elevate" and hit_en[1] == "paper/main.tex"
    hit_zh = rds_commands.match_leading_command("  /ELEVATE：帮我看主线")
    assert hit_zh is not None and hit_zh[0]["name"] == "elevate" and "帮我看主线" in hit_zh[1]
    for non_cmd in ("Please run /elevate", "/elevate/main.tex", "/elevate_v2", "/elevate:/tmp/x"):
        assert rds_commands.match_leading_command(non_cmd) is None, non_cmd


def test_advisor_context_scoping_scrubbing_and_cli_routing(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    paper = proj / "paper"
    (paper / ".rds" / "review_v3").mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nTest project.\n", encoding="utf-8")
    (paper / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\title{Test}\\begin{abstract}Draft.\\end{abstract}\\section{Intro}Body.\\end{document}\n",
        encoding="utf-8",
    )
    (proj / "RESULTS.json").write_text(
        json.dumps({"acc": 0.91, "token": "sk-1234567890abcdefghijklmnop"}), encoding="utf-8"
    )
    (paper / "blueprint.md").write_text("# Blueprint\nCore idea: test spine.\n", encoding="utf-8")
    (paper / ".rds" / "review_v3" / "panel_summary.json").write_text(
        json.dumps({
            "mode": "freeze",
            "consensus_score_6": 3.5,
            "scoreboard": {"escalation_needed": "rollback_to_tier2", "escalation_reasons": ["3-clock framing unsupported"]},
            "triage": {
                "decision_state": "PENDING_HUMAN_ROLLBACK",
                "same_claim_stall": {"same_claim_stall": True, "matched_claims": ["3 implicit clocks"]},
                "evidence_blockers": [{"severity": "major", "cheapest_fix": "narrow", "threatens": "3 clocks", "issue": "Clock 1 untested unanchored"}],
                "buried_assets": ["w/o r0 isolates RMSNorm"],
            },
        }),
        encoding="utf-8",
    )

    ctx = rpa.collect_advisor_context(paper / "main.tex")
    assert ctx["evidence_files"] and len(ctx["evidence_files"][0]["sha256"]) == 16
    assert "<REDACTED_SECRET>" in ctx["evidence_text"] and "sk-1234567890" not in ctx["evidence_text"]
    assert ctx["blueprint_meta"] is not None and len(ctx["blueprint_meta"]["sha256"]) == 16
    assert ctx["history_meta"] is not None and "same_claim_stall=TRUE" in ctx["history_text"]

    prompt = rpa.build_advisor_prompt("Sample manuscript", venue="ACL", ctx=ctx)
    assert "AUTHOR INTENT ONLY — NOT VERIFIED EVIDENCE" in prompt
    assert "VERIFIED EVIDENCE LEDGER" in prompt
    assert "PRIOR REVIEW HISTORY" in prompt
    assert prompt.index("--- MANUSCRIPT ---") < prompt.index("--- VERIFIED EVIDENCE LEDGER") < prompt.index("--- PRIOR REVIEW HISTORY")
    assert "5-link causal chain" in prompt and "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB" in prompt and "KEEP_SPINE_CALIBRATE_CLAIMS" in prompt

    # CLI routing via both `--mode advisor`, `--mode=advisor`, and direct `review_panel.py --mode advisor`
    out1, out2, out3 = tmp_path / "out1", tmp_path / "out2", tmp_path / "out3"
    assert rds_cli.main(["review", str(paper / "main.tex"), "--mode", "advisor", "--out-dir", str(out1), "--dry-run", "--compact"]) == 0
    assert (out1 / "advisor_summary.json").is_file()
    assert rds_cli.main(["review", str(paper / "main.tex"), "--mode=advisor", "--out-dir", str(out2), "--dry-run"]) == 0
    assert (out2 / "advisor_summary.json").is_file()
    assert rp.main([str(paper / "main.tex"), "--mode", "advisor", "--out-dir", str(out3), "--dry-run"]) == 0
    assert (out3 / "advisor_summary.json").is_file()

    # Negative CLI guards: duplicate --mode & nonexistent target fail closed with exit 2
    assert rds_cli.main(["review", str(paper / "main.tex"), "--mode", "review", "--mode", "advisor", "--dry-run"]) == 2
    assert rds_cli.main(["review", str(tmp_path / "no_such_paper.tex"), "--mode", "advisor", "--dry-run"]) == 2


def test_advisor_schema_validation_fail_closed_and_cross_family(tmp_path: Path) -> None:
    # Positive: all 3 valid verdicts
    ok_rb, cleaned_rb, err_rb = rpa.validate_advisor_payload(_valid_advisor_json("STOP_PATCHING_REBUILD_SPINE", 2))
    assert ok_rb and not err_rb and cleaned_rb["patch_verdict"] == "STOP_PATCHING_REBUILD_SPINE"

    unsalv = _valid_advisor_json("CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB", 0)
    ok_un, cleaned_un, err_un = rpa.validate_advisor_payload(unsalv)
    assert ok_un and not err_un and cleaned_un["patch_verdict"] == "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB"

    local_ok = _valid_advisor_json("LOCAL_FIX_OK", 0)
    assert rpa.validate_advisor_payload(local_ok)[0] is True

    # Negative fail-closed cases
    assert rpa.validate_advisor_payload(_valid_advisor_json("STOP_PATCHING_REBUILD_SPINE", 1))[0] is False  # needs >=2 options
    bad_ev = _valid_advisor_json("STOP_PATCHING_REBUILD_SPINE", 2)
    bad_ev["reframe_options"][0]["evidence_refs"] = []
    assert rpa.validate_advisor_payload(bad_ev)[0] is False
    bad_bool = _valid_advisor_json("LOCAL_FIX_OK", 0)
    bad_bool["human_reader_verdict"]["prior_failure_bite"] = True
    assert rpa.validate_advisor_payload(bad_bool)[0] is False
    bad_verdict = _valid_advisor_json("NARROW_ONLY", 2)
    assert rpa.validate_advisor_payload(bad_verdict)[0] is False

    # Cross-family divergence & compact <=20 line bound under hostile multiline output
    paper = tmp_path / "p"
    paper.mkdir()
    (paper / "main.tex").write_text("\\documentclass{article}\\begin{document}Body.\\end{document}\n", encoding="utf-8")
    payloads = [_valid_advisor_json("LOCAL_FIX_OK", 0), _valid_advisor_json("STOP_PATCHING_REBUILD_SPINE", 2)]
    payloads[1]["verdict_reason"] = "Line1\nLine2\nLine3"
    idx = {"i": 0}

    def _fake_runner(cmd, **kw):
        out_f = None
        for j, tok in enumerate(cmd):
            if tok in ("-o", "--output-last-message") and j + 1 < len(cmd):
                out_f = Path(cmd[j + 1])
                break
        p = payloads[idx["i"]]
        idx["i"] += 1
        raw = json.dumps(p)
        if out_f is not None:
            out_f.write_text(raw, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=raw, stderr="")

    res = rpa.run_advisor(
        paper / "main.tex",
        out_dir=tmp_path / "adv_out",
        model="codex/gpt-6.3-astra",
        cross_family=True,
        cross_model="stepthesis/step-5",
        runner=_fake_runner,
    )
    assert res["ok"] is False
    assert res["consensus_verdict"] == "DIVERGED_NEEDS_HUMAN"
    assert res["verdict_divergence"] is True
    assert set(res["advisor_pair"].keys()) == {"primary", "cross_family"}
    digest = rpa.format_advisor_compact(res, out_dir=tmp_path / "adv_out")
    dlines = digest.splitlines()
    assert len(dlines) <= 20
    assert any("DIVERGENCE:" in ln for ln in dlines)
    assert any("DIVERGED_NEEDS_HUMAN" in ln for ln in dlines)
    assert dlines[-1].startswith("FULL_REPORT:")


def test_triage_stall_prior_bugfix_precap_accumulation_and_history_persistence(tmp_path: Path) -> None:
    # 1. SSOT CHEAPEST_FIX_ENUM shared with amputate-reframe, unknown values fail closed
    assert rtl.CHEAPEST_FIX_ENUM is rrl.CHEAPEST_FIX_ENUM
    assert "amputate-reframe" in rtl.CHEAPEST_FIX_ENUM
    assert rtl._norm_cheapest_fix("amputate-reframe") == "amputate-reframe"
    assert rtl._norm_cheapest_fix("invented-bogus-fix") == ""

    # 2. Disk prev_summary stall trips REGRESSION_OR_ROUND_CAP + patch_accumulation; advisory stall_prior triggers patch_accumulation WITHOUT spoofing disk state!
    rev = rtl.normalize_review({
        "score_6": 3.5,
        "summary": "Still overclaiming three clocks.",
        "blockers": [
            {"severity": "major", "kind": "evidence", "threatens": "Central claim eliminating three implicit clocks", "issue": "Clock 1 untested unanchored", "cheapest_fix": "narrow"},
        ],
    }, "strict")
    assert rev is not None
    rev["ok"] = True
    prior = {"triage": {"evidence_blockers": [{"severity": "major", "threatens": "Central claim eliminating three implicit clocks"}]}}
    tri_disk = rtl.build_triage([rev], prev_summary=prior, stall_prior=None)
    assert tri_disk["same_claim_stall"]["same_claim_stall"] is True
    assert tri_disk["decision_state"] == "REGRESSION_OR_ROUND_CAP"
    assert tri_disk["recommended_gate"] == "stop_rethink_claim"
    assert tri_disk["patch_accumulation"]["triggered"] is True
    tri_adv = rtl.build_triage([rev], prev_summary=None, stall_prior=prior)
    assert tri_adv["same_claim_stall"]["same_claim_stall"] is True
    assert tri_adv["decision_state"] != "REGRESSION_OR_ROUND_CAP"
    assert tri_adv["patch_accumulation"]["triggered"] is True
    assert "same_claim_stall" in tri_adv["patch_accumulation"]["reasons"]

    # 3. Bug #2 fix: over_5_cap demoted majors still count in raw_major_evidence, while empty_threatens fluff does NOT!
    rev_6 = rtl.normalize_review({
        "score_6": 3.5,
        "summary": "Six real blockers plus two empty-threatens fluff items.",
        "blockers": [
            {"severity": "major", "kind": "evidence", "threatens": "", "issue": "Fluff 1", "cheapest_fix": "narrow"},
            {"severity": "major", "kind": "evidence", "threatens": "", "issue": "Fluff 2", "cheapest_fix": "narrow"},
            *[
                {"severity": "major", "kind": "evidence", "threatens": f"Real claim {k}", "issue": f"Gap {k}", "cheapest_fix": "amputate-reframe" if k == 6 else "reaggregate"}
                for k in range(1, 7)
            ],
        ],
    }, "fair")
    assert rev_6 is not None
    rev_6["ok"] = True
    tri_6 = rtl.build_triage([rev_6])
    pacc = tri_6["patch_accumulation"]
    assert pacc["triggered"] is True
    assert pacc["raw_major_evidence"] == 6  # 5 kept + 1 over_5_cap; 2 empty_threatens excluded!
    assert pacc["amputate_majors"] == 1
    assert pacc["narrow_majors"] == 0

    # Negative: 3 empty_threatens fluff blockers alone must NOT trigger patch_accumulation
    rev_fluff = rtl.normalize_review({
        "score_6": 4.8,
        "summary": "Clean draft with 3 ungrounded fluff nitpicks.",
        "blockers": [
            {"severity": "major", "kind": "evidence", "threatens": "", "issue": f"Fluff {k}", "cheapest_fix": "narrow"}
            for k in range(1, 4)
        ],
    }, "fair")
    assert rev_fluff is not None
    rev_fluff["ok"] = True
    assert rtl.build_triage([rev_fluff])["patch_accumulation"]["triggered"] is False

    # 4. save_review_history persists strategic trajectory fields (escalation_reasons, amplify_moves, buried_assets, patch_accumulation)
    hdir = tmp_path / "hist"
    pfile = tmp_path / "paper" / "main.tex"
    pfile.parent.mkdir(parents=True)
    pfile.write_text("\\begin{document}x\\end{document}\n", encoding="utf-8")
    summary_obj = {
        "mode": "review",
        "tier": "all",
        "manuscript_sha": "abc123",
        "consensus_score_6": 3.5,
        "scoreboard": {"overall_score_6": 3.5, "escalation_needed": "rollback_to_tier2", "escalation_reasons": ["Zombie Clock 1 scaffold"]},
        "triage": {
            "evidence_blockers": [{"severity": "major", "threatens": "3 clocks"}],
            "amplify_moves": [{"lever": "framing", "action": "Cut Clock 1"}],
            "buried_assets": ["w/o r0 isolates RMSNorm"],
            "patch_accumulation": {"triggered": True, "raw_major_evidence": 4},
        },
    }
    rtl.save_review_history(pfile, summary_obj, history_dir=hdir)
    loaded = rtl.load_review_history(pfile, history_dir=hdir)
    assert isinstance(loaded, dict) and loaded["triage"]["escalation_reasons"] == ["Zombie Clock 1 scaffold"]
    assert loaded["triage"]["buried_assets"] == ["w/o r0 isolates RMSNorm"]
    assert loaded["triage"]["patch_accumulation"]["triggered"] is True


def test_compact_digest_strategic_signals_anti_goodhart_prompts_and_caps(tmp_path: Path) -> None:
    # 1. format_review_compact surfaces STRATEGIC STOP, ESCALATION, ELEVATE and stays <= 20 physical lines
    noisy_panel = {
        "mode": "freeze",
        "ok": True,
        "tier": "all",
        "consensus_score_6": 3.5,
        "scoreboard": {
            "overall_score_6": 3.5, "method": 3.5, "novelty": 4.0, "exposition": 4.0,
            "escalation_needed": "rollback_to_tier2",
            "escalation_reasons": ["Three-clock framing lacks unanchored Clock 1 control\nExtra line"],
        },
        "triage": {
            "recommended_track": "rollback_novelty",
            "ai_slop_risk": "low",
            "patch_accumulation": {"triggered": True, "advice": "STOP incremental caveat-patching; run `rds review --mode advisor`."},
            "amplify_moves": [
                {"lever": "framing", "action": "Replace 3-clock umbrella with 2 orthogonal mechanisms"},
                {"lever": "exhibit", "action": "Promote 2x2 factorial to Table 2"},
                {"lever": "scope", "action": "Third move omitted from compact"},
            ],
            "evidence_blockers": [
                {"severity": "major", "kind": "evidence", "destination": "abstract", "location": f"Sec {k}", "issue": f"Issue {k}\nmultiline", "search_quote": f"quote {k}"}
                for k in range(1, 9)
            ],
        },
    }
    digest = rrl.format_review_compact(noisy_panel, out_dir=tmp_path / "freeze_out")
    dlines = digest.splitlines()
    assert len(dlines) <= 20
    assert any("patch_alert=STOP_PATCHING" in ln for ln in dlines)
    assert any("STRATEGIC STOP:" in ln and "--mode advisor" in ln for ln in dlines)
    assert any("ESCALATION:" in ln and "Three-clock" in ln for ln in dlines)
    assert sum(1 for ln in dlines if ln.startswith("  ELEVATE [")) == 2
    assert dlines[-1].startswith("FULL_REPORT:")

    # 2. Anti-Goodhart & anti-narrowing prompts
    tail = rrl.build_tier_prompt_tail("all")
    assert "amputate-reframe" in tail and "5-link chain" in tail
    assert "propose `experiment` ONLY when no publishable narrowed claim survives" not in tail
    assert "naive/weak/compelling/transformative" in tail
    cmp_p = rp.build_compare_prompt("Draft A", "Draft B")
    assert "amputating dead scaffolding" in cmp_p and "incremental caveat-patching" in cmp_p

    # 3. Strict LOC & byte caps preserved
    ex = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".pyc", ".zip", ".gz"}
    pw_loc = sum(
        len(p.read_text(encoding="utf-8", errors="replace").splitlines())
        for p in (ROOT / "skills" / "paper-write").rglob("*")
        if p.is_file() and p.name != "LICENSE" and p.suffix.lower() not in ex
    )
    assert pw_loc <= 10_000, f"paper-write LOC exceeded 10000: {pw_loc}"
    assert len((ROOT / "skills" / "paper-write" / "scripts" / "review_panel.py").read_text(encoding="utf-8").splitlines()) <= 935
    assert len((ROOT / "skills" / "paper-write" / "scripts" / "review_rubric_lib.py").read_text(encoding="utf-8").splitlines()) <= 1_000
    assert (
        len((ROOT / "skills" / "paper-write" / "scripts" / "review_panel.py").read_text(encoding="utf-8").splitlines())
        + len((ROOT / "skills" / "paper-write" / "scripts" / "review_rubric_lib.py").read_text(encoding="utf-8").splitlines())
    ) <= 1_900
    assert len((ROOT / "scripts" / "rds_cli.py").read_text(encoding="utf-8").splitlines()) <= 650
    assert len((ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_bytes()) <= 4_608
    assert len((ROOT / "scripts" / "rds_paper_advisor.py").read_text(encoding="utf-8").splitlines()) <= 1_000


def test_commit1_security_fail_closed_guards(tmp_path: Path) -> None:
    import pytest
    # 1. Explicit --prior-summary outside roots or missing fails closed (no silent fallback)
    proj = tmp_path / "proj"
    paper = proj / "paper"
    paper.mkdir(parents=True)
    (proj / "GOAL.md").write_text("Goal\n", encoding="utf-8")
    (paper / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8")
    outside = tmp_path / "secret_outside.json"
    outside.write_text(json.dumps({"consensus_score_6": 4.0}), encoding="utf-8")
    with pytest.raises(ValueError, match="outside allowed"):
        rpa.collect_advisor_context(paper / "main.tex", prior_summary=outside)
    with pytest.raises(ValueError, match="invalid --prior-summary"):
        rpa.collect_advisor_context(paper / "main.tex", prior_summary=paper / "does_not_exist.json")
    assert rpa.main([str(paper / "main.tex"), "--prior-summary", str(outside), "--dry-run"]) == 2
    assert rpa.main([str(paper / "main.tex"), "--audit-summary", str(paper / "missing_audit.json"), "--dry-run"]) == 2
    assert rp.main([str(paper / "main.tex"), "--audit-summary", str(paper / "missing_audit.json"), "--dry-run"]) == 2

    # 2. No bare folder-name climb without project markers
    bare_parent = tmp_path / "bare_parent"
    bare_paper = bare_parent / "paper"
    bare_paper.mkdir(parents=True)
    (bare_parent / "RESULTS.json").write_text(json.dumps({"secret": 42}), encoding="utf-8")
    (bare_paper / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8")
    ctx_bare = rpa.collect_advisor_context(bare_paper / "main.tex")
    assert ctx_bare["evidence_files"] == []

    # 3. Secret scrubbing covers glpat-, AKIA, AWS_SECRET_ACCESS_KEY, and JSON password/api_key fields
    raw_sec = json.dumps({
        "password": "my-secret-password",
        "api_key": "shortval",
        "note": "glpat-abcdef1234567890xy AKIAIOSFODNN7EXAMPLE AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG",
    }).encode("utf-8")
    scrubbed, n_red = rpa.scrub_sensitive_bytes(raw_sec, is_json=True)
    s_txt = scrubbed.decode("utf-8")
    assert n_red >= 3
    for leak in ("my-secret-password", "shortval", "glpat-", "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI"):
        assert leak not in s_txt

    # 4. Bounded stat check rejects oversize aux file before reading
    big_f = paper / "big.json"
    big_f.write_bytes(b"{" + b" " * 1024 + b"}")
    txt_b, _, err_b = rpa._safe_read_bounded(big_f, max_chars=200, max_bytes=128, allowed_roots=(paper,))
    assert not txt_b and "exceeds" in err_b

    # 5. Malformed prior panel JSON & huge integer OverflowError do not crash
    malformed = {
        "mode": "freeze",
        "scoreboard": {"escalation_reasons": 7},
        "triage": {"same_claim_stall": {"same_claim_stall": True, "matched_claims": 123}, "evidence_blockers": ["bad"], "buried_assets": 99, "amplify_moves": [None]},
    }
    assert "mode=freeze" in rpa._summarize_prior_panel(malformed)
    assert rpa._is_score_6(10**10000) is False
    ok_ca, *_ = rrl.validate_code_audit_payload({"soundness_5": 10**10000, "issues": []})
    assert ok_ca is False

    # 6. Strict advisor payload & code_audit payload & duplicate singleton flags
    dup_ref = _valid_advisor_json("STOP_PATCHING_REBUILD_SPINE", 2)
    dup_ref["reframe_options"][1]["proposed_title"] = dup_ref["reframe_options"][0]["proposed_title"]
    assert rpa.validate_advisor_payload(dup_ref)[0] is False
    bad_kind = _valid_advisor_json("LOCAL_FIX_OK", 1)
    bad_kind["reframe_options"][0]["kind"] = "invented_kind"
    assert rpa.validate_advisor_payload(bad_kind)[0] is False
    bad_amp = _valid_advisor_json("LOCAL_FIX_OK", 0)
    bad_amp["amputate_list"][0]["evidence_refs"] = []
    assert rpa.validate_advisor_payload(bad_amp)[0] is False
    bad_man = _valid_advisor_json("LOCAL_FIX_OK", 0)
    bad_man["amputation_manifest"] = "not-a-dict"
    assert rpa.validate_advisor_payload(bad_man)[0] is False
    assert rrl.validate_code_audit_payload({"soundness_5": 4, "issues": [{"summary": "x", "where": 123}]})[0] is False
    assert rrl.validate_code_audit_payload({"soundness_5": 4, "issues": [{"summary": "x", "fix_type": "bogus"}]})[0] is False
    assert rpa.main([str(paper / "main.tex"), "--venue", "ACL", "--venue=ICML", "--dry-run"]) == 2
    assert rp.main([str(paper / "main.tex"), "--venue", "ACL", "--venue=ICML", "--dry-run"]) == 2

    # 7. patch_accumulation deduplicates 3 identical minimal blockers & save_review_history persists stall/advisor flags
    dup_rev = rtl.normalize_review({
        "score_6": 4.0,
        "summary": "Repeated identical blocker.",
        "blockers": [
            {"severity": "major", "kind": "evidence", "destination": "results", "threatens": "Claim A", "issue": "Same gap", "cheapest_fix": "reaggregate"}
            for _ in range(3)
        ],
    }, "fair")
    assert dup_rev is not None
    dup_rev["ok"] = True
    tri_dup = rtl.build_triage([dup_rev])
    assert tri_dup["patch_accumulation"]["raw_major_evidence"] == 1
    assert tri_dup["patch_accumulation"]["triggered"] is False
    hdir = tmp_path / "h_stall"
    rtl.save_review_history(paper / "main.tex", {
        "mode": "review", "tier": "all", "manuscript_sha": "sha1", "consensus_score_6": 3.5,
        "triage": {"same_claim_stall": {"same_claim_stall": True, "matched_claims": ["Claim A"]}, "advisor_recommended": True},
    }, history_dir=hdir)
    loaded = rtl.load_review_history(paper / "main.tex", history_dir=hdir)
    assert isinstance(loaded, dict) and loaded["triage"]["same_claim_stall"]["same_claim_stall"] is True and loaded["triage"]["advisor_recommended"] is True


def test_commit1_deterministic_unblocking(tmp_path: Path) -> None:
    import paper_narrative_checks as pnc
    import paper_suite as ps
    import polish_diff as pd

    # 1. Concession connectives (`although`/`albeit`) and causal openers (`Consequently,`/`Crucially,`) are no longer penalized
    assert not pd._HEDGE_EN_RE.search("Although the dense baseline trains faster, albeit at higher memory, our method holds.")
    assert not pnc._AI_SLOP_OPENER_RE.search("Consequently, drift collapses. Crucially, the dual bank remains bounded.")

    # 2. paper_suite rounding (`0.6214 -> 62%`) allowed in both stages; story stage permits cite dedup & Abstract-to-table trim
    def _mk_suite_rep(*, errs: int, warns: int, w_code: str, cites: list[str], cite_counts: dict[str, int], abs_vals: dict[str, int], body_vals: dict[str, int], tab_vals: dict[str, int]) -> dict:
        empty = {"status": "PASS", "errors": 0, "warnings": 0, "codes": [], "code_counts": {}, "error_counts": {}, "warning_counts": {}, "error_signatures": {}, "warning_signatures": {}, "code_fingerprints": []}
        dims = {d: dict(empty) for d in ps.DIMENSIONS}
        dims["prose_ai_flavor"] = {
            "status": "FAIL" if errs else ("WARN" if warns else "PASS"), "errors": errs, "warnings": warns,
            "codes": ([f"E{i}" for i in range(errs)] + ([w_code] if warns else [])),
            "code_counts": ({**{f"E{i}": 1 for i in range(errs)}, **({w_code: warns} if warns else {})}),
            "error_counts": {f"E{i}": 1 for i in range(errs)},
            "warning_counts": {w_code: warns} if warns else {},
            "error_signatures": {f"E:E{i}|loc": 1 for i in range(errs)},
            "warning_signatures": {f"W:{w_code}|loc": warns} if warns else {},
            "code_fingerprints": [],
        }
        dims["simulated_review"] = {**empty, "status": "SKIPPED"}
        return {
            "dimensions": dims,
            "factual_anchors": {
                "labels": ["tab:1"], "cites": cites, "refs": ["tab:1"], "cite_counts": cite_counts,
                "section_numeric_anchors": {"abstract": sum(abs_vals.values()), "experiments": sum(body_vals.values())},
                "total_numeric_anchors": sum(abs_vals.values()) + sum(body_vals.values()) + sum(tab_vals.values()),
                "table_and_appendix_numeric_anchors": sum(tab_vals.values()),
                "numeric_values": {**abs_vals, **body_vals, **tab_vals},
                "table_numeric_values": tab_vals, "abstract_numeric_values": abs_vals, "table_and_appendix_numeric_values": tab_vals,
                "section_numeric_values": {"abstract": abs_vals, "experiments": body_vals},
            },
        }

    old_snap = _mk_suite_rep(
        errs=2, warns=1, w_code="W1",
        cites=["smith2024", "jones2023"], cite_counts={"smith2024": 2, "jones2023": 1},
        abs_vals={"0.6214": 1, "17": 1}, body_vals={"0.6214": 1, "17": 1}, tab_vals={"0.6214": 1, "17": 1, "42": 1},
    )
    new_snap = _mk_suite_rep(
        errs=1, warns=1, w_code="W2",
        cites=["smith2024", "jones2023"], cite_counts={"smith2024": 1, "jones2023": 1},
        abs_vals={"62%": 1}, body_vals={"62%": 1, "17": 1}, tab_vals={"0.6214": 1, "17": 1, "42": 1},
    )
    diff_story = ps.diff_against_baseline(new_snap, old_snap, stage="story")
    assert diff_story["regression_free"] is True, diff_story
    diff_lang = ps.diff_against_baseline(new_snap, old_snap, stage="language")
    assert diff_lang["regression_free"] is False  # language stage still flags dropped abstract number & cite count drop & warning swap

    # 3. `--compare` maps `"BOTH"` to `"none"` instead of falsely charging candidate regression
    p_a, p_b = tmp_path / "a.tex", tmp_path / "b.tex"
    p_a.write_text("\\documentclass{article}\\begin{document}Candidate text.\\end{document}\n", encoding="utf-8")
    p_b.write_text("\\documentclass{article}\\begin{document}Baseline text.\\end{document}\n", encoding="utf-8")

    def _cmp_runner(cmd, **kw):
        out_f = next((Path(cmd[j + 1]) for j, t in enumerate(cmd) if t in ("-o", "--output-last-message") and j + 1 < len(cmd)), None)
        prompt_txt = str(kw.get("input") or "")
        a_pos, b_pos = prompt_txt.find("Candidate text."), prompt_txt.find("Baseline text.")
        cand_lbl = "A" if (a_pos != -1 and (b_pos == -1 or a_pos < b_pos)) else "B"
        payload = json.dumps({
            "winner": cand_lbl, "simpler": cand_lbl, "contribution_salience_winner": cand_lbl,
            "soundness_regression_in": "BOTH", "contribution_dilution_in": "BOTH", "reasons": ["Candidate is cleaner."],
        })
        if out_f is not None:
            out_f.write_text(payload, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    cmp_res = rp.run_compare(p_a, p_b, out_dir=tmp_path / "cmp_out", rounds=3, max_rounds=3, adaptive=False, runner=_cmp_runner, single_file=True)
    assert cmp_res["counts"]["candidate_soundness_regressions"] == 0
    assert cmp_res["counts"]["candidate_contribution_dilutions"] == 0
    assert cmp_res["verdict"] == "keep_candidate"


def test_commit2_taxonomy_honesty_parallel_advisor_freeze_unblock_and_brief(tmp_path: Path) -> None:
    import rds_status
    import rds_taste
    import rds_workspace
    import section_brief as sb

    # 1. Taxonomy Honesty validation: KEEP_SPINE_CALIBRATE_CLAIMS valid with 0 reframes; established_prior_excluded needs citation; unknown routes to DIVERGED_NEEDS_HUMAN
    keep_cal = _valid_advisor_json("KEEP_SPINE_CALIBRATE_CLAIMS", 0)
    ok_kc, cleaned_kc, err_kc = rpa.validate_advisor_payload(keep_cal)
    assert ok_kc and not err_kc and len(cleaned_kc["taxonomy_audit"]) == 2

    bad_cit = _valid_advisor_json("KEEP_SPINE_CALIBRATE_CLAIMS", 0)
    bad_cit["taxonomy_audit"][0]["citation"] = ""
    assert rpa.validate_advisor_payload(bad_cit)[0] is False

    bad_hook = _valid_advisor_json("STOP_PATCHING_REBUILD_SPINE", 2)
    bad_hook["reframe_options"][0]["opening_hook_2sent"] = " ".join(["word"] * 70)
    assert rpa.validate_advisor_payload(bad_hook)[0] is False

    # 2. Parallel dual-family default with distinct per-slot isolated cwds, deterministic slot order, partial-failure DIVERGED_NEEDS_HUMAN, and unknown taxonomy fail-closed
    proj = tmp_path / "proj_c2"
    paper = proj / "paper"
    (paper / "results").mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nTest Commit 2.\n", encoding="utf-8")
    (paper / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}Body.\\end{document}\n", encoding="utf-8")
    (paper / "results" / "ev_gate.json").write_text(json.dumps({"delta_pp": 34.1}), encoding="utf-8")
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex", "semantic": {"evidence": {"files": ["results/ev_gate.json"]}}}), encoding="utf-8")

    ctx_pg = rpa.collect_advisor_context(paper / "main.tex")
    assert any("ev_gate.json" in ef["file"] for ef in ctx_pg["evidence_files"])

    seen_cwds: list[Path] = []

    def _dual_ok_runner(cmd, **kw):
        seen_cwds.append(Path(kw["cwd"]).resolve())
        out_f = next((Path(cmd[j + 1]) for j, t in enumerate(cmd) if t in ("-o", "--output-last-message") and j + 1 < len(cmd)), None)
        p = _valid_advisor_json("KEEP_SPINE_CALIBRATE_CLAIMS", 0)
        raw = json.dumps(p)
        if out_f is not None:
            out_f.write_text(raw, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=raw, stderr="")

    res_agree = rpa.run_advisor(paper / "main.tex", out_dir=paper / ".rds" / "adv_agree", model="codex/gpt-6.3-astra", cross_model="stepthesis/step-5", runner=_dual_ok_runner)
    assert res_agree["ok"] is True and res_agree["dual_family"] is True
    assert res_agree["consensus_verdict"] == "KEEP_SPINE_CALIBRATE_CLAIMS"
    assert [s["slot"] for s in res_agree["strategists"]] == ["primary", "cross_family"]
    assert len(seen_cwds) == 2 and seen_cwds[0] != seen_cwds[1]

    # Partial failure (1 of 2 fails) must NOT silently downgrade to single-family consensus
    call_n = {"n": 0}

    def _partial_fail_runner(cmd, **kw):
        out_f = next((Path(cmd[j + 1]) for j, t in enumerate(cmd) if t in ("-o", "--output-last-message") and j + 1 < len(cmd)), None)
        if out_f is not None and "cross_family" in out_f.name:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="timeout")
        call_n["n"] += 1
        raw = json.dumps(_valid_advisor_json("LOCAL_FIX_OK", 0))
        if out_f is not None:
            out_f.write_text(raw, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=raw, stderr="")

    res_partial = rpa.run_advisor(paper / "main.tex", out_dir=tmp_path / "adv_partial", model="codex/gpt-6.3-astra", cross_model="stepthesis/step-5", runner=_partial_fail_runner)
    assert res_partial["ok"] is False and res_partial["consensus_verdict"] == "DIVERGED_NEEDS_HUMAN" and res_partial["verdict_divergence"] is True

    # Unknown taxonomy leg forces DIVERGED_NEEDS_HUMAN even if both slots say LOCAL_FIX_OK
    def _unk_tax_runner(cmd, **kw):
        out_f = next((Path(cmd[j + 1]) for j, t in enumerate(cmd) if t in ("-o", "--output-last-message") and j + 1 < len(cmd)), None)
        p = _valid_advisor_json("LOCAL_FIX_OK", 0)
        p["taxonomy_audit"][0]["status"] = "unknown"
        raw = json.dumps(p)
        if out_f is not None:
            out_f.write_text(raw, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=raw, stderr="")

    res_unk = rpa.run_advisor(paper / "main.tex", out_dir=tmp_path / "adv_unk", single_model=True, model="codex/gpt-6.3-astra", runner=_unk_tax_runner)
    assert res_unk["ok"] is False and res_unk["consensus_verdict"] == "DIVERGED_NEEDS_HUMAN" and res_unk["taxonomy_unknown"] is True

    # Astra R2 regression checks:
    # (a) --audit-summary outside allowed roots fails closed (no arbitrary host file exfiltration)
    outside_aud = tmp_path / "host_secret.txt"
    outside_aud.write_text("-----BEGIN RSA PRIVATE KEY-----\nSECRET\n-----END RSA PRIVATE KEY-----\n", encoding="utf-8")
    assert rpa.main([str(paper / "main.tex"), "--audit-summary", str(outside_aud), "--dry-run"]) == 2
    # (b) missing/empty/>12 taxonomy_audit fails closed
    no_tax = _valid_advisor_json("LOCAL_FIX_OK", 0)
    del no_tax["taxonomy_audit"]
    assert rpa.validate_advisor_payload(no_tax)[0] is False
    empty_tax = _valid_advisor_json("LOCAL_FIX_OK", 0)
    empty_tax["taxonomy_audit"] = []
    assert rpa.validate_advisor_payload(empty_tax)[0] is False
    over_tax = _valid_advisor_json("LOCAL_FIX_OK", 0)
    over_tax["taxonomy_audit"] = [over_tax["taxonomy_audit"][0]] * 13
    assert rpa.validate_advisor_payload(over_tax)[0] is False
    # (c) manuscript secret scrubbed & bundle_manifest stripped of host paths before staging
    (paper / "main.tex").write_text("\\documentclass{article}\\begin{document}Key sk-1234567890abcdefghijklmnop.\\end{document}\n", encoding="utf-8")
    seen_prompt = {}
    def _scrub_check_runner(cmd, **kw):
        seen_prompt["txt"] = str(kw.get("input") or "")
        seen_prompt["manifest"] = (Path(kw["cwd"]) / "bundle_manifest.json").read_text(encoding="utf-8")
        out_f = next((Path(cmd[j + 1]) for j, t in enumerate(cmd) if t in ("-o", "--output-last-message") and j + 1 < len(cmd)), None)
        raw = json.dumps(_valid_advisor_json("LOCAL_FIX_OK", 0))
        if out_f is not None:
            out_f.write_text(raw, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=raw, stderr="")
    res_sc = rpa.run_advisor(paper / "main.tex", out_dir=tmp_path / "adv_scrub", single_model=True, model="codex/gpt-6.3-astra", runner=_scrub_check_runner)
    assert res_sc["ok"] is True and "sk-1234567890" not in seen_prompt["txt"] and "bundle_dir" not in seen_prompt["manifest"]
    # (d) strict 0.5 half-unit rounding rejects 1.255 -> 1.2 & 62.54% -> 62, and story stage rejects unrelated-table Abstract drop
    import paper_suite as ps
    assert ps._explained_by_rounding("1.255", {"1.2"}) is False
    assert ps._explained_by_rounding("62.54%", {"62"}) is False
    assert ps._explained_by_rounding("0.6214", {"62%"}) is True
    def _mk_s(abs_v, body_v, tab_v):
        empty = {"status": "PASS", "errors": 0, "warnings": 0, "codes": [], "code_counts": {}, "error_counts": {}, "warning_counts": {}, "error_signatures": {}, "warning_signatures": {}, "code_fingerprints": []}
        dims = {d: dict(empty) for d in ps.DIMENSIONS}
        dims["simulated_review"] = {**empty, "status": "SKIPPED"}
        return {"dimensions": dims, "factual_anchors": {"labels": ["tab:1"], "cites": ["a"], "refs": ["tab:1"], "cite_counts": {"a": 1}, "section_numeric_anchors": {"abstract": sum(abs_v.values()), "experiments": sum(body_v.values())}, "total_numeric_anchors": sum(abs_v.values()) + sum(body_v.values()) + sum(tab_v.values()), "table_and_appendix_numeric_anchors": sum(tab_v.values()), "numeric_values": {**abs_v, **body_v, **tab_v}, "table_numeric_values": tab_v, "abstract_numeric_values": abs_v, "table_and_appendix_numeric_values": tab_v, "section_numeric_values": {"abstract": abs_v, "experiments": body_v}}}
    unrel_base = _mk_s({"84.2": 1, "17": 1}, {"17": 1}, {"84.2": 1, "17": 1})
    unrel_cur = _mk_s({"17": 1}, {"17": 1}, {"84.2": 1, "17": 1})
    assert ps.diff_against_baseline(unrel_cur, unrel_base, stage="story")["regression_free"] is False

    # 3. Hilbert/Hamming/Orwell prior lives ONLY in paper-write prompts, NOT in rds_taste.build_taste_block(compact=True)
    assert "George Orwell" not in rds_taste.build_taste_block(compact=True)
    assert "Hilbert" in rrl.REVIEW_RUBRIC and "Taxonomy honesty" in rrl.REVIEW_RUBRIC
    assert "figure*[t]" in rrl.venue_tradition_clause("ACL")

    # 4. Freeze deadlock unblocked: >=4.5 all dims + ai_slop=low + minor prose + amplify_moves -> READY_TO_FREEZE, while <4.5 still routes to PROSE_REVISION
    good_rev = rtl.normalize_review({
        "score_6": 4.8,
        "subscores": {"method": 4.8, "novelty": 4.7, "exposition": 4.6, "question_tension": 4.7, "evidence_validity": 4.8},
        "ai_slop_risk": "low",
        "summary": "Strong clean paper with one minor wording tweak.",
        "amplify_moves": [{"lever": "framing", "action": "Tighten Figure 1 caption"}],
        "blockers": [{"severity": "minor", "kind": "presentation", "destination": "in_place", "threatens": "", "issue": "Minor phrasing polish"}],
    }, "fair")
    assert good_rev is not None
    good_rev["ok"] = True
    tri_ready = rtl.build_triage([good_rev], tier="all", freeze=True, panel_complete=True)
    assert tri_ready["decision_state"] == "READY_TO_FREEZE"
    assert tri_ready["recommended_gate"] == "ready_to_freeze"

    sub_rev = rtl.normalize_review({
        "score_6": 4.2,
        "subscores": {"method": 4.5, "novelty": 4.5, "exposition": 4.5, "question_tension": 4.5, "evidence_validity": 4.5},
        "ai_slop_risk": "low",
        "summary": "Undersold results.",
        "claim_alignment": "undersold",
        "amplify_moves": [{"lever": "framing", "action": "Elevate Table 2 win"}],
        "blockers": [],
    }, "fair")
    assert sub_rev is not None
    sub_rev["ok"] = True
    tri_sub = rtl.build_triage([sub_rev], tier="all", freeze=False, panel_complete=True)
    assert tri_sub["decision_state"] == "PROSE_REVISION" and tri_sub["recommended_gate"] == "prose_polish"

    # 5. section_brief --advisor, load_active_advisor, rds_workspace .rds scan, and rds_status advisory
    adv_json = paper / ".rds" / "adv_agree" / "advisor_summary.json"
    loaded_adv = rpa.load_active_advisor(paper)
    assert loaded_adv is not None and loaded_adv["consensus_verdict"] == "KEEP_SPINE_CALIBRATE_CLAIMS"
    brief_out = sb.build_brief("abstract", venue="acl", advisor_path=adv_json, option_idx=1)
    assert brief_out["active_spine_contract"]["verdict"] == "KEEP_SPINE_CALIBRATE_CLAIMS"
    assert "## Active Spine Contract (Advisory)" in sb.format_brief_markdown(brief_out)

    # Fresh panel_summary with patch_accumulation newer than advisor triggers non-blocking ADVISOR_RECOMMENDED in rds_status
    p_sum = paper / ".rds" / "review_v4" / "panel_summary.json"
    p_sum.parent.mkdir(parents=True, exist_ok=True)
    p_sum.write_text(json.dumps({"consensus_score_6": 3.5, "triage": {"recommended_gate": "prose_polish", "patch_accumulation": {"triggered": True}, "advisor_recommended": True}}), encoding="utf-8")
    os.utime(p_sum, (p_sum.stat().st_atime + 20, p_sum.stat().st_mtime + 20))
    ws_c2 = rds_workspace.discover_workspace(paper)
    assert ws_c2["latest_advisor"] is not None and ws_c2["latest_panel"] is not None
    st_c2 = rds_status.collect_status(paper)
    assert st_c2["gates"]["advisor_verdict"] == "KEEP_SPINE_CALIBRATE_CLAIMS"
    assert any("ADVISOR_RECOMMENDED" in a for a in st_c2["advisories"])
