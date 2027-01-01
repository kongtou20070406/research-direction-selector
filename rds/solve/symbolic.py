"""Canonical Lean 4 scanner, AST code_ref verifier, Z3 runner, data-shortcut probe & TABLE_PLAN gate.

Consolidates `symbolic_checks.py` + `data_shortcut_probe.py` (single canonical Lean comment/string stripper).
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402

STANDARD_LEAN_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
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
_AXIOM_OUT_RE = re.compile(r"depends\s+on\s+axioms:\s*\[([^\]]*)\]")

_RETURN_EXCLUDED_ROLES = frozenset({"ablation", "control", "diagnostic", "repro", "reproduction", "baseline_check", "defensive_fix", "retest", "recheck"})
_CHALLENGER_EXCLUDED_ROLES = frozenset({"ablation", "control", "diagnostic", "repro", "reproduction", "baseline_check", "sanity", "sanity_check", "defensive_fix"})
_CHALLENGER_ROLES = frozenset({"challenger", "new_route", "new_paradigm", "paradigm_shift", "architecture_switch", "candidate_route", "route_attempt", "alternative"})
_ENG_FAIL_STATUSES = frozenset({"oom", "error", "timeout", "aborted", "crashed", "diverged", "failed_infra", "infra_error"})


def strip_lean_comments_and_strings(text: str) -> str:
    """Replace Lean comments (`--`, nested `/- -/`), strings, and char literals preserving line numbers."""
    out: list[str] = []
    i, n, depth, in_str = 0, len(text), 0, False
    while i < n:
        ch, nxt = text[i], (text[i + 1] if i + 1 < n else "")
        if in_str:
            if ch == "\\" and i + 1 < n:
                out.append("  "); i += 2; continue
            if ch == '"':
                in_str = False
            out.append("\n" if ch == "\n" else " "); i += 1
        elif depth > 0:
            if ch == "/" and nxt == "-":
                depth += 1; out.append("  "); i += 2
            elif ch == "-" and nxt == "/":
                depth -= 1; out.append("  "); i += 2
            else:
                out.append("\n" if ch == "\n" else " "); i += 1
        elif ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                out.append(" "); i += 1
        elif ch == "/" and nxt == "-":
            depth = 1; out.append("  "); i += 2
        elif ch == "'":
            prev = text[i - 1] if i > 0 else ""
            if not (prev.isalnum() or prev in ("_", "'")) and (m_ch := _LEAN_CHAR_LIT_RE.match(text, i)):
                out.append(" " * (m_ch.end() - i)); i = m_ch.end(); continue
            out.append(ch); i += 1
        elif ch == '"':
            in_str = True; out.append(" "); i += 1
        else:
            out.append(ch); i += 1
    return "".join(out)


def scan_lean_file(path: Path) -> list[dict[str, Any]]:
    masked = strip_lean_comments_and_strings(path.read_text(encoding="utf-8-sig", errors="replace"))
    hits: list[dict[str, Any]] = []
    in_data_decl, cur_decl = False, []

    def _flush(buf: list[tuple[int, str]]) -> None:
        if not buf:
            return
        sig = " ".join(s for _, s in buf).split(":=", 1)[0]
        if both := sorted(set(_STRICT_POS_HYP_RE.findall(sig)) & set(_STRICT_NEG_HYP_RE.findall(sig))):
            hits.append({"file": str(path), "line": buf[0][0], "token": f"contradictory_premises({','.join(both)})", "kind": "vacuous"})

    for lineno, line in enumerate(masked.splitlines(), 1):
        if _THM_DECL_HEAD_RE.match(line):
            _flush(cur_decl); cur_decl = [(lineno, line)]; in_data_decl = bool(_DATA_DECL_HEAD_RE.match(line))
        elif cur_decl and len(cur_decl) < 12:
            cur_decl.append((lineno, line))
        if _METAPROGRAM_RE.match(line):
            hits.append({"file": str(path), "line": lineno, "token": line.strip().split()[0], "kind": "metaprogram"})
        for m in _BYPASS_RE.finditer(line):
            tok = m.group(0)
            kind = ("data_sorry" if in_data_decl else "sorry") if tok in ("sorry", "admit") else ("axiom" if tok in ("axiom", "opaque") else "bypass")
            hits.append({"file": str(path), "line": lineno, "token": tok, "kind": kind})
    _flush(cur_decl)
    return hits


def resolve_lean_imports_ex(path: Path, search_roots: list[Path] | None = None) -> tuple[list[Path], list[str]]:
    masked = strip_lean_comments_and_strings(path.read_text(encoding="utf-8-sig", errors="replace"))
    roots = [r.resolve() for r in (search_roots or [path.parent, path.parent.parent]) if r and r.is_dir()]
    found, unresolved = [], []
    stdlib_pfx = ("Std", "Init", "Lean", "Mathlib", "Aesop", "Qq", "Batteries")
    for ln in masked.splitlines():
        if not (m := _IMPORT_RE.match(ln)):
            continue
        for mod in (x.strip() for x in m.group(1).split() if x.strip()):
            if mod in stdlib_pfx or mod.startswith(tuple(f"{p}." for p in stdlib_pfx)):
                continue
            parts = mod.split(".")
            rel = Path(*parts).with_suffix(".lean")
            matched = False
            for r in roots:
                for cand in ([r / rel] if len(parts) > 1 else [r / rel, r / rel.name]):
                    if cand.is_file() and ".lake" not in cand.parts:
                        res = cand.resolve()
                        if res != path.resolve() and res not in found:
                            found.append(res)
                        matched = True; break
                if matched:
                    break
            if not matched and mod not in unresolved:
                unresolved.append(mod)
    return found, unresolved


def resolve_lean_imports(path: Path, search_roots: list[Path] | None = None) -> list[Path]:
    return resolve_lean_imports_ex(path, search_roots)[0]


def _check_printed_axioms(stdout_text: str) -> list[str]:
    return [tok for m in _AXIOM_OUT_RE.finditer(stdout_text or "") for tok in (x.strip() for x in m.group(1).split(",") if x.strip()) if tok not in STANDARD_LEAN_AXIOMS]


def write_lean_kernel_receipt(visited: list[Path], receipt_path: Path, *, toolchain: str, axioms_stdout: str, axioms: list[str] | None = None, sorry_ax_count: int = 0) -> Path:
    eff_ax = list(axioms) if axioms is not None else [t.strip() for m in _AXIOM_OUT_RE.finditer(axioms_stdout or "") for t in m.group(1).split(",") if t.strip()]
    stored = (axioms_stdout or "")[:32000]
    counts: dict[str, int] = {}
    for vf in visited:
        counts[vf.name] = counts.get(vf.name, 0) + 1
    fmap: dict[str, str] = {}
    for vf in visited:
        dig = hashlib.sha256(vf.read_bytes()).hexdigest()
        fmap[vf.resolve().as_posix()] = dig
        if counts[vf.name] == 1:
            fmap[vf.name] = dig
    payload = {"runner": "rds.lean_kernel_runner.v1", "toolchain": str(toolchain or "").strip(), "returncode": 0, "axioms": eff_ax, "sorry_ax_count": int(sorry_ax_count), "axioms_stdout": stored, "axioms_stdout_sha256": hashlib.sha256(stored.encode("utf-8")).hexdigest(), "file_sha256": fmap}
    _fs.atomic_write_json(receipt_path, payload)
    return receipt_path


def verify_lean_kernel_receipt(visited: list[Path], receipt_path: Path | None, *, has_unresolved_imports: bool = False, has_print_axioms: bool = True) -> tuple[bool, list[str], list[str]]:
    if receipt_path is None or not receipt_path.is_file() or not visited:
        return False, [], []
    rec = _fs.read_json_safe(receipt_path)
    if not isinstance(rec, dict) or type(rec.get("returncode")) is not int or rec["returncode"] != 0:
        return False, ["Lean kernel receipt invalid or non-zero returncode"], []
    ax_out = str(rec.get("axioms_stdout") or "")
    has_ax_line = bool(_AXIOM_OUT_RE.search(ax_out) or "does not depend on any axioms" in ax_out)
    if str(rec.get("runner") or "") != "rds.lean_kernel_runner.v1" or not str(rec.get("toolchain") or "").lower().startswith(("lean", "lake")) or not has_ax_line or hashlib.sha256(ax_out.encode("utf-8")).hexdigest() != str(rec.get("axioms_stdout_sha256") or ""):
        return False, [], ["Lean kernel receipt lacks verified compiler provenance"]
    if not isinstance(rec.get("axioms"), list) or type(rec.get("sorry_ax_count")) is not int or rec["sorry_ax_count"] < 0:
        return False, ["Lean kernel receipt missing axioms/sorry_ax_count"], []
    bad_ax = [a for a in dict.fromkeys([*(str(x).strip() for x in rec["axioms"] if str(x).strip()), *_check_printed_axioms(ax_out)]) if a not in STANDARD_LEAN_AXIOMS]
    if bad_ax or rec["sorry_ax_count"] > 0 or "sorryAx" in ax_out:
        return False, [f"non-standard axiom(s): {', '.join(bad_ax or ['sorryAx'])}"], []
    fmap = rec.get("file_sha256")
    if not isinstance(fmap, dict):
        return False, ["missing file_sha256"], []
    counts: dict[str, int] = {}
    for vf in visited:
        counts[vf.name] = counts.get(vf.name, 0) + 1
    for vf in visited:
        dig = hashlib.sha256(vf.read_bytes()).hexdigest()
        if not (fmap.get(vf.resolve().as_posix()) == dig or fmap.get(str(vf)) == dig or (counts[vf.name] == 1 and fmap.get(vf.name) == dig)):
            return False, [], [f"receipt SHA-256 mismatch for {vf.name}"]
    if has_unresolved_imports:
        return False, [], ["unresolved local imports"]
    if not has_print_axioms:
        return False, [], ["missing `#print axioms`"]
    return True, [], []


def audit_lean_cone(entry_paths: list[Path], *, search_roots: list[Path] | None = None, mode: str = "solve", run_compiler: bool = False, kernel_receipt: Path | None = None) -> dict[str, Any]:
    queue = [p.expanduser().resolve() for p in entry_paths if p.is_file()]
    visited, import_edges, all_hits, unresolved = [], [], [], []
    has_witness = has_print_axioms = False
    roots = list(search_roots or [])
    for p in queue:
        for anc in (p.parent, p.parent.parent):
            if anc.is_dir() and anc not in roots:
                roots.append(anc)
            if (anc / "src").is_dir() and (anc / "src") not in roots:
                roots.append(anc / "src")
    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.append(cur)
        masked = strip_lean_comments_and_strings(cur.read_text(encoding="utf-8-sig", errors="replace"))
        has_witness = has_witness or bool(_WITNESS_RE.search(masked))
        has_print_axioms = has_print_axioms or bool(_PRINT_AXIOMS_RE.search(masked))
        all_hits.extend(scan_lean_file(cur))
        deps, unres = resolve_lean_imports_ex(cur, roots)
        unresolved.extend(u for u in unres if u not in unresolved)
        for dep in deps:
            import_edges.append((cur.name, dep.name))
            if dep not in visited and dep not in queue:
                queue.append(dep)
    errors, warnings = [], []
    for h in all_hits:
        msg = f"{Path(h['file']).name}:{h['line']} contains `{h['token']}` ({h['kind']})"
        (warnings if (h["kind"] in ("sorry", "metaprogram") and mode == "solve") else errors).append(msg)
    cand_rec = kernel_receipt or next((r / ".rds" / "lean_kernel_receipt.json" for r in ([visited[0].parent, *roots] if visited else []) if (r / ".rds" / "lean_kernel_receipt.json").is_file()), None)
    rec_ok, rec_errs, rec_warns = verify_lean_kernel_receipt(visited, cand_rec, has_unresolved_imports=bool(unresolved), has_print_axioms=has_print_axioms)
    errors.extend(rec_errs); warnings.extend(rec_warns)
    compiler_status = "receipt_verified" if (rec_ok and not rec_errs) else "skipped"
    if run_compiler and visited and not errors:
        lake_exe, lean_exe = shutil.which("lake"), shutil.which("lean")
        proj_dir = next((r.resolve() for r in roots if (r / "lakefile.lean").is_file() or (r / "lakefile.toml").is_file()), visited[0].parent)
        if lake_exe or lean_exe:
            compiler_status = "passed"
            out_parts = []
            for vf in visited:
                cmd = [lake_exe, "env", "lean", str(vf)] if lake_exe else [str(lean_exe), str(vf)]
                proc = subprocess.run(cmd, cwd=proj_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
                out_parts.append(proc.stdout or "")
                if proc.returncode != 0 or _check_printed_axioms(proc.stdout or ""):
                    compiler_status = "failed"; errors.append(f"Lean compiler failed on {vf.name}"); break
            if compiler_status == "passed" and not unresolved and has_print_axioms:
                write_lean_kernel_receipt(visited, kernel_receipt or (proj_dir / ".rds" / "lean_kernel_receipt.json"), toolchain="Lean 4", axioms_stdout="\n".join(out_parts))
        else:
            compiler_status = "unavailable"; warnings.append("Lean toolchain not on PATH")
    kernel_ok = compiler_status in ("passed", "receipt_verified") and not unresolved and has_print_axioms
    if errors or any(h["kind"] in {"data_sorry", "axiom", "bypass", "vacuous"} for h in all_hits):
        tier = "T0_SKETCH"
    elif any(h["kind"] in {"sorry", "metaprogram"} for h in all_hits) or not has_print_axioms:
        tier = "T1_ELABORATED_DEBT"
    elif not kernel_ok:
        tier = "T1_STATIC_CLEAN"
    else:
        tier = "T3_WITNESSED_VERIFIED" if has_witness else "T2_KERNEL_VERIFIED"
    tag = "[UNVERIFIED PROOF / TOOL-ONLY REFERENCE]" if tier in ("T0_SKETCH", "T1_ELABORATED_DEBT") else ("[STATIC-CLEAN / COMPILER-UNVERIFIED]" if tier == "T1_STATIC_CLEAN" else "VERIFIED")
    return {"ok": not errors, "tier": tier, "kernel_verified": kernel_ok and not errors, "epistemic_tag": tag, "compiler_status": compiler_status, "unresolved_imports": unresolved, "has_witness": has_witness, "has_print_axioms": has_print_axioms, "visited_files": [str(p) for p in visited], "import_edges": import_edges, "hits": all_hits, "errors": errors, "warnings": warnings}


def verify_lean_file(path: Path, *, mode: str = "solve", run_compiler: bool = False) -> dict[str, Any]:
    if not path.is_file():
        return {"ok": False, "file": str(path), "errors": [f"Lean file not found: {path}"], "warnings": []}
    cone = audit_lean_cone([path], mode=mode, run_compiler=run_compiler)
    return {k: cone[k] for k in ("ok", "tier", "epistemic_tag", "visited_files", "hits", "errors", "warnings")} | {"file": str(path)}


def _scope_members(stmts: list[ast.stmt]) -> tuple[dict[str, ast.AST], set[str]]:
    defs, attrs = {}, set()

    def _visit(block: list[ast.stmt]) -> None:
        for node in block:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                defs[node.name] = node
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, (ast.Name, ast.Attribute)):
                        attrs.add(tgt.id if isinstance(tgt, ast.Name) else tgt.attr)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, (ast.Name, ast.Attribute)):
                attrs.add(node.target.id if isinstance(node.target, ast.Name) else node.target.attr)
            elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)):
                for attr_n in ("body", "orelse", "finalbody"):
                    _visit(getattr(node, attr_n, []) or [])
                for h in getattr(node, "handlers", []) or []:
                    _visit(getattr(h, "body", []) or [])

    _visit(stmts)
    return defs, attrs


def verify_code_refs(refs: list[str], *, root: Path | None = None) -> dict[str, Any]:
    errors, checked = [], []
    for ref in refs:
        if "::" not in ref:
            errors.append(f"Invalid code_ref: {ref}"); continue
        rel, sym = ref.split("::", 1)
        p = Path(rel) if Path(rel).is_absolute() or not root else (root / rel)
        if not p.is_file():
            errors.append(f"Missing code_ref file: {ref}"); continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8-sig"))
        except SyntaxError as exc:
            errors.append(f"SyntaxError in {ref}: {exc}"); continue
        parts, cur_body, cur_node, ok = [x for x in sym.strip().split(".") if x], list(tree.body), tree, True
        for i, part in enumerate(parts):
            defs, attrs = _scope_members(cur_body)
            is_last = i == len(parts) - 1
            if part in defs:
                cur_node = defs[part]; cur_body = list(getattr(cur_node, "body", []) or [])
            elif is_last and (part in attrs or (isinstance(cur_node, ast.ClassDef) and isinstance(defs.get("__init__"), (ast.FunctionDef, ast.AsyncFunctionDef)) and any(isinstance(s, ast.Attribute) and isinstance(s.ctx, ast.Store) and isinstance(s.value, ast.Name) and s.value.id == "self" and s.attr == part for s in ast.walk(defs["__init__"])))):
                pass
            else:
                ok = False; break
        (checked if ok and parts else errors).append(ref if (ok and parts) else f"Symbol `{sym}` not found in {rel}")
    return {"ok": not errors, "checked": checked, "errors": errors}


def run_z3_check(script_path: Path, *, timeout: int = 60) -> dict[str, Any]:
    if not script_path.is_file():
        return {"ok": False, "script": str(script_path), "error": f"Z3 script not found: {script_path}"}
    try:
        proc = subprocess.run([sys.executable, "-E", "-s", "-X", "utf8", "-B", str(script_path)], cwd=script_path.parent, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), check=False)
    except subprocess.TimeoutExpired:
        return {"ok": False, "script": str(script_path), "error": f"Z3 timed out after {timeout}s"}
    return {"ok": proc.returncode == 0, "script": str(script_path), "returncode": proc.returncode, "stdout": (proc.stdout or "").strip()[:1000], "stderr": (proc.stderr or "").strip()[:1000]}


def check_formula(expression: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic AST safety/syntax check for a symbolic expression string."""
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        return {"ok": False, "expression": expression, "error": str(exc)}
    names = sorted({n.id for n in ast.walk(tree) if isinstance(n, ast.Name)})
    missing = sorted(set(names) - set((context or {}).keys())) if context else []
    return {"ok": not missing, "expression": expression, "symbols": names, "missing_symbols": missing}


def _explicit_family(row: dict) -> str:
    raw = str(row.get("family") or row.get("method") or "").strip()
    return "" if (not raw or raw.lower() == "default") else raw


def _role_tokens(row: dict) -> set[str]:
    toks = {str(row.get(k) or "").strip().lower() for k in ("role", "kind", "intent", "run_type", "category") if str(row.get(k) or "").strip()}
    rt = row.get("tags")
    if isinstance(rt, (list, tuple, set)):
        toks.update(str(t).strip().lower() for t in rt if str(t).strip())
    elif isinstance(rt, str):
        toks.update(p.strip().lower() for p in rt.replace(",", " ").split() if p.strip())
    for fk, tok in (("ablation", "ablation"), ("is_ablation", "ablation"), ("is_control", "control"), ("is_diagnostic", "diagnostic"), ("is_repro", "repro"), ("challenger", "challenger"), ("is_challenger", "challenger")):
        if _fs.is_truthy_flag(row.get(fk)):
            toks.add(tok)
    return toks


def _finite_metric(row: dict) -> float | None:
    raw = row.get("metric")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        v = float(raw)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _is_dynamic_eval(row: dict) -> bool:
    return _fs.is_truthy_flag(row.get("dynamic_eval")) or str(row.get("distribution") or row.get("eval_distribution") or "").strip().lower() == "dynamic"


def detect_comfort_zone_boomerang(rows: list[dict], *, window: int = 3, min_gain: float = 0.005, lookback: int = 8) -> dict[str, Any]:
    empty = {"boomerang": False, "family": "", "challenger": "", "span": None, "run": []}
    recent = [r for r in rows if isinstance(r, dict)][-lookback:] if lookback > 0 else [r for r in rows if isinstance(r, dict)]
    if len(recent) < window + 1:
        return empty
    latest = recent[-1]
    fam_f = _explicit_family(latest)
    if not fam_f or (_role_tokens(latest) & _RETURN_EXCLUDED_ROLES) or _is_dynamic_eval(latest) or _finite_metric(latest) is None:
        return empty
    ref_h, ref_s = str(latest.get("eval_hash") or "").strip(), str(latest.get("eval_split") or "").strip()
    f_vals, f_runs = [], []
    for idx, r in enumerate(recent):
        if _explicit_family(r) != fam_f or _is_dynamic_eval(r) or (ref_h and str(r.get("eval_hash") or "").strip() != ref_h) or (ref_s and str(r.get("eval_split") or "").strip() != ref_s):
            continue
        if (v := _finite_metric(r)) is not None:
            f_vals.append(v); f_runs.append(str(r.get("id") or r.get("card") or idx))
    if len(f_vals) < window or not math.isfinite(span := max(f_vals) - min(f_vals)) or span >= min_gain:
        return empty
    direction = str(latest.get("direction") or "up").strip().lower()
    if direction in ("down", "lower", "min", "minimize"):
        if all(f_vals[k + 1] < f_vals[k] for k in range(len(f_vals) - 1)):
            return empty
    elif all(f_vals[k + 1] > f_vals[k] for k in range(len(f_vals) - 1)):
        return empty
    first_f = next((i for i, r in enumerate(recent) if _explicit_family(r) == fam_f), len(recent))
    fam_idxs: dict[str, list[int]] = {}
    for idx, r in enumerate(recent):
        if fm := _explicit_family(r):
            fam_idxs.setdefault(fm, []).append(idx)
    def _valid_falsif(row: dict) -> bool:
        st = str(row.get("status") or row.get("outcome") or "").strip().lower()
        return st in ("falsified", "refuted") and not _fs.is_truthy_flag(row.get("degraded_fallback")) and not bool(str(row.get("degraded_from") or "").strip()) and not _fs.is_truthy_flag(row.get("unmatched_stabilizers"))

    cands = [(i, fc, r) for i in range(first_f + 1, len(recent) - 1) if (fc := _explicit_family(r := recent[i])) and fc != fam_f and fam_idxs.get(fc) == [i] and not (_role_tokens(r) & _CHALLENGER_EXCLUDED_ROLES) and not _valid_falsif(r)]
    if not cands:
        return empty
    multi = len({fc for _, fc, _ in cands}) >= 2
    qual = [
        (i, fc, r) for i, fc, r in cands
        if multi
        or (_role_tokens(r) & _CHALLENGER_ROLES)
        or (str(r.get("intent") or "").strip().lower() == "ceiling_lift" and bool(str(r.get("goal_link") or r.get("proposition") or "").strip()))
        or (str(r.get("status") or r.get("outcome") or "").strip().lower() in _ENG_FAIL_STATUSES)
        or _fs.is_truthy_flag(r.get("degraded_fallback"))
        or bool(str(r.get("degraded_from") or "").strip())
        or r.get("metric") is None
    ]
    return {"boomerang": True, "family": fam_f, "challenger": qual[-1][1], "span": round(span, 6), "run": f_runs[-window:]} if qual else empty


def check_stall_history(rows: list[dict], *, window: int = 3, min_gain: float = 0.005, lookback: int = 8) -> dict[str, Any]:
    events = [r for r in rows if isinstance(r, dict)]
    valid = [(r, v) for r in events if not r.get("degraded_fallback") and not r.get("degraded_from") and (v := _finite_metric(r)) is not None]
    boom = detect_comfort_zone_boomerang(events, window=window, min_gain=min_gain, lookback=lookback)
    stall, fam, span, run_ids = False, "", None, []
    if len(valid) >= window:
        tail = valid[-window:]
        if len({str(r.get("family") or r.get("method") or "default") for r, _ in tail}) == 1 and len({str(r.get("split") or r.get("eval_split") or "default") for r, _ in tail}) == 1:
            vals = [v for _, v in tail]
            span = round(max(vals) - min(vals), 6)
            stall = math.isfinite(span) and span < min_gain
            fam = str(tail[0][0].get("family") or tail[0][0].get("method") or "default")
            run_ids = [str(r.get("id") or r.get("card") or i) for i, (r, _) in enumerate(tail)]
    is_b = bool(boom.get("boomerang"))
    return {"flagged": stall, "boomerang": is_b, "pattern": "comfort_zone_boomerang" if is_b else ("consecutive_stall" if stall else ""), "challenger": str(boom.get("challenger") or ""), "family": fam or str(boom.get("family") or ""), "run": run_ids or list(boom.get("run") or []), **({"span": span if span is not None else boom["span"]} if (span is not None or boom.get("span") is not None) else {})}


def check_table_plan(plan_path: Path, *, required_dtype: str = "", domain_profile: str = "") -> dict[str, Any]:
    if not plan_path.is_file():
        return {"ok": False, "errors": [f"TABLE_PLAN not found: {plan_path}"]}
    data = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    errors: list[str] = []
    prof = str(domain_profile or data.get("domain_profile") or data.get("domain") or "").strip().lower()
    det = bool(prof in ("pure_math_lean", "math", "systems_compiler", "systems") or data.get("verification_protocol") or data.get("parity_oracle") or data.get("deterministic") is True)
    seeds = data.get("seeds") or []
    if not det and (not isinstance(seeds, list) or len(seeds) < 3):
        errors.append(f"paper-mode TABLE_PLAN requires >=3 seeds (got {seeds!r})")
    dtype = str(data.get("precision") or data.get("dtype") or ("exact" if prof in ("pure_math_lean", "math") else "")).strip().lower()
    if not dtype and not det:
        errors.append("TABLE_PLAN must declare `precision`")
    elif required_dtype and dtype and dtype != required_dtype.lower():
        errors.append(f"TABLE_PLAN precision mismatch: {dtype!r} != {required_dtype.lower()!r}")
    if not (data.get("baselines") or data.get("methods") or data.get("theorems") or data.get("verification_protocol")):
        errors.append("TABLE_PLAN must declare matched baselines/methods")
    return {"ok": not errors, "seeds": seeds, "precision": dtype, "deterministic_oracle": det, "errors": errors}


def _precision_matches(declared: str, required: str) -> bool:
    req = required.strip().lower()
    if not req:
        return True
    toks = [t for t in re.split(r"[,/+;|&\s]+", declared.strip().lower()) if t]
    return any(tok == req and (i == 0 or toks[i - 1] not in ("not", "no", "non")) for i, tok in enumerate(toks))


def check_stage2_table_plan(plan_path: Path | None, *, stage: str = "stage2", mode: str | None = None, repo_root: Path | None = None, require_json: bool = False, dtype: str | None = None, min_seeds: int | None = None, rl_mode: bool = False) -> dict[str, Any]:
    del rl_mode
    if (mode or "").lower() == "solve" or (stage.lower() != "stage2" and plan_path is None):
        return {"ok": True, "exempt": True, "missing": [], "action": "OK"}
    cand = Path(plan_path) if plan_path is not None else next((Path(repo_root) / rel for rel in (("TABLE_PLAN.json", "docs/table_plan.json") if require_json else ("TABLE_PLAN.json", "docs/table_plan.json", "TABLE_PLAN.md", "docs/table_plan.md")) if repo_root and (Path(repo_root) / rel).is_file()), None)
    if cand is None or not cand.is_file():
        return {"ok": False, "missing": ["table_plan_file"], "action": "Create TABLE_PLAN.json"}
    if cand.suffix.lower() == ".json":
        spec = _fs.read_json_safe(cand)
        if not isinstance(spec, dict):
            return {"ok": False, "missing": ["invalid_json"], "action": "Fix TABLE_PLAN.json"}
        tables = spec.get("tables") if isinstance(spec.get("tables"), list) else [spec]
        missing = []
        if not any(t.get("methods") or t.get("baselines") for t in tables if isinstance(t, dict)):
            missing.append("baselines")
        decl = str(spec.get("precision") or spec.get("dtype") or next((str(t.get("precision") or t.get("dtype") or "") for t in tables if isinstance(t, dict) and (t.get("precision") or t.get("dtype"))), "")).strip().lower()
        if not decl:
            missing.append("precision")
        raw_s = spec.get("seeds") if spec.get("seeds") is not None else spec.get("n_seeds")
        n_s = len(raw_s) if isinstance(raw_s, list) else (int(raw_s) if isinstance(raw_s, int) and not isinstance(raw_s, bool) else 0)
        if n_s < (min_seeds if min_seeds is not None else 1):
            missing.append("seed_or_compute_protocol")
        if dtype and decl and not _precision_matches(decl, dtype):
            missing.append("precision_mismatch")
        return {"ok": not missing, "missing": missing, "action": "OK" if not missing else f"Fix TABLE_PLAN.json: {', '.join(missing)}"}
    txt = cand.read_text(encoding="utf-8-sig", errors="replace").lower()
    missing = [m for m, ks in (("baselines", ("baseline", "method", "基线", "方法")), ("seed_or_compute_protocol", ("seed", "fp32", "bf16", "precision", "种子", "精度"))) if not any(k in txt for k in ks)]
    return {"ok": not missing, "missing": missing, "action": "OK" if not missing else f"Complete TABLE_PLAN.md: {', '.join(missing)}"}


def check_oof_gap(train_score: float, eval_score: float, *, max_gap: float = 0.25) -> dict[str, Any]:
    gap = abs(train_score - eval_score)
    ok = math.isfinite(gap) and gap <= max_gap
    return {"ok": ok, "gap": round(gap, 6), "max_gap": max_gap, "errors": [] if ok else [f"OOF gap {gap:.4f} > {max_gap:.4f}"]}


def probe_npz_shortcut(train_npz: Path, eval_npz: Path) -> dict[str, Any]:
    try:
        import numpy as np
    except ImportError:
        return {"ok": False, "errors": ["numpy required for .npz probe"]}
    errors, warnings = [], []
    with np.load(train_npz) as tr, np.load(eval_npz) as ev:
        key = "states" if ("states" in tr and "states" in ev) else (tr.files[0] if tr.files and tr.files[0] in ev else None)
        if key is None:
            return {"ok": False, "errors": ["no shared array key"]}
        tr_a, ev_a = np.asarray(tr[key]), np.asarray(ev[key])
        overlap = 0
        if tr_a.ndim == 0 or ev_a.ndim == 0 or tr_a.shape[0] == 0 or ev_a.shape[0] == 0:
            warnings.append(f"empty or scalar array on {key}")
        else:
            if tr_a.dtype != ev_a.dtype and np.issubdtype(tr_a.dtype, np.number) and np.issubdtype(ev_a.dtype, np.number):
                common = np.float32 if (np.issubdtype(tr_a.dtype, np.floating) and np.issubdtype(ev_a.dtype, np.floating) and np.float32 in (tr_a.dtype, ev_a.dtype)) else np.result_type(tr_a.dtype, ev_a.dtype)
                tr_a, ev_a = tr_a.astype(common, copy=False), ev_a.astype(common, copy=False)
            overlap = len({r.tobytes() for r in np.ascontiguousarray(tr_a).reshape(tr_a.shape[0], -1)} & {r.tobytes() for r in np.ascontiguousarray(ev_a).reshape(ev_a.shape[0], -1)})
            if overlap > 0:
                errors.append(f"Train/eval exact row leakage on `{key}`: {overlap} overlap(s)")
        if "actions" in tr and "states" in tr and np.asarray(tr["actions"]).ndim >= 2 and np.asarray(tr["actions"]).size > 0 and float(np.std(np.asarray(tr["actions"]))) < 1e-6:
            errors.append("Degenerate constant actions in train set")
    return {"ok": not errors, "key": key, "overlap": overlap, "errors": errors, "warnings": warnings}


def main_probe(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds probe", description="Data shortcut, stall, OOF, and TABLE_PLAN gate.")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--train", type=Path, default=None); ap.add_argument("--eval", type=Path, default=None)
    ap.add_argument("--check-stall-history", "--ledger", dest="stall", type=Path, default=None)
    ap.add_argument("--check-table-plan", "--table-plan", dest="tplan", type=Path, default=None)
    ap.add_argument("--dtype", default="")
    ap.add_argument("--check-oof-gap", nargs=2, type=float, default=None, metavar=("TRAIN", "EVAL"))
    ap.add_argument("--json", "--ai", dest="as_json", action="store_true")
    a = ap.parse_args(argv)
    out: dict[str, Any] = {"ok": True, "errors": []}
    if a.train and a.eval:
        r = probe_npz_shortcut(a.train, a.eval); out["shortcut"] = r; out["errors"].extend(r.get("errors") or [])
    stall_path = a.stall
    if stall_path is None and a.target is not None and a.target.is_dir():
        for cand in (a.target / "ledger" / "experiments.jsonl", a.target / "experiments.jsonl"):
            if cand.is_file():
                stall_path = cand
                break
    if stall_path:
        rows = [json.loads(l) for l in stall_path.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
        out["stall"] = check_stall_history(rows)
    if a.tplan:
        r = check_table_plan(a.tplan, required_dtype=a.dtype); out["table_plan"] = r; out["errors"].extend(r.get("errors") or [])
    if a.check_oof_gap:
        r = check_oof_gap(a.check_oof_gap[0], a.check_oof_gap[1]); out["oof"] = r; out["errors"].extend(r.get("errors") or [])
    out["ok"] = not out["errors"]
    print(json.dumps(out, ensure_ascii=False, indent=None if a.as_json else 2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main_probe())
