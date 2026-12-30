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
    r"(?:Lean\.ofReduce(?:Bool|Nat)\b|Lean\.(?:Environment\.)?addDecl\b|debug\.skipKernelTC\b"
    r"|\b(sorry|admit|axiom|opaque|native_decide|unsafe|implemented_by|extern|partial|run_cmd)\b)"
)
_METAPROGRAM_RE = re.compile(r"^\s*(?:local\s+|scoped\s+)?(?:elab|elab_rules|macro|macro_rules)\b")
_DATA_DECL_HEAD_RE = re.compile(r"^\s*(?:noncomputable\s+|private\s+|protected\s+)*(?:def|abbrev|instance)\b")
_THM_DECL_HEAD_RE = re.compile(r"^\s*(?:private\s+|protected\s+)*(?:theorem|lemma|def|abbrev|instance|example)\b")
_IMPORT_RE = re.compile(r"^\s*(?:(?:public|meta)\s+)*import\s+(?:all\s+)?([A-Za-z0-9_.']+(?:\s+[A-Za-z0-9_.']+)*)")
_WITNESS_RE = re.compile(r"(?:^\s*example\b|\b_witness\b|\bNonempty\b|∃|\bExists\b)", re.M)
_PRINT_AXIOMS_RE = re.compile(r"^\s*#print\s+axioms\s+([A-Za-z0-9_.']+)", re.M)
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


def resolve_lean_imports_ex(path: Path, search_roots: list[Path] | None = None) -> tuple[list[Path], list[str]]:
    """Resolve local Lean 4 `import Foo.Bar` modules across `search_roots`, returning `(found_paths, unresolved_mods)`."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    masked = strip_lean_comments_and_strings(raw)
    roots = [r.resolve() for r in (search_roots or [path.parent, path.parent.parent]) if r and r.is_dir()]
    found: list[Path] = []
    unresolved: list[str] = []
    for ln in masked.splitlines():
        m = _IMPORT_RE.match(ln)
        if not m:
            continue
        for mod in m.group(1).split():
            mod = mod.strip()
            if mod in ("Std", "Init", "Lean", "Mathlib", "Aesop", "Qq", "Batteries") or mod.startswith(
                ("Std.", "Init.", "Lean.", "Mathlib.", "Aesop.", "Qq.", "Batteries.")
            ):
                continue
            parts = mod.split(".")
            rel = Path(*parts).with_suffix(".lean")
            cands_per_root = lambda r, _rel=rel, _n=len(parts): [r / _rel] if _n > 1 else [r / _rel, r / _rel.name]
            matched = False
            for r in roots:
                for cand in cands_per_root(r):
                    if cand.is_file() and ".lake" not in cand.parts:
                        res = cand.resolve()
                        if res != path.resolve() and res not in found:
                            found.append(res)
                        matched = True
                        break
                if matched:
                    break
            if not matched and mod not in unresolved:
                unresolved.append(mod)
    return found, unresolved


def resolve_lean_imports(path: Path, search_roots: list[Path] | None = None) -> list[Path]:
    return resolve_lean_imports_ex(path, search_roots)[0]


STANDARD_LEAN_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
_AXIOM_OUT_RE = re.compile(r"depends\s+on\s+axioms:\s*\[([^\]]*)\]")


def _check_printed_axioms(stdout_text: str) -> list[str]:
    bad: list[str] = []
    for m in _AXIOM_OUT_RE.finditer(stdout_text or ""):
        for tok in (x.strip() for x in m.group(1).split(",") if x.strip()):
            if tok not in STANDARD_LEAN_AXIOMS:
                bad.append(tok)
    return bad


def write_lean_kernel_receipt(
    visited: list[Path],
    receipt_path: Path,
    *,
    toolchain: str,
    axioms_stdout: str,
    axioms: list[str] | None = None,
    sorry_ax_count: int = 0,
) -> Path:
    """Emit a compiler-provenance Lean kernel receipt bound to `#print axioms` stdout and cone SHA-256s."""
    import hashlib
    import json

    eff_ax = list(axioms) if axioms is not None else [
        tok.strip()
        for m in _AXIOM_OUT_RE.finditer(axioms_stdout or "")
        for tok in m.group(1).split(",")
        if tok.strip()
    ]
    stored_stdout = (axioms_stdout or "")[:32000]
    fmap: dict[str, str] = {}
    name_counts: dict[str, int] = {}
    for vf in visited:
        name_counts[vf.name] = name_counts.get(vf.name, 0) + 1
    for vf in visited:
        dig = hashlib.sha256(vf.read_bytes()).hexdigest()
        fmap[vf.resolve().as_posix()] = dig
        if name_counts[vf.name] == 1:
            fmap[vf.name] = dig
    payload = {
        "runner": "rds.lean_kernel_runner.v1",
        "toolchain": str(toolchain or "").strip(),
        "returncode": 0,
        "axioms": eff_ax,
        "sorry_ax_count": int(sorry_ax_count),
        "axioms_stdout": stored_stdout,
        "axioms_stdout_sha256": hashlib.sha256(stored_stdout.encode("utf-8")).hexdigest(),
        "file_sha256": fmap,
    }
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return receipt_path


def verify_lean_kernel_receipt(
    visited: list[Path],
    receipt_path: Path | None,
    *,
    has_unresolved_imports: bool = False,
    has_print_axioms: bool = True,
) -> tuple[bool, list[str], list[str]]:
    """Verify SHA-256 & compiler-provenance Lean kernel receipt (`runner`, `toolchain`, `#print axioms` stdout digest)."""
    if receipt_path is None or not receipt_path.is_file() or not visited:
        return False, [], []
    try:
        import hashlib, json
        rec = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False, ["unreadable Lean kernel receipt"], []
    if not isinstance(rec, dict):
        return False, ["Lean kernel receipt root must be a JSON object"], []
    rc = rec.get("returncode")
    if type(rc) is not int or rc != 0:
        return False, ["Lean kernel receipt has non-zero or non-integer returncode"], []
    runner_tag = str(rec.get("runner") or "").strip()
    tc = str(rec.get("toolchain") or "").strip()
    ax_out = str(rec.get("axioms_stdout") or "")
    ax_sha = str(rec.get("axioms_stdout_sha256") or "").strip()
    has_axiom_line = bool(_AXIOM_OUT_RE.search(ax_out) or "does not depend on any axioms" in ax_out)
    if (
        runner_tag != "rds.lean_kernel_runner.v1"
        or not tc.lower().startswith(("lean", "lake"))
        or not has_axiom_line
        or hashlib.sha256(ax_out.encode("utf-8")).hexdigest() != ax_sha
    ):
        return False, [], ["Lean kernel receipt lacks verified compiler provenance (`runner`/`toolchain`/`#print axioms` stdout SHA-256)"]
    raw_ax = rec.get("axioms")
    sorry_cnt = rec.get("sorry_ax_count")
    if not isinstance(raw_ax, list) or type(sorry_cnt) is not int or sorry_cnt < 0:
        return False, ["Lean kernel receipt requires explicit `axioms` list and non-negative integer `sorry_ax_count`"], []
    axioms = list(dict.fromkeys([*(str(a).strip() for a in raw_ax if str(a).strip()), *_check_printed_axioms(ax_out)]))
    bad_ax = [a for a in axioms if a not in STANDARD_LEAN_AXIOMS]
    if bad_ax or sorry_cnt > 0 or "sorryAx" in ax_out:
        return False, [f"Lean kernel receipt reports non-standard axiom(s): {', '.join(bad_ax or ['sorryAx'])}"], []
    files_map = rec.get("file_sha256")
    if not isinstance(files_map, dict):
        return False, ["Lean kernel receipt missing `file_sha256` dictionary"], []
    printed_decls: list[str] = []
    name_counts_v: dict[str, int] = {}
    for vf in visited:
        name_counts_v[vf.name] = name_counts_v.get(vf.name, 0) + 1
    for vf in visited:
        digest = hashlib.sha256(vf.read_bytes()).hexdigest()
        pos_k = vf.resolve().as_posix()
        ok_hash = (files_map.get(pos_k) == digest) or (files_map.get(str(vf)) == digest) or (
            name_counts_v[vf.name] == 1 and files_map.get(vf.name) == digest
        )
        if not ok_hash:
            return False, [], [f"Lean kernel receipt SHA-256 mismatch or missing transitive dependency `{vf.name}`"]
        masked_vf = strip_lean_comments_and_strings(vf.read_text(encoding="utf-8-sig", errors="replace"))
        for pm in _PRINT_AXIOMS_RE.finditer(masked_vf):
            printed_decls.append(pm.group(1).strip())
    for decl in printed_decls:
        short_d = decl.split(".")[-1]
        if f"'{decl}'" not in ax_out and f"'{short_d}'" not in ax_out:
            return False, [], [f"Lean kernel receipt stdout missing `#print axioms {decl}` output"]
    if has_unresolved_imports:
        return False, [], ["Lean kernel receipt cannot certify cone with unresolved local imports"]
    if not has_print_axioms:
        return False, [], ["Lean source lacks `#print axioms`; kernel axiom audit incomplete"]
    return True, [], []


def audit_lean_cone(
    entry_paths: list[Path],
    *,
    search_roots: list[Path] | None = None,
    mode: str = "solve",
    run_compiler: bool = False,
    kernel_receipt: Path | None = None,
) -> dict:
    """5-step anti-self-deception transitive Lean 4 cone audit (`T0..T3` epistemic tiering + kernel receipt gate)."""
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
            if (anc / "src").is_dir() and (anc / "src") not in roots:
                roots.append(anc / "src")
    unresolved_imports: list[str] = []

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
        deps, unres = resolve_lean_imports_ex(cur, roots)
        for u in unres:
            if u not in unresolved_imports:
                unresolved_imports.append(u)
        for dep in deps:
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
    cand_receipt = kernel_receipt
    if cand_receipt is None and visited:
        for r in [visited[0].parent, *roots]:
            if (rp := r / ".rds" / "lean_kernel_receipt.json").is_file():
                cand_receipt = rp
                break
    if unresolved_imports:
        warnings.append(f"unresolved local Lean import(s): {', '.join(unresolved_imports[:6])}")
    rec_ok, rec_errs, rec_warns = verify_lean_kernel_receipt(
        visited, cand_receipt, has_unresolved_imports=bool(unresolved_imports), has_print_axioms=has_print_axioms
    )
    if rec_errs:
        errors.extend(rec_errs)
    warnings.extend(rec_warns)
    if rec_ok and not rec_errs:
        compiler_status = "receipt_verified"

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
            stdout_parts: list[str] = []
            for vf in visited:
                cmd = [lake_exe, "env", "lean", str(vf)] if lake_exe else [str(lean_exe), str(vf)]
                proc = subprocess.run(
                    cmd, cwd=proj_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                )
                stdout_parts.append(proc.stdout or "")
                bad_ax = _check_printed_axioms(proc.stdout or "")
                if proc.returncode != 0 or bad_ax:
                    compiler_status = "failed"
                    why = f"non-standard axioms {bad_ax}" if bad_ax else (proc.stderr or proc.stdout).strip()[:300]
                    errors.append(f"Lean compiler failed on {vf.name} ({proc.returncode}): {why}")
                    break
            if compiler_status == "passed" and not unresolved_imports and has_print_axioms:
                v_proc = subprocess.run(
                    [str(lean_exe or lake_exe), "--version"],
                    cwd=proj_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
                )
                tc_ver = (v_proc.stdout or "").splitlines()[0].strip() if (v_proc.stdout or "").strip() else "Lean 4"
                out_rec = kernel_receipt or (proj_dir / ".rds" / "lean_kernel_receipt.json")
                write_lean_kernel_receipt(visited, out_rec, toolchain=tc_ver, axioms_stdout="\n".join(stdout_parts))
        else:
            compiler_status = "unavailable"
            warnings.append("Lean toolchain not on PATH; ran 5-step static cone scan only.")

    hard_kinds = {"data_sorry", "axiom", "bypass", "vacuous"}
    kernel_ok = compiler_status in ("passed", "receipt_verified") and not unresolved_imports and has_print_axioms
    if errors or any(h["kind"] in hard_kinds for h in all_hits):
        tier = "T0_SKETCH"
    elif any(h["kind"] in {"sorry", "metaprogram"} for h in all_hits) or not has_print_axioms:
        tier = "T1_ELABORATED_DEBT"
    elif not kernel_ok:
        tier = "T1_STATIC_CLEAN"
    elif has_witness:
        tier = "T3_WITNESSED_VERIFIED"
    else:
        tier = "T2_KERNEL_VERIFIED"

    tag = (
        "[UNVERIFIED PROOF / TOOL-ONLY REFERENCE]"
        if tier in ("T0_SKETCH", "T1_ELABORATED_DEBT")
        else ("[STATIC-CLEAN / COMPILER-UNVERIFIED]" if tier == "T1_STATIC_CLEAN" else "VERIFIED")
    )
    return {
        "ok": not errors,
        "tier": tier,
        "kernel_verified": kernel_ok and not errors,
        "epistemic_tag": tag,
        "compiler_status": compiler_status,
        "unresolved_imports": unresolved_imports,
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
