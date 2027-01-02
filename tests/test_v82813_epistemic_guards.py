"""Dual positive + negative tests for v8.28.13 Astra-vetted Option A epistemic guards."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _sub in (ROOT / "scripts", ROOT / "skills" / "research-gate" / "scripts"):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import data_shortcut_probe as dsp  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402
from rds.memory import taste as rds_taste  # noqa: E402


# ── 1. Clinical Core, Skill Priors & Budgets ──────────────────────────────────

def test_epistemic_priors_docs_and_context_budgets() -> None:
    taste_path = ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
    taste_txt = taste_path.read_text(encoding="utf-8-sig")
    assert "**Fidelity.** Judge the computation actually executed." in taste_txt
    assert "**Isolation before integration.** Change the proposed mechanism while holding unrelated stabilizers fixed." in taste_txt
    assert "**Symmetric stopping.** Bound further tuning of a demonstrated legacy ceiling." in taste_txt
    assert "Default to clean subtraction" not in taste_txt
    assert "Remove unsupported auxiliary components in dedicated ablations; preserve unrelated stabilizers when isolating a mechanism." in taste_txt

    # Compact Clinical Core must include all 3 operational rules AND stay <= 1380B UTF-8
    compact = rds_taste.build_taste_block(compact=True, anchor_limit=0)
    assert len(compact.encode("utf-8")) <= 1380
    assert "venue-tier anxiety" in compact
    assert "**Fidelity:**" in compact and "**Isolation before integration:**" in compact and "**Symmetric stopping:**" in compact

    # Primary-source aphorism parser still extracts primary quotes cleanly without misparsing the 3 bullets
    quotes = rds_taste.parse_aphorisms(taste_txt)
    authors = {q["author"] for q in quotes}
    assert {"Karl Popper", "Donald T. Campbell & Julian C. Stanley", "Richard P. Feynman"} <= authors
    assert not ({"Fidelity.", "Isolation before integration.", "Symmetric stopping."} & authors)

    skill_dir = ROOT / "skills" / "research-gate"
    skill_md = skill_dir / "SKILL.md"
    skill_txt = skill_md.read_text(encoding="utf-8-sig")
    assert "--degraded-from" in skill_txt and "--degraded-fallback" in skill_txt
    assert "--unmatched-stabilizers" in skill_txt
    assert "mechanism_isolation" in skill_txt and "system_integration" in skill_txt
    assert len(skill_txt.splitlines()) <= 60

    trig = json.loads((skill_dir / "triggers.json").read_text(encoding="utf-8-sig"))
    must_read_bytes = sum(len((skill_dir / rel).read_text(encoding="utf-8-sig").encode("utf-8")) for rel in trig["must_read"])
    assert must_read_bytes <= 12_288

    lead_ref = (ROOT / "skills" / "research-lead" / "references" / "plain-language-and-habits.md").read_text(encoding="utf-8-sig")
    assert 'evidence-supported ceilings (or "unknown")' in lead_ref
    assert "remaining uncertainties, incremental costs, and explicit stopping conditions" in lead_ref


# ── 2. Dual-Track Boomerang Detector & ALL Astra Section III.D Counterexamples ─

def test_boomerang_detector_positives_and_all_astra_counterexamples() -> None:
    # Pos 1: F, F, C(0.42, challenger), F -> old stall=False, boomerang=True
    r_pos1 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos1["flagged"] is False
    assert r_pos1["boomerang"] is True
    assert r_pos1["pattern"] == "comfort_zone_boomerang"
    assert r_pos1["family"] == "Legacy" and r_pos1["challenger"] == "NewLoop"

    # Pos 2: F, F, C(OOM, metric=None), F -> BOTH old stall=True AND boomerang=True!
    r_pos2 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": None, "status": "oom"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos2["flagged"] is True
    assert r_pos2["boomerang"] is True
    assert r_pos2["pattern"] == "comfort_zone_boomerang"
    assert r_pos2["challenger"] == "NewLoop"

    # Pos 3: F, C1, F, C2, F (2 distinct 1-shot unfalsified challengers) -> stall=False, boomerang=True
    r_pos3 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "CandA", "metric": 0.420},
        {"id": "3", "family": "Legacy", "metric": 0.802},
        {"id": "4", "family": "CandB", "metric": 0.450},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos3["flagged"] is False and r_pos3["boomerang"] is True and r_pos3["challenger"] == "CandB"

    # Pos 4: intent="ceiling_lift" with goal_link/proposition -> boomerang=True
    r_pos4 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.400, "intent": "ceiling_lift", "goal_link": "C1"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos4["boomerang"] is True

    # Pos 5: Falsification marked degraded_fallback or unmatched_stabilizers is NOT a valid scientific falsification
    for bad_tag in ({"degraded_fallback": True}, {"unmatched_stabilizers": True}):
        r_inv_f = dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800},
            {"id": "2", "family": "Legacy", "metric": 0.802},
            {"id": "3", "family": "NewLoop", "metric": 0.410, "role": "challenger", "status": "falsified", **bad_tag},
            {"id": "4", "family": "Legacy", "metric": 0.801},
        ])
        assert r_inv_f["boomerang"] is True

    # Pos 6: Subsequent normal ablation does NOT wash away earlier unfalsified 1-shot challenger
    r_pos6 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": None, "status": "oom"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
        {"id": "5", "family": "AblDrop", "metric": 0.780, "role": "ablation"},
        {"id": "6", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos6["boomerang"] is True and r_pos6["challenger"] == "NewLoop"

    # Neg 1: World A vs World B (no challenger identity on single C with numeric metric) -> False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "Other", "metric": 0.420},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 2: Normal ablation / control / diagnostic / sanity -> False (even if 2 distinct families or metric=None)
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "AblA", "metric": None, "role": "ablation"},
        {"id": "3", "family": "Legacy", "metric": 0.802},
        {"id": "4", "family": "CtrlB", "metric": 0.500, "kind": "control"},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 3: Valid scientific falsification -> False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger", "status": "falsified"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 4: Strictly monotonically increasing (0.800 -> 0.802 -> 0.804) -> False!
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.804},
    ])["boomerang"] is False

    # Neg 5: Dynamic eval distribution -> False
    for dyn in ({"dynamic_eval": True}, {"distribution": "dynamic"}):
        assert dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800, **dyn},
            {"id": "2", "family": "Legacy", "metric": 0.802, **dyn},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": "Legacy", "metric": 0.801, **dyn},
        ])["boomerang"] is False

    # Neg 6: Mismatched eval_hash / eval_split -> False; matching -> True
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800, "eval_hash": "H1"},
        {"id": "2", "family": "Legacy", "metric": 0.802, "eval_hash": "H1"},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.801, "eval_hash": "H2"},
    ])["boomerang"] is False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800, "eval_hash": "H1", "eval_split": "val"},
        {"id": "2", "family": "Legacy", "metric": 0.802, "eval_hash": "H1", "eval_split": "val"},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.801, "eval_hash": "H1", "eval_split": "val"},
    ])["boomerang"] is True

    # Neg 7: Missing or "default" family -> False
    for bad_fam in ("", "default"):
        assert dsp.check_stall_history([
            {"id": "1", "family": bad_fam, "metric": 0.800},
            {"id": "2", "family": bad_fam, "metric": 0.802},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": bad_fam, "metric": 0.801},
        ])["boomerang"] is False

    # Neg 8: NaN / Inf metrics -> False
    for bad_num in (float("nan"), float("inf")):
        assert dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800},
            {"id": "2", "family": "Legacy", "metric": bad_num},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": "Legacy", "metric": 0.801},
        ])["boomerang"] is False

    # Neg 9: Resumed challenger (2 contiguous tries OR later resume) -> False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "NewLoop", "metric": 0.610, "role": "challenger"},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "3", "family": "Legacy", "metric": 0.802},
        {"id": "4", "family": "NewLoop", "metric": 0.650, "role": "challenger"},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 10: Return to F is tagged as repro / baseline_check / defensive_fix -> False
    for ret_role in ("repro", "baseline_check", "control", "diagnostic", "defensive_fix"):
        assert dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800},
            {"id": "2", "family": "Legacy", "metric": 0.802},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": "Legacy", "metric": 0.801, "role": ret_role},
        ])["boomerang"] is False

    # Neg 11: Bare intent="ceiling_lift" without goal_link/proposition is insufficient alone
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "intent": "ceiling_lift"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False


# ── 5. Wiring: rds_status and doctor Boomerang Wiring ────────────────────────

def test_status_and_doctor_boomerang_wiring(tmp_path: Path) -> None:
    proj = tmp_path / "boom_proj"
    (proj / "ledger").mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nBreak OOD plateau.\n", encoding="utf-8")

    # 1. Pure boomerang (flagged=False, boomerang=True) -> advisory ONLY, NEVER defect!
    pure_boom_rows = [
        {"id": "r1", "family": "LegacyAR", "metric": 0.800},
        {"id": "r2", "family": "LegacyAR", "metric": 0.802},
        {"id": "r3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "r4", "family": "LegacyAR", "metric": 0.801},
    ]
    (proj / "ledger" / "experiments.jsonl").write_text(
        "\n".join(json.dumps(r) for r in pure_boom_rows) + "\n", encoding="utf-8",
    )
    st = rds_status.collect_status(proj)
    assert st["stall"] is None
    assert not any("stall" in d.lower() or "boomerang" in d.lower() for d in st["top_defects"])

    # 2. Dual stall + boomerang (F, F, C(OOM), F): stall flags WARN and boomerang reports INFO
    oom_rows = [
        {"id": "r1", "family": "LegacyAR", "metric": 0.800},
        {"id": "r2", "family": "LegacyAR", "metric": 0.802},
        {"id": "r3", "family": "NewLoop", "metric": None, "status": "oom"},
        {"id": "r4", "family": "LegacyAR", "metric": 0.801},
    ]
    (proj / "ledger" / "experiments.jsonl").write_text(
        "\n".join(json.dumps(r) for r in oom_rows) + "\n", encoding="utf-8",
    )
    st_oom = rds_status.collect_status(proj)
    assert st_oom["stall"] and st_oom["stall"]["flagged"] is True and st_oom["stall"]["boomerang"] is True
