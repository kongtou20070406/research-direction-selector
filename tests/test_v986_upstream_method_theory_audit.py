"""Tests for v9.8.6 upstream method-unity & Lakatos theory-elevation audits + 0-token drift hooks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.memory import taste as experience_brief  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import commands as rds_commands  # noqa: E402
from rds.solve import audit as rra  # noqa: E402
import skill_router  # noqa: E402
import test_doc_hygiene  # noqa: E402


def test_scan_upstream_drift_positive_and_negative(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    # 1. Clean repo -> zero drift signals
    clean = tmp_path / "clean_proj"
    (clean / "models").mkdir(parents=True)
    (clean / "GOAL.md").write_text("# Goal\nSolve X.\n", encoding="utf-8")
    (clean / "models" / "core.py").write_text(
        "class Core:\n    def forward(self, x, use_gate=True):\n        return x\n",
        encoding="utf-8",
    )
    d_clean = rra.scan_upstream_drift(clean, now=now)
    assert d_clean["signals"] == [] and d_clean["drift_sig"] == ""

    # 2. Patchwork bloat + baroque theory drift + zero falsification smell
    dirty = tmp_path / "dirty_proj"
    (dirty / "models").mkdir(parents=True)
    (dirty / "theory").mkdir(parents=True)
    (dirty / "ledger").mkdir(parents=True)
    (dirty / "GOAL.md").write_text("# Goal\nUnify recurrence.\n", encoding="utf-8")
    (dirty / "models" / "bloated.py").write_text(
        "class BloatedModel:\n"
        "    def __init__(self, use_aux_head=True, use_extra_gate=True, enable_clip=True):\n"
        "        self.use_aux_head = use_aux_head\n"
        "    def forward(self, x, with_fallback=False, aux_loss=False, add_skip=True, enable_decay=True):\n"
        "        return x\n",
        encoding="utf-8",
    )
    emp = dirty / "ledger" / "eval_report.json"
    emp.write_text('{"acc": 0.8}\n', encoding="utf-8")
    os.utime(emp, (now - 10_000, now - 10_000))
    for i in range(4):
        tf = dirty / "theory" / f"formula_{i}.lean"
        tf.write_text(f"theorem thm_{i} : True := trivial\n", encoding="utf-8")
        os.utime(tf, (now - 100 + i, now - 100 + i))
    (dirty / "program.json").write_text(
        json.dumps({"propositions": [{"id": f"P{i}", "status": "unproven"} for i in range(5)]}),
        encoding="utf-8",
    )
    d_dirty = rra.scan_upstream_drift(dirty, now=now)
    joined = "\n".join(d_dirty["signals"])
    assert "[PATCHWORK_BLOAT]" in joined
    assert "[BAROQUE_THEORY_DRIFT]" in joined
    assert "[ZERO_FALSIFICATION_SMELL]" in joined
    assert d_dirty["drift_sig"]

    # Negative: fresh empirical receipt clears BAROQUE_THEORY_DRIFT; 1 falsified clears ZERO_FALSIFICATION_SMELL
    os.utime(emp, (now - 10, now - 10))
    (dirty / "program.json").write_text(
        json.dumps({"propositions": [{"id": "P0", "status": "falsified"}] + [{"id": f"P{i}", "status": "unproven"} for i in range(1, 5)]}),
        encoding="utf-8",
    )
    d_fixed = rra.scan_upstream_drift(dirty, now=now)
    assert d_fixed["baroque_theory_drift"]["triggered"] is False
    assert d_fixed["zero_falsification_smell"]["triggered"] is False


def test_experience_brief_drift_dedup_and_periodic_reflection(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "live_proj"
    (proj / "models").mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nTest.\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("# Notes\n- Core mechanism.\n", encoding="utf-8")
    (proj / "models" / "net.py").write_text(
        "class Net:\n    def forward(self, x, use_gate=1, use_aux=1, enable_clip=1, with_cache=1, aux_loss=1, add_skip=1):\n        return x\n",
        encoding="utf-8",
    )
    t_now = [1_700_000_000.0]
    monkeypatch.setattr(experience_brief, "_now_ts", lambda: t_now[0])
    sid = f"v986_reflect_{int(time.time() * 1000)}"

    # Turn 1 surfaces PATCHWORK_BLOAT once
    b1 = experience_brief.build_brief(proj, prompt="分析模型架构缩放律", session_id=sid, delta_only=False)
    assert "[PATCHWORK_BLOAT]" in b1
    assert "[防局部凹部反思" not in b1

    # Turn 2 unchanged delta emits nothing (zero spam!)
    b2 = experience_brief.build_brief(proj, prompt="继续分析残差漂移", session_id=sid, delta_only=True)
    assert b2 == ""

    # Advance 10 more turns + 35 minutes -> turn 12 emits anti-local-minimum reflection cue once, then resets
    for k in range(9):
        experience_brief.build_brief(proj, prompt=f"检查第 {k} 组缩放律消融", session_id=sid, delta_only=True)
    t_now[0] += 35 * 60.0
    b12 = experience_brief.build_brief(proj, prompt="查看梯度范数与基线", session_id=sid, delta_only=True)
    assert "[防局部凹部反思" in b12
    # Next turn immediately after reset emits nothing
    b13 = experience_brief.build_brief(proj, prompt="查看另一组梯度范数", session_id=sid, delta_only=True)
    assert "[防局部凹部反思" not in b13


def test_method_and_theory_audits_mocked_dual_family_and_cli(tmp_path: Path) -> None:
    proj = tmp_path / "proj_audit"
    (proj / "models").mkdir(parents=True)
    (proj / "theory").mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nMinimal recurrent core.\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("# Notebook\n- Core block.\n- Dead end: auxiliary gate failed.\n", encoding="utf-8")
    (proj / "models" / "block.py").write_text("class Block:\n    def forward(self, x):\n        return x\n", encoding="utf-8")
    big_lean = proj / "theory" / "Main.lean"
    big_lean.write_text(
        "\n".join(f"theorem helper_{i} (x : Nat) : x = x := rfl\n-- " + ("pad " * 40) for i in range(50)),
        encoding="utf-8",
    )

    # Lean extractor condenses declarations instead of dumping raw tactic padding
    tb, tmeta = rra.collect_theory_bundle(big_lean)
    assert "Lean declarations extracted" in tb and "theorem helper_0" in tb and tmeta["files_used"]

    # Dry-run CLI routing via `rds review --mode method-audit` and `theory-audit`
    out_m = tmp_path / "out_m"
    rc_m = rds_cli.main(["review", str(proj), "--mode", "method-audit", "--out-dir", str(out_m), "--dry-run", "--compact"])
    assert rc_m == 0 and (out_m / "method_audit_summary.json").is_file()
    out_t = tmp_path / "out_t"
    rc_t = rds_cli.main(["review", str(big_lean), "--mode", "theory-audit", "--out-dir", str(out_t), "--dry-run", "--compact"])
    assert rc_t == 0 and (out_t / "theory_audit_summary.json").is_file()

    # Valid mocked method-audit runner + compact formatter
    good_m = {
        "verdict": "AMPUTATE_PATCHES",
        "summary": "Core recurrence drives gains; auxiliary gate is removable.",
        "core_mechanism_1sent": "Shared-weight damped recurrence updates state without depth clocks.",
        "amputate_candidates": [{
            "component": "aux_gate", "evidence": "removing drops 0.2pp (within CI)",
            "expected_loss_if_cut": "<0.3pp", "ablation_check": "3-seed paired CI without aux_gate",
        }],
        "structural_gaps": [{
            "gap": "long-context recall", "diagnosis": "structural_ceiling",
            "five_min_probe": "test decay spectrum at S=4096", "falsify_line": "recall < 50%",
        }],
        "unification_move": "Merge gating into single scalar damping.",
        "keep_minimal_core": ["shared recurrent core"],
        "scale_risk": "KV bandwidth grows linearly without chunking.",
    }
    def _subproc_runner(payload_fn):
        def _run(cmd, input="", timeout=None, **kw):
            text = payload_fn()
            if "-o" in cmd:
                Path(cmd[cmd.index("-o") + 1]).write_text(text, encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout=text, stderr="")
        return _run

    res_m = rra.run_method_audit(
        proj, out_dir=tmp_path / "run_m",
        runner=_subproc_runner(lambda: json.dumps(good_m)),
    )
    assert res_m["ok"] is True and res_m["verdict"] == "AMPUTATE_PATCHES"
    compact_m = rra.format_audit_compact(res_m, out_dir=tmp_path / "run_m")
    assert "METHOD-AUDIT [PASS] verdict=AMPUTATE_PATCHES" in compact_m and len(compact_m.splitlines()) <= 20

    # Valid mocked theory-audit runner + dual-family divergence check
    good_t1 = {
        "verdict": "ELEVATE_OBJECT_AND_PRUNE",
        "summary": "First-order derivative triple cannot capture global basins.",
        "canonical_object_diagnosis": "Current triple is a local jet interface, one order too low.",
        "higher_order_proposal": "Use pointed observed fiber dynamics with behavioral quotient.",
        "counterexamples": [{
            "target_claim": "Theorem 2", "kind": "claim_counterexample",
            "minimal_witness": "smooth bump outside cold trajectory", "impact": "breaks global identifiability",
        }],
        "cut_from_main": [{"item": "Helper family B", "why_cut": "orthogonal to main obstruction"}],
        "next_empirical_check": "Compare cold vs warm basin exit rates on 2-state toy model.",
        "does_not_prove": ["optimizer-specific convergence geometry"],
    }
    good_t2 = {**good_t1, "verdict": "REFINE_HYPOTHESES"}
    toggle = [0]

    def _div_payload():
        idx = toggle[0]
        toggle[0] += 1
        return json.dumps(good_t1 if idx == 0 else good_t2)

    res_t = rra.run_theory_audit(proj / "theory", out_dir=tmp_path / "run_t", cross_family=True, runner=_subproc_runner(_div_payload))
    assert res_t["ok"] is True and res_t["diverged"] is True and res_t["verdict"] == "DIVERGED_NEEDS_HUMAN"
    compact_t = rra.format_audit_compact(res_t, out_dir=tmp_path / "run_t")
    assert "THEORY-AUDIT [PASS] verdict=DIVERGED_NEEDS_HUMAN" in compact_t

    # Fail-closed on invalid schema
    bad_res = rra.run_method_audit(
        proj, out_dir=tmp_path / "run_bad",
        runner=_subproc_runner(lambda: '{"verdict": "BOGUS"}'),
    )
    assert bad_res["ok"] is False and "schema_error" in bad_res["error"]


def test_unify_and_lakatos_commands_and_charter_caps() -> None:
    for name in ("unify", "lakatos"):
        p = ROOT / "commands" / f"{name}.md"
        raw = p.read_text(encoding="utf-8")
        cmd, errs = rds_commands.validate_command_text(name, raw, label=f"commands/{name}.md")
        assert cmd is not None and errs == [], (name, errs)
        hit = rds_commands.match_leading_command(f"/{name} src/")
        assert hit is not None and hit[0]["name"] == name
        hook_out = skill_router.build_hook_output(f"/{name}", cwd=ROOT)
        assert f"[Slash Command: /{name}]" in hook_out

    for rel, max_l in (
        ("rds/solve/audit.py", 1_000),
        ("rds/kernel/cli_ops.py", 830),
        ("rds/doc/review_panel.py", 1_000),
        ("rds/memory/taste.py", 1_000),
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= max_l, (rel, len(lines), max_l)

    over = [
        (i + 1, len(ln))
        for i, ln in enumerate((ROOT / "rds" / "solve" / "audit.py").read_text(encoding="utf-8-sig").splitlines())
        if len(ln) > 180
    ]
    assert over == [], f"rds/solve/audit.py lines >180c: {over}"

    rg_skill = ROOT / "skills" / "research-gate" / "SKILL.md"
    assert len(rg_skill.read_bytes()) <= 3_584
    assert len(rg_skill.read_text(encoding="utf-8-sig").splitlines()) <= 60
    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []


def test_open_research_method_upgrades_inside_paper_revision_and_deadline_freeze(tmp_path: Path) -> None:
    from rds.doc import audit_narrative as pnc
    from rds.doc import review_advisor as rpa
    from rds.doc import review_panel as rsr
    from rds.doc import review_rubrics as rrl
    from rds.doc import review_triage as rtl

    # 1. Default open-research prompts surface `method_upgrade_ideas`; `--deadline` freezes method
    open_tail = rrl.build_tier_prompt_tail("exposition", deadline_freeze=False)
    frozen_tail = rrl.build_tier_prompt_tail("exposition", deadline_freeze=True)
    assert "Open-research mode" in open_tail and "method_upgrade_ideas" in open_tail
    assert "Deadline-freeze mode" in frozen_tail

    open_adv = rpa.build_advisor_prompt("draft", deadline_freeze=False)
    assert "UPGRADE_METHOD_OR_THEORY_FIRST" in open_adv and "Open-research mode" in open_adv
    assert "UPGRADE_METHOD_OR_THEORY_FIRST" in rpa.ADVISOR_VERDICTS

    # 2. normalize_review preserves `method_upgrade_ideas` and Stanford report renders Section 5 upgrades BEFORE AI Auto-Fix
    norm = rtl.normalize_review({
        "score_6": 4.0, "confidence": 4, "summary": "Prose struggles because method has extra switches.",
        "patchwork_bloat_flag": True,
        "method_upgrade_ideas": [{
            "pain_in_paper": "Section 3 needs 3 caveats to explain auxiliary gate",
            "kind": "simplify_method",
            "suggestion": "Merge auxiliary gate into the shared scalar damping factor",
            "why_better_than_prose_patch": "Removes 3 caveats and improves parameter efficiency",
            "cost": "10-min ablation",
        }],
        "blockers": [],
    }, "calibrated")
    assert norm is not None and len(norm["method_upgrade_ideas"]) == 1

    payload = {"mode": "review", "ok": True, "reviews": [norm], "triage": {"evidence_blockers": [], "presentation_blockers": []}}
    md_open = rsr.format_stanford_review(payload)
    assert "### Method & Theory Upgrade Ideas" in md_open
    assert "Merge auxiliary gate into the shared scalar damping factor" in md_open
    assert md_open.index("### Method & Theory Upgrade Ideas") < md_open.index("### AI Auto-Fix Queue")

    # Deadline freeze suppresses method upgrades cleanly
    md_frozen = rsr.format_stanford_review({**payload, "deadline_freeze": True})
    assert "### Method & Theory Upgrade Ideas" not in md_frozen

    # paper_gate.json `deadline_freeze: true` respected by `is_deadline_freeze`
    frozen_dir = tmp_path / "frozen_dir"
    open_dir = tmp_path / "open_dir"
    frozen_dir.mkdir()
    open_dir.mkdir()
    (frozen_dir / "paper_gate.json").write_text('{"deadline_freeze": true}\n', encoding="utf-8")
    assert rra.is_deadline_freeze(frozen_dir) is True
    assert rra.is_deadline_freeze(open_dir) is False

    # 3. ZERO_FALSIFICATION_SMELL respects NOTEBOOK.md dead-ends even when program.json has 0 falsified
    nb_proj = tmp_path / "nb_falsif"
    nb_proj.mkdir()
    (nb_proj / "program.json").write_text(
        json.dumps({"propositions": [{"id": f"P{i}", "status": "unproven"} for i in range(6)]}),
        encoding="utf-8",
    )
    (nb_proj / "NOTEBOOK.md").write_text("# Notes\n## Dead Ends\n- Auxiliary head falsified.\n", encoding="utf-8")
    assert rra.scan_upstream_drift(nb_proj)["zero_falsification_smell"]["triggered"] is False

    # 4. Narrative checks attach upstream theory-elevation suggestion when bloated checklist theorem fires
    long_item = " ".join(["bound", "operator", "contraction", "horizon", "margin"] * 12)
    bad_thm = (
        "\\documentclass{article}\\begin{document}\\section{Theory}\n"
        f"\\begin{{theorem}}\\begin{{enumerate}}\\item {long_item}.\\item {long_item}.\\item {long_item}.\\item {long_item}.\\end{{enumerate}}\\end{{theorem}}\n"
        "\\end{document}\n"
    )
    narr = pnc.check_narrative_texts([("t.tex", bad_thm)])
    assert any(u["kind"] == "elevate_theory" for u in narr["upstream_suggestions"])
    narr_dl = pnc.check_narrative_texts([("t.tex", bad_thm)], cfg={"deadline_freeze": True})
    assert narr_dl["upstream_suggestions"] == []
