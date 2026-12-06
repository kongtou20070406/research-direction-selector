"""Layer 4 kernel checks: zero-GPU AST `@triton.jit` discovery, Triton lint, and TensorLean-style PTX/Triton precheck."""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import os
from pathlib import Path
import sys
import textwrap
import types
from typing import Any

sys.dont_write_bytecode = True

from ._common import _load_python_file, torch_guard

_TRITON_SHIM_PIN: list[Any] = []
_VERIFY_PTX_BOUNDARY_NOTE = (
    "Static/symbolic PTX & Triton rule precheck and Lean 4 Spec.KernelSpec skeleton (inspired by TensorLean, "
    "arXiv:2612.05654); not a full automated PTX machine proof—do not report in manuscripts or summaries as a "
    "complete formal PTX proof or an unbreakable physical limit."
)

_NEUTRAL_HARDWARE_FALLBACKS = ("a100", "h100", "l4", "t4", "cpu_avx512")


def resolve_default_hardware(pl: Any = None, device: Any = None) -> Any:
    """Resolve an explicit hardware spec, `RDS_DEFAULT_HARDWARE`, or a neutral generic preset."""
    if device is not None and not (isinstance(device, str) and device.strip().lower() in {"", "auto"}):
        return device
    env_hw = os.environ.get("RDS_DEFAULT_HARDWARE", "").strip()
    if env_hw:
        return env_hw
    presets = getattr(pl, "GPU_PRESETS", None) if pl is not None else None
    if isinstance(presets, dict) and presets:
        for cand in _NEUTRAL_HARDWARE_FALLBACKS:
            if cand in presets:
                return cand
        return next(iter(presets.keys()))
    return "a100"


def _resolve_proofline_gpu(pl: Any, device: Any = None) -> Any:
    resolved = resolve_default_hardware(pl, device)
    if not isinstance(resolved, str):
        return resolved
    presets = getattr(pl, "GPU_PRESETS", None)
    if isinstance(presets, dict) and resolved in presets:
        return presets[resolved]
    parsed = pl.parse_device_spec(resolved)
    return parsed[0] if isinstance(parsed, tuple) else parsed


def _decorator_is_triton_jit(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id == "jit"
    if isinstance(target, ast.Attribute):
        return target.attr == "jit"
    return False


def _extract_triton_meta_defaults(fn_node: ast.FunctionDef) -> dict[str, int]:
    """Extract default integer tile/stage metadata from `@triton.autotune` or function defaults via AST."""
    meta: dict[str, int] = {}
    all_args = list(fn_node.args.args)
    n_defaults = len(fn_node.args.defaults)
    if n_defaults:
        for arg_node, def_node in zip(all_args[-n_defaults:], fn_node.args.defaults):
            if isinstance(def_node, ast.Constant) and isinstance(def_node.value, int) and not isinstance(def_node.value, bool):
                meta[arg_node.arg] = int(def_node.value)
    for kw_arg, kw_def in zip(fn_node.args.kwonlyargs, fn_node.args.kw_defaults):
        if kw_def is not None and isinstance(kw_def, ast.Constant) and isinstance(kw_def.value, int) and not isinstance(kw_def.value, bool):
            meta[kw_arg.arg] = int(kw_def.value)

    for dec in fn_node.decorator_list:
        if not isinstance(dec, ast.Call):
            continue
        func_name = dec.func.attr if isinstance(dec.func, ast.Attribute) else (dec.func.id if isinstance(dec.func, ast.Name) else "")
        if func_name != "autotune":
            continue
        for kw in dec.keywords:
            if kw.arg == "configs" and isinstance(kw.value, (ast.List, ast.Tuple)) and kw.value.elts:
                first_cfg = kw.value.elts[0]
                if isinstance(first_cfg, ast.Call):
                    if first_cfg.args and isinstance(first_cfg.args[0], ast.Dict):
                        for dk, dv in zip(first_cfg.args[0].keys, first_cfg.args[0].values):
                            if (
                                isinstance(dk, ast.Constant)
                                and isinstance(dk.value, str)
                                and isinstance(dv, ast.Constant)
                                and isinstance(dv.value, int)
                                and not isinstance(dv.value, bool)
                            ):
                                meta.setdefault(dk.value, int(dv.value))
                    for ckw in first_cfg.keywords:
                        if (
                            ckw.arg
                            and isinstance(ckw.value, ast.Constant)
                            and isinstance(ckw.value.value, int)
                            and not isinstance(ckw.value.value, bool)
                        ):
                            meta.setdefault(ckw.arg, int(ckw.value.value))
    return meta


class _ASTTritonKernelShim:
    """Zero-GPU, zero-import shim exposing `_src`, `signature`, and `configs` to `proofline.lint_triton_kernel`."""

    def __init__(self, fn_name: str, src: str, signature: inspect.Signature, meta_defaults: dict[str, int]) -> None:
        self.__name__ = fn_name
        self._src = src
        self.signature = signature
        self.configs = [types.SimpleNamespace(kwargs=dict(meta_defaults))] if meta_defaults else []


def discover_triton_kernels_ast(
    target_path: str | Path,
    *,
    errors_out: list[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Discover `@triton.jit` functions in a Python file or directory purely via AST (works without `triton` or GPU)."""
    root = Path(target_path)
    py_files: list[Path] = []
    if root.is_file() and root.suffix == ".py":
        py_files = [root]
    elif root.is_dir():
        py_files = sorted(
            p for p in root.rglob("*.py")
            if not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(root).parts)
        )

    discovered: list[dict[str, Any]] = []
    for py_file in py_files:
        try:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
        except (OSError, SyntaxError) as exc:
            if errors_out is not None:
                errors_out.append((py_file.name, f"{type(exc).__name__}: {exc}"))
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            if not any(_decorator_is_triton_jit(d) for d in node.decorator_list):
                continue
            seg = ast.get_source_segment(source, node) or ast.unparse(node)
            clean_fn = ast.FunctionDef(
                name=node.name,
                args=node.args,
                body=node.body,
                decorator_list=[],
                returns=node.returns,
                type_comment=node.type_comment,
            )
            ast.fix_missing_locations(clean_fn)
            dedented = textwrap.dedent(seg)
            try:
                parsed_seg = ast.parse(dedented)
                if not any(isinstance(n, ast.FunctionDef) for n in parsed_seg.body):
                    dedented = ast.unparse(clean_fn)
            except SyntaxError:
                dedented = ast.unparse(clean_fn)

            params = [
                inspect.Parameter(arg.arg, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                for arg in node.args.args
            ]
            meta_defaults = _extract_triton_meta_defaults(node)
            shim = _ASTTritonKernelShim(
                fn_name=node.name,
                src=dedented,
                signature=inspect.Signature(params),
                meta_defaults=meta_defaults,
            )
            _TRITON_SHIM_PIN.append(shim)
            discovered.append(
                {
                    "file": str(py_file),
                    "kernel": node.name,
                    "lineno": node.lineno,
                    "shim": shim,
                }
            )
    return discovered


def check_triton_kernels(
    target_path: str | Path,
    *,
    device: str | None = None,
    dtype: str = "bf16",
    grid: int | tuple[int, ...] = (128,),
    block_sizes: dict[str, int] | None = None,
    strict: bool = False,
    require_proofline: bool = False,
    name: str = "triton_kernel_lint",
) -> dict[str, Any]:
    """Run zero-GPU `proofline.lint_triton_kernel` across all `@triton.jit` kernels under `target_path`."""
    pl = torch_guard.load_proofline()
    if pl is None or not hasattr(pl, "lint_triton_kernel"):
        if require_proofline:
            return {
                "ok": False,
                "layer": 4,
                "check": "triton_kernel_lint",
                "name": name,
                "error": f"{name}: proofline >= 1.6.0 (lint_triton_kernel) is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "triton_kernel_lint",
            "name": name,
            "info": "proofline not importable; 0-GPU Triton kernel lint skipped",
        }

    kernels = discover_triton_kernels_ast(target_path)
    if not kernels:
        return {
            "ok": True,
            "status": "no_kernels",
            "layer": 4,
            "check": "triton_kernel_lint",
            "name": name,
            "kernels_linted": [],
            "warnings": [],
        }

    gpu = _resolve_proofline_gpu(pl, device)
    device_label = getattr(gpu, "name", str(resolve_default_hardware(pl, device)))
    reports: list[dict[str, Any]] = []
    warn_msgs: list[str] = []
    for item in kernels:
        rep = pl.lint_triton_kernel(
            item["shim"],
            grid=grid,
            block_sizes=block_sizes,
            dtype=dtype,
            gpu=gpu,
        )
        json.dumps(rep, ensure_ascii=False, allow_nan=False)
        k_file = Path(item["file"]).name
        for w in rep.get("warnings") or ():
            sev = str(w.get("severity", "warn")).upper()
            code = str(w.get("code", "TRITON"))
            msg = str(w.get("message", ""))
            warn_msgs.append(f"{k_file}:{item['kernel']} [{sev} {code}] {msg}")
        reports.append(
            {
                "file": item["file"],
                "kernel": rep.get("kernel", item["kernel"]),
                "device": rep.get("device", device_label),
                "waves": rep.get("waves"),
                "wave_efficiency": rep.get("wave_efficiency"),
                "est_smem_kb": rep.get("est_smem_kb"),
                "smem_limit_kb": rep.get("smem_limit_kb"),
                "binding": rep.get("binding"),
                "T_floor_us": rep.get("T_floor_us"),
                "warnings": rep.get("warnings", []),
            }
        )

    ok = False if (strict and warn_msgs) else True
    out: dict[str, Any] = {
        "ok": ok,
        "status": "warnings" if warn_msgs else "ok",
        "layer": 4,
        "check": "triton_kernel_lint",
        "name": name,
        "kernels_linted": reports,
        "warnings": warn_msgs,
    }
    if not ok:
        out["errors"] = list(warn_msgs)
        out["error"] = warn_msgs[0]
    return out


def _discover_ptx_files(target_path: str | Path) -> list[Path]:
    root = Path(target_path)
    if root.is_file() and root.suffix.lower() == ".ptx":
        return [root]
    if root.is_dir():
        return sorted(
            p for p in root.rglob("*.ptx")
            if not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(root).parts)
        )
    return []


def _has_verify_ptx_targets(target_path: str | Path) -> bool:
    return bool(_discover_ptx_files(target_path) or discover_triton_kernels_ast(target_path))


def _strip_ptx_leading_comments(text: str) -> str:
    s = text.lstrip()
    while True:
        if s.startswith("/*"):
            end_c = s.find("*/", 2)
            if end_c < 0:
                break
            s = s[end_c + 2 :].lstrip()
        elif s.startswith("//"):
            nl_c = s.find("\n")
            if nl_c < 0:
                return ""
            s = s[nl_c + 1 :].lstrip()
        else:
            break
    return s


def _synthesize_verify_parse_error(target_label: str, code: str, message: str) -> dict[str, Any]:
    return {
        "status": "parse_error",
        "ok": False,
        "analysis_complete": False,
        "solver_backend": "not_run",
        "fp_error_bound": {"status": "unavailable", "reason": message},
        "findings": [
            {
                "code": code,
                "category": "parse_error",
                "severity": "high",
                "kernel": target_label,
                "line": 1,
                "message": message,
                "counterexample": None,
                "reference": "arXiv:2612.05654",
            }
        ],
        "summary": {"n_high": 1, "n_medium": 0, "n_low": 0, "has_z3_counterexample": False},
    }


def check_verify_ptx(
    target: Any,
    *,
    device: str | None = None,
    arch: str | None = None,
    dtype: str = "bf16",
    grid: int | tuple[int, ...] = (128,),
    block_sizes: dict[str, int] | None = None,
    max_dim: int = 131072,
    spec_tol: dict[str, Any] | None = None,
    input_bound: float = 6.0,
    use_z3: bool = True,
    strict: bool = False,
    require_proofline: bool = False,
    name: str = "proofline_verify_ptx",
) -> dict[str, Any]:
    """Run zero-GPU `proofline.verify_ptx_kernel` / `verify_triton_kernel` on `.ptx`, `file.py:kernel`, or `engine/`."""
    pl = torch_guard.load_proofline()
    if pl is None or not (hasattr(pl, "verify_ptx_kernel") and hasattr(pl, "verify_triton_kernel")):
        if require_proofline or strict:
            return {
                "ok": False,
                "status": "missing_dependency",
                "analysis_complete": False,
                "layer": 4,
                "check": "proofline_verify_ptx",
                "name": name,
                "error": f"{name}: proofline >= 1.8.0 (verify_ptx_kernel / verify_triton_kernel) is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "proofline_verify_ptx",
            "name": name,
            "info": "proofline >= 1.8.0 not importable; 0-GPU PTX/Triton precheck skipped",
        }

    ptx_arch: str | None = None
    if arch is not None and str(arch).strip():
        raw_arch = str(arch).strip()
        presets = getattr(pl, "GPU_PRESETS", None)
        if isinstance(presets, dict):
            by_low = {k.lower(): k for k in presets}
            pkey = by_low.get(raw_arch.lower())
            if pkey is not None and str(getattr(presets[pkey], "arch", "")).startswith("sm"):
                ptx_arch = str(presets[pkey].arch)
        if ptx_arch is None:
            ptx_arch = raw_arch

    triton_gpu = _resolve_proofline_gpu(pl, arch if (arch is not None and str(arch).strip()) else device)

    work_items: list[tuple[str, str, Any]] = []
    if not isinstance(target, (str, Path)):
        work_items.append((getattr(target, "__name__", name), "triton", target))
    else:
        raw_str = str(target)
        trimmed = raw_str.strip()
        s_ptx = _strip_ptx_leading_comments(raw_str)
        is_raw_ptx = (
            not trimmed.lower().endswith(".ptx")
            and not Path(trimmed).exists()
            and (
                "\n" in raw_str
                or "\r" in raw_str
                or s_ptx.startswith((".version", ".target", ".entry", ".visible", ".func", ".address_size"))
            )
        )
        if is_raw_ptx:
            work_items.append((name, "ptx_source", raw_str))
        elif trimmed.lower().endswith(".ptx"):
            p_ptx = Path(trimmed)
            if p_ptx.is_file():
                work_items.append((p_ptx.name, "ptx_file", p_ptx))
            else:
                work_items.append((p_ptx.name or trimmed, "synth_error", (
                    "PTX-FILE-NOT-FOUND",
                    f"PTX file not found: {trimmed!r}",
                )))
        elif not Path(trimmed).exists() and ":" in trimmed[2:]:
            mod_part, _, fn_name = trimmed.rpartition(":")
            mod_part = mod_part.strip()
            fn_name = fn_name.strip()
            mod_path = Path(mod_part)
            if not fn_name:
                work_items.append((trimmed, "synth_error", (
                    "VERIFY-TARGET-INVALID",
                    f"Missing kernel name after ':' in {trimmed!r}",
                )))
            elif mod_path.is_file():
                matched = [k for k in discover_triton_kernels_ast(mod_path) if k["kernel"] == fn_name]
                if matched:
                    work_items.append((f"{mod_path.name}:{fn_name}", "triton", matched[0]["shim"]))
                else:
                    prev_cuda = os.environ.get("CUDA_VISIBLE_DEVICES")
                    os.environ["CUDA_VISIBLE_DEVICES"] = ""
                    try:
                        loaded = _load_python_file(mod_path, "formal_verify_ptx")
                        if hasattr(loaded, fn_name):
                            work_items.append((f"{mod_path.name}:{fn_name}", "triton", getattr(loaded, fn_name)))
                        else:
                            work_items.append((f"{mod_path.name}:{fn_name}", "synth_error", (
                                "VERIFY-TARGET-NOT-FOUND",
                                f"Kernel {fn_name!r} not found in {mod_path.name}",
                            )))
                    except Exception as exc:
                        work_items.append((f"{mod_path.name}:{fn_name}", "synth_error", (
                            "VERIFY-MODULE-LOAD-ERROR",
                            f"Could not load {mod_path.name}:{fn_name}: {exc}",
                        )))
                    finally:
                        if prev_cuda is None:
                            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
                        else:
                            os.environ["CUDA_VISIBLE_DEVICES"] = prev_cuda
            elif mod_part.lower().endswith(".py") or "/" in mod_part or "\\" in mod_part:
                work_items.append((trimmed, "synth_error", (
                    "VERIFY-FILE-NOT-FOUND",
                    f"Python kernel module not found: {mod_part!r}",
                )))
            else:
                prev_cuda = os.environ.get("CUDA_VISIBLE_DEVICES")
                os.environ["CUDA_VISIBLE_DEVICES"] = ""
                try:
                    loaded_mod = importlib.import_module(mod_part)
                    if hasattr(loaded_mod, fn_name):
                        work_items.append((f"{mod_part}:{fn_name}", "triton", getattr(loaded_mod, fn_name)))
                    else:
                        work_items.append((trimmed, "synth_error", (
                            "VERIFY-TARGET-NOT-FOUND",
                            f"Kernel {fn_name!r} not found in module {mod_part!r}",
                        )))
                except Exception as exc:
                    work_items.append((trimmed, "synth_error", (
                        "VERIFY-MODULE-LOAD-ERROR",
                        f"Could not import {mod_part!r}: {exc}",
                    )))
                finally:
                    if prev_cuda is None:
                        os.environ.pop("CUDA_VISIBLE_DEVICES", None)
                    else:
                        os.environ["CUDA_VISIBLE_DEVICES"] = prev_cuda
        elif Path(trimmed).exists():
            root = Path(trimmed)
            scan_errors: list[tuple[str, str]] = []
            for p_ptx in _discover_ptx_files(root):
                work_items.append((p_ptx.name, "ptx_file", p_ptx))
            for k_item in discover_triton_kernels_ast(root, errors_out=scan_errors):
                work_items.append((f"{Path(k_item['file']).name}:{k_item['kernel']}", "triton", k_item["shim"]))
            for err_file, err_msg in scan_errors:
                work_items.append((err_file, "synth_error", (
                    "VERIFY-SYNTAX-ERROR",
                    f"Failed to parse {err_file}: {err_msg}",
                )))
            if not work_items:
                res_empty: dict[str, Any] = {
                    "ok": not strict,
                    "status": "no_kernels",
                    "analysis_complete": not strict,
                    "layer": 4,
                    "check": "proofline_verify_ptx",
                    "name": name,
                    "targets_verified": [],
                    "findings": [],
                    "fp_error_bounds": [],
                    "warnings": (
                        [f"{name}: no .ptx or @triton.jit kernels found in {trimmed!r}"]
                        if strict else []
                    ),
                    "scope": "heuristic_static_symbolic_precheck",
                    "claim_boundary": _VERIFY_PTX_BOUNDARY_NOTE,
                }
                if strict:
                    res_empty["error"] = f"{name}: no .ptx or @triton.jit kernels found in {trimmed!r} under --strict"
                return res_empty
        else:
            work_items.append((trimmed or name, "synth_error", (
                "VERIFY-TARGET-NOT-FOUND",
                f"Target path or module:kernel not found: {trimmed!r}",
            )))

    status_rank = {"parse_error": 0, "fail": 1, "inconclusive": 2, "warn": 3, "pass": 4}
    worst_status = "pass"
    all_complete = True
    has_high = False
    all_findings: list[dict[str, Any]] = []
    fp_bounds: list[dict[str, Any]] = []
    target_reports: list[dict[str, Any]] = []
    warn_msgs: list[str] = []
    strict_err_msgs: list[str] = []
    first_z3_ce: dict[str, Any] | None = None

    for item_label, kind, payload in work_items:
        if kind == "synth_error":
            err_code, err_msg = payload
            rep = _synthesize_verify_parse_error(item_label, err_code, err_msg)
        elif kind in ("ptx_file", "ptx_source"):
            rep = pl.verify_ptx_kernel(
                payload,
                arch=ptx_arch,
                spec_tol=spec_tol,
                max_dim=int(max_dim),
                use_z3=bool(use_z3),
                input_bound=float(input_bound),
            )
        else:
            rep = pl.verify_triton_kernel(
                payload,
                grid=grid,
                block_sizes=block_sizes,
                dtype=dtype,
                gpu=triton_gpu,
                max_dim=int(max_dim),
                use_z3=bool(use_z3),
                spec_tol=spec_tol,
                input_bound=float(input_bound),
            )

        try:
            json.dumps(rep, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            return {
                "ok": False,
                "status": "non_finite",
                "analysis_complete": False,
                "layer": 4,
                "check": "proofline_verify_ptx",
                "name": name,
                "error": f"{name} ({item_label}): non-finite or non-JSON value in verify-ptx report ({exc})",
            }

        rep_status = str(rep.get("status", "unknown"))
        if status_rank.get(rep_status, 0) < status_rank.get(worst_status, 4):
            worst_status = rep_status

        rep_incomplete = (
            (rep.get("analysis_complete") is False)
            or rep_status in ("parse_error", "inconclusive")
            or (isinstance(rep.get("ptx_audit"), dict) and rep["ptx_audit"].get("analysis_complete") is False)
            or any(isinstance(k, dict) and k.get("analysis_complete") is False for k in (rep.get("kernels") or ()))
        )
        rep_complete = not rep_incomplete
        if not rep_complete:
            all_complete = False

        if isinstance(rep.get("fp_error_bound"), dict) and rep["fp_error_bound"]:
            fp_bounds.append({"target": item_label, "kernel": rep.get("kernel", item_label), "fp_error_bound": rep["fp_error_bound"]})
        for ksum in rep.get("kernels") or ():
            if isinstance(ksum, dict) and isinstance(ksum.get("fp_error_bound"), dict) and ksum["fp_error_bound"]:
                fp_bounds.append({
                    "target": item_label,
                    "kernel": ksum.get("name", ksum.get("kernel", item_label)),
                    "fp_error_bound": ksum["fp_error_bound"],
                })

        rep_findings = list(rep.get("findings") or ())
        for f in rep_findings:
            if not isinstance(f, dict):
                continue
            all_findings.append(f)
            sev = str(f.get("severity", "info")).lower()
            code = str(f.get("code", "VERIFY-PTX"))
            k_lbl = str(f.get("kernel", item_label))
            line_no = f.get("line", 1)
            msg = str(f.get("message", ""))
            ce = f.get("counterexample")
            if first_z3_ce is None and isinstance(ce, dict):
                first_z3_ce = ce
            ce_suffix = f" (counterexample={ce})" if isinstance(ce, dict) else ""
            formatted = f"{item_label}:{k_lbl}:{line_no} [{sev.upper()} {code}] {msg}{ce_suffix}"
            warn_msgs.append(formatted)
            if sev in ("high", "critical", "error"):
                has_high = True
                strict_err_msgs.append(formatted)

        if rep_status in ("fail", "parse_error", "inconclusive") or not rep_complete:
            status_note = f"{item_label}: verify-ptx status={rep_status!r}, analysis_complete={rep_complete}"
            if not rep_findings:
                warn_msgs.append(status_note)
            if not any(m.startswith(f"{item_label}:") for m in strict_err_msgs):
                strict_err_msgs.append(status_note)

        target_reports.append(
            {
                "target": item_label,
                "kind": "ptx" if kind in ("ptx_file", "ptx_source") else ("triton" if kind == "triton" else "error"),
                "status": rep_status,
                "analysis_complete": rep_complete,
                "solver_backend": rep.get("solver_backend"),
                "fp_error_bound": rep.get("fp_error_bound"),
                "summary": rep.get("summary", {}),
                "findings": rep_findings,
            }
        )

    strict_fail = worst_status in ("fail", "parse_error", "inconclusive") or (not all_complete) or has_high
    ok = False if (strict and strict_fail) else True
    out: dict[str, Any] = {
        "ok": ok,
        "status": worst_status,
        "analysis_complete": all_complete,
        "layer": 4,
        "check": "proofline_verify_ptx",
        "name": name,
        "targets_verified": target_reports,
        "findings": all_findings,
        "fp_error_bounds": fp_bounds,
        "warnings": warn_msgs,
        "scope": "heuristic_static_symbolic_precheck",
        "claim_boundary": _VERIFY_PTX_BOUNDARY_NOTE,
    }
    if not ok:
        errs = strict_err_msgs or warn_msgs or [f"{name}: verify-ptx failed under --strict (status={worst_status})"]
        out["errors"] = list(errs)
        out["error"] = errs[0]
        out["counterexample"] = first_z3_ce or {
            "status": worst_status,
            "analysis_complete": all_complete,
            "n_findings": len(all_findings),
        }
    return out
