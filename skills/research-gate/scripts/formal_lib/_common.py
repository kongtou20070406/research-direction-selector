"""Shared runtime, Hypothesis isolation, AST, and Python loading helpers for `formal_lib`."""

from __future__ import annotations

import ast
import atexit
import importlib.util
import inspect
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

# Isolate Hypothesis storage in an ephemeral temp folder BEFORE importing hypothesis
# so zero `.hypothesis/` directory is ever created in any repository or working tree.
_HYPOTHESIS_TMP = tempfile.TemporaryDirectory(prefix="rds_formal_hyp_")
atexit.register(_HYPOTHESIS_TMP.cleanup)
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = _HYPOTHESIS_TMP.name
try:
    import hypothesis.configuration as _hyp_cfg

    _hyp_cfg.set_hypothesis_home_dir(Path(_HYPOTHESIS_TMP.name))
except ModuleNotFoundError:
    pass

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import torch_guard  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[4]
_WIN_NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}


def _load_hypothesis():
    import hypothesis
    from hypothesis import HealthCheck, Phase, given, settings, strategies as st
    from hypothesis.configuration import set_hypothesis_home_dir

    set_hypothesis_home_dir(Path(_HYPOTHESIS_TMP.name))
    return hypothesis, given, settings, st, HealthCheck, Phase


def _callable_arity(fn: Any) -> tuple[int, bool]:
    """Return `(required_positional_count, has_varargs)` for a function or `nn.Module`."""
    target = fn.forward if hasattr(fn, "forward") and callable(fn.forward) else fn
    try:
        sig = inspect.signature(target)
    except (TypeError, ValueError):
        return 1, True
    req = 0
    has_varargs = False
    for name, param in sig.parameters.items():
        if name == "self":
            continue
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            has_varargs = True
        elif param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            if param.default is inspect.Parameter.empty:
                req += 1
    return req, has_varargs


def _extract_primary_tensor(out: Any):
    if hasattr(out, "shape"):
        return out
    if isinstance(out, (tuple, list)):
        for item in out:
            if hasattr(item, "shape"):
                return item
    if isinstance(out, dict):
        for item in out.values():
            if hasattr(item, "shape"):
                return item
    raise TypeError(f"Expected tensor/array output, got {type(out).__name__}")


def _to_rounded_list(val: Any, digits: int = 6) -> Any:
    if hasattr(val, "detach"):
        val = val.detach().cpu().tolist()
    elif hasattr(val, "tolist"):
        val = val.tolist()
    if isinstance(val, list):
        return [_to_rounded_list(v, digits) for v in val]
    if isinstance(val, float):
        return round(val, digits)
    return val


def _ast_numeric_value(node: ast.AST | None) -> float | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _ast_numeric_value(node.operand)
        if inner is not None:
            return -inner if isinstance(node.op, ast.USub) else inner
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        left = _ast_numeric_value(node.left)
        right = _ast_numeric_value(node.right)
        if left is not None and right is not None:
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if right != 0.0:
                return left / right
    return None


def _load_python_file(path: Path, prefix: str):
    if not path.is_file():
        raise FileNotFoundError(f"Module file not found: {path}")
    mod_name = f"_{prefix}_{path.stem}_{abs(hash(str(path.resolve()))) % 100000}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load Python module from {path}")
    mod = importlib.util.module_from_spec(spec)
    parent = str(path.resolve().parent)
    added = False
    if parent not in sys.path:
        sys.path.insert(0, parent)
        added = True
    try:
        spec.loader.exec_module(mod)
    finally:
        if added and parent in sys.path:
            sys.path.remove(parent)
    return mod


def _instantiate_if_class(obj: Any) -> Any:
    return obj() if inspect.isclass(obj) else obj


def _parse_kv_spec(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"Expected key=value in {raw!r}, got {part!r}")
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out
