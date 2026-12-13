"""Python AST static risk analyzer for whole-repo audit (stdlib only; companion to rds_repo_audit)."""
from __future__ import annotations
import ast, bisect, re, sys  # noqa: E401
from collections import defaultdict; from pathlib import Path; from typing import Any; sys.dont_write_bytecode = True  # noqa: E401, E702
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_scrub as _sc  # noqa: E402
_SNAPSHOT_DIRS, _PARITY_FILE_HINTS = frozenset({"experiments", "archive", "archives", "backup", "backups", "vendor", "third_party"}), ("guard", "parity", "causal", "eval", "verify", "check", "gate", "audit")
_LEGACY_HELP_RE = re.compile(r"\b(legacy|compat|compatibility|deprecated|no-?op|ignored|unused)\b", re.I)
_GENERIC_FN_NAMES = frozenset({"main", "run", "cli", "setup", "load", "save", "parse", "check", "status", "format", "render", "build", "init", "clean", "reset", "help", "version", "get", "set", "read", "write", "update", "delete", "list", "show", "export"})
_PARSE_METHODS, _KNOWN_METHODS, _GRP_METHODS = frozenset({"parse_args", "parse_known_args", "parse_intermixed_args", "parse_known_intermixed_args"}), frozenset({"parse_known_args", "parse_known_intermixed_args"}), frozenset({"add_argument_group", "add_mutually_exclusive_group"})
_COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, *_COMPS)
_BIND_N = (ast.ExceptHandler, getattr(ast, "MatchAs", ()), getattr(ast, "MatchStar", ()), getattr(ast, "MatchMapping", ()))
_COMPOUND_ST = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, getattr(ast, "TryStar", ()), ast.With, ast.AsyncWith, getattr(ast, "Match", ()))
_isa, _has_real_secret = isinstance, _sc.has_secret_raw
_f, _disp_id, _bind_nm, _fn_structural_tokens = (lambda cd, p, ln, msg: {"code": cd, "path": p, "line": ln, "message": msg}), (lambda s: "<REDACTED_SECRET>" if _has_real_secret(s, is_test=False) else s), (lambda n: getattr(n, "name", None) or getattr(n, "rest", None)), (lambda node: frozenset(f"{type(n).__name__}:{getattr(n, 'attr', '')}" for n in ast.walk(node)))
_is_broad_exc, _fn_param_names = (lambda e: e is None or (_isa(e, ast.Name) and e.id in ("Exception", "BaseException")) or (_isa(e, ast.Tuple) and any(_isa(x, ast.Name) and x.id in ("Exception", "BaseException") for x in e.elts))), (lambda a: {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)} | ({a.vararg.arg} if a.vararg else set()) | ({a.kwarg.arg} if a.kwarg else set()))
def _walk_scope(root: ast.AST, nested: list[ast.AST] | None = None):
    stk = list(reversed(list(ast.iter_child_nodes(root))))
    while stk:
        if _isa(nd := stk.pop(), _SCOPES): (nested.append(nd) if nested is not None else None); continue
        yield nd; stk.extend(reversed(list(ast.iter_child_nodes(nd))))
def _tgt_names(t: ast.AST) -> set[str]:
    out, st = set(), [t]
    while st: (out.add(x.id) if _isa(x := st.pop(), ast.Name) else (st.extend(x.elts if not _isa(x, ast.Starred) else (x.value,)) if _isa(x, (ast.Tuple, ast.List, ast.Starred)) else None))
    return out
_bi_in, _bi_add, _bi_del = (lambda nm, s: (nm in s[1]) or (nm in s[0] and nm not in s[2])), (lambda nm, s, ev: (s[1].add(nm), s[2].discard(nm), ev.add(nm))), (lambda nm, s: (s[1].discard(nm), s[2].add(nm)))
def _collect_bi(nodes, bm: tuple[set[str], set[str], set[str]], bf: tuple[set[str], set[str], set[str]], *, chk_dyn: bool = False) -> tuple[bool, set[str], set[str]]:
    hit, add_m, add_f = False, set(), set()
    for n in nodes:
        if chk_dyn and _is_dyn_loc(n, bm, bf): hit = True
        if _isa(n, ast.Import): [_bi_add(nm, bm, add_m) if a.name == "builtins" else (_bi_del(nm, bm), _bi_del(nm, bf)) for a in n.names for nm in (a.asname or a.name.split(".")[0],)]
        elif _isa(n, ast.ImportFrom): [(_bi_add(nm, bf, add_f) if (n.module == "builtins" and n.level == 0 and a.name in ("locals", "vars")) else (_bi_del(nm, bm), _bi_del(nm, bf))) for a in n.names if a.name != "*" for nm in (a.asname or a.name,)]
        elif _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): _bi_del(n.name, bm); _bi_del(n.name, bf)
        elif _isa(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
            ts, v = (n.targets if _isa(n, ast.Assign) else [n.target]), n.value
            is_f = (_isa(v, ast.Name) and _bi_in(v.id, bf)) or (_isa(v, ast.Attribute) and v.attr in ("locals", "vars") and _isa(v.value, ast.Name) and _bi_in(v.value.id, bm)); is_m = (not is_f) and _isa(v, ast.Name) and _bi_in(v.id, bm)
            [(_bi_add(t.id, bf, add_f) if is_f else (_bi_add(t.id, bm, add_m) if is_m else (_bi_del(t.id, bm), _bi_del(t.id, bf)))) if _isa(t, ast.Name) else [(_bi_del(nm, bm), _bi_del(nm, bf)) for nm in _tgt_names(t)] for t in ts]
    return (hit or (chk_dyn and bool(add_m or add_f) and any(_is_dyn_loc(n, (set(), add_m, set()), (set(), add_f, set())) for n in nodes))), add_m, add_f
_is_dyn_loc = lambda n, bm, bf: _isa(n, ast.Call) and not n.args and not n.keywords and ((_isa(n.func, ast.Name) and _bi_in(n.func.id, bf)) or (_isa(n.func, ast.Attribute) and n.func.attr in ("locals", "vars") and _isa(n.func.value, ast.Name) and _bi_in(n.func.value.id, bm)))
def _extract_argparse_dest(call: ast.Call, text: str = "", sec_lines: set[int] | None = None, ln_idx: tuple[list[int], list[int]] | None = None, sec_sorted: list[int] | None = None, pfx: str = "-") -> tuple[str, bool] | None:
    if any(kw.arg is None for kw in call.keywords) or any(not (_isa(a, ast.Constant) and _isa(a.value, str)) for a in call.args): return None
    kws = {kw.arg: kw.value for kw in call.keywords if kw.arg}; act, h_kw = kws.get("action"), kws.get("help")
    if (_isa(act, ast.Constant) and str(act.value) in ("help", "version")) or (_isa(h_kw, ast.Constant) and _isa(h_kw.value, str) and _LEGACY_HELP_RE.search(h_kw.value)): return None
    raw_opts, end_ln = [a.value for a in call.args if _isa(a, ast.Constant) and _isa(a.value, str)], (getattr(call, "end_lineno", None) or call.lineno)
    lo, hi = _sc.phys_to_sp_bounds(text, call.lineno, end_ln, idx=ln_idx) if (sec_lines and text) else (call.lineno, end_ln)
    in_sec_ln = bool(sec_lines) and ((bisect.bisect_left(sec_sorted, lo) < bisect.bisect_right(sec_sorted, hi)) if sec_sorted is not None else any(lo <= ln <= hi for ln in sec_lines))
    if "dest" in kws: return ((dest := dk.value.strip()), (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*raw_opts, dest)))) if (_isa(dk := kws["dest"], ast.Constant) and _isa(dk.value, str) and dk.value.strip()) else None
    if not (opt_names := [o for o in raw_opts if o and o[0] in pfx]): return None
    dest = next((o for o in opt_names if len(o) > 1 and o[1] in pfx), opt_names[0]).lstrip(pfx).replace("-", "_")
    return dest, (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*opt_names, dest)))
def _nested_free(sub_scopes: list[ast.AST], bm: tuple[set[str], set[str], set[str]], bf: tuple[set[str], set[str], set[str]]) -> tuple[set[str], bool]:
    out, dyn_l = set(), False
    _in_b, _add_b = (lambda nm, bs: any(nm in s for s in bs)), (lambda bs, s: (*bs, s) if s else bs)
    def _scan_expr(expr: ast.AST, bound: tuple[Any, ...], *, lw: bool = False, in_outer: bool = False, ch_b: tuple[Any, ...] | None = None) -> None:
        nonlocal dyn_l; inner: list[ast.AST] = []; cb = bound if ch_b is None else ch_b
        for n in (inner.append(expr) or ()) if _isa(expr, _SCOPES) else [expr, *_walk_scope(expr, inner)]:
            if _isa(n, ast.Name) and _isa(n.ctx, ast.Load) and not _in_b(n.id, bound): out.add(n.id)
            elif lw and _isa(n, ast.NamedExpr) and _isa(n.target, ast.Name) and not _in_b(n.target.id, bound): out.add(n.target.id)
            if in_outer and _is_dyn_loc(n, bm, bf): dyn_l = True
        for ch in inner: _scan_sub(ch, cb, hdr_b=bound, in_outer=in_outer)
    def _scan_sub(sc: ast.AST, outer_b: tuple[Any, ...], *, hdr_b: tuple[Any, ...] | None = None, in_outer: bool = False) -> None:
        nonlocal dyn_l; hb = outer_b if hdr_b is None else hdr_b
        if _isa(sc, _COMPS):
            comp_b, cur_b = set(), (*outer_b,)
            for i, g in enumerate(sc.generators): _scan_expr(g.iter, hb if i == 0 else cur_b, lw=True, in_outer=in_outer, ch_b=(outer_b if i == 0 else None)); _scan_expr(g.target, cur_b, lw=True, in_outer=in_outer); comp_b.update(_tgt_names(g.target)); cur_b = (*outer_b, comp_b); [_scan_expr(ife, cur_b, lw=True, in_outer=in_outer) for ife in g.ifs]
            [_scan_expr(e, cur_b, lw=True, in_outer=in_outer) for e in ((sc.key, sc.value) if _isa(sc, ast.DictComp) else (sc.elt,))]
            return
        if _isa(sc, ast.ClassDef):
            tps = {tp.name for tp in getattr(sc, "type_params", ()) if _isa(getattr(tp, "name", None), str)}; hb_t, ob_t = _add_b(hb, tps), _add_b(outer_b, tps)
            [_scan_expr(e, hb, lw=in_outer, in_outer=in_outer, ch_b=outer_b) for e in sc.decorator_list]; [_scan_expr(e, hb_t, lw=in_outer, in_outer=in_outer, ch_b=ob_t) for e in (*sc.bases, *(kw.value for kw in sc.keywords), *getattr(sc, "type_params", ()))]
            cls_gn = {nm for n in _walk_scope(sc) if _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}; cls_b: set[str] = set(); cb_c = (*ob_t, cls_b); out.update(nm for nm in cls_gn if not _in_b(nm, ob_t))
            for st in sc.body:
                if _isa(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    if getattr(st, "value", None) is not None: _scan_expr(st.value, cb_c, ch_b=ob_t)
                    if _isa(st, ast.AnnAssign): _scan_expr(st.annotation, cb_c, ch_b=ob_t)
                    ts = st.targets if _isa(st, ast.Assign) else [st.target]; [_scan_expr(t, cb_c, ch_b=ob_t) for t in ts]; ([cls_b.update(_tgt_names(t) - cls_gn) for t in ts] if not _isa(st, ast.AugAssign) and getattr(st, "value", None) is not None else None)
                elif _isa(st, ast.Delete): [_scan_expr(t, cb_c, ch_b=ob_t) or cls_b.difference_update(_tgt_names(t)) for t in st.targets]
                elif _isa(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): _scan_sub(st, ob_t, hdr_b=cb_c); (cls_b.add(st.name) if st.name not in cls_gn else None)
                elif _isa(st, (ast.Import, ast.ImportFrom)): cls_b.update({(a.asname or a.name.split(".")[0]) for a in st.names if a.name != "*"} - cls_gn)
                elif not _isa(st, (ast.Global, ast.Nonlocal)): _scan_expr(st, cb_c, ch_b=ob_t); [cls_b.difference_update(_tgt_names(t)) for n in _walk_scope(st) if _isa(n, ast.Delete) for t in n.targets]
            return
        inner: list[ast.AST] = []; bnodes = list(_walk_scope(sc, inner))
        tps = {tp.name for tp in getattr(sc, "type_params", ()) if _isa(getattr(tp, "name", None), str)}
        ohdrs, thdrs = (*sc.args.defaults, *(x for x in sc.args.kw_defaults if x is not None), *getattr(sc, "decorator_list", ())), (*getattr(sc, "type_params", ()), *(a.annotation for a in (*sc.args.posonlyargs, *sc.args.args, *sc.args.kwonlyargs, sc.args.vararg, sc.args.kwarg) if a and a.annotation), *((sc.returns,) if getattr(sc, "returns", None) else ()))
        oids, tids = {id(n) for e in ohdrs for n in ast.walk(e)}, {id(n) for e in thdrs for n in ast.walk(e)}; hids = oids | tids
        gn = {nm for n in bnodes if id(n) not in hids and _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}
        locs = ({n.id for n in bnodes if id(n) not in hids and _isa(n, ast.Name) and _isa(n.ctx, ast.Store)} | _fn_param_names(sc.args) | {nm for n in bnodes if id(n) not in hids and _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)} | {(a.asname or a.name.split(".")[0]) for n in bnodes if id(n) not in hids and _isa(n, (ast.Import, ast.ImportFrom)) for a in n.names if a.name != "*"} | {ch.name for ch in inner if id(ch) not in hids and _isa(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))} | tps) - gn
        hb_t, ob_t, body_b = _add_b(hb, tps), _add_b(outer_b, tps), _add_b(outer_b, locs)
        out.update(nm for nm in gn if not _in_b(nm, outer_b)); out.update(n.target.id for n in bnodes if id(n) in hids and _isa(n, ast.NamedExpr) and _isa(n.target, ast.Name) and not _in_b(n.target.id, hb if id(n) in oids else hb_t))
        if in_outer and any(id(n) in hids and _is_dyn_loc(n, bm, bf) for n in bnodes): dyn_l = True
        out.update(n.id for n in bnodes if _isa(n, ast.Name) and _isa(n.ctx, ast.Load) and not _in_b(n.id, hb if id(n) in oids else (hb_t if id(n) in tids else body_b)))
        for ch in inner: _scan_sub(ch, outer_b if id(ch) in oids else (ob_t if id(ch) in tids else body_b), hdr_b=(hb if id(ch) in oids else (hb_t if id(ch) in tids else None)), in_outer=(in_outer and id(ch) in hids))
    for sc in sub_scopes: _scan_sub(sc, (), in_outer=True)
    return out, dyn_l
def _scan_python_ast(rel: str, text: str, *, raw_bytes: bytes | None = None, is_test: bool, soft_lines: int, max_lines: int, repo_stems: set[str], sec_lines: set[int] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[tuple[str, int, int, frozenset[str]]], bool, str | None]:
    conf, susp, imps, top_funcs, lines, phys_lns = [], [], [], [], text.splitlines(), _sc._phys_split(text)[0]
    n_lines, in_snapshot, (eff_idx, eff_bc) = len(lines), bool(set(Path(rel).parts[:-1]) & _SNAPSHOT_DIRS), ((_sc.line_index(text), {}) if len(lines) != len(phys_lns) else (None, None))
    _sp_pos = (lambda ln, col=0, *, ch=False: _sc.phys_pos_to_sp(text, ln, col, phys_lines=phys_lns, idx=eff_idx, bcache=eff_bc, is_char_col=ch)) if eff_idx is not None else (lambda ln, col=0, *, ch=False: ln)
    if not is_test and n_lines > max_lines: conf.append(_f("FILE-OVER-MAX-LINES", rel, 1, f"{n_lines} lines exceeds hard ceiling {max_lines}"))
    elif not is_test and n_lines > soft_lines: susp.append(_f("FILE-BLOAT-HOTSPOT", rel, 1, f"{n_lines} lines exceeds recommended {soft_lines}-line target"))
    try: tree = ast.parse(raw_bytes if raw_bytes else text, filename=rel)
    except SyntaxError as exc: conf.append(_f("PYTHON-SYNTAX-ERROR", rel, _sp_pos(int(exc.lineno or 1), max(0, int(exc.offset or 1) - 1), ch=True), f"SyntaxError: {_sc.scrub_secrets(str(exc.msg))[0]}")); return conf, susp, imps, top_funcs, False, None
    except (RecursionError, ValueError, MemoryError, UnicodeError, LookupError) as exc: return conf, susp, imps, top_funcs, False, f"{rel}: AST parse skipped ({type(exc).__name__})"
    mod_bm, mod_bf, md_m, md_f = set(), {"locals", "vars"}, set(), set(); _collect_bi(tree.body, (set(), mod_bm, md_m), (set(), mod_bf, md_f)); mod_bm -= md_m; mod_bf -= md_f
    top_funcs = [(nd.name, _sp_pos(nd.lineno, nd.col_offset), len(nd.args.args) + len(nd.args.kwonlyargs), _fn_structural_tokens(nd)) for nd in tree.body if _isa(nd, (ast.FunctionDef, ast.AsyncFunctionDef)) and not is_test and not in_snapshot and not nd.name.startswith("_") and nd.name not in _GENERIC_FN_NAMES and ((getattr(nd, "end_lineno", nd.lineno) or nd.lineno) - nd.lineno) >= 6]
    fns = []
    for node in ast.walk(tree):
        if _isa(node, (ast.FunctionDef, ast.AsyncFunctionDef)): fns.append(node)
        elif _isa(node, ast.Import): imps.extend(s for a in node.names if (s := a.name.split(".")[0]) in repo_stems and s != Path(rel).stem)
        elif _isa(node, ast.ImportFrom):
            if node.module and (s := node.module.split(".")[0]) in repo_stems and s != Path(rel).stem: imps.append(s)
            elif not node.module and node.level: imps.extend(s for a in node.names if a.name != "*" and (s := a.name.split(".")[0]) in repo_stems and s != Path(rel).stem)
        elif _isa(node, ast.ExceptHandler) and not is_test and _is_broad_exc(node.type) and len(node.body) == 1 and (_isa(node.body[0], ast.Pass) or (_isa(node.body[0], ast.Expr) and _isa(node.body[0].value, ast.Constant))): susp.append(_f("SWALLOWED-EXCEPT", rel, _sp_pos(node.lineno, node.col_offset), "Broad `except: pass` silently discards failures; narrow exception type or surface a warning"))
    eff_sec = _sc.secret_lines_in_text(text, is_test=False) if sec_lines is None else sec_lines
    ln_idx, sec_sorted = (eff_idx or _sc.line_index(text), sorted(eff_sec)) if eff_sec else (eff_idx, None)
    if not is_test:
        for fn in fns:
            sub_scopes: list[ast.AST] = []; snodes = list(_walk_scope(fn, sub_scopes))
            fn_sh = _fn_param_names(fn.args) | {n.name for n in sub_scopes if _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))} | {nm for n in snodes if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)}
            fn_bm, fn_bf = (mod_bm, set(), set(fn_sh)), (mod_bf, set(), set(fn_sh)); dyn_bi, add_m, add_f = _collect_bi(snodes, fn_bm, fn_bf, chk_dyn=True)
            flag_defs, parse_calls, tr_c, tr_b, ctor_p, safe_st, grp_p, sub_p, child_p, parsed_p, pfx_m, dyn_p, dyn = [], [], set(), set(), set(), set(), {}, {}, {}, set(), {}, set(), dyn_bi
            def _reg_pfx(call: ast.Call, tn: str) -> None:
                if len(call.args) >= 7 or any(_isa(a, ast.Starred) for a in call.args) or any(kw.arg is None for kw in call.keywords): dyn_p.add(tn); return
                [(pfx_m.__setitem__(tn, kw.value.value) if (_isa(kw.value, ast.Constant) and _isa(kw.value.value, str) and kw.value.value) else dyn_p.add(tn)) for kw in call.keywords if kw.arg == "prefix_chars"]
            for n in snodes:
                if _isa(n, (ast.Assign, ast.AnnAssign)) and _isa(n.value, ast.Call) and len(raw_ts := (n.targets if _isa(n, ast.Assign) else [n.target])) == 1 and _isa(tgt := raw_ts[0], ast.Name):
                    fn_c, tn = n.value.func, tgt.id
                    if (_isa(fn_c, ast.Name) and fn_c.id == "ArgumentParser") or (_isa(fn_c, ast.Attribute) and fn_c.attr == "ArgumentParser"): ctor_p.add(tn); safe_st.add(id(tgt)); _reg_pfx(n.value, tn)
                    elif _isa(fn_c, ast.Attribute) and fn_c.attr in _GRP_METHODS and _isa(fn_c.value, ast.Name): grp_p[tn] = fn_c.value.id; tr_b.add(id(n.value)); safe_st.add(id(tgt)); _reg_pfx(n.value, tn)
                    elif _isa(fn_c, ast.Attribute) and fn_c.attr == "add_subparsers" and _isa(fn_c.value, ast.Name): sub_p[tn] = fn_c.value.id; tr_b.add(id(n.value)); safe_st.add(id(tgt))
                    elif _isa(fn_c, ast.Attribute) and fn_c.attr == "add_parser" and (par := fn_c.value.id if _isa(fn_c.value, ast.Name) else (fn_c.value.func.value.id if _isa(fn_c.value, ast.Call) and _isa(fn_c.value.func, ast.Attribute) and fn_c.value.func.attr == "add_subparsers" and _isa(fn_c.value.func.value, ast.Name) else None)): child_p[tn] = sub_p.get(par, par); tr_b.add(id(n.value)); safe_st.add(id(tgt)); _reg_pfx(n.value, tn); (tr_b.add(id(fn_c.value)) if _isa(fn_c.value, ast.Call) else None)
            def _groot_n(nm: str) -> str:
                for _ in range(4): nm = grp_p.get(nm, nm)
                return nm
            def _gpfx(nm: str) -> str:
                for _ in range(5):
                    if nm in pfx_m: return pfx_m[nm]
                    nm = grp_p.get(nm, nm)
                return "-"
            _groot, child_p = (lambda call: _groot_n(call.func.value.id) if (_isa(call.func, ast.Attribute) and _isa(call.func.value, ast.Name)) else None), {k: sub_p.get(v, v) for k, v in child_p.items()}
            _ancs = lambda nm: (lambda out, cur: ([out.append(cur := nxt) for _ in range(4) if (nxt := child_p.get(cur)) and nxt not in out], out)[1])([nm], nm)
            parse_asgn, arg_ids = {}, {}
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
                    po_a = _groot(n); pfx_a = _gpfx(n.func.value.id) if (_isa(n.func.value, ast.Name) and po_a) else "-"
                    if extracted := _extract_argparse_dest(n, text, eff_sec, ln_idx, sec_sorted, pfx=pfx_a): arg_ids[id(n)] = len(flag_defs); flag_defs.append((extracted[0], extracted[1], _sp_pos(n.lineno, n.col_offset), po_a))
            if any(id(c) not in tr_c for c in parse_calls) or not (parse_asgn and flag_defs and parsed_p) or dyn: continue
            var_vid, cf_vid, v_parsers, attr_vids, all_av, safe_n, nv, reg_fi, parsed_fi, unp_a, r_stk = {}, {}, defaultdict(set), defaultdict(set), set(), set(), 0, set(), set(), defaultdict(list), []
            def _reg_add(fi: int) -> None:
                if fi not in reg_fi: reg_fi.add(fi); (r_stk[-1].append(fi) if r_stk else None); ([unp_a[a].append(fi) for a in _ancs(flag_defs[fi][3])] if (fi not in parsed_fi and flag_defs[fi][3]) else None)
            def _scan_reads(nodes) -> None:
                nonlocal dyn
                for x in nodes:
                    if (fi := arg_ids.get(id(x))) is not None: _reg_add(fi)
                    if _isa(x, ast.Attribute) and _isa(x.value, ast.Name) and (vs := var_vid.get(x.value.id)):
                        if x.attr == "__dict__": dyn = True; return
                        safe_n.add(id(x.value)); (attr_vids[x.attr].update(vs) if _isa(x.ctx, ast.Load) else None)
                    elif _isa(x, ast.AugAssign) and _isa(x.target, ast.Attribute) and _isa(x.target.value, ast.Name) and (vs := var_vid.get(x.target.value.id)): attr_vids[x.target.attr].update(vs)
                if not dyn and any(_isa(x, ast.Name) and x.id in var_vid and _isa(x.ctx, ast.Load) and id(x) not in safe_n for x in nodes): dyn = True
            def _set_vv(k: str, val: set[int] | None, undo: list[tuple[str, set[int] | None]] | None, may_u: dict[str, set[int]] | None = None) -> None:
                if val is not None and may_u is not None: may_u[k].update(val)
                if val is None and k not in var_vid: return
                (undo.append((k, var_vid.get(k))) if undo is not None else None); (var_vid.pop(k, None) if val is None else var_vid.__setitem__(k, val))
            def _walk_stmts(stmts, undo: list[tuple[str, set[int] | None]] | None = None, may_u: dict[str, set[int]] | None = None) -> int:
                nonlocal dyn, nv
                def _run_br(bs, mu: dict[str, set[int]] | None = None):
                    bu: list[tuple[str, set[int] | None]] = []; ex = _walk_stmts(bs, bu, mu if mu is not None else may_u); df = {k: var_vid.get(k) for k, _ in bu}; [(var_vid.pop(k, None) if old is None else var_vid.__setitem__(k, old)) for k, old in reversed(bu)]; return df, ex
                def _join(dfs):
                    nonlocal dyn; n_d, u_m, c_m = len(dfs), defaultdict(set), defaultdict(int)
                    for d in dfs:
                        for k, v_ in d.items(): c_m[k] += 1; (u_m[k].update(v_) if v_ else None)
                    for k, c_ in c_m.items():
                        if len(u := u_m[k] | (var_vid[k] if c_ < n_d and k in var_vid else set())) > 4: dyn = True
                        else: _set_vv(k, u if u else None, undo, may_u)
                for st in stmts:
                    if dyn: break
                    if (pa := parse_asgn.get(id(st))) is not None: _scan_reads([st.value, *_walk_scope(st.value)]); (_scan_reads([st.annotation, *_walk_scope(st.annotation)]) if _isa(st, ast.AnnAssign) else None); vn, po_v = pa; [parsed_fi.add(fi) for fi in unp_a.pop(po_v, ()) if fi in reg_fi]; nv += 1; [_set_vv(nm, None, undo, may_u) for t in (st.targets if _isa(st, ast.Assign) else [st.target]) for nm in _tgt_names(t) if nm != vn]; _set_vv(vn, {nv}, undo, may_u); v_parsers[nv].add(po_v); all_av.add(vn)
                    elif _isa(st, (ast.Assign, ast.AnnAssign)) and _isa(st.value, ast.Name) and (vs := var_vid.get(st.value.id)) and (ts := st.targets if _isa(st, ast.Assign) else [st.target]) and all(_isa(t, ast.Name) for t in ts): (_scan_reads([st.annotation, *_walk_scope(st.annotation)]) if _isa(st, ast.AnnAssign) else None); safe_n.add(id(st.value)); [_set_vv(t.id, set(vs), undo, may_u) or all_av.add(t.id) for t in ts]
                    elif _isa(st, (ast.Assign, ast.AnnAssign, ast.Delete)):
                        (getattr(st, "value", None) is not None and _scan_reads([st.value, *_walk_scope(st.value)])); (_isa(st, ast.AnnAssign) and _scan_reads([st.annotation, *_walk_scope(st.annotation)]))
                        for t in (st.targets if not _isa(st, ast.AnnAssign) else [st.target]): (_scan_reads([t, *_walk_scope(t)]) if not _isa(t, ast.Name) else None); ([_set_vv(nm, None, undo, may_u) for nm in _tgt_names(t)] if not (_isa(st, ast.AnnAssign) and st.value is None) else None)
                    elif _isa(st, (ast.Return, ast.Raise)): _scan_reads([st, *_walk_scope(st)]); return 1 if _isa(st, ast.Return) else 2
                    elif _isa(st, ast.If):
                        brs, cur, br_adds, has_el, ex_k = [], st, [], False, 1
                        while True:
                            _scan_reads([cur.test, *_walk_scope(cur.test)]); bl: list[int] = []; r_stk.append(bl); df, ex = _run_br(cur.body); r_stk.pop(); [reg_fi.discard(fi) for fi in bl]; ((brs.append(df), br_adds.extend(bl), (ex_k := 0)) if not ex else (ex_k := max(ex_k, ex) if ex_k else 0))
                            if len(cur.orelse) == 1 and _isa(cur.orelse[0], ast.If): cur = cur.orelse[0]
                            else: has_el = bool(cur.orelse); bl2: list[int] = []; r_stk.append(bl2); df2, ex2 = _run_br(cur.orelse) if cur.orelse else ({}, 0); r_stk.pop(); [reg_fi.discard(fi) for fi in bl2]; ((brs.append(df2), br_adds.extend(bl2), (ex_k := 0)) if not ex2 else (ex_k := max(ex_k, ex2) if ex_k else 0)); break
                        if has_el and ex_k: return ex_k
                        [_reg_add(fi) for fi in br_adds]; (_join(brs) if brs else None)
                    elif _isa(st, (ast.With, ast.AsyncWith)):
                        w_mu: dict[str, set[int]] = defaultdict(set); bu_w: list[tuple[str, set[int] | None]] = []; [(_scan_reads([it_.context_expr, *_walk_scope(it_.context_expr)]), ((_scan_reads([it_.optional_vars, *_walk_scope(it_.optional_vars)]) if not _isa(it_.optional_vars, ast.Name) else None), [_set_vv(nm, None, bu_w, w_mu) for nm in _tgt_names(it_.optional_vars)]) if it_.optional_vars is not None else None) for it_ in st.items]; ex_w = _walk_stmts(st.body, bu_w, w_mu); df_w = {k: var_vid.get(k) for k, _ in bu_w}; [(var_vid.pop(k, None) if old is None else var_vid.__setitem__(k, old)) for k, old in reversed(bu_w)]; _join([df_w, {}, w_mu])
                        if ex_w == 1: return 1
                    elif _isa(st, (ast.Try, getattr(ast, "TryStar", ()))):
                        t_mu: dict[str, set[int]] = defaultdict(set); brs_t, adds_t, ex_k = [], [], 1; bl_b: list[int] = []; r_stk.append(bl_b); df_b, ex_b = _run_br([*st.body, *st.orelse], t_mu); r_stk.pop(); [reg_fi.discard(fi) for fi in bl_b]; ((brs_t.append(df_b), adds_t.extend(bl_b), (ex_k := 0)) if not ex_b else (ex_k := max(ex_k, ex_b) if ex_k else 0))
                        for h in st.handlers: (h.type is not None and _scan_reads([h.type, *_walk_scope(h.type)])); bl_h: list[int] = []; r_stk.append(bl_h); bu_h: list[tuple[str, set[int] | None]] = []; [(_set_vv(k, var_vid.get(k, set()) | v_, bu_h, t_mu) if len(var_vid.get(k, set()) | v_) <= 4 else (dyn := True)) for k, v_ in t_mu.items()]; (_set_vv(h.name, None, bu_h, t_mu) if h.name else None); ex_h = _walk_stmts(h.body, bu_h, t_mu); df_h = {k: var_vid.get(k) for k, _ in bu_h}; [(var_vid.pop(k, None) if old is None else var_vid.__setitem__(k, old)) for k, old in reversed(bu_h)]; r_stk.pop(); [reg_fi.discard(fi) for fi in bl_h]; ((brs_t.append(df_h), adds_t.extend(bl_h), (ex_k := 0)) if not ex_h else (ex_k := max(ex_k, ex_h) if ex_k else 0))
                        (may_u is not None and [may_u[k].update(v_) for k, v_ in t_mu.items()]); ((_join([*brs_t, t_mu] if (st.finalbody and t_mu) else brs_t)) if (brs_t or (st.finalbody and t_mu)) else None); [_reg_add(fi) for fi in adds_t]
                        if (ex_f := (_walk_stmts(st.finalbody, undo, may_u) if st.finalbody else 0)) or ex_k: return ex_f or ex_k
                    elif _isa(st, _COMPOUND_ST):
                        cnodes, adj = [st, *_walk_scope(st)], defaultdict(list)
                        for x in cnodes:
                            if (pa := parse_asgn.get(id(x))) is not None: vn, po_v = pa; [parsed_fi.add(fi) for fi in unp_a.pop(po_v, ()) if fi in reg_fi]; nv += (vn not in cf_vid); cv = cf_vid.setdefault(vn, nv); v_parsers[cv].add(po_v); _set_vv(vn, var_vid.get(vn, set()) | {cv}, undo, may_u); all_av.add(vn); (dyn := True) if len(v_parsers[cv]) > 4 else None
                            elif _isa(x, (ast.Assign, ast.AnnAssign)) and _isa(x.value, ast.Name) and (ts := x.targets if _isa(x, ast.Assign) else [x.target]) and all(_isa(t, ast.Name) for t in ts): [adj[x.value.id].append((t.id, id(x.value))) for t in ts]
                        wl = [k for k in adj if k in var_vid]
                        while wl and not dyn:
                            if not (sv := var_vid.get(src := wl.pop())): continue
                            for dst, vn_i in adj.get(src, ()):
                                safe_n.add(vn_i); old = var_vid.get(dst, set()); u = old | sv
                                if len(u) > 4: dyn = True; break
                                if len(u) > len(old): _set_vv(dst, u, undo, may_u); all_av.add(dst); (wl.append(dst) if dst in adj else None)
                        _scan_reads(cnodes)
                    elif not _isa(st, _SCOPES): _scan_reads([st, *_walk_scope(st)])
                return 0
            _walk_stmts(fn.body)
            gl_nl, (free_sub, dyn_sub) = {nm for n in snodes if _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}, _nested_free(sub_scopes, (mod_bm, fn_bm[1] | add_m, fn_bm[2] - add_m), (mod_bf, fn_bf[1] | add_f, fn_bf[2] - add_f))
            if dyn or dyn_sub or (all_av & (gl_nl | free_sub)): continue
            all_p = parsed_p | set(child_p) | set(child_p.values()) | set(sub_p.values()) | {po for *_, po in flag_defs if po}
            owner, local_p = {**{p: p for p in all_p}, **{g: _groot_n(g) for g in grp_p}, **{s: _groot_n(par) for s, par in sub_p.items()}}, (ctor_p | set(grp_p) | set(sub_p) | set(child_p))
            safe_c = tr_c | tr_b | {id(n.value) for n in snodes if _isa(n, ast.Expr) and _isa(n.value, ast.Call)}
            p_call_ids = {id(n.func.value) for n in snodes if _isa(n, ast.Call) and id(n) in safe_c and _isa(n.func, ast.Attribute) and _isa(n.func.value, ast.Name) and (vn := n.func.value.id) in owner and ((vn in all_p) or (vn in sub_p and n.func.attr == "add_parser") or (vn in grp_p and (n.func.attr == "add_argument" or n.func.attr in _GRP_METHODS)))}
            dirty_p = dyn_p | {n.id for n in snodes if _isa(n, ast.Name) and _isa(n.ctx, ast.Store) and id(n) not in safe_st} | _fn_param_names(fn.args) | gl_nl | free_sub | {nm for n in snodes if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)} | {(a.asname or a.name.split(".")[0]) for n in snodes if _isa(n, (ast.Import, ast.ImportFrom)) for a in n.names if a.name != "*"} | {n.name for n in sub_scopes if _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
            escaped_p, disp_fn, used_pa = {owner[n.id] for n in snodes if _isa(n, ast.Name) and n.id in owner and _isa(n.ctx, ast.Load) and id(n) not in p_call_ids} | {owner[k] for k in owner if k not in local_p or k in dirty_p}, _disp_id(fn.name), {(p, d) for d, vs in attr_vids.items() for v in vs for p in v_parsers[v]}
            for fi, (dest, is_sec_d, ln, po) in enumerate(flag_defs):
                if fi in parsed_fi and po and (anc := _ancs(po)) and any(a in parsed_p for a in anc) and not any(a in escaped_p for a in anc) and not any((a, dest) in used_pa for a in anc): conf.append(_f("UNUSED-ARGPARSE-FLAG", rel, ln, f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else dest}` is parsed by argparse in `{disp_fn}()` but never read"))
    if any(h in rel.lower() for h in _PARITY_FILE_HINTS):
        for fn in fns:
            if not any(k in (low_fn := fn.name.lower()) for k in ("parity", "causal", "blind", "grad", "backward")): continue
            if "causal" in low_fn and re.search(r"\.sum\(\)\s*(?:\.\s*backward\(|\n[\s\S]{0,120}\.backward\()", seg := "".join(phys_lns[fn.lineno - 1 : getattr(fn, "end_lineno", fn.lineno)])) and "randn" not in seg: susp.append(_f("CAUSAL-UNWEIGHTED-SUM", rel, _sp_pos(fn.lineno, fn.col_offset), f"`{_disp_id(fn.name)}()` uses unweighted `.sum()` before `.backward()`; signed leaks [a, -a] can cancel to 0"))
            if "parity" in low_fn:
                rg_c, has_and_rg, has_cmp_rg, po_st = {}, False, False, [(fn, False)]
                while po_st:
                    nd, seen = po_st.pop()
                    if not seen: po_st.append((nd, True)); po_st.extend((c, False) for c in ast.iter_child_nodes(nd)); continue
                    rg_c[id(nd)] = 1 if (_isa(nd, ast.Attribute) and nd.attr == "requires_grad") else sum(rg_c.get(id(c), 0) for c in ast.iter_child_nodes(nd))
                    if _isa(nd, ast.Compare) and any(_isa(o, (ast.Eq, ast.NotEq)) for o in nd.ops) and sum(rg_c.get(id(p), 0) > 0 for p in (nd.left, *nd.comparators)) >= 2: has_cmp_rg = True
                    elif _isa(nd, ast.If) and _isa(nd.test, ast.BoolOp) and _isa(nd.test.op, ast.And) and sum(rg_c.get(id(v), 0) > 0 for v in nd.test.values) >= 2: has_and_rg = True
                if has_and_rg and not has_cmp_rg: susp.append(_f("PARITY-SILENT-DETACH-SKIP", rel, _sp_pos(fn.lineno, fn.col_offset), f"`{_disp_id(fn.name)}()` gates backward parity on `both requires_grad` without mismatch rejection; a detached candidate can silently pass"))
    return conf, susp, sorted(set(imps)), top_funcs, True, None
