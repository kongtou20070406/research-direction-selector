"""Layer 1 PyTorch invariants: fwd/bwd parity with anti-zero signal guard, causal blindness, zero-residual fixed point."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True

CHECKPOINT_EXTS = {".pt", ".pth", ".safetensors", ".ckpt", ".npz"}


def _import_torch():
    try:
        import torch

        return torch
    except ImportError as exc:
        raise RuntimeError("PyTorch is required for torch_guard checks.") from exc


def check_parity(
    ref_fn: Callable,
    cand_fn: Callable,
    inputs: tuple,
    *,
    atol: float = 1e-4,
    rtol: float = 1e-4,
    min_signal: float = 1e-3,
    check_backward: bool = True,
) -> dict:
    """Verify forward & backward numerical parity while rejecting near-zero degenerate outputs/grads."""
    torch = _import_torch()
    ref_in = tuple(x.detach().clone().requires_grad_(check_backward and x.is_floating_point()) if isinstance(x, torch.Tensor) else x for x in inputs)
    cand_in = tuple(x.detach().clone().requires_grad_(check_backward and x.is_floating_point()) if isinstance(x, torch.Tensor) else x for x in inputs)

    y_ref = ref_fn(*ref_in)
    y_cand = cand_fn(*cand_in)
    if isinstance(y_ref, (tuple, list)):
        y_ref = y_ref[0]
    if isinstance(y_cand, (tuple, list)):
        y_cand = y_cand[0]

    errors: list[str] = []
    if not torch.isfinite(y_ref).all() or not torch.isfinite(y_cand).all():
        errors.append("Non-finite (NaN/Inf) value in forward output")
    sig_fwd = float(y_ref.detach().abs().max().item()) if y_ref.numel() else 0.0
    if sig_fwd < min_signal:
        errors.append(f"Degenerate near-zero forward signal: max|y_ref|={sig_fwd:.3e} < min_signal={min_signal:.3e}")
    fwd_diff = float((y_ref.detach() - y_cand.detach()).abs().max().item()) if y_ref.numel() else 0.0
    if not torch.allclose(y_ref.detach(), y_cand.detach(), atol=atol, rtol=rtol):
        errors.append(f"Forward parity failed: max_abs_diff={fwd_diff:.3e} (atol={atol}, rtol={rtol})")

    bwd_diff = 0.0
    if check_backward and y_ref.requires_grad and y_cand.requires_grad:
        w = torch.randn_like(y_ref)
        (y_ref * w).sum().backward()
        (y_cand * w).sum().backward()
        for idx, (xr, xc) in enumerate(zip(ref_in, cand_in)):
            if not isinstance(xr, torch.Tensor) or not xr.requires_grad:
                continue
            if xr.grad is None or xc.grad is None:
                errors.append(f"Missing gradient on input[{idx}]")
                continue
            gsig = float(xr.grad.abs().max().item())
            if gsig < min_signal:
                errors.append(f"Degenerate near-zero grad on input[{idx}]: max|grad|={gsig:.3e} < {min_signal:.3e}")
            gdiff = float((xr.grad - xc.grad).abs().max().item())
            bwd_diff = max(bwd_diff, gdiff)
            if not torch.allclose(xr.grad, xc.grad, atol=atol, rtol=rtol):
                errors.append(f"Backward parity failed on input[{idx}]: max_abs_diff={gdiff:.3e}")

    return {"ok": not errors, "fwd_max_diff": fwd_diff, "bwd_max_diff": bwd_diff, "fwd_signal": sig_fwd, "errors": errors}


def check_causal_blindness(fn: Callable, state, actions, *, tol: float = 1e-6) -> dict:
    """Verify strict future-action blindness: d(y_t)/d(a_{>t}) == 0 along time axis 1."""
    torch = _import_torch()
    a = actions.detach().clone().requires_grad_(True)
    y = fn(state, a)
    if isinstance(y, (tuple, list)):
        y = y[0]
    T = int(a.shape[1])
    max_leak = 0.0
    for t in range(T - 1):
        if a.grad is not None:
            a.grad.zero_()
        loss = y[:, t].sum()
        loss.backward(retain_graph=(t < T - 2))
        if a.grad is not None:
            leak = float(a.grad[:, t + 1 :].abs().max().item())
            max_leak = max(max_leak, leak)
    ok = math.isfinite(max_leak) and max_leak <= tol
    return {"ok": ok, "max_future_grad_leak": max_leak, "tol": tol, "errors": [] if ok else [f"Causal leak d(y_t)/d(a_>t)={max_leak:.3e} > {tol:.3e}"]}


def check_zero_residual_fixed_point(step_fn: Callable, c, *, zero_e=None, tol: float = 1e-6) -> dict:
    """Verify g(c_k, 0) == 0 fixed-point invariant for residual/cancellation loops."""
    torch = _import_torch()
    e0 = torch.zeros_like(c) if zero_e is None else zero_e
    out = step_fn(c, e0)
    if isinstance(out, (tuple, list)):
        out = out[0]
    err = float(out.detach().abs().max().item())
    ok = math.isfinite(err) and err <= tol
    return {"ok": ok, "max_zero_residual": err, "tol": tol, "errors": [] if ok else [f"Zero-residual violation |g(c,0)|={err:.3e} > {tol:.3e}"]}


def run_module_invariants(py_module: Path) -> dict:
    """Load a Python module and execute any exported `rds_check_*` invariant hooks or smoke check."""
    if not py_module.is_file():
        return {"ok": False, "module": str(py_module), "errors": [f"Python module not found: {py_module}"]}
    spec = importlib.util.spec_from_file_location("_rds_target_mod", py_module)
    if not spec or not spec.loader:
        return {"ok": False, "module": str(py_module), "errors": [f"Cannot load spec: {py_module}"]}
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_rds_target_mod"] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        return {"ok": False, "module": str(py_module), "errors": [f"Import failed: {type(exc).__name__}: {exc}"]}

    hooks = sorted(name for name in dir(mod) if name.startswith("rds_check_") and callable(getattr(mod, name)))
    results, errors = {}, []
    for name in hooks:
        try:
            res = getattr(mod, name)()
            ok = bool(res.get("ok", True)) if isinstance(res, dict) else bool(res is not False)
            results[name] = res if isinstance(res, dict) else {"ok": ok}
            if not ok:
                errors.append(f"{name} failed: {results[name].get('errors') or results[name]}")
        except Exception as exc:
            errors.append(f"{name} raised {type(exc).__name__}: {exc}")
            results[name] = {"ok": False, "error": str(exc)}
    return {"ok": not errors, "module": str(py_module), "hooks": results, "errors": errors}


def _copy_pack(repo: Path, stage: Path, pack_paths: list[str]) -> None:
    def ignore(folder, names):
        return {n for n in names if n in {"__pycache__", ".git"} or n.endswith(".pyc") or (Path(folder) / n).is_symlink()}

    for group in pack_paths:
        for part in group.split(","):
            part = part.strip()
            entries = [part] if (repo / part).exists() else part.split()
            for entry in entries:
                rel = Path(entry)
                src = repo / rel
                if rel.anchor or ".." in rel.parts or not src.resolve().is_relative_to(repo):
                    raise ValueError(f"pack path must be relative to repo: {rel}")
                if not src.exists():
                    raise FileNotFoundError(f"pack path missing: {rel}")
                if rel.name in ignore(src.parent, [rel.name]):
                    raise ValueError(f"pack path is a cache or symlink: {rel}")
                dest = stage / rel
                if src.is_dir():
                    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=ignore)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dest)


def _run_smoke(entry, cwd, out_dir, *, isolated, smoke_args, expect_ckpt, expect_json, python_exe, timeout):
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
    import re
    import time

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
                val = obj.get(key)
                if isinstance(val, (int, float)) and val > 0:
                    step_ms = float(val)
                    break
    if step_ms is None:
        m = re.search(r"\b(?:STEP_MS|step_ms|ms_per_step)\s*[=:]\s*([0-9]+(?:\.[0-9]+)?)", proc.stdout or "")
        if m:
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
) -> dict:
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
            entry = stage / entry.relative_to(repo)
        elif not entry.is_file():
            raise FileNotFoundError(f"entry script missing: {script}")
        return _run_smoke(
            entry, stage if pack_paths else repo, out_dir, isolated=bool(pack_paths),
            smoke_args=smoke_args, expect_ckpt=expect_ckpt, expect_json=expect_json,
            python_exe=python_exe, timeout=timeout,
        )


def compute_safe_vram_fraction(total_vram_gb: float, *, max_fraction: float = 0.50, min_free_gb: float = 6.0) -> float:
    """Compute a safe per-process CUDA memory fraction leaving >=min_free_gb for desktop/WDDM."""
    if total_vram_gb <= 0:
        return max(0.10, min(1.0, float(max_fraction)))
    headroom_frac = (float(total_vram_gb) - float(min_free_gb)) / float(total_vram_gb)
    return round(max(0.10, min(float(max_fraction), headroom_frac)), 4)


def enforce_windows_vram_guard(*, max_fraction: float = 0.50, min_free_gb: float = 6.0, device: int = 0) -> dict:
    """Enforce CUDA per-process memory cap on Windows to prevent WDDM shared-VRAM desktop freeze."""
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
    *,
    max_cpu_fraction: float = 0.50,
    min_free_cores: int = 4,
    max_vram_fraction: float = 0.50,
    min_free_vram_gb: float = 6.0,
    device: int = 0,
    lower_priority: bool = True,
) -> dict:
    """Enforce cross-device CPU thread cap, low process priority, and CUDA VRAM headroom for smooth desktop use."""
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

                handle = ctypes.windll.kernel32.GetCurrentProcess()
                priority_set = bool(ctypes.windll.kernel32.SetPriorityClass(handle, 0x00004000))  # BELOW_NORMAL_PRIORITY_CLASS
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

    vram_info = enforce_windows_vram_guard(max_fraction=max_vram_fraction, min_free_gb=min_free_vram_gb, device=device)
    return {
        "ok": True,
        "cpu_total": cpu_total,
        "cpu_threads": cpu_threads,
        "torch_threads_set": torch_threads_set,
        "priority_lowered": priority_set,
        "vram": vram_info,
    }


def check_local_resource_guard(py_path: Path) -> dict:
    """Static check ensuring local PyTorch scripts cap both CUDA VRAM (WDDM) and CPU threads."""
    res = check_local_vram_guard(py_path)
    p = Path(py_path)
    if not p.is_file():
        return res
    src = p.read_text(encoding="utf-8-sig", errors="replace")
    has_heavy_cpu = ("torch" in src or "DataLoader" in src or "ProcessPoolExecutor" in src)
    has_cpu_cap = any(tok in src for tok in ("set_num_threads", "OMP_NUM_THREADS", "enforce_local_resource_guard"))
    res["cpu_guarded"] = (not has_heavy_cpu) or has_cpu_cap
    if has_heavy_cpu and not has_cpu_cap:
        res.setdefault("warnings", []).append(
            f"{p.name}: consider calling `enforce_local_resource_guard()` or `torch.set_num_threads(...)` to keep desktop responsive."
        )
    return res


def check_local_vram_guard(py_path: Path) -> dict:
    """Static check ensuring local Windows CUDA PyTorch scripts cap VRAM against WDDM spillover."""
    p = Path(py_path)
    if not p.is_file():
        return {"ok": False, "errors": [f"file not found: {p}"]}
    src = p.read_text(encoding="utf-8-sig", errors="replace")
    uses_cuda = ("torch" in src) and any(tok in src for tok in (".cuda(", 'device("cuda', "device('cuda", "torch.cuda.", '"cuda"', "'cuda'"))
    if not uses_cuda:
        return {"ok": True, "checked": True, "uses_cuda": False, "errors": []}
    has_guard = ("set_per_process_memory_fraction" in src) or ("enforce_windows_vram_guard" in src)
    if has_guard:
        return {"ok": True, "checked": True, "uses_cuda": True, "errors": []}
    return {
        "ok": False,
        "checked": True,
        "uses_cuda": True,
        "errors": [
            f"{p.name}: local CUDA PyTorch script lacks `torch.cuda.set_per_process_memory_fraction(0.50)` "
            "(or `enforce_windows_vram_guard()`) to reserve >=4-6 GB and avoid Windows WDDM shared-VRAM stall."
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Layer 1 PyTorch parity, invariants, VRAM guard, and isolated preflight smoke.")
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
    ap.error("provide --py-module or --smoke-script")


if __name__ == "__main__":
    raise SystemExit(main())
