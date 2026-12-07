"""Layer 3: Lean 4 kernel/axiom verification and Python AST `code_ref` binding checks."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True

from ._common import _ast_numeric_value
from .lean_scan import (
    STANDARD_LEAN_AXIOMS,
    _LEAN_AXIOMS_LINE_RE,
    scan_lean_source,
)


def extract_python_ast_index(code_path: Path) -> tuple[set[str], dict[str, float]]:
    """Extract defined symbol names and numeric constants/default arguments from Python file(s) via `ast`."""
    files: list[Path] = []
    if code_path.is_file():
        files.append(code_path)
    elif code_path.is_dir():
        for root, dirs, names in os.walk(code_path):
            dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git", ".hypothesis", ".pytest_cache"}]
            for fn in sorted(names):
                if fn.endswith(".py"):
                    files.append(Path(root) / fn)

    symbols: set[str] = set()
    constants: dict[str, float] = {}

    def _record_assign(target: ast.AST, value: ast.AST | None, prefix: str = "") -> None:
        num = _ast_numeric_value(value)
        if isinstance(target, ast.Name):
            symbols.add(target.id)
            if prefix:
                symbols.add(f"{prefix}.{target.id}")
            if num is not None:
                constants.setdefault(target.id, num)
                if prefix:
                    constants[f"{prefix}.{target.id}"] = num
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
            symbols.add(target.attr)
            if prefix:
                symbols.add(f"{prefix}.{target.attr}")
            if num is not None:
                constants.setdefault(target.attr, num)
                if prefix:
                    constants[f"{prefix}.{target.attr}"] = num

    def _visit_fn(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str = "") -> None:
        qual = f"{prefix}.{fn_node.name}" if prefix else fn_node.name
        symbols.add(fn_node.name)
        symbols.add(qual)
        pos_args = list(fn_node.args.posonlyargs) + list(fn_node.args.args)
        n_def = len(fn_node.args.defaults)
        for arg, d_node in zip(pos_args[-n_def:] if n_def else [], fn_node.args.defaults):
            num = _ast_numeric_value(d_node)
            if num is not None:
                constants.setdefault(arg.arg, num)
                constants[f"{qual}.{arg.arg}"] = num
                constants[f"{fn_node.name}.{arg.arg}"] = num
        for arg, d_node in zip(fn_node.args.kwonlyargs, fn_node.args.kw_defaults):
            num = _ast_numeric_value(d_node)
            if num is not None:
                constants.setdefault(arg.arg, num)
                constants[f"{qual}.{arg.arg}"] = num
                constants[f"{fn_node.name}.{arg.arg}"] = num
        for stmt in ast.walk(fn_node):
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    _record_assign(tgt, stmt.value, prefix)
            elif isinstance(stmt, ast.AnnAssign):
                _record_assign(stmt.target, stmt.value, prefix)

    for py_file in files:
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=str(py_file))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _visit_fn(node)
            elif isinstance(node, ast.ClassDef):
                symbols.add(node.name)
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _visit_fn(item, prefix=node.name)
                    elif isinstance(item, ast.Assign):
                        for tgt in item.targets:
                            _record_assign(tgt, item.value, prefix=node.name)
                    elif isinstance(item, ast.AnnAssign):
                        _record_assign(item.target, item.value, prefix=node.name)
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    _record_assign(tgt, node.value)
            elif isinstance(node, ast.AnnAssign):
                _record_assign(node.target, node.value)

    return symbols, constants


def check_code_ref_ast(
    code_ref: str | Path,
    *,
    code_symbols: Sequence[str] = (),
    code_constants: dict[str, float] | None = None,
    name: str = "code_ref_ast",
) -> dict[str, Any]:
    """Verify via Python `ast` that `code_symbols` and `code_constants` match real definitions in `code_ref`."""
    path = Path(code_ref)
    if not path.exists():
        return {
            "ok": False,
            "layer": 3,
            "check": "code_ref_ast",
            "name": name,
            "error": f"{name}: code_ref path does not exist: {path}",
        }
    try:
        symbols, constants = extract_python_ast_index(path)
    except SyntaxError as exc:
        return {
            "ok": False,
            "layer": 3,
            "check": "code_ref_ast",
            "name": name,
            "error": f"{name}: syntax error in {path}: {exc}",
        }

    missing_syms = [s for s in code_symbols if s and s not in symbols]
    const_mismatches: list[str] = []
    for k, expected in (code_constants or {}).items():
        if k not in constants:
            const_mismatches.append(f"constant {k!r} not found in AST of {path.name}")
        elif abs(constants[k] - float(expected)) > 1e-9:
            const_mismatches.append(
                f"constant {k!r}={constants[k]!r} in {path.name} != proof value {float(expected)!r}"
            )

    problems = []
    if missing_syms:
        problems.append(f"missing AST symbol(s): {', '.join(missing_syms)}")
    problems.extend(const_mismatches)
    if problems:
        return {
            "ok": False,
            "layer": 3,
            "check": "code_ref_ast",
            "name": name,
            "counterexample": {"missing_symbols": missing_syms, "constant_mismatches": const_mismatches},
            "error": f"{name}: {'; '.join(problems)}",
        }
    return {
        "ok": True,
        "layer": 3,
        "check": "code_ref_ast",
        "name": name,
        "verified_symbols": list(code_symbols),
        "verified_constants": dict(code_constants or {}),
    }


def _find_lake_root(lean_file: Path) -> Path | None:
    cur = lean_file.resolve().parent
    for _ in range(5):
        if (cur / "lakefile.lean").is_file() or (cur / "lakefile.toml").is_file():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def check_lean(
    lean_target: str | Path,
    *,
    mode: str = "solve",
    code_ref: str | Path | None = None,
    code_symbols: Sequence[str] = (),
    code_constants: dict[str, float] | None = None,
    expected_types: dict[str, str] | None = None,
    run_compiler: bool = True,
    require_lean_bin: bool = False,
    reject_trivial_true: bool | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    """Verify Lean 4 proof files (`solve`: `sorry`/`axiom` tracked; `paper`: zero bypasses + `#print axioms` + AST `code_ref`)."""
    if mode not in {"solve", "paper"}:
        raise ValueError(f"mode must be 'solve' or 'paper', got {mode!r}")
    target = Path(lean_target)
    if not target.exists():
        return {
            "ok": False,
            "layer": 3,
            "check": "lean4",
            "mode": mode,
            "errors": [f"Lean target does not exist: {target}"],
            "warnings": [],
            "sorries": [],
            "infos": [],
        }

    lean_files: list[Path] = []
    if target.is_file():
        lean_files.append(target)
    else:
        for root, dirs, names in os.walk(target):
            dirs[:] = [d for d in dirs if d not in {".lake", ".git", "build"}]
            for fn in sorted(names):
                if fn.endswith(".lean"):
                    lean_files.append(Path(root) / fn)

    if not lean_files:
        return {
            "ok": False,
            "layer": 3,
            "check": "lean4",
            "mode": mode,
            "errors": [f"No .lean files found under {target}"],
            "warnings": [],
            "sorries": [],
            "infos": [],
        }

    errors: list[str] = []
    warnings: list[str] = []
    sorries: list[str] = []
    infos: list[str] = []
    discovered_syms = list(code_symbols)
    discovered_consts = dict(code_constants or {})
    total_decls = 0
    file_theorems: dict[Path, tuple[str, list[str]]] = {}
    static_failed: set[Path] = set()

    for lf in lean_files:
        raw = lf.read_text(encoding="utf-8-sig")
        scan = scan_lean_source(raw)
        for sym in scan["code_symbols"]:
            if sym not in discovered_syms:
                discovered_syms.append(sym)
        for cname, cval in scan["code_constants"].items():
            discovered_consts.setdefault(cname, cval)

        if scan["unclosed_depth"]:
            errors.append(f"{lf.name}: unclosed block comment '/-'")
            static_failed.add(lf)
            continue
        decls = scan["declarations"]
        total_decls += len(decls)
        file_theorems[lf] = (raw, scan["theorems"])
        if not decls:
            msg = f"{lf.name}: contains zero theorem/lemma/def/example declarations"
            (errors if mode == "paper" else warnings).append(msg)
            if mode == "paper":
                static_failed.add(lf)

        for hit in scan["bypasses"]:
            entry = f"{lf.name}:{hit['line']}: proof contains bypass '{hit['token']}'"
            sorries.append(entry)
            if mode == "paper":
                errors.append(entry)
                static_failed.add(lf)
            else:
                warnings.append(f"[solve-deferred] {entry}")

        for hit in scan["axioms"]:
            entry = f"{lf.name}:{hit['line']}: user axiom declaration '{hit['name']}'"
            sorries.append(entry)
            if mode == "paper":
                errors.append(entry)
                static_failed.add(lf)
            else:
                warnings.append(f"[solve-deferred] {entry}")

        strict_true = (mode == "paper") if reject_trivial_true is None else bool(reject_trivial_true)
        for hit in scan["trivial_true"]:
            tmsg = f"{lf.name}:{hit['line']}: theorem '{hit['name']}' proves trivial placeholder ': True'"
            if strict_true:
                errors.append(tmsg)
                static_failed.add(lf)
            else:
                warnings.append(f"[solve-placeholder] {tmsg}")

    lean_bin = shutil.which("lean")
    lake_bin = shutil.which("lake")
    verification_status = "machine_checked"
    exp_types = dict(expected_types or {})
    compile_targets = [lf for lf in lean_files if lf in file_theorems and lf not in static_failed]
    if run_compiler and lean_bin and compile_targets:
        win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

        def _compile_one(lf: Path) -> list[str]:
            lf_errs: list[str] = []
            raw_src, q_thms = file_theorems[lf]
            lake_root = _find_lake_root(lf) if lake_bin else None
            flags = ["-DwarningAsError=true"] if mode == "paper" else []
            use_stdin = (mode == "paper" and bool(q_thms)) or bool(exp_types)
            if use_stdin:
                extra_cmds = [f"#print axioms {t}" for t in q_thms]
                for t_key in exp_types:
                    if t_key in q_thms or any(qt.endswith(f".{t_key}") for qt in q_thms):
                        extra_cmds.append(f"#check @{t_key}")
                stdin_payload = raw_src + "\n" + "\n".join(extra_cmds) + "\n"
                target_args = ["--stdin"]
            else:
                stdin_payload = None
                target_args = [str(lf.resolve())]
            if lake_root is not None and lake_bin is not None:
                cmd = [lake_bin, "env", "lean", *flags, *target_args]
                cwd = str(lake_root)
            else:
                cmd = [lean_bin, *flags, *target_args]
                cwd = str(lf.resolve().parent)
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=cwd,
                    input=stdin_payload,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    check=False,
                    **win_kw,
                )
            except subprocess.TimeoutExpired:
                return [f"{lf.name}: Lean compiler timed out after {timeout}s"]
            combined_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if proc.returncode != 0:
                first_lines = " | ".join(ln.strip() for ln in combined_out.splitlines()[:4] if ln.strip())
                lf_errs.append(f"{lf.name}: Lean check failed (rc={proc.returncode}): {first_lines}")
            if use_stdin:
                for thm_name, ax_csv in _LEAN_AXIOMS_LINE_RE.findall(combined_out):
                    used = [a.strip() for a in ax_csv.split(",") if a.strip()]
                    non_std = [a for a in used if a not in STANDARD_LEAN_AXIOMS]
                    if non_std:
                        lf_errs.append(
                            f"{lf.name}: theorem '{thm_name}' depends on non-standard axiom(s): {', '.join(non_std)}"
                        )
                norm_out = " ".join(combined_out.split())
                for t_key, exp_sig in exp_types.items():
                    if t_key in q_thms or any(qt.endswith(f".{t_key}") for qt in q_thms):
                        norm_exp = " ".join(exp_sig.split())
                        if norm_exp not in norm_out:
                            lf_errs.append(
                                f"{lf.name}: `#check @{t_key}` type mismatch: expected {norm_exp!r} in {norm_out!r}"
                            )
            return lf_errs

        if len(compile_targets) == 1:
            errors.extend(_compile_one(compile_targets[0]))
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(compile_targets))) as pool:
                for lf_errs in pool.map(_compile_one, compile_targets):
                    errors.extend(lf_errs)
        infos.append(f"lean_compiler: verified {len(compile_targets)} file(s) via {Path(lean_bin).name}")
    elif run_compiler and lean_bin and static_failed:
        verification_status = "rejected_static_precheck"
        infos.append(f"lean_compiler: skipped {len(static_failed)} file(s) already disqualified by static precheck")
    else:
        verification_status = "unverified_no_lean_binary" if not lean_bin else "structural_only"
        if mode == "paper" and not lean_bin:
            msg = "unverified: lean binary not on PATH; ran comment-safe bypass/axiom scan without kernel typecheck"
            if require_lean_bin:
                errors.append(msg)
            else:
                warnings.append(msg)
        infos.append(f"lean_compiler: {verification_status}")

    if code_ref is not None:
        ast_res = check_code_ref_ast(
            code_ref, code_symbols=discovered_syms, code_constants=discovered_consts
        )
        if not ast_res["ok"]:
            errors.append(ast_res["error"])
        else:
            infos.append(
                f"code_ref_ast: verified {len(discovered_syms)} symbol(s) and {len(discovered_consts)} constant(s)"
            )
    elif mode == "paper" and (discovered_syms or discovered_consts):
        errors.append("paper mode specifies code_symbols/code_constants but --code-ref was not provided")

    return {
        "ok": len(errors) == 0,
        "layer": 3,
        "check": "lean4",
        "mode": mode,
        "verification_status": verification_status,
        "declarations": total_decls,
        "errors": errors,
        "warnings": warnings,
        "sorries": sorries,
        "infos": infos,
    }
