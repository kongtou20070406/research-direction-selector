"""Python AST argparse unused-flag control-flow analyzer (stdlib only; companion to rds_repo_pyast)."""
from __future__ import annotations
import ast, bisect, hashlib, re, sys
from collections import defaultdict as _dd; from pathlib import Path; sys.dont_write_bytecode = True
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_scrub as _sc
_LEGACY_HELP_RE = re.compile(r"\b(legacy|compat|compatibility|deprecated|no-?op|ignored|unused)\b", re.I)
_PARSE_METHODS, _KNOWN_METHODS, _GRP_METHODS = frozenset({"parse_args", "parse_known_args", "parse_intermixed_args", "parse_known_intermixed_args"}), frozenset({"parse_known_args", "parse_known_intermixed_args"}), frozenset({"add_argument_group", "add_mutually_exclusive_group"})
_N, _At, _As, _AA, _Ca, _Co, _Ld, _St, _Fn, _AFn, _Cl, _Tu = ast.Name, ast.Attribute, ast.Assign, ast.AnnAssign, ast.Call, ast.Constant, ast.Load, ast.Store, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Tuple
_COMPS, _SCOPES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp), (_Fn, _AFn, _Cl, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_BIND_N = (ast.ExceptHandler, getattr(ast, "MatchAs", ()), getattr(ast, "MatchStar", ()), getattr(ast, "MatchMapping", ()))
_LOOP_ST, _TRY_ST, _MATCH_ST = (ast.For, ast.AsyncFor, ast.While), (ast.Try, getattr(ast, "TryStar", ())), getattr(ast, "Match", ())
_isa, _ga, _ic, _put, _Wh, _Sr, _Im, _IF, _has_real_secret = isinstance, getattr, ast.iter_child_nodes, (lambda d, k, v: d.__setitem__(k, v)), ast.While, ast.Starred, ast.Import, ast.ImportFrom, _sc.has_secret_raw
_cap_id = lambda s: s if len(s) <= 80 else f"{s[:48]}...#{hashlib.sha256(s.encode('utf-8', 'replace')).hexdigest()[:8]}"
_f, _disp_id, _bind_nm = (lambda cd, p, ln, msg: {"code": cd, "path": p, "line": ln, "message": msg}), (lambda s: "<REDACTED_SECRET>" if _has_real_secret(s, is_test=False) else _cap_id(s)), (lambda n: _ga(n, "name", None) or _ga(n, "rest", None))
_fn_param_names = lambda a: {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)} | ({a.vararg.arg} if a.vararg else set()) | ({a.kwarg.arg} if a.kwarg else set())
def _extract_argparse_dest(call, text="", slns=None, lidx=None, ssrt=None, pfx=frozenset("-")):
    if any(kw.arg is None for kw in call.keywords) or any(not (_isa(a, _Co) and _isa(a.value, str)) for a in call.args): return None
    kws = {kw.arg: kw.value for kw in call.keywords if kw.arg}; act, h_kw = kws.get("action"), kws.get("help")
    if (_isa(act, _Co) and _isa(act.value, str) and act.value in ("help", "version")) or (_isa(h_kw, _Co) and _isa(h_kw.value, str) and _LEGACY_HELP_RE.search(h_kw.value)): return None
    ropt, end_ln = [a.value for a in call.args if _isa(a, _Co) and _isa(a.value, str)], (_ga(call, "end_lineno", None) or call.lineno)
    lo, hi = _sc.phys_to_sp_bounds(text, call.lineno, end_ln, idx=lidx) if (slns and text) else (call.lineno, end_ln)
    isl = bool(slns) and ((bisect.bisect_left(ssrt, lo) < bisect.bisect_right(ssrt, hi)) if ssrt is not None else any(lo <= ln <= hi for ln in slns))
    if "dest" in kws: return ((dest := dk.value.strip()), (isl or any(_has_real_secret(s, is_test=False) for s in (*ropt, dest)))) if (_isa(dk := kws["dest"], _Co) and _isa(dk.value, str) and dk.value.strip()) else None
    if not (onm := [o for o in ropt if o and o[0] in pfx]): return None
    o0, k = next((o for o in onm if len(o) > 1 and o[1] in pfx), onm[0]), 0
    while k < len(o0) and o0[k] in pfx: k += 1
    return (dest := o0[k:].replace("-", "_")), (isl or any(_has_real_secret(s, is_test=False) for s in (*onm, dest)))
def _const_bool(e):
    inv = False
    while _isa(e, ast.UnaryOp) and _isa(e.op, ast.Not): inv, e = not inv, e.operand
    return ((not bool(e.value)) if inv else bool(e.value)) if _isa(e, _Co) else None
def scan_unused_argparse(rel, text, fns, mod_bm, mod_bf, esec, lidx, ssrt, _sp_pos, helpers):
    _ws, _tgt_names, _collect_bi, _nested_free = helpers[:4]; fn_cls = helpers[4] if len(helpers) > 4 else {}; conf = []
    for fn in fns:
        cls_n = fn_cls.get(id(fn), ""); pfx_c, lp_c = (f"_{cls_n}" if cls_n else ""), (len(cls_n) + 1 if cls_n else 0); _md = (lambda a: ("\x00" + a[lp_c:]) if (len(a) > lp_c + 2 and a.startswith(pfx_c) and a[lp_c : lp_c + 2] == "__" and not a.endswith("__")) else a) if cls_n else (lambda a: a); _mi = (lambda a: ("\x00" + a) if (a.startswith("__") and not a.endswith("__")) else _md(a)) if cls_n else (lambda a: a); _tn = lambda t: (_mi(nm) for nm in _tgt_names(t)); subs = []; snds = list(_ws(fn, subs))
        fsh = _fn_param_names(fn.args) | {n.name for n in subs if _isa(n, (_Fn, _AFn, _Cl))} | {nm for n in snds if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)}
        fbm, fbf = (mod_bm, set(), set(fsh)), (mod_bf, set(), set(fsh)); dbi, add_m, add_f = _collect_bi(snds, fbm, fbf, chk_dyn=True)
        fd, p_cs, tr_c, tr_b, ctp, sst, gp, sp, cp_, pp_, pm, dp, spd, dyn = [], [], set(), set(), set(), set(), {}, {}, {}, set(), {}, set(), set(), dbi
        def _reg_pfx(call, tn):
            if len(call.args) >= 7 or any(_isa(a, _Sr) for a in call.args) or any(kw.arg is None for kw in call.keywords): dp.add(tn); return
            [(_put(pm, tn, frozenset(kw.value.value)) if (_isa(kw.value, _Co) and _isa(kw.value.value, str) and kw.value.value) else dp.add(tn)) for kw in call.keywords if kw.arg == "prefix_chars"]
        _mark_p = lambda tn_: dp.add(tn_) if tn_ in spd else spd.add(tn_)
        for n in snds:
            if _isa(n, (_As, _AA)) and _isa(n.value, _Ca) and len(raw_ts := (n.targets if _isa(n, _As) else [n.target])) == 1 and _isa(tgt := raw_ts[0], _N):
                fn_c, tn = n.value.func, _mi(tgt.id)
                if (_isa(fn_c, _N) and fn_c.id == "ArgumentParser") or (_isa(fn_c, _At) and fn_c.attr == "ArgumentParser"): _mark_p(tn); ctp.add(tn); sst.add(id(tgt)); _reg_pfx(n.value, tn)
                elif _isa(fn_c, _At) and fn_c.attr in _GRP_METHODS and _isa(fn_c.value, _N): _mark_p(tn); gp[tn] = _mi(fn_c.value.id); tr_b.add(id(n.value)); sst.add(id(tgt)); _reg_pfx(n.value, tn)
                elif _isa(fn_c, _At) and fn_c.attr == "add_subparsers" and _isa(fn_c.value, _N): _mark_p(tn); sp[tn] = _mi(fn_c.value.id); tr_b.add(id(n.value)); sst.add(id(tgt))
                elif _isa(fn_c, _At) and fn_c.attr == "add_parser" and (par := _mi(fn_c.value.id) if _isa(fn_c.value, _N) else (_mi(fn_c.value.func.value.id) if _isa(fn_c.value, _Ca) and _isa(fn_c.value.func, _At) and fn_c.value.func.attr == "add_subparsers" and _isa(fn_c.value.func.value, _N) else None)): _mark_p(tn); cp_[tn] = sp.get(par, par); tr_b.add(id(n.value)); sst.add(id(tgt)); _reg_pfx(n.value, tn); (tr_b.add(id(fn_c.value)) if _isa(fn_c.value, _Ca) else None)
        def _groot_n(nm):
            for _ in range(4): nm = gp.get(nm, nm)
            return nm
        def _gpfx(nm):
            for _ in range(5):
                if nm in pm: return pm[nm]
                nm = gp.get(nm, nm)
            return frozenset("-")
        _groot, cp_ = (lambda call: _groot_n(_mi(call.func.value.id)) if (_isa(call.func, _At) and _isa(call.func.value, _N)) else None), {k: sp.get(v, v) for k, v in cp_.items()}
        _ancs = lambda nm: (lambda out, cur: ([out.append(cur := nxt) for _ in range(4) if (nxt := cp_.get(cur)) and nxt not in out], out)[1])([nm], nm)
        pa_m, arg_ids = {}, {}
        for n in snds:
            if _isa(n, _Ca) and _isa(n.func, _At) and n.func.attr in _PARSE_METHODS:
                p_cs.append(n)
                if (po := _groot(n)) is None or len(n.args) >= 2 or any(_isa(a, _Sr) for a in n.args) or any(kw.arg in ("namespace", None) for kw in n.keywords): dyn = True
                else: pp_.add(po)
            if _isa(n, (_As, _AA)) and _isa(n.value, _Ca) and _isa(n.value.func, _At) and n.value.func.attr in _PARSE_METHODS:
                tr_c.add(id(n.value)); ik, po_v, ts = n.value.func.attr in _KNOWN_METHODS, _groot(n.value), (n.targets if _isa(n, _As) else [n.target]); dyn = dyn or len(ts) > 1 or po_v is None
                for t in ts:
                    if _isa(t, _N): dyn = dyn or ik; (_put(pa_m, id(n), (_mi(t.id), po_v)) if po_v else None)
                    elif _isa(n, _As) and _isa(t, _Tu) and t.elts and _isa(t.elts[0], _N): dyn = dyn or (not ik or len(t.elts) != 2 or not _isa(t.elts[1], _N)); (_put(pa_m, id(n), (_mi(t.elts[0].id), po_v)) if po_v else None)
                    else: dyn = True
            if _isa(n, _Ca) and _isa(n.func, _At) and n.func.attr == "add_argument":
                po_a = _groot(n); pfx_a = _gpfx(_mi(n.func.value.id)) if (_isa(n.func.value, _N) and po_a) else frozenset("-")
                if extracted := _extract_argparse_dest(n, text, esec, lidx, ssrt, pfx=pfx_a): arg_ids[id(n)] = len(fd); fd.append((extracted[0], extracted[1], _sp_pos(n.lineno, n.col_offset), po_a))
        if any(id(c) not in tr_c for c in p_cs) or not (pa_m and fd and pp_) or dyn: continue
        vv, cvd, vp, av, aav, sn, nv, rf, pf, ua_, rs, bsk, rids = {}, {}, _dd(set), _dd(set), set(), set(), 0, set(), set(), _dd(list), [], [], set()
        def _reg_add(fi):
            if fi not in rf: rf.add(fi); (rs[-1][0].append(fi) if rs else None); ([ua_[a].append(fi) for a in _ancs(fd[fi][3])] if (fi not in pf and fd[fi][3]) else None)
        def _sr(nodes, *, reg=True):
            nonlocal dyn
            for x in nodes:
                if reg and (fi := arg_ids.get(id(x))) is not None: _reg_add(fi)
                if _isa(x, _At) and _isa(x.value, _N) and (vs := vv.get(_mi(x.value.id))):
                    if x.attr == "__dict__": dyn = True; return
                    sn.add(id(x.value)); (av[_mi(x.attr)].update(vs) if _isa(x.ctx, _Ld) else None)
                elif _isa(x, ast.AugAssign) and _isa(x.target, _At) and _isa(x.target.value, _N) and (vs := vv.get(_mi(x.target.value.id))): av[_mi(x.target.attr)].update(vs)
            if not dyn and any(_isa(x, _N) and _mi(x.id) in vv and _isa(x.ctx, _Ld) and id(x) not in sn for x in nodes): dyn = True
        def _brk_chg(k, alive):
            if bsk: b = bsk[-1]; (b[3].discard(k), (b[5].add(k) if (b[4] is not None and k in b[4]) else None)) if alive else b[3].add(k)
        def _sv(k, val, undo, mu=None):
            if val is not None and mu is not None: mu[k].update(val)
            if val is None and k not in vv: return
            (undo.append((k, vv.get(k))) if undo is not None else None); (vv.pop(k, None) if val is None else _put(vv, k, val)); _brk_chg(k, val is not None)
        def _walk_reach(roots):
            stk = list(reversed(roots))
            while stk:
                if _isa(nd := stk.pop(), _SCOPES) or (_isa(nd, ast.stmt) and id(nd) not in rids): continue
                yield nd; stk.extend(reversed(list(_ic(nd))))
        def _wm(stmts, undo=None, mu=None):
            nonlocal dyn, nv
            _undo, _add_df = (lambda bu_: [((vv.pop(k, None) if old is None else _put(vv, k, old)), _brk_chg(k, old is not None)) for k, old in reversed(bu_)]), (lambda df_, ac, au: [(_put(ac, k, ac[k] + 1), (au[k].update(v_) if v_ else None)) for k, v_ in df_.items()])
            def _run_br(bs, m2=None): bu = []; ex = _wm(bs, bu, m2 if m2 is not None else mu); df = {k: vv.get(k) for k, _ in bu}; _undo(bu); return df, ex
            def _join_acc(au, ac, nl, emu=None):
                nonlocal dyn
                for k in ((set(ac) | set(emu)) if emu else set(ac)):
                    if len(u := set(au.get(k, ())) | (vv[k] if ac.get(k, 0) < nl and k in vv else set()) | (emu[k] if (emu and k in emu) else set())) > 4: dyn = True
                    else: _sv(k, u if u else None, undo, mu)
            for st in stmts:
                if dyn: break
                rids.add(id(st))
                if (pa := pa_m.get(id(st))) is not None: _sr([st.value, *_ws(st.value)]); (_sr([st.annotation, *_ws(st.annotation)]) if _isa(st, _AA) else None); vn, po_v = pa; [pf.add(fi) for fi in ua_.pop(po_v, ()) if fi in rf]; nv += 1; [_sv(nm, None, undo, mu) for t in (st.targets if _isa(st, _As) else [st.target]) for nm in _tn(t) if nm != vn]; _sv(vn, {nv}, undo, mu); vp[nv].add(po_v); aav.add(vn)
                elif _isa(st, (_As, _AA)) and _isa(st.value, _N) and (vs := vv.get(_mi(st.value.id))) and (ts := st.targets if _isa(st, _As) else [st.target]) and all(_isa(t, _N) for t in ts): (_sr([st.annotation, *_ws(st.annotation)]) if _isa(st, _AA) else None); sn.add(id(st.value)); [_sv(nt_, set(vs), undo, mu) or aav.add(nt_) for t in ts for nt_ in (_mi(t.id),)]
                elif _isa(st, (_As, _AA, ast.Delete)):
                    (_ga(st, "value", None) is not None and _sr([st.value, *_ws(st.value)])); (_isa(st, _AA) and _sr([st.annotation, *_ws(st.annotation)]))
                    for t in (st.targets if not _isa(st, _AA) else [st.target]): (_sr([t, *_ws(t)]) if not _isa(t, _N) else None); ([_sv(nm, None, undo, mu) for nm in _tn(t)] if not (_isa(st, _AA) and st.value is None) else None)
                elif _isa(st, (ast.Return, ast.Raise)): _sr([st, *_ws(st)]); return 1 if _isa(st, ast.Return) else 2
                elif _isa(st, ast.Break):
                    if bsk:
                        b = bsk[-1]; b[2] = True; b[6] += 1; [((b[1].update(e[0][e[1] :]), _put(e, 1, len(e[0]))) if e[1] < len(e[0]) else None) for e in rs[b[0] :]]
                        if b[4] is None: b[4] = set(b[3])
                        else: [b[4].discard(k) for k in b[5] if k in vv]; b[5].clear()
                    return 3
                elif _isa(st, ast.Continue): return 4
                elif _isa(st, ast.If):
                    au, ac, nl, cur, badd, hel, ek = _dd(set), _dd(int), 0, st, [], False, 1
                    while True:
                        rids.add(id(cur)); _sr([cur.test, *_ws(cur.test)]); tv = _const_bool(cur.test)
                        if tv is not False:
                            bl = []; rs.append([bl, 0]); df, ex = _run_br(cur.body); rs.pop(); [rf.discard(fi) for fi in bl]
                            if not ex: nl += 1; badd.extend(bl); ek = 0; _add_df(df, ac, au)
                            else: ek = max(ek, ex) if ek else 0
                            if tv is True: hel = True; break
                        if len(cur.orelse) == 1 and _isa(cur.orelse[0], ast.If): cur = cur.orelse[0]
                        else:
                            hel, bl2 = bool(cur.orelse), []; rs.append([bl2, 0]); df2, ex2 = _run_br(cur.orelse) if cur.orelse else ({}, 0); rs.pop(); [rf.discard(fi) for fi in bl2]
                            if not ex2: nl += 1; badd.extend(bl2); ek = 0; _add_df(df2, ac, au)
                            else: ek = max(ek, ex2) if ek else 0
                            break
                    if hel and ek: return ek
                    [_reg_add(fi) for fi in badd]; (_join_acc(au, ac, nl) if nl else None)
                elif _isa(st, (ast.With, ast.AsyncWith)):
                    w_mu, bu_w, bl_w = _dd(set), [], []; rs.append([bl_w, 0])
                    [(_sr([it_.context_expr, *_ws(it_.context_expr)]), ((_sr([it_.optional_vars, *_ws(it_.optional_vars)]) if not _isa(it_.optional_vars, _N) else None), [_sv(nm, None, bu_w, w_mu) for nm in _tn(it_.optional_vars)]) if it_.optional_vars is not None else None) for it_ in st.items]
                    ex_w = _wm(st.body, bu_w, w_mu); rs.pop(); ([rf.discard(fi) for fi in bl_w] if ex_w else (rs[-1][0].extend(bl_w) if rs else None)); df_w = {k: vv.get(k) for k, _ in bu_w}; _undo(bu_w)
                    if ex_w == 1 and len(st.items) == 1 and (st.items[0].optional_vars is None or _isa(st.items[0].optional_vars, _N)) and next((_isa(s_, ast.Return) and (s_.value is None or _isa(s_.value, _Co)) for s_ in st.body if not (_isa(s_, ast.Pass) or (_isa(s_, ast.Expr) and _isa(s_.value, _Co)))), False): return 1
                    acc_w, cnt_w = _dd(set), _dd(int); _add_df(df_w, cnt_w, acc_w); _join_acc(acc_w, cnt_w, 2, w_mu)
                elif _isa(st, _TRY_ST):
                    pre_bc = bsk[-1][6] if (st.finalbody and bsk) else 0
                    t_mu, el_mu, au, ac, nl, adt, ek, bl_b, bu_b = _dd(set), _dd(set), _dd(set), _dd(int), 0, [], 1, [], []; rs.append([bl_b, 0]); ex_b = _wm(st.body, bu_b, t_mu)
                    if not ex_b and st.orelse: ex_b = _wm(st.orelse, bu_b, el_mu)
                    df_b = {k: vv.get(k) for k, _ in bu_b}; _undo(bu_b); rs.pop(); [rf.discard(fi) for fi in bl_b]
                    if not ex_b: nl += 1; adt.extend(bl_b); ek = 0; _add_df(df_b, ac, au)
                    else: ek = max(ek, ex_b)
                    if st.handlers:
                        pre_s, h_u, h_c, n_hl, h_mu = {k: vv.get(k) for k in t_mu}, _dd(set), _dd(int), 0, _dd(set)
                        for k, v_ in t_mu.items():
                            if len(u_t := vv.get(k, set()) | v_) > 4: dyn = True
                            else: vv[k] = u_t
                        for h in st.handlers:
                            if dyn: break
                            if h.type is not None: _sr([h.type, *_ws(h.type)])
                            bl_h, bu_h = [], []; rs.append([bl_h, 0]); (_sv(_mi(h.name), None, bu_h, h_mu) if h.name else None); ex_h = _wm(h.body, bu_h, h_mu); df_h = {k: vv.get(k) for k, _ in bu_h}; _undo(bu_h); rs.pop(); [rf.discard(fi) for fi in bl_h]
                            if not ex_h: n_hl += 1; adt.extend(bl_h); ek = 0; _add_df(df_h, h_c, h_u)
                            else: ek = max(ek, ex_h) if ek else 0
                        h_ent = {k: vv.get(k) for k in (set(t_mu) | set(h_c))}; _undo(list(pre_s.items()))
                        if n_hl: nl += n_hl; [(_put(ac, k, ac[k] + n_hl), (au[k].update(h_u[k]) if k in h_u else None), (au[k].update(h_ent[k]) if (h_c[k] < n_hl and h_ent[k]) else None)) for k in h_ent]
                        [t_mu[k].update(v_) for k, v_ in h_mu.items()]
                    [t_mu[k].update(v_) for k, v_ in el_mu.items()]; (mu is not None and [mu[k].update(v_) for k, v_ in t_mu.items()])
                    pre_f = {k: vv[k] for k in (set(ac) | set(t_mu)) if k in vv} if st.finalbody else {}
                    if nl: _join_acc(au, ac, nl)
                    [_reg_add(fi) for fi in adt]; ex_f = 0
                    if st.finalbody:
                        f_sav, f_mu, mid_bc = [], _dd(set), (bsk[-1][6] if bsk else 0)
                        for k in (set(pre_f) | set(t_mu)):
                            if len(u_f := vv.get(k, set()) | pre_f.get(k, set()) | t_mu.get(k, set())) > 4: dyn = True
                            elif u_f != vv.get(k): _sv(k, u_f, f_sav)
                        bu_f = []; ex_f = _wm(st.finalbody, bu_f, f_mu); df_f = {k: vv.get(k) for k, _ in bu_f}; _undo(bu_f); _undo(f_sav); (mu is not None and [mu[k].update(v_) for k, v_ in f_mu.items()]); [_sv(k, v_, undo, mu) for k, v_ in df_f.items()]
                        if bsk and mid_bc > pre_bc:
                            b_f = bsk[-1]
                            if b_f[6] == mid_bc and ex_f in (1, 2, 4) and pre_bc == 0: b_f[1].clear(); b_f[2] = False; b_f[4] = None; b_f[5].clear(); b_f[6] = 0
                            elif ex_f == 0 and b_f[4] is not None: [b_f[4].discard(k) for k in f_mu]
                    if ex_f or ek: return ex_f or ek
                elif _MATCH_ST and _isa(st, _MATCH_ST):
                    _sr([st.subject, *_ws(st.subject)]); au, ac, nl, adm, hir, ek = _dd(set), _dd(int), 0, [], False, 1
                    def _irref(p_):
                        q_ = [p_]
                        while q_:
                            if hasattr(ast, "MatchAs") and _isa(u_ := q_.pop(), ast.MatchAs):
                                if u_.pattern is None: return True
                                q_.append(u_.pattern)
                            elif hasattr(ast, "MatchOr") and _isa(u_, ast.MatchOr): q_.extend(u_.patterns)
                        return False
                    for cs in st.cases:
                        bl_c, bu_c = [], []; rs.append([bl_c, 0]); p_nds = [cs.pattern, *_ws(cs.pattern)]; _sr(p_nds, reg=False); [_sv(_mi(nm), None, bu_c, mu) for n_ in p_nds if _isa(n_, _BIND_N) and _isa((nm := _bind_nm(n_)), str)]; (cs.guard is not None and _sr([cs.guard, *_ws(cs.guard)]))
                        ex_c = _wm(cs.body, bu_c, mu); df_c = {k: vv.get(k) for k, _ in bu_c}; _undo(bu_c); rs.pop(); [rf.discard(fi) for fi in bl_c]
                        if not ex_c: nl += 1; adm.extend(bl_c); ek = 0; _add_df(df_c, ac, au)
                        else: ek = max(ek, ex_c) if ek else 0
                        if cs.guard is None and _irref(cs.pattern): hir = True; break
                    if hir and ek: return ek
                    [_reg_add(fi) for fi in adm]; (_join_acc(au, ac, nl if hir else (nl + 1)) if nl else None)
                elif _isa(st, _LOOP_ST):
                    if (wtv := (_const_bool(st.test) if _isa(st, _Wh) else None)) is False:
                        _sr([st.test, *_ws(st.test)])
                        if st.orelse and (ex_o := _wm(st.orelse, undo, mu)): return ex_o
                        continue
                    pre_t = []
                    if _isa(st, _Wh): _sr([st.test, *_ws(st.test)])
                    else: _sr([st.iter, *_ws(st.iter)]); (_sr([st.target, *_ws(st.target)]) if not _isa(st.target, _N) else None); pre_t = [(nm, vv.pop(nm)) for nm in dict.fromkeys(_tn(st.target)) if nm in vv]
                    bl_lp, brk_l, lp_u = [], [len(rs), set(), False, {nm for nm, _ in pre_t}, None, set(), 0], []; rs.append([bl_lp, 0]); bsk.append(brk_l); _, ex_lp = _run_br(st.body); rs.pop(); bsk.pop(); [rf.discard(fi) for fi in bl_lp]
                    cnd, adj = list(_walk_reach([*st.body, *([st.test] if _isa(st, _Wh) else (() if _isa(st.target, _N) else (st.target,)))])), _dd(list)
                    for x in cnd:
                        if (pa := pa_m.get(id(x))) is not None: vn, po_v = pa; [pf.add(fi) for fi in ua_.pop(po_v, ()) if fi in rf]; nv += (vn not in cvd); cv = cvd.setdefault(vn, nv); vp[cv].add(po_v); _sv(vn, vv.get(vn, set()) | {cv}, lp_u, mu); aav.add(vn); (dyn := True) if len(vp[cv]) > 4 else None
                        elif _isa(x, (_As, _AA)) and _isa(x.value, _N) and (ts := x.targets if _isa(x, _As) else [x.target]) and all(_isa(t, _N) for t in ts): [adj[_mi(x.value.id)].append((_mi(t.id), id(x.value))) for t in ts]
                    wl = [k for k in adj if k in vv]
                    while wl and not dyn:
                        if not (sv := vv.get(src := wl.pop())): continue
                        for dst, vn_i in adj.get(src, ()):
                            sn.add(vn_i); old = vv.get(dst, set())
                            if len(u := old | sv) > 4: dyn = True; break
                            if len(u) > len(old): _sv(dst, u, lp_u, mu); aav.add(dst); (wl.append(dst) if dst in adj else None)
                    _sr(cnd, reg=False); lp_df = {k: vv.get(k) for k, _ in lp_u}; _undo(lp_u); [_put(vv, k, old) for k, old in pre_t]
                    for k, v_ in lp_df.items():
                        if v_:
                            if len(u := vv.get(k, set()) | v_) > 4: dyn = True
                            else: _sv(k, u, undo, mu)
                    if ex_lp in (0, 4): [_reg_add(fi) for fi in bl_lp]
                    if brk_l[1]: [_reg_add(fi) for fi in brk_l[1]]
                    if wtv is True and not brk_l[2] and ex_lp in (1, 2): return ex_lp
                    if st.orelse:
                        if brk_l[2]:
                            bl_o = []; rs.append([bl_o, 0]); df_o, ex_o = _run_br(st.orelse); rs.pop(); [rf.discard(fi) for fi in bl_o]; mk_ = brk_l[4] or set()
                            if not ex_o: [_reg_add(fi) for fi in bl_o]; acc_o, cnt_o = _dd(set), _dd(int); _add_df(df_o, cnt_o, acc_o); [_put(cnt_o, k, cnt_o[k] + 1) for k in mk_ if k in cnt_o and not lp_df.get(k)]; _join_acc(acc_o, cnt_o, 2)
                            else: [_sv(k, None, undo, mu) for k in mk_ if not lp_df.get(k)]
                        elif ex_o := _wm(st.orelse, undo, mu): return ex_o
                elif not _isa(st, _SCOPES): _sr([st, *_ws(st)])
            return 0
        _wm(fn.body)
        gl_nl, (fs0, dsub) = {_mi(nm) for n in snds if _isa(n, (ast.Global, ast.Nonlocal)) for nm in n.names}, _nested_free(subs, (mod_bm, fbm[1] | add_m, fbm[2] - add_m), (mod_bf, fbf[1] | add_f, fbf[2] - add_f)); fsub = {_mi(nm) for nm in fs0}
        if dyn or dsub or (aav & (gl_nl | fsub)): continue
        all_p = pp_ | set(cp_) | set(cp_.values()) | set(sp.values()) | {po for *_, po in fd if po}
        own, lp_ = {**{p: p for p in all_p}, **{g: _groot_n(g) for g in gp}, **{s: _groot_n(par) for s, par in sp.items()}}, (ctp | set(gp) | set(sp) | set(cp_))
        sc_ = tr_c | tr_b | {id(n.value) for n in snds if _isa(n, ast.Expr) and _isa(n.value, _Ca)}
        pcid = {id(n.func.value) for n in snds if _isa(n, _Ca) and id(n) in sc_ and _isa(n.func, _At) and _isa(n.func.value, _N) and (vn := _mi(n.func.value.id)) in own and ((vn in all_p) or (vn in sp and n.func.attr == "add_parser") or (vn in gp and (n.func.attr == "add_argument" or n.func.attr in _GRP_METHODS)))}
        dp_ = dp | {_mi(n.id) for n in snds if _isa(n, _N) and _isa(n.ctx, _St) and id(n) not in sst} | {_mi(nm) for nm in _fn_param_names(fn.args)} | gl_nl | fsub | {_mi(nm) for n in snds if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)} | {_mi(a.asname or a.name.split(".")[0]) for n in snds if _isa(n, (_Im, _IF)) for a in n.names if a.name != "*"} | {_mi(n.name) for n in subs if _isa(n, (_Fn, _AFn, _Cl))}
        ep_, dfn, upa = {own[kn] for n in snds if _isa(n, _N) and (kn := _mi(n.id)) in own and _isa(n.ctx, _Ld) and id(n) not in pcid} | {own[k] for k in own if k not in lp_ or k in dp_}, _disp_id(fn.name), {(p, d) for d, vs in av.items() for v in vs for p in vp[v]}
        for fi, (dest, is_sec_d, ln, po) in enumerate(fd):
            if fi in pf and po and (anc := _ancs(po)) and any(a in pp_ for a in anc) and not any(a in ep_ for a in anc) and not any((a, _md(dest)) in upa for a in anc): conf.append(_f("UNUSED-ARGPARSE-FLAG", rel, ln, f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else _cap_id(dest)}` is parsed by argparse in `{dfn}()` but never read"))
    return conf
