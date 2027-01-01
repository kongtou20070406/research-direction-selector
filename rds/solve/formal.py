"""Unified 4-layer formal verification facade + Layer 1 PyTorch guard (`solve` vs `paper`).

Layer 1: PyTorch fwd/bwd parity (anti-zero signal guard), causal blindness, zero-residual fixed point,
         Windows WDDM VRAM/CPU guards, and isolated preflight smoke.
Layer 2: Z3 / SymPy symbolic checks (`rds.solve.symbolic`).
Layer 3: Lean 4 sorry/axiom scanner + cone/receipt verifier + AST code_ref binding (`rds.solve.symbolic`).
Layer 4: Zero-GPU Proofline Roofline floor & 3x efficiency gate (delegated to `rds.compute.proofline`).
"""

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

# Re-exported Layer 4 helpers from rds.compute.proofline (keeps single owner in compute).
evaluate_efficiency_gate = _pl.evaluate_efficiency_gate
_load_target_spec = _pl.load_target_spec


def _import_proofline(root: Path | None = None) -> Any:
    return _pl.load_proofline(repo_root=root)


def _run_proofline_hardware(*, import_fn: Callable[..., Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    return _pl.run_proofline_hardware(import_fn=(import_fn if import_fn is not None else _import_proofline), **kwargs)


run_proofline_hardware = _run_proofline_hardware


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
        out: list[Any] = []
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
    ref_fn: Callable[..., Any],
    cand_fn: Callable[..., Any],
    inputs: tuple[Any, ...],
    *,
    atol: float = 1e-4,
    rtol: float = 1e-4,
    min_signal: float = 1e-3,
    check_backward: bool = True,
) -> dict[str, Any]:
    """Verify forward & backward numerical parity while rejecting detached/degenerate grads."""
    torch = _import_torch()
    if check_backward:
        for fn in (ref_fn, cand_fn):
            if isinstance(fn, torch.nn.Module):
                for p in fn.parameters():
                    p.grad = None
    ref_in = tuple(
        x.detach().clone().requires_grad_(check_backward and x.is_floating_point()) if isinstance(x, torch.Tensor) else x
        for x in inputs
    )
    cand_in = tuple(
        x.detach().clone().requires_grad_(check_backward and x.is_floating_point()) if isinstance(x, torch.Tensor) else x
        for x in inputs
    )
    ref_ts = _collect_tensors(ref_fn(*ref_in), torch)
    cand_ts = _collect_tensors(cand_fn(*cand_in), torch)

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
        diff_pairs = [
            (k, yr, yc)
            for k, (yr, yc) in enumerate(paired)
            if tuple(yr.shape) == tuple(yc.shape) and yr.is_floating_point()
            and not (yr.requires_grad != yc.requires_grad and (errors.append(f"Detached/mismatched gradient on output[{k}]") or True))
            and yr.requires_grad and yc.requires_grad
        ]
        if not diff_pairs:
            if not any("Detached/mismatched gradient" in e for e in errors):
                errors.append("No differentiable output tensors for backward parity check (check_backward=True)")
        else:
            gen = torch.Generator()
            gen.manual_seed(2026)
            loss_r = loss_c = None
            for _, yr, yc in diff_pairs:
                w = torch.randn(yr.shape, generator=gen, dtype=torch.float32).to(device=yr.device, dtype=yr.dtype)
                tr, tc = (yr * w).sum(), (yc * w.to(device=yc.device, dtype=yc.dtype)).sum()
                loss_r = tr if loss_r is None else (loss_r + tr)
                loss_c = tc if loss_c is None else (loss_c + tc)
            loss_r.backward()
            loss_c.backward()
            if has_diff_inputs:
                for idx, (xr, xc) in enumerate(zip(ref_in, cand_in)):
                    if not isinstance(xr, torch.Tensor) or not xr.requires_grad:
                        continue
                    if xr.grad is None or xc.grad is None:
                        errors.append(f"Missing gradient on input[{idx}]: ref={xr.grad is not None}, cand={xc.grad is not None}")
                        continue
                    gsig = float(xr.grad.abs().max().item())
                    if gsig < min_signal:
                        errors.append(f"Degenerate near-zero grad on input[{idx}]: max|grad|={gsig:.3e} < {min_signal:.3e}")
                    gdiff = float((xr.grad - xc.grad).abs().max().item())
                    bwd_diff = max(bwd_diff, gdiff)
                    if not torch.allclose(xr.grad, xc.grad, atol=atol, rtol=rtol):
                        errors.append(f"Backward parity failed on input[{idx}]: max_abs_diff={gdiff:.3e}")
            elif isinstance(ref_fn, torch.nn.Module) and isinstance(cand_fn, torch.nn.Module):
                ref_p = [(n, p) for n, p in ref_fn.named_parameters() if p.requires_grad]
                cand_p = [(n, p) for n, p in cand_fn.named_parameters() if p.requires_grad]
                if len(ref_p) != len(cand_p):
                    errors.append(f"Backward parameter count mismatch: ref={len(ref_p)} vs cand={len(cand_p)}")
                else:
                    checked_p, max_psig = 0, 0.0
                    for (nr, pr), (_, pc) in zip(ref_p, cand_p):
                        if tuple(pr.shape) != tuple(pc.shape):
                            errors.append(f"Backward parameter shape mismatch on {nr}: {tuple(pr.shape)} vs {tuple(pc.shape)}")
                            continue
                        if pr.grad is None and pc.grad is None:
                            continue
                        if pr.grad is None or pc.grad is None:
                            errors.append(f"Missing parameter gradient on {nr}: ref={pr.grad is not None}, cand={pc.grad is not None}")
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


def check_causal_blindness(fn: Callable[..., Any], state: Any, actions: Any, *, tol: float = 1e-6, num_probes: int = 3) -> dict[str, Any]:
    """Verify strict future-action blindness: d(y_t)/d(a_{>t}) == 0 via autograd + forward perturbation."""
    torch = _import_torch()
    if not isinstance(actions, torch.Tensor) or actions.ndim < 2 or int(actions.shape[1]) < 2:
        shape_s = tuple(actions.shape) if isinstance(actions, torch.Tensor) else type(actions).__name__
        return {"ok": False, "max_future_grad_leak": float("nan"), "tol": tol, "errors": [f"Causal blindness requires action length T >= 2 (got {shape_s})"]}
    a = actions.detach().clone().requires_grad_(True)
    outs = _collect_tensors(fn(state, a), torch)
    seq_len = int(a.shape[1])
    all_time_outs = [(idx, yt) for idx, yt in enumerate(outs) if yt.ndim >= 2 and int(yt.shape[1]) == seq_len]
    errors: list[str] = []
    if not all_time_outs:
        return {"ok": False, "max_future_grad_leak": float("nan"), "tol": tol, "errors": [f"No time-indexed (dim 1 == {seq_len}) output tensor"]}
    for idx, yt in all_time_outs:
        if yt.is_floating_point() and not yt.requires_grad:
            errors.append(f"Detached time-indexed output[{idx}] cannot be certified causally blind via autograd")
    time_outs = [yt for _, yt in all_time_outs if yt.requires_grad]
    max_leak = 0.0
    probes = max(1, int(num_probes))
    for p_idx in range(probes):
        gen = torch.Generator()
        gen.manual_seed(1337 + p_idx * 997)
        for t in range(seq_len - 1):
            terms = [
                (yt[:, t] * torch.randn(yt[:, t].shape, generator=gen, dtype=torch.float32).to(device=yt.device, dtype=yt.dtype)).sum()
                for yt in time_outs
            ]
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
    p_gen = torch.Generator()
    p_gen.manual_seed(4242)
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
    e0 = torch.zeros_like(c) if zero_e is None else zero_e
    out = step_fn(c, e0)
    if isinstance(out, (tuple, list)):
        out = out[0]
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

    results: dict[str, Any] = {}
    errors: list[str] = []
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
            entries = [part] if (repo / part).exists() else part.split()
            for entry in entries:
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
    entry: Path,
    cwd: Path,
    out_dir: Path,
    *,
    isolated: bool,
    smoke_args: list[str] | None,
    expect_ckpt: bool,
    expect_json: bool,
    python_exe: str,
    timeout: int,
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
                val = obj.get(key)
                if isinstance(val, (int, float)) and val > 0:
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
    script: str | Path,
    *,
    repo_root: str | Path | None = None,
    pack_paths: list[str] | None = None,
    smoke_args: list[str] | None = None,
    expect_ckpt: bool = False,
    expect_json: bool = False,
    python_exe: str = sys.executable,
    timeout: int = 300,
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
            entry, cwd, out_dir, isolated=bool(pack_paths),
            smoke_args=smoke_args, expect_ckpt=expect_ckpt, expect_json=expect_json,
            python_exe=python_exe, timeout=timeout,
        )


def compute_safe_vram_fraction(total_vram_gb: float, *, max_fraction: float = 0.50, min_free_gb: float = 6.0) -> float:
    """Compute safe per-process CUDA memory fraction leaving >=min_free_gb for desktop/WDDM."""
    if total_vram_gb <= 0:
        return max(0.10, min(1.0, float(max_fraction)))
    headroom_frac = (float(total_vram_gb) - float(min_free_gb)) / float(total_vram_gb)
    return round(max(0.10, min(float(max_fraction), headroom_frac)), 4)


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
    *,
    max_cpu_fraction: float = 0.50,
    min_free_cores: int = 4,
    max_vram_fraction: float = 0.50,
    min_free_vram_gb: float = 6.0,
    device: int = 0,
    lower_priority: bool = True,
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

                handle = ctypes.windll.kernel32.GetCurrentProcess()
                priority_set = bool(ctypes.windll.kernel32.SetPriorityClass(handle, 0x00004000))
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
        "ok": True,
        "cpu_total": cpu_total,
        "cpu_threads": cpu_threads,
        "torch_threads_set": torch_threads_set,
        "priority_lowered": priority_set,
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
    has_guard = any(tok in src for tok in ("set_per_process_memory_fraction", "enforce_windows_vram_guard", "enforce_local_resource_guard"))
    if has_guard:
        return {"ok": True, "checked": True, "uses_cuda": True, "errors": []}
    return {
        "ok": False,
        "checked": True,
        "uses_cuda": True,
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
        res.setdefault("warnings", []).append(
            f"{p.name}: consider calling `enforce_local_resource_guard()` or `torch.set_num_threads(...)`."
        )
    return res


def run_formal_gate(
    *,
    mode: str = "solve",
    py_modules: list[Path] | None = None,
    z3_checks: list[Path] | None = None,
    lean_files: list[Path] | None = None,
    code_refs: list[str] | None = None,
    hardware: str = "",
    proofline_target: str = "",
    input_shape: str = "",
    dtype: str = "bf16",
    blueprint: bool = False,
    emit_tensorlean: bool = False,
    blueprint_out: Path | None = None,
    optimize: bool = False,
    optimize_depth: str = "warp",
    emit_triton: bool = False,
    optimize_out: Path | None = None,
    reconcile_ncu: Path | None = None,
    reconcile_ptxas: Path | None = None,
    reconcile_sass: Path | None = None,
    reconcile_inductor_cache: Path | None = None,
    bench_candidate: str = "",
    bench_backend: str = "cpu",
    max_regression_pct: float | None = None,
    allow_shared_gpu: bool = False,
    triton_lint: Path | None = None,
    verify_ptx: str = "",
    smoke_step_ms: float | None = None,
    floor_step_ms: float | None = None,
    est_total_min: float = 0.0,
    max_floor_ratio: float = 3.0,
    min_gate_min: float = 15.0,
    external_bottleneck: str = "",
    objective: str = "balanced",
    peak_vram_gb: float | None = None,
    vram_cap_gb: float | None = None,
    disable_vram_tradeoff: bool = False,
    data_fill: str = "natural",
    run_lean_compiler: bool = False,
    strict: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Execute Layers 1-4 formal verification + Proofline 3x efficiency / VRAM gate."""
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

    eff_floor, eff_eager, eff_sync = floor_step_ms, None, 0
    has_reconcile = any((reconcile_ncu, reconcile_ptxas, reconcile_sass, reconcile_inductor_cache))
    if hardware or proofline_target or blueprint or optimize or has_reconcile or bench_candidate or triton_lint or verify_ptx:
        l4 = _run_proofline_hardware(
            hardware=hardware,
            py_module=py_modules[0] if py_modules else None,
            proofline_target=proofline_target,
            input_shape=input_shape,
            dtype=dtype,
            blueprint=blueprint,
            emit_tensorlean=emit_tensorlean,
            blueprint_out=blueprint_out,
            optimize=optimize,
            optimize_depth=optimize_depth,
            emit_triton=emit_triton,
            optimize_out=optimize_out,
            reconcile_ncu=reconcile_ncu,
            reconcile_ptxas=reconcile_ptxas,
            reconcile_sass=reconcile_sass,
            reconcile_inductor_cache=reconcile_inductor_cache,
            bench_candidate=bench_candidate,
            bench_backend=bench_backend,
            max_regression_pct=max_regression_pct,
            allow_shared_gpu=allow_shared_gpu,
            triton_lint=triton_lint,
            verify_ptx=verify_ptx,
            strict=strict,
            root=root,
        )
        report["layers"]["proofline"] = l4
        if eff_floor is None and l4.get("floor_step_ms"):
            eff_floor = float(l4["floor_step_ms"])
        eff_eager = l4.get("eager_step_ms")
        eff_sync = int(l4.get("host_sync_ops") or 0)
        if not l4["ok"]:
            report["errors"].append(f"Proofline Layer 4 failed: {l4.get('error') or l4.get('stderr') or l4.get('stdout')}")

    has_vram_or_fill = (peak_vram_gb is not None and vram_cap_gb is not None) or (data_fill or "natural").strip().lower() != "natural"
    if smoke_step_ms is not None or floor_step_ms is not None or external_bottleneck or has_vram_or_fill:
        eff = _pl.evaluate_efficiency_gate(
            smoke_step_ms=smoke_step_ms,
            floor_step_ms=eff_floor,
            est_total_min=est_total_min,
            max_floor_ratio=max_floor_ratio,
            min_gate_min=min_gate_min,
            eager_step_ms=eff_eager,
            host_sync_ops=eff_sync,
            external_bottleneck=external_bottleneck,
            objective=objective,
            peak_vram_gb=peak_vram_gb,
            vram_cap_gb=vram_cap_gb,
            disable_vram_tradeoff=disable_vram_tradeoff,
            data_fill=data_fill,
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
                report["errors"].append(
                    f"Efficiency gate blocked: step {eff['smoke_step_ms']} ms is {eff['ratio']}x floor {eff['floor_step_ms']} ms (> {eff['max_floor_ratio']}x)."
                )

    report["ok"] = not report["errors"]
    return report


def main_torch_guard(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Layer 1 PyTorch parity, invariants, VRAM guard, and isolated smoke.")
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="4-layer formal verification gate + Proofline 3x efficiency loop.")
    ap.add_argument("--mode", choices=("solve", "paper"), default="solve")
    ap.add_argument("--py-module", action="append", type=Path, default=[])
    ap.add_argument("--z3-check", action="append", type=Path, default=[])
    ap.add_argument("--lean", action="append", type=Path, default=[])
    ap.add_argument("--code-ref", action="append", default=[])
    ap.add_argument("--hardware", "--gpu", dest="hardware", default="")
    ap.add_argument("--proofline-target", "--target", dest="proofline_target", default="")
    ap.add_argument("--input-shape", "--shape", "--input", dest="input_shape", default="")
    ap.add_argument("--dtype", default="bf16")
    ap.add_argument("--blueprint", action="store_true")
    ap.add_argument("--emit-tensorlean", action="store_true")
    ap.add_argument("--blueprint-out", type=Path, default=None)
    ap.add_argument("--optimize", action="store_true")
    ap.add_argument("--depth", choices=("graph", "kernel", "warp", "instruction"), default="warp")
    ap.add_argument("--emit-triton", action="store_true")
    ap.add_argument("--optimize-out", type=Path, default=None)
    ap.add_argument("--reconcile-ncu", type=Path, default=None)
    ap.add_argument("--reconcile-ptxas", type=Path, default=None)
    ap.add_argument("--reconcile-sass", type=Path, default=None)
    ap.add_argument("--reconcile-inductor-cache", type=Path, default=None)
    ap.add_argument("--bench-candidate", default="")
    ap.add_argument("--bench-backend", choices=("cpu", "cuda", "auto"), default="cpu")
    ap.add_argument("--max-regression-pct", type=float, default=None)
    ap.add_argument("--allow-shared-gpu", action="store_true")
    ap.add_argument("--triton-lint", type=Path, default=None)
    ap.add_argument("--verify-ptx", default="")
    ap.add_argument("--smoke-step-ms", type=float, default=None)
    ap.add_argument("--floor-step-ms", type=float, default=None)
    ap.add_argument("--est-total-min", type=float, default=0.0)
    ap.add_argument("--max-floor-ratio", type=float, default=3.0)
    ap.add_argument("--min-gate-min", type=float, default=15.0)
    ap.add_argument("--external-bottleneck", default="")
    ap.add_argument("--objective", choices=("time", "vram", "balanced"), default="balanced")
    ap.add_argument("--peak-vram-gb", type=float, default=None)
    ap.add_argument("--vram-cap-gb", type=float, default=None)
    ap.add_argument("--disable-vram-tradeoff", action="store_true")
    ap.add_argument("--data-fill", choices=("natural", "real", "synthetic_probed", "fake_zero", "fake_uniform"), default="natural")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    rep = run_formal_gate(
        mode=args.mode, py_modules=args.py_module, z3_checks=args.z3_check, lean_files=args.lean,
        code_refs=args.code_ref, hardware=args.hardware, proofline_target=args.proofline_target,
        input_shape=args.input_shape, dtype=args.dtype, blueprint=args.blueprint,
        emit_tensorlean=args.emit_tensorlean, blueprint_out=args.blueprint_out, optimize=args.optimize,
        optimize_depth=args.depth, emit_triton=args.emit_triton, optimize_out=args.optimize_out,
        reconcile_ncu=args.reconcile_ncu, reconcile_ptxas=args.reconcile_ptxas, reconcile_sass=args.reconcile_sass,
        reconcile_inductor_cache=args.reconcile_inductor_cache, bench_candidate=args.bench_candidate,
        bench_backend=args.bench_backend, max_regression_pct=args.max_regression_pct,
        allow_shared_gpu=args.allow_shared_gpu, triton_lint=args.triton_lint, verify_ptx=args.verify_ptx,
        smoke_step_ms=args.smoke_step_ms, floor_step_ms=args.floor_step_ms, est_total_min=args.est_total_min,
        max_floor_ratio=args.max_floor_ratio, min_gate_min=args.min_gate_min,
        external_bottleneck=args.external_bottleneck, objective=args.objective, peak_vram_gb=args.peak_vram_gb,
        vram_cap_gb=args.vram_cap_gb, disable_vram_tradeoff=bool(args.disable_vram_tradeoff),
        data_fill=args.data_fill, run_lean_compiler=bool(args.strict or args.mode == "paper"),
        strict=bool(args.strict), root=args.root,
    )
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"FORMAL_CHECK [{rep['mode']}] {'PASS' if rep['ok'] else 'FAIL'} errors={len(rep['errors'])} warnings={len(rep['warnings'])}")
        for e in rep["errors"]:
            print(f"  - ERROR: {e}")
        for w in rep["warnings"]:
            print(f"  - WARN: {w}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
