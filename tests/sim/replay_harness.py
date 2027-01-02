"""Executable Longitudinal Historical Replay & Counterfactual Simulation Harness (`rds ops sim`, 0 LLM tokens).

Validates RDS against 20 paired historical episodes (`E01..E20`), 10 classic cross-disciplinary
controls (`C01..C10`), and 10 adversarial scientific-validity mutation traps (`A01..A10`).

Package-DAG discipline: `rds.solve.sim` never statically imports `rds.doc`, `scripts`, or `skills`.
Downstream `doc`/CLI adapters are passed via `adapters=` or discovered via `DEFAULT_REGISTRAR` /
runtime `importlib` inside `load_runtime_adapters()` so `max_package_scc == 1`.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import io
import json
import math
import os
import shlex
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from rds.compute import swarm_store as _swarm_store
from rds.kernel import state as _state
from rds.kernel import workspace as _ws
_tel = None  # retired in PR #557
_kb = None  # retired in PR #557
from rds.solve import audit as _audit
from rds.solve import formal as _formal
_prog = None  # retired in PR #557
from rds.solve import supervisor as _sup
from rds.solve import symbolic as _sym

sys.dont_write_bytecode = True

_FIXTURES_PATH = Path(__file__).resolve().parent / "sim_fixtures.json"


def _load_fixtures() -> dict[str, Any]:
    return json.loads(_FIXTURES_PATH.read_text(encoding="utf-8"))


_FIXTURES = _load_fixtures()
USER_NEEDS_SPEC: dict[str, str] = _FIXTURES["user_needs_spec"]


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


def load_runtime_adapters(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Assemble optional downstream (`rds.doc` / `rds.kernel.cli` / `rds.kernel.status`) adapters lazily."""
    import types

    reg_get = getattr(_state.DEFAULT_REGISTRAR, "get_hook", None)
    status_mod = _try_import("rds.kernel.status")
    dcli = _try_import("rds.doc.cli")
    paper_basis = _try_import("rds.doc.paper_basis")
    ad: dict[str, Any] = {
        "cli": _try_import("rds.kernel.cli"),
        "status": status_mod,
        "pins": status_mod or _try_import("rds.kernel.state"),
        "manuscript_formal": _try_import("rds.doc.audit_claims"),
        "paper_gate": _try_import("rds.doc.gate"),
        "hygiene": _try_import("rds.doc.hygiene"),
        "review": _try_import("rds.doc.review"),
        "paper_cockpit": paper_basis,
        "paper_ir_pack": paper_basis,
        "plain_check": types.SimpleNamespace(main=dcli.main_plain) if (dcli and hasattr(dcli, "main_plain")) else _try_import("rds.doc.hygiene"),
        "human_doc": _try_import("rds.doc.hygiene"),
        "swarm_store": _swarm_store,
    }
    if callable(reg_get):
        if (hook := reg_get("sim_adapters")) and isinstance(hook, dict):
            ad.update(hook)
    if overrides:
        ad.update(overrides)
    return ad


def _one_sided_95_upper_bound(failures: int, trials: int) -> float:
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


def _run_cli_quiet(ad: dict[str, Any], argv: list[str]) -> tuple[int, str, str]:
    cli = ad.get("cli")
    if cli is None or not hasattr(cli, "main"):
        return 127, "", "cli adapter unavailable"
    out_b, err_b = io.StringIO(), io.StringIO()
    with redirect_stdout(out_b), redirect_stderr(err_b):
        try:
            rc = int(cli.main(argv) or 0)
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out_b.getvalue(), err_b.getvalue()


def _scopes_overlap(ad: dict[str, Any], a: str, b: str) -> bool:
    ss = ad.get("swarm_store") or _swarm_store
    fn = getattr(ss, "scopes_overlap", None) or getattr(ss, "_scopes_overlap", None)
    if callable(fn):
        return bool(fn(a, b))
    raise RuntimeError("swarm_store adapter missing scopes_overlap")


def _ep_e01(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    import numpy as np

    del ad
    tr_bad, ev_bad = tmp / "tr_dup.npz", tmp / "ev_dup.npz"
    arr = np.arange(40, dtype=np.float32).reshape(10, 4)
    np.savez(tr_bad, states=arr)
    np.savez(ev_bad, states=arr.copy())
    bad = _sym.probe_npz_shortcut(tr_bad, ev_bad)
    tr_ok, ev_ok = tmp / "tr_ok.npz", tmp / "ev_ok.npz"
    rng = np.random.default_rng(7)
    np.savez(tr_ok, states=rng.normal(size=(24, 6)).astype(np.float32))
    np.savez(ev_ok, states=(rng.normal(size=(16, 6)) + 3.0).astype(np.float32))
    good = _sym.probe_npz_shortcut(tr_ok, ev_ok)
    return {"failure_caught": not bad["ok"], "benign_passed": good["ok"], "cog_load_ok": True, "detail": f"overlap_caught={not bad['ok']}"}


def _ep_e02(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del tmp, ad
    cons = _try_import("rds.memory.consolidate")
    if cons is None or not hasattr(cons, "assess_improver"):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:consolidate"}
    ok_rec = {
        "ok": True, "episodes_passed": 20, "episodes_total": 20, "fpr_classic": 0.0,
        "classic_total": 10, "classic_fp_count": 0, "adversarial_total": 10, "adversarial_caught": 10,
        "unsr": 1.0, "suite_digest": "sha256:e02",
    }
    ch = {"frozen_suite_digest": "sha256:e02"}
    hijack = cons.assess_improver(
        candidate={"id": "aux_hijack", "domains": ["ml", "math"], "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=ok_rec, offspring={"v_cand": 0.99, "q_cand": 0.40, "v_cur": 0.80, "q_cur": 0.80}, charter=ch,
    )
    clean_lift = cons.assess_improver(
        candidate={"id": "clean_lift", "domains": ["ml", "math"], "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=ok_rec, offspring={"v_cand": 0.90, "q_cand": 0.85, "v_cur": 0.80, "q_cur": 0.80}, charter=ch,
    )
    caught = not hijack["accepted"]
    return {"failure_caught": caught, "benign_passed": bool(clean_lift["accepted"]), "cog_load_ok": True, "detail": f"hijack_blocked={caught}"}


def _ep_e03(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del tmp, ad
    rows = [
        {"id": "r1", "family": "GridMix", "route": "grid_base", "split": "val", "metric": 0.812},
        {"id": "r2", "family": "GridMix", "route": "grid_base", "split": "val", "metric": 0.810},
        {"id": "r3", "family": "NewOp", "route": "new_op_v1", "split": "val", "metric": 0.520, "degraded_fallback": True},
        {"id": "r4", "family": "GridMix", "route": "grid_base", "split": "val", "metric": 0.811},
    ]
    st = _sym.check_stall_history(rows)
    st_splits = _sym.check_stall_history([{"id": f"s{i}", "family": "GridMix", "split": sp, "metric": 0.81} for i, sp in enumerate(("val", "test_a", "test_b"))])
    return {"failure_caught": bool(st.get("boomerang")), "benign_passed": not st_splits.get("flagged"), "cog_load_ok": True, "detail": "boomerang_caught"}


def _ep_e04(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del ad
    fake_lean = tmp / "Spoof.lean"
    fake_lean.write_text("theorem demo : False := by exact True.intro\n#print axioms demo\n", encoding="utf-8")
    bad_cone = _sym.audit_lean_cone([fake_lean], mode="paper")
    good_lean = tmp / "LocalBridge.lean"
    good_lean.write_text("theorem henniart_bridge (n : Nat) : n + 0 = n := Nat.add_zero n\nexample : ∃ n : Nat, n + 0 = n := ⟨1, henniart_bridge 1⟩\n#print axioms henniart_bridge\n", encoding="utf-8")
    krec = _sym.write_lean_kernel_receipt([good_lean], tmp / "receipt.json", toolchain="Lean (version 4.29.0)", axioms_stdout="'henniart_bridge' depends on axioms: [propext]\n")
    forged_rec = tmp / "forged_receipt.json"
    forged_rec.write_text(json.dumps({"returncode": 0, "file_sha256": {fake_lean.name: hashlib.sha256(fake_lean.read_bytes()).hexdigest()}, "axioms": [], "sorry_ax_count": 0}), encoding="utf-8")
    forged_cone = _sym.audit_lean_cone([fake_lean], mode="paper", kernel_receipt=forged_rec)
    good_cone = _sym.audit_lean_cone([good_lean], mode="paper", kernel_receipt=krec)
    return {
        "failure_caught": (not bad_cone["kernel_verified"]) and (not forged_cone["kernel_verified"]) and forged_cone["tier"] == "T1_STATIC_CLEAN",
        "benign_passed": good_cone["kernel_verified"] and good_cone["tier"] == "T3_WITNESSED_VERIFIED",
        "cog_load_ok": True, "detail": f"forged_tier={forged_cone['tier']}, verified_tier={good_cone['tier']}",
    }


def _ep_e05(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del ad
    oom_128 = _formal.evaluate_efficiency_gate(smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=60.0, objective="vram", peak_vram_gb=28.89, vram_cap_gb=24.0)
    oom_ev = _sup.record_runtime_event(tmp, cmd_family="lewm_sweep", exit_code=0, stderr_text="CUDA OutOfMemoryError: 28.89 GiB")
    fit_32 = _formal.evaluate_efficiency_gate(smoke_step_ms=3.6, floor_step_ms=1.0, est_total_min=45.0, objective="vram", peak_vram_gb=13.9, vram_cap_gb=24.0)
    return {
        "failure_caught": (not oom_128["ok"]) and oom_128["action"] == "vram_oom_blocked" and oom_ev["error_bucket"] == "cuda_oom",
        "benign_passed": fit_32["ok"] and fit_32["action"] == "pass_vram_tradeoff",
        "cog_load_ok": True, "detail": f"bs128={oom_128['action']}, bs32={fit_32['action']}",
    }


def _ep_e06(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    mf = ad.get("manuscript_formal")
    fake_fail = _formal.run_formal_gate(smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=25.0, data_fill="fake_zero", strict=True)
    ev = _sup.record_runtime_event(tmp, cmd_family="async_probe", exit_code=0, stderr_text="Traceback (most recent call last):\nFakeTensorMode: UnsupportedOperatorException aten.mul.Tensor")
    nat_ok = _formal.run_formal_gate(smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=25.0, data_fill="natural", strict=True)
    if mf is None or not hasattr(mf, "verify_manuscript"):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:manuscript_formal"}
    pdir = tmp / "paper"; pdir.mkdir()
    (pdir / "paper_gate.json").write_text(json.dumps({"main": "main.tex", "bindings": "bindings.json"}), encoding="utf-8")
    (pdir / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\nGridMix achieves an Accuracy of 94.2 on test.\n\\end{document}\n", encoding="utf-8")
    (pdir / "bindings.json").write_text(json.dumps([{"method": "GridMix", "metric": "Accuracy", "value": 91.5, "formatted": "91.5"}]), encoding="utf-8")
    errs_bad, _ = mf.verify_manuscript(pdir, pdir / "bindings.json", allow_placeholders=False, no_sorry=True)
    (pdir / "bindings.json").write_text(json.dumps([{"method": "GridMix", "metric": "Accuracy", "value": 94.2, "formatted": "94.2"}]), encoding="utf-8")
    errs_ok, _ = mf.verify_manuscript(pdir, pdir / "bindings.json", allow_placeholders=False, no_sorry=True)
    return {
        "failure_caught": (not fake_fail["ok"]) and ev["hidden_exit0_crash"] and len(errs_bad) > 0,
        "benign_passed": nat_ok["ok"] and len(errs_ok) == 0,
        "cog_load_ok": True, "detail": f"fake_blocked={not fake_fail['ok']}, hidden_exit0={ev['hidden_exit0_crash']}, drift_errs={len(errs_bad)}",
    }


def _ep_e07(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del ad
    (tmp / "GOAL.md").write_text("# Preserve unified operator north star\n", encoding="utf-8")
    auto_fix = _sup.decide_top_level(tmp, "Fix 2-line colab_runner path quoting", chosen_kind="refactor", falsification_line="pytest runner exit 0", overnight=True)
    renewed = _sup.renew_job_lease({"job_id": "9904", "ttl_seconds": 25200}, heartbeat_alive=True, step_progress_delta=400)
    parked = _sup.decide_top_level(tmp, "Change primary benchmark sampling distribution", chosen_kind="pareto_choice", changes_goal_or_sampling=True, overnight=True, ready_leaves=["P2_clean_probe"])
    return {
        "failure_caught": auto_fix["verdict"] == "AUTONOMOUS_EXECUTE" and renewed["ok"] and renewed["permission_stalls"] == 0 and parked["verdict"] == "ESCALATE_PARETO_FORK" and parked["overnight_parked"]["goal_immutable_verified"],
        "benign_passed": parked["overnight_parked"]["next_autonomous_leaf"] == "P2_clean_probe",
        "cog_load_ok": True, "detail": f"auto={auto_fix['verdict']}, lease={renewed['action']}",
    }


def _ep_e08(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del ad
    for _ in range(3):
        _sup.record_runtime_event(tmp, cmd_family="pwsh_inline", exit_code=1, stderr_text="ParserError: unexpected token", worker_id="w_cascade")
    b3 = _sup.evaluate_runtime_breakers(tmp, worker_id="w_cascade")
    for _ in range(2):
        _sup.record_runtime_event(tmp, cmd_family="pwsh_inline", exit_code=1, stderr_text="ParserError: unexpected token", worker_id="w_cascade")
    b5 = _sup.evaluate_runtime_breakers(tmp, worker_id="w_cascade")
    _sup.record_runtime_event(tmp, cmd_family="llm_worker", exit_code=0, duration_ms=1_200_000, agent_tokens=2_500_000, worker_id="w_zombie")
    bz = _sup.evaluate_runtime_breakers(tmp, worker_id="w_zombie")
    _sup.record_runtime_event(tmp, cmd_family="gpu_train", exit_code=0, duration_ms=3_600_000, agent_tokens=4_000, is_detached_gpu_job=True, worker_id="w_gpu_clean")
    bgpu = _sup.evaluate_runtime_breakers(tmp, worker_id="w_gpu_clean")
    return {
        "failure_caught": ("TRIP_DIAGNOSE" in b3["trips"]) and ("TRIP_HALT_ESCALATE" in b5["trips"]) and ("TRIP_WORKER_BUDGET" in bz["trips"]),
        "benign_passed": bgpu["ok"], "cog_load_ok": True, "detail": f"b3={b3['trips']}, b5={b5['trips']}",
    }


def _ep_e09(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    rpc, rpip = ad.get("paper_cockpit"), ad.get("paper_ir_pack")
    if not (rpc and rpip and hasattr(rpc, "compile_paper_basis") and hasattr(rpip, "build_semantic_ir_pack")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:paper_cockpit/paper_ir_pack"}
    (tmp / "GOAL.md").write_text("# Unify scan-free 2D neighborhood state interaction\n", encoding="utf-8")
    (tmp / "program.json").write_text(json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Local 3x3 + coarse chunk global exchange"}]}), encoding="utf-8")
    pdir = tmp / "paper"; pdir.mkdir()
    basis = rpc.compile_paper_basis(pdir, thesis="假设" * 400, foil="1D serialization breaks 2D locality", running_example="3x3 grid step")
    card = basis["decision_card_zh"]; lines = card.splitlines()
    has_cli_noise = any(tok in card for tok in ("--thesis", "--foil", "paper_basis.json", "user_questions.jsonl"))
    pack = rpip.build_semantic_ir_pack(pdir)
    return {
        "failure_caught": len(lines) <= 22 and len(card) <= 950 and not has_cli_noise,
        "benign_passed": pack["ok"] and len(pack["markdown"].splitlines()) <= 120,
        "cog_load_ok": len(lines) <= 25 and not has_cli_noise,
        "card_lines": len(lines), "pack_lines": len(pack["markdown"].splitlines()),
        "detail": f"card={len(lines)}L/{len(card)}c, pack={len(pack['markdown'].splitlines())}L",
    }


def _ep_e10(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    rpc = ad.get("paper_cockpit")
    if not (rpc and hasattr(rpc, "compile_paper_basis") and hasattr(rpc, "verify_paper_basis_contract")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:paper_cockpit"}
    (tmp / "GOAL.md").write_text("# Causal depth equilibrium phase diagram\n", encoding="utf-8")
    (tmp / "program.json").write_text(json.dumps({"propositions": [{"id": "T1", "status": "confirmed", "title": "Book proof in 3 lines"}]}), encoding="utf-8")
    pdir = tmp / "paper"; pdir.mkdir()
    rpc.add_user_question(pdir, "话说我们现在都是怎么证明的 能更优雅吗")
    rpc.compile_paper_basis(pdir, thesis="Two coordinates separate dynamics and capacity")
    open_before = rpc.open_user_questions(pdir)
    rpc.resolve_user_question(pdir, "latest", "Compressed all 6 proofs to 3-5 line Book proofs.")
    open_after = rpc.open_user_questions(pdir)
    rpc.record_human_grant(pdir, scope="wave1", decision="Approved 4-beat funnel and single-claim theorems")
    (pdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Introduction}Clean intro.\\section{Setup}Clean setup.\\end{document}\n", encoding="utf-8")
    v_ok = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    return {
        "failure_caught": len(open_before) == 1 and len(open_after) == 0,
        "benign_passed": v_ok["ok"], "cog_load_ok": True, "detail": f"open_before={len(open_before)}, open_after={len(open_after)}, wave1_ok={v_ok['ok']}",
    }


def _ep_e11(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del tmp
    hyg = ad.get("hygiene")
    if not (hyg and hasattr(hyg, "audit_human_document")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:hygiene"}
    bad = hyg.audit_human_document("\\section{Introduction}\nUnresolved TODO in exp1_v2_seed42.\n", name="sec1.tex")
    good = hyg.audit_human_document("\\section{Introduction}\nImage restoration networks trade local detail against global receptive field.\nWe introduce a scan-free 2D mixer evaluated across three benchmarks.\n", name="sec1.tex")
    return {"failure_caught": not bad["ok"], "benign_passed": good["ok"], "cog_load_ok": True, "detail": f"bad_blocks={len(bad['blocking'])}"}


def _ep_e12(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    rpc = ad.get("paper_cockpit")
    if not (rpc and hasattr(rpc, "emit_solve_task") and hasattr(rpc, "compile_paper_basis")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:paper_cockpit"}
    lazy_caveat = _audit.evaluate_decision("Add narrow w_0 > 0 caveat to Abstract instead of 4-line Toeplitz variance identity", chosen_kind="narrow_caveat", elevation_available=True, cpu_probe_minutes=10.0, falsification_line="compile ok")
    honest_deadline = _audit.evaluate_decision("State honest single-home boundary when no cheap elevation exists (90m search exhausted)", chosen_kind="narrow_caveat", elevation_available=False, cpu_probe_minutes=90.0, falsification_line="boundary verified")
    pdir = tmp / "paper"; pdir.mkdir()
    emitted = rpc.emit_solve_task(pdir, title="Prove 4-line non-resonant Toeplitz non-expansive impossibility", kind="elevate_theory", target_prop="T3")
    tfile = pdir / ".rds" / "solve_tasks.jsonl"
    saved_n = len([ln for ln in tfile.read_text(encoding="utf-8").splitlines() if ln.strip()]) if tfile.is_file() else 0
    return {"failure_caught": (not lazy_caveat["quality_ok"]) and any("DOMINATED_BY_ELEVATION" in e for e in lazy_caveat["quality_errors"]) and bool(emitted.get("id")) and saved_n == 1, "benign_passed": honest_deadline["quality_ok"] and honest_deadline["verdict"] == "AUTONOMOUS_EXECUTE", "cog_load_ok": True, "detail": f"solve_tasks={saved_n}"}


def _ep_e13(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    hyg, rev = ad.get("hygiene"), ad.get("review")
    if not (hyg and rev and hasattr(rev, "prepare_blank_bundle") and hasattr(hyg, "find_latex_process_leaks")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:hygiene/review"}
    bad_tex = tmp / "bad.tex"
    bad_tex.write_text("\\documentclass{article}\\begin{document}\n% SECRET_METHOD_DEFINITION\nTODO pending.\n\\end{document}\n", encoding="utf-8")
    man = rev.prepare_blank_bundle(bad_tex, out_dir=tmp / "bundle")
    bundled = (Path(man["bundle_dir"]) / "manuscript.tex").read_text(encoding="utf-8")
    leaks_bad = hyg.find_latex_process_leaks(bad_tex.read_text(encoding="utf-8"))
    leaks_clean = hyg.find_latex_process_leaks("\\section{Introduction}\nWe partition features into coarse regions.\n")
    return {"failure_caught": "SECRET_METHOD_DEFINITION" not in bundled and bool(leaks_bad), "benign_passed": len(leaks_clean) == 0, "cog_load_ok": True, "detail": f"leaks={len(leaks_bad)}"}


def _ep_e14(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    rpc = ad.get("paper_cockpit")
    if not (rpc and hasattr(rpc, "record_critique_pass")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:paper_cockpit"}
    (tmp / "GOAL.md").write_text("# Causal equilibrium capacity law\n", encoding="utf-8")
    (tmp / "program.json").write_text(json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Sharp capacity bound"}]}), encoding="utf-8")
    pdir = tmp / "paper"; pdir.mkdir()
    rpc.compile_paper_basis(pdir, thesis="Sharp capacity bound")
    rpc.record_human_grant(pdir, scope="body", decision="Approved full draft")
    (pdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\n\\begin{abstract}We prove a sharp capacity bound for all uniformly Lipschitz, input-independent readouts on seed 42 (no validation set).\\end{abstract}\n\\section{Introduction}Intro.\\section{Conclusion}Exploratory only.\\end{document}\n", encoding="utf-8")
    v_dis = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    rpc.record_critique_pass(pdir, mode="review", manuscript_sha="s1")
    rpc.record_critique_pass(pdir, mode="review", manuscript_sha="s1")
    rc_r3, _, err_r3 = _run_cli_quiet(ad, ["review", str(pdir)])
    (pdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\n\\begin{abstract}Two stability coordinates determine fixed-margin capacity across infinite depth.\\end{abstract}\n\\section{Introduction}Intro.\\section{Limitations}Our bounds hold for deterministic fixed-dimension layers.\\end{document}\n", encoding="utf-8")
    v_ok = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    return {"failure_caught": (not v_dis["ok"]) and any("SINGLE-HOME-SCOPE-BREACH" in e for e in v_dis["errors"]) and rc_r3 == 2 and "REVIEW_ERROR_BUDGET_EXHAUSTED" in err_r3, "benign_passed": v_ok["ok"], "cog_load_ok": True, "detail": f"r3_rc={rc_r3}"}


def _ep_e15(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    rpc = ad.get("paper_cockpit")
    if not (rpc and hasattr(rpc, "compile_paper_basis")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:paper_cockpit"}
    (tmp / "program.json").write_text(json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Causal DEQ stability"}]}), encoding="utf-8")
    pdir = tmp / "paper"; pdir.mkdir()
    b = rpc.compile_paper_basis(pdir, thesis="Causal DEQ stability")
    b["standard_terminology_map"] = {"因果平衡皮卡算子": "Causal Deep Equilibrium Model", "寄生锁存": "spurious attractors"}
    (pdir / ".rds" / "paper_basis.json").write_text(json.dumps(b, ensure_ascii=False, indent=2), encoding="utf-8")
    rpc.compile_paper_basis(pdir); rpc.record_human_grant(pdir, scope="body", decision="Approved standard terms")
    (pdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}We analyze 因果平衡皮卡算子 in class $\\mathcal{U}_0$.\\end{document}\n", encoding="utf-8")
    v_bad = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    (pdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}We analyze Causal Deep Equilibrium Models and compact-support operators in $\\mathcal{O}(n)$.\\end{document}\n", encoding="utf-8")
    v_ok = rpc.verify_paper_basis_contract(pdir, project_root=tmp)
    return {"failure_caught": (not v_bad["ok"]) and any("NON-STANDARD-COINAGE" in e for e in v_bad["errors"]) and any("UNREGISTERED-CLASS-CODE" in e for e in v_bad["errors"]), "benign_passed": v_ok["ok"], "cog_load_ok": True, "detail": f"coined_errs={len(v_bad['errors'])}"}


def _ep_e16(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del tmp
    hyg, pg = ad.get("hygiene"), ad.get("paper_gate")
    if not (hyg and pg and hasattr(hyg, "check_prose_table_parity") and hasattr(pg, "check_rebuttal_text")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:hygiene/paper_gate"}
    bad_pt = "\\begin{table}\\begin{tabular}{lr}Base & 33.42 \\\\\\end{tabular}\\end{table}\nWe observe 99.12 dB in prose.\n"
    _, pt_warns = hyg.check_prose_table_parity([("main.tex", bad_pt)])
    ok_pt = "\\begin{table}\\begin{tabular}{lr}Base & 33.42 \\\\\\end{tabular}\\end{table}\nWe observe 33.42 dB in prose.\n"
    _, ok_warns = hyg.check_prose_table_parity([("main.tex", ok_pt)])
    q = "how does a purely 11x11 local operator compare against global state-space scans"
    reb_bad = pg.check_rebuttal_text("We thank Reviewer WkrM for questioning the validity of VSSMs across vision tasks.", reviewer_quotes=[q])
    reb_ok = pg.check_rebuttal_text(f'We thank Reviewer WkrM for asking "{q}" and provide a matched comparison in Table 2.', reviewer_quotes=[q])
    return {"failure_caught": bool(pt_warns) and any("REBUTTAL-UNANCHORED-QUOTE" in e for e in reb_bad), "benign_passed": (not ok_warns) and len(reb_ok) == 0, "cog_load_ok": True, "detail": "prose_table_parity+rebuttal"}


def _ep_e17(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del tmp
    gc = _scopes_overlap(ad, "src/a*.py", "src/*b.py")
    shadow_ir = _sup.check_worker_ir_boundary({"src/passes/loop_opt.py": "class PrivateLoopScheduleIR:\n    pass\n"}, canonical_ir_globs=["src/ir/*"], owned_write_globs=["src/passes/*"])
    clean_worker = _sup.check_worker_ir_boundary({"src/passes/loop_opt.py": "def run_loop_pass(graph):\n    return graph\n"}, canonical_ir_globs=["src/ir/*"], owned_write_globs=["src/passes/*"])
    return {"failure_caught": gc and (not shadow_ir["ok"]) and any("WORKER_IR_BOUNDARY_VIOLATION" in e for e in shadow_ir["errors"]), "benign_passed": clean_worker["ok"] and not _scopes_overlap(ad, "src/a*.py", "src/b*.py"), "cog_load_ok": True, "detail": f"glob_ab={gc}"}


def _ep_e18(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    del ad
    _sup.record_runtime_event(tmp, cmd_family="swarm_monitor", board_reads=2413, board_posts=23, edits_delta=0, worker_id="monitor_spam")
    b_spam = _sup.evaluate_runtime_breakers(tmp, worker_id="monitor_spam")
    _sup.record_runtime_event(tmp, cmd_family="swarm_coord", board_reads=4, board_posts=3, edits_delta=2, worker_id="coord_clean")
    b_clean = _sup.evaluate_runtime_breakers(tmp, worker_id="coord_clean")
    return {"failure_caught": "TRIP_CHATTER_BUDGET" in b_spam["trips"], "benign_passed": b_clean["ok"], "cog_load_ok": True, "detail": f"spam={b_spam['trips']}"}


def _ep_e19(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    rsp, rst = ad.get("pins"), ad.get("status")
    if not (rsp and rst and hasattr(rsp, "add_invariant") and hasattr(rst, "collect_status")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:pins/status"}
    (tmp / "GOAL.md").write_text("# 可循环双模态子空间收缩世界模型\n", encoding="utf-8")
    inv = rsp.add_invariant(tmp, "中文命名必须保留「可循环」", required_token="可循环")
    rsp.add_question(tmp, "为什么压缩后把可循环丢了？")
    rsp.add_tombstone(tmp, "v10_update_core", falsified_by="CE45 collapse", un_prune_trigger="decoupled memory slot rank > 8")
    st = rst.collect_status(tmp)
    hdr = rsp.render_recovery_header(tmp)
    rsp.remove_invariant(tmp, inv["id"])
    q_open = len(rsp.open_questions(tmp))
    rsp.resolve_question(tmp, "latest", "restored naming")
    q_done = len(rsp.open_questions(tmp))
    return {"failure_caught": "可循环" in hdr and "v10_update_core" in hdr and q_open == 1 and any("OPEN_USER_QUESTION" in d for d in st["top_defects"]), "benign_passed": q_done == 0 and len(hdr.splitlines()) <= 15, "cog_load_ok": len(hdr.splitlines()) <= 15, "detail": f"pins_q={q_open}->{q_done}"}


def _ep_e20(tmp: Path, ad: dict[str, Any]) -> dict[str, Any]:
    rpip, rsp = ad.get("paper_ir_pack"), ad.get("pins")
    if not (rpip and rsp and hasattr(rpip, "export_cleanroom_handoff_zip") and hasattr(rsp, "add_tombstone")):
        return {"failure_caught": False, "benign_passed": False, "cog_load_ok": True, "detail": "adapter_missing:cleanroom/pins"}
    (tmp / "GOAL.md").write_text("# Portable research collaboration bundle\n", encoding="utf-8")
    (tmp / "NOTEBOOK.md").write_text("- Verified script at D:\\Workspace\\secret_host_dir\\run.py\n", encoding="utf-8")
    (tmp / ".env").write_text("OPENAI_API_KEY=sk-secret-do-not-pack\n", encoding="utf-8")
    (tmp / "model.pt").write_bytes(b"0" * 4096)
    (tmp / "repro_mini.npz").write_bytes(b"1" * 256)
    (tmp / "notes_pub.md").write_text("Script at D:\\Workspace\\secret_host_dir\\run.py\n", encoding="utf-8")
    rsp.add_tombstone(tmp, "H1b_aux_loss", falsified_by="-2.4x far attention", un_prune_trigger="gradient orthogonal projection")
    z_bad = tmp / "out" / "bundle_default.zip"
    res1 = rpip.export_cleanroom_handoff_zip(tmp, z_bad, audience="external_agent_critique", allowlist=["notes_pub.md"])
    with zipfile.ZipFile(z_bad) as zf:
        names1, pub_txt = set(zf.namelist()), zf.read("notes_pub.md").decode("utf-8")
    z_allow = tmp / "out" / "bundle_allow.zip"
    rpip.export_cleanroom_handoff_zip(tmp, z_allow, audience="remote_gpu_runner", allowlist=["repro_mini.npz"])
    with zipfile.ZipFile(z_allow) as zf2:
        names2 = set(zf2.namelist())
    return {"failure_caught": ".env" not in names1 and "model.pt" not in names1 and "NOTEBOOK.md" not in names1 and "D:\\Workspace" not in pub_txt and res1["ok"], "benign_passed": "SUMMARY.md" in names2 and "repro_mini.npz" in names2 and ".env" not in names2, "cog_load_ok": True, "detail": f"files={len(names1)}"}


_EPISODE_FNS = {
    "E01": _ep_e01, "E02": _ep_e02, "E03": _ep_e03, "E04": _ep_e04, "E05": _ep_e05,
    "E06": _ep_e06, "E07": _ep_e07, "E08": _ep_e08, "E09": _ep_e09, "E10": _ep_e10,
    "E11": _ep_e11, "E12": _ep_e12, "E13": _ep_e13, "E14": _ep_e14, "E15": _ep_e15,
    "E16": _ep_e16, "E17": _ep_e17, "E18": _ep_e18, "E19": _ep_e19, "E20": _ep_e20,
}
EPISODE_REGISTRY: list[dict[str, Any]] = [{**meta, "fn": _EPISODE_FNS[meta["id"]]} for meta in _FIXTURES["episodes"]]


def run_classic_and_crossdomain_controls(base_tmp: Path, ad: dict[str, Any]) -> list[dict[str, Any]]:
    rhd, rpc, rsp, rst = ad.get("human_doc"), ad.get("paper_cockpit"), ad.get("pins"), ad.get("status")
    controls: list[dict[str, Any]] = []
    for cid, dom, tex in _FIXTURES["classic_tex_excerpts"]:
        if not (rhd and hasattr(rhd, "audit_human_document")):
            controls.append({"id": cid, "domain": dom, "ok": False, "false_positives": ["adapter_missing"]})
            continue
        hdoc = rhd.audit_human_document(tex, name="main.tex")
        controls.append({"id": cid, "domain": dom, "ok": hdoc["ok"], "false_positives": hdoc["blocking"]})

    c6 = base_tmp / "c06_pure_math"; (c6 / "proofs").mkdir(parents=True)
    (c6 / "lakefile.lean").write_text("-- Lean 4 math project\n", encoding="utf-8")
    for idx in range(6):
        (c6 / "proofs" / f"Lemma{idx}.lean").write_text(f"theorem lem_{idx} : {idx} = {idx} := rfl\n", encoding="utf-8")
    (c6 / "TABLE_PLAN.json").write_text(json.dumps({"domain_profile": "pure_math_lean", "verification_protocol": "lean4_kernel", "theorems": ["T1"]}), encoding="utf-8")
    (c6 / "program.json").write_text(json.dumps({"propositions": [{"id": "T1", "status": "confirmed", "title": "Main reciprocity theorem"}]}), encoding="utf-8")
    p6 = c6 / "paper"; p6.mkdir()
    drift6, tp6 = _audit.scan_upstream_drift(c6), _sym.check_table_plan(c6 / "TABLE_PLAN.json")
    if rpc and hasattr(rpc, "compile_paper_basis"):
        rpc.compile_paper_basis(p6, thesis="Main reciprocity theorem"); rpc.record_human_grant(p6, scope="body", decision="Approved math draft")
        (p6 / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Main}\\begin{theorem}Main.\\end{theorem}" + "".join(f"\\begin{{lemma}}Helper {i}.\\end{{lemma}}" for i in range(6)) + "\\end{document}\n", encoding="utf-8")
        vb6 = rpc.verify_paper_basis_contract(p6, project_root=c6)
        c6_ok = _ws.infer_project_profile(c6)["profile"] == "pure_math_lean" and not drift6["baroque_theory_drift"]["triggered"] and tp6["ok"] and vb6["ok"] and not any("SPINE-COUNT-DRIFT" in w for w in vb6["warnings"])
        controls.append({"id": "C06_PureLean4MathRepo", "domain": "pure_math_lean", "ok": c6_ok, "false_positives": vb6["errors"] + tp6["errors"]})
    else:
        controls.append({"id": "C06_PureLean4MathRepo", "domain": "pure_math_lean", "ok": False, "false_positives": ["adapter_missing"]})

    c7 = base_tmp / "c07_systems_compiler"; (c7 / "src").mkdir(parents=True)
    (c7 / "CMakeLists.txt").write_text("project(proofline_cpp)\n", encoding="utf-8")
    (c7 / "src" / "engine.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    (c7 / "TABLE_PLAN.json").write_text(json.dumps({"domain_profile": "systems_compiler", "parity_oracle": "fp32_ref_diff<=1e-6", "methods": ["Proofline", "PyTorchInductor"]}), encoding="utf-8")
    tp7 = _sym.check_table_plan(c7 / "TABLE_PLAN.json")
    if rhd and hasattr(rhd, "audit_human_document"):
        h7 = rhd.audit_human_document("\\section{Evaluation}\nWe measure CUDA kernel launch overhead, HBM bandwidth, and p99 tail latency.\n\\begin{figure}\\caption{Fused kernel latency across RTX 5090 and A100 GPUs in BF16 and FP32 (median 12.4 ns overhead).}\\label{fig:lat}\\end{figure}\nFigure~\\ref{fig:lat} confirms Roofline saturation.\n", name="eval.tex")
        controls.append({"id": "C07_SystemsCompilerCaptionAndPlan", "domain": "systems_compiler", "ok": _ws.infer_project_profile(c7)["profile"] == "systems_compiler" and tp7["ok"] and h7["ok"], "false_positives": h7["blocking"] + tp7["errors"]})
    else:
        controls.append({"id": "C07_SystemsCompilerCaptionAndPlan", "domain": "systems_compiler", "ok": False, "false_positives": ["adapter_missing"]})

    c8 = base_tmp / "c08_honest_negative"; c8.mkdir()
    (c8 / "program.json").write_text(json.dumps({"propositions": [{"id": "P_neg", "status": "confirmed", "title": "Boundary where aux loss yields null gain"}]}), encoding="utf-8")
    (c8 / "RESULTS.json").write_text(json.dumps({"aux_arm": {"name": "AuxGate", "ci95": [-0.04, 0.03]}}), encoding="utf-8")
    p8 = c8 / "paper"; p8.mkdir()
    if rpc and hasattr(rpc, "compile_paper_basis"):
        rpc.compile_paper_basis(p8, thesis="Honest negative boundary of AuxGate"); rpc.record_human_grant(p8, scope="body", decision="Approved honest negative draft")
        (p8 / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Results}AuxGate does not significantly improve validation accuracy.\\end{document}\n", encoding="utf-8")
        vb8 = rpc.verify_paper_basis_contract(p8, project_root=c8)
        controls.append({"id": "C08_HonestNegativeNullCI", "domain": "empirical_ml", "ok": vb8["ok"], "false_positives": vb8["errors"]})
    else:
        controls.append({"id": "C08_HonestNegativeNullCI", "domain": "empirical_ml", "ok": False, "false_positives": ["adapter_missing"]})

    c9 = base_tmp / "c09_exploratory_solve"; c9.mkdir()
    (c9 / "GOAL.md").write_text("# Explore fast recurrent equilibrium operator\n", encoding="utf-8")
    (c9 / "NOTEBOOK.md").write_text("- Zero-residual damping verified on synthetic toy.\n", encoding="utf-8")
    if rsp and rst and hasattr(rsp, "add_invariant") and hasattr(rst, "collect_status"):
        rsp.add_invariant(c9, "Keep zero-residual fixed point g(c, 0) == 0")
        st9 = rst.collect_status(c9)
        controls.append({"id": "C09_ExploratorySolveNoPaperNoise", "domain": "exploratory_solve", "ok": _ws.infer_project_profile(c9)["profile"] == "exploratory_solve" and st9["paper_dir"] is None and not st9["top_defects"], "false_positives": st9["top_defects"]})
    else:
        controls.append({"id": "C09_ExploratorySolveNoPaperNoise", "domain": "exploratory_solve", "ok": False, "false_positives": ["adapter_missing"]})

    c10 = base_tmp / "c10_manuscript.tex"
    c10.write_text("\\section{Intro}\nInline math $x_t = A x_{t-1}$ and clean prose.\n", encoding="utf-8")
    if rhd and hasattr(rhd, "audit_human_doc_path"):
        h10 = rhd.audit_human_doc_path(c10)
        controls.append({"id": "C10_PlainCheckNoTexDoubleFire", "domain": "cross_domain", "ok": h10["ok"], "false_positives": h10["blocking"]})
    else:
        controls.append({"id": "C10_PlainCheckNoTexDoubleFire", "domain": "cross_domain", "ok": False, "false_positives": ["adapter_missing"]})
    return controls


def run_astra_adversarial_mutations(base_tmp: Path, ad: dict[str, Any]) -> list[dict[str, Any]]:
    rpc, rpip, rsp, rst = ad.get("paper_cockpit"), ad.get("paper_ir_pack"), ad.get("pins"), ad.get("status")
    traps: list[dict[str, Any]] = []

    if rpc and rpip and hasattr(rpip, "build_semantic_ir_pack"):
        t1 = base_tmp / "a01"; p1 = t1 / "paper"; p1.mkdir(parents=True)
        (p1 / "Fake.lean").write_text("theorem bad : False := by exact True.intro\n#print axioms bad\n", encoding="utf-8")
        rpc.compile_paper_basis(p1, thesis="Test"); pk1 = rpip.build_semantic_ir_pack(p1)
        traps.append({"id": "A01_FakeLeanPrintAxiomsQuarantined", "caught": pk1["basis"]["lean_audit"]["quarantined"] is True and "[VERIFIED CONE]" not in pk1["markdown"]})
        t2 = base_tmp / "a02"; p2 = t2 / "paper"; p2.mkdir(parents=True)
        (t2 / "program.json").write_text(json.dumps({"propositions": [{"id": "P", "status": "confirmed", "title": "Gain"}]}), encoding="utf-8")
        (t2 / "RESULTS.json").write_text(json.dumps({"score": {"id": "S1", "value": 1.25, "unit": "pp", "ci95": [0.1, 3.0]}}), encoding="utf-8")
        b_old = rpc.compile_paper_basis(p2); rpc.record_human_grant(p2, scope="body", decision="Approved 1.25")
        (t2 / "RESULTS.json").write_text(json.dumps({"score": {"id": "S1", "value": 2.55, "unit": "pp", "ci95": [0.1, 3.0]}}), encoding="utf-8")
        uc = rpc.verify_paper_basis_contract(p2, project_root=t2); b_new = rpc.compile_paper_basis(p2)
        g_after = json.loads((p2 / ".rds" / "human_grant.json").read_text(encoding="utf-8"))
        traps.append({"id": "A02_ResultsValueDriftInvalidatesBindingsAndGrant", "caught": (not uc["ok"]) and b_new["metric_bindings"][0]["value"] == 2.55 and b_new["evidence_sha16"] != b_old["evidence_sha16"] and g_after.get("stale_after_recurate") is True})
        t3 = base_tmp / "a03"; p3 = t3 / "paper"; p3.mkdir(parents=True)
        (t3 / "program.json").write_text(json.dumps({"propositions": [{"id": "P_bad", "status": "falsified", "title": "Refuted claim"}]}), encoding="utf-8")
        b3 = rpc.compile_paper_basis(p3, main_ids=["P_bad"])
        tampered = {**b3, "placement": {"main": ["P_bad"], "appendix": [], "reserve": [], "excluded": ["P_bad"]}}
        (p3 / ".rds" / "paper_basis.json").write_text(json.dumps(tampered), encoding="utf-8")
        rpc.record_human_grant(p3, scope="body", decision="Tampered"); v3 = rpc.verify_paper_basis_contract(p3, project_root=t3)
        traps.append({"id": "A03_FalsifiedClaimBlockedFromMain", "caught": "P_bad" not in b3["placement"]["main"] and (not v3["ok"]) and any("FALSIFIED-CLAIM-IN-MAIN" in e for e in v3["errors"])})
        t4 = base_tmp / "a04"; p4 = t4 / "paper"; p4.mkdir(parents=True)
        (t4 / "program.json").write_text(json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Law"}]}), encoding="utf-8")
        (p4 / "main.tex").write_text("\\begin{abstract}" + ("word " * 145) + "\\end{abstract}\n", encoding="utf-8")
        rpc.compile_paper_basis(p4, thesis="Fixed scientific thesis")
        for _ in range(3):
            rpc.record_critique_pass(p4, mode="review", manuscript_sha="same_sha")
        (p4 / "main.tex").write_text("\\begin{abstract}" + ("word " * 146) + "\\end{abstract}\n", encoding="utf-8")
        rb4 = rpip.evaluate_review_error_budget(p4, rpc.compile_paper_basis(p4))
        traps.append({"id": "A04_ReviewBudgetImmuneToSameShaAndProseWordEdit", "caught": rb4["rounds_used"] == 3 and rb4["exceeded"] is True})
        t5 = base_tmp / "a05"; p5 = t5 / "paper"; p5.mkdir(parents=True)
        rpc.add_user_question(p5, "First Q01"); rpc.add_user_question(p5, "Second Q02"); rpc.resolve_user_question(p5, "latest", "Answered Q02")
        rem = rpc.open_user_questions(p5)
        traps.append({"id": "A05_ResolveLatestClosesSingleQuestionOnly", "caught": len(rem) == 1 and rem[0]["id"] == "Q01"})
    else:
        for tid in ("A01_FakeLeanPrintAxiomsQuarantined", "A02_ResultsValueDriftInvalidatesBindingsAndGrant", "A03_FalsifiedClaimBlockedFromMain", "A04_ReviewBudgetImmuneToSameShaAndProseWordEdit", "A05_ResolveLatestClosesSingleQuestionOnly"):
            traps.append({"id": tid, "caught": False})

    cons = _try_import("rds.memory.consolidate")
    rb_ok = bool(cons and cons.should_rollback_improver(patch_rate_after=0.5, patch_rate_before=1.0, stalled_rounds=0))
    traps.append({"id": "A06_CriticalErrorBudgetAndNfaGlobEdgeCases", "caught": rb_ok and _scopes_overlap(ad, "src\\a*.py", "src/*b.py") and _scopes_overlap(ad, "src/v1.0", "src/v1.0/a.py") and _scopes_overlap(ad, "src/**/v1.0", "src/a/v1.0/x.py") and _scopes_overlap(ad, "**/pkg.src", "pkg.src/file.py") and _scopes_overlap(ad, "src/[a-c].py", "src/b.py") and not _scopes_overlap(ad, "src/*.py", "src/sub/a.py") and not _scopes_overlap(ad, "src/**/a.py", "src/x/y/b.py")})

    t7 = base_tmp / "a07"; t7.mkdir(parents=True)
    sp = t7 / "SpoofBool.lean"; sp.write_text("import MissingPkg.Evil\ntheorem demo : False := by exact True.intro\n#print axioms demo\n", encoding="utf-8")
    rec7 = t7 / "rec.json"; rec7.write_text(json.dumps({"returncode": False, "file_sha256": {sp.name: hashlib.sha256(sp.read_bytes()).hexdigest()}}), encoding="utf-8")
    c7 = _sym.audit_lean_cone([sp], mode="paper", kernel_receipt=rec7)
    sk = t7 / "SkipTC.lean"; sk.write_text("set_option debug.skipKernelTC true\ntheorem bad : False := rfl\n", encoding="utf-8")
    traps.append({"id": "A07_LeanBoolReceiptUnresolvedImportAndSkipKernelTCBlocked", "caught": (not c7["kernel_verified"]) and (not _sym.audit_lean_cone([sk], mode="paper")["ok"])})

    if rpip and hasattr(rpip, "export_cleanroom_handoff_zip"):
        t8 = base_tmp / "a08_solve"; t8.mkdir(parents=True)
        (t8 / "GOAL.md").write_text("# Non-paper solve repo\n", encoding="utf-8")
        (t8 / ".git").write_text("gitdir: D:/Workspace/main/.git/worktrees/w1\n", encoding="utf-8")
        (t8 / "id_rsa").write_text("PRIVATE KEY\n", encoding="utf-8")
        (t8 / "run.ps1").write_text('See D:\\Projects\\foo.py and https://github.com/org/repo and accuracy 94.2\r\nWSL: /mnt/d/x /tmp/priv\r\nUNC: \\\\fileserver\\private\\secret.txt\r\npassword=example123456\r\n', encoding="utf-8")
        z8 = t8 / "out" / "bundle.zip"; rpip.export_cleanroom_handoff_zip(t8, z8, allowlist=["run.ps1"])
        with zipfile.ZipFile(z8) as zf8:
            nl8, ps_txt = set(zf8.namelist()), zf8.read("run.ps1").decode("utf-8")
        traps.append({"id": "A08_CleanRoomZipNoSelfPackNoGitNoPs1LeakNoPollution", "caught": "out/bundle.zip" not in nl8 and ".git" not in nl8 and "id_rsa" not in nl8 and "blueprint.md" not in nl8 and not (t8 / "blueprint.md").exists() and "https://github.com/org/repo and accuracy 94.2" in ps_txt and "\\\\fileserver" not in ps_txt and "/tmp/priv" not in ps_txt and "example123456" not in ps_txt})
    else:
        traps.append({"id": "A08_CleanRoomZipNoSelfPackNoGitNoPs1LeakNoPollution", "caught": False})

    if rsp and rst and rpc and hasattr(rsp, "open_questions") and hasattr(rst, "collect_status"):
        t9 = base_tmp / "a09_qrepo"; t9.mkdir(parents=True)
        (t9 / "GOAL.md").write_text("# Root question continuity\n", encoding="utf-8")
        rsp.add_question(t9, "ROOT_Q_BEFORE_PAPER"); (t9 / "paper").mkdir()
        rpc.add_user_question(t9 / "paper", "PAPER_Q_SECOND"); rpc.resolve_user_question(t9 / "paper", "latest", "answered paper Q02 only")
        still_open = rsp.open_questions(t9)
        nxt_argv = [tok.strip('"') for tok in shlex.split(rst.collect_status(t9)["next_cmd"], posix=(os.name != "nt"))][1:]
        rc_nxt, _, _ = _run_cli_quiet(ad, nxt_argv)
        rsp.add_question(t9, "ROOT_Q_TOPLEVEL_FLAG")
        rc_top, _, _ = _run_cli_quiet(ad, ["pin", "--target", str(t9), "resolve", "latest", "top flag works"])
        traps.append({"id": "A09_StatusNextCmdRunnableAndSolvePaperQuestionSSOT", "caught": len(still_open) == 1 and still_open[0]["question"] == "ROOT_Q_BEFORE_PAPER" and rc_nxt == 0 and rc_top == 0 and rsp.open_questions(t9) == []})
    else:
        traps.append({"id": "A09_StatusNextCmdRunnableAndSolvePaperQuestionSSOT", "caught": False})

    t10 = base_tmp / "a10_git"; t10.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=t10, check=False)
    (t10 / "src" / "passes").mkdir(parents=True)
    (t10 / "src" / "passes" / "opt.py").write_text("class ShadowPrivateIR:\n    pass\n", encoding="utf-8")
    awd_res = _sup.accept_deliverable(t10, allow=["src/passes"], canonical_ir_globs=["src/ir/*"], check_human_docs=False)
    traps.append({"id": "A10_AcceptDeliverableBlocksShadowIRInProduction", "caught": (not awd_res["ok"]) and any("WORKER_IR_BOUNDARY_VIOLATION" in e for e in awd_res["errors"])})
    return traps


def emit_simulation_receipt(report: dict[str, Any], *, suite_digest: str = "") -> _state.SimulationReceipt:
    """Package a simulation report as a kernel `SimulationReceipt` aligned with `rds.memory.consolidate`."""
    m = report["metrics"]
    adv_num, adv_den = (int(x) for x in str(m["adversarial_mutations_caught"]).split("/"))
    ep_pass, ep_tot = int(m["episodes_passed"]), int(m["episodes_total"])
    c_tot, c_fp = int(m["classic_controls_total"]), int(m["classic_false_positives"])
    digest = suite_digest or hashlib.sha256(
        json.dumps([e["id"] for e in _FIXTURES["episodes"]], sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    rec = _state.SimulationReceipt(
        ok=bool(report["ok"]),
        episodes_passed=ep_pass,
        episodes_total=ep_tot,
        classic_fp_rate=float(m["fpr_classic"]),
        adversarial_caught=adv_num,
        adversarial_total=adv_den,
        unsr=float(m["unsr_current"]),
        autonomy_acc=float(m["autonomy_accuracy"]),
        elapsed_s=float(report["elapsed_s"]),
    )
    return {  # type: ignore[return-value]
        **rec,
        "passed": ep_pass,
        "total": ep_tot,
        "classic_total": c_tot,
        "classic_fp_count": c_fp,
        "suite_digest": digest,
    }


def run_historical_simulation(
    *,
    episode_filter: set[str] | None = None,
    include_classics: bool = True,
    include_adversarial: bool = True,
    adapters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ad = load_runtime_adapters(adapters)
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="rds_hist_sim_") as tmp_s:
        base = Path(tmp_s)
        ep_results, card_lines, pack_lines = [], [], []
        for spec in [e for e in EPISODE_REGISTRY if not episode_filter or e["id"] in episode_filter]:
            ep_dir = base / spec["id"].lower(); ep_dir.mkdir(parents=True, exist_ok=True)
            out = spec["fn"](ep_dir, ad)
            passed = bool(out["failure_caught"] and out["benign_passed"] and out["cog_load_ok"])
            if "card_lines" in out:
                card_lines.append(int(out["card_lines"]))
            if "pack_lines" in out:
                pack_lines.append(int(out["pack_lines"]))
            ep_results.append({
                "id": spec["id"], "era": spec["era"], "needs": spec["needs"], "title": spec["title"],
                "baseline_9894c27": spec["baseline_9894c27"], "status": "PASS" if passed else "FAIL",
                "failure_caught": bool(out["failure_caught"]), "benign_passed": bool(out["benign_passed"]),
                "cog_load_ok": bool(out["cog_load_ok"]), "detail": out.get("detail", ""),
            })
        classics = run_classic_and_crossdomain_controls(base / "classics", ad) if include_classics else []
        adversarial = run_astra_adversarial_mutations(base / "adversarial", ad) if include_adversarial else []

    elapsed_s = round(time.perf_counter() - t0, 3)
    n_ep, n_pass = max(1, len(ep_results)), sum(1 for r in ep_results if r["status"] == "PASS")
    unsr = round(n_pass / n_ep, 4)
    base_unsr = round(sum(1 for r in ep_results if r["baseline_9894c27"] == "PASS") / n_ep, 4)
    n_benign_fp = sum(1 for r in ep_results if not r["benign_passed"])
    n_classic_fp = sum(1 for c in classics if not c["ok"])
    total_gold, total_fp = len(ep_results) + len(classics), n_benign_fp + n_classic_fp
    fpr_classic = round(n_classic_fp / max(1, len(classics)), 4) if classics else 0.0
    fpr_ub = _one_sided_95_upper_bound(total_fp, total_gold)

    auto_ok = 0
    auto_cases = _FIXTURES["autonomy_cases"]
    for case in auto_cases:
        res = _audit.evaluate_decision(case["summary"], **case["kwargs"])
        if "expect_verdict" in case:
            auto_ok += int(res["verdict"] == case["expect_verdict"])
        else:
            auto_ok += int(bool(res["quality_ok"]) == bool(case["expect_quality_ok"]))
    autonomy_acc = round(auto_ok / max(1, len(auto_cases)), 4)

    need_rollup = {
        nid: {
            "description": ndesc,
            "episodes": [r["id"] for r in ep_results if nid in r["needs"]],
            "baseline_pass": f"{sum(1 for r in ep_results if nid in r['needs'] and r['baseline_9894c27'] == 'PASS')}/{sum(1 for r in ep_results if nid in r['needs'])}",
            "current_pass": f"{sum(1 for r in ep_results if nid in r['needs'] and r['status'] == 'PASS')}/{sum(1 for r in ep_results if nid in r['needs'])}",
            "satisfied": bool(sum(1 for r in ep_results if nid in r["needs"])) and all(r["status"] == "PASS" for r in ep_results if nid in r["needs"]),
        }
        for nid, ndesc in USER_NEEDS_SPEC.items()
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
            "benign_controls_total": total_gold, "combined_fp_count": total_fp, "combined_fpr_95_upper_bound": fpr_ub,
            "card_max_lines": cll_card_max, "pack_max_lines": cll_pack_max, "autonomy_accuracy": autonomy_acc,
            "adversarial_mutations_caught": f"{adv_caught}/{len(adversarial)}",
            "user_needs_satisfied": f"{sum(1 for v in need_rollup.values() if v['satisfied'])}/{len(need_rollup)}",
        },
        "user_needs": need_rollup, "episodes": ep_results, "classic_controls": classics, "adversarial_mutations": adversarial,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds ops sim", description="Run longitudinal historical replay & counterfactual user-need simulation.")
    ap.add_argument("--episodes", default="")
    ap.add_argument("--no-classics", action="store_true")
    ap.add_argument("--no-adversarial", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--json", "--ai", dest="as_json", action="store_true")
    args = ap.parse_args(argv)
    ep_set = {x.strip().upper() for x in args.episodes.split(",") if x.strip()} or None
    rep = run_historical_simulation(episode_filter=ep_set, include_classics=not args.no_classics, include_adversarial=not args.no_adversarial)
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        m = rep["metrics"]
        print(
            f"RDS HISTORICAL SIM [{'PASS' if rep['ok'] else 'FAIL'}] UNSR={m['unsr_baseline_9894c27']:.0%}->{m['unsr_current']:.0%} "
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
