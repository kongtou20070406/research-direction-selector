"""Python AST concatenated secret scanner (stdlib only; companion to rds_repo_scrub)."""
from __future__ import annotations
import ast, io, re, sys, textwrap, tokenize  # noqa: E401
from pathlib import Path; from typing import Any; sys.dont_write_bytecode = True  # noqa: E401, E702
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_pyunp as _unp, rds_repo_scrub as _sc  # noqa: E401, E402
_PYTEST_DIAG_RE, _DIAG_MK_RE, _SKIP_TK = re.compile(r"^[ \t]*(?:E[ \t]+(?:>[ \t]+)?|>{1,3}[ \t]+|\.{3}[ \t]+)"), re.compile(r"^[ \t]*(?:E(?:[ \t]+>)?|>{1,3}|\.{3})(?=[ \t])"), frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING, tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT})
_DIAG_WRAP = {**{k: ("if 0: pass\n", "\n    pass\n") for k in ("elif", "else")}, **{k: ("try: pass\n", "\n    pass\n") for k in ("except", "finally")}, "match": ("", "\n    case _: pass\n"), "case": ("match 0:\n    ", "\n        pass\n")}
_dec_py_str, _tok_concat_hits, _env_set, _env_with, _isa, _NUM_OPS = _sc._dec_py_str, _sc._tok_concat_hits, _sc._env_set, _sc._env_with, isinstance, (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod)
_C, _N, _T, _L, _S, _B, _U, _I, _BO, _NE, _FV, _JS = ast.Constant, ast.Name, ast.Tuple, ast.List, ast.Starred, ast.BinOp, ast.UnaryOp, ast.IfExp, ast.BoolOp, ast.NamedExpr, ast.FormattedValue, ast.JoinedStr
_rep_seq, _safe_samp = (lambda s, n: ("" if _isa(s, str) else b"") if n <= 0 else (s if not s else s * n)), (lambda v: ((f"0x{abs(v) >> (bl - 1024):x}" if (bl := v.bit_length()) > 1024 else hex(v))[:256] if (_isa(v, int) and v.bit_length() > 1000) else (v.decode("latin-1")[:256] if _isa(v, bytes) else str(v)[:256])))
_rep_s = lambda rv, n: (lambda sv: (sv * min(n, max(2, 256 // len(sv) + 1)))[:512] if sv else "")(_safe_samp(rv))
def _num_bin(op: ast.AST, a: Any, b: Any) -> tuple[Any, bool]:
    if not (_isa(a, (int, float)) and _isa(b, (int, float))) or (_isa(op, (ast.FloorDiv, ast.Mod)) and b == 0): return None, False
    if _isa(a, int) and _isa(b, int):
        if (_isa(op, ast.Mult) and a and b and a.bit_length() + b.bit_length() > 60) or (not _isa(op, ast.Mult) and max(a.bit_length(), b.bit_length()) > 60): return None, True
        return ((a + b) if _isa(op, ast.Add) else ((a - b) if _isa(op, ast.Sub) else ((a * b) if _isa(op, ast.Mult) else ((a // b) if _isa(op, ast.FloorDiv) else (a % b))))), False
    try: r = (a + b) if _isa(op, ast.Add) else ((a - b) if _isa(op, ast.Sub) else ((a * b) if _isa(op, ast.Mult) else ((a // b) if _isa(op, ast.FloorDiv) else (a % b))))
    except (OverflowError, ZeroDivisionError): return None, True
    return (r, False) if (r == r and abs(r) < 1e18) else (None, True)
def _ast_secret_lines(text: str, sp_starts: list[int], phys_lines: list[str], phys_starts: list[int], *, line_base: int = 0, is_test: bool, redact_trunc: bool = True) -> set[int] | None:
    try: tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError): return None
    idx, hit_ivs, is_c, const_s, const_b, const_n, num_n, int_n, int_max, tup_n, truth_v, fv_val, fv_sp, mult_op, max_len, ch_map, mix_n, absorbed, has_ne, order, stk, n_pl, tr_c, nfa_c, bcache, jhe, diff_ln = (sp_starts, phys_starts), set(), {}, {}, {}, {}, set(), set(), {}, set(), {}, {}, {}, set(), {}, {}, set(), set(), set(), [], [(tree, False)], len(phys_lines), {}, {}, {}, {}, (len(sp_starts) != len(phys_starts))
    while stk: nd, seen = stk.pop(); (order.append(nd) if seen else (stk.append((nd, True)), stk.extend((ch, False) for ch in ast.iter_child_nodes(nd) if not (_isa(nd, _JS) and _isa(ch, _C)))))
    def _fv_eval(nd: ast.AST) -> tuple[bool, str | None, Any]:
        if not _isa(nd, _FV) or nd.conversion not in (-1, 115, 114, 97): return False, None, None
        ne, vid, sp_n = (id(nd) in has_ne), id(nd.value), nd.format_spec; has_num, has_str, is_ra = (vid in const_n or vid in num_n), (is_c.get(vid) == "s" or vid in mix_n), nd.conversion in (114, 97); val = const_n[vid] if (vid in const_n and not has_str) else (const_s.get(vid) if not has_num else None)
        if sp_n is None: return ((True, r, None) if ((not ne) and val is not None and (r := _sc._fmt_val(val, "", nd.conversion)[0]) is not None) else (True, None, ("", nd.conversion, True))) if (has_num or is_ra) else (True, (None if ne else val), None)
        if (sp := const_s.get(id(sp_n))) is None: return (True, None, (sp_n, nd.conversion, has_num)) if ((has_str or has_num) and (is_c.get(id(sp_n)) == "s" or id(sp_n) in mix_n)) else (False, None, None)
        cs_s, cs_n = (_sc._fmt_spec_check(sp, True) if (has_str or nd.conversion in (115, 114, 97)) else (0, 0, None)), (_sc._fmt_spec_check(sp, False) if has_num else (0, 0, None))
        if (cs_s[0] == 0 and cs_n[0] == 0) or ((cs_s[0] == 2 or cs_n[0] == 2) and not (has_str or has_num)): return False, None, None
        if cs_s[0] == 2 or cs_n[0] == 2: return True, None, (sp, nd.conversion, True)
        if not has_num and not is_ra and cs_s[1] == 0 and cs_s[2] is None: return True, (None if ne else val), None
        if val is None or ne: return (True, None, (sp, nd.conversion, has_num or is_ra)) if (has_str or has_num) else (False, None, None)
        return ((True, r, None) if (r := (rv_ := _sc._fmt_val(val, sp, nd.conversion))[0]) is not None else ((True, None, (sp, nd.conversion, True)) if rv_[1] else (False, None, None)))
    _fv_ok, _fv_go, _cond_key = (lambda nd: _fv_eval(nd)[0]), (lambda nd: _fv_eval(nd)[0] and (bool(is_c.get(id(nd.value))) or id(nd.value) in mix_n or id(nd.value) in const_n or id(nd.value) in num_n)), (lambda e: (e.id, True) if _isa(e, _N) else ((e.operand.id, False) if _isa(e, _U) and _isa(e.op, ast.Not) and _isa(e.operand, _N) else None))
    _copy_meta = lambda d, s: (is_c.__setitem__(d, is_c[s]) if s in is_c else None, const_s.__setitem__(d, const_s[s]) if s in const_s else None, const_b.__setitem__(d, const_b[s]) if s in const_b else None, truth_v.__setitem__(d, truth_v[s]) if s in truth_v else None, max_len.__setitem__(d, max_len[s]) if s in max_len else None)
    for nd in order:
        nid = id(nd)
        if _isa(nd, _NE) or any(id(c) in has_ne for c in ast.iter_child_nodes(nd)): has_ne.add(nid)
        if _isa(nd, _C): truth_v[nid] = bool(nd.value); ((is_c.__setitem__(nid, "s" if _isa(nd.value, str) else "b"), max_len.__setitem__(nid, min(4096, len(nd.value))), ((const_s if _isa(nd.value, str) else const_b).__setitem__(nid, nd.value) if len(nd.value) <= 4096 else None)) if _isa(nd.value, (str, bytes)) else ((const_n.__setitem__(nid, nd.value), num_n.add(nid), ((int_n.add(nid), int_max.__setitem__(nid, min(4097, max(0, int(nd.value))))) if _isa(nd.value, int) else None)) if _isa(nd.value, (int, float)) else None))
        elif _isa(nd, (_T, _L)): tup_n.add(nid); (truth_v.__setitem__(nid, False) if not nd.elts else (truth_v.__setitem__(nid, True) if any((not _isa(e, _S)) or (_isa(e.value, (_T, _L)) and truth_v.get(id(e.value)) is True) or (_isa(e.value, _C) and _isa(e.value.value, (str, bytes)) and bool(e.value.value)) for e in nd.elts) else (truth_v.__setitem__(nid, False) if all((_isa(e.value, (_T, _L)) and truth_v.get(id(e.value)) is False) or (_isa(e.value, _C) and _isa(e.value.value, (str, bytes)) and not e.value.value) for e in nd.elts) else None)))
        elif _isa(nd, _U) and _isa(nd.op, ast.Not) and id(nd.operand) in truth_v: truth_v[nid] = not truth_v[id(nd.operand)]
        elif _isa(nd, _U) and _isa(nd.op, (ast.UAdd, ast.USub)) and (id(nd.operand) in const_n or id(nd.operand) in num_n): num_n.add(nid); (((nv_ := (-const_n[id(nd.operand)] if _isa(nd.op, ast.USub) else +const_n[id(nd.operand)])), const_n.__setitem__(nid, nv_), truth_v.__setitem__(nid, bool(nv_)), ((int_n.add(nid), int_max.__setitem__(nid, min(4097, max(0, int(nv_))))) if _isa(nv_, int) else None)) if (id(nd.operand) in const_n and nid not in has_ne) else ((int_n.add(nid), int_max.__setitem__(nid, 4097 if _isa(nd.op, ast.USub) else int_max.get(id(nd.operand), 4097))) if id(nd.operand) in int_n else None))
        elif _isa(nd, _FV) and (fe := _fv_eval(nd))[0] and (bool(is_c.get(id(nd.value))) or id(nd.value) in mix_n or id(nd.value) in const_n or id(nd.value) in num_n):
            absorbed.add(id(nd.value)); ml_v = max_len.get(id(nd.value), 0); max_len[nid] = len(fe[1]) if fe[1] is not None else (ml_v if fe[2] is None else (4096 if _isa(fe[2][0], ast.AST) else (min(4096, max(_sc._fmt_spec_check(fe[2][0], False)[1], 24)) if fe[2][2] else (min(4096, max(sc_[1], min(ml_v, sc_[2]) if sc_[2] is not None else ml_v)) if (sc_ := _sc._fmt_spec_check(fe[2][0], True))[0] else ml_v))))
            ((is_c.__setitem__(nid, "s"), const_s.__setitem__(nid, fe[1]), truth_v.__setitem__(nid, bool(fe[1])), fv_val.__setitem__(nid, fe[1])) if fe[1] is not None else ((fv_sp.__setitem__(nid, fe[2]), mix_n.add(nid), (is_c.__setitem__(nid, "s") if (is_c.get(id(nd.value)) == "s" or fe[2][2]) else None), (absorbed.add(id(nd.format_spec)) if _isa(fe[2][0], ast.AST) else None)) if fe[2] is not None else ((_copy_meta(nid, id(nd.value)), (const_s.pop(nid, None) if nid in has_ne else None)) if is_c.get(id(nd.value)) == "s" else None)))
        elif _isa(nd, _JS):
            mix_n.add(nid); absorbed.update(id(v) for v in nd.values if _fv_ok(v)); max_len[nid] = min(4096, sum(len(v.value) if (_isa(v, _C) and _isa(v.value, str)) else max_len.get(id(v), 0) for v in nd.values))
            if all((_isa(v, _C) and _isa(v.value, str)) or (_isa(v, _FV) and is_c.get(id(v)) == "s") for v in nd.values): is_c[nid], ps = "s", [v.value if _isa(v, _C) else const_s.get(id(v)) for v in nd.values]; ((const_s.__setitem__(nid, s := "".join(ps)), truth_v.__setitem__(nid, bool(s))) if (nid not in has_ne and all(p is not None for p in ps) and sum(len(p) for p in ps) <= 4096) else None)
            if nid not in truth_v and any(_isa(v, _C) and _isa(v.value, str) and v.value for v in nd.values): truth_v[nid] = True
        elif _isa(nd, _B):
            lid, rid = id(nd.left), id(nd.right); l_str, r_str = (bool(is_c.get(lid)) or lid in mix_n), (bool(is_c.get(rid)) or rid in mix_n)
            if _isa(nd.op, _NUM_OPS) and lid in num_n and rid in num_n:
                num_n.add(nid)
                if lid in int_n and rid in int_n: int_n.add(nid); int_max[nid] = min(4097, int_max.get(lid, 4097) + int_max.get(rid, 4097)) if _isa(nd.op, ast.Add) else (min(4097, int_max.get(lid, 4097) * int_max.get(rid, 4097)) if _isa(nd.op, ast.Mult) else 4097)
                if nid not in has_ne and not (l_str or r_str) and lid in const_n and rid in const_n and (nv_ := _num_bin(nd.op, const_n[lid], const_n[rid])[0]) is not None: const_n[nid], truth_v[nid] = nv_, bool(nv_); (int_max.__setitem__(nid, min(4097, max(0, int(nv_)))) if _isa(nv_, int) else None)
            if _isa(nd.op, ast.Add) and (l_str or r_str):
                mix_n.add(nid); absorbed.update((lid, rid)); max_len[nid] = min(4096, max_len.get(lid, 0) + max_len.get(rid, 0)); ((is_c.__setitem__(nid, ct), (truth_v.__setitem__(nid, bool(truth_v[lid] or truth_v[rid])) if (lid in truth_v and rid in truth_v) else None), ((const_s if ct == "s" else const_b).__setitem__(nid, sl + sr) if (nid not in has_ne and (sl := (const_s if ct == "s" else const_b).get(lid)) is not None and (sr := (const_s if ct == "s" else const_b).get(rid)) is not None and len(sl) + len(sr) <= 4096) else None)) if ((ct := is_c.get(lid)) and ct == is_c.get(rid)) else None)
            elif _isa(nd.op, ast.Mult) and ((lr_m := (l_str and rid in int_n)) or (r_str and lid in int_n)):
                rl_m = (r_str and lid in int_n); both_m = lr_m and rl_m; max_len[nid] = min(4096, max(max_len.get(lid, 0) * int_max.get(rid, 0) if lr_m else 0, max_len.get(rid, 0) * int_max.get(lid, 0) if rl_m else 0))
                s_nd, m_nd = (nd.left, nd.right) if lr_m else (nd.right, nd.left); cnt_c = const_n.get(id(m_nd)) if (not both_m and _isa(const_n.get(id(m_nd)), int)) else None; pure_s = (not both_m) and id(s_nd) not in num_n
                if pure_s and nid not in has_ne and cnt_c is not None and (sv := const_s.get(id(s_nd))) is not None and (cnt_c <= 0 or not sv or len(sv) * cnt_c <= 4096): is_c[nid], const_s[nid], truth_v[nid] = "s", (r := _rep_seq(sv, cnt_c)), bool(r); mix_n.add(nid); absorbed.add(id(s_nd))
                elif pure_s and nid not in has_ne and cnt_c is not None and (bv := const_b.get(id(s_nd))) is not None and (cnt_c <= 0 or not bv or len(bv) * cnt_c <= 4096): is_c[nid], const_b[nid], truth_v[nid] = "b", (rb := _rep_seq(bv, cnt_c)), bool(rb); mix_n.add(nid); absorbed.add(id(s_nd))
                else: mult_op.add(nid); mix_n.add(nid); (absorbed.add(lid) if lr_m else None); (absorbed.add(rid) if rl_m else None); ((is_c.__setitem__(nid, ct), (truth_v.__setitem__(nid, bool(truth_v[id(s_nd)] and cnt_c > 0)) if (cnt_c is not None and id(s_nd) in truth_v) else None)) if (pure_s and (ct := is_c.get(id(s_nd)))) else None)
        elif _isa(nd, _NE): _copy_meta(nid, id(nd.value)); ((mix_n.add(nid), absorbed.add(id(nd.value))) if (is_c.get(id(nd.value)) or id(nd.value) in mix_n) else None); (num_n.add(nid) if id(nd.value) in num_n else None); ((int_n.add(nid), int_max.__setitem__(nid, int_max.get(id(nd.value), 0))) if id(nd.value) in int_n else None); (tup_n.add(nid) if id(nd.value) in tup_n else None)
        elif _isa(nd, (_I, _BO)):
            if _isa(nd, _I): tv = truth_v.get(id(nd.test)); chs, force_tv = ([nd.body] if tv is True else ([nd.orelse] if tv is False else [nd.body, nd.orelse])), None
            else:
                chs, is_and, n_vs, saw_unk, force_tv = [], _isa(nd.op, ast.And), len(nd.values), False, None
                for vi, v in enumerate(nd.values):
                    if ((tv := truth_v.get(id(v))) is False and is_and) or (tv is True and not is_and): chs.append(v); force_tv = tv; break
                    if (is_and and tv is True) or ((not is_and) and tv is False): (chs.append(v) if vi == n_vs - 1 else None)
                    elif is_c.get(id(v)) or id(v) in mix_n or id(v) in num_n or id(v) in tup_n: chs.append(v)
                    elif not saw_unk: saw_unk = True; chs.append(v)
            ch_map[nid] = chs; absorbed.update(id(c) for c in chs); max_len[nid] = max((max_len.get(id(c), 0) for c in chs), default=0); (num_n.add(nid) if any(id(c) in num_n for c in chs) else None); ((int_n.add(nid), int_max.__setitem__(nid, max((int_max.get(id(c), 0) for c in chs), default=0))) if any(id(c) in int_n for c in chs) else None); (tup_n.add(nid) if any(id(c) in tup_n for c in chs) else None)
            if len(chs) == 1: _copy_meta(nid, id(chs[0])); (mix_n.add(nid) if id(chs[0]) in mix_n else None); ((const_n.__setitem__(nid, const_n[id(chs[0])])) if (nid not in has_ne and id(chs[0]) in const_n) else None); ((const_s.pop(nid, None), const_b.pop(nid, None)) if nid in has_ne else None)
            elif chs: (is_c.__setitem__(nid, is_c[id(chs[0])]) if all(is_c.get(id(c)) == is_c.get(id(chs[0])) and is_c.get(id(c)) for c in chs) else None); (truth_v.__setitem__(nid, force_tv if force_tv is not None else truth_v[id(chs[0])]) if (force_tv is not None or all(id(c) in truth_v and truth_v[id(c)] == truth_v[id(chs[0])] for c in chs)) else None); (mix_n.add(nid) if any(is_c.get(id(c)) or id(c) in mix_n for c in chs) else None)
    _span_iv = lambda nd: (((r0, r1) if not diff_ln else (_sc.phys_pos_to_sp(text, r0, getattr(nd, "col_offset", 0), phys_lines=phys_lines, idx=idx, bcache=bcache), (_sc.phys_pos_to_sp(text, r1, ec, phys_lines=phys_lines, idx=idx, bcache=bcache, is_end=True) if (ec := getattr(nd, "end_col_offset", None)) is not None else _sc.phys_to_sp_bounds(text, r1, r1, idx=idx)[1]))) if ((r0 := line_base + nd.lineno) or True) and ((r1 := line_base + (getattr(nd, "end_lineno", None) or nd.lineno)) or True) else (1, 1))
    _slc = lambda r, a, b: phys_lines[r][a:b] if phys_lines[r].isascii() else (bcache[r] if r in bcache else bcache.setdefault(r, phys_lines[r].encode("utf-8")))[a:b].decode("utf-8", errors="replace")
    _nsrc = lambda nd: _slc(r0, nd.col_offset, getattr(nd, "end_col_offset", None)) if (r0 := min(nd.lineno - 1, n_pl - 1)) == (r1 := min((getattr(nd, "end_lineno", None) or nd.lineno) - 1, n_pl - 1)) else (_slc(r0, nd.col_offset, None) + "".join(phys_lines[r0 + 1 : r1]) + _slc(r1, None, getattr(nd, "end_col_offset", None)))
    def _cparts(nd: ast.Constant) -> tuple[list[str], bool]:
        val, seg = (nd.value.decode("latin-1") if _isa(nd.value, bytes) else nd.value), _nsrc(nd)
        try: return (ps, True) if (seg.count('"') + seg.count("'") >= 4 and not (seg[:3] in ('"""', "'''") and seg.endswith(seg[:3]) and seg.count(seg[:3]) == 2) and len(ps := [_dec_py_str(t.string) for t in tokenize.generate_tokens(io.StringIO(f"(\n{seg}\n)").readline) if t.type == tokenize.STRING]) >= 2) else ([val], ("\\" in seg))
        except (tokenize.TokenError, IndentationError, ValueError): return [val], True
    def _btv(e: ast.AST, env: dict[str, bool], d: int = 0) -> bool | None:
        if (tv := truth_v.get(id(e))) is not None or not env or d > 12: return tv
        if (ck := _cond_key(e)) is not None and ck[0] in env: return env[ck[0]] == ck[1]
        if _isa(e, _U) and _isa(e.op, ast.Not): return (not t) if (t := _btv(e.operand, env, d + 1)) is not None else None
        if _isa(e, _I): return _btv(e.body, env, d + 1) if (t := _btv(e.test, env, d + 1)) is True else (_btv(e.orelse, env, d + 1) if t is False else None)
        if not _isa(e, _BO): return None
        ia, sn = _isa(e.op, ast.And), False
        for v in e.values:
            if ((t := _btv(v, env, d + 1)) is False and ia) or (t is True and not ia): return t
            sn = sn or (t is None)
        return None if sn else ia
    def _apply_ne(e: ast.AST, ev: dict[str, bool]) -> None:
        if id(e) not in has_ne: return
        st_: list[Any] = [e]
        while st_:
            if _isa(x := st_.pop(), tuple): (_env_set(ev, x[0], tv_) if (tv_ := _btv(x[1], ev)) is not None else ev.pop(x[0], None)); continue
            if id(x) not in has_ne: continue
            if _isa(x, _NE): (st_.append((x.target.id, x.value)) if _isa(x.target, _N) else None); st_.append(x.value)
            elif _isa(x, (_B, _U, _JS, _T, _L, _FV)): st_.extend((x.right, x.left) if _isa(x, _B) else ((x.operand,) if _isa(x, _U) else (([x.format_spec, x.value] if x.format_spec else [x.value]) if _isa(x, _FV) else reversed(x.values if _isa(x, _JS) else x.elts))))
            elif _isa(x, _I) and (bt := _btv(x.test, ev)) is not None: st_.extend((x.body if bt else x.orelse, x.test))
            else: ev.clear(); return
    _bo_ck, _cp_fst, _ok_m = (lambda e: _cond_key(e) or ((_cond_key(e.values[0]) if (_isa(e, _BO) and _isa(e.op, ast.And) and len(e.values) == 2 and truth_v.get(id(e.values[1])) is True) else None))), (lambda fs_: [(list(r), list(c), list(ns), e, rt, l, s, sc_) for r, c, ns, e, rt, l, s, sc_ in fs_]), (lambda v, ij: (id(v) in num_n or id(v) in const_n) if ij == 2 else (bool(is_c.get(id(v))) or id(v) in mix_n or (ij == 3 and (id(v) in const_n or id(v) in num_n))))
    def _runs(root: ast.AST, init_env: dict[str, bool] | None = None, mode: int = 0) -> tuple[list[tuple[list[tuple[list[Any], list[ast.AST], bool, str]], bool, dict[str, bool], bool]], bool, list[str]]:
        bud, tsamps, steps = [1], [], 0
        _add_ts = lambda s: tsamps.append(s[:512]) if (s and len(tsamps) < 16) else None
        out_br, active, n_sp, trunc = [], [([(root, mode)], [], [], [], False, "", False, False, False, dict(init_env) if init_env else {}, [])], 1, False
        while active:
            st, runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut, env, f_st = active.pop(0); yielded = False
            def _cut(err: bool = True) -> None: nonlocal chunks, nds, esc, rct, saw_cut; (runs.append((chunks, nds, esc, rct)) if chunks else None); chunks, nds, esc, rct, saw_cut = [], [], False, "", (saw_cut or err)
            def _rst_f() -> None: nonlocal runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut; runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut = [], [], [], False, "", False, False, False
            def _pop_f() -> None: nonlocal runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut; runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut = f_st.pop()
            def _push_f() -> None: f_st.append((runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut)); _rst_f()
            def _fork(items: list[tuple[Any, dict[str, bool]]], ij: int) -> bool:
                nonlocal env, n_sp, trunc
                if len(items) == 1 or n_sp >= 32 or bud[0] >= 64: trunc = trunc or len(items) > 1; env = items[0][1]; st.append((items[0][0], ij)); return False
                active.append(([*st, (items[0][0], ij)], runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut, items[0][1], f_st)); [(active.append(([*st, (it_, ij)], list(runs), list(chunks), list(nds), esc, rct, lead_ok, saw_any, saw_cut, dict(ev_), _cp_fst(f_st))), (n_sp := n_sp + 1), bud.__setitem__(0, bud[0] + 1)) if (n_sp < 32 and bud[0] < 64) else (trunc := True) for it_, ev_ in items[1:]]; return True
            _fmt_one, _opfx, _sr_of = (lambda rv, sp_s, cv_, is_ni: ((_sc._fmt_val(rv[: cs[2]], sp_s, cv_) if ((cs := (_sc._fmt_spec_check(sp_s, True) if cv_ in (-1, 115) else (0, 0, None)))[0] == 1 and cs[2] is not None) else (None, True)) if ((not is_ni) and len(rv) > 4096) else _sc._fmt_val(rv, sp_s, cv_))), (lambda: "".join(_safe_samp(x) for x in f_st[-1][1][-4:])[-64:] if f_st else ""), (lambda: ([r for r in runs if r[3] in ("s", "b")] + ([(chunks, nds, esc, rct)] if (chunks and rct in ("s", "b")) else []), lead_ok and bool((runs and runs[0][3] in ("s", "b")) or (not runs and chunks and rct in ("s", "b")))))
            def _glue(rs_: list[Any], lk_: bool) -> None:
                nonlocal chunks, nds, esc, rct, lead_ok, saw_any
                if rs_ and lk_ and (not rct or rct == rs_[0][3]): ch0, ns0, es0, ct0 = rs_[0]; lead_ok, saw_any, rct, esc = lead_ok or (not saw_any), True, ct0, esc or es0; chunks.extend(ch0); nds.extend(ns0); _cut(); runs.extend(rs_[1:])
                else: _cut(); runs.extend(rs_)
            def _tr_smp(smp: str, opfx: str) -> None: nonlocal trunc; trunc = True; _add_ts(smp); (_add_ts(opfx + smp[:256]) if opfx else None)
            def _apply_prec(in_r_: list[Any], in_c_: list[Any], in_ns_: list[ast.AST], in_es_: bool, ct_i: str, in_lk_: bool, sp_s: str, cv_: int, opfx_: str) -> tuple[list[Any], bool]:
                if not _isa(sp_s, str) or cv_ not in (-1, 115) or (cs_p := _sc._fmt_spec_check(sp_s, True))[0] != 1 or (p := cs_p[2]) == 0 or not (all_s := [r for r in in_r_ if r[3] == "s"] + ([(in_c_, in_ns_, in_es_, "s")] if (in_c_ and ct_i == "s") else [])): return [], False
                if (lead_s := in_lk_ and bool((in_r_ and in_r_[0][3] == "s") or (not in_r_ and in_c_ and ct_i == "s"))) and p is None: return all_s, True
                if p is None: return all_s, False
                out_r = []
                for ki, (ch_, ns_, es_, _) in enumerate(all_s):
                    js_ = "".join(ch_)
                    if ki == 0 and lead_s and len(js_) >= p: fs_, tr_f = _fmt_one(js_[:p], sp_s, cv_, False); (_tr_smp(js_[:p], opfx_) if tr_f else None); (out_r.append(([fs_], ns_, es_ or len(ch_) >= 2, "s")) if fs_ is not None else None); break
                    if st_ := js_[:p]: out_r.append(([st_], ns_, es_ or len(ch_) >= 2, "s"))
                return out_r, lead_s and bool(out_r)
            while st:
                if (steps := steps + 1) > 65536: trunc = True; break
                cur, ij = st.pop()
                if cur is None: (_cut() if rct == "b" else None)
                elif _isa(cur, tuple) and cur[0] == "BIND": tv_b = _btv(cur[2], env) if _isa(cur[2], ast.AST) else cur[2]; (_env_set(env, cur[1], tv_b) if tv_b is not None else env.pop(cur[1], None))
                elif _isa(cur, tuple) and cur[0] == "n": (_cut() if rct else None); lead_ok, saw_any, rct = (not saw_any), True, "n"; chunks.append(cur[1]); nds.append(cur[2])
                elif _isa(cur, tuple) and cur[0] == "BIN_R":
                    _, op_, r_nd, fnd, op_m = cur; is_n_l = (rct == "n" and len(chunks) == 1); ok_l = lead_ok and not saw_cut and not runs and ((rct == "n" and is_n_l) or (op_m == 3 and rct in ("s", "b")))
                    if ok_l: lv, lct, l_pt = (chunks[0] if is_n_l else "".join(chunks)), rct, None
                    else: l_pt = _sr_of(); [_add_ts("".join(_safe_samp(x) for x in c)) for c, _, _, _ in runs]; (_add_ts("".join(_safe_samp(x) for x in chunks)) if (chunks and rct == "s") else None); lv, lct = None, ""
                    _rst_f(); st.extend(((("BIN_E", op_, lv, lct, l_pt, fnd), ij), (r_nd, op_m)))
                elif _isa(cur, tuple) and cur[0] == "BIN_E":
                    _, op_, lv, lct, l_pt, fnd = cur; is_n_r = (rct == "n" and len(chunks) == 1); ok_r = lead_ok and not saw_cut and not runs and ((rct == "n" and is_n_r) or (ij != 2 and rct in ("s", "b"))); rv, rct_r = (chunks[0] if (ok_r and is_n_r) else ("".join(chunks) if ok_r else None)), rct
                    (r_sr, r_lk), opfx = _sr_of(), _opfx(); _pop_f()
                    if l_pt is None and ok_r:
                        if lct == "n" and rct_r == "n": nv_, ov_ = _num_bin(op_, lv, rv) if ij in (2, 3) else (None, False); (_tr_smp(_safe_samp(lv), opfx) if ov_ else None); (st.append((("n", nv_, fnd), ij)) if nv_ is not None else (_cut(), (saw_any := True)))
                        elif _isa(op_, ast.Add) and lct == rct_r and lct in ("s", "b"): (st.append(((lct, [lv + rv], fnd, True), ij)) if len(lv) + len(rv) <= 4096 else (_tr_smp((lv + rv)[:512], opfx), _cut(), (saw_any := True)))
                        elif _isa(op_, ast.Mult) and ((lct in ("s", "b") and rct_r == "n" and _isa(rv, int)) or (lct == "n" and _isa(lv, int) and rct_r in ("s", "b"))): sct, sv, iv = (lct, lv, rv) if lct in ("s", "b") else (rct_r, rv, lv); (st.append(((sct, [_rep_seq(sv, iv)], fnd, True), ij)) if (iv <= 0 or not sv or len(sv) * iv <= 4096) else (_tr_smp(_rep_s(sv, iv), opfx), _cut(), (saw_any := True)))
                        else: _cut(); saw_any = True
                    else:
                        if ij != 2:
                            [_add_ts("".join(_safe_samp(x) for x in c)) for c, _, _, _ in r_sr]; sup_l, sup_r = (_isa(op_, ast.Mult) and ok_r and rct_r == "n" and _isa(rv, int) and rv <= 0), (_isa(op_, ast.Mult) and l_pt is None and lct == "n" and _isa(lv, int) and lv <= 0); l_rs, l_lk_ = (([([lv], [fnd], True, lct)], True) if (l_pt is None and lct in ("s", "b") and lv) else (l_pt if l_pt is not None else ([], False)))
                            _glue(l_rs, l_lk_) if (not sup_l and l_rs) else _cut(); (_glue(r_sr, r_lk) if (l_pt is None and lct == "n") else runs.extend(r_sr)) if (not sup_r and r_sr) else None
                        else: _cut()
                        saw_any = True
                elif _isa(cur, tuple) and cur[0] == "FMT_SP":
                    _, raw_v, is_n_in, cv_, fnd, in_pt = cur; sp_s, opfx = ("".join(chunks) if (lead_ok and not saw_cut and not runs and rct == "s") else None), _opfx(); _pop_f()
                    if sp_s is not None and in_pt is None: fs_, tr_f = _fmt_one(raw_v, sp_s, cv_, is_n_in); (_tr_smp(_safe_samp(raw_v), opfx) if tr_f else None); (st.append((("s", [fs_], fnd, True), 1)) if fs_ is not None else (_cut(), (saw_any := True)))
                    elif sp_s is not None: _glue(*_apply_prec(*in_pt, sp_s, cv_, opfx)); saw_any = True
                    else: _cut(); saw_any = True
                elif _isa(cur, tuple) and cur[0] in ("END_FMT", "END_UN"):
                    tag, arg, fnd = cur; is_n_in = (rct == "n" and len(chunks) == 1); raw_v = chunks[0] if is_n_in else "".join(chunks); ok_s, ct_in = (lead_ok and not saw_cut and not runs and ((rct in ("s", "n")) if tag == "END_FMT" else (rct == "n" and is_n_in))), rct; in_r, in_c, in_ns, in_es, in_lk, opfx = runs, chunks, nds, esc, lead_ok, _opfx()
                    if tag == "END_FMT" and _isa(arg[0], ast.AST): ([_add_ts("".join(_safe_samp(x) for x in c)) for c, _, _, _ in in_r], (_add_ts(raw_v) if (in_c and ct_in == "s" and _isa(raw_v, str)) else None)) if not ok_s else None; _rst_f(); st.extend(((("FMT_SP", raw_v, is_n_in, arg[1], fnd, None if ok_s else (in_r, in_c, in_ns, in_es, ct_in, in_lk)), 1), (arg[0], 1))); continue
                    _pop_f()
                    if not ok_s: ([_add_ts("".join(_safe_samp(x) for x in c)) for c, _, _, _ in in_r], (_add_ts(raw_v) if (in_c and ct_in == "s" and _isa(raw_v, str)) else None), _glue(*_apply_prec(in_r, in_c, in_ns, in_es, ct_in, in_lk, arg[0], arg[1], opfx))) if tag == "END_FMT" else _cut(); saw_any = True
                    elif tag == "END_UN": (_cut() if rct else None); lead_ok, saw_any, rct = (not saw_any), True, "n"; chunks.append(-raw_v if arg else +raw_v); nds.append(fnd)
                    else: fs_, tr_f = _fmt_one(raw_v, arg[0], arg[1], is_n_in); (_tr_smp(_safe_samp(raw_v), opfx) if tr_f else None); (st.append((("s", [fs_], fnd, True), 1)) if fs_ is not None else (_cut(), (saw_any := True)))
                elif ij in (2, 3) and id(cur) in const_n and id(cur) not in has_ne: (_cut() if rct else None); lead_ok, saw_any, rct = (not saw_any), True, "n"; chunks.append(const_n[id(cur)]); nds.append(cur)
                elif ij in (2, 3) and _isa(cur, _U) and _isa(cur.op, (ast.UAdd, ast.USub)) and id(cur) in num_n: _push_f(); st.extend(((("END_UN", _isa(cur.op, ast.USub), cur), ij), (cur.operand, 2)))
                elif ij != 2 and _isa(cur, _B) and _isa(cur.op, ast.Mult) and id(cur) not in has_ne and ((mv := const_s.get(id(cur))) is not None or (mb := const_b.get(id(cur))) is not None): st.append((("s", [mv], cur, True) if mv is not None else ("b", [mb.decode("latin-1")], cur, True), ij))
                elif (ij in (2, 3) and _isa(cur, _B) and _isa(cur.op, _NUM_OPS) and id(cur) in num_n) or (ij != 2 and _isa(cur, _B) and _isa(cur.op, ast.Mult) and id(cur) in mult_op): op_m = 2 if ij == 2 else 3; _push_f(); st.extend(((("BIN_R", cur.op, cur.right, cur, op_m), ij), (cur.left, op_m)))
                elif _isa(cur, tuple) or (ij != 2 and _isa(cur, _C) and _isa(cur.value, (str, bytes))): ct, ch, sn, he = cur if _isa(cur, tuple) else ("s" if _isa(cur.value, str) else "b", (cp := _cparts(cur))[0], cur, cp[1]); (_cut() if (rct and ct != rct) else None); lead_ok, saw_any, rct, esc = lead_ok or ((not saw_any) and not (ij == 1 and ct != "s")), True, ct, esc or he; chunks.extend(ch); nds.append(sn)
                elif ij != 2 and _isa(cur, _B) and _isa(cur.op, ast.Add): st.extend(((cur.right, ij), (cur.left, ij)))
                elif _isa(cur, _NE): (st.append((("BIND", cur.target.id, cur.value), ij)) if _isa(cur.target, _N) else None); (((((_cut() if (rct and ct != rct) else None), nds.append(cur)) if (ij != 2 and (ct := is_c.get(id(cur.value)))) else None), st.append((cur.value, ij))) if _ok_m(cur.value, ij) else (_cut(), (saw_any := True)))
                elif ij != 2 and _isa(cur, _FV) and (fv := fv_val.get(id(cur))) is not None: (_cut() if rct == "b" else None); st.append((("s", [fv], cur, True), 1))
                elif ij != 2 and _isa(cur, _FV) and (fsp := fv_sp.get(id(cur))) is not None: (_cut() if rct == "b" else None); _push_f(); st.extend(((("END_FMT", fsp, cur), 1), (cur.value, 3)))
                elif ij != 2 and _fv_go(cur): (_cut() if rct == "b" else None); st.extend(((None, 1), (cur.value, 1)))
                elif ij != 2 and _isa(cur, _JS): jk = (cur.lineno, cur.col_offset, getattr(cur, "end_lineno", cur.lineno) or cur.lineno, getattr(cur, "end_col_offset", -1) or -1); he = jhe[jk] if jk in jhe else jhe.setdefault(jk, ("\\" in (seg := _nsrc(cur))) or (seg.count('"') + seg.count("'") >= 4)); st.extend((("s", [v.value], v, he), 1) if (_isa(v, _C) and _isa(v.value, str)) else (v, 1) for v in reversed(cur.values))
                elif _isa(cur, _BO):
                    chs_b, ia, n_vs, su, cenv = [], _isa(cur.op, ast.And), len(cur.values), False, dict(env)
                    for vi, v in enumerate(cur.values):
                        if ((tv := _btv(v, cenv)) is False and ia) or (tv is True and not ia): (chs_b.append((v, dict(cenv))) if len(chs_b) < 33 else (trunc := True)); break
                        if (ia and tv is True) or ((not ia) and tv is False): ((chs_b.append((v, dict(cenv))) if len(chs_b) < 33 else (trunc := True)) if vi == n_vs - 1 else _apply_ne(v, cenv))
                        else: ck_v, is_k = (_bo_ck(v) if vi < n_vs - 1 else None), _ok_m(v, ij); (((su := su or (not is_k)), (chs_b.append((v, _env_with(cenv, ck_v[0], not ck_v[1] if ia else ck_v[1]) if (ck_v and ck_v[0] not in cenv) else dict(cenv))) if len(chs_b) < 33 else (trunc := True))) if (is_k or not su) else None); (_apply_ne(v, cenv) if id(v) in has_ne else (_env_set(cenv, ck_v[0], ck_v[1] if ia else not ck_v[1]) if (ck_v and ck_v[0] not in cenv) else None))
                    (chs_b.sort(key=lambda c: 0 if _ok_m(c[0], ij) else 1) if len(chs_b) > 1 else None)
                    if not chs_b: _cut(); saw_any = True
                    elif _fork(chs_b, ij): yielded = True; break
                elif (chs := ch_map.get(id(cur))) is not None:
                    if not chs: _cut(); saw_any = True
                    elif _isa(cur, _I) and (bt := _btv(cur.test, env)) is not None: _apply_ne(cur.test, env); st.append((cur.body if bt else cur.orelse, ij))
                    elif _isa(cur, _I) and len(chs) == 2 and (ck := _bo_ck(cur.test)) is not None:
                        nm, ps_, fl = ck[0], ck[1], (ij != 2 and (bs_ := const_s.get(id(cur.body))) is not None and bool(bs_) and (not _sc._B64_RE.fullmatch(bs_)) and (os_ := const_s.get(id(cur.orelse))) is not None and (not os_ or bool(_sc._B64_RE.fullmatch(os_))))
                        if n_sp >= 32 or bud[0] >= 64: trunc = True; _env_set(env, nm, (not ps_) if fl else ps_); st.append((cur.orelse if fl else cur.body, ij))
                        elif _fork([(cur.orelse, _env_with(env, nm, not ps_)), (cur.body, _env_with(env, nm, ps_))] if fl else [(cur.body, _env_with(env, nm, ps_)), (cur.orelse, _env_with(env, nm, not ps_))], ij): yielded = True; break
                    elif (_apply_ne(cur.test, env) if _isa(cur, _I) else None) or _fork([(ex, env) for ex in chs], ij): yielded = True; break
                else: _apply_ne(cur, env); _cut(); saw_any = True
            if not yielded: _cut(False); out_br.append((runs, lead_ok, env, lead_ok and (not saw_cut) and len(runs) == 1))
        return out_br, trunc, tsamps
    _nd_lits, _nfa_hit = (lambda nd: tr_c[id(nd)] if id(nd) in tr_c else tr_c.setdefault(id(nd), [c.value.decode("latin-1") if _isa(c.value, bytes) else c.value for c in ast.walk(nd) if _isa(c, _C) and _isa(c.value, (str, bytes))])), (lambda nd, md: nfa_c[k] if (k := (id(nd), md)) in nfa_c else nfa_c.setdefault(k, _sc._ast_may_match_anchor(nd, md, _nd_lits(nd))))
    def _trunc_hit(nd: ast.AST, auth: bool, brs: list[Any] | None = None, ts: list[str] | None = None) -> bool:
        if not redact_trunc: return False
        ls, bs0 = _nd_lits(nd), ["".join(ch) for rs, _, _, _ in (brs or ()) for ch, _, _, ct in rs if ct in ("s", "b")] + list(ts or ()); bs = [*bs0, *(_sc._unquote_mapped(s)[0] for s in bs0 if "%" in s)]
        return (any("bearer" in s.lower() or "%" in s for s in bs) or _nfa_hit(nd, "auth")) if auth else (max_len.get(id(nd), 4096) >= 19 and (any(_sc._TRUNC_ANCHOR_RE.search(s) for s in bs) or _nfa_hit(nd, "main")) and not (is_test and any(_sc._PREFIX_PH_RE.search(s) or _sc._UNANCHORED_PH_RE.search(s) for s in (*ls, *bs))))
    for nd in order:
        if id(nd) not in absorbed and (is_c.get(id(nd)) or id(nd) in mix_n): brs, tr, ts = _runs(nd); [[hit_ivs.add(_span_iv(s)) for s in nds] for rs, _, _, _ in brs for ch, nds, he, ct in rs if ct in ("s", "b") and (len(ch) >= 2 or he) and _sc._buf_has_secret(ch, is_test=is_test)]; (hit_ivs.add(_span_iv(nd)) if (tr and _trunc_hit(nd, False, brs, ts)) else None)
    _unp.scan_auth_assigns(order, {"is_c": is_c, "mix_n": mix_n, "tup_n": tup_n, "ch_map": ch_map, "has_ne": has_ne, "runs": _runs, "btv": _btv, "apply_ne": _apply_ne, "bo_ck": _bo_ck, "trunc_hit": _trunc_hit, "nfa_hit": _nfa_hit, "span_iv": _span_iv, "hit_ivs": hit_ivs, "is_test": is_test, "redact_trunc": redact_trunc}); return _sc._expand_ivs(list(hit_ivs))
def _diag_line_has_secret(body: str, *, is_test: bool, redact_trunc: bool = True) -> bool:
    b0, ts = body.rstrip("\r\n"), []
    try: ts = [t for t in tokenize.generate_tokens(io.StringIO(b0).readline) if t.type not in _SKIP_TK]
    except (tokenize.TokenError, IndentationError, ValueError): pass
    ends_c, (pre, suf) = bool(ts and ts[-1].type == tokenize.OP and ts[-1].string == ":"), _DIAG_WRAP.get(ts[0].string if (ts and ts[0].type == tokenize.NAME) else "", ("", "\n    pass\n")); return res if (res := next((bool(bh) for c in ([b0, pre + b0 + suf] if ends_c else [b0]) if (bh := _ast_secret_lines(c, _sc._line_starts(c), *_sc._phys_split(c), is_test=is_test, redact_trunc=redact_trunc)) is not None), None)) is not None else bool(_tok_concat_hits([b0], [0], 0, [0], is_test=is_test)[0])
def _ast_recover(phys_lines: list[str], text: str, sp_starts: list[int], phys_starts: list[int], *, is_test: bool, redact_trunc: bool = True) -> set[int]:
    out, n_p, q, seen, bud, ok_hi, bad_s, w_bud = set(), len(phys_lines), [(0, len(phys_lines))], {(0, len(phys_lines))}, 12, -1, set(), 64; _add_bh, _bdel = (lambda lo_, bh_: out.update((_sc.phys_to_sp_bounds(text, lo_ + 1, lo_ + 1, idx=(sp_starts, phys_starts))[0] - 1) + i for i in bh_)), (lambda s: (lambda c: sum(c.count(x) for x in "([{") - sum(c.count(x) for x in ")]}"))(_sc._Q_STRIP_RE.sub("", s)))
    while q and bud > 0:
        if (lo := (iv0 := q.pop())[0]) >= (hi := iv0[1]) or not _sc._has_py_secret_cand(seg := textwrap.dedent("".join(phys_lines[lo:hi]))) or (bud := bud - 1) < 0: continue
        try: ast.parse(seg)
        except SyntaxError as exc: e = max(1, min(int(exc.lineno or 1), hi - lo)); [seen.add(iv) or q.append(iv) for iv in ((lo + e, hi), (lo + e - 1, hi) if e > 1 else (0, 0), (lo, lo + e - 1)) if iv[0] < iv[1] and iv != (lo, hi) and iv not in seen]; continue
        except (ValueError, RecursionError, MemoryError): continue
        if bh := _ast_secret_lines(seg, _sc._line_starts(seg), *_sc._phys_split(seg), is_test=is_test, redact_trunc=redact_trunc): _add_bh(lo, bh)
    for i in range(n_p):
        if i < ok_hi or (w_bud <= 0 and i < n_p - 64): continue
        d, j = _bdel(phys_lines[i]), i + 1
        while j < n_p and j - i < 16 and (d > 0 or phys_lines[j - 1].rstrip("\r\n").endswith("\\")): d += _bdel(phys_lines[j]); j += 1
        if j > i + 1 and _sc._has_py_secret_cand(seg := textwrap.dedent("".join(phys_lines[i:j]))) and seg not in bad_s: ((_add_bh(i, bh), (ok_hi := j)) if (bh := _ast_secret_lines(seg, _sc._line_starts(seg), *_sc._phys_split(seg), is_test=is_test, redact_trunc=redact_trunc)) is not None else (bad_s.add(seg), (w_bud := w_bud - 1)))
    return out
def py_concat_secret_lines(text: str, *, is_test: bool = False, _in_blk: bool = False, redact_trunc: bool = True) -> set[int]:
    if not text or not _sc._has_py_secret_cand(text): return set()
    if (ast_h := _ast_secret_lines(text, sp_starts := _sc._line_starts(text), *(ps_ := _sc._phys_split(text)), is_test=is_test, redact_trunc=redact_trunc)) is not None: return ast_h
    (phys_lines, phys_starts), n_p, hits, cur, blk_lns, blk_ix = ps_, len(ps_[0]), _ast_recover(ps_[0], text, sp_starts, ps_[1], is_test=is_test, redact_trunc=redact_trunc), 0, [], []; suf_q, suf_a, suf_b, suf_bs, rq, ra, rb, rbs = [0] * n_p, [False] * n_p, [False] * n_p, [False] * n_p, 0, False, False, False
    for i in range(n_p - 1, -1, -1): low = phys_lines[i].lower(); rq += phys_lines[i].count('"') + phys_lines[i].count("'"); ra, rb, rbs = ra or ("authorization" in low), rb or ("bearer" in low or "%" in phys_lines[i]), rbs or ("\\" in phys_lines[i] or "*" in phys_lines[i] or ("{" in phys_lines[i] and any(p in low for p in ("f'", 'f"', "fr'", 'fr"')))); suf_q[i], suf_a[i], suf_b[i], suf_bs[i] = rq, ra, rb, rbs
    while cur < n_p and (suf_q[cur] >= 4 or (suf_q[cur] >= 2 and (suf_bs[cur] or (suf_a[cur] and suf_b[cur])))):
        h, err_r, is_ind = _tok_concat_hits(phys_lines, phys_starts, cur, sp_starts, is_test=is_test); hits.update(h)
        if err_r is None: (hits.update(tail_h) if (cur > 0 and (tail_h := _ast_secret_lines("".join(phys_lines[cur:]), sp_starts, phys_lines[cur:], phys_starts, line_base=cur, is_test=is_test, redact_trunc=redact_trunc)) is not None) else None); break
        cur += max(1, (err_r - 1) if is_ind else err_r)
    def _flush_blk() -> None:
        if len(blk_lns) >= 2 and _sc._has_py_secret_cand(bt := textwrap.dedent("\n".join(blk_lns) + "\n")): bh = py_concat_secret_lines(bt, is_test=is_test, _in_blk=True, redact_trunc=redact_trunc) or ({i - pre.count("\n") for i in (_ast_secret_lines(wb, _sc._line_starts(wb), *_sc._phys_split(wb), is_test=is_test, redact_trunc=redact_trunc) or set())} if ((kw := bt.lstrip().split(None, 1)[0].rstrip(":")) in _DIAG_WRAP and (pre := _DIAG_WRAP[kw][0]) is not None and (suf := _DIAG_WRAP[kw][1]) is not None and (wb := pre + bt + suf)) else set()); hits.update(blk_ix[i - 1] for i in bh if 1 <= i <= len(blk_ix))
        blk_lns.clear(); blk_ix.clear()
    for idx, ln in enumerate(text.splitlines(), 1):
        if m := (None if _in_blk else _PYTEST_DIAG_RE.match(ln)): mk = _DIAG_MK_RE.match(ln); blk_lns.append((" " * mk.end() + ln[mk.end() :]) if mk else ln[m.end() :]); blk_ix.append(idx)
        elif blk_lns: _flush_blk()
        if idx not in hits and _sc._has_py_secret_cand(ln) and _diag_line_has_secret((ln[m.end() :] if m else ln).lstrip(), is_test=is_test, redact_trunc=redact_trunc): hits.add(idx)
    return (_flush_blk() or hits) if blk_lns else hits
