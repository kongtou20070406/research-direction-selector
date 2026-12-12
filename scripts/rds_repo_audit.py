"""Deterministic 0-token whole-repository health & risk scanner (stdlib only; Confirmed / Suspicions / Unchecked)."""
from __future__ import annotations
import argparse, ast, bisect, hashlib, io, json, os, re, subprocess, sys, tempfile, tokenize  # noqa: E401
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree as ET
sys.dont_write_bytecode = True
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_pack, rds_repo_scrub; _pk, _sc = rds_repo_pack, rds_repo_scrub  # noqa: E401, E402
_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", "env", "node_modules", "dist", "build", ".gate_cache", ".worktrees", "checkpoints", "wandb", ".rds", ".egg-info"})
_SNAPSHOT_DIRS = frozenset({"experiments", "archive", "archives", "backup", "backups", "vendor", "third_party"})
_TEXT_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".sh", ".ps1", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".md", ".tex", ".bib", ".txt", ".csv", ".tsv", ".lean", ".sql", ".html", ".css"})
_CODE_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".sh", ".ps1", ".lean", ".tex", ".sql"})
_ARTIFACT_EXTS = frozenset({".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".npy", ".tar", ".gz", ".zip", ".bin", ".parquet", ".h5", ".onnx", ".png", ".jpg", ".jpeg", ".pdf", ".svg"})
_SKIP_LINK_DOCS = frozenset({"NOTICE.md", "LICENSE.md", "THIRD_PARTY.md", "CHANGELOG.md"})
_MAX_SCAN_BYTES = 512 * 1024
_SCHEME_RE, _WIN_DRIVE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]+:"), re.compile(r"^[a-zA-Z]:")
_LEGACY_HELP_RE = re.compile(r"\b(legacy|compat|compatibility|deprecated|no-?op|ignored|unused)\b", re.I)
_GENERIC_FN_NAMES = frozenset({"main", "run", "cli", "setup", "load", "save", "parse", "check", "status", "format", "render", "build", "init", "clean", "reset", "help", "version", "get", "set", "read", "write", "update", "delete", "list", "show", "export"})
_PARITY_FILE_HINTS = ("guard", "parity", "causal", "eval", "verify", "check", "gate", "audit")
_PARSE_METHODS = frozenset({"parse_args", "parse_known_args", "parse_intermixed_args", "parse_known_intermixed_args"})
_KNOWN_METHODS, _GRP_METHODS = frozenset({"parse_known_args", "parse_known_intermixed_args"}), frozenset({"add_argument_group", "add_mutually_exclusive_group"})
_safe_rel_key, _has_real_secret = _sc.safe_rel_key, _sc.has_secret_raw
_path_stays_inside, _has_link_below, _scrub_streams = _sc.path_stays_inside, _sc.has_link_below, _sc.scrub_streams
def _disp_id(s: str) -> str: return "<REDACTED_SECRET>" if _has_real_secret(s, is_test=False) else s
def _usage_err(msg: str, **extra: Any) -> dict[str, Any]: return {"ok": False, "usage_error": _sc.scrub_secrets(msg)[0], "confirmed": [], "suspicions": [], "unchecked": [], **extra}
def _safe_rel(p: Path, root: Path) -> tuple[str | None, str]:
    try: raw_rel = p.relative_to(root).as_posix(); return _safe_rel_key(raw_rel), raw_rel
    except ValueError: return None, ""
def _has_ancestor_git(repo: Path) -> bool:
    if os.environ.get("GIT_DIR"): return True
    for d in (repo, *repo.parents):
        try: os.lstat(d / ".git"); return True
        except FileNotFoundError: continue
        except OSError: return True
    return False
def _git_info(repo: Path) -> tuple[str, list[Path] | None, str | None]:
    is_git, rev = _has_ancestor_git(repo), ""
    try: is_git = is_git or subprocess.check_output(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"], text=True, stderr=subprocess.DEVNULL, timeout=10).strip().lower() == "true"
    except (subprocess.SubprocessError, OSError): pass
    if not is_git: return "", None, None
    try: r = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL, timeout=10).strip(); rev = r if re.fullmatch(r"[0-9a-fA-F]{4,40}", r) else ""
    except (subprocess.SubprocessError, OSError): pass
    try: return rev, [repo / p for p in dict.fromkeys(os.fsdecode(part) for part in subprocess.check_output(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], stderr=subprocess.DEVNULL, timeout=15).split(b"\0") if part)], None
    except (subprocess.SubprocessError, OSError) as exc: return rev, None, f"git ls-files failed in git repository ({type(exc).__name__}); refused unfiltered filesystem walk to protect .gitignore boundary"
def _walk_pruned(root: Path) -> tuple[list[Path], list[str]]:
    out, walk_errs = [], []
    def _on_err(exc: OSError) -> None:
        fn = str(getattr(exc, "filename", "") or "")
        lbl = "<REDACTED_SECRET>" if (fn and _has_real_secret(fn, is_test=False)) else ((_safe_rel(Path(fn), root)[0] if fn else None) or type(exc).__name__)
        walk_errs.append(f"Directory unreadable during filesystem walk ({lbl}: {type(exc).__name__}).")
    for dp, dns, fns in os.walk(root, followlinks=False, onerror=_on_err):
        base = Path(dp)
        dns[:] = [d for d in sorted(dns) if d not in _SKIP_DIRS and not _pk.is_link_or_junction(base / d)]
        out.extend(base / fn for fn in sorted(fns))
    return out, walk_errs
def _collect_inventory(repo: Path, *, max_bytes: int = _MAX_SCAN_BYTES, exclude_inodes: set[tuple[int, int]] | None = None, exclude_abs: set[Path] | None = None) -> dict[str, Any]:
    root = repo.expanduser().resolve()
    git_rev, listed, git_err = _git_info(root)
    if git_err:
        return {"repo_root": str(root), "git_rev": git_rev, "source_mode": "git_ls_files_failed", "git_error": git_err, "files": [], "skipped": [], "unreadable": [], "decode_notes": [], "walk_errors": [], "raw_to_pub": {}, "secret_rels": [], "ext_counts": {}, "total_lines": 0}
    candidates, walk_errs = (listed, []) if listed is not None else _walk_pruned(root)
    ex_abs, ex_ino = exclude_abs or set(), exclude_inodes or set()
    files, skipped, unreadable, decode_notes, secret_rels, ext_counts, raw_to_pub, total_lines, sec_idx = [], [], [], [], [], Counter(), {}, 0, 0
    for p in candidates:
        rel, raw_rel = _safe_rel(p, root)
        if not rel or any(part in _SKIP_DIRS for part in Path(rel).parts[:-1]): continue
        is_test_p = raw_rel.startswith("tests/") or "/tests/" in raw_rel
        secret_name = _has_real_secret(raw_rel, is_test=False)
        pub_rel = (f"<REDACTED_SECRET_PATH#{sec_idx}>" if (sec_idx := sec_idx + 1) else rel) if secret_name else rel
        raw_to_pub[raw_rel] = pub_rel
        if secret_name: secret_rels.append(raw_rel)
        if not _path_stays_inside(p, root): skipped.append({"path": pub_rel, "reason": "symlink_outside_repo", "secret_name": secret_name}); continue
        if _has_link_below(p, root): skipped.append({"path": pub_rel, "reason": "symlink_skipped", "secret_name": secret_name}); continue
        try:
            if not p.exists(): skipped.append({"path": pub_rel, "reason": "deleted_in_worktree", "secret_name": secret_name}); continue
            if not p.is_file(): continue
            resolved = p.resolve(); st = resolved.stat()
            if resolved in ex_abs or (st.st_dev, st.st_ino) in ex_ino: continue
            sz = st.st_size
        except OSError as exc: unreadable.append({"path": pub_rel, "error": type(exc).__name__ if secret_name else _sc.scrub_secrets(str(exc))[0], "secret_name": secret_name}); continue
        real_ext = _safe_rel_key(p.suffix.lower()) or "(no_ext)"
        disp_ext = "(redacted_ext)" if (secret_name and real_ext not in _TEXT_EXTS) else real_ext
        ext_counts[disp_ext] += 1
        if sz > max_bytes: skipped.append({"path": pub_rel, "reason": f"oversized ({sz // 1024} KB > {max_bytes // 1024} KB)", "secret_name": secret_name}); continue
        if real_ext not in _TEXT_EXTS and p.name not in ("Makefile", "Dockerfile", "LICENSE"): skipped.append({"path": pub_rel, "reason": f"non_text_ext ({disp_ext})", "secret_name": secret_name}); continue
        try: raw = resolved.read_bytes()
        except OSError as exc: unreadable.append({"path": pub_rel, "error": type(exc).__name__ if secret_name else _sc.scrub_secrets(str(exc))[0], "secret_name": secret_name}); continue
        if b"\x00" in raw[:4096]: skipped.append({"path": pub_rel, "reason": "binary_content", "secret_name": secret_name}); continue
        if real_ext == ".py":
            try: enc, _ = tokenize.detect_encoding(io.BytesIO(raw).readline); text = raw.decode(enc, errors="replace")
            except (SyntaxError, LookupError, UnicodeError, ValueError) as exc:
                decode_notes.append(f"{pub_rel}: Python codec decode fallback ({type(exc).__name__})"); text = raw.decode("utf-8-sig", errors="replace")
        else: text = raw.decode("utf-8", errors="replace")
        n_lines = len(text.splitlines()); total_lines += n_lines
        files.append({"path": pub_rel, "abs": resolved, "ext": real_ext, "bytes": sz, "lines": n_lines, "sha256": hashlib.sha256(raw).hexdigest()[:12], "text": text, "raw": raw if real_ext == ".py" else b"", "secret_name": secret_name, "is_test": is_test_p or p.name.startswith("test_")})
    return {"repo_root": str(root), "git_rev": git_rev, "source_mode": "git_ls_files" if listed is not None else "filesystem_walk", "git_error": None, "files": files, "skipped": skipped, "unreadable": unreadable, "decode_notes": decode_notes, "walk_errors": walk_errs, "raw_to_pub": raw_to_pub, "secret_rels": secret_rels, "ext_counts": dict(ext_counts.most_common(12)), "total_lines": total_lines}
def _extract_argparse_dest(call: ast.Call, text: str = "", sec_lines: set[int] | None = None, ln_idx: tuple[list[int], list[int]] | None = None, sec_sorted: list[int] | None = None) -> tuple[str, bool] | None:
    if any(kw.arg is None for kw in call.keywords) or any(not (isinstance(a, ast.Constant) and isinstance(a.value, str)) for a in call.args): return None
    kws = {kw.arg: kw.value for kw in call.keywords if kw.arg}
    act, h_kw = kws.get("action"), kws.get("help")
    if isinstance(act, ast.Constant) and str(act.value) in ("help", "version"): return None
    if isinstance(h_kw, ast.Constant) and isinstance(h_kw.value, str) and _LEGACY_HELP_RE.search(h_kw.value): return None
    raw_opts = [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
    end_ln = getattr(call, "end_lineno", None) or call.lineno
    lo, hi = _sc.phys_to_sp_bounds(text, call.lineno, end_ln, idx=ln_idx) if (sec_lines and text) else (call.lineno, end_ln)
    in_sec_ln = bool(sec_lines) and ((bisect.bisect_left(sec_sorted, lo) < bisect.bisect_right(sec_sorted, hi)) if sec_sorted is not None else any(lo <= ln <= hi for ln in sec_lines))
    if "dest" in kws:
        if not (isinstance(dk := kws["dest"], ast.Constant) and isinstance(dk.value, str) and dk.value.strip()): return None
        return (dest := dk.value.strip()), (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*raw_opts, dest)))
    if not (opt_names := [o for o in raw_opts if o.startswith("-")]): return None
    dest = next((o for o in opt_names if o.startswith("--")), opt_names[0]).lstrip("-").replace("-", "_")
    return dest, (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*opt_names, dest)))
def _fn_structural_tokens(node: ast.AST) -> frozenset[str]: return frozenset(f"{type(n).__name__}:{getattr(n, 'attr', '')}" for n in ast.walk(node))
def _is_broad_exc(exc_type: ast.expr | None) -> bool: return exc_type is None or (isinstance(exc_type, ast.Name) and exc_type.id in ("Exception", "BaseException")) or (isinstance(exc_type, ast.Tuple) and any(isinstance(e, ast.Name) and e.id in ("Exception", "BaseException") for e in exc_type.elts))
_COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, *_COMPS)
_BIND_N = (ast.ExceptHandler, getattr(ast, "MatchAs", ()), getattr(ast, "MatchStar", ()))
def _walk_scope(root: ast.AST, nested: list[ast.AST] | None = None):
    stk = list(ast.iter_child_nodes(root))
    while stk:
        nd = stk.pop()
        if isinstance(nd, _SCOPES): (nested.append(nd) if nested is not None else None); continue
        yield nd; stk.extend(ast.iter_child_nodes(nd))
def _fn_param_names(args: ast.arguments) -> set[str]: return {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)} | ({args.vararg.arg} if args.vararg else set()) | ({args.kwarg.arg} if args.kwarg else set())
def _nested_free(sub_scopes: list[ast.AST]) -> set[str]:
    out: set[str] = set()
    def _scan_expr(expr: ast.AST, bound: frozenset[str], *, lw: bool = False) -> None:
        inner: list[ast.AST] = []
        for n in (inner.append(expr) or ()) if isinstance(expr, _SCOPES) else [expr, *_walk_scope(expr, inner)]:
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in bound: out.add(n.id)
            elif lw and isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name) and n.target.id not in bound: out.add(n.target.id)
        for ch in inner: _scan_sub(ch, bound)
    def _scan_sub(sc: ast.AST, outer_b: frozenset[str]) -> None:
        if isinstance(sc, _COMPS):
            cur_b = outer_b
            for g in sc.generators: _scan_expr(g.iter, cur_b, lw=True); _scan_expr(g.target, cur_b); cur_b |= {n.id for n in ast.walk(g.target) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}; [_scan_expr(ife, cur_b, lw=True) for ife in g.ifs]
            [_scan_expr(e, cur_b, lw=True) for e in ((sc.key, sc.value) if isinstance(sc, ast.DictComp) else (sc.elt,))]
            return
        inner: list[ast.AST] = []; bnodes = list(_walk_scope(sc, inner)); gn = {nm for n in bnodes if isinstance(n, (ast.Global, ast.Nonlocal)) for nm in n.names}; is_f = isinstance(sc, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        locs = (({n.id for n in bnodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)} | _fn_param_names(sc.args) | {nm for n in bnodes if isinstance(n, _BIND_N) and isinstance((nm := getattr(n, "name", None)), str)}) - gn) if is_f else set()
        hdrs = (*sc.args.defaults, *(x for x in sc.args.kw_defaults if x is not None), *getattr(sc, "decorator_list", ()), *getattr(sc, "type_params", ()), *(a.annotation for a in (*sc.args.posonlyargs, *sc.args.args, *sc.args.kwonlyargs, sc.args.vararg, sc.args.kwarg) if a and a.annotation), *((sc.returns,) if getattr(sc, "returns", None) else ())) if is_f else (*sc.bases, *(kw.value for kw in sc.keywords), *sc.decorator_list, *getattr(sc, "type_params", ()))
        hids = {id(n) for e in hdrs for n in ast.walk(e)}; out.update(gn - outer_b); body_b = (outer_b | locs) if is_f else outer_b
        out.update(n.id for n in bnodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in (outer_b if id(n) in hids else body_b))
        for ch in inner: _scan_sub(ch, outer_b if id(ch) in hids else body_b)
    for sc in sub_scopes: _scan_sub(sc, frozenset())
    return out
def _scan_python_ast(rel: str, text: str, *, raw_bytes: bytes | None = None, is_test: bool, soft_lines: int, max_lines: int, repo_stems: set[str], sec_lines: set[int] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[tuple[str, int, int, frozenset[str]]], bool, str | None]:
    confirmed, suspicions, local_imports, top_funcs, lines = [], [], [], [], text.splitlines()
    n_lines, in_snapshot = len(lines), bool(set(Path(rel).parts[:-1]) & _SNAPSHOT_DIRS)
    if not is_test:
        if n_lines > max_lines: confirmed.append({"code": "FILE-OVER-MAX-LINES", "path": rel, "line": 1, "message": f"{n_lines} lines exceeds hard ceiling {max_lines}"})
        elif n_lines > soft_lines: suspicions.append({"code": "FILE-BLOAT-HOTSPOT", "path": rel, "line": 1, "message": f"{n_lines} lines exceeds recommended {soft_lines}-line target"})
    try: tree = ast.parse(raw_bytes if raw_bytes else text, filename=rel)
    except SyntaxError as exc:
        confirmed.append({"code": "PYTHON-SYNTAX-ERROR", "path": rel, "line": int(exc.lineno or 1), "message": f"SyntaxError: {_sc.scrub_secrets(str(exc.msg))[0]}"})
        return confirmed, suspicions, local_imports, top_funcs, False, None
    except (RecursionError, ValueError, MemoryError, UnicodeError, LookupError) as exc:
        return confirmed, suspicions, local_imports, top_funcs, False, f"{rel}: AST parse skipped ({type(exc).__name__})"
    for node in tree.body:
        if isinstance(node, ast.Import): local_imports.extend(s for a in node.names if (s := a.name.split(".")[0]) in repo_stems and s != Path(rel).stem)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if (s := node.module.split(".")[0]) in repo_stems and s != Path(rel).stem: local_imports.append(s)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not is_test and not in_snapshot:
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            if not node.name.startswith("_") and node.name not in _GENERIC_FN_NAMES and (end_ln - node.lineno) >= 6:
                top_funcs.append((node.name, node.lineno, len(node.args.args) + len(node.args.kwonlyargs), _fn_structural_tokens(node)))
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and not is_test and _is_broad_exc(node.type):
            if len(node.body) == 1 and (isinstance(node.body[0], ast.Pass) or (isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant))):
                suspicions.append({"code": "SWALLOWED-EXCEPT", "path": rel, "line": node.lineno, "message": "Broad `except: pass` silently discards failures; narrow exception type or surface a warning"})
    fns = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    eff_sec = _sc.secret_lines_in_text(text, is_test=False) if sec_lines is None else sec_lines
    ln_idx, sec_sorted = (_sc.line_index(text), sorted(eff_sec)) if eff_sec else (None, None)
    if not is_test:
        for fn in fns:
            sub_scopes: list[ast.AST] = []; snodes = list(_walk_scope(fn, sub_scopes))
            arg_vars, flag_defs, parse_calls, tracked_calls, tracked_b, ctor_p, safe_st, grp_p, sub_p, child_p, parsed_p, dyn = set(), [], [], set(), set(), set(), set(), {}, {}, {}, set(), False
            for n in snodes:
                if isinstance(n, (ast.Assign, ast.AnnAssign)) and isinstance(n.value, ast.Call) and len(raw_ts := (n.targets if isinstance(n, ast.Assign) else [n.target])) == 1 and isinstance(tgt := raw_ts[0], ast.Name):
                    fn_c, tn = n.value.func, tgt.id
                    if (isinstance(fn_c, ast.Name) and fn_c.id == "ArgumentParser") or (isinstance(fn_c, ast.Attribute) and fn_c.attr == "ArgumentParser"): ctor_p.add(tn); safe_st.add(id(tgt))
                    elif isinstance(fn_c, ast.Attribute) and fn_c.attr in _GRP_METHODS and isinstance(fn_c.value, ast.Name): grp_p[tn] = fn_c.value.id; tracked_b.add(id(n.value)); safe_st.add(id(tgt))
                    elif isinstance(fn_c, ast.Attribute) and fn_c.attr == "add_subparsers" and isinstance(fn_c.value, ast.Name): sub_p[tn] = fn_c.value.id; tracked_b.add(id(n.value)); safe_st.add(id(tgt))
                    elif isinstance(fn_c, ast.Attribute) and fn_c.attr == "add_parser" and (par := fn_c.value.id if isinstance(fn_c.value, ast.Name) else (fn_c.value.func.value.id if isinstance(fn_c.value, ast.Call) and isinstance(fn_c.value.func, ast.Attribute) and fn_c.value.func.attr == "add_subparsers" and isinstance(fn_c.value.func.value, ast.Name) else None)):
                        child_p[tn] = sub_p.get(par, par); tracked_b.add(id(n.value)); safe_st.add(id(tgt)); tracked_b.add(id(fn_c.value)) if isinstance(fn_c.value, ast.Call) else None
            def _groot_n(name: str) -> str:
                for _ in range(4): name = grp_p.get(name, name)
                return name
            _groot = lambda call: _groot_n(call.func.value.id) if (isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)) else None
            def _ancs(name: str) -> list[str]:
                out, cur = [name], name
                for _ in range(4):
                    if (nxt := child_p.get(cur)) and nxt not in out: out.append(nxt); cur = nxt
                    else: break
                return out
            for n in snodes:
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _PARSE_METHODS:
                    parse_calls.append(n)
                    if (po := _groot(n)) is None or len(n.args) >= 2 or any(isinstance(a, ast.Starred) for a in n.args) or any(kw.arg in ("namespace", None) for kw in n.keywords): dyn = True
                    else: parsed_p.add(po)
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute) and n.value.func.attr in _PARSE_METHODS:
                    tracked_calls.add(id(n.value)); is_known = n.value.func.attr in _KNOWN_METHODS; dyn = dyn or len(n.targets) > 1
                    for t in n.targets:
                        if isinstance(t, ast.Name): dyn = dyn or is_known; arg_vars.add(t.id)
                        elif isinstance(t, ast.Tuple) and t.elts and isinstance(t.elts[0], ast.Name): dyn = dyn or (not is_known or len(t.elts) != 2 or not isinstance(t.elts[1], ast.Name)); arg_vars.add(t.elts[0].id)
                        else: dyn = True
                elif isinstance(n, ast.AnnAssign) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute) and n.value.func.attr in _PARSE_METHODS:
                    tracked_calls.add(id(n.value)); dyn = dyn or (n.value.func.attr in _KNOWN_METHODS or not isinstance(n.target, ast.Name))
                    if isinstance(n.target, ast.Name): arg_vars.add(n.target.id)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "add_argument":
                    if extracted := _extract_argparse_dest(n, text, eff_sec, ln_idx, sec_sorted): flag_defs.append((extracted[0], extracted[1], n.lineno, _groot(n)))
            if any(id(c) not in tracked_calls for c in parse_calls) or not (arg_vars and flag_defs and parsed_p) or dyn: continue
            safe_name_ids: set[int] = set()
            for _ in range(2):
                for n in snodes:
                    if isinstance(n, ast.Assign) and isinstance(n.value, ast.Name) and n.value.id in arg_vars and all(isinstance(t, ast.Name) for t in n.targets): safe_name_ids.add(id(n.value)); arg_vars.update(t.id for t in n.targets)
                    elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and isinstance(n.value, ast.Name) and n.value.id in arg_vars: safe_name_ids.add(id(n.value)); arg_vars.add(n.target.id)
            used_attrs, gl_nl, free_sub = set(), {nm for n in snodes if isinstance(n, (ast.Global, ast.Nonlocal)) for nm in n.names}, _nested_free(sub_scopes)
            if arg_vars & (gl_nl | free_sub) or any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("locals", "vars") and not n.args and not n.keywords for n in snodes): dyn = True
            for n in snodes:
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in arg_vars:
                    if n.attr == "__dict__": dyn = True; break
                    safe_name_ids.add(id(n.value))
                    if isinstance(n.ctx, ast.Load): used_attrs.add(n.attr)
                elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Attribute) and isinstance(n.target.value, ast.Name) and n.target.value.id in arg_vars: used_attrs.add(n.target.attr)
            if not dyn and any(isinstance(n, ast.Name) and n.id in arg_vars and isinstance(n.ctx, ast.Load) and id(n) not in safe_name_ids for n in snodes): dyn = True
            if not dyn:
                child_p = {k: sub_p.get(v, v) for k, v in child_p.items()}; all_p = parsed_p | set(child_p) | set(child_p.values()) | set(sub_p.values()) | {po for *_, po in flag_defs if po}
                owner, local_p = {**{p: p for p in all_p}, **{g: _groot_n(g) for g in grp_p}, **{s: _groot_n(par) for s, par in sub_p.items()}}, (ctor_p | set(grp_p) | set(sub_p) | set(child_p))
                safe_c = tracked_calls | tracked_b | {id(n.value) for n in snodes if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)}
                p_call_ids = {id(n.func.value) for n in snodes if isinstance(n, ast.Call) and id(n) in safe_c and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and (vn := n.func.value.id) in owner and ((vn in all_p) or (vn in sub_p and n.func.attr == "add_parser") or (vn in grp_p and (n.func.attr == "add_argument" or n.func.attr in _GRP_METHODS)))}
                dirty_p = {n.id for n in snodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and id(n) not in safe_st} | _fn_param_names(fn.args) | gl_nl | free_sub | {nm for n in snodes if isinstance(n, _BIND_N) and isinstance((nm := getattr(n, "name", None)), str)} | {n.name for n in sub_scopes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
                escaped_p = {owner[n.id] for n in snodes if isinstance(n, ast.Name) and n.id in owner and isinstance(n.ctx, ast.Load) and id(n) not in p_call_ids} | {owner[k] for k in owner if k not in local_p or k in dirty_p}
                disp_fn = _disp_id(fn.name)
                for dest, is_sec_d, ln, po in flag_defs:
                    if po and (anc := _ancs(po)) and any(a in parsed_p for a in anc) and not any(a in escaped_p for a in anc) and dest not in used_attrs: confirmed.append({"code": "UNUSED-ARGPARSE-FLAG", "path": rel, "line": ln, "message": f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else dest}` is parsed by argparse in `{disp_fn}()` but never read"})
    if any(h in rel.lower() for h in _PARITY_FILE_HINTS):
        for fn in fns:
            low_fn = fn.name.lower()
            if not any(k in low_fn for k in ("parity", "causal", "blind", "grad", "backward")): continue
            src_seg = "\n".join(lines[fn.lineno - 1 : getattr(fn, "end_lineno", fn.lineno)])
            if "causal" in low_fn and re.search(r"\.sum\(\)\s*(?:\.\s*backward\(|\n[\s\S]{0,120}\.backward\()", src_seg) and "randn" not in src_seg:
                suspicions.append({"code": "CAUSAL-UNWEIGHTED-SUM", "path": rel, "line": fn.lineno, "message": f"`{_disp_id(fn.name)}()` uses unweighted `.sum()` before `.backward()`; signed leaks [a, -a] can cancel to 0"})
            if "parity" in low_fn and re.search(r"(?:if|elif)\s+.*requires_grad\s+and\s+.*requires_grad\s*:", src_seg) and not re.search(r"requires_grad\s*(?:!=|==)|(?:!=|==)\s*[\w.]+\.requires_grad", src_seg):
                suspicions.append({"code": "PARITY-SILENT-DETACH-SKIP", "path": rel, "line": fn.lineno, "message": f"`{_disp_id(fn.name)}()` gates backward parity on `both requires_grad` without mismatch rejection; a detached candidate can silently pass"})
    return confirmed, suspicions, sorted(set(local_imports)), top_funcs, True, None
def _scan_text_privacy_and_links(repo_root: Path, item: dict[str, Any], *, strict_public: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    confirmed, suspicions, link_notes, rel, text, is_test = [], [], [], item["path"], item["text"], bool(item.get("is_test"))
    if item.get("secret_name"): confirmed.append({"code": "SECRET-TOKEN-LEAK", "path": rel, "line": 1, "message": "Potential API/auth secret token embedded in filename"})
    confirmed.extend({"code": "SECRET-TOKEN-LEAK", "path": rel, "line": ln, "message": "Potential API/auth secret token committed in file"} for ln in sorted(_sc.secret_lines_in_text(text, is_test=is_test)))
    if not is_test: (confirmed if strict_public else suspicions).extend({"code": "LOCAL-HOME-PATH", "path": rel, "line": ln, "message": "Hardcoded local user-home path reduces portability / leaks username"} for ln, raw in enumerate(text.splitlines(), 1) if _sc.has_home_path(raw))
    if not is_test and item["ext"] == ".md" and item["abs"].name not in _SKIP_LINK_DOCS:
        in_archive, in_fence = any(any(k in part.lower() for k in ("backup", "archive")) for part in Path(rel).parts[:-1]), False
        for lineno, raw in enumerate(text.splitlines(), 1):
            if raw.strip().startswith("```"): in_fence = not in_fence; continue
            if in_fence: continue
            for href in _sc.iter_md_links(re.sub(r"`[^`]*`", "", raw)):
                if not href or href.startswith(("#", "<")) or _SCHEME_RE.match(href): continue
                target_rel = unquote(href.split("#", 1)[0].split("?", 1)[0].strip())
                if not target_rel or any(ch in target_rel for ch in ("*", "{", "}", "<", ">")): continue
                safe_t = "<REDACTED_SECRET>" if (_has_real_secret(href, is_test=False) or _has_real_secret(target_rel, is_test=False)) else _pk.scrub_text(target_rel)[0]
                if "\x00" in target_rel or target_rel.startswith(("\\\\", "//")) or _WIN_DRIVE_RE.match(target_rel): confirmed.append({"code": "BROKEN-DOC-LINK", "path": rel, "line": lineno, "message": f"Malformed or external Markdown link `{safe_t[:80]}` escapes repository boundary"}); continue
                cand = Path(os.path.normpath(os.path.join(str(repo_root if target_rel.startswith("/") else item["abs"].parent), target_rel.lstrip("/"))))
                if not cand.is_relative_to(repo_root): confirmed.append({"code": "BROKEN-DOC-LINK", "path": rel, "line": lineno, "message": f"Relative Markdown link `{safe_t[:80]}` escapes repository root"}); continue
                try: cand_ok = _path_stays_inside(cand, repo_root, raise_oserror=True) and cand.exists()
                except OSError as exc: link_notes.append(f"Markdown link target unreadable in `{rel}:{lineno}` (`{safe_t[:80]}`: {type(exc).__name__})."); continue
                if not cand_ok: is_arc = in_archive or Path(target_rel).suffix.lower() in _ARTIFACT_EXTS; (suspicions if is_arc else confirmed).append({"code": "STALE-ARTIFACT-OR-ARCHIVE-LINK" if is_arc else "BROKEN-DOC-LINK", "path": rel, "line": lineno, "message": f"Relative link `{safe_t[:80]}` missing locally (archived artifact or backup doc)" if is_arc else f"Relative Markdown link `{safe_t[:80]}` does not exist in repository"})
    return confirmed, suspicions, link_notes
def _junit_counts(xml_p: Path) -> tuple[int, int, int]:
    root = ET.parse(xml_p).getroot()
    if root.tag == "testsuites":
        if any(c.tag != "testsuite" for c in root): raise ValueError("unexpected child under testsuites")
        suites = list(root)
    elif root.tag == "testsuite": suites = [root]
    else: raise ValueError(f"unexpected JUnit root: {root.tag}")
    if not suites or any(ch is not s and ch.tag == "testsuite" for s in suites for ch in s.iter()): raise ValueError("missing or nested testsuite")
    tot_t = tot_s = tot_f = tot_e = 0
    for s in suites:
        if "tests" not in s.attrib or any(c.tag not in ("testcase", "properties", "system-out", "system-err") for c in s): raise ValueError("invalid JUnit testsuite structure")
        t, sk, fl, er = int(s.attrib["tests"]), int(s.attrib.get("skipped", "0")), int(s.attrib.get("failures", "0")), int(s.attrib.get("errors", "0"))
        if min(t, sk, fl, er) < 0 or sk > t: raise ValueError("invalid JUnit counts")
        tcs = [c for c in s if c.tag == "testcase"]
        if len(list(s.iter("testcase"))) != len(tcs) or any(len(list(s.iter(tg))) != sum(len(c.findall(tg)) for c in tcs) for tg in ("failure", "error", "skipped")): raise ValueError("non-flat JUnit testcase/outcome structure")
        if tcs:
            tc_f, tc_e, tc_sk = sum(len(c.findall("failure")) for c in tcs), sum(len(c.findall("error")) for c in tcs), sum(1 for c in tcs if c.find("skipped") is not None)
            if len(tcs) != t or tc_f != fl or tc_e != er or tc_sk != sk: raise ValueError("JUnit testcase details contradict suite counts")
        tot_t += t; tot_s += sk; tot_f += fl; tot_e += er
    if root.tag == "testsuites":
        for k, exp in (("tests", tot_t), ("skipped", tot_s), ("failures", tot_f), ("errors", tot_e)):
            if k in root.attrib and int(root.attrib[k]) != exp: raise ValueError(f"JUnit root {k} contradicts suites")
    return tot_t, tot_s, tot_f + tot_e
def _match_inv_node(fn: str, raw_r: str, safe_r: str) -> bool:
    norms, b_raw, b_safe = {fn, fn.replace("\\", "/")}, raw_r.rsplit("/", 1)[-1], safe_r.rsplit("/", 1)[-1]
    cands = {raw_r, safe_r, raw_r.replace("/", "\\"), safe_r.replace("/", "\\"), b_raw, b_safe}
    return bool(norms & cands) or any(x.endswith(sep + b) for x in norms for sep in ("/", "\\") for b in (b_raw, b_safe))
def _run_optin_invariants(repo_root: Path, *, raw_to_pub: dict[str, str] | None = None, has_repo_secret_names: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    confirmed, executed, notes, py_base = [], [], [], [sys.executable, "-E", "-s", "-X", "utf8", "-B"]
    try: raw_invs = sorted((repo_root / "tests").glob("*invariant*.py")) if (repo_root / "tests").is_dir() else []
    except OSError as exc: notes.append(f"tests/ invariant discovery failed ({type(exc).__name__})."); raw_invs = []
    inv_tests = [p for p in raw_invs if _path_stays_inside(p, repo_root) and not _has_link_below(p, repo_root)]
    if len(inv_tests) < len(raw_invs): notes.append("Skipped invariant test file(s) symlinked or escaping repository boundary.")
    r2p, inv_ents = raw_to_pub or {}, []
    for p in inv_tests:
        rr = p.relative_to(repo_root).as_posix(); sr = _safe_rel_key(rr); is_sec = _has_real_secret(rr, is_test=False)
        pub = r2p[rr] if (rr in r2p and (not is_sec or r2p[rr].startswith("<REDACTED_SECRET"))) else ("<REDACTED_SECRET>" if is_sec else sr)
        inv_ents.append((rr, sr, pub, is_sec))
    has_sec_any = has_repo_secret_names or any(e[3] for e in inv_ents)
    cr = repo_root / "scripts" / "check_routes.py"
    try: cr_ok = cr.is_file()
    except OSError as exc: notes.append(f"scripts/check_routes.py unreadable ({type(exc).__name__})."); cr_ok = False
    _run_sp = lambda cmd, to: subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=to)
    if cr_ok:
        if not _path_stays_inside(cr, repo_root) or _has_link_below(cr, repo_root): notes.append("Skipped scripts/check_routes.py because it is a symlink or resolves outside repository boundary.")
        else:
            try:
                cp = _run_sp([*py_base, str(cr), "--repo-only"], 60); executed.append({"name": "scripts/check_routes.py --repo-only", "rc": cp.returncode})
                if cp.returncode != 0: confirmed.append({"code": "INVARIANT-CHECK-FAILED", "path": "scripts/check_routes.py", "line": 1, "message": f"scripts/check_routes.py failed (rc={cp.returncode}); raw output suppressed because repository contains secret-named files" if has_sec_any else _scrub_streams(cp.stdout, cp.stderr)[:240]})
            except (subprocess.TimeoutExpired, OSError) as exc: notes.append(f"scripts/check_routes.py did not complete ({type(exc).__name__}).")
    if inv_tests:
        py_iso, runner = [sys.executable, "-I", "-X", "utf8", "-B"], "import sys, pytest; sys.path.insert(0, sys.argv[1]); raise SystemExit(pytest.main(sys.argv[2:]))"
        try:
            probe = _run_sp([*py_iso, "-c", "import pytest; assert hasattr(pytest, 'main')"], 15)
            if probe.returncode != 0:
                perr = _scrub_streams(probe.stdout, probe.stderr)
                is_missing = (perr.splitlines()[-1].strip() if perr else "") == "ModuleNotFoundError: No module named 'pytest'"
                p_tail = "raw output suppressed: secret filename in repo" if has_sec_any else perr[-180:]
                notes.append("Invariant tests skipped: pytest is not installed in isolated Python environment." if is_missing else f"Invariant tests skipped: pytest import failed in isolated environment ({p_tail}).")
            else:
                with tempfile.TemporaryDirectory(prefix="rds_inv_") as td:
                    xml_p = Path(td) / "junit.xml"
                    cp = _run_sp([*py_iso, "-c", runner, str(repo_root), "-p", "no:cacheprovider", "-q", "-r", "fE", f"--junitxml={xml_p}", *[str(p) for p in inv_tests]], 90)
                    clean_msg = _scrub_streams(cp.stdout, cp.stderr)
                    xml_ok, tests_ran, skipped_n, xml_bad = False, 0, 0, 0
                    try:
                        if xml_p.is_file(): tests_ran, skipped_n, xml_bad = _junit_counts(xml_p); xml_ok = True
                    except (ET.ParseError, OSError, ValueError, LookupError) as xexc: notes.append(f"Invariant JUnit XML unreadable ({type(xexc).__name__}).")
                    eff_tests = max(0, tests_ran - skipped_n)
                    safe_diag = f"rc={cp.returncode}, tests={tests_ran}, skipped={skipped_n}, bad={xml_bad} (raw output suppressed: secret filename in repo)" if has_sec_any else clean_msg[-200:]
                    if cp.returncode == 1 or xml_bad > 0 or cp.returncode not in (0, 2, 3, 4, 5):
                        executed.append({"name": f"pytest ({len(inv_tests)} invariant test file(s))", "rc": cp.returncode})
                        raw_out = f"{cp.stdout or ''}\n{cp.stderr or ''}"
                        summary = raw_out.rsplit("short test summary info", 1)[-1] if "short test summary info" in raw_out else ""
                        failed_nodes = re.findall(r"^(?:FAILED|ERROR)\s+([^\s:]+)(?:::|\s|$)", summary, re.M)
                        hit_rel = next((pub for fn in failed_nodes for raw_r, safe_r, pub, _ in inv_ents if _match_inv_node(fn, raw_r, safe_r)), inv_ents[0][2] if len(inv_ents) == 1 else "tests/")
                        prefix = f"JUnit XML reported {xml_bad} failure(s)/error(s) despite rc={cp.returncode}: " if (cp.returncode in (0, 5) and xml_bad > 0) else ""
                        confirmed.append({"code": "INVARIANT-TEST-FAILED", "path": hit_rel, "line": 1, "message": (prefix + safe_diag).strip()[:240]})
                    elif cp.returncode == 5: notes.append(f"Invariant test files found ({len(inv_tests)}), but pytest collected 0 tests.")
                    elif cp.returncode in (2, 3, 4): notes.append(f"Invariant pytest stopped before test completion (rc={cp.returncode}): {safe_diag[:180]}")
                    elif not xml_ok: notes.append("Invariant pytest exited 0 without readable JUnit XML evidence; executed test count unverified.")
                    elif eff_tests == 0: notes.append(f"Invariant pytest exited 0 with 0 executed non-skipped tests (tests={tests_ran}, skipped={skipped_n}).")
                    else: executed.append({"name": f"pytest ({len(inv_tests)} invariant test file(s))", "rc": 0})
        except (subprocess.TimeoutExpired, OSError) as exc: notes.append(f"Invariant pytest execution did not complete ({type(exc).__name__}).")
    if not executed and not notes: notes.append("No auto-discoverable invariant hooks (scripts/check_routes.py or tests/*invariant*.py) found under --run-invariants")
    return confirmed, executed, notes
def run_repo_audit(repo: Path, *, pack_out: Path | None = None, run_invariants: bool = False, strict_public: bool = False, soft_lines: int = 600, max_lines: int = 1000, max_pack_chars: int = 24000) -> dict[str, Any]:
    """Run deterministic 0-token whole-repo audit returning Confirmed / Suspicion / Unchecked buckets."""
    try:
        root = repo.expanduser().resolve()
        if not root.is_dir(): return _usage_err(f"repo directory does not exist: {repo}")
    except (OSError, RuntimeError) as exc: return _usage_err(f"invalid repo path: {exc}")
    ex_abs, ex_ino = set(), set()
    if pack_out is not None:
        try:
            safe_pack, pack_err = _pk.validate_pack_target(pack_out, repo_root=root, repo_raw=repo)
            if pack_err or safe_pack is None: return _usage_err(pack_err or f"invalid pack target: {pack_out}")
            ex_abs.add(safe_pack)
            if safe_pack.exists(): st = safe_pack.stat(); ex_ino.add((st.st_dev, st.st_ino))
        except (OSError, RuntimeError) as exc: return _usage_err(f"invalid pack target: {exc}")
    inv = _collect_inventory(root, exclude_inodes=ex_ino, exclude_abs=ex_abs)
    if inv.get("git_error"): return _usage_err(inv["git_error"], source_mode=inv["source_mode"], unchecked=[_sc.scrub_secrets(inv["git_error"])[0]])
    files, py_files = inv["files"], [f for f in inv["files"] if f["ext"] == ".py"]
    repo_stems = {Path(f["path"]).stem for f in py_files}
    confirmed, suspicions, import_graph, parse_notes, py_parsed_ok = [], [], {}, list(inv.get("decode_notes") or []), 0
    func_registry: dict[str, list[tuple[str, int, int, frozenset[str]]]] = defaultdict(list)
    for entry in (*inv["skipped"], *inv["unreadable"]):
        if entry.get("secret_name"): confirmed.append({"code": "SECRET-TOKEN-LEAK", "path": entry["path"], "line": 1, "message": "Potential API/auth secret token embedded in filename"})
    for f in files:
        c_t, s_t, l_notes = _scan_text_privacy_and_links(root, f, strict_public=strict_public)
        confirmed.extend(c_t); suspicions.extend(s_t); parse_notes.extend(l_notes)
        if f["ext"] == ".py":
            c_p, s_p, imps, tfs, parsed_ok, p_note = _scan_python_ast(f["path"], f["text"], raw_bytes=f.get("raw"), is_test=bool(f.get("is_test")), soft_lines=soft_lines, max_lines=max_lines, repo_stems=repo_stems)
            confirmed.extend(c_p); suspicions.extend(s_p)
            if parsed_ok: py_parsed_ok += 1
            if p_note: parse_notes.append(p_note)
            if imps: import_graph[f["path"]] = imps
            for fn_name, ln, n_args, toks in tfs: func_registry[fn_name].append((f["path"], ln, n_args, toks))
    for fn_name, entries in sorted(func_registry.items()):
        if len(entries) < 2: continue
        matched, first_loc, lim = set(), None, min(len(entries), 24)
        for i in range(lim):
            p1, ln1, a1, t1 = entries[i]
            for j in range(i + 1, lim):
                p2, _ln2, a2, t2 = entries[j]
                if p1 != p2 and a1 == a2 and (len(t1 & t2) / max(1, len(t1 | t2))) >= 0.65: matched.update((p1, p2)); first_loc = first_loc or (p1, ln1)
        if len(matched) >= 2 and first_loc is not None: suspicions.append({"code": "DUPLICATE-HELPER", "path": first_loc[0], "line": first_loc[1], "message": f"Structurally similar helper `{_disp_id(fn_name)}` duplicated across {len(matched)} files: {', '.join(sorted(matched)[:4])}"})
    invariants_run, unchecked = [], ["Static analysis cannot certify runtime numerical/gradient parity, GPU kernel behavior, or dataset train/val split independence.", *parse_notes, *(inv.get("walk_errors") or [])]
    if run_invariants:
        c_inv, invariants_run, extra_un = _run_optin_invariants(root, raw_to_pub=inv.get("raw_to_pub"), has_repo_secret_names=bool(inv.get("secret_rels")))
        confirmed.extend(c_inv); unchecked.extend(extra_un)
    else: unchecked.append("Runtime invariants and full unit test suite were NOT executed (pass --run-invariants or run pytest).")
    if inv["skipped"]: unchecked.append(f"{len(inv['skipped'])} file(s) skipped (binary, non-text extension, oversized >512KB, deleted, or external symlink).")
    if inv["unreadable"]: unchecked.append(f"{len(inv['unreadable'])} file(s) were unreadable on disk.")
    code_files = [f for f in files if f["ext"] in _CODE_EXTS]
    report: dict[str, Any] = {"ok": not confirmed, "repo_root": _sc.public_path(str(root)), "git_rev": inv["git_rev"], "source_mode": inv["source_mode"], "checked_summary": {"files_scanned": len(files), "python_files": len(py_files), "python_ast_parsed": py_parsed_ok, "total_lines": inv["total_lines"], "skipped_count": len(inv["skipped"]), "unreadable_count": len(inv["unreadable"]), "ext_counts": inv["ext_counts"], "invariants_executed": invariants_run}, "largest_code_files": [{"path": f["path"], "lines": f["lines"], "bytes": f["bytes"]} for f in sorted(code_files, key=lambda x: -x["lines"])[:10]], "largest_files": [{"path": f["path"], "lines": f["lines"], "bytes": f["bytes"]} for f in sorted(files, key=lambda x: -x["lines"])[:10]], "import_graph": import_graph, "confirmed": confirmed, "suspicions": suspicions, "unchecked": unchecked, "skipped_files": [{"path": s["path"], "reason": s["reason"]} for s in inv["skipped"][:40]], "unreadable_files": [{"path": u["path"], "error": u["error"]} for u in inv["unreadable"][:20]]}
    if pack_out is not None:
        try: report["pack"] = _pk.write_audit_context(report, root, pack_out, max_chars=max_pack_chars, text_cache={f["path"]: f["text"] for f in files}, repo_raw=repo)
        except (OSError, ValueError) as exc: return _usage_err(f"failed to write pack dossier: {exc}")
    return report
def format_report_text(rep: dict[str, Any]) -> str:
    if rep.get("usage_error"): return _pk.scrub_secrets(f"rds verify --repo: {rep['usage_error']}")[0]
    cs = rep.get("checked_summary") or {}
    lines = [
        f"REPO AUDIT [{'PASS' if rep.get('ok') else 'FAIL'}] root={rep.get('repo_root')} rev={rep.get('git_rev') or 'nogit'}",
        f"  Checked  : {cs.get('files_scanned', 0)} files ({cs.get('python_ast_parsed', 0)}/{cs.get('python_files', cs.get('python_ast_parsed', 0))} .py AST, {cs.get('total_lines', 0)} lines, skipped={cs.get('skipped_count', 0)}, unreadable={cs.get('unreadable_count', 0)})",
        f"  Confirmed: {len(rep.get('confirmed') or [])} | Suspicions: {len(rep.get('suspicions') or [])} | Unchecked: {len(rep.get('unchecked') or [])}",
        *[f"  [CONFIRMED] {d['code']} {d['path']}:{d['line']} — {d['message']}" for d in (rep.get("confirmed") or [])[:15]],
        *[f"  [SUSPICION] {s['code']} {s['path']}:{s['line']} — {s['message']}" for s in (rep.get("suspicions") or [])[:15]],
        *[f"  [UNCHECKED] {u}" for u in (rep.get("unchecked") or [])[:8]],
    ]
    if pk := rep.get("pack"): lines.append(f"  [PACKED]    {pk['out_path']} ({pk['chars']} chars, redacted={pk['redacted_count']})")
    return _pk.scrub_secrets("\n".join(lines))[0]
class _ScrubParser(argparse.ArgumentParser):
    def error(self, message: str) -> None: self.exit(2, f"{self.prog}: error: {_sc.scrub_secrets(message)[0]}\n")
def main(argv: list[str] | None = None) -> int:
    ap = _ScrubParser(description="0-token whole-repository health & risk audit.")
    for k, flag_kw in (("repo", {"nargs": "?", "type": Path, "default": Path(".")}), ("--pack", {"type": Path, "default": None}), ("--run-invariants", {"action": "store_true"}), ("--strict-public", {"action": "store_true"}), ("--soft-lines", {"type": int, "default": 600}), ("--max-lines", {"type": int, "default": 1000}), ("--max-pack-chars", {"type": int, "default": 24000}), ("--json", {"action": "store_true"})): ap.add_argument(k, **flag_kw)
    args = ap.parse_args(argv)
    rep = run_repo_audit(args.repo, pack_out=args.pack, run_invariants=bool(args.run_invariants), strict_public=bool(args.strict_public), soft_lines=args.soft_lines, max_lines=args.max_lines, max_pack_chars=args.max_pack_chars)
    if rep.get("usage_error"): print(json.dumps(_pk.scrub_json_obj(rep), ensure_ascii=False, indent=2) if args.json else format_report_text(rep), file=sys.stdout if args.json else sys.stderr); return 2
    print(json.dumps(_pk.scrub_json_obj(rep), ensure_ascii=False, indent=2) if args.json else format_report_text(rep))
    return 0 if rep.get("ok") else 1
if __name__ == "__main__": raise SystemExit(main())
