"""Python AST static risk analyzer for whole-repo audit (stdlib only; companion to rds_repo_audit)."""
from __future__ import annotations
import ast, re, sys, warnings  # noqa: E401
from pathlib import Path; from typing import Any; sys.dont_write_bytecode = True  # noqa: E401, E702
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_pyarg as _parg, rds_repo_scrub as _sc  # noqa: E401, E402
_SNAPSHOT_DIRS, _PARITY_FILE_HINTS = frozenset({"experiments", "archive", "archives", "backup", "backups", "vendor", "third_party"}), ("guard", "parity", "causal", "eval", "verify", "check", "gate", "audit")
_GENERIC_FN_NAMES = frozenset({"main", "run", "cli", "setup", "load", "save", "parse", "check", "status", "format", "render", "build", "init", "clean", "reset", "help", "version", "get", "set", "read", "write", "update", "delete", "list", "show", "export"})
_COMPS, _SCOPES, _BIND_N = _parg._COMPS, _parg._SCOPES, _parg._BIND_N
_isa, _has_real_secret, _f, _disp_id, _bind_nm, _fn_param_names = isinstance, _sc.has_secret_raw, _parg._f, _parg._disp_id, _parg._bind_nm, _parg._fn_param_names
_fn_structural_tokens = lambda node: frozenset(f"{type(n).__name__}:{getattr(n, 'attr', '')}" for n in ast.walk(node))
_is_broad_exc = lambda e: e is None or (_isa(e, ast.Name) and e.id in ("Exception", "BaseException")) or (_isa(e, ast.Tuple) and any(_isa(x, ast.Name) and x.id in ("Exception", "BaseException") for x in e.elts))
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
    try:
        with warnings.catch_warnings(): warnings.simplefilter("ignore", SyntaxWarning); tree = ast.parse(raw_bytes if raw_bytes else text, filename=rel); compile(tree, rel, "exec")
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
    if not is_test: conf.extend(_parg.scan_unused_argparse(rel, text, fns, mod_bm, mod_bf, eff_sec, ln_idx, sec_sorted, _sp_pos, (_walk_scope, _tgt_names, _collect_bi, _nested_free)))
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
