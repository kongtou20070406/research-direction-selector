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


def _collect_tensors(obj, torch) -> list:
    if isinstance(obj, torch.Tensor):
        return [obj]
    if isinstance(obj, (tuple, list)):
        out = []
        for item in obj:
            out.extend(_collect_tensors(item, torch))
        return out
    if isinstance(obj, dict):
        out = []
        for k in sorted(obj.keys(), key=str):
            out.extend(_collect_tensors(obj[k], torch))
        return out
    return []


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
    """Verify forward & backward numerical parity across all output tensors while rejecting detached/degenerate grads."""
    torch = _import_torch()
    if check_backward:
        for fn in (ref_fn, cand_fn):
            if isinstance(fn, torch.nn.Module):
                for p in fn.parameters():
                    p.grad = None
    ref_in = tuple(x.detach().clone().requires_grad_(check_backward and x.is_floating_point()) if isinstance(x, torch.Tensor) else x for x in inputs)
    cand_in = tuple(x.detach().clone().requires_grad_(check_backward and x.is_floating_point()) if isinstance(x, torch.Tensor) else x for x in inputs)

    y_ref_raw = ref_fn(*ref_in)
    y_cand_raw = cand_fn(*cand_in)
    ref_ts = _collect_tensors(y_ref_raw, torch)
    cand_ts = _collect_tensors(y_cand_raw, torch)

    errors: list[str] = []
    if not ref_ts:
        errors.append("Reference function returned no tensor outputs")
    if len(ref_ts) != len(cand_ts):
        errors.append(f"Output tensor count mismatch: ref={len(ref_ts)} vs cand={len(cand_ts)}")

    sig_fwd = 0.0
    fwd_diff = 0.0
    paired = list(zip(ref_ts, cand_ts))
    for k, (yr, yc) in enumerate(paired):
        if tuple(yr.shape) != tuple(yc.shape):
            errors.append(f"Forward shape mismatch on output[{k}]: ref={tuple(yr.shape)} vs cand={tuple(yc.shape)}")
            continue
        if not torch.isfinite(yr).all() or not torch.isfinite(yc).all():
            errors.append(f"Non-finite (NaN/Inf) value in forward output[{k}]")
        if yr.numel():
            sig_fwd = max(sig_fwd, float(yr.detach().abs().max().item()))
            diff_k = float((yr.detach() - yc.detach()).abs().max().item())
            fwd_diff = max(fwd_diff, diff_k)
            if not torch.allclose(yr.detach(), yc.detach(), atol=atol, rtol=rtol):
                errors.append(f"Forward parity failed on output[{k}]: max_abs_diff={diff_k:.3e} (atol={atol}, rtol={rtol})")
    if paired and sig_fwd < min_signal:
        errors.append(f"Degenerate near-zero forward signal: max|y_ref|={sig_fwd:.3e} < min_signal={min_signal:.3e}")

    bwd_diff = 0.0
    has_diff_inputs = any(isinstance(x, torch.Tensor) and x.requires_grad for x in ref_in)
    if check_backward and paired:
        diff_pairs: list[tuple[int, object, object]] = []
        for k, (yr, yc) in enumerate(paired):
            if tuple(yr.shape) != tuple(yc.shape) or not yr.is_floating_point():
                continue
            if yr.requires_grad != yc.requires_grad:
                errors.append(f"Detached/mismatched gradient on output[{k}]: ref.requires_grad={yr.requires_grad} vs cand.requires_grad={yc.requires_grad}")
            elif yr.requires_grad and yc.requires_grad:
                diff_pairs.append((k, yr, yc))
        if not diff_pairs:
            if not any("Detached/mismatched gradient" in e for e in errors):
                errors.append("No differentiable output tensors for backward parity check (check_backward=True)")
        else:
            gen = torch.Generator()
            gen.manual_seed(2026)
            loss_r = None
            loss_c = None
            for _, yr, yc in diff_pairs:
                w = torch.randn(yr.shape, generator=gen, dtype=torch.float32).to(device=yr.device, dtype=yr.dtype)
                tr = (yr * w).sum()
                tc = (yc * w.to(device=yc.device, dtype=yc.dtype)).sum()
                loss_r = tr if loss_r is None else (loss_r + tr)
                loss_c = tc if loss_c is None else (loss_c + tc)
            loss_r.backward()
            loss_c.backward()
            if has_diff_inputs:
                for idx, (xr, xc) in enumerate(zip(ref_in, cand_in)):
                    if not isinstance(xr, torch.Tensor) or not xr.requires_grad:
                        continue
                    if xr.grad is None and xc.grad is None:
                        errors.append(f"Missing gradient on input[{idx}] (both ref and cand)")
                        continue
                    if xr.grad is None or xc.grad is None:
                        errors.append(f"Missing gradient on input[{idx}]: ref_grad={xr.grad is not None}, cand_grad={xc.grad is not None}")
                        continue
                    gsig = float(xr.grad.abs().max().item())
                    if gsig < min_signal:
                        errors.append(f"Degenerate near-zero grad on input[{idx}]: max|grad|={gsig:.3e} < {min_signal:.3e}")
                    gdiff = float((xr.grad - xc.grad).abs().max().item())
                    bwd_diff = max(bwd_diff, gdiff)
                    if not torch.allclose(xr.grad, xc.grad, atol=atol, rtol=rtol):
                        errors.append(f"Backward parity failed on input[{idx}]: max_abs_diff={gdiff:.3e}")
            elif isinstance(ref_fn, torch.nn.Module) and isinstance(cand_fn, torch.nn.Module):
                ref_params = [(n, p) for n, p in ref_fn.named_parameters() if p.requires_grad]
                cand_params = [(n, p) for n, p in cand_fn.named_parameters() if p.requires_grad]
                if len(ref_params) != len(cand_params):
                    errors.append(
                        f"Backward parameter count mismatch: ref={len(ref_params)} vs cand={len(cand_params)}"
                    )
                else:
                    checked_p = 0
                    max_psig = 0.0
                    for (nr, pr), (_, pc) in zip(ref_params, cand_params):
                        if tuple(pr.shape) != tuple(pc.shape):
                            errors.append(f"Backward parameter shape mismatch on {nr}: {tuple(pr.shape)} vs {tuple(pc.shape)}")
                            continue
                        if pr.grad is None and pc.grad is None:
                            continue
                        if pr.grad is None or pc.grad is None:
                            errors.append(
                                f"Missing parameter gradient on {nr}: ref_grad={pr.grad is not None}, cand_grad={pc.grad is not None}"
                            )
                            continue
                        checked_p += 1
                        if not torch.isfinite(pr.grad).all() or not torch.isfinite(pc.grad).all():
                            errors.append(f"Non-finite parameter gradient on {nr}")
                            continue
                        max_psig = max(max_psig, float(pr.grad.abs().max().item()))
                        gdiff = float((pr.grad - pc.grad).abs().max().item())
                        bwd_diff = max(bwd_diff, gdiff)
                        if not torch.allclose(pr.grad, pc.grad, atol=atol, rtol=rtol):
                            errors.append(f"Backward parity failed on parameter {nr}: max_abs_diff={gdiff:.3e}")
                    if checked_p == 0:
                        errors.append("No parameter gradients computed for integer-input backward parity check")
                    elif max_psig < min_signal:
                        errors.append(f"Degenerate near-zero parameter grad: max|grad|={max_psig:.3e} < {min_signal:.3e}")
            else:
                errors.append("No differentiable inputs or module parameters available for backward parity check")

    return {"ok": not errors, "fwd_max_diff": fwd_diff, "bwd_max_diff": bwd_diff, "fwd_signal": sig_fwd, "errors": errors}


def check_causal_blindness(fn: Callable, state, actions, *, tol: float = 1e-6, num_probes: int = 3) -> dict:
    """Verify strict future-action blindness: d(y_t)/d(a_{>t}) == 0 via multi-probe autograd + forward future perturbation."""
    torch = _import_torch()
    if not isinstance(actions, torch.Tensor) or actions.ndim < 2 or int(actions.shape[1]) < 2:
        shape_s = tuple(actions.shape) if isinstance(actions, torch.Tensor) else type(actions).__name__
        return {
            "ok": False,
            "max_future_grad_leak": float("nan"),
            "tol": tol,
            "errors": [f"Causal blindness requires action sequence length T >= 2 (got shape={shape_s})"],
        }
    a = actions.detach().clone().requires_grad_(True)
    y_raw = fn(state, a)
    outs = _collect_tensors(y_raw, torch)
    T = int(a.shape[1])
    all_time_outs = [(idx, yt) for idx, yt in enumerate(outs) if yt.ndim >= 2 and int(yt.shape[1]) == T]
    errors: list[str] = []
    if not all_time_outs:
        return {
            "ok": False,
            "max_future_grad_leak": float("nan"),
            "tol": tol,
            "errors": [f"No time-indexed (dim 1 == {T}) output tensor; cannot certify causal blindness"],
        }
    detached_idxs = [idx for idx, yt in all_time_outs if yt.is_floating_point() and not yt.requires_grad]
    for idx in detached_idxs:
        errors.append(f"Detached time-indexed output[{idx}] cannot be certified causally blind via autograd")
    time_outs = [yt for _, yt in all_time_outs if yt.requires_grad]
    max_leak = 0.0
    probes = max(1, int(num_probes))
    for p_idx in range(probes):
        gen = torch.Generator()
        gen.manual_seed(1337 + p_idx * 997)
        for t in range(T - 1):
            terms = []
            for yt in time_outs:
                sl = yt[:, t]
                w = torch.randn(sl.shape, generator=gen, dtype=torch.float32).to(device=sl.device, dtype=sl.dtype)
                terms.append((sl * w).sum())
            if not terms:
                continue
            if a.grad is not None:
                a.grad.zero_()
            loss = terms[0]
            for tr in terms[1:]:
                loss = loss + tr
            keep_graph = (p_idx < probes - 1) or (t < T - 2)
            loss.backward(retain_graph=keep_graph)
            if a.grad is not None:
                leak = float(a.grad[:, t + 1 :].abs().max().item())
                max_leak = max(max_leak, leak)
    base_snaps = [yt.detach().clone() for _, yt in all_time_outs]
    p_gen = torch.Generator()
    p_gen.manual_seed(4242)
    with torch.no_grad():
        for t in range(T - 1):
            raw_d = torch.randn(actions[:, t + 1 :].shape, generator=p_gen, dtype=torch.float32).to(device=actions.device, dtype=actions.dtype)
            step = torch.where(raw_d >= 0, raw_d.abs().clamp(min=0.5), -raw_d.abs().clamp(min=0.5))
            for sign in (1.0, -1.0):
                a_pert = actions.detach().clone()
                a_pert[:, t + 1 :] = a_pert[:, t + 1 :] + sign * step
                pert_outs = [yt for yt in _collect_tensors(fn(state, a_pert), torch) if yt.ndim >= 2 and int(yt.shape[1]) == T]
                for b_yt, p_yt in zip(base_snaps, pert_outs):
                    if tuple(b_yt.shape) == tuple(p_yt.shape) and b_yt.numel():
                        if b_yt.is_floating_point() or p_yt.is_floating_point():
                            f_leak = float((p_yt[:, : t + 1] - b_yt[:, : t + 1]).abs().max().item())
                        else:
                            f_leak = 1.0 if bool((p_yt[:, : t + 1] != b_yt[:, : t + 1]).any().item()) else 0.0
                        max_leak = max(max_leak, f_leak)

    if not math.isfinite(max_leak) or max_leak > tol:
        errors.append(f"Causal leak d(y_t)/d(a_>t)={max_leak:.3e} > {tol:.3e}")
    ok = not errors
    return {"ok": ok, "max_future_grad_leak": max_leak, "tol": tol, "errors": errors}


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
    has_guard = any(
        tok in src
        for tok in ("set_per_process_memory_fraction", "enforce_windows_vram_guard", "enforce_local_resource_guard")
    )
    if has_guard:
        return {"ok": True, "checked": True, "uses_cuda": True, "errors": []}
    return {
        "ok": False,
        "checked": True,
        "uses_cuda": True,
        "errors": [
            f"{p.name}: local CUDA PyTorch script lacks `torch.cuda.set_per_process_memory_fraction(0.50)` "
            "(or `enforce_local_resource_guard()` / `enforce_windows_vram_guard()`) to reserve >=4-6 GB and avoid Windows WDDM shared-VRAM stall."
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
