"""Lean formal verification gate + Layer 1 PyTorch guard (`torch_guard` & `colab_runner.sh`)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from rds.compute import proofline as _pl
from rds.solve import symbolic as _sym

sys.dont_write_bytecode = True

CHECKPOINT_EXTS = frozenset({".pt", ".pth", ".safetensors", ".ckpt", ".npz"})
_STEP_MS_RE = re.compile(r"\b(?:STEP_MS|step_ms|ms_per_step)\s*[=:]\s*([0-9]+(?:\.[0-9]+)?)")

evaluate_efficiency_gate = _pl.evaluate_efficiency_gate


def _import_proofline(root: Path | None = None) -> Any:
    return _pl.load_proofline(repo_root=root)


def _import_torch() -> Any:
    try:
        import torch

        return torch
    except ImportError as exc:
        raise RuntimeError("PyTorch is required for Layer 1 torch_guard checks.") from exc


def _collect_tensors(obj: Any, torch: Any) -> list[Any]:
    if isinstance(obj, torch.Tensor):
        return [obj]
    if isinstance(obj, (tuple, list)):
        return [t for item in obj for t in _collect_tensors(item, torch)]
    if isinstance(obj, dict):
        return [t for k in sorted(obj.keys(), key=str) for t in _collect_tensors(obj[k], torch)]
    return []


def check_causal_blindness(fn: Callable[..., Any], state: Any, actions: Any, *, tol: float = 1e-6, num_probes: int = 3) -> dict[str, Any]:
    """Verify strict future-action blindness: d(y_t)/d(a_{>t}) == 0 via autograd + forward perturbation."""
    torch = _import_torch()
    if not isinstance(actions, torch.Tensor) or actions.ndim < 2 or int(actions.shape[1]) < 2:
        shape_s = tuple(actions.shape) if isinstance(actions, torch.Tensor) else type(actions).__name__
        return {"ok": False, "max_future_grad_leak": float("nan"), "tol": tol, "errors": [f"Causal blindness requires action length T >= 2 (got {shape_s})"]}
    a = actions.detach().clone().requires_grad_(True)
    seq_len = int(a.shape[1])
    all_time_outs = [(i, yt) for i, yt in enumerate(_collect_tensors(fn(state, a), torch)) if yt.ndim >= 2 and int(yt.shape[1]) == seq_len]
    if not all_time_outs:
        return {"ok": False, "max_future_grad_leak": float("nan"), "tol": tol, "errors": [f"No time-indexed (dim 1 == {seq_len}) output tensor"]}
    errors = [f"Detached time-indexed output[{i}] cannot be certified causally blind via autograd" for i, yt in all_time_outs if yt.is_floating_point() and not yt.requires_grad]
    time_outs = [yt for _, yt in all_time_outs if yt.requires_grad]
    max_leak, probes = 0.0, max(1, int(num_probes))
    for p_idx in range(probes):
        gen = torch.Generator().manual_seed(1337 + p_idx * 997)
        for t in range(seq_len - 1):
            terms = [(yt[:, t] * torch.randn(yt[:, t].shape, generator=gen, dtype=torch.float32).to(device=yt.device, dtype=yt.dtype)).sum() for yt in time_outs]
            if not terms:
                continue
            if a.grad is not None:
                a.grad.zero_()
            loss = terms[0]
            for tr in terms[1:]:
                loss = loss + tr
            loss.backward(retain_graph=(p_idx < probes - 1) or (t < seq_len - 2))
            if a.grad is not None:
                max_leak = max(max_leak, float(a.grad[:, t + 1 :].abs().max().item()))
    base_snaps = [yt.detach().clone() for _, yt in all_time_outs]
    p_gen = torch.Generator().manual_seed(4242)
    with torch.no_grad():
        for t in range(seq_len - 1):
            raw_d = torch.randn(actions[:, t + 1 :].shape, generator=p_gen, dtype=torch.float32).to(device=actions.device, dtype=actions.dtype)
            step = torch.where(raw_d >= 0, raw_d.abs().clamp(min=0.5), -raw_d.abs().clamp(min=0.5))
            for sign in (1.0, -1.0):
                a_pert = actions.detach().clone()
                a_pert[:, t + 1 :] = a_pert[:, t + 1 :] + sign * step
                pert_outs = [yt for yt in _collect_tensors(fn(state, a_pert), torch) if yt.ndim >= 2 and int(yt.shape[1]) == seq_len]
                for b_yt, p_yt in zip(base_snaps, pert_outs):
                    if tuple(b_yt.shape) == tuple(p_yt.shape) and b_yt.numel():
                        if b_yt.is_floating_point() or p_yt.is_floating_point():
                            max_leak = max(max_leak, float((p_yt[:, : t + 1] - b_yt[:, : t + 1]).abs().max().item()))
                        elif bool((p_yt[:, : t + 1] != b_yt[:, : t + 1]).any().item()):
                            max_leak = max(max_leak, 1.0)
    if not math.isfinite(max_leak) or max_leak > tol:
        errors.append(f"Causal leak d(y_t)/d(a_>t)={max_leak:.3e} > {tol:.3e}")
    return {"ok": not errors, "max_future_grad_leak": max_leak, "tol": tol, "errors": errors}


def check_zero_residual_fixed_point(step_fn: Callable[..., Any], c: Any, *, zero_e: Any = None, tol: float = 1e-6) -> dict[str, Any]:
    """Verify g(c_k, 0) == 0 fixed-point invariant for residual/cancellation loops."""
    torch = _import_torch()
    out = step_fn(c, torch.zeros_like(c) if zero_e is None else zero_e)
    out = out[0] if isinstance(out, (tuple, list)) else out
    err = float(out.detach().abs().max().item())
    ok = math.isfinite(err) and err <= tol
    return {"ok": ok, "max_zero_residual": err, "tol": tol, "errors": [] if ok else [f"Zero-residual violation |g(c,0)|={err:.3e} > {tol:.3e}"]}


def run_module_invariants(py_module: Path) -> dict[str, Any]:
    """Load a Python module and execute any exported `rds_check_*` invariant hooks."""
    p = Path(py_module)
    if not p.is_file():
        return {"ok": False, "module": str(p), "errors": [f"Python module not found: {p}"]}
    spec = importlib.util.spec_from_file_location("_rds_target_mod", p)
    if not spec or not spec.loader:
        return {"ok": False, "module": str(p), "errors": [f"Cannot load spec: {p}"]}
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_rds_target_mod"] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        return {"ok": False, "module": str(p), "errors": [f"Import failed: {type(exc).__name__}: {exc}"]}

    results, errors = {}, []
    for name in sorted(n for n in dir(mod) if n.startswith("rds_check_") and callable(getattr(mod, n))):
        try:
            res = getattr(mod, name)()
            ok = bool(res.get("ok", True)) if isinstance(res, dict) else bool(res is not False)
            results[name] = res if isinstance(res, dict) else {"ok": ok}
            if not ok:
                errors.append(f"{name} failed: {results[name].get('errors') or results[name]}")
        except Exception as exc:
            errors.append(f"{name} raised {type(exc).__name__}: {exc}")
            results[name] = {"ok": False, "error": str(exc)}
    return {"ok": not errors, "module": str(p), "hooks": results, "errors": errors}


def _copy_pack(repo: Path, stage: Path, pack_paths: list[str]) -> None:
    def _ignore(folder: str, names: list[str]) -> set[str]:
        return {n for n in names if n in {"__pycache__", ".git"} or n.endswith(".pyc") or (Path(folder) / n).is_symlink()}

    for group in pack_paths:
        for part in group.split(","):
            part = part.strip()
            for entry in ([part] if (repo / part).exists() else part.split()):
                rel = Path(entry)
                src = repo / rel
                if rel.anchor or ".." in rel.parts or not src.resolve().is_relative_to(repo):
                    raise ValueError(f"pack path must be relative to repo: {rel}")
                if not src.exists():
                    raise FileNotFoundError(f"pack path missing: {rel}")
                if rel.name in _ignore(str(src.parent), [rel.name]):
                    raise ValueError(f"pack path is a cache or symlink: {rel}")
                dest = stage / rel
                if src.is_dir():
                    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=_ignore)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dest)


def _run_smoke(
    entry: Path, cwd: Path, out_dir: Path, *, isolated: bool, smoke_args: list[str] | None,
    expect_ckpt: bool, expect_json: bool, python_exe: str, timeout: int,
) -> dict[str, Any]:
    cmd = [python_exe, "-E", "-s", "-X", "utf8", "-B"]
    if isolated:
        bootstrap = (
            "import runpy, sys; from pathlib import Path; sys.argv.pop(0); "
            "sys.path[:0] = [str(Path(sys.argv[0]).parent), str(Path.cwd())]; "
            "runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        cmd.extend(["-I", "-c", bootstrap])
    cmd.extend([str(entry), *(smoke_args if smoke_args is not None else ["--smoke"]), "--out-dir", str(out_dir)])
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    if isolated:
        env.update(COLAB_DATA_DIR=str(cwd / "data"), COLAB_OUT_DIR=str(out_dir))
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"isolated smoke timed out after {timeout}s") from exc
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    if proc.returncode:
        raise RuntimeError(f"isolated smoke failed (rc={proc.returncode}):\n{(proc.stdout + proc.stderr)[-1500:]}")
    files = [p for p in out_dir.rglob("*") if p.is_file() and not p.is_symlink() and p.stat().st_size > 0]
    ckpts = [p for p in files if p.suffix.lower() in CHECKPOINT_EXTS]
    jsons = [p for p in files if p.suffix == ".json"]
    step_ms: float | None = None
    for path in jsons:
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise RuntimeError(f"smoke gate failed: invalid JSON in {path.relative_to(out_dir)}") from exc
        if step_ms is None and isinstance(obj, dict):
            for key in ("step_ms", "ms_per_step", "smoke_step_ms"):
                if isinstance(val := obj.get(key), (int, float)) and val > 0:
                    step_ms = float(val)
                    break
    if step_ms is None and (m := _STEP_MS_RE.search(proc.stdout or "")):
        step_ms = float(m.group(1))
    if expect_ckpt and not ckpts:
        raise RuntimeError("smoke gate failed: --expect-ckpt set but zero non-empty checkpoint files were written")
    if expect_json and not jsons:
        raise RuntimeError("smoke gate failed: --expect-json set but zero valid non-empty .json files were written")
    return {"ok": True, "ckpts": len(ckpts), "jsons": len(jsons), "step_ms": step_ms, "wall_ms": wall_ms}


def run_isolated_smoke(
    script: str | Path, *, repo_root: str | Path | None = None, pack_paths: list[str] | None = None,
    smoke_args: list[str] | None = None, expect_ckpt: bool = False, expect_json: bool = False,
    python_exe: str = sys.executable, timeout: int = 300,
) -> dict[str, Any]:
    repo = Path(repo_root).resolve() if repo_root is not None else Path.cwd().resolve()
    entry = (repo / script).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        stage, out_dir = Path(tmp) / "stage", Path(tmp) / "smoke_out"
        stage.mkdir()
        out_dir.mkdir()
        if pack_paths:
            _copy_pack(repo, stage, pack_paths)
            if not entry.is_relative_to(repo) or not (stage / entry.relative_to(repo)).is_file():
                raise FileNotFoundError(f"entry script not in packed stage: {script}")
            entry, cwd = stage / entry.relative_to(repo), stage
        elif not entry.is_file():
            raise FileNotFoundError(f"entry script missing: {script}")
        else:
            cwd = repo
        return _run_smoke(
            entry, cwd, out_dir, isolated=bool(pack_paths), smoke_args=smoke_args,
            expect_ckpt=expect_ckpt, expect_json=expect_json, python_exe=python_exe, timeout=timeout,
        )


def compute_safe_vram_fraction(total_vram_gb: float, *, max_fraction: float = 0.50, min_free_gb: float = 6.0) -> float:
    """Compute safe per-process CUDA memory fraction leaving >=min_free_gb for desktop/WDDM."""
    if total_vram_gb <= 0:
        return max(0.10, min(1.0, float(max_fraction)))
    return round(max(0.10, min(float(max_fraction), (float(total_vram_gb) - float(min_free_gb)) / float(total_vram_gb))), 4)


def enforce_windows_vram_guard(*, max_fraction: float = 0.50, min_free_gb: float = 6.0, device: int = 0) -> dict[str, Any]:
    """Enforce CUDA per-process memory cap on Windows to prevent WDDM shared-VRAM freeze."""
    if os.name != "nt":
        return {"ok": True, "applied": False, "reason": "non-windows"}
    raw_override = os.environ.get("RDS_LOCAL_VRAM_FRACTION", "").strip()
    eff_max = float(raw_override) if raw_override else float(max_fraction)
    eff_free = float(os.environ.get("RDS_LOCAL_VRAM_MIN_FREE_GB", str(min_free_gb)))
    try:
        import torch
    except ImportError:
        return {"ok": True, "applied": False, "reason": "torch_missing"}
    if not torch.cuda.is_available():
        return {"ok": True, "applied": False, "reason": "cuda_unavailable"}
    total_gb = float(torch.cuda.get_device_properties(device).total_memory) / (1024.0 ** 3)
    frac = compute_safe_vram_fraction(total_gb, max_fraction=eff_max, min_free_gb=eff_free)
    torch.cuda.set_per_process_memory_fraction(frac, device=device)
    return {"ok": True, "applied": True, "device": device, "total_vram_gb": round(total_gb, 2), "fraction": frac}


def enforce_local_resource_guard(
    *, max_cpu_fraction: float = 0.50, min_free_cores: int = 4, max_vram_fraction: float = 0.50,
    min_free_vram_gb: float = 6.0, device: int = 0, lower_priority: bool = True,
) -> dict[str, Any]:
    """Enforce cross-device CPU thread cap, low process priority, and CUDA VRAM headroom."""
    cpu_total = max(1, int(os.cpu_count() or 4))
    env_cpu = os.environ.get("RDS_MAX_CPU_THREADS", "").strip()
    if env_cpu.isdigit() and int(env_cpu) > 0:
        cpu_threads = min(int(env_cpu), cpu_total)
    else:
        frac_t = max(1, int(cpu_total * max(0.10, min(1.0, float(max_cpu_fraction)))))
        cpu_threads = max(1, min(frac_t, cpu_total - int(min_free_cores))) if cpu_total > min_free_cores else max(1, cpu_total // 2)
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "TORCH_NUM_THREADS"):
        os.environ[var] = str(cpu_threads)

    priority_set = False
    if lower_priority:
        try:
            if os.name == "nt":
                import ctypes

                priority_set = bool(ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000))
            elif hasattr(os, "nice"):
                os.nice(10)
                priority_set = True
        except Exception:
            priority_set = False

    torch_threads_set = False
    try:
        import torch

        torch.set_num_threads(cpu_threads)
        torch_threads_set = True
    except Exception:
        pass
    return {
        "ok": True, "cpu_total": cpu_total, "cpu_threads": cpu_threads,
        "torch_threads_set": torch_threads_set, "priority_lowered": priority_set,
        "vram": enforce_windows_vram_guard(max_fraction=max_vram_fraction, min_free_gb=min_free_vram_gb, device=device),
    }


def check_local_vram_guard(py_path: Path) -> dict[str, Any]:
    """Static check ensuring local Windows CUDA scripts cap VRAM against WDDM spillover."""
    p = Path(py_path)
    if not p.is_file():
        return {"ok": False, "errors": [f"file not found: {p}"]}
    src = p.read_text(encoding="utf-8-sig", errors="replace")
    uses_cuda = ("torch" in src) and any(tok in src for tok in (".cuda(", 'device("cuda', "device('cuda", "torch.cuda.", '"cuda"', "'cuda'"))
    if not uses_cuda:
        return {"ok": True, "checked": True, "uses_cuda": False, "errors": []}
    if any(tok in src for tok in ("set_per_process_memory_fraction", "enforce_windows_vram_guard", "enforce_local_resource_guard")):
        return {"ok": True, "checked": True, "uses_cuda": True, "errors": []}
    return {
        "ok": False, "checked": True, "uses_cuda": True,
        "errors": [
            f"{p.name}: local CUDA PyTorch script lacks `torch.cuda.set_per_process_memory_fraction(0.50)` "
            "(or `enforce_local_resource_guard()` / `enforce_windows_vram_guard()`)."
        ],
    }


def check_local_resource_guard(py_path: Path) -> dict[str, Any]:
    """Static check ensuring local PyTorch scripts cap both CUDA VRAM and CPU threads."""
    res = check_local_vram_guard(py_path)
    p = Path(py_path)
    if not p.is_file():
        return res
    src = p.read_text(encoding="utf-8-sig", errors="replace")
    has_heavy_cpu = any(tok in src for tok in ("torch", "DataLoader", "ProcessPoolExecutor"))
    has_cpu_cap = any(tok in src for tok in ("set_num_threads", "OMP_NUM_THREADS", "enforce_local_resource_guard"))
    res["cpu_guarded"] = (not has_heavy_cpu) or has_cpu_cap
    if has_heavy_cpu and not has_cpu_cap:
        res.setdefault("warnings", []).append(f"{p.name}: consider calling `enforce_local_resource_guard()` or `torch.set_num_threads(...)`.")
    return res


def run_formal_gate(
    *, mode: str = "solve", py_modules: list[Path] | None = None, z3_checks: list[Path] | None = None,
    lean_files: list[Path] | None = None, code_refs: list[str] | None = None,
    smoke_step_ms: float | None = None, floor_step_ms: float | None = None, est_total_min: float = 0.0,
    max_floor_ratio: float = 3.0, min_gate_min: float = 15.0, external_bottleneck: str = "",
    objective: str = "balanced", peak_vram_gb: float | None = None, vram_cap_gb: float | None = None,
    disable_vram_tradeoff: bool = False, data_fill: str = "natural", run_lean_compiler: bool = False,
    strict: bool = False, root: Path | None = None,
) -> dict[str, Any]:
    """Execute PyTorch/Z3/Lean formal checks + Proofline efficiency / VRAM gate."""
    report: dict[str, Any] = {"mode": mode, "ok": True, "layers": {}, "errors": [], "warnings": []}
    if py_modules:
        l1 = [run_module_invariants(p) for p in py_modules]
        report["layers"]["pytorch"] = l1
        for item in l1:
            if not item["ok"]:
                report["errors"].extend(item.get("errors") or [f"PyTorch check failed: {item['module']}"])
    if z3_checks:
        l2 = [_sym.run_z3_check(p) for p in z3_checks]
        report["layers"]["z3"] = l2
        for item in l2:
            if not item["ok"]:
                report["errors"].append(f"Z3 failed ({item['script']}): {item.get('error') or item.get('stderr')}")
    if lean_files:
        l3 = [_sym.verify_lean_file(p, mode=mode, run_compiler=run_lean_compiler) for p in lean_files]
        report["layers"]["lean"] = l3
        for item in l3:
            report["errors"].extend(item.get("errors") or [])
            report["warnings"].extend(item.get("warnings") or [])
    if code_refs:
        cr = _sym.verify_code_refs(code_refs, root=root)
        report["layers"]["code_refs"] = cr
        report["errors"].extend(cr.get("errors") or [])

    has_vram_or_fill = (peak_vram_gb is not None and vram_cap_gb is not None) or (data_fill or "natural").strip().lower() != "natural"
    if smoke_step_ms is not None or floor_step_ms is not None or external_bottleneck or has_vram_or_fill:
        eff = _pl.evaluate_efficiency_gate(
            smoke_step_ms=smoke_step_ms, floor_step_ms=floor_step_ms, est_total_min=est_total_min,
            max_floor_ratio=max_floor_ratio, min_gate_min=min_gate_min, external_bottleneck=external_bottleneck,
            objective=objective, peak_vram_gb=peak_vram_gb, vram_cap_gb=vram_cap_gb,
            disable_vram_tradeoff=disable_vram_tradeoff, data_fill=data_fill,
        )
        report["layers"]["efficiency"] = eff
        if eff.get("distribution_warning"):
            (report["errors"] if strict else report["warnings"]).append(eff["distribution_warning"])
        if eff.get("vram_advisory"):
            report["warnings"].append(eff["vram_advisory"])
        if not eff["ok"]:
            if eff.get("action") == "vram_oom_blocked":
                report["errors"].append(f"VRAM gate blocked: peak {eff['peak_vram_gb']} GB > cap {eff['vram_cap_gb']} GB (objective={eff['objective']}).")
            else:
                report["errors"].append(f"Efficiency gate blocked: step {eff['smoke_step_ms']} ms is {eff['ratio']}x floor {eff['floor_step_ms']} ms (> {eff['max_floor_ratio']}x).")

    report["ok"] = not report["errors"]
    return report


def main_torch_guard(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Layer 1 PyTorch invariants, VRAM guard, and isolated smoke.")
    ap.add_argument("--py-module", type=Path, default=None)
    ap.add_argument("--check-vram-guard", type=Path, default=None)
    ap.add_argument("--smoke-script", default=None)
    ap.add_argument("--repo-root", default=None)
    ap.add_argument("--pack", nargs="*", default=None)
    ap.add_argument("--smoke-args", default="--smoke")
    ap.add_argument("--expect-ckpt", action="store_true")
    ap.add_argument("--expect-json", action="store_true")
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args(argv)
    if args.check_vram_guard:
        res = check_local_vram_guard(args.check_vram_guard)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    if args.smoke_script:
        try:
            res = run_isolated_smoke(
                args.smoke_script, repo_root=args.repo_root, pack_paths=args.pack,
                smoke_args=shlex.split(args.smoke_args), expect_ckpt=args.expect_ckpt,
                expect_json=args.expect_json, timeout=args.timeout,
            )
            print(json.dumps(res))
            return 0
        except (RuntimeError, ValueError, OSError) as exc:
            print(exc, file=sys.stderr)
            return 1
    if args.py_module:
        res = run_module_invariants(args.py_module)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    ap.error("provide --py-module, --check-vram-guard, or --smoke-script")
    return 2
