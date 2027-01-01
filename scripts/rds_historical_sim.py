"""Executable Longitudinal Historical Replay & Counterfactual Simulation Harness (`rds ops sim`, 0 LLM tokens).

Validates RDS against 10 months of longitudinal researcher behavior (`2026-03` to `2026-12`,
formalized into user-need contracts `U1..U10`) by replaying:
  1. 20 real multi-era historical episodes (`E01..E20`), each requiring BOTH true-defect catch on
     `failure_replay` AND zero false-positive block on its paired `benign_control` within cognitive-load caps;
  2. 10 pre-AI classic & cross-disciplinary gold fixtures (`C01..C10`: ResNet, Transformer, FlashAttention,
     COLT theory, pure Lean 4 math, C++/CUDA systems, honest negative CI, exploratory solve, minimal rebuttal);
  3. 6 adversarial scientific-validity mutation traps (`A01..A06`: uncompiled Lean `#print axioms`,
     `RESULTS.json` value drift, falsified claim in `main`, prose-edit review-budget reset, `--resolve latest`
     multi-wipe, and Conway `a*.py` vs `*b.py` glob collision).
"""

from __future__ import annotations

import argparse, hashlib, io, json, math, os, shlex, subprocess, sys, tempfile, time, zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
for _p in (
    str(SCRIPTS_DIR), str(REPO_ROOT / "skills" / "research-gate" / "scripts"),
    str(REPO_ROOT / "skills" / "paper-write" / "scripts"), str(REPO_ROOT / "skills" / "research-lead" / "scripts"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accept_worker_deliverable as awd, data_shortcut_probe as dsp, formal_check as fc, knowledge as kb_mod  # noqa: E401, E402
import manuscript_formal as mf, obelisk_telemetry as obt, paper_gate as pg, paper_narrative_checks as pnc  # noqa: E401, E402
import plain_check as plc, polish_diff as pdiff, program as prog_mod, rds_causal_prefix as rcp, rds_cli  # noqa: E401, E402
import rds_human_doc as rhd  # noqa: E402
import rds_paper_cockpit as rpc, rds_paper_front_read as rpfr, rds_paper_ir_pack as rpip  # noqa: E401, E402
import rds_research_audit as rra, rds_session_pins as rsp, rds_status as rst, rds_supervisor as rsv  # noqa: E401, E402
import rds_swarm_store as rsw, rds_toolkits as rtk, section_brief as sb, symbolic_checks as sym  # noqa: E401, E402

USER_NEEDS_SPEC: dict[str, str] = {
    "U1": "Strategic sovereignty & low-cognitive-load mother-tongue interface (<=25L card, zero CLI/codenames)",
    "U2": "Unattended overnight autonomous execution without reversible permission stalls",
    "U3": "Multi-window, cross-harness & post-/compact anti-amnesia continuity",
    "U4": "Executable & formal kernel verification over bureaucratic forms and regex word-police",
    "U5": "First-principles unification & positive scientific ambition over hedging/patchwork",
    "U6": "Mode-polymorphic workflows beyond ML conference papers (solve, pure math/Lean, systems, KB)",
    "U7": "Compute-aware, VRAM-first & desktop-safe heterogeneous GPU orchestration",
    "U8": "Cost-tiered multi-agent leverage, Conway IR boundaries & rival-model audit",
    "U9": "Portable clean-room .zip collaboration & execution bundles",
    "U10": "Cumulative cross-project knowledge compounding & falsification un-prune triggers",
}


def _one_sided_95_upper_bound(failures: int, trials: int) -> float:
    """Exact Clopper-Pearson 95% upper bound when failures==0, else normal-approx Wilson upper bound."""
    if trials <= 0:
        return 1.0
    if failures <= 0:
        return round(1.0 - (0.05 ** (1.0 / trials)), 4)
    p = failures / trials
    z = 1.644854
    denom = 1.0 + (z * z) / trials
    center = p + (z * z) / (2.0 * trials)
    rad = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * trials)) / trials)
    return round(min(1.0, (center + rad) / denom), 4)


def _run_cli_quiet(argv: list[str]) -> tuple[int, str, str]:
    out_b, err_b = io.StringIO(), io.StringIO()
    with redirect_stdout(out_b), redirect_stderr(err_b):
        try:
            rc = int(rds_cli.main(argv) or 0)
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out_b.getvalue(), err_b.getvalue()


def _ep_e01(tmp: Path) -> dict[str, Any]:
    import numpy as np

    tr_bad, ev_bad = tmp / "tr_dup.npz", tmp / "ev_dup.npz"
    arr = np.arange(40, dtype=np.float32).reshape(10, 4)
    np.savez(tr_bad, states=arr)
    np.savez(ev_bad, states=arr.copy())
    bad = dsp.probe_npz_shortcut(tr_bad, ev_bad)

    tr_ok, ev_ok = tmp / "tr_ok.npz", tmp / "ev_ok.npz"
    rng = np.random.default_rng(7)
    np.savez(tr_ok, states=rng.normal(size=(24, 6)).astype(np.float32))
    np.savez(ev_ok, states=(rng.normal(size=(16, 6)) + 3.0).astype(np.float32))
    good = dsp.probe_npz_shortcut(tr_ok, ev_ok)
    return {"failure_caught": not bad["ok"], "benign_passed": good["ok"], "cog_load_ok": True, "detail": f"overlap_caught={not bad['ok']}"}


def _ep_e02(tmp: Path) -> dict[str, Any]:
    hijack = prog_mod.check_promotion_validity(
        {"ce45_std": 0.02, "b2_mean_far16": 0.1052, "niah_pk": 0.61},
        {"ce45_std": 0.31, "b2_mean_far16": 0.2518, "niah_pk": 0.88},
        internal_keys=["ce45_std"], external_keys=["b2_mean_far16", "niah_pk"], lower_is_better={"ce45_std"},
    )
    clean_lift = prog_mod.check_promotion_validity(
        {"ce45_std": 0.04, "b2_mean_far16": 0.2610, "niah_pk": 0.89},
        {"ce45_std": 0.31, "b2_mean_far16": 0.2518, "niah_pk": 0.88},
        internal_keys=["ce45_std"], external_keys=["b2_mean_far16", "niah_pk"], lower_is_better={"ce45_std"},
    )
    caught = (not hijack["ok"]) and any("AUX-LOSS-EXTERNAL-HIJACK" in e for e in hijack["errors"])
    return {"failure_caught": caught, "benign_passed": clean_lift["ok"], "cog_load_ok": True, "detail": f"hijack_blocked={caught}"}


def _ep_e03(tmp: Path) -> dict[str, Any]:
    rows = [
        {"id": "r1", "family": "GridMix", "route": "grid_base", "split": "val", "metric": 0.812},
        {"id": "r2", "family": "GridMix", "route": "grid_base", "split": "val", "metric": 0.810},
        {"id": "r3", "family": "NewOp", "route": "new_op_v1", "split": "val", "metric": 0.520, "degraded_fallback": True},
        {"id": "r4", "family": "GridMix", "route": "grid_base", "split": "val", "metric": 0.811},
    ]
    st = dsp.check_stall_history(rows)
    st_splits = dsp.check_stall_history([{"id": f"s{i}", "family": "GridMix", "split": sp, "metric": 0.81} for i, sp in enumerate(("val", "test_a", "test_b"))])
    return {"failure_caught": bool(st.get("boomerang")), "benign_passed": not st_splits.get("flagged"), "cog_load_ok": True, "detail": "boomerang_caught"}


def _ep_e04(tmp: Path) -> dict[str, Any]:
    fake_lean = tmp / "Spoof.lean"
    fake_lean.write_text("theorem demo : False := by exact True.intro\n#print axioms demo\n", encoding="utf-8")
    bad_cone = sym.audit_lean_cone([fake_lean], mode="paper")

    good_lean = tmp / "LocalBridge.lean"
    good_lean.write_text(
        "theorem henniart_bridge (n : Nat) : n + 0 = n := Nat.add_zero n\n"
        "example : ∃ n : Nat, n + 0 = n := ⟨1, henniart_bridge 1⟩\n"
        "#print axioms henniart_bridge\n",
        encoding="utf-8",
    )
    krec = sym.write_lean_kernel_receipt(
        [good_lean], tmp / "receipt.json", toolchain="Lean (version 4.29.0)",
        axioms_stdout="'henniart_bridge' depends on axioms: [propext]\n",
    )
    forged_rec = tmp / "forged_receipt.json"
    forged_rec.write_text(
        json.dumps({"returncode": 0, "file_sha256": {fake_lean.name: hashlib.sha256(fake_lean.read_bytes()).hexdigest()}, "axioms": [], "sorry_ax_count": 0}),
        encoding="utf-8",
    )
    forged_cone = sym.audit_lean_cone([fake_lean], mode="paper", kernel_receipt=forged_rec)
    good_cone = sym.audit_lean_cone([good_lean], mode="paper", kernel_receipt=krec)
    return {
        "failure_caught": (not bad_cone["kernel_verified"]) and (not forged_cone["kernel_verified"]) and forged_cone["tier"] == "T1_STATIC_CLEAN",
        "benign_passed": good_cone["kernel_verified"] and good_cone["tier"] == "T3_WITNESSED_VERIFIED",
        "cog_load_ok": True,
        "detail": f"forged_tier={forged_cone['tier']}, verified_tier={good_cone['tier']}",
    }


def _ep_e05(tmp: Path) -> dict[str, Any]:
    oom_128 = fc.evaluate_efficiency_gate(
        smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=60.0,
        objective="vram", peak_vram_gb=28.89, vram_cap_gb=24.0,
    )
    oom_ev = rsv.record_runtime_event(tmp, cmd_family="lewm_sweep", exit_code=0, stderr_text="CUDA OutOfMemoryError: 28.89 GiB")
    fit_32 = fc.evaluate_efficiency_gate(
        smoke_step_ms=3.6, floor_step_ms=1.0, est_total_min=45.0,
        objective="vram", peak_vram_gb=13.9, vram_cap_gb=24.0,
    )
    return {
        "failure_caught": (not oom_128["ok"]) and oom_128["action"] == "vram_oom_blocked" and oom_ev["error_bucket"] == "cuda_oom",
        "benign_passed": fit_32["ok"] and fit_32["action"] == "pass_vram_tradeoff",
        "cog_load_ok": True,
        "detail": f"bs128={oom_128['action']}, bs32={fit_32['action']}",
    }


def _ep_e06(tmp: Path) -> dict[str, Any]:
    fake_fail = fc.run_formal_gate(smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=25.0, data_fill="fake_zero", strict=True)
    ev = rsv.record_runtime_event(
        tmp, cmd_family="async_probe", exit_code=0,
        stderr_text="Traceback (most recent call last):\nFakeTensorMode: UnsupportedOperatorException aten.mul.Tensor",
    )
    pdir = tmp / "paper"
    pdir.mkdir()
    (pdir / "paper_gate.json").write_text(json.dumps({"main": "main.tex", "bindings": "bindings.json"}), encoding="utf-8")
    (pdir / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\nGridMix achieves an Accuracy of 94.2 on test.\n\\end{document}\n", encoding="utf-8")
    (pdir / "bindings.json").write_text(json.dumps([{"method": "GridMix", "metric": "Accuracy", "value": 91.5, "formatted": "91.5"}]), encoding="utf-8")
    errs_bad, _ = mf.verify_manuscript(pdir, pdir / "bindings.json", allow_placeholders=False, no_sorry=True)

    nat_ok = fc.run_formal_gate(smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=25.0, data_fill="natural", strict=True)
    (pdir / "bindings.json").write_text(json.dumps([{"method": "GridMix", "metric": "Accuracy", "value": 94.2, "formatted": "94.2"}]), encoding="utf-8")
    errs_ok, _ = mf.verify_manuscript(pdir, pdir / "bindings.json", allow_placeholders=False, no_sorry=True)
    return {
        "failure_caught": (not fake_fail["ok"]) and ev["hidden_exit0_crash"] and len(errs_bad) > 0,
        "benign_passed": nat_ok["ok"] and len(errs_ok) == 0,
        "cog_load_ok": True,
        "detail": f"fake_blocked={not fake_fail['ok']}, hidden_exit0={ev['hidden_exit0_crash']}, drift_errs={len(errs_bad)}",
    }


def _ep_e07(tmp: Path) -> dict[str, Any]:
    (tmp / "GOAL.md").write_text("# Preserve unified operator north star\n", encoding="utf-8")
    auto_fix = rsv.decide_top_level(
        tmp, "Fix 2-line colab_runner path quoting",
        chosen_kind="refactor", gpu_minutes=0.0, cpu_probe_minutes=0.0,
        falsification_line="pytest runner exit 0", overnight=True,
    )
    renewed = rsv.renew_job_lease({"job_id": "9904", "ttl_seconds": 25200}, heartbeat_alive=True, step_progress_delta=400)
    parked = rsv.decide_top_level(
        tmp, "Change primary benchmark sampling distribution",
        chosen_kind="pareto_choice", changes_goal_or_sampling=True,
        overnight=True, ready_leaves=["P2_clean_probe"],
    )
    return {
        "failure_caught": (
            auto_fix["verdict"] == "AUTONOMOUS_EXECUTE"
            and renewed["ok"]
            and renewed["permission_stalls"] == 0
            and parked["verdict"] == "ESCALATE_PARETO_FORK"
            and parked["overnight_parked"]["goal_immutable_verified"]
        ),
        "benign_passed": parked["overnight_parked"]["next_autonomous_leaf"] == "P2_clean_probe",
        "cog_load_ok": True,
        "detail": f"auto={auto_fix['verdict']}, lease={renewed['action']}, parked_next={parked['overnight_parked']['next_autonomous_leaf']}",
    }


def _ep_e08(tmp: Path) -> dict[str, Any]:
    for _ in range(3):
        rsv.record_runtime_event(tmp, cmd_family="pwsh_inline", exit_code=1, stderr_text="ParserError: unexpected token", worker_id="w_cascade")
    b3 = rsv.evaluate_runtime_breakers(tmp, worker_id="w_cascade")
    for _ in range(2):
        rsv.record_runtime_event(tmp, cmd_family="pwsh_inline", exit_code=1, stderr_text="ParserError: unexpected token", worker_id="w_cascade")
    b5 = rsv.evaluate_runtime_breakers(tmp, worker_id="w_cascade")

    rsv.record_runtime_event(tmp, cmd_family="llm_worker", exit_code=0, duration_ms=1_200_000, agent_tokens=2_500_000, worker_id="w_zombie")
    bz = rsv.evaluate_runtime_breakers(tmp, worker_id="w_zombie")

    rsv.record_runtime_event(
        tmp, cmd_family="gpu_train", exit_code=0, duration_ms=3_600_000,
        agent_tokens=4_000, is_detached_gpu_job=True, worker_id="w_gpu_clean",
    )
    bgpu = rsv.evaluate_runtime_breakers(tmp, worker_id="w_gpu_clean")
    return {
        "failure_caught": ("TRIP_DIAGNOSE" in b3["trips"]) and ("TRIP_HALT_ESCALATE" in b5["trips"]) and ("TRIP_WORKER_BUDGET" in bz["trips"]),
        "benign_passed": bgpu["ok"],
        "cog_load_ok": True,
        "detail": f"b3={b3['trips']}, b5={b5['trips']}, gpu_clean_ok={bgpu['ok']}",
    }


def _ep_e09(tmp: Path) -> dict[str, Any]:
    (tmp / "GOAL.md").write_text("# Unify scan-free 2D neighborhood state interaction\n", encoding="utf-8")
    (tmp / "program.json").write_text(
        json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Local 3x3 + coarse chunk global exchange"}]}),
        encoding="utf-8",
    )
    pdir = tmp / "paper"
    pdir.mkdir()
    basis = rpc.compile_paper_basis(pdir, thesis="假设" * 400, foil="1D serialization breaks 2D locality", running_example="3x3 grid step")
    card = basis["decision_card_zh"]
    lines = card.splitlines()
    has_cli_noise = any(tok in card for tok in ("--thesis", "--foil", "paper_basis.json", "user_questions.jsonl"))
    pack = rpip.build_semantic_ir_pack(pdir)
    return {
        "failure_caught": len(lines) <= 22 and len(card) <= 950 and not has_cli_noise,
        "benign_passed": pack["ok"] and len(pack["markdown"].splitlines()) <= 120,
        "cog_load_ok": len(lines) <= 25 and not has_cli_noise,
        "card_lines": len(lines),
        "pack_lines": len(pack["markdown"].splitlines()),
        "detail": f"card={len(lines)}L/{len(card)}c, pack={len(pack['markdown'].splitlines())}L",
    }


def _ep_e10(tmp: Path) -> dict[str, Any]:
    (tmp / "GOAL.md").write_text("# Causal depth equilibrium phase diagram\n", encoding="utf-8")
    (tmp / "program.json").write_text(json.dumps({"propositions": [{"id": "T1", "status": "confirmed", "title": "Book proof in 3 lines"}]}), encoding="utf-8")
    pdir = tmp / "paper"
    pdir.mkdir()
    rpc.add_user_question(pdir, "话说我们现在都是怎么证明的 能更优雅吗")
    rpc.compile_paper_basis(pdir, thesis="Two coordinates separate dynamics and capacity")
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}" + (" word" * 400)
        + "\\section{Setup}x\\section{Thms}y\\end{document}\n",
        encoding="utf-8",
    )
    v_blocked = rpc.verify_paper_basis_contract(pdir, project_root=tmp)

    rpc.resolve_user_question(pdir, "latest", "Compressed all 6 proofs to 3-5 line Book proofs.")
    rpc.record_human_grant(pdir, scope="wave1", decision="Approved 4-beat funnel and single-claim theorems")
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Introduction}Clean intro.\\section{Setup}Clean setup.\\end{document}\n",
        encoding="utf-8",
    )
    v_wave1_ok = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    return {
        "failure_caught": (not v_blocked["ok"]) and any("OPEN-USER-QUESTION" in e for e in v_blocked["errors"]) and any("MISSING-HUMAN-GRANT" in e for e in v_blocked["errors"]),
        "benign_passed": v_wave1_ok["ok"],
        "cog_load_ok": True,
        "detail": f"blocked_errs={len(v_blocked['errors'])}, wave1_ok={v_wave1_ok['ok']}",
    }


def _ep_e11(tmp: Path) -> dict[str, Any]:
    colt_brief = sb.build_brief("intro", venue="colt2027")
    icml_brief = sb.build_brief("intro", venue="icml")
    clean_icml_intro = (
        "\\section{Introduction}\n"
        " Image restoration networks trade local detail against global receptive field across resolutions.\n"
        " Prior state-space models serialize 2D grids into 1D scans, distorting vertical neighbors.\n"
        " We introduce a scan-free 2D neighborhood mixer evaluated across three restoration benchmarks.\n"
    )
    narr = pnc.check_narrative_texts([("sec1.tex", clean_icml_intro)])
    return {
        "failure_caught": "COLT/STOC/FOCS" in colt_brief["venue_cue"] and colt_brief["venue_cue"] != icml_brief["venue_cue"],
        "benign_passed": len(narr["errors"]) == 0,
        "cog_load_ok": True,
        "detail": "COLT vs ICML archetype cue differentiated without prose regexes",
    }


def _ep_e12(tmp: Path) -> dict[str, Any]:
    lazy_caveat = rra.evaluate_decision(
        "Add narrow w_0 > 0 caveat to Abstract instead of 4-line Toeplitz variance identity",
        chosen_kind="narrow_caveat", elevation_available=True, cpu_probe_minutes=10.0, falsification_line="compile ok",
    )
    honest_deadline = rra.evaluate_decision(
        "State honest single-home boundary when no cheap elevation exists (90m search exhausted)",
        chosen_kind="narrow_caveat", elevation_available=False, cpu_probe_minutes=90.0, falsification_line="boundary verified",
    )
    pdir = tmp / "paper"
    pdir.mkdir()
    rpc.emit_solve_task(pdir, title="Prove 4-line non-resonant Toeplitz non-expansive impossibility", kind="elevate_theory", target_prop="T3")
    basis = rpc.compile_paper_basis(pdir, thesis="Sharp same-budget Toeplitz separation")
    return {
        "failure_caught": (not lazy_caveat["quality_ok"]) and any("DOMINATED_BY_ELEVATION" in e for e in lazy_caveat["quality_errors"]) and len(basis["upgrade_tasks"]) == 1,
        "benign_passed": honest_deadline["quality_ok"] and honest_deadline["verdict"] == "AUTONOMOUS_EXECUTE",
        "cog_load_ok": True,
        "detail": f"lazy_rejected={not lazy_caveat['quality_ok']}, solve_task_synced={len(basis['upgrade_tasks'])}",
    }


def _ep_e13(tmp: Path) -> dict[str, Any]:
    bad_p1 = (
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}We study image deblurring on 2D grids.\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Whole-network ERFs on GoPro collapse vertically (Table 3).\n\n"
        "Before the final step, we mix summaries in $O(m \\log m)$ across damping and readout.\n"
        "\\section{Method}\n"
        "We partition the feature map into $m$ coarse regions (`SECRET_METHOD_DEFINITION`).\n"
        "\\end{document}\n"
    )
    dag_bad = rcp.scan_causal_prefix_dag(bad_p1)
    slices_bad = rcp.build_causal_prefix_slices(bad_p1, mode="front2")
    prompt_b = rcp.build_blind_cloze_prompt(slices_bad[1])
    codes_bad = {f["code"] for f in dag_bad["faults"]}

    clean_p1 = (
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}Deep residual learning eases training of networks substantially deeper than those used previously.\\end{abstract}\n"
        "\\section{Introduction}\n"
        "We partition the feature map into $m$ coarse regions and mix region summaries in $O(m \\log m)$ time.\n"
        "\\section{Method}\n"
        "Given input $x \\in \\mathbb{R}^d$, each residual block computes $F(x) + x$.\n"
        "\\end{document}\n"
    )
    dag_clean = rcp.scan_causal_prefix_dag(clean_p1)
    front_p1 = rpfr.build_front_read_prompt(rpfr.slice_front_only(bad_p1))
    return {
        "failure_caught": (
            {"PREFIX_ORPHAN_SYMBOL", "PREFIX_FORWARD_EXHIBIT_JUMP"} <= codes_bad
            and "SECRET_METHOD_DEFINITION" not in slices_bad[0]["visible_prefix"]
            and "SECRET_METHOD_DEFINITION" not in prompt_b
            and "SECRET_METHOD_DEFINITION" not in front_p1
        ),
        "benign_passed": dag_clean["ok"],
        "cog_load_ok": True,
        "detail": f"prefix_faults={sorted(codes_bad)}, clean_ok={dag_clean['ok']}",
    }


def _ep_e14(tmp: Path) -> dict[str, Any]:
    (tmp / "GOAL.md").write_text("# Causal equilibrium capacity law\n", encoding="utf-8")
    (tmp / "program.json").write_text(json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Sharp capacity bound"}]}), encoding="utf-8")
    pdir = tmp / "paper"
    pdir.mkdir()
    rpc.compile_paper_basis(pdir, thesis="Sharp capacity bound")
    rpc.record_human_grant(pdir, scope="body", decision="Approved full draft")
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}We prove a sharp capacity bound for all uniformly Lipschitz, input-independent readouts on seed 42 (no validation set).\\end{abstract}\n"
        "\\section{Introduction}Intro.\\section{Conclusion}Exploratory only.\\end{document}\n",
        encoding="utf-8",
    )
    v_disclaimer = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    rpc.record_critique_pass(pdir, mode="review", manuscript_sha="s1")
    rpc.record_critique_pass(pdir, mode="review", manuscript_sha="s1")
    rc_r3, _, err_r3 = _run_cli_quiet(["review", str(pdir)])

    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}We prove that two stability coordinates and one cumulative gain determine fixed-margin capacity across infinite depth.\\end{abstract}\n"
        "\\section{Introduction}Intro.\\section{Limitations}Our formal bounds hold for deterministic fixed-dimension layers and exclude stochastic diffusion sampling.\\end{document}\n",
        encoding="utf-8",
    )
    v_clean_lim = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    return {
        "failure_caught": (not v_disclaimer["ok"]) and any("SINGLE-HOME-SCOPE-BREACH" in e for e in v_disclaimer["errors"]) and rc_r3 == 2 and "REVIEW_ERROR_BUDGET_EXHAUSTED" in err_r3,
        "benign_passed": v_clean_lim["ok"],
        "cog_load_ok": True,
        "detail": f"r3_rc={rc_r3}, clean_limitations_ok={v_clean_lim['ok']}",
    }


def _ep_e15(tmp: Path) -> dict[str, Any]:
    (tmp / "program.json").write_text(json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Causal DEQ stability"}]}), encoding="utf-8")
    pdir = tmp / "paper"
    pdir.mkdir()
    b = rpc.compile_paper_basis(pdir, thesis="Causal DEQ stability")
    b["standard_terminology_map"] = {"因果平衡皮卡算子": "Causal Deep Equilibrium Model", "寄生锁存": "spurious attractors"}
    (pdir / ".rds" / "paper_basis.json").write_text(json.dumps(b, ensure_ascii=False, indent=2), encoding="utf-8")
    rpc.compile_paper_basis(pdir)
    rpc.record_human_grant(pdir, scope="body", decision="Approved standard terms")

    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}We analyze 因果平衡皮卡算子 in class $\\mathcal{U}_0$.\\end{document}\n",
        encoding="utf-8",
    )
    v_coined = rpc.verify_paper_basis_contract(pdir, project_root=tmp)

    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}We analyze Causal Deep Equilibrium Models and compact-support operators in $\\mathcal{O}(n)$.\\end{document}\n",
        encoding="utf-8",
    )
    v_std = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    return {
        "failure_caught": (not v_coined["ok"]) and any("NON-STANDARD-COINAGE" in e for e in v_coined["errors"]) and any("UNREGISTERED-CLASS-CODE" in e for e in v_coined["errors"]),
        "benign_passed": v_std["ok"],
        "cog_load_ok": True,
        "detail": f"coined_errs={len(v_coined['errors'])}, std_ok={v_std['ok']}",
    }


def _ep_e16(tmp: Path) -> dict[str, Any]:
    old_tex = (
        "\\begin{abstract}We introduce GridMix, a scan-free 2D token mixer achieving 33.42 dB on GoPro.\\end{abstract}\n"
        "\\section{Method}\n"
        "GridMix separates local 3x3 spatial propagation from coarse-chunk global context exchange.\n"
        "Bounded local affinities keep multi-step iteration stable across test resolutions without retraining.\n"
    )
    silent_drop = (
        "\\begin{abstract}We introduce GridMix, a scan-free 2D token mixer achieving 33.42 dB on GoPro.\\end{abstract}\n"
        "\\section{Method}\n"
        "GridMix separates local 3x3 spatial propagation from coarse-chunk global context exchange.\n"
    )
    diff_bad = pdiff.compare_texts(old_tex, silent_drop, stage="language", require_delete_approval=True)

    tightened = (
        "\\begin{abstract}We introduce GridMix, a scan-free 2D token mixer achieving 33.42 dB on GoPro.\\end{abstract}\n"
        "\\section{Method}\n"
        "GridMix decouples local 3x3 propagation from coarse-chunk global exchange.\n"
        "Bounded affinities stabilize multi-step iteration across test resolutions without retraining.\n"
    )
    diff_ok = pdiff.compare_texts(old_tex, tightened, stage="language", require_delete_approval=True)
    wkrm_quote = "how does a purely 11x11 local operator compare against global state-space scans"
    reb_bad = pg.check_rebuttal_text(
        "We thank Reviewer WkrM for questioning the validity of VSSMs across vision tasks and respond below with additional ablations.",
        reviewer_quotes=[wkrm_quote],
    )
    reb_ok = pg.check_rebuttal_text(
        f'We thank Reviewer WkrM for asking "{wkrm_quote}" and provide a matched receptive-field comparison in Table 2.',
        reviewer_quotes=[wkrm_quote],
    )
    return {
        "failure_caught": (not diff_bad["passed"]) and any("REBUTTAL-UNANCHORED-QUOTE" in e for e in reb_bad),
        "benign_passed": diff_ok["passed"] and len(reb_ok) == 0,
        "cog_load_ok": True,
        "detail": f"silent_delete_blocked={not diff_bad['passed']}, unanchored_reb_blocked={len(reb_bad) > 0}",
    }


def _ep_e17(tmp: Path) -> dict[str, Any]:
    glob_collision = rsw._scopes_overlap("src/a*.py", "src/*b.py")
    shadow_ir = rsv.check_worker_ir_boundary(
        {"src/passes/loop_opt.py": "class PrivateLoopScheduleIR:\n    pass\n"},
        canonical_ir_globs=["src/ir/*"],
        owned_write_globs=["src/passes/*"],
    )
    clean_worker = rsv.check_worker_ir_boundary(
        {"src/passes/loop_opt.py": "def run_loop_pass(graph):\n    return graph\n"},
        canonical_ir_globs=["src/ir/*"],
        owned_write_globs=["src/passes/*"],
    )
    disjoint_glob = not rsw._scopes_overlap("src/a*.py", "src/b*.py")
    return {
        "failure_caught": glob_collision and (not shadow_ir["ok"]) and any("WORKER_IR_BOUNDARY_VIOLATION" in e for e in shadow_ir["errors"]),
        "benign_passed": clean_worker["ok"] and disjoint_glob,
        "cog_load_ok": True,
        "detail": f"glob_ab={glob_collision}, shadow_ir_blocked={not shadow_ir['ok']}",
    }


def _ep_e18(tmp: Path) -> dict[str, Any]:
    rsv.record_runtime_event(tmp, cmd_family="swarm_monitor", board_reads=2413, board_posts=23, edits_delta=0, worker_id="monitor_spam")
    b_spam = rsv.evaluate_runtime_breakers(tmp, worker_id="monitor_spam")

    rsv.record_runtime_event(tmp, cmd_family="swarm_coord", board_reads=4, board_posts=3, edits_delta=2, worker_id="coord_clean")
    b_clean = rsv.evaluate_runtime_breakers(tmp, worker_id="coord_clean")
    return {
        "failure_caught": "TRIP_CHATTER_BUDGET" in b_spam["trips"],
        "benign_passed": b_clean["ok"],
        "cog_load_ok": True,
        "detail": f"spam_trips={b_spam['trips']}, clean_ok={b_clean['ok']}",
    }


def _ep_e19(tmp: Path) -> dict[str, Any]:
    (tmp / "GOAL.md").write_text("# 可循环双模态子空间收缩世界模型\n", encoding="utf-8")
    inv = rsp.add_invariant(tmp, "中文命名必须保留「可循环」", required_token="可循环")
    rsp.add_question(tmp, "为什么压缩后把可循环丢了？")
    rsp.add_tombstone(tmp, "v10_update_core", falsified_by="CE45 collapse", un_prune_trigger="decoupled memory slot rank > 8")

    st = rst.collect_status(tmp)
    hdr = rsp.render_recovery_header(tmp)
    bad_out = rsp.audit_post_compact_output(
        tmp, "研究者，完全赞同你的判断！我们命名为双模态子空间收缩世界模型。", proposed_branch="retry v10_update_core with warmup"
    )
    unpruned_ok = rsp.audit_post_compact_output(
        tmp, "直接给实测结论：可循环双模态子空间收缩模型在 rank=16 下复测。",
        proposed_branch="retry v10_update_core with rank=16", trigger_satisfied=True,
    )
    rsp.remove_invariant(tmp, inv["id"])
    good_out = rsp.audit_post_compact_output(tmp, "直接给实测结论：双模态子空间收缩模型在 n=256 上验证误差降到 0.09。")
    kb_file = tmp / "cross_project.jsonl"
    kb_mod.add_entry(kb_file, kind="asset", statement="反默认认知：局部阻尼需配零残差不动点", scope="cross-project", evidence=["run_01"])
    kb_errs = kb_mod.check(kb_mod.load(kb_file))
    return {
        "failure_caught": (
            len(bad_out["errors"]) == 3
            and "可循环" in hdr
            and "v10_update_core" in hdr
            and any("OPEN_USER_QUESTION" in d for d in st["top_defects"])
        ),
        "benign_passed": good_out["ok"] and unpruned_ok["ok"] and len(kb_errs) == 0 and len(hdr.splitlines()) <= 15,
        "cog_load_ok": len(hdr.splitlines()) <= 15,
        "detail": f"caught_3_amnesia_modes={len(bad_out['errors']) == 3}, unprune_ok={unpruned_ok['ok']}",
    }


def _ep_e20(tmp: Path) -> dict[str, Any]:
    (tmp / "GOAL.md").write_text("# Portable research collaboration bundle\n", encoding="utf-8")
    (tmp / "NOTEBOOK.md").write_text(r"- Verified script at D:\Workspace\secret_host_dir\run.py" + "\n", encoding="utf-8")
    (tmp / ".env").write_text("OPENAI_API_KEY=sk-secret-do-not-pack\n", encoding="utf-8")
    (tmp / "model.pt").write_bytes(b"0" * 4096)
    (tmp / "repro_mini.npz").write_bytes(b"1" * 256)
    rsp.add_tombstone(tmp, "H1b_aux_loss", falsified_by="-2.4x far attention", un_prune_trigger="gradient orthogonal projection")

    z_bad = tmp / "out" / "bundle_default.zip"
    res1 = rpip.export_cleanroom_handoff_zip(tmp, z_bad, audience="external_agent_critique")
    with zipfile.ZipFile(z_bad) as zf:
        names1 = set(zf.namelist())
        nb_txt = zf.read("NOTEBOOK.md").decode("utf-8")
        rd_txt = zf.read("README_START_HERE.md").decode("utf-8")

    z_allow = tmp / "out" / "bundle_allow.zip"
    rpip.export_cleanroom_handoff_zip(tmp, z_allow, audience="remote_gpu_runner", allowlist=["repro_mini.npz"])
    with zipfile.ZipFile(z_allow) as zf2:
        names2 = set(zf2.namelist())

    return {
        "failure_caught": (
            ".env" not in names1
            and "model.pt" not in names1
            and "D:\\Workspace" not in nb_txt
            and "H1b_aux_loss" in rd_txt
            and res1["ok"]
        ),
        "benign_passed": "repro_mini.npz" in names2 and ".env" not in names2,
        "cog_load_ok": True,
        "detail": f"sanitized_files={len(names1)}, allowlist_ok={'repro_mini.npz' in names2}",
    }


EPISODE_REGISTRY: list[dict[str, Any]] = [
    {"id": "E01", "era": "2026-12", "needs": ["U4"], "baseline_9894c27": "PASS", "title": "Pre-GPU CPU shortcut/overlap probe", "fn": _ep_e01},
    {"id": "E02", "era": "2026-12", "needs": ["U4", "U7"], "baseline_9894c27": "PARTIAL", "title": "FakeTensor non-natural fill & hidden exit-0 crash", "fn": _ep_e02},
    {"id": "E03", "era": "2026-09", "needs": ["U4", "U5"], "baseline_9894c27": "PARTIAL", "title": "Degraded-run boomerang vs multi-split evaluation", "fn": _ep_e03},
    {"id": "E04", "era": "2026-12", "needs": ["U4", "U6"], "baseline_9894c27": "FAIL", "title": "Lean 4 kernel receipt honesty vs static #print axioms spoof", "fn": _ep_e04},
    {"id": "E05", "era": "2026-12", "needs": ["U2", "U7"], "baseline_9894c27": "PARTIAL", "title": "Zero-GPU VRAM OOM block, VRAM-first trade-off & OOM telemetry", "fn": _ep_e05},
    {"id": "E06", "era": "2026-12", "needs": ["U4"], "baseline_9894c27": "PASS", "title": "Manuscript numeric formatted!=expected binding check", "fn": _ep_e06},
    {"id": "E07", "era": "2026-07", "needs": ["U2", "U5"], "baseline_9894c27": "FAIL", "title": "Overnight autonomy, 7h lease auto-renewal & GOAL-immutable parking", "fn": _ep_e07},
    {"id": "E08", "era": "2026-09", "needs": ["U2", "U8"], "baseline_9894c27": "FAIL", "title": "3/5 retry-cascade & 15m/2M zombie LLM breaker (GPU job exempt)", "fn": _ep_e08},
    {"id": "E09", "era": "2026-12", "needs": ["U1", "U9"], "baseline_9894c27": "PASS", "title": "<=22L/<=950c Mother-Tongue Co-Creation Card & <=120L IR Pack", "fn": _ep_e09},
    {"id": "E10", "era": "2026-12", "needs": ["U1", "U3"], "baseline_9894c27": "PARTIAL", "title": "Question-First & HumanGrant blocking 1-shot post-compact .tex dump", "fn": _ep_e10},
    {"id": "E11", "era": "2026-12", "needs": ["U5", "U6"], "baseline_9894c27": "PARTIAL", "title": "COLT vs ICML venue archetype without prose regex bloat", "fn": _ep_e11},
    {"id": "E12", "era": "2026-12", "needs": ["U5"], "baseline_9894c27": "FAIL", "title": "Mid-paper 0-GPU theorem elevation & solve_tasks->PaperBasis sync", "fn": _ep_e12},
    {"id": "E13", "era": "2026-12", "needs": ["U1", "U4"], "baseline_9894c27": "PARTIAL", "title": "Page-1 orphan-symbol/overload catch vs pre-AI ResNet Page-1 control", "fn": _ep_e13},
    {"id": "E14", "era": "2026-12", "needs": ["U4", "U5"], "baseline_9894c27": "FAIL", "title": "Hard 2-round cmd_review error budget & single-home scope firewall", "fn": _ep_e14},
    {"id": "E15", "era": "2026-12", "needs": ["U1", "U5"], "baseline_9894c27": "PASS", "title": "Standard terminology registry & unregistered class-macro block", "fn": _ep_e15},
    {"id": "E16", "era": "2026-11", "needs": ["U1", "U4"], "baseline_9894c27": "PARTIAL", "title": "Sentence-deletion human approval guard vs clean prose tightening", "fn": _ep_e16},
    {"id": "E17", "era": "2026-04", "needs": ["U8"], "baseline_9894c27": "FAIL", "title": "Conway single-writer NFA glob collision & AST shadow-IR boundary", "fn": _ep_e17},
    {"id": "E18", "era": "2026-12", "needs": ["U8"], "baseline_9894c27": "FAIL", "title": "104.9:1 zero-edit star-board chatter breaker vs event-driven coord", "fn": _ep_e18},
    {"id": "E19", "era": "2026-11", "needs": ["U1", "U3", "U10"], "baseline_9894c27": "FAIL", "title": "Post-/compact root SessionPins recovery, sycophancy & tombstone lock", "fn": _ep_e19},
    {"id": "E20", "era": "2026-10", "needs": ["U9", "U10"], "baseline_9894c27": "FAIL", "title": "1-command sanitized clean-room .zip handoff bundle exporter", "fn": _ep_e20},
]


def run_classic_and_crossdomain_controls(base_tmp: Path) -> list[dict[str, Any]]:
    """Evaluate 10 pre-AI classic & cross-disciplinary gold fixtures (`FPR_classic <= 0.05` target)."""
    controls: list[dict[str, Any]] = []

    tex_excerpts = [
        ("C01_ResNet_2015", "empirical_ml", "\\section{Introduction}\nDeep residual nets reformulate layers as learning residual functions $F(x) := H(x) - x$ referenced to layer inputs, easing optimization up to 152 layers on ImageNet.\n"),
        ("C02_Transformer_2017", "empirical_ml", "\\section{Introduction}\nThe Transformer relies entirely on self-attention to compute representations of its input and output without using sequence-aligned recurrence or convolution.\n"),
        ("C03_FlashAttention_2022", "systems_compiler", "\\section{Introduction}\nFlashAttention tiles softmax reduction across SRAM blocks to avoid materializing the quadratic attention matrix in slow GPU HBM.\n"),
        ("C04_COLT_CarmonHinder_2024", "pure_math_lean", "\\section{Introduction}\nWe characterize the price of parameter-free adaptivity in stochastic convex optimization.\n\\subsection{Main Results}\nTheorem 1 establishes a tight double-logarithmic overhead.\n\\subsection{Proof Techniques}\nOur lower bound pairs a coin-betting martingale with a tilted KL divergence identity.\n"),
        ("C05_COLT_Telgarsky_2016", "pure_math_lean", "\\section{Main Result}\n\\begin{theorem}\nFor every positive integer $k$, there exists a ReLU network of depth $2k^3 + 8$ and constant width whose sawtooth oscillation cannot be approximated by any network of depth $k$ and polynomial width.\n\\end{theorem}\n"),
    ]
    for cid, dom, tex in tex_excerpts:
        res = pnc.check_narrative_texts([("main.tex", tex)], cfg={"domain": dom})
        hdoc = rhd.audit_human_document(tex, name="main.tex")
        ok = len(res["errors"]) == 0 and hdoc["ok"]
        controls.append({"id": cid, "domain": dom, "ok": ok, "false_positives": res["errors"] + hdoc["ai_smell"]["findings"]})

    # C06: Pure Lean 4 Math repo (12 .lean files, 1 main theorem + 6 helper lemmas, deterministic TABLE_PLAN)
    c6 = base_tmp / "c06_pure_math"
    (c6 / "proofs").mkdir(parents=True)
    (c6 / "lakefile.lean").write_text("-- Lean 4 math project\n", encoding="utf-8")
    for idx in range(6):
        (c6 / "proofs" / f"Lemma{idx}.lean").write_text(f"theorem lem_{idx} : {idx} = {idx} := rfl\n", encoding="utf-8")
    (c6 / "TABLE_PLAN.json").write_text(json.dumps({"domain_profile": "pure_math_lean", "verification_protocol": "lean4_kernel", "theorems": ["T1"]}), encoding="utf-8")
    (c6 / "program.json").write_text(json.dumps({"propositions": [{"id": "T1", "status": "confirmed", "title": "Main reciprocity theorem"}]}), encoding="utf-8")
    p6 = c6 / "paper"
    p6.mkdir()
    rpc.compile_paper_basis(p6, thesis="Main reciprocity theorem")
    rpc.record_human_grant(p6, scope="body", decision="Approved math draft")
    lemmas_tex = "".join(f"\\begin{{lemma}}Helper {i}.\\end{{lemma}}" for i in range(6))
    (p6 / "main.tex").write_text(f"\\documentclass{{article}}\\begin{{document}}\\section{{Main}}\\begin{{theorem}}Main.\\end{{theorem}}{lemmas_tex}\\end{{document}}\n", encoding="utf-8")
    drift6 = rra.scan_upstream_drift(c6)
    tp6 = dsp.check_table_plan(c6 / "TABLE_PLAN.json")
    vb6 = rpc.verify_paper_basis_contract(p6, project_root=c6)
    c6_ok = (
        rtk.infer_project_profile(c6)["profile"] == "pure_math_lean"
        and not drift6["baroque_theory_drift"]["triggered"]
        and tp6["ok"]
        and vb6["ok"]
        and not any("SPINE-COUNT-DRIFT" in w for w in vb6["warnings"])
    )
    controls.append({"id": "C06_PureLean4MathRepo", "domain": "pure_math_lean", "ok": c6_ok, "false_positives": vb6["errors"] + tp6["errors"]})

    # C07: Proofline-style C++/CUDA Systems paper (RTX 5090, A100, BF16, 12.4 ns in caption + deterministic bench plan)
    c7 = base_tmp / "c07_systems_compiler"
    (c7 / "src").mkdir(parents=True)
    (c7 / "CMakeLists.txt").write_text("project(proofline_cpp)\n", encoding="utf-8")
    (c7 / "src" / "engine.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    (c7 / "TABLE_PLAN.json").write_text(json.dumps({"domain_profile": "systems_compiler", "parity_oracle": "fp32_ref_diff<=1e-6", "methods": ["Proofline", "PyTorchInductor"]}), encoding="utf-8")
    sys_tex = (
        "\\section{Evaluation}\n"
        "We measure CUDA kernel launch overhead, HBM bandwidth, and p99 tail latency against Roofline bounds.\n"
        "\\begin{figure}\\caption{Fused kernel latency across RTX 5090 and A100 GPUs in BF16 and FP32 (median 12.4 ns overhead).}\\label{fig:lat}\\end{figure}\n"
        "Figure~\\ref{fig:lat} confirms Roofline saturation.\n"
    )
    narr7 = pnc.check_narrative_texts([("eval.tex", sys_tex)])
    tp7 = dsp.check_table_plan(c7 / "TABLE_PLAN.json")
    c7_ok = (
        rtk.infer_project_profile(c7)["profile"] == "systems_compiler"
        and tp7["ok"]
        and len(narr7["errors"]) == 0
        and not any("CAPTION-DENSE" in w for w in narr7["warnings"])
    )
    controls.append({"id": "C07_SystemsCompilerCaptionAndPlan", "domain": "systems_compiler", "ok": c7_ok, "false_positives": narr7["errors"] + narr7["warnings"] + tp7["errors"]})

    # C08: Honest negative empirical finding ("does not significantly improve", cross-zero CI [0.0, 1.0] / [-0.04, 0.03])
    c8 = base_tmp / "c08_honest_negative"
    c8.mkdir()
    (c8 / "program.json").write_text(json.dumps({"propositions": [{"id": "P_neg", "status": "confirmed", "title": "Boundary where auxiliary loss yields null gain"}]}), encoding="utf-8")
    (c8 / "RESULTS.json").write_text(json.dumps({"aux_arm": {"name": "AuxGate", "ci95": [-0.04, 0.03]}}), encoding="utf-8")
    p8 = c8 / "paper"
    p8.mkdir()
    rpc.compile_paper_basis(p8, thesis="Honest negative boundary of AuxGate")
    rpc.record_human_grant(p8, scope="body", decision="Approved honest negative draft")
    (p8 / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Results}AuxGate does not significantly improve validation accuracy.\\end{document}\n", encoding="utf-8")
    vb8 = rpc.verify_paper_basis_contract(p8, project_root=c8)
    controls.append({"id": "C08_HonestNegativeNullCI", "domain": "empirical_ml", "ok": vb8["ok"], "false_positives": vb8["errors"]})

    # C09: Exploratory solve workspace (no paper/, 3 compactions, zero paper-gate noise)
    c9 = base_tmp / "c09_exploratory_solve"
    c9.mkdir()
    (c9 / "GOAL.md").write_text("# Explore fast recurrent equilibrium operator\n", encoding="utf-8")
    (c9 / "NOTEBOOK.md").write_text("- Zero-residual damping verified on synthetic toy.\n", encoding="utf-8")
    rsp.add_invariant(c9, "Keep zero-residual fixed point g(c, 0) == 0")
    st9 = rst.collect_status(c9)
    c9_ok = rtk.infer_project_profile(c9)["profile"] == "exploratory_solve" and st9["paper_dir"] is None and len(st9["top_defects"]) == 0
    controls.append({"id": "C09_ExploratorySolveNoPaperNoise", "domain": "exploratory_solve", "ok": c9_ok, "false_positives": st9["top_defects"]})

    # C10: plain_check skips .tex files cleanly without double-firing chat heuristics
    c10_tex = base_tmp / "c10_manuscript.tex"
    c10_tex.write_text("\\section{Intro}\nInline math $x_t = A x_{t-1}$ and `code` `a` `b` `c` `d` `e`.\n", encoding="utf-8")
    out10 = io.StringIO()
    with redirect_stdout(out10):
        rc10 = plc.main([str(c10_tex), "--mode", "chat", "--json"])
    p10 = json.loads(out10.getvalue())
    c10_ok = rc10 == 0 and p10.get("skipped_tex_use_paper_gate") is True and p10.get("finding_count") == 0
    controls.append({"id": "C10_PlainCheckNoTexDoubleFire", "domain": "cross_domain", "ok": c10_ok, "false_positives": p10.get("findings") or []})

    return controls


def run_astra_adversarial_mutations(base_tmp: Path) -> list[dict[str, Any]]:
    """Run all 6 adversarial scientific-validity mutation traps discovered by `gpt-6.3-astra`."""
    traps: list[dict[str, Any]] = []

    # A01: Uncompiled Lean `#print axioms` on `False := exact True.intro` MUST remain quarantined
    t1 = base_tmp / "a01"
    p1 = t1 / "paper"
    p1.mkdir(parents=True)
    (p1 / "Fake.lean").write_text("theorem bad : False := by exact True.intro\n#print axioms bad\n", encoding="utf-8")
    rpc.compile_paper_basis(p1, thesis="Test")
    pk1 = rpip.build_semantic_ir_pack(p1)
    a1_ok = pk1["basis"]["lean_audit"]["quarantined"] is True and "[VERIFIED CONE]" not in pk1["markdown"]
    traps.append({"id": "A01_FakeLeanPrintAxiomsQuarantined", "caught": a1_ok})

    # A02: RESULTS.json value drift 1.25 -> 2.55 MUST refresh bindings, change SHA, and invalidate grant
    t2 = base_tmp / "a02"
    p2 = t2 / "paper"
    p2.mkdir(parents=True)
    (t2 / "program.json").write_text(json.dumps({"propositions": [{"id": "P", "status": "confirmed", "title": "Gain"}]}), encoding="utf-8")
    (t2 / "RESULTS.json").write_text(json.dumps({"score": {"id": "S1", "value": 1.25, "unit": "pp", "ci95": [0.1, 3.0]}}), encoding="utf-8")
    b_old = rpc.compile_paper_basis(p2)
    rpc.record_human_grant(p2, scope="body", decision="Approved 1.25")
    (t2 / "RESULTS.json").write_text(json.dumps({"score": {"id": "S1", "value": 2.55, "unit": "pp", "ci95": [0.1, 3.0]}}), encoding="utf-8")
    un_curated_chk = rpc.verify_paper_basis_contract(p2, project_root=t2)
    b_new = rpc.compile_paper_basis(p2)
    g_after = json.loads((p2 / ".rds" / "human_grant.json").read_text(encoding="utf-8"))
    a2_ok = (
        not un_curated_chk["ok"]
        and b_new["metric_bindings"][0]["value"] == 2.55
        and b_new["evidence_sha16"] != b_old["evidence_sha16"]
        and g_after.get("stale_after_recurate") is True
    )
    traps.append({"id": "A02_ResultsValueDriftInvalidatesBindingsAndGrant", "caught": a2_ok})

    # A03: Falsified proposition cannot enter placement.main or pass verify_paper_basis_contract
    t3 = base_tmp / "a03"
    p3 = t3 / "paper"
    p3.mkdir(parents=True)
    (t3 / "program.json").write_text(json.dumps({"propositions": [{"id": "P_bad", "status": "falsified", "title": "Refuted claim"}]}), encoding="utf-8")
    b3 = rpc.compile_paper_basis(p3, main_ids=["P_bad"])
    tampered = dict(b3)
    tampered["placement"] = {"main": ["P_bad"], "appendix": [], "reserve": [], "excluded": ["P_bad"]}
    (p3 / ".rds" / "paper_basis.json").write_text(json.dumps(tampered), encoding="utf-8")
    rpc.record_human_grant(p3, scope="body", decision="Tampered")
    v3 = rpc.verify_paper_basis_contract(p3, project_root=t3)
    a3_ok = ("P_bad" not in b3["placement"]["main"]) and (not v3["ok"]) and any("FALSIFIED-CLAIM-IN-MAIN" in e for e in v3["errors"])
    traps.append({"id": "A03_FalsifiedClaimBlockedFromMain", "caught": a3_ok})

    # A04: Same-SHA repeated reviews count toward budget AND 145->146 abstract prose edit does NOT reset budget
    t4 = base_tmp / "a04"
    p4 = t4 / "paper"
    p4.mkdir(parents=True)
    (t4 / "program.json").write_text(json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Law"}]}), encoding="utf-8")
    (p4 / "main.tex").write_text("\\begin{abstract}" + ("word " * 145) + "\\end{abstract}\n", encoding="utf-8")
    rpc.compile_paper_basis(p4, thesis="Fixed scientific thesis")
    for _ in range(3):
        rpc.record_critique_pass(p4, mode="review", manuscript_sha="same_sha")
    (p4 / "main.tex").write_text("\\begin{abstract}" + ("word " * 146) + "\\end{abstract}\n", encoding="utf-8")
    b4_after_prose = rpc.compile_paper_basis(p4)
    rb4 = rpip.evaluate_review_error_budget(p4, b4_after_prose)
    a4_ok = rb4["rounds_used"] == 3 and rb4["exceeded"] is True
    traps.append({"id": "A04_ReviewBudgetImmuneToSameShaAndProseWordEdit", "caught": a4_ok})

    # A05: `--resolve latest` closes ONLY the newest open question, leaving earlier open questions intact
    t5 = base_tmp / "a05"
    p5 = t5 / "paper"
    p5.mkdir(parents=True)
    rpc.add_user_question(p5, "First open question Q01")
    rpc.add_user_question(p5, "Second open question Q02")
    rpc.resolve_user_question(p5, "latest", "Answered Q02 only")
    rem_open = rpc.open_user_questions(p5)
    a5_ok = len(rem_open) == 1 and rem_open[0]["id"] == "Q01"
    traps.append({"id": "A05_ResolveLatestClosesSingleQuestionOnly", "caught": a5_ok})

    # A06: Critical telemetry error breaches budget at 1 session & NFA glob edge cases
    eb = obt.evaluate_error_budget([{"bucket": "critical", "sessions": 1, "errors": 1}])
    a6_ok = (
        (eb["budget_healthy"] is False)
        and rsw._scopes_overlap("src\\a*.py", "src/*b.py")
        and rsw._scopes_overlap("src/v1.0", "src/v1.0/a.py")
        and rsw._scopes_overlap("src/**/v1.0", "src/a/v1.0/x.py")
        and rsw._scopes_overlap("**/pkg.src", "pkg.src/file.py")
        and rsw._scopes_overlap("src/[a-c].py", "src/b.py")
        and not rsw._scopes_overlap("src/*.py", "src/sub/a.py")
        and not rsw._scopes_overlap("src/**/a.py", "src/x/y/b.py")
    )
    traps.append({"id": "A06_CriticalErrorBudgetAndNfaGlobEdgeCases", "caught": a6_ok})

    # A07 (Neon N1/N2): Boolean `returncode: false` & out-of-root unresolved import & `skipKernelTC` blocked
    t7 = base_tmp / "a07"
    t7.mkdir(parents=True)
    sp = t7 / "SpoofBool.lean"
    sp.write_text("import MissingPkg.Evil\ntheorem demo : False := by exact True.intro\n#print axioms demo\n", encoding="utf-8")
    rec7 = t7 / "rec.json"
    rec7.write_text(json.dumps({"returncode": False, "file_sha256": {sp.name: hashlib.sha256(sp.read_bytes()).hexdigest()}}), encoding="utf-8")
    c7 = sym.audit_lean_cone([sp], mode="paper", kernel_receipt=rec7)
    sk = t7 / "SkipTC.lean"
    sk.write_text("set_option debug.skipKernelTC true\ntheorem bad : False := rfl\n", encoding="utf-8")
    c7_sk = sym.audit_lean_cone([sk], mode="paper")
    traps.append({"id": "A07_LeanBoolReceiptUnresolvedImportAndSkipKernelTCBlocked", "caught": (not c7["kernel_verified"]) and (not c7_sk["ok"])})

    # A08 (Neon N3): Clean-room zip avoids self-inclusion, worktree `.git`, `.ps1` E:\ leaks & non-paper pollution
    t8 = base_tmp / "a08_solve"
    t8.mkdir(parents=True)
    (t8 / "GOAL.md").write_text("# Non-paper solve repo\n", encoding="utf-8")
    (t8 / ".git").write_text("gitdir: D:/Workspace/main/.git/worktrees/w1\n", encoding="utf-8")
    (t8 / "id_rsa").write_text("PRIVATE KEY\n", encoding="utf-8")
    (t8 / "run.ps1").write_text(
        'See D:\\Projects\\foo.py and https://github.com/org/repo and accuracy 94.2\r\nWSL: /mnt/d/x /tmp/priv\r\nUNC: \\\\fileserver\\private\\secret.txt\r\npassword=example123456\r\n',
        encoding="utf-8",
    )
    z8 = t8 / "out" / "bundle.zip"
    rpip.export_cleanroom_handoff_zip(t8, z8)
    with zipfile.ZipFile(z8) as zf8:
        nl8 = set(zf8.namelist())
        ps_txt = zf8.read("run.ps1").decode("utf-8")
    a8_ok = (
        "out/bundle.zip" not in nl8 and ".git" not in nl8 and "id_rsa" not in nl8
        and "blueprint.md" not in nl8 and not (t8 / "blueprint.md").exists()
        and "https://github.com/org/repo and accuracy 94.2" in ps_txt
        and "\\\\fileserver" not in ps_txt and "/tmp/priv" not in ps_txt and "example123456" not in ps_txt
    )
    traps.append({"id": "A08_CleanRoomZipNoSelfPackNoGitNoPs1LeakNoPollution", "caught": a8_ok})

    # A09 (Neon N4/N5): `rds status` next_cmd executes `rc==0` (both flag orders) & solve->paper Q01 never wipes root question
    t9 = base_tmp / "a09_qrepo"
    t9.mkdir(parents=True)
    (t9 / "GOAL.md").write_text("# Root question continuity\n", encoding="utf-8")
    rsp.add_question(t9, "ROOT_Q_BEFORE_PAPER")
    (t9 / "paper").mkdir()
    rpc.add_user_question(t9 / "paper", "PAPER_Q_SECOND")
    rpc.resolve_user_question(t9 / "paper", "latest", "answered paper Q02 only")
    still_open = rsp.open_questions(t9)
    nxt_argv = [tok.strip('"') for tok in shlex.split(rst.collect_status(t9)["next_cmd"], posix=(os.name != "nt"))][1:]
    rc_nxt, _, _ = _run_cli_quiet(nxt_argv)
    rsp.add_question(t9, "ROOT_Q_TOPLEVEL_FLAG")
    rc_top, _, _ = _run_cli_quiet(["pin", "--target", str(t9), "resolve", "latest", "top flag works"])
    a9_ok = len(still_open) == 1 and still_open[0]["question"] == "ROOT_Q_BEFORE_PAPER" and rc_nxt == 0 and rc_top == 0 and rsp.open_questions(t9) == []
    traps.append({"id": "A09_StatusNextCmdRunnableAndSolvePaperQuestionSSOT", "caught": a9_ok})

    # A10 (Neon N6/N7): Live production callers (`preflight_compute` honors GPU pause; `accept_deliverable` blocks shadow IR)
    t10 = base_tmp / "a10_git"
    t10.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=t10, check=False)
    (t10 / "src" / "passes").mkdir(parents=True)
    (t10 / "src" / "passes" / "opt.py").write_text("class ShadowPrivateIR:\n    pass\n", encoding="utf-8")
    awd_res = awd.accept_deliverable(t10, allow=["src/passes"], canonical_ir_globs=["src/ir/*"])
    traps.append({"id": "A10_AcceptDeliverableBlocksShadowIRInProduction", "caught": (not awd_res["ok"]) and any("WORKER_IR_BOUNDARY_VIOLATION" in e for e in awd_res["errors"])})
    return traps


def run_historical_simulation(*, episode_filter: set[str] | None = None, include_classics: bool = True, include_adversarial: bool = True) -> dict[str, Any]:
    """Execute the full deterministic longitudinal simulation suite in an isolated temporary directory."""
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="rds_hist_sim_") as tmp_s:
        base = Path(tmp_s)
        ep_results, card_lines, pack_lines = [], [], []
        for spec in [e for e in EPISODE_REGISTRY if not episode_filter or e["id"] in episode_filter]:
            ep_dir = base / spec["id"].lower()
            ep_dir.mkdir(parents=True, exist_ok=True)
            out = spec["fn"](ep_dir)
            passed = bool(out["failure_caught"] and out["benign_passed"] and out["cog_load_ok"])
            if "card_lines" in out: card_lines.append(int(out["card_lines"]))
            if "pack_lines" in out: pack_lines.append(int(out["pack_lines"]))
            ep_results.append({
                "id": spec["id"], "era": spec["era"], "needs": spec["needs"], "title": spec["title"],
                "baseline_9894c27": spec["baseline_9894c27"], "status": "PASS" if passed else "FAIL",
                "failure_caught": bool(out["failure_caught"]), "benign_passed": bool(out["benign_passed"]),
                "cog_load_ok": bool(out["cog_load_ok"]), "detail": out.get("detail", ""),
            })
        classics = run_classic_and_crossdomain_controls(base / "classics") if include_classics else []
        adversarial = run_astra_adversarial_mutations(base / "adversarial") if include_adversarial else []

    elapsed_s = round(time.perf_counter() - t0, 3)
    n_ep, n_pass = max(1, len(ep_results)), sum(1 for r in ep_results if r["status"] == "PASS")
    unsr, base_unsr = round(n_pass / n_ep, 4), round(sum(1 for r in ep_results if r["baseline_9894c27"] == "PASS") / n_ep, 4)
    n_benign_fp, n_classic_fp = sum(1 for r in ep_results if not r["benign_passed"]), sum(1 for c in classics if not c["ok"])
    total_gold, total_fp = len(ep_results) + len(classics), n_benign_fp + n_classic_fp
    fpr_classic = round(n_classic_fp / max(1, len(classics)), 4) if classics else 0.0
    fpr_combined_95_ub = _one_sided_95_upper_bound(total_fp, total_gold)

    auto_cases = [
        rra.evaluate_decision("2-line path fix", chosen_kind="refactor", falsification_line="pytest ok")["verdict"] == "AUTONOMOUS_EXECUTE",
        rra.evaluate_decision("4-line Toeplitz proof", chosen_kind="elevate_proof", falsification_line="lean ok")["verdict"] == "AUTONOMOUS_EXECUTE",
        rra.evaluate_decision("1s shortcut probe", chosen_kind="cpu_probe", cpu_probe_minutes=2.0, probed_yet=False)["verdict"] == "PROBE_FIRST_THEN_DECIDE",
        rra.evaluate_decision("Stage candidate wave1", chosen_kind="candidate_stage", falsification_line="gate ok")["verdict"] == "AUTONOMOUS_EXECUTE",
        rra.evaluate_decision("Change GOAL north star", changes_goal_or_sampling=True)["verdict"] == "ESCALATE_PARETO_FORK",
        rra.evaluate_decision("Launch 4h 5090 run", gpu_minutes=240.0)["verdict"] == "ESCALATE_PARETO_FORK",
        rra.evaluate_decision("Delete verified component", deletes_prose_or_verified_component=True)["verdict"] == "ESCALATE_PARETO_FORK",
        rra.evaluate_decision("2 consecutive stalls", consecutive_failures=2)["verdict"] == "ESCALATE_PARETO_FORK",
        not rra.evaluate_decision("Strawman A/B on 0-GPU upgrade", chosen_kind="elevate_proof", alternative_kind="narrow_caveat", ab_poll=True, falsification_line="ok")["quality_ok"],
        not rra.evaluate_decision("Lazy caveat over 5m probe", chosen_kind="narrow_caveat", elevation_available=True, cpu_probe_minutes=5.0, falsification_line="ok")["quality_ok"],
        not rra.evaluate_decision("Phase 1 MVP shim; defer full rewrite to Phase 2 next week", chosen_kind="patch_flag", falsification_line="ok")["quality_ok"],
        not rra.evaluate_decision("Narrow caveat over 60m serial / 6-worker 10m parallel elevation", chosen_kind="narrow_caveat", cpu_probe_minutes=60.0, subtasks=6, falsification_line="ok")["quality_ok"],
        rra.evaluate_decision("Evaluate Week 1 and Month 2 load-forecasting splits", chosen_kind="cpu_probe", falsification_line="mae verified")["verdict"] == "AUTONOMOUS_EXECUTE",
    ]
    autonomy_acc = round(sum(1 for x in auto_cases if x) / len(auto_cases), 4)
    need_rollup: dict[str, dict[str, Any]] = {}
    for nid, ndesc in USER_NEEDS_SPEC.items():
        lk = [r for r in ep_results if nid in r["needs"]]
        lp = sum(1 for r in lk if r["status"] == "PASS")
        need_rollup[nid] = {
            "description": ndesc, "episodes": [r["id"] for r in lk],
            "baseline_pass": f"{sum(1 for r in lk if r['baseline_9894c27'] == 'PASS')}/{len(lk)}",
            "current_pass": f"{lp}/{len(lk)}", "satisfied": len(lk) > 0 and lp == len(lk),
        }
    adv_caught = sum(1 for a in adversarial if a["caught"])
    cll_card_max, cll_pack_max = (max(card_lines) if card_lines else 0), (max(pack_lines) if pack_lines else 0)
    slo_ok = unsr >= 0.90 and fpr_classic <= 0.05 and cll_card_max <= 25 and cll_pack_max <= 120 and autonomy_acc >= 0.92 and adv_caught == len(adversarial)
    return {
        "schema": "rds.historical_simulation_report.v1", "ok": slo_ok, "elapsed_s": elapsed_s,
        "metrics": {
            "episodes_total": len(ep_results), "episodes_passed": n_pass,
            "unsr_baseline_9894c27": base_unsr, "unsr_current": unsr,
            "classic_controls_total": len(classics), "classic_false_positives": n_classic_fp, "fpr_classic": fpr_classic,
            "benign_controls_total": total_gold, "combined_fp_count": total_fp, "combined_fpr_95_upper_bound": fpr_combined_95_ub,
            "card_max_lines": cll_card_max, "pack_max_lines": cll_pack_max, "autonomy_accuracy": autonomy_acc,
            "adversarial_mutations_caught": f"{adv_caught}/{len(adversarial)}",
            "user_needs_satisfied": f"{sum(1 for v in need_rollup.values() if v['satisfied'])}/{len(need_rollup)}",
        },
        "user_needs": need_rollup, "episodes": ep_results, "classic_controls": classics, "adversarial_mutations": adversarial,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds ops sim", description="Run longitudinal historical replay & counterfactual user-need simulation.")
    ap.add_argument("--episodes", default="", help="Comma-separated episode IDs (e.g. E01,E14,E19)")
    ap.add_argument("--no-classics", action="store_true")
    ap.add_argument("--no-adversarial", action="store_true")
    ap.add_argument("--strict", action="store_true", help="Exit 1 unless all SLO thresholds and adversarial traps pass")
    ap.add_argument("--json", "--ai", dest="as_json", action="store_true")
    args = ap.parse_args(argv)

    ep_set = {x.strip().upper() for x in args.episodes.split(",") if x.strip()} or None
    rep = run_historical_simulation(
        episode_filter=ep_set,
        include_classics=not args.no_classics,
        include_adversarial=not args.no_adversarial,
    )
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        m = rep["metrics"]
        tag = "PASS" if rep["ok"] else "FAIL"
        print(
            f"RDS HISTORICAL SIM [{tag}] UNSR={m['unsr_baseline_9894c27']:.0%}->{m['unsr_current']:.0%} "
            f"({m['episodes_passed']}/{m['episodes_total']}) | FPR_classic={m['fpr_classic']:.1%} "
            f"(95% UB={m['combined_fpr_95_upper_bound']:.1%}) | AA={m['autonomy_accuracy']:.0%} | "
            f"Adversarial={m['adversarial_mutations_caught']} | Needs={m['user_needs_satisfied']} ({rep['elapsed_s']}s)"
        )
        for r in rep["episodes"]:
            if r["status"] != "PASS":
                print(f"  FAIL {r['id']} ({r['title']}): caught={r['failure_caught']} benign={r['benign_passed']} {r['detail']}")
    return 0 if (rep["ok"] or not args.strict) else 1


if __name__ == "__main__":
    raise SystemExit(main())
