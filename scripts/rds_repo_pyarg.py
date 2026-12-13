"""Python AST argparse unused-flag control-flow analyzer (stdlib only; companion to rds_repo_pyast)."""
from __future__ import annotations
import ast, bisect, hashlib, re, sys  # noqa: E401
from collections import defaultdict; from pathlib import Path; from typing import Any; sys.dont_write_bytecode = True  # noqa: E401, E702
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
    _walk_scope, _tgt_names, _collect_bi, _nested_free = helpers; conf = []
    for fn in fns:
        sub_scopes = []; snodes = list(_walk_scope(fn, sub_scopes))
        fn_sh = _fn_param_names(fn.args) | {n.name for n in sub_scopes if _isa(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))} | {nm for n in snodes if _isa(n, _BIND_N) and _isa((nm := _bind_nm(n)), str)}
        fn_bm, fn_bf = (mod_bm, set(), set(fn_sh)), (mod_bf, set(), set(fn_sh)); dyn_bi, add_m, add_f = _collect_bi(snodes, fn_bm, fn_bf, chk_dyn=True)
        flag_defs, parse_calls, tr_c, tr_b, ctor_p, safe_st, grp_p, sub_p, child_p, parsed_p, pfx_m, dyn_p, seen_p_def, dyn = [], [], set(), set(), set(), set(), {}, {}, {}, set(), {}, set(), set(), dyn_bi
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
                if extracted := _extract_argparse_dest(n, text, eff_sec, ln_idx, sec_sorted, pfx=pfx_a): arg_ids[id(n)] = len(flag_defs); flag_defs.append((extracted[0], extracted[1], _sp_pos(n.lineno, n.col_offset), po_a))
        if any(id(c) not in tr_c for c in parse_calls) or not (parse_asgn and flag_defs and parsed_p) or dyn: continue
        var_vid, cf_vid, v_parsers, attr_vids, all_av, safe_n, nv, reg_fi, parsed_fi, unp_a, r_stk, brk_stk = {}, {}, defaultdict(set), defaultdict(set), set(), set(), 0, set(), set(), defaultdict(list), [], []
        def _reg_add(fi):
            if fi not in reg_fi: reg_fi.add(fi); (r_stk[-1][0].append(fi) if r_stk else None); ([unp_a[a].append(fi) for a in _ancs(flag_defs[fi][3])] if (fi not in parsed_fi and flag_defs[fi][3]) else None)
        def _scan_reads(nodes, *, reg=True):
            nonlocal dyn
            for x in nodes:
                if reg and (fi := arg_ids.get(id(x))) is not None: _reg_add(fi)
                if _isa(x, ast.Attribute) and _isa(x.value, ast.Name) and (vs := var_vid.get(x.value.id)):
                    if x.attr == "__dict__": dyn = True; return
                    safe_n.add(id(x.value)); (attr_vids[x.attr].update(vs) if _isa(x.ctx, ast.Load) else None)
                elif _isa(x, ast.AugAssign) and _isa(x.target, ast.Attribute) and _isa(x.target.value, ast.Name) and (vs := var_vid.get(x.target.value.id)): attr_vids[x.target.attr].update(vs)
            if not dyn and any(_isa(x, ast.Name) and x.id in var_vid and _isa(x.ctx, ast.Load) and id(x) not in safe_n for x in nodes): dyn = True
        def _set_vv(k, val, undo, may_u=None):
            if val is not None and may_u is not None: may_u[k].update(val)
            if val is None and k not in var_vid: return
            (undo.append((k, var_vid.get(k))) if undo is not None else None); (var_vid.pop(k, None) if val is None else var_vid.__setitem__(k, val))
        def _walk_stmts(stmts, undo=None, may_u=None) -> int:
            nonlocal dyn, nv
            _undo = lambda bu_: [(var_vid.pop(k, None) if old is None else var_vid.__setitem__(k, old)) for k, old in reversed(bu_)]
            _add_df = lambda df_, ac, au: [(ac.__setitem__(k, ac[k] + 1), (au[k].update(v_) if v_ else None)) for k, v_ in df_.items()]
            def _run_br(bs, mu=None):
                bu = []; ex = _walk_stmts(bs, bu, mu if mu is not None else may_u); df = {k: var_vid.get(k) for k, _ in bu}; _undo(bu); return df, ex
            def _join_acc(acc_u, acc_c, n_live: int, extra_mu=None) -> None:
                nonlocal dyn
                for k in ((set(acc_c) | set(extra_mu)) if extra_mu else set(acc_c)):
                    u = set(acc_u.get(k, ())) | (var_vid[k] if acc_c.get(k, 0) < n_live and k in var_vid else set()) | (extra_mu[k] if (extra_mu and k in extra_mu) else set())
                    if len(u) > 4: dyn = True
                    else: _set_vv(k, u if u else None, undo, may_u)
            for st in stmts:
                if dyn: break
                if (pa := parse_asgn.get(id(st))) is not None: _scan_reads([st.value, *_walk_scope(st.value)]); (_scan_reads([st.annotation, *_walk_scope(st.annotation)]) if _isa(st, ast.AnnAssign) else None); vn, po_v = pa; [parsed_fi.add(fi) for fi in unp_a.pop(po_v, ()) if fi in reg_fi]; nv += 1; [_set_vv(nm, None, undo, may_u) for t in (st.targets if _isa(st, ast.Assign) else [st.target]) for nm in _tgt_names(t) if nm != vn]; _set_vv(vn, {nv}, undo, may_u); v_parsers[nv].add(po_v); all_av.add(vn)
                elif _isa(st, (ast.Assign, ast.AnnAssign)) and _isa(st.value, ast.Name) and (vs := var_vid.get(st.value.id)) and (ts := st.targets if _isa(st, ast.Assign) else [st.target]) and all(_isa(t, ast.Name) for t in ts): (_scan_reads([st.annotation, *_walk_scope(st.annotation)]) if _isa(st, ast.AnnAssign) else None); safe_n.add(id(st.value)); [_set_vv(t.id, set(vs), undo, may_u) or all_av.add(t.id) for t in ts]
                elif _isa(st, (ast.Assign, ast.AnnAssign, ast.Delete)):
                    (getattr(st, "value", None) is not None and _scan_reads([st.value, *_walk_scope(st.value)])); (_isa(st, ast.AnnAssign) and _scan_reads([st.annotation, *_walk_scope(st.annotation)]))
                    for t in (st.targets if not _isa(st, ast.AnnAssign) else [st.target]): (_scan_reads([t, *_walk_scope(t)]) if not _isa(t, ast.Name) else None); ([_set_vv(nm, None, undo, may_u) for nm in _tgt_names(t)] if not (_isa(st, ast.AnnAssign) and st.value is None) else None)
                elif _isa(st, (ast.Return, ast.Raise)): _scan_reads([st, *_walk_scope(st)]); return 1 if _isa(st, ast.Return) else 2
                elif _isa(st, ast.Break):
                    if brk_stk:
                        btop = brk_stk[-1]; btop[2] = True; d0, b_out = btop[0], btop[1]
                        for ent in r_stk[d0:]:
                            if ent[1] < len(ent[0]): b_out.update(ent[0][ent[1] :]); ent[1] = len(ent[0])
                    return 3
                elif _isa(st, ast.Continue): return 4
                elif _isa(st, ast.If):
                    acc_u, acc_c, n_live, cur, br_adds, has_el, ex_k = defaultdict(set), defaultdict(int), 0, st, [], False, 1
                    while True:
                        _scan_reads([cur.test, *_walk_scope(cur.test)]); tv = _const_bool(cur.test)
                        if tv is not False:
                            bl = []; r_stk.append([bl, 0]); df, ex = _run_br(cur.body); r_stk.pop(); [reg_fi.discard(fi) for fi in bl]
                            if not ex: n_live += 1; br_adds.extend(bl); ex_k = 0; _add_df(df, acc_c, acc_u)
                            else: ex_k = max(ex_k, ex) if ex_k else 0
                            if tv is True: has_el = True; break
                        if len(cur.orelse) == 1 and _isa(cur.orelse[0], ast.If): cur = cur.orelse[0]
                        else:
                            has_el, bl2 = bool(cur.orelse), []; r_stk.append([bl2, 0]); df2, ex2 = _run_br(cur.orelse) if cur.orelse else ({}, 0); r_stk.pop(); [reg_fi.discard(fi) for fi in bl2]
                            if not ex2: n_live += 1; br_adds.extend(bl2); ex_k = 0; _add_df(df2, acc_c, acc_u)
                            else: ex_k = max(ex_k, ex2) if ex_k else 0
                            break
                    if has_el and ex_k: return ex_k
                    [_reg_add(fi) for fi in br_adds]; (_join_acc(acc_u, acc_c, n_live) if n_live else None)
                elif _isa(st, (ast.With, ast.AsyncWith)):
                    w_mu, bu_w, bl_w = defaultdict(set), [], []; r_stk.append([bl_w, 0])
                    [(_scan_reads([it_.context_expr, *_walk_scope(it_.context_expr)]), ((_scan_reads([it_.optional_vars, *_walk_scope(it_.optional_vars)]) if not _isa(it_.optional_vars, ast.Name) else None), [_set_vv(nm, None, bu_w, w_mu) for nm in _tgt_names(it_.optional_vars)]) if it_.optional_vars is not None else None) for it_ in st.items]
                    ex_w = _walk_stmts(st.body, bu_w, w_mu); r_stk.pop(); ([reg_fi.discard(fi) for fi in bl_w] if ex_w else (r_stk[-1][0].extend(bl_w) if r_stk else None))
                    df_w = {k: var_vid.get(k) for k, _ in bu_w}; _undo(bu_w)
                    if ex_w == 1 and len(st.items) == 1 and (st.items[0].optional_vars is None or _isa(st.items[0].optional_vars, ast.Name)) and next((_isa(s_, ast.Return) and (s_.value is None or _isa(s_.value, ast.Constant)) for s_ in st.body if not (_isa(s_, ast.Pass) or (_isa(s_, ast.Expr) and _isa(s_.value, ast.Constant)))), False): return 1
                    acc_w, cnt_w = defaultdict(set), defaultdict(int); _add_df(df_w, cnt_w, acc_w); _join_acc(acc_w, cnt_w, 2, w_mu)
                elif _isa(st, _TRY_ST):
                    t_mu, acc_u, acc_c, n_live, adds_t, ex_k, bl_b, bu_b = defaultdict(set), defaultdict(set), defaultdict(int), 0, [], 1, [], []; r_stk.append([bl_b, 0]); ex_b = _walk_stmts(st.body, bu_b, t_mu)
                    if not ex_b and st.orelse: ex_b = _walk_stmts(st.orelse, bu_b, may_u)
                    df_b = {k: var_vid.get(k) for k, _ in bu_b}; _undo(bu_b); r_stk.pop(); [reg_fi.discard(fi) for fi in bl_b]
                    if not ex_b: n_live += 1; adds_t.extend(bl_b); ex_k = 0; _add_df(df_b, acc_c, acc_u)
                    else: ex_k = max(ex_k, ex_b)
                    if st.handlers:
                        pre_s, h_u, h_c, n_hl, h_mu = {k: var_vid.get(k) for k in t_mu}, defaultdict(set), defaultdict(int), 0, defaultdict(set)
                        for k, v_ in t_mu.items():
                            u_t = var_vid.get(k, set()) | v_
                            if len(u_t) > 4: dyn = True
                            else: var_vid[k] = u_t
                        for h in st.handlers:
                            if dyn: break
                            if h.type is not None: _scan_reads([h.type, *_walk_scope(h.type)])
                            bl_h, bu_h = [], []; r_stk.append([bl_h, 0]); (_set_vv(h.name, None, bu_h, h_mu) if h.name else None); ex_h = _walk_stmts(h.body, bu_h, h_mu); df_h = {k: var_vid.get(k) for k, _ in bu_h}; _undo(bu_h); r_stk.pop(); [reg_fi.discard(fi) for fi in bl_h]
                            if not ex_h: n_hl += 1; adds_t.extend(bl_h); ex_k = 0; _add_df(df_h, h_c, h_u)
                            else: ex_k = max(ex_k, ex_h) if ex_k else 0
                        h_ent = {k: var_vid.get(k) for k in (set(t_mu) | set(h_c))}; _undo(list(pre_s.items()))
                        if n_hl:
                            n_live += n_hl
                            for k in h_ent: acc_c[k] += n_hl; (acc_u[k].update(h_u[k]) if k in h_u else None); (acc_u[k].update(h_ent[k]) if (h_c[k] < n_hl and h_ent[k]) else None)
                        for k, v_ in h_mu.items(): t_mu[k].update(v_)
                    if may_u is not None: [may_u[k].update(v_) for k, v_ in t_mu.items()]
                    if n_live or (st.finalbody and t_mu): _join_acc(acc_u, acc_c, n_live, t_mu if st.finalbody else None)
                    [_reg_add(fi) for fi in adds_t]
                    if (ex_f := (_walk_stmts(st.finalbody, undo, may_u) if st.finalbody else 0)) or ex_k: return ex_f or ex_k
                elif _MATCH_ST and _isa(st, _MATCH_ST):
                    _scan_reads([st.subject, *_walk_scope(st.subject)]); acc_u, acc_c, n_live, adds_m, has_ir, ex_k = defaultdict(set), defaultdict(int), 0, [], False, 1
                    def _irref(p_: ast.AST) -> bool:
                        q_ = [p_]
                        while q_:
                            if hasattr(ast, "MatchAs") and _isa(u_ := q_.pop(), ast.MatchAs):
                                if u_.pattern is None: return True
                                q_.append(u_.pattern)
                            elif hasattr(ast, "MatchOr") and _isa(u_, ast.MatchOr): q_.extend(u_.patterns)
                        return False
                    for cs in st.cases:
                        bl_c, bu_c = [], []; r_stk.append([bl_c, 0]); p_nds = [cs.pattern, *_walk_scope(cs.pattern)]; _scan_reads(p_nds, reg=False)
                        [_set_vv(nm, None, bu_c, may_u) for n_ in p_nds if _isa(n_, _BIND_N) and _isa((nm := _bind_nm(n_)), str)]
                        if cs.guard is not None: _scan_reads([cs.guard, *_walk_scope(cs.guard)])
                        ex_c = _walk_stmts(cs.body, bu_c, may_u); df_c = {k: var_vid.get(k) for k, _ in bu_c}; _undo(bu_c); r_stk.pop(); [reg_fi.discard(fi) for fi in bl_c]
                        if not ex_c: n_live += 1; adds_m.extend(bl_c); ex_k = 0; _add_df(df_c, acc_c, acc_u)
                        else: ex_k = max(ex_k, ex_c) if ex_k else 0
                        if cs.guard is None and _irref(cs.pattern): has_ir = True; break
                    if has_ir and ex_k: return ex_k
                    [_reg_add(fi) for fi in adds_m]; (_join_acc(acc_u, acc_c, n_live if has_ir else (n_live + 1)) if n_live else None)
                elif _isa(st, _LOOP_ST):
                    wtv = _const_bool(st.test) if _isa(st, ast.While) else None
                    if wtv is False:
                        _scan_reads([st.test, *_walk_scope(st.test)])
                        if st.orelse and (ex_o := _walk_stmts(st.orelse, undo, may_u)): return ex_o
                        continue
                    pre_t = []
                    if _isa(st, ast.While): _scan_reads([st.test, *_walk_scope(st.test)])
                    else: _scan_reads([st.iter, *_walk_scope(st.iter)]); (_scan_reads([st.target, *_walk_scope(st.target)]) if not _isa(st.target, ast.Name) else None); pre_t = [(nm, var_vid.pop(nm)) for nm in dict.fromkeys(_tgt_names(st.target)) if nm in var_vid]
                    bl_lp, brk_l, lp_u = [], [len(r_stk), set(), False], []; r_stk.append([bl_lp, 0]); brk_stk.append(brk_l); _, ex_lp = _run_br(st.body); r_stk.pop(); brk_stk.pop(); [reg_fi.discard(fi) for fi in bl_lp]
                    cnodes, adj = [x for s_ in (*st.body, *([st.test] if _isa(st, ast.While) else (() if _isa(st.target, ast.Name) else (st.target,)))) for x in (s_, *_walk_scope(s_))], defaultdict(list)
                    for x in cnodes:
                        if (pa := parse_asgn.get(id(x))) is not None: vn, po_v = pa; [parsed_fi.add(fi) for fi in unp_a.pop(po_v, ()) if fi in reg_fi]; nv += (vn not in cf_vid); cv = cf_vid.setdefault(vn, nv); v_parsers[cv].add(po_v); _set_vv(vn, var_vid.get(vn, set()) | {cv}, lp_u, may_u); all_av.add(vn); (dyn := True) if len(v_parsers[cv]) > 4 else None
                        elif _isa(x, (ast.Assign, ast.AnnAssign)) and _isa(x.value, ast.Name) and (ts := x.targets if _isa(x, ast.Assign) else [x.target]) and all(_isa(t, ast.Name) for t in ts): [adj[x.value.id].append((t.id, id(x.value))) for t in ts]
                    wl = [k for k in adj if k in var_vid]
                    while wl and not dyn:
                        if not (sv := var_vid.get(src := wl.pop())): continue
                        for dst, vn_i in adj.get(src, ()):
                            safe_n.add(vn_i); old = var_vid.get(dst, set()); u = old | sv
                            if len(u) > 4: dyn = True; break
                            if len(u) > len(old): _set_vv(dst, u, lp_u, may_u); all_av.add(dst); (wl.append(dst) if dst in adj else None)
                    _scan_reads(cnodes, reg=False); lp_df = {k: var_vid.get(k) for k, _ in lp_u}; _undo(lp_u); [var_vid.__setitem__(k, old) for k, old in pre_t]
                    for k, v_ in lp_df.items():
                        if v_:
                            if len(u := var_vid.get(k, set()) | v_) > 4: dyn = True
                            else: _set_vv(k, u, undo, may_u)
                    if ex_lp in (0, 4): [_reg_add(fi) for fi in bl_lp]
                    if brk_l[1]: [_reg_add(fi) for fi in brk_l[1]]
                    if wtv is True and not brk_l[2] and ex_lp in (1, 2): return ex_lp
                    if st.orelse:
                        if brk_l[2]:
                            bl_o = []; r_stk.append([bl_o, 0]); df_o, ex_o = _run_br(st.orelse); r_stk.pop(); [reg_fi.discard(fi) for fi in bl_o]
                            if not ex_o: [_reg_add(fi) for fi in bl_o]; acc_o, cnt_o = defaultdict(set), defaultdict(int); _add_df(df_o, cnt_o, acc_o); _join_acc(acc_o, cnt_o, 2)
                        elif ex_o := _walk_stmts(st.orelse, undo, may_u): return ex_o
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
            if fi in parsed_fi and po and (anc := _ancs(po)) and any(a in parsed_p for a in anc) and not any(a in escaped_p for a in anc) and not any((a, dest) in used_pa for a in anc): conf.append(_f("UNUSED-ARGPARSE-FLAG", rel, ln, f"CLI flag destination `{'<REDACTED_SECRET>' if is_sec_d else _cap_id(dest)}` is parsed by argparse in `{disp_fn}()` but never read"))
    return conf
