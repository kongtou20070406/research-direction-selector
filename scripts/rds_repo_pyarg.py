"""Python AST argparse unused-flag control-flow analyzer (stdlib only; companion to rds_repo_pyast)."""
from __future__ import annotations
import ast, bisect, hashlib, re, sys  # noqa: E401
from collections import defaultdict as _dd; from pathlib import Path; sys.dont_write_bytecode = True  # noqa: E401, E702
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_scrub as _sc  # noqa: E402
_LEGACY_HELP_RE = re.compile(r"\b(legacy|compat|compatibility|deprecated|no-?op|ignored|unused)\b", re.I)
_PARSE_METHODS, _KNOWN_METHODS, _GRP_METHODS = frozenset({"parse_args", "parse_known_args", "parse_intermixed_args", "parse_known_intermixed_args"}), frozenset({"parse_known_args", "parse_known_intermixed_args"}), frozenset({"add_argument_group", "add_mutually_exclusive_group"})
_COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, *_COMPS)
_BIND_N = (ast.ExceptHandler, getattr(ast, "MatchAs", ()), getattr(ast, "MatchStar", ()), getattr(ast, "MatchMapping", ()))
_LOOP_ST, _TRY_ST, _MATCH_ST = (ast.For, ast.AsyncFor, ast.While), (ast.Try, getattr(ast, "TryStar", ())), getattr(ast, "Match", ())
_isa, _has_real_secret = isinstance, _sc.has_secret_raw
_cap_id = lambda s: s if len(s) <= 80 else f"{s[:48]}...#{hashlib.sha256(s.encode('utf-8', 'replace')).hexdigest()[:8]}"
_f, _disp_id, _bind_nm = (lambda cd, p, ln, msg: {"code": cd, "path": p, "line": ln, "message": msg}), (lambda s: "<REDACTED_SECRET>" if _has_real_secret(s, is_test=False) else _cap_id(s)), (lambda n: getattr(n, "name", None) or getattr(n, "rest", None))
_fn_param_names = lambda a: {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)} | ({a.vararg.arg} if a.vararg else set()) | ({a.kwarg.arg} if a.kwarg else set())
def _extract_argparse_dest(call, text="", sec_lines=None, ln_idx=None, sec_sorted=None, pfx=frozenset("-")):
    if any(kw.arg is None for kw in call.keywords) or any(not (_isa(a, ast.Constant) and _isa(a.value, str)) for a in call.args): return None
    kws = {kw.arg: kw.value for kw in call.keywords if kw.arg}; act, h_kw = kws.get("action"), kws.get("help")
    if (_isa(act, ast.Constant) and _isa(act.value, str) and act.value in ("help", "version")) or (_isa(h_kw, ast.Constant) and _isa(h_kw.value, str) and _LEGACY_HELP_RE.search(h_kw.value)): return None
    raw_opts, end_ln = [a.value for a in call.args if _isa(a, ast.Constant) and _isa(a.value, str)], (getattr(call, "end_lineno", None) or call.lineno)
    lo, hi = _sc.phys_to_sp_bounds(text, call.lineno, end_ln, idx=ln_idx) if (sec_lines and text) else (call.lineno, end_ln)
    in_sec_ln = bool(sec_lines) and ((bisect.bisect_left(sec_sorted, lo) < bisect.bisect_right(sec_sorted, hi)) if sec_sorted is not None else any(lo <= ln <= hi for ln in sec_lines))
    if "dest" in kws: return ((dest := dk.value.strip()), (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*raw_opts, dest)))) if (_isa(dk := kws["dest"], ast.Constant) and _isa(dk.value, str) and dk.value.strip()) else None
    if not (opt_names := [o for o in raw_opts if o and o[0] in pfx]): return None
    o0, k = next((o for o in opt_names if len(o) > 1 and o[1] in pfx), opt_names[0]), 0
    while k < len(o0) and o0[k] in pfx: k += 1
    return (dest := o0[k:].replace("-", "_")), (in_sec_ln or any(_has_real_secret(s, is_test=False) for s in (*opt_names, dest)))
def _const_bool(e):
    inv = False
    while _isa(e, ast.UnaryOp) and _isa(e.op, ast.Not): inv, e = not inv, e.operand
    return ((not bool(e.value)) if inv else bool(e.value)) if _isa(e, ast.Constant) else None
def scan_unused_argparse(rel, text, fns, mod_bm, mod_bf, eff_sec, ln_idx, sec_sorted, _sp_pos, helpers):
    _ws, _tgt_names, _collect_bi, _nested_free = helpers[:4]; fn_cls = helpers[4] if len(helpers) > 4 else {}; conf = []
    for fn in fns:
        cls_n = fn_cls.get(id(fn), ""); sub_scopes = []; snodes = list(_ws(fn, sub_scopes))
        fn_sh = _fn_param_names(fn.args) | {n.name for n in sub_scopes if _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))} | {nm for n in snodes if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)}
        fn_bm, fn_bf = (mod_bm, set(), set(fn_sh)), (mod_bf, set(), set(fn_sh)); dyn_bi, add_m, add_f = _collect_bi(snodes, fn_bm, fn_bf, chk_dyn=True)
        fd, parse_calls, tr_c, tr_b, ctor_p, safe_st, grp_p, sub_p, child_p, parsed_p, pfx_m, dyn_p, seen_p_def, dyn = [], [], set(), set(), set(), set(), {}, {}, {}, set(), {}, set(), set(), dyn_bi
        def _reg_pfx(call, tn):
            if len(call.args) >= 7 or any(_isa(a, ast.Starred) for a in call.args) or any(kw.arg is None for kw in call.keywords): dyn_p.add(tn); return
            [(pfx_m.__setitem__(tn, frozenset(kw.value.value)) if (_isa(kw.value, ast.Constant) and _isa(kw.value.value, str) and kw.value.value) else dyn_p.add(tn)) for kw in call.keywords if kw.arg == "prefix_chars"]
        _mark_p = lambda tn_: dyn_p.add(tn_) if tn_ in seen_p_def else seen_p_def.add(tn_)
        for n in snodes:
            if _isa(n, (ast.Assign, ast.AnnAssign)) and _isa(n.value, ast.Call) and len(raw_ts := (n.targets if _isa(n, ast.Assign) else [n.target])) == 1 and _isa(tgt := raw_ts[0], ast.Name):
                fn_c, tn = n.value.func, tgt.id
                if (_isa(fn_c, ast.Name) and fn_c.id == "ArgumentParser") or (_isa(fn_c, ast.Attribute) and fn_c.attr == "ArgumentParser"): _mark_p(tn); ctor_p.add(tn); safe_st.add(id(tgt)); _reg_pfx(n.value, tn)
                elif _isa(fn_c, ast.Attribute) and fn_c.attr in _GRP_METHODS and _isa(fn_c.value, ast.Name): _mark_p(tn); grp_p[tn] = fn_c.value.id; tr_b.add(id(n.value)); safe_st.add(id(tgt)); _reg_pfx(n.value, tn)
                elif _isa(fn_c, ast.Attribute) and fn_c.attr == "add_subparsers" and _isa(fn_c.value, ast.Name): _mark_p(tn); sub_p[tn] = fn_c.value.id; tr_b.add(id(n.value)); safe_st.add(id(tgt))
                elif _isa(fn_c, ast.Attribute) and fn_c.attr == "add_parser" and (par := fn_c.value.id if _isa(fn_c.value, ast.Name) else (fn_c.value.func.value.id if _isa(fn_c.value, ast.Call) and _isa(fn_c.value.func, ast.Attribute) and fn_c.value.func.attr == "add_subparsers" and _isa(fn_c.value.func.value, ast.Name) else None)): _mark_p(tn); child_p[tn] = sub_p.get(par, par); tr_b.add(id(n.value)); safe_st.add(id(tgt)); _reg_pfx(n.value, tn); (tr_b.add(id(fn_c.value)) if _isa(fn_c.value, ast.Call) else None)
        def _groot_n(nm):
            for _ in range(4): nm = grp_p.get(nm, nm)
            return nm
        def _gpfx(nm):
            for _ in range(5):
                if nm in pfx_m: return pfx_m[nm]
                nm = grp_p.get(nm, nm)
            return frozenset("-")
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
                po_a = _groot(n); pfx_a = _gpfx(n.func.value.id) if (_isa(n.func.value, ast.Name) and po_a) else frozenset("-")
                if extracted := _extract_argparse_dest(n, text, eff_sec, ln_idx, sec_sorted, pfx=pfx_a): arg_ids[id(n)] = len(fd); fd.append((extracted[0], extracted[1], _sp_pos(n.lineno, n.col_offset), po_a))
        if any(id(c) not in tr_c for c in parse_calls) or not (parse_asgn and fd and parsed_p) or dyn: continue
        vv, cf_vid, vp, av, all_av, sn, nv, rfi, pfi, unp_a, r_stk, brk_stk, rch_ids = {}, {}, _dd(set), _dd(set), set(), set(), 0, set(), set(), _dd(list), [], [], set()
        def _reg_add(fi):
            if fi not in rfi: rfi.add(fi); (r_stk[-1][0].append(fi) if r_stk else None); ([unp_a[a].append(fi) for a in _ancs(fd[fi][3])] if (fi not in pfi and fd[fi][3]) else None)
        _mg = lambda a: f"_{cls_n}{a}" if (cls_n and a.startswith("__") and not a.endswith("__")) else a
        def _sr(nodes, *, reg=True):
            nonlocal dyn
            for x in nodes:
                if reg and (fi := arg_ids.get(id(x))) is not None: _reg_add(fi)
                if _isa(x, ast.Attribute) and _isa(x.value, ast.Name) and (vs := vv.get(x.value.id)):
                    if x.attr == "__dict__": dyn = True; return
                    sn.add(id(x.value)); (av[_mg(x.attr)].update(vs) if _isa(x.ctx, ast.Load) else None)
                elif _isa(x, ast.AugAssign) and _isa(x.target, ast.Attribute) and _isa(x.target.value, ast.Name) and (vs := vv.get(x.target.value.id)): av[_mg(x.target.attr)].update(vs)
            if not dyn and any(_isa(x, ast.Name) and x.id in vv and _isa(x.ctx, ast.Load) and id(x) not in sn for x in nodes): dyn = True
        def _brk_chg(k, alive):
            if brk_stk: b = brk_stk[-1]; (b[3].discard(k), (b[5].add(k) if (b[4] is not None and k in b[4]) else None)) if alive else b[3].add(k)
        def _sv(k, val, undo, mu=None):
            if val is not None and mu is not None: mu[k].update(val)
            if val is None and k not in vv: return
            (undo.append((k, vv.get(k))) if undo is not None else None); (vv.pop(k, None) if val is None else vv.__setitem__(k, val)); _brk_chg(k, val is not None)
        def _walk_reach(roots):
            stk = list(reversed(roots))
            while stk:
                if _isa(nd := stk.pop(), _SCOPES) or (_isa(nd, ast.stmt) and id(nd) not in rch_ids): continue
                yield nd; stk.extend(reversed(list(ast.iter_child_nodes(nd))))
        def _wm(stmts, undo=None, mu=None):
            nonlocal dyn, nv
            _undo, _add_df = (lambda bu_: [((vv.pop(k, None) if old is None else vv.__setitem__(k, old)), _brk_chg(k, old is not None)) for k, old in reversed(bu_)]), (lambda df_, ac, au: [(ac.__setitem__(k, ac[k] + 1), (au[k].update(v_) if v_ else None)) for k, v_ in df_.items()])
            def _run_br(bs, m2=None): bu = []; ex = _wm(bs, bu, m2 if m2 is not None else mu); df = {k: vv.get(k) for k, _ in bu}; _undo(bu); return df, ex
            def _join_acc(acc_u, acc_c, n_live, extra_mu=None):
                nonlocal dyn
                for k in ((set(acc_c) | set(extra_mu)) if extra_mu else set(acc_c)):
                    if len(u := set(acc_u.get(k, ())) | (vv[k] if acc_c.get(k, 0) < n_live and k in vv else set()) | (extra_mu[k] if (extra_mu and k in extra_mu) else set())) > 4: dyn = True
                    else: _sv(k, u if u else None, undo, mu)
            for st in stmts:
                if dyn: break
                rch_ids.add(id(st))
                if (pa := parse_asgn.get(id(st))) is not None: _sr([st.value, *_ws(st.value)]); (_sr([st.annotation, *_ws(st.annotation)]) if _isa(st, ast.AnnAssign) else None); vn, po_v = pa; [pfi.add(fi) for fi in unp_a.pop(po_v, ()) if fi in rfi]; nv += 1; [_sv(nm, None, undo, mu) for t in (st.targets if _isa(st, ast.Assign) else [st.target]) for nm in _tgt_names(t) if nm != vn]; _sv(vn, {nv}, undo, mu); vp[nv].add(po_v); all_av.add(vn)
                elif _isa(st, (ast.Assign, ast.AnnAssign)) and _isa(st.value, ast.Name) and (vs := vv.get(st.value.id)) and (ts := st.targets if _isa(st, ast.Assign) else [st.target]) and all(_isa(t, ast.Name) for t in ts): (_sr([st.annotation, *_ws(st.annotation)]) if _isa(st, ast.AnnAssign) else None); sn.add(id(st.value)); [_sv(t.id, set(vs), undo, mu) or all_av.add(t.id) for t in ts]
                elif _isa(st, (ast.Assign, ast.AnnAssign, ast.Delete)):
                    (getattr(st, "value", None) is not None and _sr([st.value, *_ws(st.value)])); (_isa(st, ast.AnnAssign) and _sr([st.annotation, *_ws(st.annotation)]))
                    for t in (st.targets if not _isa(st, ast.AnnAssign) else [st.target]): (_sr([t, *_ws(t)]) if not _isa(t, ast.Name) else None); ([_sv(nm, None, undo, mu) for nm in _tgt_names(t)] if not (_isa(st, ast.AnnAssign) and st.value is None) else None)
                elif _isa(st, (ast.Return, ast.Raise)): _sr([st, *_ws(st)]); return 1 if _isa(st, ast.Return) else 2
                elif _isa(st, ast.Break):
                    if brk_stk:
                        b = brk_stk[-1]; b[2] = True; b[6] += 1; [((b[1].update(e[0][e[1] :]), e.__setitem__(1, len(e[0]))) if e[1] < len(e[0]) else None) for e in r_stk[b[0] :]]
                        if b[4] is None: b[4] = set(b[3])
                        else: [b[4].discard(k) for k in b[5] if k in vv]; b[5].clear()
                    return 3
                elif _isa(st, ast.Continue): return 4
                elif _isa(st, ast.If):
                    acc_u, acc_c, n_live, cur, br_adds, has_el, ex_k = _dd(set), _dd(int), 0, st, [], False, 1
                    while True:
                        rch_ids.add(id(cur)); _sr([cur.test, *_ws(cur.test)]); tv = _const_bool(cur.test)
                        if tv is not False:
                            bl = []; r_stk.append([bl, 0]); df, ex = _run_br(cur.body); r_stk.pop(); [rfi.discard(fi) for fi in bl]
                            if not ex: n_live += 1; br_adds.extend(bl); ex_k = 0; _add_df(df, acc_c, acc_u)
                            else: ex_k = max(ex_k, ex) if ex_k else 0
                            if tv is True: has_el = True; break
                        if len(cur.orelse) == 1 and _isa(cur.orelse[0], ast.If): cur = cur.orelse[0]
                        else:
                            has_el, bl2 = bool(cur.orelse), []; r_stk.append([bl2, 0]); df2, ex2 = _run_br(cur.orelse) if cur.orelse else ({}, 0); r_stk.pop(); [rfi.discard(fi) for fi in bl2]
                            if not ex2: n_live += 1; br_adds.extend(bl2); ex_k = 0; _add_df(df2, acc_c, acc_u)
                            else: ex_k = max(ex_k, ex2) if ex_k else 0
                            break
                    if has_el and ex_k: return ex_k
                    [_reg_add(fi) for fi in br_adds]; (_join_acc(acc_u, acc_c, n_live) if n_live else None)
                elif _isa(st, (ast.With, ast.AsyncWith)):
                    w_mu, bu_w, bl_w = _dd(set), [], []; r_stk.append([bl_w, 0])
                    [(_sr([it_.context_expr, *_ws(it_.context_expr)]), ((_sr([it_.optional_vars, *_ws(it_.optional_vars)]) if not _isa(it_.optional_vars, ast.Name) else None), [_sv(nm, None, bu_w, w_mu) for nm in _tgt_names(it_.optional_vars)]) if it_.optional_vars is not None else None) for it_ in st.items]
                    ex_w = _wm(st.body, bu_w, w_mu); r_stk.pop(); ([rfi.discard(fi) for fi in bl_w] if ex_w else (r_stk[-1][0].extend(bl_w) if r_stk else None)); df_w = {k: vv.get(k) for k, _ in bu_w}; _undo(bu_w)
                    if ex_w == 1 and len(st.items) == 1 and (st.items[0].optional_vars is None or _isa(st.items[0].optional_vars, ast.Name)) and next((_isa(s_, ast.Return) and (s_.value is None or _isa(s_.value, ast.Constant)) for s_ in st.body if not (_isa(s_, ast.Pass) or (_isa(s_, ast.Expr) and _isa(s_.value, ast.Constant)))), False): return 1
                    acc_w, cnt_w = _dd(set), _dd(int); _add_df(df_w, cnt_w, acc_w); _join_acc(acc_w, cnt_w, 2, w_mu)
                elif _isa(st, _TRY_ST):
                    pre_bc = brk_stk[-1][6] if (st.finalbody and brk_stk) else 0
                    t_mu, el_mu, acc_u, acc_c, n_live, adds_t, ex_k, bl_b, bu_b = _dd(set), _dd(set), _dd(set), _dd(int), 0, [], 1, [], []; r_stk.append([bl_b, 0]); ex_b = _wm(st.body, bu_b, t_mu)
                    if not ex_b and st.orelse: ex_b = _wm(st.orelse, bu_b, el_mu)
                    df_b = {k: vv.get(k) for k, _ in bu_b}; _undo(bu_b); r_stk.pop(); [rfi.discard(fi) for fi in bl_b]
                    if not ex_b: n_live += 1; adds_t.extend(bl_b); ex_k = 0; _add_df(df_b, acc_c, acc_u)
                    else: ex_k = max(ex_k, ex_b)
                    if st.handlers:
                        pre_s, h_u, h_c, n_hl, h_mu = {k: vv.get(k) for k in t_mu}, _dd(set), _dd(int), 0, _dd(set)
                        for k, v_ in t_mu.items():
                            if len(u_t := vv.get(k, set()) | v_) > 4: dyn = True
                            else: vv[k] = u_t
                        for h in st.handlers:
                            if dyn: break
                            if h.type is not None: _sr([h.type, *_ws(h.type)])
                            bl_h, bu_h = [], []; r_stk.append([bl_h, 0]); (_sv(h.name, None, bu_h, h_mu) if h.name else None); ex_h = _wm(h.body, bu_h, h_mu); df_h = {k: vv.get(k) for k, _ in bu_h}; _undo(bu_h); r_stk.pop(); [rfi.discard(fi) for fi in bl_h]
                            if not ex_h: n_hl += 1; adds_t.extend(bl_h); ex_k = 0; _add_df(df_h, h_c, h_u)
                            else: ex_k = max(ex_k, ex_h) if ex_k else 0
                        h_ent = {k: vv.get(k) for k in (set(t_mu) | set(h_c))}; _undo(list(pre_s.items()))
                        if n_hl: n_live += n_hl; [(acc_c.__setitem__(k, acc_c[k] + n_hl), (acc_u[k].update(h_u[k]) if k in h_u else None), (acc_u[k].update(h_ent[k]) if (h_c[k] < n_hl and h_ent[k]) else None)) for k in h_ent]
                        [t_mu[k].update(v_) for k, v_ in h_mu.items()]
                    [t_mu[k].update(v_) for k, v_ in el_mu.items()]; (mu is not None and [mu[k].update(v_) for k, v_ in t_mu.items()])
                    pre_f = {k: vv[k] for k in (set(acc_c) | set(t_mu)) if k in vv} if st.finalbody else {}
                    if n_live: _join_acc(acc_u, acc_c, n_live)
                    [_reg_add(fi) for fi in adds_t]; ex_f = 0
                    if st.finalbody:
                        f_sav, f_mu = [], _dd(set)
                        for k in (set(pre_f) | set(t_mu)):
                            if len(u_f := vv.get(k, set()) | pre_f.get(k, set()) | t_mu.get(k, set())) > 4: dyn = True
                            elif u_f != vv.get(k): _sv(k, u_f, f_sav)
                        bu_f = []; ex_f = _wm(st.finalbody, bu_f, f_mu); df_f = {k: vv.get(k) for k, _ in bu_f}; _undo(bu_f); _undo(f_sav); (mu is not None and [mu[k].update(v_) for k, v_ in f_mu.items()]); [_sv(k, v_, undo, mu) for k, v_ in df_f.items()]
                        if brk_stk and (b_f := brk_stk[-1])[6] > pre_bc:
                            if ex_f in (1, 2, 4) and pre_bc == 0: b_f[1].clear(); b_f[2] = False; b_f[4] = None; b_f[5].clear(); b_f[6] = 0
                            elif ex_f == 0 and b_f[4] is not None: [b_f[4].discard(k) for k in f_mu]
                    if ex_f or ex_k: return ex_f or ex_k
                elif _MATCH_ST and _isa(st, _MATCH_ST):
                    _sr([st.subject, *_ws(st.subject)]); acc_u, acc_c, n_live, adds_m, has_ir, ex_k = _dd(set), _dd(int), 0, [], False, 1
                    def _irref(p_):
                        q_ = [p_]
                        while q_:
                            if hasattr(ast, "MatchAs") and _isa(u_ := q_.pop(), ast.MatchAs):
                                if u_.pattern is None: return True
                                q_.append(u_.pattern)
                            elif hasattr(ast, "MatchOr") and _isa(u_, ast.MatchOr): q_.extend(u_.patterns)
                        return False
                    for cs in st.cases:
                        bl_c, bu_c = [], []; r_stk.append([bl_c, 0]); p_nds = [cs.pattern, *_ws(cs.pattern)]; _sr(p_nds, reg=False); [_sv(nm, None, bu_c, mu) for n_ in p_nds if _isa(n_, _BIND_N) and _isa((nm := _bind_nm(n_)), str)]; (cs.guard is not None and _sr([cs.guard, *_ws(cs.guard)]))
                        ex_c = _wm(cs.body, bu_c, mu); df_c = {k: vv.get(k) for k, _ in bu_c}; _undo(bu_c); r_stk.pop(); [rfi.discard(fi) for fi in bl_c]
                        if not ex_c: n_live += 1; adds_m.extend(bl_c); ex_k = 0; _add_df(df_c, acc_c, acc_u)
                        else: ex_k = max(ex_k, ex_c) if ex_k else 0
                        if cs.guard is None and _irref(cs.pattern): has_ir = True; break
                    if has_ir and ex_k: return ex_k
                    [_reg_add(fi) for fi in adds_m]; (_join_acc(acc_u, acc_c, n_live if has_ir else (n_live + 1)) if n_live else None)
                elif _isa(st, _LOOP_ST):
                    if (wtv := (_const_bool(st.test) if _isa(st, ast.While) else None)) is False:
                        _sr([st.test, *_ws(st.test)])
                        if st.orelse and (ex_o := _wm(st.orelse, undo, mu)): return ex_o
                        continue
                    pre_t = []
                    if _isa(st, ast.While): _sr([st.test, *_ws(st.test)])
                    else: _sr([st.iter, *_ws(st.iter)]); (_sr([st.target, *_ws(st.target)]) if not _isa(st.target, ast.Name) else None); pre_t = [(nm, vv.pop(nm)) for nm in dict.fromkeys(_tgt_names(st.target)) if nm in vv]
                    bl_lp, brk_l, lp_u = [], [len(r_stk), set(), False, {nm for nm, _ in pre_t}, None, set(), 0], []; r_stk.append([bl_lp, 0]); brk_stk.append(brk_l); _, ex_lp = _run_br(st.body); r_stk.pop(); brk_stk.pop(); [rfi.discard(fi) for fi in bl_lp]
                    cnodes, adj = list(_walk_reach([*st.body, *([st.test] if _isa(st, ast.While) else (() if _isa(st.target, ast.Name) else (st.target,)))])), _dd(list)
                    for x in cnodes:
                        if (pa := parse_asgn.get(id(x))) is not None: vn, po_v = pa; [pfi.add(fi) for fi in unp_a.pop(po_v, ()) if fi in rfi]; nv += (vn not in cf_vid); cv = cf_vid.setdefault(vn, nv); vp[cv].add(po_v); _sv(vn, vv.get(vn, set()) | {cv}, lp_u, mu); all_av.add(vn); (dyn := True) if len(vp[cv]) > 4 else None
                        elif _isa(x, (ast.Assign, ast.AnnAssign)) and _isa(x.value, ast.Name) and (ts := x.targets if _isa(x, ast.Assign) else [x.target]) and all(_isa(t, ast.Name) for t in ts): [adj[x.value.id].append((t.id, id(x.value))) for t in ts]
                    wl = [k for k in adj if k in vv]
                    while wl and not dyn:
                        if not (sv := vv.get(src := wl.pop())): continue
                        for dst, vn_i in adj.get(src, ()):
                            sn.add(vn_i); old = vv.get(dst, set())
                            if len(u := old | sv) > 4: dyn = True; break
                            if len(u) > len(old): _sv(dst, u, lp_u, mu); all_av.add(dst); (wl.append(dst) if dst in adj else None)
                    _sr(cnodes, reg=False); lp_df = {k: vv.get(k) for k, _ in lp_u}; _undo(lp_u); [vv.__setitem__(k, old) for k, old in pre_t]
                    for k, v_ in lp_df.items():
                        if v_:
                            if len(u := vv.get(k, set()) | v_) > 4: dyn = True
                            else: _sv(k, u, undo, mu)
                    if ex_lp in (0, 4): [_reg_add(fi) for fi in bl_lp]
                    if brk_l[1]: [_reg_add(fi) for fi in brk_l[1]]
                    if wtv is True and not brk_l[2] and ex_lp in (1, 2): return ex_lp
                    if st.orelse:
                        if brk_l[2]:
                            bl_o = []; r_stk.append([bl_o, 0]); df_o, ex_o = _run_br(st.orelse); r_stk.pop(); [rfi.discard(fi) for fi in bl_o]; mk_ = brk_l[4] or set()
                            if not ex_o: [_reg_add(fi) for fi in bl_o]; acc_o, cnt_o = _dd(set), _dd(int); _add_df(df_o, cnt_o, acc_o); [cnt_o.__setitem__(k, cnt_o[k] + 1) for k in mk_ if k in cnt_o and not lp_df.get(k)]; _join_acc(acc_o, cnt_o, 2)
                            else: [_sv(k, None, undo, mu) for k in mk_ if not lp_df.get(k)]
                        elif ex_o := _wm(st.orelse, undo, mu): return ex_o
                elif not _isa(st, _SCOPES): _sr([st, *_ws(st)])
            return 0
        _wm(fn.body)
        gl_nl, (free_sub, dyn_sub) = {nm for n in snodes if _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}, _nested_free(sub_scopes, (mod_bm, fn_bm[1] | add_m, fn_bm[2] - add_m), (mod_bf, fn_bf[1] | add_f, fn_bf[2] - add_f))
        if dyn or dyn_sub or (all_av & (gl_nl | free_sub)): continue
        all_p = parsed_p | set(child_p) | set(child_p.values()) | set(sub_p.values()) | {po for *_, po in fd if po}
        owner, local_p = {**{p: p for p in all_p}, **{g: _groot_n(g) for g in grp_p}, **{s: _groot_n(par) for s, par in sub_p.items()}}, (ctor_p | set(grp_p) | set(sub_p) | set(child_p))
        safe_c = tr_c | tr_b | {id(n.value) for n in snodes if _isa(n, ast.Expr) and _isa(n.value, ast.Call)}
        p_call_ids = {id(n.func.value) for n in snodes if _isa(n, ast.Call) and id(n) in safe_c and _isa(n.func, ast.Attribute) and _isa(n.func.value, ast.Name) and (vn := n.func.value.id) in owner and ((vn in all_p) or (vn in sub_p and n.func.attr == "add_parser") or (vn in grp_p and (n.func.attr == "add_argument" or n.func.attr in _GRP_METHODS)))}
        dirty_p = dyn_p | {n.id for n in snodes if _isa(n, ast.Name) and _isa(n.ctx, ast.Store) and id(n) not in safe_st} | _fn_param_names(fn.args) | gl_nl | free_sub | {nm for n in snodes if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)} | {(a.asname or a.name.split(".")[0]) for n in snodes if _isa(n, (ast.Import, ast.ImportFrom)) for a in n.names if a.name != "*"} | {n.name for n in sub_scopes if _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        escaped_p, disp_fn, used_pa = {owner[n.id] for n in snodes if _isa(n, ast.Name) and n.id in owner and _isa(n.ctx, ast.Load) and id(n) not in p_call_ids} | {owner[k] for k in owner if k not in local_p or k in dirty_p}, _disp_id(fn.name), {(p, d) for d, vs in av.items() for v in vs for p in vp[v]}
        for fi, (dest, is_sec_d, ln, po) in enumerate(fd):
            if fi in pfi and po and (anc := _ancs(po)) and any(a in parsed_p for a in anc) and not any(a in escaped_p for a in anc) and not any((a, dest) in used_pa for a in anc): conf.append(_f("UNUSED-ARGPARSE-FLAG", rel, ln, f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else _cap_id(dest)}` is parsed by argparse in `{disp_fn}()` but never read"))
    return conf
