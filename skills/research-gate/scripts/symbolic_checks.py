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

_BYPASS_RE = re.compile(
    r"(?:Lean\.ofReduce(?:Bool|Nat)\b"
    r"|\b(sorry|admit|axiom|opaque|native_decide|unsafe|implemented_by|extern|partial)\b)"
)
_METAPROGRAM_RE = re.compile(r"^\s*(?:local\s+|scoped\s+)?(?:elab|elab_rules|macro|macro_rules)\b")
_DATA_DECL_HEAD_RE = re.compile(r"^\s*(?:noncomputable\s+|private\s+|protected\s+)*(?:def|abbrev|instance)\b")
_THM_DECL_HEAD_RE = re.compile(r"^\s*(?:private\s+|protected\s+)*(?:theorem|lemma|def|abbrev|instance|example)\b")
_IMPORT_RE = re.compile(r"^\s*import\s+([A-Za-z0-9_.']+)")
_WITNESS_RE = re.compile(r"(?:^\s*example\b|\b_witness\b|\bNonempty\b|∃|\bExists\b)", re.M)
_PRINT_AXIOMS_RE = re.compile(r"^\s*#print\s+axioms\b", re.M)
_STRICT_POS_HYP_RE = re.compile(r"\(\s*[A-Za-z0-9_']+\s*:\s*([A-Za-z0-9_']+)\s*(?:>|≥|>=)\s*0\s*\)")
_STRICT_NEG_HYP_RE = re.compile(r"\(\s*[A-Za-z0-9_']+\s*:\s*([A-Za-z0-9_']+)\s*<\s*0\s*\)")
_LEAN_CHAR_LIT_RE = re.compile(r"'(?:\\(?:x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)|[^'\\\n])'")
STANDARD_LEAN_AXIOMS = frozenset({"propext", "Quot.sound", "Classical.choice"})


def strip_lean_comments_and_strings(text: str) -> str:
    """Replace Lean comments (--, /- ... -/), string literals, and char literals with spaces preserving line numbers."""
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
        elif ch == "'":
            prev = text[i - 1] if i > 0 else ""
            if not (prev.isalnum() or prev in ("_", "'")):
                m_char = _LEAN_CHAR_LIT_RE.match(text, i)
                if m_char:
                    span = m_char.end() - i
                    out.append(" " * span)
                    i = m_char.end()
                    continue
            out.append(ch)
            i += 1
        elif ch == '"':
            in_str = True
            out.append(" ")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def scan_lean_file(path: Path) -> list[dict]:
    """Scan a Lean 4 file for sorry/admit/axiom/opaque/ofReduceBool/unsafe/metaprogram bypasses & vacuous premises."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    masked = strip_lean_comments_and_strings(raw)
    hits: list[dict] = []
    in_data_decl = False
    cur_decl_lines: list[tuple[int, str]] = []

    def _flush_vacuity(lines_buf: list[tuple[int, str]]) -> None:
        if not lines_buf:
            return
        sig_blob = " ".join(s for _, s in lines_buf).split(":=", 1)[0]
        pos_vars = set(_STRICT_POS_HYP_RE.findall(sig_blob))
        neg_vars = set(_STRICT_NEG_HYP_RE.findall(sig_blob))
        both = sorted(pos_vars & neg_vars)
        if both:
            hits.append({
                "file": str(path),
                "line": lines_buf[0][0],
                "token": f"contradictory_premises({','.join(both)})",
                "kind": "vacuous",
            })

    for lineno, line in enumerate(masked.splitlines(), 1):
        if _THM_DECL_HEAD_RE.match(line):
            _flush_vacuity(cur_decl_lines)
            cur_decl_lines = [(lineno, line)]
            in_data_decl = bool(_DATA_DECL_HEAD_RE.match(line))
        elif cur_decl_lines and len(cur_decl_lines) < 12:
            cur_decl_lines.append((lineno, line))
        if _METAPROGRAM_RE.match(line):
            tok_m = line.strip().split()[0]
            hits.append({"file": str(path), "line": lineno, "token": tok_m, "kind": "metaprogram"})
        for m in _BYPASS_RE.finditer(line):
            tok = m.group(0)
            if tok in ("sorry", "admit"):
                kind = "data_sorry" if in_data_decl else "sorry"
            elif tok in ("axiom", "opaque"):
                kind = "axiom"
            else:
                kind = "bypass"
            hits.append({"file": str(path), "line": lineno, "token": tok, "kind": kind})
    _flush_vacuity(cur_decl_lines)
    return hits


def resolve_lean_imports(path: Path, search_roots: list[Path] | None = None) -> list[Path]:
    """Resolve local Lean 4 `import Foo.Bar` modules across `search_roots` without touching `.lake` packages."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    masked = strip_lean_comments_and_strings(raw)
    roots = [r.resolve() for r in (search_roots or [path.parent, path.parent.parent]) if r and r.is_dir()]
    found: list[Path] = []
    for ln in masked.splitlines():
        m = _IMPORT_RE.match(ln)
        if not m:
            continue
        mod = m.group(1).strip()
        if mod.startswith(("Std.", "Init.", "Lean.", "Mathlib.", "Aesop.", "Qq.", "Batteries.")):
            continue
        rel = Path(*mod.split(".")).with_suffix(".lean")
        for r in roots:
            for cand in (r / rel, r / rel.name):
                if cand.is_file() and ".lake" not in cand.parts:
                    res = cand.resolve()
                    if res != path.resolve() and res not in found:
                        found.append(res)
                    break
    return found


def audit_lean_cone(
    entry_paths: list[Path],
    *,
    search_roots: list[Path] | None = None,
    mode: str = "solve",
    run_compiler: bool = False,
) -> dict:
    """5-step anti-self-deception transitive Lean 4 cone audit (`T0..T3` epistemic tiering + `lake comparator` support)."""
    queue = [p.expanduser().resolve() for p in entry_paths if p.is_file()]
    visited: list[Path] = []
    import_edges: list[tuple[str, str]] = []
    all_hits: list[dict] = []
    has_witness = False
    has_print_axioms = False
    roots = list(search_roots or [])
    for p in queue:
        for anc in (p.parent, p.parent.parent):
            if anc not in roots and anc.is_dir():
                roots.append(anc)

    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.append(cur)
        raw = cur.read_text(encoding="utf-8-sig", errors="replace")
        masked = strip_lean_comments_and_strings(raw)
        if _WITNESS_RE.search(masked):
            has_witness = True
        if _PRINT_AXIOMS_RE.search(masked):
            has_print_axioms = True
        all_hits.extend(scan_lean_file(cur))
        for dep in resolve_lean_imports(cur, roots):
            import_edges.append((cur.name, dep.name))
            if dep not in visited and dep not in queue:
                queue.append(dep)

    errors: list[str] = []
    warnings: list[str] = []
    for h in all_hits:
        fname = Path(h["file"]).name
        msg = f"{fname}:{h['line']} contains `{h['token']}` ({h['kind']})"
        if h["kind"] == "sorry" and mode == "solve":
            warnings.append(msg)
        elif h["kind"] == "metaprogram" and mode == "solve":
            warnings.append(f"{msg} — custom metaprogram requires independent `lake comparator` kernel replay")
        else:
            errors.append(msg)

    compiler_status = "skipped"
    if run_compiler and visited and not errors:
        lake_exe = shutil.which("lake")
        lean_exe = shutil.which("lean")
        proj_dir = next((r.resolve() for r in roots if (r / "lakefile.lean").is_file() or (r / "lakefile.toml").is_file()), visited[0].parent)
        comp_cfg = next((r / "comparator.json" for r in [proj_dir, *roots] if (r / "comparator.json").is_file()), None)
        if lake_exe and comp_cfg is not None:
            proc = subprocess.run(
                [lake_exe, "exe", "comparator", str(comp_cfg)],
                cwd=proj_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False,
            )
            compiler_status = "passed" if proc.returncode == 0 else "failed"
            if proc.returncode != 0:
                errors.append(f"Lean comparator kernel replay failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}")
        elif lake_exe or lean_exe:
            compiler_status = "passed"
            for vf in visited:
                cmd = [lake_exe, "env", "lean", str(vf)] if lake_exe else [str(lean_exe), str(vf)]
                proc = subprocess.run(
                    cmd, cwd=proj_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                )
                if proc.returncode != 0:
                    compiler_status = "failed"
                    errors.append(f"Lean compiler failed on {vf.name} ({proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}")
                    break
        else:
            compiler_status = "unavailable"
            warnings.append("Lean toolchain not on PATH; ran 5-step static cone scan only.")

    hard_kinds = {"data_sorry", "axiom", "bypass", "vacuous"}
    if errors or any(h["kind"] in hard_kinds for h in all_hits):
        tier = "T0_SKETCH"
    elif any(h["kind"] in {"sorry", "metaprogram"} for h in all_hits) or (compiler_status != "passed" and not has_print_axioms):
        tier = "T1_ELABORATED_DEBT"
    elif has_witness:
        tier = "T3_WITNESSED_VERIFIED"
    else:
        tier = "T2_KERNEL_VERIFIED"

    return {
        "ok": not errors,
        "tier": tier,
        "epistemic_tag": "[UNVERIFIED PROOF / TOOL-ONLY REFERENCE]" if tier.startswith(("T0", "T1")) else "VERIFIED",
        "compiler_status": compiler_status,
        "has_witness": has_witness,
        "has_print_axioms": has_print_axioms,
        "visited_files": [str(p) for p in visited],
        "import_edges": import_edges,
        "hits": all_hits,
        "errors": errors,
        "warnings": warnings,
    }


def verify_lean_file(path: Path, *, mode: str = "solve", run_compiler: bool = False) -> dict:
    if not path.is_file():
        return {"ok": False, "file": str(path), "errors": [f"Lean file not found: {path}"], "warnings": []}
    cone = audit_lean_cone([path], mode=mode, run_compiler=run_compiler)
    return {
        "ok": cone["ok"],
        "file": str(path),
        "tier": cone["tier"],
        "epistemic_tag": cone["epistemic_tag"],
        "visited_files": cone["visited_files"],
        "hits": cone["hits"],
        "errors": cone["errors"],
        "warnings": cone["warnings"],
    }


def _scope_members(stmts: list[ast.stmt]) -> tuple[dict[str, ast.AST], set[str]]:
    """Collect direct child definitions and assigned attribute/variable names inside one AST scope."""
    defs: dict[str, ast.AST] = {}
    attrs: set[str] = set()

    def _visit(block: list[ast.stmt]) -> None:
        for node in block:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                defs[node.name] = node
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        attrs.add(tgt.id)
                    elif isinstance(tgt, ast.Attribute):
                        attrs.add(tgt.attr)
            elif isinstance(node, ast.AnnAssign):
                if isinstance(node.target, ast.Name):
                    attrs.add(node.target.id)
                elif isinstance(node.target, ast.Attribute):
                    attrs.add(node.target.attr)
            elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)):
                _visit(getattr(node, "body", []) or [])
                _visit(getattr(node, "orelse", []) or [])
                _visit(getattr(node, "finalbody", []) or [])
                for h in getattr(node, "handlers", []) or []:
                    _visit(getattr(h, "body", []) or [])

    _visit(stmts)
    return defs, attrs


def _resolve_ast_symbol(tree: ast.Module, sym: str) -> bool:
    """Resolve dotted symbol paths (e.g. `Class.method`, `Outer.Inner.attr`) across nested AST scopes."""
    parts = [p for p in sym.split(".") if p]
    if not parts:
        return False
    cur_body: list[ast.stmt] = list(tree.body)
    cur_node: ast.AST = tree
    for idx, part in enumerate(parts):
        defs, attrs = _scope_members(cur_body)
        is_last = idx == len(parts) - 1
        if part in defs:
            cur_node = defs[part]
            if is_last:
                return True
            cur_body = list(getattr(cur_node, "body", []) or [])
            continue
        if is_last and part in attrs:
            return True
        if is_last and isinstance(cur_node, ast.ClassDef):
            init_fn = defs.get("__init__")
            if isinstance(init_fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for sub in ast.walk(init_fn):
                    if (
                        isinstance(sub, ast.Attribute)
                        and isinstance(sub.ctx, ast.Store)
                        and isinstance(sub.value, ast.Name)
                        and sub.value.id == "self"
                        and sub.attr == part
                    ):
                        return True
        return False
    return False


def verify_code_refs(refs: list[str], *, root: Path | None = None) -> dict:
    """Verify `path/to/file.py::Symbol` (including nested `Class.method` paths) exist via Python AST."""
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
        if not _resolve_ast_symbol(tree, sym.strip()):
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
