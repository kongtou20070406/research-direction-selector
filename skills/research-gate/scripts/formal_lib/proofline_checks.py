"""Layer 4: Zero-GPU Proofline hardware headroom, fusion blueprint validation, and engine path helpers."""

from __future__ import annotations

import importlib
import inspect
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

sys.dont_write_bytecode = True

from ._common import _REPO_ROOT, _WIN_NO_WINDOW, torch_guard
from .kernel_checks import (
    _VERIFY_PTX_BOUNDARY_NOTE,
    _has_verify_ptx_targets,
    _resolve_proofline_gpu,
    check_triton_kernels,
    check_verify_ptx,
    discover_triton_kernels_ast,
    resolve_default_hardware,
)

_BLUEPRINT_BOUNDARY_NOTE = (
    "Heuristic fusion plan and lower-bound reference under an idealized Roofline and hardware-capacity model; "
    "do not report in manuscripts or summaries as an unbreakable physical limit."
)

_REQUIRED_BLUEPRINT_FLOATS = (
    "est_speedup_x",
    "HBM_unfused_MB",
    "HBM_fused_MB",
    "HBM_reduction_x",
    "T_unfused_est_us",
    "T_fused_est_us",
)


def _resolve_proofline_input(pl: Any, input_shape: Any, dtype: str = "bf16") -> Any:
    if isinstance(input_shape, str):
        raw = input_shape.strip()
        try:
            pl_cli = importlib.import_module("proofline.cli")
            return pl_cli.parse_input_spec(raw, default_dtype=dtype)
        except Exception:
            if ";" not in raw and ":" not in raw and "=" not in raw:
                return tuple(int(x.strip()) for x in raw.split(",") if x.strip())
            raise
    if isinstance(input_shape, list):
        return tuple(input_shape)
    return input_shape


def check_proofline_headroom(
    model: Any,
    input_shape: Any,
    *,
    measured_us: float | None = None,
    candidate_us: float | None = None,
    min_headroom: float = 1.15,
    device: str | None = None,
    dtype: str = "bf16",
    require_proofline: bool = False,
    require_eager_headroom: bool = False,
    name: str = "proofline_headroom",
) -> dict[str, Any]:
    """Run 0-GPU Proofline Roofline diagnosis and verify >=1.15x kernel headroom when applicable."""
    pl = torch_guard.load_proofline()
    if pl is None:
        if require_proofline:
            return {
                "ok": False,
                "layer": 4,
                "check": "proofline_headroom",
                "name": name,
                "error": f"{name}: proofline is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "proofline_headroom",
            "name": name,
            "info": "proofline not importable; 0-GPU Roofline check skipped",
        }

    gpu = _resolve_proofline_gpu(pl, device)
    resolved_input = _resolve_proofline_input(pl, input_shape, dtype=dtype)
    rep = pl.analyze(model, resolved_input, gpu, quiet=True, dtype=dtype)
    if not rep.get("ok", True):
        return {
            "ok": False,
            "layer": 4,
            "check": "proofline_headroom",
            "name": name,
            "error": f"{name}: Proofline trace failed: {rep.get('error')}",
        }

    bottleneck = str(rep.get("binding", "unknown"))
    t_stage_us = float(rep["T_stage_fwd_us"])
    t_floor_us = float(rep["T_abs_floor_fwd_us"])
    t_eager_us = float(rep["T_eager_us"])
    eager_headroom_x = t_eager_us / max(t_stage_us, 1e-9)

    summary: dict[str, Any] = {
        "ok": True,
        "layer": 4,
        "check": "proofline_headroom",
        "name": name,
        "device": getattr(gpu, "name", str(resolve_default_hardware(pl, device))),
        "dtype": dtype,
        "bottleneck": bottleneck,
        "t_stage_fwd_us": round(t_stage_us, 3),
        "t_abs_floor_fwd_us": round(t_floor_us, 3),
        "t_eager_us": round(t_eager_us, 3),
        "eager_vs_stage_headroom_x": round(eager_headroom_x, 3),
    }

    if candidate_us is not None and float(candidate_us) < 0.98 * t_floor_us:
        summary["ok"] = False
        summary["counterexample"] = {
            "candidate_us": float(candidate_us),
            "t_abs_floor_fwd_us": round(t_floor_us, 3),
        }
        summary["error"] = (
            f"{name}: candidate latency {float(candidate_us):.3f}us violates hardware floor "
            f"{t_floor_us:.3f}us (check missing torch.cuda.synchronize() or shape mismatch)"
        )
        return summary

    if measured_us is not None:
        headroom_x = float(measured_us) / max(t_stage_us, 1e-9)
        summary["measured_us"] = float(measured_us)
        summary["headroom_x"] = round(headroom_x, 3)
        if headroom_x < min_headroom:
            summary["ok"] = False
            summary["counterexample"] = {
                "measured_us": float(measured_us),
                "t_stage_fwd_us": round(t_stage_us, 3),
                "headroom_x": round(headroom_x, 3),
                "min_headroom": min_headroom,
                "bottleneck": bottleneck,
            }
            summary["error"] = (
                f"{name}: insufficient Roofline headroom {headroom_x:.2f}x < {min_headroom:.2f}x "
                f"(measured={float(measured_us):.2f}us vs stage_floor={t_stage_us:.2f}us, bottleneck={bottleneck})"
            )
            return summary
    elif require_eager_headroom and eager_headroom_x < min_headroom:
        summary["ok"] = False
        summary["counterexample"] = {
            "t_eager_us": round(t_eager_us, 3),
            "t_stage_fwd_us": round(t_stage_us, 3),
            "eager_vs_stage_headroom_x": round(eager_headroom_x, 3),
            "min_headroom": min_headroom,
            "bottleneck": bottleneck,
        }
        summary["error"] = (
            f"{name}: eager-vs-stage headroom {eager_headroom_x:.2f}x < {min_headroom:.2f}x "
            f"(bottleneck={bottleneck})"
        )
    return summary


def _verify_blueprint_finite(bp: dict[str, Any]) -> tuple[bool, str | None]:
    """Verify strict finite JSON serializability (`allow_nan=False`) and numeric summary fields."""
    try:
        json.dumps(bp, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        return False, f"non-finite or non-JSON value in blueprint ({exc})"

    for key in _REQUIRED_BLUEPRINT_FLOATS:
        val = bp.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            return False, f"field {key!r} is missing or non-finite: {val!r}"

    for idx, kc in enumerate(bp.get("kernels") or ()):
        if not isinstance(kc, dict):
            return False, f"kernel[{idx}] is not a dict"
        for kfield in ("est_smem_kb", "smem_limit_kb", "T_unfused_us", "T_fused_us", "est_occupancy_pct"):
            if kfield in kc:
                kv = kc[kfield]
                if isinstance(kv, bool) or not isinstance(kv, (int, float)) or not math.isfinite(float(kv)):
                    return False, f"kernel {kc.get('kernel_id', idx)} field {kfield!r} is non-finite: {kv!r}"
    return True, None


def _verify_blueprint_dag_acyclic(bp: dict[str, Any]) -> tuple[bool, list[str] | str | None]:
    """Verify fused kernel quotient graph (`kernels` + `cut_edges`) has valid endpoints and zero cycles."""
    kernels = bp.get("kernels") or ()
    kids: list[str] = []
    seen_kids: set[str] = set()
    for idx, kc in enumerate(kernels):
        kid = str(kc.get("kernel_id", "")).strip()
        if not kid:
            return False, f"kernel[{idx}] missing kernel_id"
        if kid in seen_kids:
            return False, f"duplicate kernel_id {kid!r}"
        seen_kids.add(kid)
        kids.append(kid)

    adj: dict[str, list[str]] = {kid: [] for kid in kids}
    for e_idx, edge in enumerate(bp.get("cut_edges") or ()):
        src = str(edge.get("src_kernel", "")).strip()
        dst = str(edge.get("dst_kernel", "")).strip()
        if src not in seen_kids or dst not in seen_kids:
            return False, f"cut_edge[{e_idx}] ({src!r} -> {dst!r}) references unknown kernel_id"
        if src == dst:
            return False, [src, dst]
        adj[src].append(dst)

    state: dict[str, int] = {kid: 0 for kid in kids}
    stack: list[str] = []

    def _dfs(u: str) -> list[str] | None:
        state[u] = 1
        stack.append(u)
        for v in adj[u]:
            if state[v] == 1:
                cyc_start = stack.index(v)
                return [*stack[cyc_start:], v]
            if state[v] == 0:
                cyc = _dfs(v)
                if cyc is not None:
                    return cyc
        stack.pop()
        state[u] = 2
        return None

    for kid in kids:
        if state[kid] == 0:
            cyc = _dfs(kid)
            if cyc is not None:
                return False, cyc
    return True, None


def _sanitize_artifact_stem(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._-")
    return cleaned or "proofline_blueprint"


def _summarize_blueprint_kernels(bp: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for kc in bp.get("kernels") or ():
        rows.append(
            {
                "kernel_id": kc.get("kernel_id"),
                "backend": kc.get("backend"),
                "title": kc.get("title"),
                "tile_config": kc.get("tile_config", {}),
                "est_smem_kb": kc.get("est_smem_kb"),
                "smem_limit_kb": kc.get("smem_limit_kb"),
                "est_regs_per_thread": kc.get("est_regs_per_thread"),
                "est_occupancy_pct": kc.get("est_occupancy_pct"),
                "register_spill_risk": kc.get("register_spill_risk"),
                "T_fused_us": kc.get("T_fused_us"),
                "infeasible": bool(kc.get("infeasible", False)),
                "fp_error_bound": kc.get("fp_error_bound", {}),
            }
        )
    return rows


def _write_blueprint_artifacts(bp: dict[str, Any], out_dir: str | Path, stem: str) -> dict[str, str]:
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = _sanitize_artifact_stem(stem)

    mermaid_path = target_dir / f"{safe_stem}.mermaid.mmd"
    json_path = target_dir / f"{safe_stem}.blueprint.json"
    d2k_path = target_dir / f"{safe_stem}.d2k_prompt.md"

    mermaid_txt = str(bp.get("mermaid") or "").rstrip() + "\n"
    mermaid_path.write_text(mermaid_txt, encoding="utf-8")

    tensorlean_txt = bp.get("tensorlean_spec") or bp.get("tensorlean")
    kernels_summary = _summarize_blueprint_kernels(bp)
    json_payload = {
        "status": bp.get("status"),
        "phase": bp.get("phase"),
        "model": bp.get("model"),
        "device": bp.get("device"),
        "dtype": bp.get("dtype"),
        "eval_mode": bp.get("eval_mode"),
        "n_ops_unfused": bp.get("n_ops_unfused"),
        "n_kernels_fused": bp.get("n_kernels_fused"),
        "HBM_unfused_MB": bp.get("HBM_unfused_MB"),
        "HBM_fused_MB": bp.get("HBM_fused_MB"),
        "HBM_reduction_x": bp.get("HBM_reduction_x"),
        "T_unfused_est_us": bp.get("T_unfused_est_us"),
        "T_fused_est_us": bp.get("T_fused_est_us"),
        "est_speedup_x": bp.get("est_speedup_x"),
        "eval_cached_subgraphs": bp.get("eval_cached_subgraphs", []),
        "warnings": bp.get("warnings", []),
        "kernels_summary": kernels_summary,
        "kernels": bp.get("kernels", []),
        "cut_edges": bp.get("cut_edges", []),
        "mermaid": bp.get("mermaid"),
        "d2k_agent_prompt": bp.get("d2k_agent_prompt"),
        "tensorlean_spec": tensorlean_txt if isinstance(tensorlean_txt, str) else None,
        "claim_boundary": _BLUEPRINT_BOUNDARY_NOTE,
    }
    json_path.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    md_lines = [
        f"# Zero-GPU Fusion Blueprint — `{bp.get('model', safe_stem)}` on `{bp.get('device', '')}`",
        "",
        f"> **Claim boundary**: {_BLUEPRINT_BOUNDARY_NOTE}",
        "",
        "## Kernel Summary",
        "",
        "| Kernel | Backend | Title | SMEM (KB) | Est. Regs | Occupancy | Est. Latency (us) | Feasible |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for row in kernels_summary:
        smem_s = f"{row['est_smem_kb']}/{row['smem_limit_kb']}"
        occ_s = f"{row['est_occupancy_pct']}%"
        feas_s = "no" if row["infeasible"] else "yes"
        md_lines.append(
            f"| `{row['kernel_id']}` | `{row['backend']}` | {row['title']} | {smem_s} | "
            f"{row['est_regs_per_thread']} | {occ_s} | {row['T_fused_us']} | {feas_s} |"
        )
    if not kernels_summary:
        md_lines.append("| — | — | (0 runtime compute kernels) | — | — | — | — | — |")
    md_lines.extend(["", str(bp.get("d2k_agent_prompt") or "").rstrip(), ""])
    d2k_path.write_text("\n".join(md_lines), encoding="utf-8")

    artifacts = {
        "blueprint_json": str(json_path),
        "mermaid": str(mermaid_path),
        "d2k_prompt": str(d2k_path),
    }
    if isinstance(tensorlean_txt, str) and tensorlean_txt.strip():
        lean_path = target_dir / f"{safe_stem}.tensorlean.lean"
        lean_path.write_text(tensorlean_txt.rstrip() + "\n", encoding="utf-8")
        artifacts["tensorlean_spec"] = str(lean_path)
    return artifacts


def check_proofline_blueprint(
    model: Any,
    input_shape: Any,
    *,
    device: str | None = None,
    dtype: str = "bf16",
    train: bool = False,
    max_regs: int = 128,
    emit_tensorlean: bool = False,
    out_dir: str | Path | None = None,
    strict: bool = False,
    require_proofline: bool = False,
    name: str = "proofline_blueprint",
) -> dict[str, Any]:
    """Run 0-GPU `proofline.plan_fusion_blueprint`, validate DAG/finite contracts, and dump review artifacts."""
    pl = torch_guard.load_proofline()
    if pl is None or not hasattr(pl, "plan_fusion_blueprint"):
        if require_proofline or strict:
            return {
                "ok": False,
                "status": "missing_dependency",
                "layer": 4,
                "check": "proofline_blueprint",
                "name": name,
                "error": f"{name}: proofline >= 1.7.0 (plan_fusion_blueprint) is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "info": "proofline >= 1.7.0 not importable; 0-GPU fusion blueprint skipped",
        }

    gpu = _resolve_proofline_gpu(pl, device)
    device_label = getattr(gpu, "name", str(resolve_default_hardware(pl, device)))
    resolved_input = _resolve_proofline_input(pl, input_shape, dtype=dtype)
    bp_kwargs: dict[str, Any] = {
        "gpu": gpu,
        "dtype": dtype,
        "eval_mode": (not train),
        "max_regs_per_thread": int(max_regs),
    }
    try:
        bp_sig = inspect.signature(pl.plan_fusion_blueprint)
        accepts_tensorlean = (
            "emit_tensorlean" in bp_sig.parameters
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in bp_sig.parameters.values())
        )
    except (TypeError, ValueError):
        accepts_tensorlean = bool(emit_tensorlean)
    if accepts_tensorlean:
        bp_kwargs["emit_tensorlean"] = bool(emit_tensorlean)
    bp = pl.plan_fusion_blueprint(model, resolved_input, **bp_kwargs)

    finite_ok, finite_err = _verify_blueprint_finite(bp)
    if not finite_ok:
        return {
            "ok": False,
            "status": "non_finite",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "error": f"{name}: {finite_err}",
        }

    status = str(bp.get("status", "unknown"))
    trace_err = bp.get("trace_error")
    if status == "trace_error" or trace_err:
        return {
            "ok": False,
            "status": "trace_error",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "counterexample": {"status": status, "trace_error": trace_err},
            "error": f"{name}: fusion blueprint trace_error — fix traceability before writing kernels: {trace_err or status}",
        }

    acyclic_ok, cycle_info = _verify_blueprint_dag_acyclic(bp)
    if not acyclic_ok:
        return {
            "ok": False,
            "status": "cyclic_dag",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "counterexample": {"cycle": cycle_info},
            "error": f"{name}: fusion blueprint kernel quotient graph is not a valid DAG ({cycle_info})",
        }

    bp_warnings = [f"{name}: {w}" for w in (bp.get("warnings") or ())]
    if status == "infeasible":
        inf_note = (
            f"{name}: fusion blueprint status='infeasible' — retile BLOCK/halo or adjust --blueprint-max-regs "
            "before writing kernels (est_speedup_x suppressed to 0.0)"
        )
        if not any("status='infeasible'" in w for w in bp_warnings):
            bp_warnings.insert(0, inf_note)

    tensorlean_emitted = bool(bp.get("tensorlean_spec") or bp.get("tensorlean"))
    if emit_tensorlean and not tensorlean_emitted:
        bp_warnings.append(
            f"{name}: --emit-tensorlean requested, but proofline did not emit tensorlean_spec (upgrade to proofline >= 1.8.0)"
        )

    artifacts: dict[str, str] = {}
    if out_dir is not None:
        artifacts = _write_blueprint_artifacts(bp, out_dir, stem=name)

    ok = not (strict and (status == "infeasible" or (emit_tensorlean and not tensorlean_emitted)))
    res: dict[str, Any] = {
        "ok": ok,
        "status": status,
        "layer": 4,
        "check": "proofline_blueprint",
        "name": name,
        "device": bp.get("device", device_label),
        "dtype": dtype,
        "phase": bp.get("phase"),
        "n_ops_unfused": bp.get("n_ops_unfused"),
        "n_kernels_fused": bp.get("n_kernels_fused"),
        "est_speedup_x": bp.get("est_speedup_x"),
        "hbm_reduction_x": bp.get("HBM_reduction_x"),
        "tensorlean_emitted": tensorlean_emitted,
        "kernels_summary": _summarize_blueprint_kernels(bp),
        "warnings": bp_warnings,
        "scope": "heuristic_roofline_capacity_model",
    }
    if artifacts:
        res["artifacts"] = artifacts
    if not ok:
        res["counterexample"] = {"status": status, "warnings": bp_warnings}
        res["error"] = bp_warnings[0] if bp_warnings else f"{name}: blueprint infeasible under --strict"
    return res


def _find_sibling_engine_dir(py_path: Path, explicit_engine_dir: str | Path | None = None) -> Path | None:
    if explicit_engine_dir is not None:
        cand = Path(explicit_engine_dir)
        return cand if cand.exists() else None
    resolved = py_path.resolve()
    for anc in (resolved.parent, *resolved.parents):
        if anc.name == "engine" and anc.is_dir():
            return anc
    if resolved.parent.name == "reference":
        sib = resolved.parent.parent / "engine"
        if sib.is_dir():
            return sib
    direct = resolved.parent / "engine"
    if direct.is_dir():
        return direct
    return None


def _engine_has_operator_changes(engine_dir: Path) -> bool:
    if not engine_dir.exists():
        return False
    op_exts = {".py", ".ptx", ".cu", ".cuh", ".cpp", ".cc"}
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", str(engine_dir)],
            cwd=str(engine_dir.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
            **_WIN_NO_WINDOW,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                rel = line[3:].strip().strip('"')
                if Path(rel).suffix.lower() in op_exts and Path(rel).name != "__init__.py":
                    return True
            return False
    except OSError:
        pass
    if engine_dir.is_file():
        return engine_dir.suffix.lower() in op_exts
    return any(
        p.suffix.lower() in op_exts and p.name != "__init__.py"
        for p in engine_dir.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )


def _default_blueprint_out_dir(py_path: Path, explicit_out_dir: str | Path | None) -> Path | None:
    if explicit_out_dir is not None:
        return Path(explicit_out_dir)
    cwd = Path.cwd().resolve()
    if cwd != _REPO_ROOT.resolve():
        return cwd / "proofline_blueprint"
    resolved_py = py_path.resolve()
    try:
        resolved_py.relative_to(_REPO_ROOT.resolve())
        return None
    except ValueError:
        base = resolved_py.parent.parent if resolved_py.parent.name in {"reference", "engine"} else resolved_py.parent
        return base / "proofline_blueprint"


__all__ = [
    "_BLUEPRINT_BOUNDARY_NOTE",
    "_VERIFY_PTX_BOUNDARY_NOTE",
    "resolve_default_hardware",
    "_resolve_proofline_gpu",
    "_resolve_proofline_input",
    "check_proofline_headroom",
    "check_proofline_blueprint",
    "discover_triton_kernels_ast",
    "check_triton_kernels",
    "check_verify_ptx",
    "_has_verify_ptx_targets",
    "_find_sibling_engine_dir",
    "_engine_has_operator_changes",
    "_default_blueprint_out_dir",
]
