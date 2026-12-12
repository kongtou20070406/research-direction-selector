"""Python AST & tokenize concatenated secret scanner (stdlib only; companion to rds_repo_scrub)."""
from __future__ import annotations
import ast, bisect, io, keyword, re, sys, textwrap, tokenize  # noqa: E401
from pathlib import Path; sys.dont_write_bytecode = True  # noqa: E401, E702
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_scrub as _sc  # noqa: E402
_FS_START, _FS_MID, _FS_END = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_MIDDLE", -1), getattr(tokenize, "FSTRING_END", -1)
_PYTEST_DIAG_RE, _DIAG_MK_RE, _SKIP_TK = re.compile(r"^[ \t]*(?:E[ \t]+(?:>[ \t]+)?|>{1,3}[ \t]+|\.{3}[ \t]+)"), re.compile(r"^[ \t]*(?:E(?:[ \t]+>)?|>{1,3}|\.{3})(?=[ \t])"), frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING, tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT})
_DIAG_WRAP, _STR_FMT_RE, _NUM_FMT_RE, _Q_STRIP_RE, _TRUNC_ANCHOR_RE = {"match": ("", "\n    case _: pass\n"), "case": ("match 0:\n    ", "\n        pass\n"), "elif": ("if 0: pass\n", "\n    pass\n"), "else": ("if 0: pass\n", "\n    pass\n"), "except": ("try: pass\n", "\n    pass\n"), "finally": ("try: pass\n", "\n    pass\n")}, re.compile(r"^(?:.?[<>^])?0?(\d*)(?:\.(\d+))?s?$"), re.compile(r"^(?:.?[<>^=])?[+\- ]?#?0?(\d*)[,_]?(?:\.(\d+))?[bcdeEfFgGnosxX%]?$"), re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''), re.compile(r"(?:^|[^A-Za-z0-9])(?:(?i:Authorization|Bearer)|sk-|hf_|gh[pous]_|github_pat_|glpat-|xox[baprs]-|AIza|AKIA)")
def _dec_fmid(mid: str, q: str, is_raw: bool) -> str:
    try: return mid if (is_raw or "\\" not in mid) else (v if isinstance((v := ast.literal_eval(q + mid + q)), str) else mid)
    except (SyntaxError, ValueError): return mid
def _dec_py_str(tok_s: str) -> str:
    try: v = ast.literal_eval(tok_s); return v.decode("latin-1") if isinstance(v, bytes) else (v if isinstance(v, str) else "")
    except (SyntaxError, ValueError):
        try:
            if isinstance((nd := ast.parse(tok_s, mode="eval").body), ast.JoinedStr) and all(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in nd.values): return "".join(x.value for x in nd.values)
        except SyntaxError: pass
        return next(((s := tok_s.lstrip("rRfFbBuU"))[len(q) : -len(q)] for q in ('"""', "'''", '"', "'") if len(s := tok_s.lstrip("rRfFbBuU")) >= 2 * len(q) and s.startswith(q) and s.endswith(q)), "")
_env_set, _env_with = (lambda d, k, v: (d.__setitem__(k, v) if (k in d or len(d) < 32) else None)), (lambda ev, k, v: (d := dict(ev), _env_set(d, k, v))[0])
def _fmt_val(v: Any, sp: str, conv: int = -1) -> str | None:
    try: v0 = str(v) if conv == 115 else (repr(v) if conv == 114 else (ascii(v) if conv == 97 else v)); m = (_STR_FMT_RE if isinstance(v0, str) else _NUM_FMT_RE).match(sp); return r if (m and int(m.group(1) or 0) <= 4096 and int(m.group(2) or 0) <= 4096 and len(r := format(v0, sp)) <= 4096) else None
    except (ValueError, TypeError, OverflowError): return None
def _ast_secret_lines(text: str, sp_starts: list[int], phys_lines: list[str], phys_starts: list[int], *, line_base: int = 0, is_test: bool, redact_trunc: bool = True) -> set[int] | None:
    try: tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError): return None
    idx, hit_ivs, is_c, const_s, const_b, const_n, int_n, int_max, truth_v, fv_val, fv_sp, mult_op, max_len, ch_map, mix_n, absorbed, has_ne, order, stk, n_pl, chk_a, ak_c, tr_c, sub_c, sub_done, bcache, jhe, flat_v, eq_c, diff_ln = (sp_starts, phys_starts), set(), {}, {}, {}, {}, set(), {}, {}, {}, {}, {}, {}, {}, set(), set(), set(), [], [(tree, False)], len(phys_lines), {}, {}, {}, {}, set(), {}, {}, {}, {}, (len(sp_starts) != len(phys_starts))
    while stk: nd, seen = stk.pop(); (order.append(nd) if seen else (stk.append((nd, True)), stk.extend((ch, False) for ch in ast.iter_child_nodes(nd) if not (isinstance(nd, ast.JoinedStr) and isinstance(ch, ast.Constant)))))
    def _fv_eval(nd: ast.AST) -> tuple[bool, str | None, Any]:
        if not isinstance(nd, ast.FormattedValue) or nd.conversion not in (-1, 115, 114, 97): return False, None, None
        ne, vid, sp_n = (id(nd) in has_ne), id(nd.value), nd.format_spec; is_num = vid in const_n or vid in int_n
        if not is_num and nd.conversion not in (-1, 115): return False, None, None
        vm, val = (True if is_num else (is_c.get(vid) == "s" or vid in mix_n)), (const_n[vid] if vid in const_n else const_s.get(vid))
        if sp_n is None: return ((True, r, None) if ((not ne) and vid in const_n and (r := _fmt_val(val, "", nd.conversion)) is not None) else (True, None, ("", nd.conversion, True))) if is_num else (True, (None if ne else val), None)
        if (sp := const_s.get(id(sp_n))) is None: return (True, None, (sp_n, nd.conversion, is_num)) if (vm and (is_c.get(id(sp_n)) == "s" or id(sp_n) in mix_n)) else (False, None, None)
        return (False, None, None) if (not (m := (_STR_FMT_RE if (not is_num or nd.conversion in (115, 114, 97)) else _NUM_FMT_RE).match(sp)) or int(m.group(1) or 0) > 4096 or int(m.group(2) or 0) > 4096) else ((True, (None if ne else val), None) if (not is_num and int(m.group(1) or 0) == 0 and m.group(2) is None) else (((True, None, (sp, nd.conversion, is_num)) if vm else (False, None, None)) if (val is None or ne) else ((True, r, None) if (r := _fmt_val(val, sp, nd.conversion)) is not None else (False, None, None))))
    _fv_ok, _fv_go, _cond_key = (lambda nd: _fv_eval(nd)[0]), (lambda nd: _fv_eval(nd)[0] and (bool(is_c.get(id(nd.value))) or id(nd.value) in mix_n or id(nd.value) in const_n or id(nd.value) in int_n)), (lambda e: (e.id, True) if isinstance(e, ast.Name) else ((e.operand.id, False) if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not) and isinstance(e.operand, ast.Name) else None))
    _copy_meta = lambda d, s: (is_c.__setitem__(d, is_c[s]) if s in is_c else None, const_s.__setitem__(d, const_s[s]) if s in const_s else None, const_b.__setitem__(d, const_b[s]) if s in const_b else None, truth_v.__setitem__(d, truth_v[s]) if s in truth_v else None, max_len.__setitem__(d, max_len[s]) if s in max_len else None)
    for nd in order:
        nid = id(nd)
        if isinstance(nd, ast.NamedExpr) or any(id(c) in has_ne for c in ast.iter_child_nodes(nd)): has_ne.add(nid)
        if isinstance(nd, ast.Constant): truth_v[nid] = bool(nd.value); ((is_c.__setitem__(nid, "s" if isinstance(nd.value, str) else "b"), max_len.__setitem__(nid, min(4096, len(nd.value))), ((const_s if isinstance(nd.value, str) else const_b).__setitem__(nid, nd.value) if len(nd.value) <= 4096 else None)) if isinstance(nd.value, (str, bytes)) else ((const_n.__setitem__(nid, nd.value), ((int_n.add(nid), int_max.__setitem__(nid, max(0, int(nd.value)))) if isinstance(nd.value, int) and -4096 <= nd.value <= 4096 else None)) if isinstance(nd.value, (int, float)) else None))
        elif isinstance(nd, (ast.Tuple, ast.List)): truth_v[nid] = bool(nd.elts)
        elif isinstance(nd, ast.UnaryOp) and isinstance(nd.op, ast.Not) and id(nd.operand) in truth_v: truth_v[nid] = not truth_v[id(nd.operand)]
        elif isinstance(nd, ast.UnaryOp) and isinstance(nd.op, (ast.UAdd, ast.USub)) and id(nd.operand) in const_n: nv_ = (-const_n[id(nd.operand)] if isinstance(nd.op, ast.USub) else +const_n[id(nd.operand)]); const_n[nid], truth_v[nid] = nv_, bool(nv_); ((int_n.add(nid), int_max.__setitem__(nid, max(0, int(nv_)))) if isinstance(nv_, int) and -4096 <= nv_ <= 4096 else None)
        elif isinstance(nd, ast.FormattedValue) and (fe := _fv_eval(nd))[0] and (bool(is_c.get(id(nd.value))) or id(nd.value) in mix_n or id(nd.value) in const_n or id(nd.value) in int_n):
            absorbed.add(id(nd.value)); ml_v = max_len.get(id(nd.value), 0); max_len[nid] = len(fe[1]) if fe[1] is not None else (ml_v if fe[2] is None else (4096 if isinstance(fe[2][0], ast.AST) else (min(4096, max(int(fm.group(1) or 0) if (fm := _NUM_FMT_RE.match(fe[2][0])) else 0, 24)) if fe[2][2] else (min(4096, max(int(fm.group(1) or 0), min(ml_v, int(fm.group(2))) if fm.group(2) is not None else ml_v)) if (fm := _STR_FMT_RE.match(fe[2][0])) else ml_v))))
            ((is_c.__setitem__(nid, "s"), const_s.__setitem__(nid, fe[1]), truth_v.__setitem__(nid, bool(fe[1])), fv_val.__setitem__(nid, fe[1])) if fe[1] is not None else ((fv_sp.__setitem__(nid, fe[2]), mix_n.add(nid), (is_c.__setitem__(nid, "s") if (is_c.get(id(nd.value)) == "s" or fe[2][2]) else None), (absorbed.add(id(nd.format_spec)) if isinstance(fe[2][0], ast.AST) else None)) if fe[2] is not None else ((_copy_meta(nid, id(nd.value)), (const_s.pop(nid, None) if nid in has_ne else None)) if is_c.get(id(nd.value)) == "s" else None)))
        elif isinstance(nd, ast.JoinedStr):
            mix_n.add(nid); absorbed.update(id(v) for v in nd.values if _fv_ok(v)); max_len[nid] = min(4096, sum(len(v.value) if (isinstance(v, ast.Constant) and isinstance(v.value, str)) else max_len.get(id(v), 0) for v in nd.values))
            if all((isinstance(v, ast.Constant) and isinstance(v.value, str)) or (isinstance(v, ast.FormattedValue) and is_c.get(id(v)) == "s") for v in nd.values): is_c[nid], ps = "s", [v.value if isinstance(v, ast.Constant) else const_s.get(id(v)) for v in nd.values]; ((const_s.__setitem__(nid, s := "".join(ps)), truth_v.__setitem__(nid, bool(s))) if (nid not in has_ne and all(p is not None for p in ps) and sum(len(p) for p in ps) <= 4096) else None)
            if nid not in truth_v and any(isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value for v in nd.values): truth_v[nid] = True
        elif isinstance(nd, ast.BinOp) and isinstance(nd.op, ast.Add): mix_n.add(nid); absorbed.update((id(nd.left), id(nd.right))); max_len[nid] = min(4096, max_len.get(id(nd.left), 0) + max_len.get(id(nd.right), 0)); ((is_c.__setitem__(nid, ct), (truth_v.__setitem__(nid, bool(truth_v[id(nd.left)] or truth_v[id(nd.right)])) if (id(nd.left) in truth_v and id(nd.right) in truth_v) else None), ((const_s if ct == "s" else const_b).__setitem__(nid, sl + sr) if (nid not in has_ne and (sl := (const_s if ct == "s" else const_b).get(id(nd.left))) is not None and (sr := (const_s if ct == "s" else const_b).get(id(nd.right))) is not None and len(sl) + len(sr) <= 4096) else None)) if ((ct := is_c.get(id(nd.left))) and ct == is_c.get(id(nd.right))) else None)
        elif isinstance(nd, ast.BinOp) and isinstance(nd.op, ast.Mult) and (((ls_ := (bool(is_c.get(id(nd.left))) or id(nd.left) in mix_n)) and (ri_ := id(nd.right) in int_n)) or ((bool(is_c.get(id(nd.right))) or id(nd.right) in mix_n) and id(nd.left) in int_n)):
            s_nd, m_nd, s_first = (nd.left, nd.right, True) if (ls_ and ri_) else (nd.right, nd.left, False); max_len[nid] = min(4096, max_len.get(id(s_nd), 0) * int_max.get(id(m_nd), 0)); cnt_c = const_n.get(id(m_nd)) if isinstance(const_n.get(id(m_nd)), int) else None
            if nid not in has_ne and cnt_c is not None and cnt_c <= 4096 and (sv := const_s.get(id(s_nd))) is not None and len(sv) * max(0, cnt_c) <= 4096: is_c[nid], const_s[nid], truth_v[nid] = "s", (r := sv * cnt_c), bool(r); mix_n.add(nid); absorbed.add(id(s_nd))
            elif nid not in has_ne and cnt_c is not None and cnt_c <= 4096 and (bv := const_b.get(id(s_nd))) is not None and len(bv) * max(0, cnt_c) <= 4096: is_c[nid], const_b[nid], truth_v[nid] = "b", (rb := bv * cnt_c), bool(rb); mix_n.add(nid); absorbed.add(id(s_nd))
            else: mult_op[nid] = (s_nd, m_nd, s_first); mix_n.add(nid); absorbed.add(id(s_nd)); ((is_c.__setitem__(nid, ct), (truth_v.__setitem__(nid, bool(truth_v[id(s_nd)] and cnt_c > 0)) if (cnt_c is not None and id(s_nd) in truth_v) else None)) if (ct := is_c.get(id(s_nd))) else None)
        elif isinstance(nd, ast.NamedExpr): _copy_meta(nid, id(nd.value)); ((mix_n.add(nid), absorbed.add(id(nd.value))) if (is_c.get(id(nd.value)) or id(nd.value) in mix_n) else None); ((int_n.add(nid), int_max.__setitem__(nid, int_max.get(id(nd.value), 0))) if id(nd.value) in int_n else None)
        elif isinstance(nd, (ast.IfExp, ast.BoolOp)):
            if isinstance(nd, ast.IfExp): tv = truth_v.get(id(nd.test)); chs = [nd.body] if tv is True else ([nd.orelse] if tv is False else [nd.body, nd.orelse])
            else:
                chs, is_and, n_vs, saw_unk = [], isinstance(nd.op, ast.And), len(nd.values), False
                for vi, v in enumerate(nd.values):
                    if ((tv := truth_v.get(id(v))) is False and is_and) or (tv is True and not is_and): chs.append(v); break
                    if (is_and and tv is True) or ((not is_and) and tv is False): (chs.append(v) if vi == n_vs - 1 else None)
                    elif is_c.get(id(v)) or id(v) in mix_n or id(v) in int_n or isinstance(v, (ast.Tuple, ast.List)): chs.append(v)
                    elif not saw_unk: saw_unk = True; chs.append(v)
            ch_map[nid] = chs; absorbed.update(id(c) for c in chs); max_len[nid] = max((max_len.get(id(c), 0) for c in chs), default=0); ((int_n.add(nid), int_max.__setitem__(nid, max((int_max.get(id(c), 0) for c in chs), default=0))) if any(id(c) in int_n for c in chs) else None)
            if len(chs) == 1: _copy_meta(nid, id(chs[0])); (mix_n.add(nid) if id(chs[0]) in mix_n else None); ((const_n.__setitem__(nid, const_n[id(chs[0])])) if (nid not in has_ne and id(chs[0]) in const_n) else None); ((const_s.pop(nid, None), const_b.pop(nid, None)) if nid in has_ne else None)
            elif chs: (is_c.__setitem__(nid, is_c[id(chs[0])]) if all(is_c.get(id(c)) == is_c.get(id(chs[0])) and is_c.get(id(c)) for c in chs) else None); (truth_v.__setitem__(nid, truth_v[id(chs[0])]) if all(id(c) in truth_v and truth_v[id(c)] == truth_v[id(chs[0])] for c in chs) else None); (mix_n.add(nid) if any(is_c.get(id(c)) or id(c) in mix_n for c in chs) else None)
    _span_iv = lambda nd: (((r0, r1) if not diff_ln else (_sc.phys_pos_to_sp(text, r0, getattr(nd, "col_offset", 0), phys_lines=phys_lines, idx=idx, bcache=bcache), (_sc.phys_pos_to_sp(text, r1, ec, phys_lines=phys_lines, idx=idx, bcache=bcache, is_end=True) if (ec := getattr(nd, "end_col_offset", None)) is not None else _sc.phys_to_sp_bounds(text, r1, r1, idx=idx)[1]))) if ((r0 := line_base + nd.lineno) or True) and ((r1 := line_base + (getattr(nd, "end_lineno", None) or nd.lineno)) or True) else (1, 1))
    _slc = lambda r, a, b: phys_lines[r][a:b] if phys_lines[r].isascii() else (bcache[r] if r in bcache else bcache.setdefault(r, phys_lines[r].encode("utf-8")))[a:b].decode("utf-8", errors="replace")
    _nsrc = lambda nd: _slc(r0, nd.col_offset, getattr(nd, "end_col_offset", None)) if (r0 := min(nd.lineno - 1, n_pl - 1)) == (r1 := min((getattr(nd, "end_lineno", None) or nd.lineno) - 1, n_pl - 1)) else (_slc(r0, nd.col_offset, None) + "".join(phys_lines[r0 + 1 : r1]) + _slc(r1, None, getattr(nd, "end_col_offset", None)))
    def _cparts(nd: ast.Constant) -> tuple[list[str], bool]:
        val, seg = (nd.value.decode("latin-1") if isinstance(nd.value, bytes) else nd.value), _nsrc(nd)
        try: return (ps, True) if (seg.count('"') + seg.count("'") >= 4 and not (seg[:3] in ('"""', "'''") and seg.endswith(seg[:3]) and seg.count(seg[:3]) == 2) and len(ps := [_dec_py_str(t.string) for t in tokenize.generate_tokens(io.StringIO(seg).readline) if t.type == tokenize.STRING]) >= 2) else ([val], ("\\" in seg))
        except (tokenize.TokenError, IndentationError, ValueError): return [val], ("\\" in seg)
    def _btv(e: ast.AST, env: dict[str, bool], d: int = 0) -> bool | None:
        if (tv := truth_v.get(id(e))) is not None or not env or d > 12: return tv
        if (ck := _cond_key(e)) is not None and ck[0] in env: return env[ck[0]] == ck[1]
        if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not): return (not t) if (t := _btv(e.operand, env, d + 1)) is not None else None
        if isinstance(e, ast.IfExp): return _btv(e.body, env, d + 1) if (t := _btv(e.test, env, d + 1)) is True else (_btv(e.orelse, env, d + 1) if t is False else None)
        if not isinstance(e, ast.BoolOp): return None
        ia = isinstance(e.op, ast.And)
        for v in e.values:
            if (t := _btv(v, env, d + 1)) is None or (ia and not t) or ((not ia) and t): return t
        return ia
    def _apply_ne(e: ast.AST, ev: dict[str, bool]) -> None:
        if id(e) not in has_ne: return
        st_: list[Any] = [e]
        while st_:
            if isinstance(x := st_.pop(), tuple): (_env_set(ev, x[0], tv_) if (tv_ := _btv(x[1], ev)) is not None else ev.pop(x[0], None)); continue
            if id(x) not in has_ne: continue
            if isinstance(x, ast.NamedExpr): (st_.append((x.target.id, x.value)) if isinstance(x.target, ast.Name) else None); st_.append(x.value)
            elif isinstance(x, (ast.BinOp, ast.UnaryOp, ast.JoinedStr, ast.Tuple, ast.List, ast.FormattedValue)): st_.extend((x.right, x.left) if isinstance(x, ast.BinOp) else ((x.operand,) if isinstance(x, ast.UnaryOp) else (([x.format_spec, x.value] if x.format_spec else [x.value]) if isinstance(x, ast.FormattedValue) else reversed(x.values if isinstance(x, ast.JoinedStr) else x.elts))))
            elif isinstance(x, ast.IfExp) and (bt := _btv(x.test, ev)) is not None: st_.extend((x.body if bt else x.orelse, x.test))
            else: ev.clear(); return
    _bo_ck, _cp_fst = (lambda e: _cond_key(e) or ((_cond_key(e.values[0]) if (isinstance(e, ast.BoolOp) and isinstance(e.op, ast.And) and len(e.values) == 2 and truth_v.get(id(e.values[1])) is True) else None))), (lambda fs_: [(list(r), list(c), list(ns), e, rt, l, s, sc_) for r, c, ns, e, rt, l, s, sc_ in fs_])
    def _runs(root: ast.AST, init_env: dict[str, bool] | None = None, mode: int = 0, _bud: list[int] | None = None) -> tuple[list[tuple[list[tuple[list[Any], list[ast.AST], bool]], bool, dict[str, bool], bool]], bool]:
        bud = [1] if _bud is None else _bud
        if _bud is not None and bud[0] >= 64: return [], True
        out_br, active, n_sp, trunc = [], [([(root, mode)], [], [], [], False, "", False, False, False, dict(init_env) if init_env else {}, [])], 1, False
        while active:
            st, runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut, env, f_st = active.pop()
            def _cut(err: bool = True) -> None: nonlocal chunks, nds, esc, rct, saw_cut; (runs.append((chunks, nds, esc)) if chunks else None); chunks, nds, esc, rct, saw_cut = [], [], False, "", (saw_cut or err)
            def _fork(items: list[tuple[Any, dict[str, bool]]], ij: int) -> None:
                nonlocal env, n_sp, trunc; [(active.append(([*st, (it_, ij)], list(runs), list(chunks), list(nds), esc, rct, lead_ok, saw_any, saw_cut, dict(ev_), _cp_fst(f_st))), (n_sp := n_sp + 1), bud.__setitem__(0, bud[0] + 1)) if (n_sp < 32 and bud[0] < 64) else (trunc := True) for it_, ev_ in items[1:]]; env = dict(items[0][1]); st.append((items[0][0], ij))
            while st:
                cur, ij = st.pop()
                if cur is None: (_cut() if rct == "b" else None)
                elif isinstance(cur, tuple) and cur[0] == "BIND": tv_b = _btv(cur[2], env) if isinstance(cur[2], ast.AST) else cur[2]; (_env_set(env, cur[1], tv_b) if tv_b is not None else env.pop(cur[1], None))
                elif isinstance(cur, tuple) and cur[0] in ("END_FMT", "END_MULT"):
                    tag, arg, fnd = cur; is_n_in = (rct == "n" and len(chunks) == 1); raw_v = chunks[0] if is_n_in else "".join(chunks); ok_s, ct_in = (lead_ok and not saw_cut and not runs and ((rct in ("s", "n") and (is_n_in or len(raw_v) <= 4096)) if tag == "END_FMT" else (rct in ("s", "b")))), rct; runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut = f_st.pop()
                    if not ok_s: _cut(); saw_any = True
                    elif tag == "END_MULT": ((st.append(((ct_in, [raw_v * arg], fnd, True), ij)) if len(raw_v) * max(0, arg) <= 4096 else (_cut(), (saw_any := True))) if isinstance(arg, int) else ((ibrs := (ir_ := _runs(arg, env, 2, bud))[0]), (trunc := trunc or ir_[1]), (cm := [((ct_in, [raw_v * iv], fnd, True), ev_i) for s_rs, _, ev_i, s_f in ibrs if s_f and len(s_rs[0][0]) == 1 and isinstance(iv := s_rs[0][0][0], int) and len(raw_v) * max(0, iv) <= 4096]), (_fork(cm, ij) if cm else (_cut(), (saw_any := True)))))
                    else: sp_a, cv_, _ = arg; (((st.append((("s", [fs_], fnd, True), 1)) if (fs_ := _fmt_val(raw_v, sp_a, cv_)) is not None else (_cut(), (saw_any := True))) if isinstance(sp_a, str) else ((sbrs := (sr_ := _runs(sp_a, env, 1, bud))[0]), (trunc := trunc or sr_[1]), (cs := [(("s", [fs_], fnd, True), s_ev) for s_rs, _, s_ev, s_f in sbrs if s_f and (fs_ := _fmt_val(raw_v, "".join(s_rs[0][0]), cv_)) is not None]), (_fork(cs, 1) if cs else (_cut(), (saw_any := True))))))
                elif ij == 2 and id(cur) in const_n and id(cur) not in has_ne: (_cut() if rct else None); lead_ok, saw_any, rct = (not saw_any), True, "n"; chunks.append(const_n[id(cur)]); nds.append(cur)
                elif isinstance(cur, tuple) or (ij != 2 and isinstance(cur, ast.Constant) and isinstance(cur.value, (str, bytes))): ct, ch, sn, he = cur if isinstance(cur, tuple) else ("s" if isinstance(cur.value, str) else "b", (cp := _cparts(cur))[0], cur, cp[1]); (_cut() if (rct and ct != rct) else None); lead_ok, saw_any, rct, esc = lead_ok or ((not saw_any) and not (ij == 1 and ct != "s")), True, ct, esc or he; chunks.extend(ch); nds.append(sn)
                elif ij != 2 and isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add): st.extend(((cur.right, ij), (cur.left, ij)))
                elif ij != 2 and isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Mult) and id(cur) not in has_ne and ((mv := const_s.get(id(cur))) is not None or (mb := const_b.get(id(cur))) is not None): st.append((("s", [mv], cur, True) if mv is not None else ("b", [mb.decode("latin-1")], cur, True), ij))
                elif ij != 2 and isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Mult) and (mo := mult_op.get(id(cur))) is not None:
                    if mo[2]: f_st.append((runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut)); st.extend(((("END_MULT", mo[1], cur), ij), (mo[0], ij))); runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut = [], [], [], False, "", False, False, False
                    else: ibrs, itr = _runs(mo[1], env, 2, bud); trunc = trunc or itr; ivs = [(iv, ev_i) for s_rs, _, ev_i, s_f in ibrs if s_f and len(s_rs[0][0]) == 1 and isinstance(iv := s_rs[0][0][0], int) and iv <= 4096]; ((_cut(), (saw_any := True)) if not ivs else (f_st.append((runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut)), [(active.append(([*st, (("END_MULT", c_, cur), ij), (mo[0], ij)], [], [], [], False, "", False, False, False, dict(ev_i), _cp_fst(f_st))), (n_sp := n_sp + 1), bud.__setitem__(0, bud[0] + 1)) if (n_sp < 32 and bud[0] < 64) else (trunc := True) for c_, ev_i in ivs[1:]], (env := dict(ivs[0][1])), st.extend(((("END_MULT", ivs[0][0], cur), ij), (mo[0], ij))), (runs := []), (chunks := []), (nds := []), (esc := False), (rct := ""), (lead_ok := False), (saw_any := False), (saw_cut := False)))
                elif isinstance(cur, ast.NamedExpr): (st.append((("BIND", cur.target.id, cur.value), ij)) if isinstance(cur.target, ast.Name) else None); (((((_cut() if (rct and ct != rct) else None), nds.append(cur)) if (ij != 2 and (ct := is_c.get(id(cur.value)))) else None), st.append((cur.value, ij))) if ((id(cur.value) in const_n or id(cur.value) in int_n) if ij == 2 else (is_c.get(id(cur.value)) or id(cur.value) in mix_n)) else (_cut(), (saw_any := True)))
                elif ij != 2 and isinstance(cur, ast.FormattedValue) and (fv := fv_val.get(id(cur))) is not None: (_cut() if rct == "b" else None); st.append((("s", [fv], cur, True), 1))
                elif ij != 2 and isinstance(cur, ast.FormattedValue) and (fsp := fv_sp.get(id(cur))) is not None: (_cut() if rct == "b" else None); f_st.append((runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut)); st.extend(((("END_FMT", fsp, cur), 1), (cur.value, 2 if fsp[2] else 1))); runs, chunks, nds, esc, rct, lead_ok, saw_any, saw_cut = [], [], [], False, "", False, False, False
                elif ij != 2 and _fv_go(cur): (_cut() if rct == "b" else None); st.extend(((None, 1), (cur.value, 1)))
                elif ij != 2 and isinstance(cur, ast.JoinedStr): jk = (cur.lineno, cur.col_offset, getattr(cur, "end_lineno", cur.lineno) or cur.lineno, getattr(cur, "end_col_offset", -1) or -1); he = jhe[jk] if jk in jhe else jhe.setdefault(jk, ("\\" in (seg := _nsrc(cur))) or (seg.count('"') + seg.count("'") >= 4)); st.extend((("s", [v.value], v, he), 1) if (isinstance(v, ast.Constant) and isinstance(v.value, str)) else (v, 1) for v in reversed(cur.values))
                elif isinstance(cur, ast.BoolOp):
                    chs_b, ia, n_vs, su, cenv = [], isinstance(cur.op, ast.And), len(cur.values), False, dict(env)
                    for vi, v in enumerate(cur.values):
                        if ((tv := _btv(v, cenv)) is False and ia) or (tv is True and not ia): (chs_b.append((v, dict(cenv))) if len(chs_b) < 33 else (trunc := True)); break
                        if (ia and tv is True) or ((not ia) and tv is False): ((chs_b.append((v, dict(cenv))) if len(chs_b) < 33 else (trunc := True)) if vi == n_vs - 1 else _apply_ne(v, cenv))
                        else: ck_v, is_k = (_bo_ck(v) if vi < n_vs - 1 else None), ((id(v) in int_n or id(v) in const_n) if ij == 2 else (bool(is_c.get(id(v))) or id(v) in mix_n)); (((su := su or (not is_k)), (chs_b.append((v, _env_with(cenv, ck_v[0], not ck_v[1] if ia else ck_v[1]) if (ck_v and ck_v[0] not in cenv) else dict(cenv))) if len(chs_b) < 33 else (trunc := True))) if (is_k or not su) else None); (_apply_ne(v, cenv) if id(v) in has_ne else (_env_set(cenv, ck_v[0], ck_v[1] if ia else not ck_v[1]) if (ck_v and ck_v[0] not in cenv) else None))
                    (chs_b.sort(key=lambda c: 0 if ((id(c[0]) in int_n or id(c[0]) in const_n) if ij == 2 else (is_c.get(id(c[0])) or id(c[0]) in mix_n)) else 1) if len(chs_b) > 1 else None); (_fork(chs_b, ij) if chs_b else (_cut(), (saw_any := True)))
                elif (chs := ch_map.get(id(cur))) is not None:
                    if not chs: _cut(); saw_any = True
                    elif isinstance(cur, ast.IfExp) and (bt := _btv(cur.test, env)) is not None: _apply_ne(cur.test, env); st.append((cur.body if bt else cur.orelse, ij))
                    else: (((nm := ck[0]), (ps_ := ck[1]), (fl := ij != 2 and (bs_ := const_s.get(id(cur.body))) is not None and bool(bs_) and (not _sc._B64_RE.fullmatch(bs_)) and (os_ := const_s.get(id(cur.orelse))) is not None and (not os_ or bool(_sc._B64_RE.fullmatch(os_)))), _fork([(cur.orelse, _env_with(env, nm, not ps_)), (cur.body, _env_with(env, nm, ps_))] if fl else [(cur.body, _env_with(env, nm, ps_)), (cur.orelse, _env_with(env, nm, not ps_))], ij)) if (isinstance(cur, ast.IfExp) and len(chs) == 2 and (ck := _bo_ck(cur.test)) is not None) else ((_apply_ne(cur.test, env) if isinstance(cur, ast.IfExp) else None), _fork([(ex, env) for ex in chs], ij)))
                else: _apply_ne(cur, env); _cut(); saw_any = True
            _cut(False); out_br.append((runs, lead_ok, env, lead_ok and (not saw_cut) and len(runs) == 1))
        return out_br, trunc
    def _auth_k_envs(nd: ast.AST, init_env: dict[str, bool] | None = None) -> tuple[list[dict[str, bool]], bool]:
        if not (is_c.get(id(nd)) or id(nd) in mix_n): return [], False
        if (ak_k := (id(nd), frozenset(init_env.items()) if init_env else ())) not in ak_c: brs, tr = _runs(nd, init_env); out, seen = [], set(); [seen.add(fk) or out.append(ev) for rs, _, ev, full_ok in brs if full_ok and _sc._AUTH_KEY_RE.search("".join(rs[0][0]).strip()) and (fk := frozenset(ev.items())) not in seen]; ak_c[ak_k] = (out, tr and (any("authorization" in "".join(ch).lower() for rs, _, _, _ in brs for ch, _, _ in rs) or "authorization" in "".join(tr_c[id(nd)] if id(nd) in tr_c else tr_c.setdefault(id(nd), [c.value.decode("latin-1") if isinstance(c.value, bytes) else c.value for c in ast.walk(nd) if isinstance(c, ast.Constant) and isinstance(c.value, (str, bytes))])).lower()))
        return ak_c[ak_k]
    _atgt_envs = lambda t: (([{}], False) if ((isinstance(t, ast.Name) and _sc._AUTH_KEY_RE.search(t.id)) or (isinstance(t, ast.Attribute) and _sc._AUTH_KEY_RE.search(t.attr))) else (_auth_k_envs(t.slice) if isinstance(t, ast.Subscript) else ([], False)))
    def _trunc_hit(nd: ast.AST, auth: bool, brs: list[Any] | None = None) -> bool:
        if not redact_trunc: return False
        ls, bs = (tr_c[id(nd)] if id(nd) in tr_c else tr_c.setdefault(id(nd), [c.value.decode("latin-1") if isinstance(c.value, bytes) else c.value for c in ast.walk(nd) if isinstance(c, ast.Constant) and isinstance(c.value, (str, bytes))])), ["".join(ch) for rs, _, _, _ in (brs or ()) for ch, _, _ in rs]
        return bool(ls or bs) and (any("bearer" in s.lower() or "%" in s for s in (*ls, *bs)) if auth else (max_len.get(id(nd), 4096) >= 19 and any(_TRUNC_ANCHOR_RE.search(s) for s in (*ls, *bs)) and not (is_test and any(_sc._PREFIX_PH_RE.search(s) or _sc._UNANCHORED_PH_RE.search(s) for s in (*ls, *bs)))))
    has_atgt: set[int] = set(); [has_atgt.add(id(nd)) for nd in order if ((ae_ := _atgt_envs(nd))[0] or ae_[1]) or (isinstance(nd, (ast.Tuple, ast.List)) and any(id(e) in has_atgt for e in nd.elts)) or (isinstance(nd, ast.Starred) and id(nd.value) in has_atgt)]
    def _chk_auth(snodes: list[ast.AST], vnd: ast.AST, k_envs: list[dict[str, bool]] | None = None, sub_sl: ast.AST | None = None, k_trunc: bool = False, base_env: dict[str, bool] | None = None) -> None:
        if sub_sl is not None:
            if (sc_k := (id(vnd), frozenset(base_env.items()) if base_env else ())) not in sub_c: brs, tr = _runs(vnd, base_env); sub_c[sc_k] = ([(bi, ev_v, rs[0][1]) for bi, (rs, lok, ev_v, _) in enumerate(brs) if lok and rs and _sc._buf_has_secret(["Authorization: ", *rs[0][0]], is_test=is_test)], tr, _trunc_hit(vnd, True, brs) if tr else False)
            matches, tr, th = sub_c[sc_k]; hit = th; [(hit := True, ((sub_done.add((sc_k, bi)), [hit_ivs.add(_span_iv(s)) for s in nds_b]) if (sc_k, bi) not in sub_done else None)) for bi, ev_v, nds_b in matches if (ke_s := _auth_k_envs(sub_sl, ev_v))[0] or (ke_s[1] and redact_trunc)]
            (hit_ivs.add(_span_iv(vnd)) if th else None); ([hit_ivs.add(_span_iv(s)) for s in snodes if hasattr(s, "lineno")] if hit else None); return
        any_h = False
        for ke in ([*(k_envs or ()), *([base_env or {}] if (k_trunc and redact_trunc) else ())] if k_envs is not None else [base_env or {}]):
            if (ck := (id(vnd), frozenset(ke.items()))) not in chk_a: hit, (brs, tr) = False, _runs(vnd, ke); [((hit := True), [hit_ivs.add(_span_iv(s)) for s in rs[0][1]]) for rs, lok, _, _ in brs if lok and rs and _sc._buf_has_secret(["Authorization: ", *rs[0][0]], is_test=is_test)]; (((hit := True), hit_ivs.add(_span_iv(vnd))) if (tr and _trunc_hit(vnd, True, brs)) else None); chk_a[ck] = hit
            any_h = any_h or chk_a[ck]
        if any_h: [hit_ivs.add(_span_iv(s)) for s in snodes if hasattr(s, "lineno")]
    def _fv_elts(v: ast.AST) -> tuple[list[ast.AST], list[int], list[ast.AST]]:
        if (vid := id(v)) not in flat_v: ve, q = [], list(reversed(v.elts)); [(q.extend(reversed(ev.elts)) if isinstance((ev := (lambda z: ([z := z.value for _ in iter(lambda: isinstance(z, ast.NamedExpr), False)], z)[1])(e.value)), (ast.Tuple, ast.List)) else ve.append(e)) if isinstance(e := q.pop(), ast.Starred) else ve.append(e) for _ in iter(lambda: bool(q), False)]; flat_v[vid] = (ve, [i for i, e in enumerate(ve) if isinstance(e, ast.Starred)], [e for e in ve if not isinstance(e, ast.Starred)])
        return flat_v[vid]
    def _ft_elts(t: ast.AST) -> list[ast.AST]:
        te, q = [], list(reversed(t.elts)); [(q.extend(reversed(e.value.elts)) if (isinstance(e := q.pop(), ast.Starred) and isinstance(e.value, (ast.Tuple, ast.List))) else te.append(e)) for _ in iter(lambda: bool(q), False)]; return te
    def _pair_assign(t0: ast.AST, v0: ast.AST) -> None:
        if id(t0) not in has_atgt: return
        st: list[tuple[ast.AST, ast.AST | None, list[ast.AST] | None, int, int, list[int] | None, list[ast.AST] | None, bool, dict[str, bool] | None]] = [(t0, v0, None, 0, 0, None, None, True, None)]; b_cnt = 1
        while st:
            t, v, ve, lo, hi, va, vc, exl, pev = st.pop()
            if (ke_tr := _atgt_envs(t)) and (ke_tr[0] or (ke_tr[1] and redact_trunc)): (_chk_auth([t], v, ke_tr[0], sub_sl=(t.slice if isinstance(t, ast.Subscript) else None), k_trunc=ke_tr[1], base_env=pev) if v is not None else None); continue
            while v is not None and isinstance(v, ast.NamedExpr): v = v.value
            if isinstance(t, (ast.Tuple, ast.List)) and ve is None and isinstance(v, (ast.IfExp, ast.BoolOp)) and (chs := ch_map.get(id(v))): b_l = ([(v.body if bt else v.orelse, pev)] if (isinstance(v, ast.IfExp) and (bt := _btv(v.test, pev or {})) is not None) else ([(v.body, _env_with(pev or {}, ck[0], ck[1])), (v.orelse, _env_with(pev or {}, ck[0], not ck[1]))] if (isinstance(v, ast.IfExp) and len(chs) == 2 and (ck := _bo_ck(v.test)) is not None) else [(c, pev) for c in chs])); [(st.append((t, bc, None, 0, 0, None, None, True, be)), (b_cnt := b_cnt + 1)) for bc, be in b_l if b_cnt < 32]; continue
            if not isinstance(t, (ast.Tuple, ast.List)) or (ve is None and not isinstance(v, (ast.Tuple, ast.List))): continue
            (ve, va, vc, lo, hi, i0, i1) = (*_fv_elts(v), 0, len(ve_), 0, len(va_)) if (ve is None and (fv_ := _fv_elts(v)) and (ve_ := fv_[0]) is not None and (va_ := fv_[1]) is not None) else (ve, va, vc, lo, hi, bisect.bisect_left(va, lo), bisect.bisect_left(va, hi))
            te = _ft_elts(t); ti, m, nt = [i for i, e in enumerate(te) if isinstance(e, ast.Starred)], hi - lo, len(te)
            if i0 == i1 and not ti and nt == m: st.extend((e, ve[lo + j], None, 0, 0, None, None, True, pev) for j, e in enumerate(te) if id(e) in has_atgt)
            elif i0 == i1 and len(ti) == 1 and m >= nt - 1: k, tl = ti[0], nt - 1 - ti[0]; st.extend((*((te[j], ve[lo + j], None, 0, 0, None, None, True, pev) for j in range(k) if id(te[j]) in has_atgt), *((te[k + 1 + j], ve[hi - tl + j], None, 0, 0, None, None, True, pev) for j in range(tl) if id(te[k + 1 + j]) in has_atgt), *(((te[k].value, None, ve, lo + k, hi - tl, va, vc, True, pev),) if id(te[k].value) in has_atgt else ())))
            elif i0 != i1 and not ti and exl and m - (i1 - i0) == nt: st.extend((e, vc[lo - i0 + j], None, 0, 0, None, None, True, pev) for j, e in enumerate(te) if id(e) in has_atgt)
            elif i0 != i1 and not ti and exl and (n_st := i1 - i0) > 0 and (rem := nt - (m - n_st)) > 0 and rem % n_st == 0 and all(isinstance(ve[si].value, ast.Name) for si in va[i0:i1]) and len({ve[si].value.id for si in va[i0:i1]}) == 1:
                if (ek := (id(ve), lo, hi, nt)) not in eq_c: em, tj, s_len = {}, 0, rem // n_st; [(tj := tj + s_len) if isinstance(ve[qi], ast.Starred) else (em.__setitem__(tj, ve[qi]), (tj := tj + 1)) for qi in range(lo, hi)]; eq_c[ek] = em
                st.extend((e, eq_c[ek][j], None, 0, 0, None, None, True, pev) for j, e in enumerate(te) if id(e) in has_atgt and j in eq_c[ek])
            elif i0 != i1 and len(ti) <= 1 and (ti or m - (i1 - i0) < nt): r0, r1, k, tl = va[i0] - lo, hi - 1 - va[i1 - 1], (ti[0] if ti else nt), ((nt - 1 - ti[0]) if ti else nt); p, s = min(r0, k), min(r1, tl); st.extend((*((te[j], ve[lo + j], None, 0, 0, None, None, True, pev) for j in range(p) if id(te[j]) in has_atgt), *((te[nt - s + j], ve[hi - s + j], None, 0, 0, None, None, True, pev) for j in range(s) if id(te[nt - s + j]) in has_atgt), *(((te[k].value, None, ve, lo + min(k, r0), hi - min(tl, r1), va, vc, exl and k <= r0 and tl <= r1, pev),) if (ti and id(te[k].value) in has_atgt) else ())))
    for nd in order:
        if id(nd) not in absorbed and (is_c.get(id(nd)) or id(nd) in mix_n): brs, tr = _runs(nd); [[hit_ivs.add(_span_iv(s)) for s in nds] for rs, _, _, _ in brs for ch, nds, he in rs if (len(ch) >= 2 or he) and _sc._buf_has_secret(ch, is_test=is_test)]; (hit_ivs.add(_span_iv(nd)) if (tr and _trunc_hit(nd, False, brs)) else None)
        if isinstance(nd, ast.Assign): [_pair_assign(t, nd.value) for t in nd.targets]
        elif (isinstance(nd, (ast.AnnAssign, ast.NamedExpr)) and nd.value is not None and ((ke_tr := _atgt_envs(nd.target))[0] or (ke_tr[1] and redact_trunc))) or (isinstance(nd, ast.keyword) and nd.arg and _sc._AUTH_KEY_RE.search(nd.arg) and (ke_tr := ([{}], False))): tgt = nd.target if hasattr(nd, "target") else nd; _chk_auth([tgt], nd.value, ke_tr[0], sub_sl=(tgt.slice if isinstance(tgt, ast.Subscript) else None), k_trunc=ke_tr[1])
        elif isinstance(nd, ast.Dict) or (isinstance(nd, (ast.Tuple, ast.List)) and len(nd.elts) == 2): [_chk_auth([k], v, ke_tr[0], k_trunc=ke_tr[1]) for k, v in (zip(nd.keys, nd.values) if isinstance(nd, ast.Dict) else [(nd.elts[0], nd.elts[1])]) if k is not None and ((ke_tr := _auth_k_envs(k))[0] or (ke_tr[1] and redact_trunc))]
        elif isinstance(nd, ast.arguments): pos = [*nd.posonlyargs, *nd.args]; [_chk_auth([a], d) for a, d in (*zip(pos[len(pos) - len(nd.defaults) :], nd.defaults), *zip(nd.kwonlyargs, nd.kw_defaults)) if d is not None and _sc._AUTH_KEY_RE.search(a.arg)]
    return _sc._expand_ivs(list(hit_ivs))
def _tok_concat_hits(phys_lines: list[str], phys_starts: list[int], base: int, sp_starts: list[int], *, is_test: bool) -> tuple[set[int], int | None, bool]:
    hits, buf, span, has_esc, f_stack, plus_p, closed_p, str_d, prev_call, auth_ctx, auth_span, last_row, err_row, is_ind, n_p, it = set(), [], [], False, [], False, False, 0, False, 0, [], 0, None, False, len(phys_lines), iter(range(base, len(phys_lines)))
    _trng = lambda tok: range(bisect.bisect_right(sp_starts, o0 := phys_starts[min(base + tok.start[0] - 1, n_p - 1)] + tok.start[1]), bisect.bisect_right(sp_starts, max(o0, phys_starts[min(base + tok.end[0] - 1, n_p - 1)] + tok.end[1] - 1)) + 1)
    def _flush() -> tuple[bool, list[int]]:
        nonlocal has_esc
        if not buf: return False, []
        hits.update(span) if (((len(buf) >= 2 or has_esc) and _sc._buf_has_secret(buf, is_test=is_test)) or (auth_ctx == 2 and _sc._buf_has_secret(["Authorization: ", *buf], is_test=is_test) and (hits.update(auth_span) or True))) else None; was_a, prev_s = (auth_ctx != 2) and bool(_sc._AUTH_KEY_RE.search("".join(buf).strip())), list(span); buf.clear(); span.clear(); has_esc = False; return was_a, prev_s
    try:
        for tok in tokenize.generate_tokens(lambda: phys_lines[i] if (i := next(it, -1)) >= 0 else ""):
            last_row = max(last_row, tok.end[0])
            if tok.type in (tokenize.STRING, _FS_START): (_flush() if closed_p else None); closed_p, str_d, plus_p, prev_call, (auth_ctx, auth_span) = False, (0 if closed_p else str_d), False, False, ((0, []) if auth_ctx == 1 else (auth_ctx, auth_span)); (((has_esc := has_esc or ("\\" in tok.string)), buf.append(_dec_py_str(tok.string)), span.extend(_trng(tok))) if tok.type == tokenize.STRING else ((q := tok.string.lstrip("fFrRuUbB")), f_stack.append((q or '"', "r" in tok.string[: len(tok.string) - len(q)].lower()))))
            elif tok.type in (_FS_MID, _FS_END): (f_stack.pop() if f_stack else None) if tok.type == _FS_END else ((q := (f_stack[-1] if f_stack else ('"', False))), (has_esc := has_esc or ((not q[1]) and "\\" in tok.string)), buf.append(_dec_fmid(tok.string, q[0], q[1])), span.extend(_trng(tok)))
            elif tok.type in (tokenize.NL, tokenize.COMMENT, tokenize.ENCODING): continue
            elif tok.type == tokenize.OP and not f_stack and ((tok.string == "+" and buf) or (tok.string == "(" and not prev_call and (not buf or plus_p)) or (tok.string == ")" and buf and str_d > 0)): plus_p, closed_p, prev_call, str_d = (True, False, False, str_d) if tok.string == "+" else ((plus_p, closed_p, prev_call, str_d + 1) if tok.string == "(" else (plus_p, True, True, str_d - 1))
            else: plus_p, closed_p, str_d = False, False, 0; was_a, prev_s = _flush(); op = tok.string if tok.type == tokenize.OP else ""; prev_call = (tok.type == tokenize.NAME and not keyword.iskeyword(tok.string)) or op in (")", "]"); auth_ctx, auth_span = ((2, prev_s) if op in (":", "=", ",") else ((1, prev_s) if op in (")", "]") else (0, []))) if was_a else ((1, list(_trng(tok))) if (tok.type == tokenize.NAME and _sc._AUTH_KEY_RE.search(tok.string)) else ((2, auth_span) if (auth_ctx == 1 and op in (":", "=", ",")) else ((auth_ctx, auth_span) if (auth_ctx == 1 and op in (")", "]")) else (0, []))))
    except IndentationError as exc: err_row, is_ind = int(getattr(exc, "lineno", 0) or (last_row + 1)), True
    except (tokenize.TokenError, ValueError) as exc: err_row = None if (isinstance(exc, tokenize.TokenError) and "multi-line statement" in str(exc)) else (int(exc.args[1][0]) if (isinstance(exc, tokenize.TokenError) and len(exc.args) > 1 and isinstance(exc.args[1], tuple)) else (last_row + 1))
    finally: _flush()
    return hits, err_row, is_ind
def _diag_line_has_secret(body: str, *, is_test: bool, redact_trunc: bool = True) -> bool:
    b0, ts = body.rstrip("\r\n"), []
    try: ts = [t for t in tokenize.generate_tokens(io.StringIO(b0).readline) if t.type not in _SKIP_TK]
    except (tokenize.TokenError, IndentationError, ValueError): pass
    ends_c, (pre, suf) = bool(ts and ts[-1].type == tokenize.OP and ts[-1].string == ":"), _DIAG_WRAP.get(ts[0].string if (ts and ts[0].type == tokenize.NAME) else "", ("", "\n    pass\n"))
    return res if (res := next((bool(bh) for c in ([b0, pre + b0 + suf] if ends_c else [b0]) if (bh := _ast_secret_lines(c, _sc._line_starts(c), *_sc._phys_split(c), is_test=is_test, redact_trunc=redact_trunc)) is not None), None)) is not None else bool(_tok_concat_hits([b0], [0], 0, [0], is_test=is_test)[0])
def _ast_recover(phys_lines: list[str], text: str, sp_starts: list[int], phys_starts: list[int], *, is_test: bool, redact_trunc: bool = True) -> set[int]:
    out, n_p, q, seen, bud, ok_hi, bad_s, w_bud = set(), len(phys_lines), [(0, len(phys_lines))], {(0, len(phys_lines))}, 12, -1, set(), 64; _add_bh = lambda lo_, bh_: out.update((_sc.phys_to_sp_bounds(text, lo_ + 1, lo_ + 1, idx=(sp_starts, phys_starts))[0] - 1) + i for i in bh_)
    while q and bud > 0:
        if (lo := (iv0 := q.pop())[0]) >= (hi := iv0[1]) or not _sc._has_py_secret_cand(seg := textwrap.dedent("".join(phys_lines[lo:hi]))) or (bud := bud - 1) < 0: continue
        try: ast.parse(seg)
        except SyntaxError as exc: e = max(1, min(int(exc.lineno or 1), hi - lo)); [seen.add(iv) or q.append(iv) for iv in ((lo + e, hi), (lo + e - 1, hi) if e > 1 else (0, 0), (lo, lo + e - 1)) if iv[0] < iv[1] and iv != (lo, hi) and iv not in seen]; continue
        except (ValueError, RecursionError, MemoryError): continue
        if bh := _ast_secret_lines(seg, _sc._line_starts(seg), *_sc._phys_split(seg), is_test=is_test, redact_trunc=redact_trunc): _add_bh(lo, bh)
    _bdel = lambda s: (lambda c: sum(c.count(x) for x in "([{") - sum(c.count(x) for x in ")]}"))(_Q_STRIP_RE.sub("", s).split("#", 1)[0])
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
