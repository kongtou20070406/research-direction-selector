#!/usr/bin/env python3
"""v8.14.0 dual positive + negative tests for:
1. Paper-write Contribution Amplification positive feedback (`review_panel.py`: undersold, buried_assets,
   amplify_moves, amplify_first triage, and Gate 3 `revert_contribution_dilution`).
2. Experiment North-Star Pursuit & Formal Goal Revision (`program.py`: `seal-run --goal-link/--intent`,
   `align_program` PROXY_DRIFT detection & REVISE_GOAL_PROPOSAL).
3. Local + Remote SSH Compute Performance Awareness & Pre-Launch Conflict-Prevention (`rds_compute_fleet.py`
   wired into `rds resources fleet|preflight|leases|release`).
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
for sub in (
    REPO_ROOT,
    REPO_ROOT / "scripts",
    REPO_ROOT / "skills" / "paper-write" / "scripts",
    REPO_ROOT / "skills" / "research-gate" / "scripts",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import program  # noqa: E402
import rds_cli  # noqa: E402
from rds.compute import fleet as cf  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402


def test_paper_contribution_amplification_triage_and_dilution_guard() -> None:
    # Positive: undersold + buried_assets + amplify_moves surfaces `amplify_first` even with zero blockers
    norm = review_panel._normalize_review(
        {
            "score_6": 4.0,
            "confidence": 4,
            "claim_alignment": "undersold",
            "summary": "Solid work but key 10-hop breakthrough is buried in Appendix Table 4.",
            "peak_contribution": "Input-echo removal unlocks T=1->64 extrapolation.",
            "strengths": ["Clean 3-seed FP32 parity"],
            "weaknesses": ["Intro reads overly defensive"],
            "buried_assets": ["Appendix Table 4: 9.4% -> 100.0% on unseen 10-hop chain"],
            "amplify_moves": [
                {
                    "lever": "exhibit",
                    "location": "Abstract & Fig. 1",
                    "action": "Promote Appendix Table 4 causal contrast to Figure 1",
                    "why_5_to_6": "Makes the central discovery unmistakable in 30 seconds",
                }
            ],
            "blockers": [],
        },
        "calibrated",
    )
    assert norm is not None
    assert norm["claim_alignment"] == "undersold"
    assert len(norm["amplify_moves"]) == 1 and norm["amplify_moves"][0]["lever"] == "exhibit"

    tri = review_panel.build_triage([{"ok": True, **norm}])
    assert tri["recommended_gate"] == "prose_polish"
    assert tri["revision_order"] == ["amplify_first", "fix_blockers"]
    assert tri["counts"]["undersold"] == 1
    assert tri["counts"]["amplify_moves"] == 1
    assert "Appendix Table 4" in tri["buried_assets"][0]

    # Prompts explicitly expose 5-key cold-advisor pitch, undersold, amplify_moves, and contribution_dilution_in
    pitch_p = review_panel.build_pitch_prompt("Abstract")
    assert "one_change" in pitch_p and "lab_bookkeeping" in pitch_p
    assert "undersold" in review_panel.build_prompt("Body") and "amplify_moves" in review_panel.build_prompt("Body")
    assert "contribution_dilution_in" in review_panel.build_compare_prompt("A", "B")

    # Negative mutation: Gate 3 MUST reject a candidate that diluted its core contribution even when winner looks tied/ahead
    dec_dil, reason_dil = review_panel.pairwise_verdict(
        {
            "candidate": 2, "baseline": 0, "tie": 1,
            "candidate_soundness_regressions": 0,
            "candidate_contribution_dilutions": 2,
            "candidate_simpler": 2,
        }
    )
    assert dec_dil == "revert_contribution_dilution"
    assert "dilution" in reason_dil

    # Positive tie-break at 5 judges: sharper contribution salience with 0 regressions & 0 dilutions wins
    dec_sal, reason_sal = review_panel.pairwise_verdict(
        {
            "candidate": 2, "baseline": 2, "tie": 1,
            "candidate_soundness_regressions": 0,
            "candidate_contribution_dilutions": 0,
            "candidate_simpler": 1,
            "candidate_salience_wins": 4,
        }
    )
    assert dec_sal == "keep_candidate"
    assert "sharper contribution" in reason_sal


def test_experiment_north_star_alignment_proxy_drift_and_goal_revision(tmp_path: Path) -> None:
    proj = tmp_path / "exp_proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# North Star\nAchieve T=1->64 time-homogeneous extrapolation with halting.\n", encoding="utf-8")
    prog_p = proj / "program.json"
    prog_p.write_text(
        json.dumps({
            "north_star": "T=1->64 extrapolation with halting",
            "propositions": [
                {"id": "P1", "statement": "Extrapolation kernel", "status": "open"},
                {"id": "P1.1", "parent": "P1", "statement": "Hard sphere projection", "status": "falsified", "evidence": ["runs/r1"]},
                {"id": "P1.2", "parent": "P1", "statement": "Pure residual no matrix", "status": "falsified", "evidence": ["runs/r2"]},
                {"id": "P2", "statement": "Learned halting gate", "status": "open"},
            ],
        }),
        encoding="utf-8",
    )

    # Seal 2 consecutive defensive runs without goal_link -> triggers PROXY_DRIFT
    program.seal_run_spec(
        proj / "runs" / "r_def1", run_id="r_def1", proposition="P2",
        pass_line="loss<1.0", falsify_line="loss>2.0", intent="defensive_fix", goal_link="", repo_root=proj,
    )
    program.seal_run_spec(
        proj / "runs" / "r_def2", run_id="r_def2", proposition="P2",
        pass_line="loss<1.0", falsify_line="loss>2.0", intent="defensive_fix", goal_link="", repo_root=proj,
    )
    al = program.align_program(prog_p)
    assert al["proxy_drift"] is True
    assert any("PROXY_DRIFT" in a for a in al["advisories"])
    assert len(al["goal_revision_proposals"]) == 1
    assert al["goal_revision_proposals"][0]["scope"] == "P1"
    assert any("REVISE_GOAL_PROPOSAL" in a for a in al["advisories"])
    assert any(x["id"] == "P2" for x in al["next_ceiling_lifts"])

    # Negative mutation: invalid intent raises ValueError
    with pytest.raises(ValueError):
        program.seal_run_spec(
            proj / "runs" / "r_bad", run_id="r_bad", proposition="P2",
            pass_line="a", falsify_line="b", intent="invalid_intent", repo_root=proj,
        )

    # Positive recovery: sealing 2 ceiling_lift runs with explicit goal_link clears PROXY_DRIFT
    time.sleep(0.02)
    program.seal_run_spec(
        proj / "runs" / "r_lift1", run_id="r_lift1", proposition="P2",
        pass_line="extrap>=0.95", falsify_line="extrap<0.5",
        intent="ceiling_lift", goal_link="C1:T=1->64", expected_lift="Unlocks 64-step stability", repo_root=proj,
    )
    program.seal_run_spec(
        proj / "runs" / "r_lift2", run_id="r_lift2", proposition="P2",
        pass_line="halt_acc>=0.9", falsify_line="halt_acc<0.6",
        intent="ceiling_lift", goal_link="C2:halting", expected_lift="Validates autonomous halting", repo_root=proj,
    )
    al_clean = program.align_program(prog_p)
    assert al_clean["proxy_drift"] is False


def test_compute_fleet_ssh_probe_and_prelaunch_conflict_prevention(tmp_path: Path) -> None:
    lease_file = tmp_path / "compute_leases.json"

    # 1. SSH output parser positive + unreachable negative
    ssh_stdout = "\n".join([
        "CPU=64",
        "LOAD=2.45",
        "RAM=262144,210000",
        "GPU=0, GPU-AAA, NVIDIA H100 80GB HBM3, 81559, 45000, 36559, 78",
        "GPU=1, GPU-BBB, NVIDIA H100 80GB HBM3, 81559, 400, 81159, 0",
        "APP=GPU-AAA, 9999, 44000",
    ])

    def fake_ssh_ok(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=ssh_stdout, stderr="")

    h_remote = cf.probe_ssh_host({"name": "lab-h100", "ssh": "user@lab-h100", "dedicated": True}, runner=fake_ssh_ok)
    assert h_remote["reachable"] is True
    assert h_remote["cpu_logical"] == 64 and h_remote["ram_avail_gb"] == pytest.approx(205.08)
    assert len(h_remote["gpus"]) == 2
    assert len(h_remote["gpus"][0]["active_apps"]) == 1
    assert h_remote["gpus"][1]["perf"]["fp16_tflops"] == pytest.approx(989.0)

    def fake_ssh_fail(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 255, stdout="", stderr="Connection timed out")

    h_down = cf.probe_ssh_host({"name": "down-box", "ssh": "user@down-box"}, runner=fake_ssh_fail)
    assert h_down["reachable"] is False and "timed out" in h_down["error"]

    # 2. Preflight skips busy gpu0 (foreign app + 78% util) and picks clean gpu1 on lab-h100, then reserves it
    fleet = [
        h_remote,
        h_down,
        {
            "name": "local",
            "transport": "local",
            "dedicated": False,
            "reachable": True,
            "cpu_logical": 16,
            "ram_total_gb": 64.0,
            "ram_avail_gb": 40.0,
            "guard": {"min_free_vram_gb": 6.0, "vram_fraction": 0.5},
            "gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 4090", "total_vram_gb": 24.0, "used_vram_gb": 0.5, "free_vram_gb": 23.5, "util_pct": 2.0, "perf": cf.estimate_gpu_perf("RTX 4090"), "active_apps": []}],
        },
    ]
    pre1 = cf.preflight_compute(
        min_vram_gb=20.0, gpus_needed=1, task="proj_a_train", owner="worker-1",
        reserve=True, lease_path=lease_file, fleet_override=fleet,
    )
    assert pre1["ok"] is True
    assert pre1["host"] == "lab-h100"
    assert pre1["selected"][0]["gpu_index"] == 1
    assert len(pre1["lease_ids"]) == 1
    assert any("lab-h100:gpu0 busy" in c for c in pre1["conflicts_avoided"])

    # 3. Negative conflict test: a second worker asking for >=20 GB CANNOT steal lab-h100:gpu1 (and local 4090 usable cap is 12 GB < 20 GB!) -> BLOCKED!
    pre2 = cf.preflight_compute(
        min_vram_gb=20.0, gpus_needed=1, task="competing_job", owner="worker-2",
        reserve=True, lease_path=lease_file, fleet_override=fleet,
    )
    assert pre2["ok"] is False
    assert any("reserved by worker-1" in c for c in pre2["conflicts"])
    assert any("local:gpu0 usable VRAM" in c for c in pre2["conflicts"])

    # 4. Releasing worker-1's lease unlocks lab-h100:gpu1 again
    rel = cf.release_slot(pre1["lease_ids"][0], lease_path=lease_file)
    assert rel["released"] == 1
    pre3 = cf.preflight_compute(
        min_vram_gb=20.0, gpus_needed=1, task="competing_job", owner="worker-2",
        reserve=False, lease_path=lease_file, fleet_override=fleet,
    )
    assert pre3["ok"] is True and pre3["selected"][0]["gpu_index"] == 1

    # 5. CLI help wiring for `rds resources preflight --help` and `rds resources fleet --help`
    for sub in ("fleet", "preflight", "leases", "release"):
        with pytest.raises(SystemExit) as exc:
            rds_cli.main(["resources", sub, "--help"])
        assert exc.value.code == 0
