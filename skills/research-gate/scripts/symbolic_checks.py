"""Single canonical Lean 4 scanner, AST code_ref verifier, and Z3 check runner (0 LLM tokens)."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_BYPASS_RE = re.compile(r"\b(sorry|admit|axiom|native_decide|unsafe|implemented_by|extern|partial)\b")


def strip_lean_comments_and_strings(text: str) -> str:
    """Replace Lean line comments (--), nested block comments (/- ... -/), and string literals with spaces preserving line numbers."""
    out: list[str] = []
    i, n, depth = 0, len(text), 0
    in_str = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_str:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == '"':
                in_str = False
            out.append("\n" if ch == "\n" else " ")
            i += 1
        elif depth > 0:
            if ch == "/" and nxt == "-":
                depth += 1
                out.append("  ")
                i += 2
            elif ch == "-" and nxt == "/":
                depth -= 1
                out.append("  ")
                i += 2
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
        elif ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and nxt == "-":
            depth = 1
            out.append("  ")
            i += 2
        elif ch == '"':
            in_str = True
            out.append(" ")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def scan_lean_file(path: Path) -> list[dict]:
    """Scan a Lean 4 file for sorry/admit/axiom/unsafe/native_decide outside comments and string literals."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    masked = strip_lean_comments_and_strings(raw)
    hits: list[dict] = []
    for lineno, line in enumerate(masked.splitlines(), 1):
        for m in _BYPASS_RE.finditer(line):
            tok = m.group(1)
            kind = "sorry" if tok in ("sorry", "admit") else ("axiom" if tok == "axiom" else "bypass")
            hits.append({"file": str(path), "line": lineno, "token": tok, "kind": kind})
    return hits


def verify_lean_file(path: Path, *, mode: str = "solve", run_compiler: bool = False) -> dict:
    if not path.is_file():
        return {"ok": False, "file": str(path), "errors": [f"Lean file not found: {path}"], "warnings": []}
    hits = scan_lean_file(path)
    errors, warnings = [], []
    for h in hits:
        msg = f"{path.name}:{h['line']} contains `{h['token']}` ({h['kind']})"
        if h["kind"] == "sorry" and mode == "solve":
            warnings.append(msg)
        else:
            errors.append(msg)
    if run_compiler and not errors:
        exe = shutil.which("lake") or shutil.which("lean")
        if exe:
            cmd = [exe, "env", "lean", str(path)] if Path(exe).stem.lower() == "lake" else [exe, str(path)]
            proc = subprocess.run(cmd, cwd=path.parent, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
            if proc.returncode != 0:
                errors.append(f"Lean compiler failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}")
        else:
            warnings.append("Lean toolchain not on PATH; ran static bypass scan only.")
    return {"ok": not errors, "file": str(path), "hits": hits, "errors": errors, "warnings": warnings}


def verify_code_refs(refs: list[str], *, root: Path | None = None) -> dict:
    """Verify `path/to/file.py::Symbol` bindings exist via Python AST."""
    errors: list[str] = []
    checked: list[str] = []
    for ref in refs:
        if "::" not in ref:
            errors.append(f"Invalid code_ref (expected path.py::Symbol): {ref}")
            continue
        rel, sym = ref.split("::", 1)
        p = Path(rel)
        if not p.is_absolute() and root:
            p = root / p
        if not p.is_file():
            errors.append(f"Missing code_ref file: {ref}")
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8-sig"))
        except SyntaxError as exc:
            errors.append(f"SyntaxError in {ref}: {exc}")
            continue
        names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        leaf = sym.split(".")[-1]
        if leaf not in names:
            errors.append(f"Symbol `{sym}` not found in {rel}")
        else:
            checked.append(ref)
    return {"ok": not errors, "checked": checked, "errors": errors}


def run_z3_check(script_path: Path, *, timeout: int = 60) -> dict:
    """Execute a Z3/SymPy symbolic verification script in an isolated subprocess."""
    if not script_path.is_file():
        return {"ok": False, "script": str(script_path), "error": f"Z3 script not found: {script_path}"}
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        proc = subprocess.run(
            [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(script_path)],
            cwd=script_path.parent, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env, check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "script": str(script_path), "error": f"Z3 check timed out after {timeout}s"}
    return {
        "ok": proc.returncode == 0,
        "script": str(script_path),
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "").strip()[:1000],
        "stderr": (proc.stderr or "").strip()[:1000],
    }
