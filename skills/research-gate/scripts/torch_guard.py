"""Numerical parity, CUDA Graph capture, and preflight smoke checks."""

import argparse
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile


CHECKPOINT_EXTS = {".pt", ".pth", ".safetensors", ".ckpt", ".npz"}


def _flatten(value):
    if hasattr(value, "detach"):
        return tuple(value.shape), value.detach().cpu().float().reshape(-1).tolist()
    if hasattr(value, "shape") and hasattr(value, "reshape"):
        return tuple(value.shape), [float(v) for v in value.reshape(-1).tolist()]
    if isinstance(value, (list, tuple)):
        if not value:
            return (0,), []
        children = [_flatten(child) for child in value]
        shape = children[0][0]
        if any(other != shape for other, _ in children):
            raise AssertionError("shape mismatch: ragged nested sequence")
        return (len(value), *shape), [v for _, flat in children for v in flat]
    return (), [float(value)]


def _parity_error(ref, cand, *, atol, rtol, min_signal, gradient=False):
    ref_shape, ref_flat = _flatten(ref)
    cand_shape, cand_flat = _flatten(cand)
    if not ref_flat or not cand_flat:
        raise AssertionError("empty tensor/array in parity check")
    if ref_shape != cand_shape:
        raise AssertionError(f"shape mismatch: {ref_shape} != {cand_shape}")
    if not all(math.isfinite(v) for flat in (ref_flat, cand_flat) for v in flat):
        raise AssertionError("non-finite values in parity check")
    ref_max = max(abs(v) for v in ref_flat)
    if ref_max <= min_signal:
        kind, name = ("gradient", "grad_ref") if gradient else ("output", "y_ref")
        raise AssertionError(f"degenerate zero {kind}: max(|{name}|)={ref_max:.3e} <= min_signal={min_signal:.3e}")
    max_abs = max(abs(a - b) for a, b in zip(ref_flat, cand_flat))
    tol = atol + rtol * ref_max
    if max_abs > tol:
        phase = "gradient" if gradient else "forward"
        raise AssertionError(f"{phase} parity failed: max_abs={max_abs:.3e} > tol={tol:.3e}")
    return max_abs, ref_max


def assert_numerical_parity(y_ref, y_cand, *, atol: float = 1e-4, rtol: float = 1e-3,
                            min_signal: float = 1e-3, grad_ref=None, grad_cand=None) -> dict:
    """Compare nondegenerate forward results and, optionally, gradients."""
    if any(not math.isfinite(v) or v < 0 for v in (atol, rtol, min_signal)):
        raise ValueError("atol, rtol and min_signal must be finite and non-negative")
    max_abs, ref_max = _parity_error(y_ref, y_cand, atol=atol, rtol=rtol, min_signal=min_signal)
    grad_max_abs = None
    if grad_ref is not None or grad_cand is not None:
        if grad_ref is None or grad_cand is None:
            raise AssertionError("gradient parity requires both grad_ref and grad_cand")
        grad_max_abs, _ = _parity_error(grad_ref, grad_cand, atol=atol, rtol=rtol,
                                       min_signal=min_signal, gradient=True)
    return {"max_abs": max_abs, "ref_max": ref_max, "grad_max_abs": grad_max_abs}


def validate_cudagraph_loader(loader, *, use_cudagraph: bool = True) -> None:
    if use_cudagraph and loader is not None and bool(getattr(loader, "pin_memory", False)):
        raise ValueError(
            "CUDA Graph capture is incompatible with DataLoader(pin_memory=True) on async/WDDM "
            "streams (causes CUDA_ERROR_STREAM_CAPTURE_UNSUPPORTED); set pin_memory=False and copy "
            "into preallocated device buffers."
        )


class CapturedStep:
    """Replay a CUDA step with fixed input shapes and reused output buffers."""

    def __init__(self, step_fn, *, loader=None, use_cudagraph: bool = True, warmup_steps: int = 3,
                 capture_error_mode: str = "thread_local"):
        validate_cudagraph_loader(loader, use_cudagraph=use_cudagraph)
        if capture_error_mode not in {"global", "thread_local", "relaxed"}:
            raise ValueError(f"invalid CUDA Graph capture_error_mode: {capture_error_mode}")
        if warmup_steps < 0:
            raise ValueError("warmup_steps must be non-negative")
        self.step_fn = step_fn
        self.use_cudagraph = use_cudagraph
        self.warmup_steps = warmup_steps
        self.capture_error_mode = capture_error_mode
        self._graph = self._static_args = self._static_out = None

    def __call__(self, *args):
        if not self.use_cudagraph:
            return self.step_fn(*args)
        try:
            import torch
        except ModuleNotFoundError as exc:
            if exc.name != "torch":
                raise
            return self.step_fn(*args)
        if not torch.cuda.is_available():
            return self.step_fn(*args)
        if self._graph is None:
            static_args = tuple(t.detach().clone() if isinstance(t, torch.Tensor) else t for t in args)
            stream = torch.cuda.Stream()
            current = torch.cuda.current_stream()
            stream.wait_stream(current)
            with torch.cuda.stream(stream):
                for _ in range(self.warmup_steps):
                    self.step_fn(*static_args)
            current.wait_stream(stream)
            for dst, src in zip(static_args, args):
                if isinstance(dst, torch.Tensor):
                    dst.copy_(src.detach())
            graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(graph, stream=stream, capture_error_mode=self.capture_error_mode):
                static_out = self.step_fn(*static_args)
            self._graph, self._static_args, self._static_out = graph, static_args, static_out
        else:
            for dst, src in zip(self._static_args, args, strict=True):
                if isinstance(dst, torch.Tensor):
                    if not isinstance(src, torch.Tensor) or (dst.shape, dst.dtype, dst.device) != (
                        src.shape, src.dtype, src.device
                    ):
                        raise ValueError("CUDA Graph tensor shape, dtype and device must stay fixed")
                    dst.copy_(src.detach())
                elif isinstance(src, torch.Tensor) or (src is not dst and src != dst):
                    raise ValueError("CUDA Graph non-tensor arguments must stay fixed")
        self._graph.replay()
        return self._static_out


def _copy_pack(repo, stage, pack_paths):
    def ignore(folder, names):
        return {name for name in names if name in {"__pycache__", ".git"} or name.endswith(".pyc")
                or (Path(folder) / name).is_symlink()}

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
        # -I removes the script directory too. Restore only the packed import paths.
        bootstrap = ("import runpy, sys; from pathlib import Path; sys.argv.pop(0); "
                     "sys.path[:0] = [str(Path(sys.argv[0]).parent), str(Path.cwd())]; "
                     "runpy.run_path(sys.argv[0], run_name='__main__')")
        cmd.extend(["-I", "-c", bootstrap])
    cmd.extend([str(entry), *(smoke_args if smoke_args is not None else ["--smoke"]), "--out-dir", str(out_dir)])
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    if isolated:
        env.update(COLAB_DATA_DIR=str(cwd / "data"), COLAB_OUT_DIR=str(out_dir))
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"isolated smoke timed out after {timeout}s") from exc
    if proc.returncode:
        raise RuntimeError(f"isolated smoke failed (rc={proc.returncode}):\n{(proc.stdout + proc.stderr)[-1500:]}")
    files = [p for p in out_dir.rglob("*") if p.is_file() and not p.is_symlink() and p.stat().st_size > 0]
    ckpts = [p for p in files if p.suffix.lower() in CHECKPOINT_EXTS]
    jsons = [p for p in files if p.suffix == ".json"]
    for path in jsons:
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise RuntimeError(f"smoke gate failed: invalid JSON in {path.relative_to(out_dir)}") from exc
    if expect_ckpt and not ckpts:
        raise RuntimeError("smoke gate failed: --expect-ckpt set but zero non-empty checkpoint files (.pt/.pth/.safetensors/.ckpt/.npz) were written")
    if expect_json and not jsons:
        raise RuntimeError("smoke gate failed: --expect-json set but zero valid non-empty .json files were written")
    return {"ok": True, "ckpts": len(ckpts), "jsons": len(jsons)}


def run_isolated_smoke(script: str | Path, *, repo_root: str | Path | None = None,
                       pack_paths: list[str] | None = None, smoke_args: list[str] | None = None,
                       expect_ckpt: bool = False, expect_json: bool = False,
                       python_exe: str = sys.executable, timeout: int = 300) -> dict:
    """Run the entry point and verify artifacts written into a fresh output directory."""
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
        return _run_smoke(entry, stage if pack_paths else repo, out_dir, isolated=bool(pack_paths),
                          smoke_args=smoke_args, expect_ckpt=expect_ckpt, expect_json=expect_json,
                          python_exe=python_exe, timeout=timeout)


def check_data_shortcuts(train_npz: str | Path, eval_npz: str | Path, **kwargs) -> dict:
    """Delegate closed-loop action-state shortcut probing to data_shortcut_probe.py."""
    import importlib.util

    probe_path = Path(__file__).with_name("data_shortcut_probe.py")
    spec = importlib.util.spec_from_file_location("tg_shortcut_probe", probe_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.run_probe(Path(train_npz), Path(eval_npz), **kwargs)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke-script", required=True)
    parser.add_argument("--repo-root")
    parser.add_argument("--pack", nargs="*")
    parser.add_argument("--smoke-args", default="--smoke")
    parser.add_argument("--expect-ckpt", action="store_true")
    parser.add_argument("--expect-json", action="store_true")
    parser.add_argument("--timeout", type=int, default=300)
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--smoke-args" in argv:
        index = argv.index("--smoke-args")
        if index + 1 < len(argv):
            argv[index:index + 2] = ["--smoke-args=" + argv[index + 1]]
    args = parser.parse_args(argv)
    try:
        result = run_isolated_smoke(args.smoke_script, repo_root=args.repo_root, pack_paths=args.pack,
                                    smoke_args=shlex.split(args.smoke_args), expect_ckpt=args.expect_ckpt,
                                    expect_json=args.expect_json, timeout=args.timeout)
    except (RuntimeError, ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
