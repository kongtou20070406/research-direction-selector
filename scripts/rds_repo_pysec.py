"""Python AST concatenated secret scanner (stdlib only; companion to rds_repo_scrub)."""
from __future__ import annotations
import ast, io, re, sys, textwrap as _tw, tokenize
from pathlib import Path; sys.dont_write_bytecode = True
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_pyunp as _unp, rds_repo_scrub as _sc
_PYTEST_DIAG_RE, _DIAG_MK_RE, _SKIP_TK = re.compile(r"^[ \t]*(?:E[ \t]+(?:>[ \t]+)?|>{1,3}[ \t]+|\.{3}[ \t]+)"), re.compile(r"^[ \t]*(?:E(?:[ \t]+>)?|>{1,3}|\.{3})(?=[ \t])"), frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING, tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT})
_DIAG_WRAP = {**{k: ("if 0: pass\n", "\n    pass\n") for k in ("elif", "else")}, **{k: ("try: pass\n", "\n    pass\n") for k in ("except", "finally")}, "match": ("", "\n    case _: pass\n"), "case": ("match 0:\n    ", "\n        pass\n")}
_hpc, _dec_py_str, _tok_concat_hits, _env_set, _env_mut, _env_with, _env_pop, _fsc, _fmv, _bhs, _p2s, _isa, _NUM_OPS = _sc._has_py_secret_cand, _sc._dec_py_str, _sc._tok_concat_hits, _sc._env_set, _sc._env_mut, _sc._env_with, _sc._env_pop, _sc._fmt_spec_check, _sc._fmt_val, _sc._buf_has_secret, _sc.phys_pos_to_sp, isinstance, (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod)
_C, _N, _T, _L, _S, _B, _U, _I, _BO, _NE, _FV, _JS, _A, _M, _US, _FD, _An, _Nt, _AT, _ic, _ga, _tk = ast.Constant, ast.Name, ast.Tuple, ast.List, ast.Starred, ast.BinOp, ast.UnaryOp, ast.IfExp, ast.BoolOp, ast.NamedExpr, ast.FormattedValue, ast.JoinedStr, ast.Add, ast.Mult, ast.USub, ast.FloorDiv, ast.And, ast.Not, ast.AST, ast.iter_child_nodes, getattr, tokenize
_put, _rep_seq, _ssmp, _asl = (lambda d, k, v: d.__setitem__(k, v)), (lambda s, n: ("" if _isa(s, str) else b"") if n <= 0 else (s if not s else s * n)), (lambda v: ((f"0x{abs(v) >> (bl - 1024):x}" if (bl := v.bit_length()) > 1024 else hex(v))[:256] if (_isa(v, int) and v.bit_length() > 1000) else (v.decode("latin-1")[:256] if _isa(v, bytes) else str(v)[:256]))), (lambda s, it, rt: _ast_secret_lines(s, _sc._line_starts(s), *_sc._phys_split(s), is_test=it, redact_trunc=rt))
_ca = lambda a: ("N", a.id) if _isa(a, _N) else (None if not (_isa(a, _C) and _isa(a.value, (type(None), bool, int, float, str, bytes))) or (_isa(a.value, int) and a.value.bit_length() > 4096) or (_isa(a.value, float) and not (-1e308 <= a.value <= 1e308)) or (_isa(a.value, (str, bytes)) and len(a.value) > 256) else ("C", type(a.value).__name__, str(a.value) if _isa(a.value, float) else a.value))
def _cond_key(e):
    inv = False
    while _isa(e, _U) and _isa(e.op, _Nt): inv, e = not inv, e.operand
    if _isa(e, _N): return (e.id, not inv)
    if _isa(e, ast.Compare) and len(e.ops) == 1 and len(e.comparators) == 1 and (la := _ca(e.left)) and (ra := _ca(e.comparators[0])) and (la[0] == "N" or ra[0] == "N"):
        op = e.ops[0]; k, p = (("is" if _isa(op, (ast.Is, ast.IsNot)) else "eq", *sorted((la, ra))), _isa(op, (ast.Is, ast.Eq))) if _isa(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)) else ((("in", la, ra), _isa(op, ast.In)) if _isa(op, (ast.In, ast.NotIn)) else (((type(op).__name__, la, ra), True) if _isa(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) else (None, False)))
        if k is not None: return (k, (not p) if inv else p)
    return None
def _num_bin(op, a, b):
    if not (_isa(a, (int, float)) and _isa(b, (int, float))) or (_isa(op, (_FD, ast.Mod)) and b == 0): return None, False
    if _isa(a, int) and _isa(b, int) and ((_isa(op, _M) and a and b and a.bit_length() + b.bit_length() > 60) or (not _isa(op, _M) and max(a.bit_length(), b.bit_length()) > 60)): return None, True
    try: r = (a + b) if _isa(op, _A) else ((a - b) if _isa(op, ast.Sub) else ((a * b) if _isa(op, _M) else ((a // b) if _isa(op, _FD) else (a % b))))
    except (OverflowError, ZeroDivisionError): return None, True
    return (r, False) if (_isa(a, int) and _isa(b, int)) or (r == r and abs(r) < 1e18) else (None, True)
def _ast_secret_lines(text, ss, pl, ps, *, is_test, redact_trunc=True):
    try: tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError): return None
    idx, hvs, is_c, cs_, cb_, cn_, nn_, in_, im_, tn, tv_, fvv, fvs, mop, ml_, cm_, mn_, ab_, hn_, od_, stk, n_pl, tr_c, nfa_c, bc, jhe, dln = (ss, ps), set(), {}, {}, {}, {}, set(), set(), {}, set(), {}, {}, {}, set(), {}, {}, set(), set(), set(), [], [(tree, False)], len(pl), {}, {}, {}, {}, (len(ss) != len(ps))
    while stk: nd, seen = stk.pop(); (od_.append(nd) if seen else (stk.append((nd, True)), stk.extend((ch, False) for ch in _ic(nd) if not (_isa(nd, _JS) and _isa(ch, _C)))))
    def _fv_eval(nd):
        if not _isa(nd, _FV) or nd.conversion not in (-1, 115, 114, 97): return False, None, None
        ne, vid, sp_n = (id(nd) in hn_), id(nd.value), nd.format_spec; hn, hs, ira = (vid in cn_ or vid in nn_), (is_c.get(vid) == "s" or vid in mn_), nd.conversion in (114, 97); val = cn_[vid] if (vid in cn_ and not hs) else (cs_.get(vid) if not hn else None)
        if sp_n is None: return ((True, r, None) if ((not ne) and val is not None and (r := _fmv(val, "", nd.conversion)[0]) is not None) else (True, None, ("", nd.conversion, True))) if (hn or ira) else (True, (None if ne else val), None)
        if (sp := cs_.get(id(sp_n))) is None: return (True, None, (sp_n, nd.conversion, hn)) if ((hs or hn) and (is_c.get(id(sp_n)) == "s" or id(sp_n) in mn_)) else (False, None, None)
        cs_s, cs_n = (_fsc(sp, True) if (hs or nd.conversion in (115, 114, 97)) else (0, 0, None)), (_fsc(sp, False) if hn else (0, 0, None))
        if (cs_s[0] == 0 and cs_n[0] == 0) or ((cs_s[0] == 2 or cs_n[0] == 2) and not (hs or hn)): return False, None, None
        if cs_s[0] == 2 or cs_n[0] == 2: return True, None, (sp, nd.conversion, True)
        if not hn and not ira and cs_s[1] == 0 and cs_s[2] is None: return True, (None if ne else val), None
        if val is None or ne: return (True, None, (sp, nd.conversion, hn or ira)) if (hs or hn) else (False, None, None)
        return ((True, r, None) if (r := (rv_ := _fmv(val, sp, nd.conversion))[0]) is not None else ((True, None, (sp, nd.conversion, True)) if rv_[1] else (False, None, None)))
    _fv_ok, _fv_go, _rep_s = (lambda nd: _fv_eval(nd)[0]), (lambda nd: _fv_eval(nd)[0] and (bool(is_c.get(id(nd.value))) or id(nd.value) in mn_ or id(nd.value) in cn_ or id(nd.value) in nn_)), (lambda rv, n: (lambda sv: (sv * min(n, max(2, 256 // len(sv) + 1)))[:512] if sv else "")(_ssmp(rv)))
    _copy_meta = lambda d, s: (_put(is_c, d, is_c[s]) if s in is_c else None, _put(cs_, d, cs_[s]) if s in cs_ else None, _put(cb_, d, cb_[s]) if s in cb_ else None, _put(tv_, d, tv_[s]) if s in tv_ else None, _put(ml_, d, ml_[s]) if s in ml_ else None)
    for nd in od_:
        nid = id(nd)
        if _isa(nd, _NE) or any(id(c) in hn_ for c in _ic(nd)): hn_.add(nid)
        if _isa(nd, _C): tv_[nid] = bool(nd.value); ((_put(is_c, nid, "s" if _isa(nd.value, str) else "b"), _put(ml_, nid, min(4096, len(nd.value))), ((cs_ if _isa(nd.value, str) else cb_).__setitem__(nid, nd.value) if len(nd.value) <= 4096 else None)) if _isa(nd.value, (str, bytes)) else ((_put(cn_, nid, nd.value), nn_.add(nid), ((in_.add(nid), _put(im_, nid, min(4097, max(0, int(nd.value))))) if _isa(nd.value, int) else None)) if _isa(nd.value, (int, float)) else None))
        elif _isa(nd, (_T, _L)): tn.add(nid); (_put(tv_, nid, False) if not nd.elts else (_put(tv_, nid, True) if any((not _isa(e, _S)) or (_isa(e.value, (_T, _L)) and tv_.get(id(e.value)) is True) or (_isa(e.value, _C) and _isa(e.value.value, (str, bytes)) and bool(e.value.value)) for e in nd.elts) else (_put(tv_, nid, False) if all((_isa(e.value, (_T, _L)) and tv_.get(id(e.value)) is False) or (_isa(e.value, _C) and _isa(e.value.value, (str, bytes)) and not e.value.value) for e in nd.elts) else None)))
        elif _isa(nd, _U) and _isa(nd.op, _Nt) and id(nd.operand) in tv_: tv_[nid] = not tv_[id(nd.operand)]
        elif _isa(nd, _U) and _isa(nd.op, (ast.UAdd, _US)) and (id(nd.operand) in cn_ or id(nd.operand) in nn_): nn_.add(nid); (((nv_ := (-cn_[id(nd.operand)] if _isa(nd.op, _US) else +cn_[id(nd.operand)])), _put(cn_, nid, nv_), _put(tv_, nid, bool(nv_)), ((in_.add(nid), _put(im_, nid, min(4097, max(0, int(nv_))))) if _isa(nv_, int) else None)) if (id(nd.operand) in cn_ and nid not in hn_) else ((in_.add(nid), _put(im_, nid, 4097 if _isa(nd.op, _US) else im_.get(id(nd.operand), 4097))) if id(nd.operand) in in_ else None))
        elif _isa(nd, _FV) and (fe := _fv_eval(nd))[0] and (bool(is_c.get(id(nd.value))) or id(nd.value) in mn_ or id(nd.value) in cn_ or id(nd.value) in nn_):
            ab_.add(id(nd.value)); ml_v = ml_.get(id(nd.value), 0); ml_[nid] = len(fe[1]) if fe[1] is not None else (ml_v if fe[2] is None else (4096 if _isa(fe[2][0], _AT) else (min(4096, max(_fsc(fe[2][0], False)[1], 24)) if fe[2][2] else (min(4096, max(sc_[1], min(ml_v, sc_[2]) if sc_[2] is not None else ml_v)) if (sc_ := _fsc(fe[2][0], True))[0] else ml_v))))
            ((_put(is_c, nid, "s"), _put(cs_, nid, fe[1]), _put(tv_, nid, bool(fe[1])), _put(fvv, nid, fe[1])) if fe[1] is not None else ((_put(fvs, nid, fe[2]), mn_.add(nid), (_put(is_c, nid, "s") if (is_c.get(id(nd.value)) == "s" or fe[2][2]) else None), (ab_.add(id(nd.format_spec)) if _isa(fe[2][0], _AT) else None)) if fe[2] is not None else ((_copy_meta(nid, id(nd.value)), (cs_.pop(nid, None) if nid in hn_ else None)) if is_c.get(id(nd.value)) == "s" else None)))
        elif _isa(nd, _JS):
            mn_.add(nid); ab_.update(id(v) for v in nd.values if _fv_ok(v)); ml_[nid] = min(4096, sum(len(v.value) if (_isa(v, _C) and _isa(v.value, str)) else ml_.get(id(v), 0) for v in nd.values))
            if all((_isa(v, _C) and _isa(v.value, str)) or (_isa(v, _FV) and is_c.get(id(v)) == "s") for v in nd.values): is_c[nid], ps_ = "s", [v.value if _isa(v, _C) else cs_.get(id(v)) for v in nd.values]; ((_put(cs_, nid, s := "".join(ps_)), _put(tv_, nid, bool(s))) if (nid not in hn_ and all(p is not None for p in ps_) and sum(len(p) for p in ps_) <= 4096) else None)
            if nid not in tv_ and any(_isa(v, _C) and _isa(v.value, str) and v.value for v in nd.values): tv_[nid] = True
        elif _isa(nd, _B):
            lid, rid = id(nd.left), id(nd.right); l_str, r_str = (bool(is_c.get(lid)) or lid in mn_), (bool(is_c.get(rid)) or rid in mn_)
            if _isa(nd.op, _NUM_OPS) and lid in nn_ and rid in nn_:
                nn_.add(nid)
                if lid in in_ and rid in in_: in_.add(nid); im_[nid] = min(4097, im_.get(lid, 4097) + im_.get(rid, 4097)) if _isa(nd.op, _A) else (min(4097, im_.get(lid, 4097) * im_.get(rid, 4097)) if _isa(nd.op, _M) else 4097)
                if nid not in hn_ and not (l_str or r_str) and lid in cn_ and rid in cn_ and (nv_ := _num_bin(nd.op, cn_[lid], cn_[rid])[0]) is not None: cn_[nid], tv_[nid] = nv_, bool(nv_); (_put(im_, nid, min(4097, max(0, int(nv_)))) if _isa(nv_, int) else None)
            if _isa(nd.op, _A) and (l_str or r_str):
                mn_.add(nid); ab_.update((lid, rid)); ml_[nid] = min(4096, ml_.get(lid, 0) + ml_.get(rid, 0)); ((_put(is_c, nid, ct), (_put(tv_, nid, bool(tv_[lid] or tv_[rid])) if (lid in tv_ and rid in tv_) else None), ((cs_ if ct == "s" else cb_).__setitem__(nid, sl + sr) if (nid not in hn_ and (sl := (cs_ if ct == "s" else cb_).get(lid)) is not None and (sr := (cs_ if ct == "s" else cb_).get(rid)) is not None and len(sl) + len(sr) <= 4096) else None)) if ((ct := is_c.get(lid)) and ct == is_c.get(rid)) else None)
            elif _isa(nd.op, _M) and ((lr_m := (l_str and rid in in_)) or (r_str and lid in in_)):
                rl_m = (r_str and lid in in_); bm_ = lr_m and rl_m; ml_[nid] = min(4096, max(ml_.get(lid, 0) * im_.get(rid, 0) if lr_m else 0, ml_.get(rid, 0) * im_.get(lid, 0) if rl_m else 0))
                s_nd, m_nd = (nd.left, nd.right) if lr_m else (nd.right, nd.left); cnt_c = cn_.get(id(m_nd)) if (not bm_ and _isa(cn_.get(id(m_nd)), int)) else None; ps0 = (not bm_) and id(s_nd) not in nn_
                if ps0 and nid not in hn_ and cnt_c is not None and (sv := cs_.get(id(s_nd))) is not None and (cnt_c <= 0 or not sv or len(sv) * cnt_c <= 4096): is_c[nid], cs_[nid], tv_[nid] = "s", (r := _rep_seq(sv, cnt_c)), bool(r); mn_.add(nid); ab_.add(id(s_nd))
                elif ps0 and nid not in hn_ and cnt_c is not None and (bv := cb_.get(id(s_nd))) is not None and (cnt_c <= 0 or not bv or len(bv) * cnt_c <= 4096): is_c[nid], cb_[nid], tv_[nid] = "b", (rb := _rep_seq(bv, cnt_c)), bool(rb); mn_.add(nid); ab_.add(id(s_nd))
                else: mop.add(nid); mn_.add(nid); (ab_.add(lid) if lr_m else None); (ab_.add(rid) if rl_m else None); ((_put(is_c, nid, ct), (_put(tv_, nid, bool(tv_[id(s_nd)] and cnt_c > 0)) if (cnt_c is not None and id(s_nd) in tv_) else None)) if (ps0 and (ct := is_c.get(id(s_nd)))) else None)
        elif _isa(nd, _NE): _copy_meta(nid, id(nd.value)); ((mn_.add(nid), ab_.add(id(nd.value))) if (is_c.get(id(nd.value)) or id(nd.value) in mn_) else None); (nn_.add(nid) if id(nd.value) in nn_ else None); ((in_.add(nid), _put(im_, nid, im_.get(id(nd.value), 0))) if id(nd.value) in in_ else None); (tn.add(nid) if id(nd.value) in tn else None)
        elif _isa(nd, (_I, _BO)):
            if _isa(nd, _I): tv = tv_.get(id(nd.test)); chs, ftv = ([nd.body] if tv is True else ([nd.orelse] if tv is False else [nd.body, nd.orelse])), None
            else:
                chs, ia, n_vs, suk, ftv = [], _isa(nd.op, _An), len(nd.values), False, None
                for vi, v in enumerate(nd.values):
                    if ((tv := tv_.get(id(v))) is False and ia) or (tv is True and not ia): chs.append(v); ftv = tv; break
                    if (ia and tv is True) or ((not ia) and tv is False): (chs.append(v) if vi == n_vs - 1 else None)
                    elif is_c.get(id(v)) or id(v) in mn_ or id(v) in nn_ or id(v) in tn or not suk: suk = suk or not (is_c.get(id(v)) or id(v) in mn_ or id(v) in nn_ or id(v) in tn); chs.append(v)
            cm_[nid] = chs; ab_.update(id(c) for c in chs); ml_[nid] = max((ml_.get(id(c), 0) for c in chs), default=0); (nn_.add(nid) if any(id(c) in nn_ for c in chs) else None); ((in_.add(nid), _put(im_, nid, max((im_.get(id(c), 0) for c in chs), default=0))) if any(id(c) in in_ for c in chs) else None); (tn.add(nid) if any(id(c) in tn for c in chs) else None)
            if len(chs) == 1: _copy_meta(nid, id(chs[0])); (mn_.add(nid) if id(chs[0]) in mn_ else None); ((_put(cn_, nid, cn_[id(chs[0])])) if (nid not in hn_ and id(chs[0]) in cn_) else None); ((cs_.pop(nid, None), cb_.pop(nid, None)) if nid in hn_ else None)
            elif chs: (_put(is_c, nid, is_c[id(chs[0])]) if all(is_c.get(id(c)) == is_c.get(id(chs[0])) and is_c.get(id(c)) for c in chs) else None); (_put(tv_, nid, ftv if ftv is not None else tv_[id(chs[0])]) if (ftv is not None or all(id(c) in tv_ and tv_[id(c)] == tv_[id(chs[0])] for c in chs)) else None); (mn_.add(nid) if any(is_c.get(id(c)) or id(c) in mn_ for c in chs) else None)
    _span_iv = lambda nd: (((r0, r1) if not dln else (_p2s(text, r0, _ga(nd, "col_offset", 0), phys_lines=pl, idx=idx, bcache=bc), (_p2s(text, r1, ec, phys_lines=pl, idx=idx, bcache=bc, is_end=True) if (ec := _ga(nd, "end_col_offset", None)) is not None else _sc.phys_to_sp_bounds(text, r1, r1, idx=idx)[1]))) if ((r0 := nd.lineno) or True) and ((r1 := (_ga(nd, "end_lineno", None) or nd.lineno)) or True) else (1, 1))
    _slc = lambda r, a, b: pl[r][a:b] if pl[r].isascii() else (bc[r] if r in bc else bc.setdefault(r, pl[r].encode("utf-8")))[a:b].decode("utf-8", errors="replace")
    _nsrc = lambda nd: _slc(r0, nd.col_offset, _ga(nd, "end_col_offset", None)) if (r0 := min(nd.lineno - 1, n_pl - 1)) == (r1 := min((_ga(nd, "end_lineno", None) or nd.lineno) - 1, n_pl - 1)) else (_slc(r0, nd.col_offset, None) + "".join(pl[r0 + 1 : r1]) + _slc(r1, None, _ga(nd, "end_col_offset", None)))
    def _cparts(nd):
        val, seg = (nd.value.decode("latin-1") if _isa(nd.value, bytes) else nd.value), _nsrc(nd)
        try: return (ps, True) if (seg.count('"') + seg.count("'") >= 4 and not (seg[:3] in ('"""', "'''") and seg.endswith(seg[:3]) and seg.count(seg[:3]) == 2) and len(ps := [_dec_py_str(t.string) for t in _tk.generate_tokens(io.StringIO(f"(\n{seg}\n)").readline) if t.type == _tk.STRING]) >= 2) else ([val], ("\\" in seg))
        except (_tk.TokenError, IndentationError, ValueError): return [val], True
    def _btv(e, env, d=0):
        if (tv := tv_.get(id(e))) is not None or not env or d > 12: return tv
        if (ck := _cond_key(e)) is not None and ck[0] in env: return env[ck[0]] == ck[1]
        if _isa(e, _U) and _isa(e.op, _Nt): return (not t) if (t := _btv(e.operand, env, d + 1)) is not None else None
        if _isa(e, _I): return _btv(e.body, env, d + 1) if (t := _btv(e.test, env, d + 1)) is True else (_btv(e.orelse, env, d + 1) if t is False else None)
        if not _isa(e, _BO): return None
        ia, sn = _isa(e.op, _An), False
        for v in e.values:
            if ((t := _btv(v, env, d + 1)) is False and ia) or (t is True and not ia): return t
            sn = sn or (t is None)
        return None if sn else ia
    def _apply_ne(e, ev):
        if id(e) not in hn_: return
        st_ = [e]
        while st_:
            if _isa(x := st_.pop(), tuple): (None if (_isa(x[1], _N) and x[1].id == x[0]) else (_env_mut(ev, x[0], tv_) if (tv_ := _btv(x[1], ev)) is not None else _env_pop(ev, x[0]))); continue
            if id(x) not in hn_: continue
            if _isa(x, _NE): (st_.append((x.target.id, x.value)) if _isa(x.target, _N) else None); st_.append(x.value)
            elif _isa(x, (_B, _U, _JS, _T, _L, _FV)): st_.extend((x.right, x.left) if _isa(x, _B) else ((x.operand,) if _isa(x, _U) else (([x.format_spec, x.value] if x.format_spec else [x.value]) if _isa(x, _FV) else reversed(x.values if _isa(x, _JS) else x.elts))))
            elif _isa(x, _I) and (bt := _btv(x.test, ev)) is not None: st_.extend((x.body if bt else x.orelse, x.test))
            else: ev.clear(); return
    _bo_ck, _cp_fst, _ok_m = (lambda e: _cond_key(e) or ((_cond_key(e.values[0]) if (_isa(e, _BO) and _isa(e.op, _An) and len(e.values) == 2 and tv_.get(id(e.values[1])) is True) else None))), (lambda fs_: [(list(r), list(c), list(ns), e, rt, l, s, sc_) for r, c, ns, e, rt, l, s, sc_ in fs_]), (lambda v, ij: (id(v) in nn_ or id(v) in cn_) if ij == 2 else (bool(is_c.get(id(v))) or id(v) in mn_ or (ij == 3 and (id(v) in cn_ or id(v) in nn_))))
    def _runs(root, iev=None, mode=0):
        bud, ts_, stp = [1], [], 0; _add_ts = lambda s: ts_.append(s[:512]) if (s and len(ts_) < 16) else None
        obr, act, n_sp, tr_ = [], [([(root, mode)], [], [], [], False, "", False, False, False, dict(iev) if iev else {}, [])], 1, False
        while act:
            st, runs, cq, nds, esc, rct, lk, sa, sk, env, fst = act.pop(0); yd = False
            def _cut(err=True): nonlocal cq, nds, esc, rct, sk; (runs.append((cq, nds, esc, rct)) if cq else None); cq, nds, esc, rct, sk = [], [], False, "", (sk or err)
            def _rst_f(): nonlocal runs, cq, nds, esc, rct, lk, sa, sk; runs, cq, nds, esc, rct, lk, sa, sk = [], [], [], False, "", False, False, False
            def _pop_f(): nonlocal runs, cq, nds, esc, rct, lk, sa, sk; runs, cq, nds, esc, rct, lk, sa, sk = fst.pop()
            def _push_f(): fst.append((runs, cq, nds, esc, rct, lk, sa, sk)); _rst_f()
            def _fork(items, ij):
                nonlocal env, n_sp, tr_
                if len(items) == 1 or n_sp >= 32 or bud[0] >= 64: tr_ = tr_ or len(items) > 1; env = items[0][1]; st.append((items[0][0], ij)); return False
                act.append(([*st, (items[0][0], ij)], runs, cq, nds, esc, rct, lk, sa, sk, items[0][1], fst)); [(act.append(([*st, (it_, ij)], list(runs), list(cq), list(nds), esc, rct, lk, sa, sk, dict(ev_), _cp_fst(fst))), (n_sp := n_sp + 1), _put(bud, 0, bud[0] + 1)) if (n_sp < 32 and bud[0] < 64) else (tr_ := True) for it_, ev_ in items[1:]]; return True
            _fmt_one, _opfx, _sr_of = (lambda rv, sp_s, cv_, is_ni: ((_fmv(rv[: cs[2]], sp_s, cv_) if ((cs := (_fsc(sp_s, True) if cv_ in (-1, 115) else (0, 0, None)))[0] == 1 and cs[2] is not None) else (None, True)) if ((not is_ni) and len(rv) > 4096) else _fmv(rv, sp_s, cv_))), (lambda: "".join(_ssmp(x) for x in fst[-1][1][-4:])[-64:] if fst else ""), (lambda: ([r for r in runs if r[3] in ("s", "b")] + ([(cq, nds, esc, rct)] if (cq and rct in ("s", "b")) else []), lk and bool((runs and runs[0][3] in ("s", "b")) or (not runs and cq and rct in ("s", "b")))))
            def _glue(rs_, lk_):
                nonlocal cq, nds, esc, rct, lk, sa
                ((ch0 := rs_[0][0]), (ns0 := rs_[0][1]), (lk := lk or (not sa)), (sa := True), (rct := rs_[0][3]), (esc := esc or rs_[0][2]), cq.extend(ch0), nds.extend(ns0), _cut(), runs.extend(rs_[1:])) if (rs_ and lk_ and (not rct or rct == rs_[0][3])) else (_cut(), runs.extend(rs_))
            def _tr_smp(smp, ox): nonlocal tr_; tr_ = True; _add_ts(smp); (_add_ts(ox + smp[:256]) if ox else None)
            def _apply_prec(ir_, ic1, in1, ie1, ct_i, il1, sp_s, cv_, opfx_):
                if not _isa(sp_s, str) or cv_ not in (-1, 115) or (cs_p := _fsc(sp_s, True))[0] != 1 or (p := cs_p[2]) == 0 or not (as_ := [r for r in ir_ if r[3] == "s"] + ([(ic1, in1, ie1, "s")] if (ic1 and ct_i == "s") else [])): return [], False
                if p is None: return as_, il1 and bool((ir_ and ir_[0][3] == "s") or (not ir_ and ic1 and ct_i == "s"))
                lds, or_, rem = il1 and bool((ir_ and ir_[0][3] == "s") or (not ir_ and ic1 and ct_i == "s")), [], p
                for ki, (ch_, ns_, es_, _) in enumerate(as_):
                    if rem <= 0: break
                    if ki == 0 and lds and len(js_ := "".join(ch_)) >= p: fs_, tr_f = _fmt_one(js_[:p], sp_s, cv_, False); (_tr_smp(js_[:p], opfx_) if tr_f else None); (or_.append(([fs_], ns_, es_ or len(ch_) >= 2, "s")) if fs_ is not None else None); break
                    js_ = "".join(ch_); (or_.append(([st_], ns_, es_ or len(ch_) >= 2, "s")) if (st_ := js_[:rem]) else None); rem -= len(js_)
                return or_, lds and bool(or_)
            while st:
                if (stp := stp + 1) > 65536: tr_ = True; break
                cur, ij = st.pop()
                if cur is None: (_cut() if rct == "b" else None)
                elif _isa(cur, tuple) and cur[0] == "BIND": (None if (_isa(cur[2], _N) and cur[2].id == cur[1]) else (_env_mut(env, cur[1], tv_b) if (tv_b := (_btv(cur[2], env) if _isa(cur[2], _AT) else cur[2])) is not None else _env_pop(env, cur[1])))
                elif _isa(cur, tuple) and cur[0] == "n": (_cut() if rct else None); lk, sa, rct = (not sa), True, "n"; cq.append(cur[1]); nds.append(cur[2])
                elif _isa(cur, tuple) and cur[0] == "BIN_R":
                    _, op_, r_nd, fnd, op_m = cur; inl = (rct == "n" and len(cq) == 1); ok_l = lk and not sk and not runs and ((rct == "n" and inl) or (op_m == 3 and rct in ("s", "b")))
                    if ok_l: lv, lct, l_pt = (cq[0] if inl else "".join(cq)), rct, None
                    else: l_pt = _sr_of(); [_add_ts("".join(_ssmp(x) for x in c)) for c, _, _, _ in runs]; (_add_ts("".join(_ssmp(x) for x in cq)) if (cq and rct == "s") else None); lv, lct = None, ""
                    _rst_f(); st.extend(((("BIN_E", op_, lv, lct, l_pt, fnd), ij), (r_nd, op_m)))
                elif _isa(cur, tuple) and cur[0] == "BIN_E":
                    _, op_, lv, lct, l_pt, fnd = cur; inr = (rct == "n" and len(cq) == 1); ok_r = lk and not sk and not runs and ((rct == "n" and inr) or (ij != 2 and rct in ("s", "b"))); rv, rct_r = (cq[0] if (ok_r and inr) else ("".join(cq) if ok_r else None)), rct
                    (r_sr, r_lk), ox = _sr_of(), _opfx(); _pop_f()
                    if l_pt is None and ok_r:
                        if lct == "n" and rct_r == "n": nv_, ov_ = _num_bin(op_, lv, rv) if ij in (2, 3) else (None, False); (_tr_smp(_ssmp(lv), ox) if ov_ else None); (st.append((("n", nv_, fnd), ij)) if nv_ is not None else (_cut(), (sa := True)))
                        elif _isa(op_, _A) and lct == rct_r and lct in ("s", "b"): (st.append(((lct, [lv + rv], fnd, True), ij)) if len(lv) + len(rv) <= 4096 else (_tr_smp((lv + rv)[:512], ox), _cut(), (sa := True)))
                        elif _isa(op_, _M) and ((lct in ("s", "b") and rct_r == "n" and _isa(rv, int)) or (lct == "n" and _isa(lv, int) and rct_r in ("s", "b"))): sct, sv, iv = (lct, lv, rv) if lct in ("s", "b") else (rct_r, rv, lv); (st.append(((sct, [_rep_seq(sv, iv)], fnd, True), ij)) if (iv <= 0 or not sv or len(sv) * iv <= 4096) else (_tr_smp(_rep_s(sv, iv), ox), _cut(), (sa := True)))
                        else: _cut(); sa = True
                    else:
                        if ij != 2: [_add_ts("".join(_ssmp(x) for x in c)) for c, _, _, _ in r_sr]; sup_l, sup_r = (_isa(op_, _M) and ok_r and rct_r == "n" and _isa(rv, int) and rv <= 0), (_isa(op_, _M) and l_pt is None and lct == "n" and _isa(lv, int) and lv <= 0); l_rs, l_lk_ = (([([lv], [fnd], True, lct)], True) if (l_pt is None and lct in ("s", "b") and lv) else (l_pt if l_pt is not None else ([], False))); (_glue(l_rs, l_lk_) if (not sup_l and l_rs) else _cut()); ((_glue(r_sr, r_lk) if (l_pt is None and lct == "n") else runs.extend(r_sr)) if (not sup_r and r_sr) else None)
                        else: _cut()
                        sa = True
                elif _isa(cur, tuple) and cur[0] == "FMT_SP":
                    _, rv, ini, cv_, fnd, in_pt = cur; sp_s, ox = ("".join(cq) if (lk and not sk and not runs and rct == "s") else None), _opfx(); _pop_f()
                    if sp_s is not None and in_pt is None: fs_, tr_f = _fmt_one(rv, sp_s, cv_, ini); (_tr_smp(_ssmp(rv), ox) if tr_f else None); (st.append((("s", [fs_], fnd, True), 1)) if fs_ is not None else (_cut(), (sa := True)))
                    elif sp_s is not None: _glue(*_apply_prec(*in_pt, sp_s, cv_, ox)); sa = True
                    else: _cut(); sa = True
                elif _isa(cur, tuple) and cur[0] in ("END_FMT", "END_UN"):
                    tag, arg, fnd = cur; ini = (rct == "n" and len(cq) == 1); rv = cq[0] if ini else "".join(cq); ok_s, ct_in = (lk and not sk and not runs and ((rct in ("s", "n")) if tag == "END_FMT" else (rct == "n" and ini))), rct; in_r, in_c, in_ns, in_es, in_lk, ox = runs, cq, nds, esc, lk, _opfx()
                    if tag == "END_FMT" and _isa(arg[0], _AT): ([_add_ts("".join(_ssmp(x) for x in c)) for c, _, _, _ in in_r], (_add_ts(rv) if (in_c and ct_in == "s" and _isa(rv, str)) else None)) if not ok_s else None; _rst_f(); st.extend(((("FMT_SP", rv, ini, arg[1], fnd, None if ok_s else (in_r, in_c, in_ns, in_es, ct_in, in_lk)), 1), (arg[0], 1))); continue
                    _pop_f()
                    if not ok_s: ([_add_ts("".join(_ssmp(x) for x in c)) for c, _, _, _ in in_r], (_add_ts(rv) if (in_c and ct_in == "s" and _isa(rv, str)) else None), _glue(*_apply_prec(in_r, in_c, in_ns, in_es, ct_in, in_lk, arg[0], arg[1], ox))) if tag == "END_FMT" else _cut(); sa = True
                    elif tag == "END_UN": (_cut() if rct else None); lk, sa, rct = (not sa), True, "n"; cq.append(-rv if arg else +rv); nds.append(fnd)
                    else: fs_, tr_f = _fmt_one(rv, arg[0], arg[1], ini); (_tr_smp(_ssmp(rv), ox) if tr_f else None); (st.append((("s", [fs_], fnd, True), 1)) if fs_ is not None else (_cut(), (sa := True)))
                elif ij in (2, 3) and id(cur) in cn_ and id(cur) not in hn_: (_cut() if rct else None); lk, sa, rct = (not sa), True, "n"; cq.append(cn_[id(cur)]); nds.append(cur)
                elif ij in (2, 3) and _isa(cur, _U) and _isa(cur.op, (ast.UAdd, _US)) and id(cur) in nn_: _push_f(); st.extend(((("END_UN", _isa(cur.op, _US), cur), ij), (cur.operand, 2)))
                elif ij != 2 and _isa(cur, _B) and _isa(cur.op, _M) and id(cur) not in hn_ and ((mv := cs_.get(id(cur))) is not None or (mb := cb_.get(id(cur))) is not None): st.append((("s", [mv], cur, True) if mv is not None else ("b", [mb.decode("latin-1")], cur, True), ij))
                elif (ij in (2, 3) and _isa(cur, _B) and _isa(cur.op, _NUM_OPS) and id(cur) in nn_) or (ij != 2 and _isa(cur, _B) and _isa(cur.op, _M) and id(cur) in mop): op_m = 2 if ij == 2 else 3; _push_f(); st.extend(((("BIN_R", cur.op, cur.right, cur, op_m), ij), (cur.left, op_m)))
                elif _isa(cur, tuple) or (ij != 2 and _isa(cur, _C) and _isa(cur.value, (str, bytes))): ct, ch, sn, he = cur if _isa(cur, tuple) else ("s" if _isa(cur.value, str) else "b", (cp := _cparts(cur))[0], cur, cp[1]); (_cut() if (rct and ct != rct) else None); lk, sa, rct, esc = lk or ((not sa) and not (ij == 1 and ct != "s")), True, ct, esc or he; cq.extend(ch); nds.append(sn)
                elif ij != 2 and _isa(cur, _B) and _isa(cur.op, _A): st.extend(((cur.right, ij), (cur.left, ij)))
                elif _isa(cur, _NE): (st.append((("BIND", cur.target.id, cur.value), ij)) if _isa(cur.target, _N) else None); (((((_cut() if (rct and ct != rct) else None), nds.append(cur)) if (ij != 2 and (ct := is_c.get(id(cur.value)))) else None), st.append((cur.value, ij))) if _ok_m(cur.value, ij) else (_cut(), (sa := True)))
                elif ij != 2 and _isa(cur, _FV) and (fv := fvv.get(id(cur))) is not None: (_cut() if rct == "b" else None); st.append((("s", [fv], cur, True), 1))
                elif ij != 2 and _isa(cur, _FV) and (fsp := fvs.get(id(cur))) is not None: (_cut() if rct == "b" else None); _push_f(); st.extend(((("END_FMT", fsp, cur), 1), (cur.value, 3)))
                elif ij != 2 and _fv_go(cur): (_cut() if rct == "b" else None); st.extend(((None, 1), (cur.value, 1)))
                elif ij != 2 and _isa(cur, _JS): jk = (cur.lineno, cur.col_offset, _ga(cur, "end_lineno", cur.lineno) or cur.lineno, _ga(cur, "end_col_offset", -1) or -1); he = jhe[jk] if jk in jhe else jhe.setdefault(jk, ("\\" in (seg := _nsrc(cur))) or (seg.count('"') + seg.count("'") >= 4)); st.extend((("s", [v.value], v, he), 1) if (_isa(v, _C) and _isa(v.value, str)) else (v, 1) for v in reversed(cur.values))
                elif _isa(cur, _BO):
                    chs_b, ia, n_vs, su, cenv = [], _isa(cur.op, _An), len(cur.values), False, dict(env)
                    for vi, v in enumerate(cur.values):
                        if ((tv := _btv(v, cenv)) is False and ia) or (tv is True and not ia): (chs_b.append((v, dict(cenv))) if len(chs_b) < 33 else (tr_ := True)); break
                        if (ia and tv is True) or ((not ia) and tv is False): ((chs_b.append((v, dict(cenv))) if len(chs_b) < 33 else (tr_ := True)) if vi == n_vs - 1 else _apply_ne(v, cenv))
                        else: ck_v, is_k = (_bo_ck(v) if vi < n_vs - 1 else None), _ok_m(v, ij); (((su := su or (not is_k)), (chs_b.append((v, _env_with(cenv, ck_v[0], not ck_v[1] if ia else ck_v[1]) if (ck_v and ck_v[0] not in cenv) else dict(cenv))) if len(chs_b) < 33 else (tr_ := True))) if (is_k or not su) else None); (_apply_ne(v, cenv) if id(v) in hn_ else (_env_set(cenv, ck_v[0], ck_v[1] if ia else not ck_v[1]) if (ck_v and ck_v[0] not in cenv) else None))
                    (chs_b.sort(key=lambda c: 0 if _ok_m(c[0], ij) else 1) if len(chs_b) > 1 else None)
                    if not chs_b: _cut(); sa = True
                    elif _fork(chs_b, ij): yd = True; break
                elif (chs := cm_.get(id(cur))) is not None:
                    if not chs: _cut(); sa = True
                    elif _isa(cur, _I) and (bt := _btv(cur.test, env)) is not None: _apply_ne(cur.test, env); st.append((cur.body if bt else cur.orelse, ij))
                    elif _isa(cur, _I) and len(chs) == 2 and (ck := _bo_ck(cur.test)) is not None:
                        nm, ps_, fl = ck[0], ck[1], (ij != 2 and (bs_ := cs_.get(id(cur.body))) is not None and bool(bs_) and (not _sc._B64_RE.fullmatch(bs_)) and (os_ := cs_.get(id(cur.orelse))) is not None and (not os_ or bool(_sc._B64_RE.fullmatch(os_))))
                        if n_sp >= 32 or bud[0] >= 64: tr_ = True; _env_set(env, nm, (not ps_) if fl else ps_); st.append((cur.orelse if fl else cur.body, ij))
                        elif _fork([(cur.orelse, _env_with(env, nm, not ps_)), (cur.body, _env_with(env, nm, ps_))] if fl else [(cur.body, _env_with(env, nm, ps_)), (cur.orelse, _env_with(env, nm, not ps_))], ij): yd = True; break
                    elif (_apply_ne(cur.test, env) if _isa(cur, _I) else None) or _fork([(ex, env) for ex in chs], ij): yd = True; break
                else: _apply_ne(cur, env); _cut(); sa = True
            if not yd: _cut(False); obr.append((runs, lk, env, lk and (not sk) and len(runs) == 1))
        return obr, tr_, ts_
    it, rt, _nd_lits, _nfa_hit = is_test, redact_trunc, (lambda nd: tr_c[id(nd)] if id(nd) in tr_c else tr_c.setdefault(id(nd), [c.value.decode("latin-1") if _isa(c.value, bytes) else c.value for c in ast.walk(nd) if _isa(c, _C) and _isa(c.value, (str, bytes))])), (lambda nd, md: nfa_c[k] if (k := (id(nd), md)) in nfa_c else nfa_c.setdefault(k, _sc._ast_may_match_anchor(nd, md, _nd_lits(nd))))
    def _trunc_hit(nd, auth, brs=None, ts=None):
        if not rt: return False
        ls, bs0 = _nd_lits(nd), ["".join(ch) for rs, _, _, _ in (brs or ()) for ch, _, _, ct in rs if ct in ("s", "b")] + list(ts or ()); bs = [*bs0, *(_sc._uqm(s)[0] for s in bs0 if "%" in s)]
        return (any("bearer" in s.lower() or "%" in s for s in bs) or _nfa_hit(nd, "auth")) if auth else (ml_.get(id(nd), 4096) >= 19 and (any(_sc._TRUNC_ANCHOR_RE.search(s) for s in bs) or _nfa_hit(nd, "main")) and not (it and any(_sc._PREFIX_PH_RE.search(s) or _sc._UNANCHORED_PH_RE.search(s) for s in (*ls, *bs))))
    for nd in od_:
        if id(nd) not in ab_ and (is_c.get(id(nd)) or id(nd) in mn_): brs, tr, ts = _runs(nd); [[hvs.add(_span_iv(s)) for s in nds] for rs, _, _, _ in brs for ch, nds, he, ct in rs if ct in ("s", "b") and (len(ch) >= 2 or he) and _bhs(ch, is_test=it)]; (hvs.add(_span_iv(nd)) if (tr and _trunc_hit(nd, False, brs, ts)) else None)
    _unp.scan_auth_assigns(od_, {"is_c": is_c, "mix_n": mn_, "tup_n": tn, "ch_map": cm_, "has_ne": hn_, "runs": _runs, "btv": _btv, "apply_ne": _apply_ne, "bo_ck": _bo_ck, "trunc_hit": _trunc_hit, "nfa_hit": _nfa_hit, "span_iv": _span_iv, "hit_ivs": hvs, "is_test": it, "redact_trunc": rt}); return _sc._expand_ivs(list(hvs))
def _diag_line_has_secret(body, *, is_test, redact_trunc=True):
    b0, ts = body.rstrip("\r\n"), []
    try: ts = [t for t in _tk.generate_tokens(io.StringIO(b0).readline) if t.type not in _SKIP_TK]
    except (_tk.TokenError, IndentationError, ValueError): pass
    ends_c, (pre, suf) = bool(ts and ts[-1].type == _tk.OP and ts[-1].string == ":"), _DIAG_WRAP.get(ts[0].string if (ts and ts[0].type == _tk.NAME) else "", ("", "\n    pass\n")); return res if (res := next((bool(bh) for c in ([b0, pre + b0 + suf] if ends_c else [b0]) if (bh := _asl(c, is_test, redact_trunc)) is not None), None)) is not None else bool(_tok_concat_hits([b0], [0], 0, [0], is_test=is_test)[0])
def _ast_recover(pl, text, ss, ps, *, is_test, redact_trunc=True):
    it, rt, out, n_p, q, seen, bud, ok_hi, bad_s, w_bud = is_test, redact_trunc, set(), len(pl), [(0, len(pl))], {(0, len(pl))}, 12, -1, set(), 64; _add_bh, _bdel = (lambda lo_, bh_: out.update((_sc.phys_to_sp_bounds(text, lo_ + 1, lo_ + 1, idx=(ss, ps))[0] - 1) + i for i in bh_)), (lambda s: (lambda c: sum(c.count(x) for x in "([{") - sum(c.count(x) for x in ")]}"))(_sc._Q_STRIP_RE.sub("", s)))
    while q and bud > 0:
        if (lo := (iv0 := q.pop())[0]) >= (hi := iv0[1]) or not _hpc(seg := _tw.dedent("".join(pl[lo:hi]))) or (bud := bud - 1) < 0: continue
        try: ast.parse(seg)
        except SyntaxError as exc: e = max(1, min(int(exc.lineno or 1), hi - lo)); [seen.add(iv) or q.append(iv) for iv in ((lo + e, hi), (lo + e - 1, hi) if e > 1 else (0, 0), (lo, lo + e - 1)) if iv[0] < iv[1] and iv != (lo, hi) and iv not in seen]; continue
        except (ValueError, RecursionError, MemoryError): continue
        if bh := _asl(seg, it, rt): _add_bh(lo, bh)
    for i in range(n_p):
        if i < ok_hi or (w_bud <= 0 and i < n_p - 64): continue
        d, j = _bdel(pl[i]), i + 1
        while j < n_p and j - i < 16 and (d > 0 or pl[j - 1].rstrip("\r\n").endswith("\\")): d += _bdel(pl[j]); j += 1
        if j > i + 1 and _hpc(seg := _tw.dedent("".join(pl[i:j]))) and seg not in bad_s: ((_add_bh(i, bh), (ok_hi := j)) if (bh := _asl(seg, it, rt)) is not None else (bad_s.add(seg), (w_bud := w_bud - 1)))
    return out
def py_concat_secret_lines(text, *, is_test=False, _in_blk=False, redact_trunc=True):
    if not text or not _hpc(text): return set()
    if (ast_h := _ast_secret_lines(text, ss := _sc._line_starts(text), *(ps_ := _sc._phys_split(text)), is_test=(it := is_test), redact_trunc=(rt := redact_trunc))) is not None: return ast_h
    (pl, ps), n_p, hits, cur, bln, bix = ps_, len(ps_[0]), _ast_recover(ps_[0], text, ss, ps_[1], is_test=it, redact_trunc=rt), 0, [], []; suf_q, suf_a, suf_b, suf_bs, rq, ra, rb, rbs = [0] * n_p, [False] * n_p, [False] * n_p, [False] * n_p, 0, False, False, False
    for i in range(n_p - 1, -1, -1): low = pl[i].lower(); rq += pl[i].count('"') + pl[i].count("'"); ra, rb, rbs = ra or ("authorization" in low), rb or ("bearer" in low or "%" in pl[i]), rbs or ("\\" in pl[i] or "*" in pl[i] or ("{" in pl[i] and any(p in low for p in ("f'", 'f"', "fr'", 'fr"')))); suf_q[i], suf_a[i], suf_b[i], suf_bs[i] = rq, ra, rb, rbs
    while cur < n_p and (suf_q[cur] >= 4 or (suf_q[cur] >= 2 and (suf_bs[cur] or (suf_a[cur] and suf_b[cur])))):
        h, err_r, is_ind = _tok_concat_hits(pl, ps, cur, ss, is_test=it); hits.update(h)
        if err_r is None: (hits.update((_sc.phys_to_sp_bounds(text, cur + 1, cur + 1, idx=(ss, ps))[0] - 1) + i for i in tail_h) if (cur > 0 and (tail_h := _asl("".join(pl[cur:]), it, rt)) is not None) else None); break
        cur += max(1, (err_r - 1) if is_ind else err_r)
    def _flush_blk():
        if len(bln) >= 2 and _hpc(bt := _tw.dedent("\n".join(bln) + "\n")): bh = py_concat_secret_lines(bt, is_test=it, _in_blk=True, redact_trunc=rt) or ({i - pre.count("\n") for i in (_asl(wb, it, rt) or set())} if ((kw := bt.lstrip().split(None, 1)[0].rstrip(":")) in _DIAG_WRAP and (pre := _DIAG_WRAP[kw][0]) is not None and (suf := _DIAG_WRAP[kw][1]) is not None and (wb := pre + bt + suf)) else set()); hits.update(bix[i - 1] for i in bh if 1 <= i <= len(bix))
        bln.clear(); bix.clear()
    for idx, ln in enumerate(text.splitlines(), 1):
        if m := (None if _in_blk else _PYTEST_DIAG_RE.match(ln)): mk = _DIAG_MK_RE.match(ln); bln.append((" " * mk.end() + ln[mk.end() :]) if mk else ln[m.end() :]); bix.append(idx)
        elif bln: _flush_blk()
        if idx not in hits and _hpc(ln) and _diag_line_has_secret((ln[m.end() :] if m else ln).lstrip(), is_test=it, redact_trunc=rt): hits.add(idx)
    return (_flush_blk() or hits) if bln else hits
