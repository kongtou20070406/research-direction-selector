"""Python AST static risk analyzer for whole-repo audit (stdlib only; companion to rds_repo_audit)."""
from __future__ import annotations
import ast, bisect, re, sys  # noqa: E401
from collections import defaultdict
from pathlib import Path
from typing import Any
sys.dont_write_bytecode = True
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_scrub as _sc  # noqa: E402
_SNAPSHOT_DIRS = frozenset({"experiments", "archive", "archives", "backup", "backups", "vendor", "third_party"})
_LEGACY_HELP_RE = re.compile(r"\b(legacy|compat|compatibility|deprecated|no-?op|ignored|unused)\b", re.I)
_GENERIC_FN_NAMES = frozenset({"main", "run", "cli", "setup", "load", "save", "parse", "check", "status", "format", "render", "build", "init", "clean", "reset", "help", "version", "get", "set", "read", "write", "update", "delete", "list", "show", "export"})
_PARITY_FILE_HINTS = ("guard", "parity", "causal", "eval", "verify", "check", "gate", "audit")
_PARSE_METHODS = frozenset({"parse_args", "parse_known_args", "parse_intermixed_args", "parse_known_intermixed_args"})
_KNOWN_METHODS, _GRP_METHODS = frozenset({"parse_known_args", "parse_known_intermixed_args"}), frozenset({"add_argument_group", "add_mutually_exclusive_group"})
_COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, *_COMPS)
_BIND_N = (ast.ExceptHandler, getattr(ast, "MatchAs", ()), getattr(ast, "MatchStar", ()), getattr(ast, "MatchMapping", ()))
_COMPOUND_ST = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, getattr(ast, "TryStar", ()), ast.With, ast.AsyncWith, getattr(ast, "Match", ()))
_isa, _has_real_secret = isinstance, _sc.has_secret_raw
_f = lambda cd, p, ln, msg: {"code": cd, "path": p, "line": ln, "message": msg}
_disp_id = lambda s: "<REDACTED_SECRET>" if _has_real_secret(s, is_test=False) else s
_bind_nm = lambda n: getattr(n, "name", None) or getattr(n, "rest", None)
_fn_structural_tokens = lambda node: frozenset(f"{type(n).__name__}:{getattr(n, 'attr', '')}" for n in ast.walk(node))
_is_broad_exc = lambda e: e is None or (_isa(e, ast.Name) and e.id in ("Exception", "BaseException")) or (_isa(e, ast.Tuple) and any(_isa(x, ast.Name) and x.id in ("Exception", "BaseException") for x in e.elts))
_fn_param_names = lambda a: {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)} | ({a.vararg.arg} if a.vararg else set()) | ({a.kwarg.arg} if a.kwarg else set())
def _walk_scope(root: ast.AST, nested: list[ast.AST] | None = None):
    stk = list(ast.iter_child_nodes(root))
    while stk:
        if _isa(nd := stk.pop(), _SCOPES): (nested.append(nd) if nested is not None else None); continue
        yield nd; stk.extend(ast.iter_child_nodes(nd))
def _tgt_names(t: ast.AST) -> set[str]:
    out, st = set(), [t]
    while st:
        if _isa(x := st.pop(), ast.Name): out.add(x.id)
        elif _isa(x, (ast.Tuple, ast.List)): st.extend(x.elts)
        elif _isa(x, ast.Starred): st.append(x.value)
    return out
def _collect_bi(nodes, bm: set[str], bf: set[str]) -> None:
    for n in nodes:
        if _isa(n, ast.Import): [bm.add(a.asname or "builtins") for a in n.names if a.name == "builtins"]
        elif _isa(n, ast.ImportFrom) and n.module == "builtins" and n.level == 0: [bf.add(a.asname or a.name) for a in n.names if a.name in ("locals", "vars")]
        elif _isa(n, (ast.Assign, ast.AnnAssign)) and n.value is not None and len(ts := (n.targets if _isa(n, ast.Assign) else [n.target])) == 1 and _isa(ts[0], ast.Name):
            v, tn = n.value, ts[0].id
            if (_isa(v, ast.Name) and v.id in bf) or (_isa(v, ast.Attribute) and v.attr in ("locals", "vars") and _isa(v.value, ast.Name) and v.value.id in bm): bf.add(tn)
            elif _isa(v, ast.Name) and v.id in bm: bm.add(tn)
_is_dyn_loc = lambda n, bm, bf: _isa(n, ast.Call) and not n.args and not n.keywords and ((_isa(n.func, ast.Name) and n.func.id in bf) or (_isa(n.func, ast.Attribute) and n.func.attr in ("locals", "vars") and _isa(n.func.value, ast.Name) and n.func.value.id in bm))
def _extract_argparse_dest(call: ast.Call, text: str = "", sec_lines: set[int] | None = None, ln_idx: tuple[list[int], list[int]] | None = None, sec_sorted: list[int] | None = None) -> tuple[str, bool] | None:
    if any(kw.arg is None for kw in call.keywords) or any(not (_isa(a, ast.Constant) and _isa(a.value, str)) for a in call.args): return None
    kws = {kw.arg: kw.value for kw in call.keywords if kw.arg}; act, h_kw = kws.get("action"), kws.get("help")
    if (_isa(act, ast.Constant) and str(act.value) in ("help", "version")) or (_isa(h_kw, ast.Constant) and _isa(h_kw.value, str) and _LEGACY_HELP_RE.search(h_kw.value)): return None
    raw_opts, end_ln = [a.value for a in call.args if _isa(a, ast.Constant) and _isa(a.value, str)], (getattr(call, "end_lineno", None) or call.lineno)
    lo, hi = _sc.phys_to_sp_bounds(text, call.lineno, end_ln, idx=ln_idx) if (sec_lines and text) else (call.lineno, end_ln)
    in_sec_ln = bool(sec_lines) and ((bisect.bisect_left(sec_sorted, lo) < bisect.bisect_right(sec_sorted, hi)) if sec_sorted is not None else any(lo <= ln <= hi for ln in sec_lines))
    if "dest" in kws:
        if not (_isa(dk := kws["dest"], ast.Constant) and _isa(dk.value, str) and dk.value.strip()): return None
        return (dest := dk.value.strip()), (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*raw_opts, dest)))
    if not (opt_names := [o for o in raw_opts if o.startswith("-")]): return None
    dest = next((o for o in opt_names if o.startswith("--")), opt_names[0]).lstrip("-").replace("-", "_")
    return dest, (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*opt_names, dest)))
def _nested_free(sub_scopes: list[ast.AST], bm: set[str], bf: set[str]) -> tuple[set[str], bool]:
    out, dyn_l = set(), False
    def _scan_expr(expr: ast.AST, bound: frozenset[str], *, lw: bool = False, in_outer: bool = False, ch_b: frozenset[str] | None = None) -> None:
        nonlocal dyn_l; inner: list[ast.AST] = []; cb = bound if ch_b is None else ch_b
        for n in (inner.append(expr) or ()) if _isa(expr, _SCOPES) else [expr, *_walk_scope(expr, inner)]:
            if _isa(n, ast.Name) and _isa(n.ctx, ast.Load) and n.id not in bound: out.add(n.id)
            elif lw and _isa(n, ast.NamedExpr) and _isa(n.target, ast.Name) and n.target.id not in bound: out.add(n.target.id)
            if in_outer and _is_dyn_loc(n, bm, bf): dyn_l = True
        for ch in inner: _scan_sub(ch, cb, hdr_b=bound, in_outer=in_outer)
    def _scan_sub(sc: ast.AST, outer_b: frozenset[str], *, hdr_b: frozenset[str] | None = None, in_outer: bool = False) -> None:
        nonlocal dyn_l; hb = outer_b if hdr_b is None else hdr_b
        if _isa(sc, _COMPS):
            cur_b = outer_b
            for i, g in enumerate(sc.generators): _scan_expr(g.iter, hb if i == 0 else cur_b, lw=True, in_outer=in_outer, ch_b=(outer_b if i == 0 else None)); _scan_expr(g.target, cur_b, lw=True, in_outer=in_outer); cur_b |= _tgt_names(g.target); [_scan_expr(ife, cur_b, lw=True, in_outer=in_outer) for ife in g.ifs]
            [_scan_expr(e, cur_b, lw=True, in_outer=in_outer) for e in ((sc.key, sc.value) if _isa(sc, ast.DictComp) else (sc.elt,))]
            return
        if _isa(sc, ast.ClassDef):
            [_scan_expr(e, hb, lw=in_outer, in_outer=in_outer, ch_b=outer_b) for e in (*sc.bases, *(kw.value for kw in sc.keywords), *sc.decorator_list, *getattr(sc, "type_params", ()))]
            cls_gn = {nm for n in _walk_scope(sc) if _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}; cls_b = set(outer_b) - cls_gn; out.update(cls_gn - outer_b)
            for st in sc.body:
                fb = frozenset(cls_b)
                if _isa(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    if getattr(st, "value", None) is not None: _scan_expr(st.value, fb, ch_b=outer_b)
                    if _isa(st, ast.AnnAssign): _scan_expr(st.annotation, fb, ch_b=outer_b)
                    ts = st.targets if _isa(st, ast.Assign) else [st.target]; [_scan_expr(t, fb, ch_b=outer_b) for t in ts]
                    if not _isa(st, ast.AugAssign) and getattr(st, "value", None) is not None: [cls_b.update(_tgt_names(t) - cls_gn) for t in ts]
                elif _isa(st, ast.Delete): [_scan_expr(t, fb, ch_b=outer_b) for t in st.targets]; [cls_b.difference_update(_tgt_names(t)) for t in st.targets]
                elif _isa(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): _scan_sub(st, outer_b, hdr_b=fb); (cls_b.add(st.name) if st.name not in cls_gn else None)
                elif _isa(st, (ast.Import, ast.ImportFrom)): cls_b.update({(a.asname or a.name.split(".")[0]) for a in st.names if a.name != "*"} - cls_gn)
                elif not _isa(st, (ast.Global, ast.Nonlocal)): _scan_expr(st, fb, ch_b=outer_b); [cls_b.difference_update(_tgt_names(t)) for n in _walk_scope(st) if _isa(n, ast.Delete) for t in n.targets]
            return
        inner: list[ast.AST] = []; bnodes = list(_walk_scope(sc, inner))
        hdrs = (*sc.args.defaults, *(x for x in sc.args.kw_defaults if x is not None), *getattr(sc, "decorator_list", ()), *getattr(sc, "type_params", ()), *(a.annotation for a in (*sc.args.posonlyargs, *sc.args.args, *sc.args.kwonlyargs, sc.args.vararg, sc.args.kwarg) if a and a.annotation), *((sc.returns,) if getattr(sc, "returns", None) else ()))
        hids = {id(n) for e in hdrs for n in ast.walk(e)}; gn = {nm for n in bnodes if id(n) not in hids and _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}
        locs = ({n.id for n in bnodes if id(n) not in hids and _isa(n, ast.Name) and _isa(n.ctx, ast.Store)} | _fn_param_names(sc.args) | {nm for n in bnodes if id(n) not in hids and _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)} | {(a.asname or a.name.split(".")[0]) for n in bnodes if id(n) not in hids and _isa(n, (ast.Import, ast.ImportFrom)) for a in n.names if a.name != "*"} | {ch.name for ch in inner if id(ch) not in hids and _isa(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))} | {tp.name for tp in getattr(sc, "type_params", ()) if _isa(getattr(tp, "name", None), str)}) - gn
        out.update((gn - outer_b) | ({n.target.id for n in bnodes if id(n) in hids and _isa(n, ast.NamedExpr) and _isa(n.target, ast.Name)} - hb))
        if in_outer and any(id(n) in hids and _is_dyn_loc(n, bm, bf) for n in bnodes): dyn_l = True
        body_b = outer_b | locs; out.update(n.id for n in bnodes if _isa(n, ast.Name) and _isa(n.ctx, ast.Load) and n.id not in (hb if id(n) in hids else body_b))
        for ch in inner: _scan_sub(ch, outer_b if id(ch) in hids else body_b, hdr_b=(hb if id(ch) in hids else None), in_outer=(in_outer and id(ch) in hids))
    for sc in sub_scopes: _scan_sub(sc, frozenset(), in_outer=True)
    return out, dyn_l
def _scan_python_ast(rel: str, text: str, *, raw_bytes: bytes | None = None, is_test: bool, soft_lines: int, max_lines: int, repo_stems: set[str], sec_lines: set[int] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[tuple[str, int, int, frozenset[str]]], bool, str | None]:
    conf, susp, imps, top_funcs, lines, phys_lns = [], [], [], [], text.splitlines(), _sc._phys_split(text)[0]
    n_lines, in_snapshot, (eff_idx, eff_bc) = len(lines), bool(set(Path(rel).parts[:-1]) & _SNAPSHOT_DIRS), ((_sc.line_index(text), {}) if len(lines) != len(phys_lns) else (None, None))
    _sp_pos = (lambda ln, col=0, *, ch=False: _sc.phys_pos_to_sp(text, ln, col, phys_lines=phys_lns, idx=eff_idx, bcache=eff_bc, is_char_col=ch)) if eff_idx is not None else (lambda ln, col=0, *, ch=False: ln)
    if not is_test:
        if n_lines > max_lines: conf.append(_f("FILE-OVER-MAX-LINES", rel, 1, f"{n_lines} lines exceeds hard ceiling {max_lines}"))
        elif n_lines > soft_lines: susp.append(_f("FILE-BLOAT-HOTSPOT", rel, 1, f"{n_lines} lines exceeds recommended {soft_lines}-line target"))
    try: tree = ast.parse(raw_bytes if raw_bytes else text, filename=rel)
    except SyntaxError as exc:
        conf.append(_f("PYTHON-SYNTAX-ERROR", rel, _sp_pos(int(exc.lineno or 1), max(0, int(exc.offset or 1) - 1), ch=True), f"SyntaxError: {_sc.scrub_secrets(str(exc.msg))[0]}"))
        return conf, susp, imps, top_funcs, False, None
    except (RecursionError, ValueError, MemoryError, UnicodeError, LookupError) as exc:
        return conf, susp, imps, top_funcs, False, f"{rel}: AST parse skipped ({type(exc).__name__})"
    mod_bm, mod_bf = set(), {"locals", "vars"}; _collect_bi(tree.body, mod_bm, mod_bf)
    for node in tree.body:
        if _isa(node, ast.Import): imps.extend(s for a in node.names if (s := a.name.split(".")[0]) in repo_stems and s != Path(rel).stem)
        elif _isa(node, ast.ImportFrom) and node.module and (s := node.module.split(".")[0]) in repo_stems and s != Path(rel).stem: imps.append(s)
        elif _isa(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not is_test and not in_snapshot and not node.name.startswith("_") and node.name not in _GENERIC_FN_NAMES and ((getattr(node, "end_lineno", node.lineno) or node.lineno) - node.lineno) >= 6: top_funcs.append((node.name, _sp_pos(node.lineno, node.col_offset), len(node.args.args) + len(node.args.kwonlyargs), _fn_structural_tokens(node)))
    for node in ast.walk(tree):
        if _isa(node, ast.ExceptHandler) and not is_test and _is_broad_exc(node.type) and len(node.body) == 1 and (_isa(node.body[0], ast.Pass) or (_isa(node.body[0], ast.Expr) and _isa(node.body[0].value, ast.Constant))): susp.append(_f("SWALLOWED-EXCEPT", rel, _sp_pos(node.lineno, node.col_offset), "Broad `except: pass` silently discards failures; narrow exception type or surface a warning"))
    fns = [n for n in ast.walk(tree) if _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    eff_sec = _sc.secret_lines_in_text(text, is_test=False) if sec_lines is None else sec_lines
    ln_idx, sec_sorted = (eff_idx or _sc.line_index(text), sorted(eff_sec)) if eff_sec else (eff_idx, None)
    if not is_test:
        for fn in fns:
            sub_scopes: list[ast.AST] = []; snodes = list(_walk_scope(fn, sub_scopes))
            fn_bm, fn_bf = set(mod_bm), set(mod_bf); _collect_bi(snodes, fn_bm, fn_bf)
            flag_defs, parse_calls, tr_c, tr_b, ctor_p, safe_st, grp_p, sub_p, child_p, parsed_p, dyn = [], [], set(), set(), set(), set(), {}, {}, {}, set(), False
            for n in snodes:
                if _isa(n, (ast.Assign, ast.AnnAssign)) and _isa(n.value, ast.Call) and len(raw_ts := (n.targets if _isa(n, ast.Assign) else [n.target])) == 1 and _isa(tgt := raw_ts[0], ast.Name):
                    fn_c, tn = n.value.func, tgt.id
                    if (_isa(fn_c, ast.Name) and fn_c.id == "ArgumentParser") or (_isa(fn_c, ast.Attribute) and fn_c.attr == "ArgumentParser"): ctor_p.add(tn); safe_st.add(id(tgt))
                    elif _isa(fn_c, ast.Attribute) and fn_c.attr in _GRP_METHODS and _isa(fn_c.value, ast.Name): grp_p[tn] = fn_c.value.id; tr_b.add(id(n.value)); safe_st.add(id(tgt))
                    elif _isa(fn_c, ast.Attribute) and fn_c.attr == "add_subparsers" and _isa(fn_c.value, ast.Name): sub_p[tn] = fn_c.value.id; tr_b.add(id(n.value)); safe_st.add(id(tgt))
                    elif _isa(fn_c, ast.Attribute) and fn_c.attr == "add_parser" and (par := fn_c.value.id if _isa(fn_c.value, ast.Name) else (fn_c.value.func.value.id if _isa(fn_c.value, ast.Call) and _isa(fn_c.value.func, ast.Attribute) and fn_c.value.func.attr == "add_subparsers" and _isa(fn_c.value.func.value, ast.Name) else None)):
                        child_p[tn] = sub_p.get(par, par); tr_b.add(id(n.value)); safe_st.add(id(tgt)); (tr_b.add(id(fn_c.value)) if _isa(fn_c.value, ast.Call) else None)
            def _groot_n(name: str) -> str:
                for _ in range(4): name = grp_p.get(name, name)
                return name
            _groot = lambda call: _groot_n(call.func.value.id) if (_isa(call.func, ast.Attribute) and _isa(call.func.value, ast.Name)) else None
            def _ancs(name: str) -> list[str]:
                out, cur = [name], name
                for _ in range(4):
                    if (nxt := child_p.get(cur)) and nxt not in out: out.append(nxt); cur = nxt
                    else: break
                return out
            parse_asgn: dict[int, tuple[str, str]] = {}
            for n in snodes:
                if _isa(n, ast.Call) and _isa(n.func, ast.Attribute) and n.func.attr in _PARSE_METHODS:
                    parse_calls.append(n)
                    if (po := _groot(n)) is None or len(n.args) >= 2 or any(_isa(a, ast.Starred) for a in n.args) or any(kw.arg in ("namespace", None) for kw in n.keywords): dyn = True
                    else: parsed_p.add(po)
                if _isa(n, (ast.Assign, ast.AnnAssign)) and _isa(n.value, ast.Call) and _isa(n.value.func, ast.Attribute) and n.value.func.attr in _PARSE_METHODS:
                    tr_c.add(id(n.value)); is_known, po_v, ts = n.value.func.attr in _KNOWN_METHODS, _groot(n.value), (n.targets if _isa(n, ast.Assign) else [n.target]); dyn = dyn or len(ts) > 1 or po_v is None
                    for t in ts:
                        if _isa(t, ast.Name): dyn = dyn or is_known; (parse_asgn.__setitem__(id(n), (t.id, po_v)) if po_v else None)
                        elif _isa(n, ast.Assign) and _isa(t, ast.Tuple) and t.elts and _isa(t.elts[0], ast.Name): dyn = dyn or (not is_known or len(t.elts) != 2 or not _isa(t.elts[1], ast.Name)); (parse_asgn.__setitem__(id(n), (t.elts[0].id, po_v)) if po_v else None)
                        else: dyn = True
                if _isa(n, ast.Call) and _isa(n.func, ast.Attribute) and n.func.attr == "add_argument":
                    if extracted := _extract_argparse_dest(n, text, eff_sec, ln_idx, sec_sorted): flag_defs.append((extracted[0], extracted[1], _sp_pos(n.lineno, n.col_offset), _groot(n)))
            if any(id(c) not in tr_c for c in parse_calls) or not (parse_asgn and flag_defs and parsed_p) or dyn: continue
            var_vid, cf_vid, parser_vids, attr_vids, all_av, safe_n, nv = {}, {}, defaultdict(set), defaultdict(set), set(), set(), 0
            def _scan_reads(nodes) -> None:
                nonlocal dyn
                for x in nodes:
                    if _isa(x, ast.Attribute) and _isa(x.value, ast.Name) and (vs := var_vid.get(x.value.id)):
                        if x.attr == "__dict__": dyn = True; return
                        safe_n.add(id(x.value)); (attr_vids[x.attr].update(vs) if _isa(x.ctx, ast.Load) else None)
                    elif _isa(x, ast.AugAssign) and _isa(x.target, ast.Attribute) and _isa(x.target.value, ast.Name) and (vs := var_vid.get(x.target.value.id)): attr_vids[x.target.attr].update(vs)
                if not dyn and any(_isa(x, ast.Name) and x.id in var_vid and _isa(x.ctx, ast.Load) and id(x) not in safe_n for x in nodes): dyn = True
            for st in fn.body:
                if dyn: break
                if (pa := parse_asgn.get(id(st))) is not None:
                    _scan_reads([st.value, *_walk_scope(st.value)]); (_scan_reads([st.annotation, *_walk_scope(st.annotation)]) if _isa(st, ast.AnnAssign) else None)
                    vn, po_v = pa; nv += 1; [var_vid.pop(nm, None) for t in (st.targets if _isa(st, ast.Assign) else [st.target]) for nm in _tgt_names(t) if nm != vn]; var_vid[vn] = {nv}; parser_vids[po_v].add(nv); all_av.add(vn)
                elif _isa(st, (ast.Assign, ast.AnnAssign)) and _isa(st.value, ast.Name) and (vs := var_vid.get(st.value.id)) and (ts := st.targets if _isa(st, ast.Assign) else [st.target]) and all(_isa(t, ast.Name) for t in ts):
                    (_scan_reads([st.annotation, *_walk_scope(st.annotation)]) if _isa(st, ast.AnnAssign) else None); safe_n.add(id(st.value)); [var_vid.__setitem__(t.id, set(vs)) or all_av.add(t.id) for t in ts]
                elif _isa(st, (ast.Assign, ast.AnnAssign, ast.Delete)):
                    if getattr(st, "value", None) is not None: _scan_reads([st.value, *_walk_scope(st.value)])
                    if _isa(st, ast.AnnAssign): _scan_reads([st.annotation, *_walk_scope(st.annotation)])
                    for t in (st.targets if not _isa(st, ast.AnnAssign) else [st.target]):
                        if not _isa(t, ast.Name): _scan_reads([t, *_walk_scope(t)])
                        [var_vid.pop(nm, None) for nm in _tgt_names(t)]
                elif _isa(st, _COMPOUND_ST):
                    cnodes = [st, *_walk_scope(st)]
                    for x in cnodes:
                        if (pa := parse_asgn.get(id(x))) is not None:
                            vn, po_v = pa
                            if vn not in cf_vid: nv += 1; cf_vid[vn] = nv
                            cv = cf_vid[vn]; parser_vids[po_v].add(cv); var_vid[vn] = var_vid.get(vn, set()) | {cv}; all_av.add(vn)
                    for _ in range(2):
                        for x in cnodes:
                            if _isa(x, (ast.Assign, ast.AnnAssign)) and _isa(x.value, ast.Name) and (vs := var_vid.get(x.value.id)) and (ts := x.targets if _isa(x, ast.Assign) else [x.target]) and all(_isa(t, ast.Name) for t in ts):
                                safe_n.add(id(x.value))
                                for t in ts:
                                    u = var_vid.get(t.id, set()) | vs
                                    if len(u) > 4: dyn = True
                                    else: var_vid[t.id] = u; all_av.add(t.id)
                    _scan_reads(cnodes)
                elif not _isa(st, _SCOPES): _scan_reads([st, *_walk_scope(st)])
            gl_nl, (free_sub, dyn_sub) = {nm for n in snodes if _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}, _nested_free(sub_scopes, fn_bm, fn_bf)
            if dyn or dyn_sub or (all_av & (gl_nl | free_sub)) or any(_is_dyn_loc(n, fn_bm, fn_bf) for n in snodes): continue
            child_p = {k: sub_p.get(v, v) for k, v in child_p.items()}; all_p = parsed_p | set(child_p) | set(child_p.values()) | set(sub_p.values()) | {po for *_, po in flag_defs if po}
            owner, local_p = {**{p: p for p in all_p}, **{g: _groot_n(g) for g in grp_p}, **{s: _groot_n(par) for s, par in sub_p.items()}}, (ctor_p | set(grp_p) | set(sub_p) | set(child_p))
            safe_c = tr_c | tr_b | {id(n.value) for n in snodes if _isa(n, ast.Expr) and _isa(n.value, ast.Call)}
            p_call_ids = {id(n.func.value) for n in snodes if _isa(n, ast.Call) and id(n) in safe_c and _isa(n.func, ast.Attribute) and _isa(n.func.value, ast.Name) and (vn := n.func.value.id) in owner and ((vn in all_p) or (vn in sub_p and n.func.attr == "add_parser") or (vn in grp_p and (n.func.attr == "add_argument" or n.func.attr in _GRP_METHODS)))}
            dirty_p = {n.id for n in snodes if _isa(n, ast.Name) and _isa(n.ctx, ast.Store) and id(n) not in safe_st} | _fn_param_names(fn.args) | gl_nl | free_sub | {nm for n in snodes if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)} | {(a.asname or a.name.split(".")[0]) for n in snodes if _isa(n, (ast.Import, ast.ImportFrom)) for a in n.names if a.name != "*"} | {n.name for n in sub_scopes if _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
            escaped_p = {owner[n.id] for n in snodes if _isa(n, ast.Name) and n.id in owner and _isa(n.ctx, ast.Load) and id(n) not in p_call_ids} | {owner[k] for k in owner if k not in local_p or k in dirty_p}
            disp_fn = _disp_id(fn.name)
            _p_used = lambda a, d: (lambda pv, av: bool(pv and av and (any(v in av for v in pv) if len(pv) <= len(av) else any(v in pv for v in av))))(parser_vids.get(a), attr_vids.get(d))
            for dest, is_sec_d, ln, po in flag_defs:
                if po and (anc := _ancs(po)) and any(a in parsed_p for a in anc) and not any(a in escaped_p for a in anc) and not any(_p_used(a, dest) for a in anc): conf.append(_f("UNUSED-ARGPARSE-FLAG", rel, ln, f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else dest}` is parsed by argparse in `{disp_fn}()` but never read"))
    if any(h in rel.lower() for h in _PARITY_FILE_HINTS):
        for fn in fns:
            low_fn = fn.name.lower()
            if not any(k in low_fn for k in ("parity", "causal", "blind", "grad", "backward")): continue
            if "causal" in low_fn:
                src_seg = "".join(phys_lns[fn.lineno - 1 : getattr(fn, "end_lineno", fn.lineno)])
                if re.search(r"\.sum\(\)\s*(?:\.\s*backward\(|\n[\s\S]{0,120}\.backward\()", src_seg) and "randn" not in src_seg: susp.append(_f("CAUSAL-UNWEIGHTED-SUM", rel, _sp_pos(fn.lineno, fn.col_offset), f"`{_disp_id(fn.name)}()` uses unweighted `.sum()` before `.backward()`; signed leaks [a, -a] can cancel to 0"))
            if "parity" in low_fn:
                rg_c, has_and_rg, has_cmp_rg, po_st = {}, False, False, [(fn, False)]
                while po_st:
                    nd, seen = po_st.pop()
                    if not seen: po_st.append((nd, True)); po_st.extend((c, False) for c in ast.iter_child_nodes(nd)); continue
                    rg_c[id(nd)] = 1 if (_isa(nd, ast.Attribute) and nd.attr == "requires_grad") else sum(rg_c.get(id(c), 0) for c in ast.iter_child_nodes(nd))
                    if _isa(nd, ast.Compare) and any(_isa(o, (ast.Eq, ast.NotEq)) for o in nd.ops) and rg_c[id(nd)] > 0: has_cmp_rg = True
                    elif _isa(nd, ast.If) and _isa(nd.test, ast.BoolOp) and _isa(nd.test.op, ast.And) and sum(rg_c.get(id(v), 0) > 0 for v in nd.test.values) >= 2: has_and_rg = True
                if has_and_rg and not has_cmp_rg: susp.append(_f("PARITY-SILENT-DETACH-SKIP", rel, _sp_pos(fn.lineno, fn.col_offset), f"`{_disp_id(fn.name)}()` gates backward parity on `both requires_grad` without mismatch rejection; a detached candidate can silently pass"))
    return conf, susp, sorted(set(imps)), top_funcs, True, None
