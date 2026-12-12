"""Shared secret/path scrubbing, UTF-8 key encoding, Markdown link parsing, and safe target validation (stdlib only)."""
from __future__ import annotations
import ast, bisect, io, keyword, os, re, stat, sys, textwrap, tokenize  # noqa: E401
from pathlib import Path; from typing import Any; from urllib.parse import unquote; sys.dont_write_bytecode = True  # noqa: E401, E702
_SECRET_BODY = r"(?:sk-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{20,}|gh[pous]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))[A-Za-z0-9._~+/=-]{4,}|(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-]))"
SECRET_RE, _OVERLAP_ANCHOR_RE = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2})|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4}))" + _SECRET_BODY), re.compile(r"(?=(?i:Authorization|Bearer)|sk-|hf_|gh[pous]_|github_pat_|glpat-|xox[baprs]-|AIza|AKIA)")
_LEFT_OK_RE, _AUTH_KEY_RE, _UNANCHORED_PH_RE, _PREFIX_PH_RE = re.compile(r"(?:^|[^A-Za-z0-9]|%[0-9A-Fa-f]{2}|\\x[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4})$"), re.compile(r"(?:^|[^A-Za-z0-9])authorization$", re.I), re.compile(r"(?:1234567890|abcdefghij|placeholder|00000000)", re.I), re.compile(r"(?:sk|hf|gh[pous])[-_](?:test|fake|dummy|example)", re.I)
_AUTH_HDR_RE, _B64_RE, _AKIA_RE, _BEARER_RE = re.compile(r"(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))"), re.compile(r"[A-Za-z0-9._~+/=-]+"), re.compile(r"AKIA[0-9A-Z]{16}"), re.compile(r"(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-])")
_TOK_SPECS = (("sk-", re.compile(r"sk-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("hf_", re.compile(r"hf_"), re.compile(r"[A-Za-z0-9]+"), 20), ("gh_", re.compile(r"gh[pous]_"), re.compile(r"[A-Za-z0-9]+"), 20), ("ghp", re.compile(r"github_pat_"), re.compile(r"[A-Za-z0-9_]+"), 20), ("glp", re.compile(r"glpat-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("xox", re.compile(r"xox[baprs]-"), re.compile(r"[A-Za-z0-9-]+"), 16), ("aiz", re.compile(r"AIza"), re.compile(r"[0-9A-Za-z_-]+"), 30))
HOME_PATH_RE = re.compile(r"(?i:[A-Za-z]:[/\\]{1,4}u" + r"sers[/\\]{1,4}(?:[^/\\:*?\"<>|\r\n]{1,40}[/\\]|[^\s/\\\"'`:,;\]>)|\[{}*?<]+))|(?:/U" + r"sers/|/ho" + r"me/)[^\s/\\\"'`:,;\]>)|\[{}*?<]+/?")
_ENC_TOK_RE, _MD_ESC_RE, _HEX, _FS_START, _FS_MID, _FS_END = re.compile(r"[^\s\"'`<>()\[\]{}]+"), re.compile(r"\\([()\[\] ])"), frozenset("0123456789abcdefABCDEF"), getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_MIDDLE", -1), getattr(tokenize, "FSTRING_END", -1)
_PYTEST_DIAG_RE, _DIAG_MK_RE, _PHYS_LN_RE, _SKIP_TK = re.compile(r"^[ \t]*(?:E[ \t]+(?:>[ \t]+)?|>{1,3}[ \t]+|\.{3}[ \t]+)"), re.compile(r"^[ \t]*(?:E(?:[ \t]+>)?|>{1,3}|\.{3})(?=[ \t])"), re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+"), frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING, tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT})
_DIAG_WRAP = {"match": ("", "\n    case _: pass\n"), "case": ("match 0:\n    ", "\n        pass\n"), "elif": ("if 0: pass\n", "\n    pass\n"), "else": ("if 0: pass\n", "\n    pass\n"), "except": ("try: pass\n", "\n    pass\n"), "finally": ("try: pass\n", "\n    pass\n")}
_phys_split, _has_py_secret_cand = (lambda text: (lambda ms: ([m.group(0) for m in ms] or [""], [m.start() for m in ms] or [0]))(list(_PHYS_LN_RE.finditer(text)))), (lambda s: (qc := s.count('"') + s.count("'")) >= 4 or (qc >= 2 and ("\\" in s or ("authorization" in s.lower() and ("bearer" in s.lower() or "%" in s)))))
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
def _iter_secret_matches(vs: str, v_offs: set[int] | None, *, is_test: bool):
    fam_state: dict[str, tuple[int, int, bool]] = {}
    for am in _OVERLAP_ANCHOR_RE.finditer(vs):
        p, c0 = am.start(), vs[am.start()]
        if not ((v_offs is not None and p in v_offs) or _LEFT_OK_RE.search(vs, max(0, p - 6), p)): continue
        if (c0 in "Bb" or (c0 == "A" and vs.startswith("AKIA", p))) and (m := (_BEARER_RE if c0 in "Bb" else _AKIA_RE).match(vs, p)) and not (is_test and _UNANCHORED_PH_RE.search(vs, p, m.end())): yield p, m.end()
        elif not (c0 in "Bb" or (c0 == "A" and vs.startswith("AKIA", p))) and (spec := ("auth", hm.end(), _B64_RE, 4) if (c0 in "Aa" and (hm := _AUTH_HDR_RE.match(vs, p))) else next(((fk, pm.end(), bre, mb) for fk, pre, bre, mb in _TOK_SPECS if (pm := pre.match(vs, p))), None)) is not None:
            fk, h_end, bre, mb = spec; end, lph, emitted = fam_state.get(fk, (-1, -1, False))
            if h_end > end: bm = bre.match(vs, h_end); end, emitted = (bm.end() if bm else h_end), False; lph = max((phm.start() for phm in _UNANCHORED_PH_RE.finditer(vs, p, end)), default=-1) if (is_test and (end - h_end) >= mb) else -1; fam_state[fk] = (end, lph, False)
            if not (emitted or (end - h_end) < mb or (is_test and (p <= lph or _PREFIX_PH_RE.match(vs, p)))): fam_state[fk] = (end, lph, True); yield p, end
def _buf_has_secret(buf: list[str], *, is_test: bool) -> bool:
    j, pos = "".join(buf), 0; bo = {0, *(pos := pos + len(c) for c in buf)}; sp = _surrogates_to_space(j); u = _unquote_mapped(sp) if "%" in sp else None
    return any(next(_iter_secret_matches(vs, vo, is_test=is_test), None) is not None for vs, vo in [(j, bo)] + ([(sp, bo)] if sp != j else []) + ([(u[0], {k for k, oi in enumerate(u[1]) if oi in bo and (k == 0 or u[1][k - 1] != oi)})] if u else []))
def _ast_secret_lines(text: str, sp_starts: list[int], phys_lines: list[str], phys_starts: list[int], *, line_base: int = 0, is_test: bool) -> set[int] | None:
    try: tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError): return None
    idx, hits, is_c, absorbed, order, stk, n_pl, chk_a, bcache, jhe, flat_v = (sp_starts, phys_starts), set(), {}, set(), [], [(tree, False)], len(phys_lines), {}, {}, {}, {}
    while stk: nd, seen = stk.pop(); (order.append(nd) if seen else (stk.append((nd, True)), stk.extend((ch, False) for ch in ast.iter_child_nodes(nd) if not (isinstance(nd, ast.JoinedStr) and isinstance(ch, ast.Constant)))))
    _is_mix, _fv_ok = (lambda nd: isinstance(nd, (ast.JoinedStr, ast.NamedExpr)) or (isinstance(nd, ast.BinOp) and isinstance(nd.op, ast.Add))), (lambda nd: isinstance(nd, ast.FormattedValue) and nd.conversion in (-1, 115) and (nd.format_spec is None or (isinstance(nd.format_spec, ast.JoinedStr) and all(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in nd.format_spec.values) and "".join(x.value for x in nd.format_spec.values) in ("", "s"))))
    _fv_go = lambda nd: _fv_ok(nd) and (bool(is_c.get(id(nd.value))) or _is_mix(nd.value))
    for nd in order:
        if isinstance(nd, ast.Constant) and isinstance(nd.value, (str, bytes)): is_c[id(nd)] = "s" if isinstance(nd.value, str) else "b"
        elif _fv_go(nd): (is_c.__setitem__(id(nd), "s") if is_c.get(id(nd.value)) == "s" else None); absorbed.add(id(nd.value))
        elif isinstance(nd, ast.JoinedStr): (is_c.__setitem__(id(nd), "s") if nd.values and all((isinstance(v, ast.Constant) and isinstance(v.value, str)) or (isinstance(v, ast.FormattedValue) and is_c.get(id(v)) == "s") for v in nd.values) else None); absorbed.update(id(v) for v in nd.values if _fv_ok(v))
        elif isinstance(nd, ast.BinOp) and isinstance(nd.op, ast.Add): (is_c.__setitem__(id(nd), ct) if (ct := is_c.get(id(nd.left))) and ct == is_c.get(id(nd.right)) else None); absorbed.update((id(nd.left), id(nd.right)))
        elif isinstance(nd, ast.NamedExpr): (is_c.__setitem__(id(nd), ct) if (ct := is_c.get(id(nd.value))) else None); (absorbed.add(id(nd.value)) if (is_c.get(id(nd.value)) or _is_mix(nd.value)) else None)
    _span, _slc = (lambda nd: phys_to_sp_lines(text, line_base + nd.lineno, line_base + (getattr(nd, "end_lineno", None) or nd.lineno), idx=idx)), (lambda r, a, b: phys_lines[r][a:b] if phys_lines[r].isascii() else (bcache[r] if r in bcache else bcache.setdefault(r, phys_lines[r].encode("utf-8")))[a:b].decode("utf-8", errors="replace"))
    _nsrc = lambda nd: _slc(r0, nd.col_offset, getattr(nd, "end_col_offset", None)) if (r0 := min(nd.lineno - 1, n_pl - 1)) == (r1 := min((getattr(nd, "end_lineno", None) or nd.lineno) - 1, n_pl - 1)) else (_slc(r0, nd.col_offset, None) + "".join(phys_lines[r0 + 1 : r1]) + _slc(r1, None, getattr(nd, "end_col_offset", None)))
    def _cparts(nd: ast.Constant) -> tuple[list[str], bool]:
        val, seg = (nd.value.decode("latin-1") if isinstance(nd.value, bytes) else nd.value), _nsrc(nd)
        try: return (ps, True) if (seg.count('"') + seg.count("'") >= 4 and not (seg[:3] in ('"""', "'''") and seg.endswith(seg[:3]) and seg.count(seg[:3]) == 2) and len(ps := [_dec_py_str(t.string) for t in tokenize.generate_tokens(io.StringIO(seg).readline) if t.type == tokenize.STRING]) >= 2) else ([val], ("\\" in seg))
        except (tokenize.TokenError, IndentationError, ValueError): return [val], ("\\" in seg)
    def _runs(root: ast.AST) -> tuple[list[tuple[list[str], list[ast.AST], bool]], bool]:
        runs, chunks, nds, esc, rct, lead_ok, saw_any, st = [], [], [], False, "", False, False, [(root, False)]
        def _cut() -> None: nonlocal chunks, nds, esc, rct; (runs.append((chunks, nds, esc)) if chunks else None); chunks, nds, esc, rct = [], [], False, ""
        while st:
            cur, in_js = st.pop()
            if cur is None: (_cut() if rct == "b" else None)
            elif isinstance(cur, tuple) or (isinstance(cur, ast.Constant) and isinstance(cur.value, (str, bytes))):
                ct, ch, sn, he = cur if isinstance(cur, tuple) else ("s" if isinstance(cur.value, str) else "b", (cp := _cparts(cur))[0], cur, cp[1])
                (_cut() if (rct and ct != rct) else None); lead_ok, saw_any, rct, esc = lead_ok or ((not saw_any) and not (in_js and ct != "s")), True, ct, esc or he; chunks.extend(ch); nds.append(sn)
            elif isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add): st.extend(((cur.right, in_js), (cur.left, in_js)))
            elif isinstance(cur, ast.NamedExpr) and (is_c.get(id(cur.value)) or _is_mix(cur.value)): (((_cut() if (rct and ct != rct) else None), nds.append(cur)) if (ct := is_c.get(id(cur.value))) else None); st.append((cur.value, in_js))
            elif _fv_go(cur): (_cut() if rct == "b" else None); st.extend(((None, True), (cur.value, True)))
            elif isinstance(cur, ast.JoinedStr): jk = (cur.lineno, cur.col_offset, getattr(cur, "end_lineno", cur.lineno) or cur.lineno, getattr(cur, "end_col_offset", -1) or -1); he = jhe[jk] if jk in jhe else jhe.setdefault(jk, ("\\" in (seg := _nsrc(cur))) or (seg.count('"') + seg.count("'") >= 4)); st.extend((("s", [v.value], v, he), True) if (isinstance(v, ast.Constant) and isinstance(v.value, str)) else (v, True) for v in reversed(cur.values))
            else: _cut(); saw_any = True
        _cut(); return runs, lead_ok
    _is_astr, _is_atgt = (lambda nd: bool(is_c.get(id(nd)) and (rs := _runs(nd)[0]) and _AUTH_KEY_RE.search("".join(rs[0][0]).strip()))), (lambda t: (isinstance(t, ast.Name) and bool(_AUTH_KEY_RE.search(t.id))) or (isinstance(t, ast.Attribute) and bool(_AUTH_KEY_RE.search(t.attr))) or (isinstance(t, ast.Subscript) and _is_astr(t.slice)))
    has_atgt: set[int] = set(); [has_atgt.add(id(nd)) for nd in order if _is_atgt(nd) or (isinstance(nd, (ast.Tuple, ast.List)) and any(id(e) in has_atgt for e in nd.elts)) or (isinstance(nd, ast.Starred) and id(nd.value) in has_atgt)]
    def _chk_auth(snodes: list[ast.AST], vnd: ast.AST) -> None:
        if (vid := id(vnd)) not in chk_a:
            hit, bs = False, [vnd]
            while bs:
                if isinstance(b := bs.pop(), (ast.NamedExpr, ast.IfExp, ast.BoolOp)): bs.extend((b.value,) if isinstance(b, ast.NamedExpr) else ((b.orelse, b.body) if isinstance(b, ast.IfExp) else reversed(b.values)))
                elif (rl := _runs(b))[1] and rl[0] and _buf_has_secret(["Authorization: ", *rl[0][0][0]], is_test=is_test): hit = True; [hits.update(_span(s)) for s in rl[0][0][1]]
            chk_a[vid] = hit
        if chk_a[vid]: [hits.update(_span(s)) for s in snodes if hasattr(s, "lineno")]
    def _fv_elts(v: ast.AST) -> tuple[list[ast.AST], list[int]]:
        if (vid := id(v)) not in flat_v:
            ve, q = [], list(reversed(v.elts))
            while q:
                if isinstance(e := q.pop(), ast.Starred):
                    ev = e.value
                    while isinstance(ev, ast.NamedExpr): ev = ev.value
                    (q.extend(reversed(ev.elts)) if isinstance(ev, (ast.Tuple, ast.List)) else ve.append(e))
                else: ve.append(e)
            flat_v[vid] = (ve, [i for i, e in enumerate(ve) if isinstance(e, ast.Starred)])
        return flat_v[vid]
    def _pair_assign(t0: ast.AST, v0: ast.AST) -> None:
        if id(t0) not in has_atgt: return
        st: list[tuple[ast.AST, ast.AST | None, list[ast.AST] | None, int, int, list[int] | None]] = [(t0, v0, None, 0, 0, None)]
        while st:
            t, v, ve, lo, hi, va = st.pop()
            while v is not None and isinstance(v, ast.NamedExpr): v = v.value
            if _is_atgt(t): (_chk_auth([t], v) if v is not None else None); continue
            if not isinstance(t, (ast.Tuple, ast.List)) or (ve is None and not isinstance(v, (ast.Tuple, ast.List))): continue
            if ve is None: ve, va = _fv_elts(v); lo, hi = 0, len(ve)
            ti, i0, i1, m, nt = [i for i, e in enumerate(t.elts) if isinstance(e, ast.Starred)], bisect.bisect_left(va, lo), bisect.bisect_left(va, hi), hi - lo, len(t.elts)
            if i0 == i1 and not ti and nt == m: st.extend((e, ve[lo + j], None, 0, 0, None) for j, e in enumerate(t.elts) if id(e) in has_atgt)
            elif i0 == i1 and len(ti) == 1 and m >= nt - 1: k, tl = ti[0], nt - 1 - ti[0]; st.extend((*((t.elts[j], ve[lo + j], None, 0, 0, None) for j in range(k) if id(t.elts[j]) in has_atgt), *((t.elts[k + 1 + j], ve[hi - tl + j], None, 0, 0, None) for j in range(tl) if id(t.elts[k + 1 + j]) in has_atgt), *(((t.elts[k].value, None, ve, lo + k, hi - tl, va),) if id(t.elts[k].value) in has_atgt else ())))
            elif i0 != i1 and len(ti) <= 1 and (ti or m - (i1 - i0) <= nt): r0, r1, k, tl = va[i0] - lo, hi - 1 - va[i1 - 1], (ti[0] if ti else nt), ((nt - 1 - ti[0]) if ti else nt); p, s = min(r0, k), min(r1, tl); st.extend((*((t.elts[j], ve[lo + j], None, 0, 0, None) for j in range(p) if id(t.elts[j]) in has_atgt), *((t.elts[nt - s + j], ve[hi - s + j], None, 0, 0, None) for j in range(s) if id(t.elts[nt - s + j]) in has_atgt), *(((t.elts[k].value, None, ve, lo + min(k, r0), hi - min(tl, r1), va),) if (ti and id(t.elts[k].value) in has_atgt) else ())))
    for nd in order:
        if id(nd) not in absorbed and (is_c.get(id(nd)) or _is_mix(nd)): [([hits.update(_span(s)) for s in nds] if ((len(ch) >= 2 or he) and _buf_has_secret(ch, is_test=is_test)) else None) for ch, nds, he in _runs(nd)[0]]
        if isinstance(nd, ast.Assign): [_pair_assign(t, nd.value) for t in nd.targets]
        elif (isinstance(nd, (ast.AnnAssign, ast.NamedExpr)) and nd.value is not None and _is_atgt(nd.target)) or (isinstance(nd, ast.keyword) and nd.arg and _AUTH_KEY_RE.search(nd.arg)): _chk_auth([nd.target if hasattr(nd, "target") else nd], nd.value)
        elif isinstance(nd, ast.Dict) or (isinstance(nd, (ast.Tuple, ast.List)) and len(nd.elts) == 2): [_chk_auth([k], v) for k, v in (zip(nd.keys, nd.values) if isinstance(nd, ast.Dict) else [(nd.elts[0], nd.elts[1])]) if k is not None and _is_astr(k)]
        elif isinstance(nd, ast.arguments): pos = [*nd.posonlyargs, *nd.args]; [_chk_auth([a], d) for a, d in (*zip(pos[len(pos) - len(nd.defaults) :], nd.defaults), *zip(nd.kwonlyargs, nd.kw_defaults)) if d is not None and _AUTH_KEY_RE.search(a.arg)]
    return hits
def _tok_concat_hits(phys_lines: list[str], phys_starts: list[int], base: int, sp_starts: list[int], *, is_test: bool) -> tuple[set[int], int | None, bool]:
    hits, buf, span, has_esc, f_stack, plus_p, closed_p, str_d, prev_call, auth_ctx, auth_span, last_row, err_row, is_ind, n_p, it = set(), [], [], False, [], False, False, 0, False, 0, [], 0, None, False, len(phys_lines), iter(range(base, len(phys_lines)))
    _trng = lambda tok: range(bisect.bisect_right(sp_starts, o0 := phys_starts[min(base + tok.start[0] - 1, n_p - 1)] + tok.start[1]), bisect.bisect_right(sp_starts, max(o0, phys_starts[min(base + tok.end[0] - 1, n_p - 1)] + tok.end[1] - 1)) + 1)
    def _flush() -> tuple[bool, list[int]]:
        nonlocal has_esc
        if not buf: return False, []
        if ((len(buf) >= 2 or has_esc) and _buf_has_secret(buf, is_test=is_test)) or (auth_ctx == 2 and _buf_has_secret(["Authorization: ", *buf], is_test=is_test) and (hits.update(auth_span) or True)): hits.update(span)
        was_a, prev_s = (auth_ctx != 2) and bool(_AUTH_KEY_RE.search("".join(buf).strip())), list(span); buf.clear(); span.clear(); has_esc = False; return was_a, prev_s
    try:
        for tok in tokenize.generate_tokens(lambda: phys_lines[i] if (i := next(it, -1)) >= 0 else ""):
            last_row = max(last_row, tok.end[0])
            if tok.type in (tokenize.STRING, _FS_START):
                (_flush() if closed_p else None); closed_p, str_d, plus_p, prev_call, (auth_ctx, auth_span) = False, (0 if closed_p else str_d), False, False, ((0, []) if auth_ctx == 1 else (auth_ctx, auth_span))
                ((has_esc := has_esc or ("\\" in tok.string)), buf.append(_dec_py_str(tok.string)), span.extend(_trng(tok))) if tok.type == tokenize.STRING else ((q := tok.string.lstrip("fFrRuUbB")), f_stack.append((q or '"', "r" in tok.string[: len(tok.string) - len(q)].lower())))
            elif tok.type in (_FS_MID, _FS_END): (f_stack.pop() if f_stack else None) if tok.type == _FS_END else ((q := (f_stack[-1] if f_stack else ('"', False))), (has_esc := has_esc or ((not q[1]) and "\\" in tok.string)), buf.append(_dec_fmid(tok.string, q[0], q[1])), span.extend(_trng(tok)))
            elif tok.type in (tokenize.NL, tokenize.COMMENT, tokenize.ENCODING): continue
            elif tok.type == tokenize.OP and not f_stack and ((tok.string == "+" and buf) or (tok.string == "(" and not prev_call and (not buf or plus_p)) or (tok.string == ")" and buf and str_d > 0)): plus_p, closed_p, prev_call, str_d = (True, False, False, str_d) if tok.string == "+" else ((plus_p, closed_p, prev_call, str_d + 1) if tok.string == "(" else (plus_p, True, True, str_d - 1))
            else: plus_p, closed_p, str_d = False, False, 0; was_a, prev_s = _flush(); op = tok.string if tok.type == tokenize.OP else ""; prev_call = (tok.type == tokenize.NAME and not keyword.iskeyword(tok.string)) or op in (")", "]"); auth_ctx, auth_span = ((2, prev_s) if op in (":", "=", ",") else ((1, prev_s) if op in (")", "]") else (0, []))) if was_a else ((1, list(_trng(tok))) if (tok.type == tokenize.NAME and _AUTH_KEY_RE.search(tok.string)) else ((2, auth_span) if (auth_ctx == 1 and op in (":", "=", ",")) else ((auth_ctx, auth_span) if (auth_ctx == 1 and op in (")", "]")) else (0, []))))
    except IndentationError as exc: err_row, is_ind = int(getattr(exc, "lineno", 0) or (last_row + 1)), True
    except (tokenize.TokenError, ValueError) as exc: err_row = None if (isinstance(exc, tokenize.TokenError) and "multi-line statement" in str(exc)) else (int(exc.args[1][0]) if (isinstance(exc, tokenize.TokenError) and len(exc.args) > 1 and isinstance(exc.args[1], tuple)) else (last_row + 1))
    finally: _flush()
    return hits, err_row, is_ind
def _diag_line_has_secret(body: str, *, is_test: bool) -> bool:
    b0, ts = body.rstrip("\r\n"), []
    try: ts = [t for t in tokenize.generate_tokens(io.StringIO(b0).readline) if t.type not in _SKIP_TK]
    except (tokenize.TokenError, IndentationError, ValueError): pass
    ends_c, (pre, suf) = bool(ts and ts[-1].type == tokenize.OP and ts[-1].string == ":"), _DIAG_WRAP.get(ts[0].string if (ts and ts[0].type == tokenize.NAME) else "", ("", "\n    pass\n"))
    return res if (res := next((bool(bh) for c in ([b0, pre + b0 + suf] if ends_c else [b0]) if (bh := _ast_secret_lines(c, _line_starts(c), *_phys_split(c), is_test=is_test)) is not None), None)) is not None else bool(_tok_concat_hits([b0], [0], 0, [0], is_test=is_test)[0])
def _ast_recover(phys_lines: list[str], text: str, sp_starts: list[int], phys_starts: list[int], *, is_test: bool) -> set[int]:
    out, q, seen, bud = set(), [(0, len(phys_lines))], {(0, len(phys_lines))}, 12
    while q and bud > 0:
        lo, hi = q.pop()
        if lo >= hi or not _has_py_secret_cand(seg := textwrap.dedent("".join(phys_lines[lo:hi]))) or (bud := bud - 1) < 0: continue
        try: ast.parse(seg)
        except SyntaxError as exc: e = max(1, min(int(exc.lineno or 1), hi - lo)); [seen.add(iv) or q.append(iv) for iv in ((lo + e, hi), (lo + e - 1, hi) if e > 1 else (0, 0), (lo, lo + e - 1)) if iv[0] < iv[1] and iv != (lo, hi) and iv not in seen]; continue
        except (ValueError, RecursionError, MemoryError): continue
        if bh := _ast_secret_lines(seg, _line_starts(seg), *_phys_split(seg), is_test=is_test): out.update((phys_to_sp_bounds(text, lo + 1, lo + 1, idx=(sp_starts, phys_starts))[0] - 1) + i for i in bh)
    return out
def py_concat_secret_lines(text: str, *, is_test: bool = False, _in_blk: bool = False) -> set[int]:
    if not text or not _has_py_secret_cand(text): return set()
    sp_starts, (phys_lines, phys_starts) = _line_starts(text), _phys_split(text)
    if (ast_h := _ast_secret_lines(text, sp_starts, phys_lines, phys_starts, is_test=is_test)) is not None: return ast_h
    n_p, hits, cur, blk_lns, blk_ix = len(phys_lines), _ast_recover(phys_lines, text, sp_starts, phys_starts, is_test=is_test), 0, [], []; suf_q, suf_a, suf_b, suf_bs, rq, ra, rb, rbs = [0] * n_p, [False] * n_p, [False] * n_p, [False] * n_p, 0, False, False, False
    for i in range(n_p - 1, -1, -1): low = phys_lines[i].lower(); rq += phys_lines[i].count('"') + phys_lines[i].count("'"); ra, rb, rbs = ra or ("authorization" in low), rb or ("bearer" in low or "%" in phys_lines[i]), rbs or ("\\" in phys_lines[i]); suf_q[i], suf_a[i], suf_b[i], suf_bs[i] = rq, ra, rb, rbs
    while cur < n_p and (suf_q[cur] >= 4 or (suf_q[cur] >= 2 and (suf_bs[cur] or (suf_a[cur] and suf_b[cur])))):
        h, err_r, is_ind = _tok_concat_hits(phys_lines, phys_starts, cur, sp_starts, is_test=is_test); hits.update(h)
        if err_r is None: (hits.update(tail_h) if (cur > 0 and (tail_h := _ast_secret_lines("".join(phys_lines[cur:]), sp_starts, phys_lines[cur:], phys_starts, line_base=cur, is_test=is_test)) is not None) else None); break
        cur += max(1, (err_r - 1) if is_ind else err_r)
    def _flush_blk() -> None:
        if len(blk_lns) >= 2 and _has_py_secret_cand(bt := textwrap.dedent("\n".join(blk_lns) + "\n")):
            bh = py_concat_secret_lines(bt, is_test=is_test, _in_blk=True)
            if not bh and (kw := bt.lstrip().split(None, 1)[0].rstrip(":")) in _DIAG_WRAP: pre, suf = _DIAG_WRAP[kw]; wb = pre + bt + suf; bh = {i - pre.count("\n") for i in (_ast_secret_lines(wb, _line_starts(wb), *_phys_split(wb), is_test=is_test) or set())}
            hits.update(blk_ix[i - 1] for i in bh if 1 <= i <= len(blk_ix))
        blk_lns.clear(); blk_ix.clear()
    for idx, ln in enumerate(text.splitlines(), 1):
        if m := (None if _in_blk else _PYTEST_DIAG_RE.match(ln)): mk = _DIAG_MK_RE.match(ln); blk_lns.append((" " * mk.end() + ln[mk.end() :]) if mk else ln[m.end() :]); blk_ix.append(idx)
        elif blk_lns: _flush_blk()
        if idx not in hits and _has_py_secret_cand(ln) and _diag_line_has_secret((ln[m.end() :] if m else ln).lstrip(), is_test=is_test): hits.add(idx)
    return (_flush_blk() or hits) if blk_lns else hits
line_index, phys_to_sp_bounds, phys_to_sp_lines = (lambda t: (_line_starts(t), [0, *(m.end() for m in re.finditer(r"\r\n|\n|\r", t))])), (lambda t, r0, r1, *, idx=None: (lambda ss, ps: (lambda o0: (bisect.bisect_right(ss, o0), bisect.bisect_right(ss, max(o0, (ps[r1] - 1) if r1 < len(ps) else max(o0, len(t) - 1)))))(ps[max(0, min(r0 - 1, len(ps) - 1))]))(*(line_index(t) if idx is None else idx))), (lambda t, r0, r1, *, idx=None: set(range((b := phys_to_sp_bounds(t, r0, r1, idx=idx))[0], b[1] + 1)))
_esc_char, _surrogates_to_space, _line_starts, safe_rel_key = (lambda c: f"\\x{o - 0xDC00:02x}" if 0xDC80 <= (o := ord(c)) <= 0xDCFF else (f"\\u{o:04x}" if 0xD800 <= o <= 0xDFFF else c)), (lambda s: "".join(" " if 0xD800 <= ord(c) <= 0xDFFF else c for c in s)), (lambda t: (lambda p: [p[0] - len(ln) for ln in t.splitlines(keepends=True) if not p.__setitem__(0, p[0] + len(ln))] or [0])([0])), (lambda s: safe_utf8(s) if "\\" not in s else "".join("\\\\" if c == "\\" else _esc_char(c) for c in s))
def safe_utf8(s: str) -> str:
    try: return s if (s.encode("utf-8") or True) else s
    except UnicodeEncodeError: return "".join(_esc_char(c) for c in s)
def _rethrow(e: BaseException) -> bool: raise e
def is_link_or_junction(p: Path, *, raise_oserror: bool = False) -> bool:
    try: return True if p.is_symlink() else bool((rp := getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)) and (getattr(os.lstat(p), "st_file_attributes", 0) & rp))
    except FileNotFoundError: return False
    except OSError as exc: return _rethrow(exc) if raise_oserror else False
def iter_md_links(line: str) -> list[str]:
    out, i, n = [], 0, len(line)
    while (pos := line.find("](", i)) >= 0:
        if (pos > 0 and line[pos - 1] == "\\") or (lb := line.rfind("[", 0, pos)) < 0 or (lb > 0 and line[lb - 1] == "!"): i = pos + 2; continue
        j, depth, in_q = pos + 2, 1, ""
        while j < n and depth > 0: ch = line[j]; in_q, depth, j = (in_q, depth, j + 2) if (ch == "\\" and j + 1 < n) else ((("" if ch == in_q else in_q) if in_q else (ch if (ch in ('"', "'") and j > pos + 2 and line[j - 1].isspace()) else "")), (depth + (0 if in_q else (1 if ch == "(" else (-1 if ch == ")" else 0)))), j + 1)
        if depth == 0 and (body := line[pos + 2 : j - 1].strip()):
            k = 0
            while not body.startswith("<") and k < len(body) and not body[k].isspace(): k += 2 if (body[k] == "\\" and k + 1 < len(body)) else 1
            out.append(_MD_ESC_RE.sub(r"\1", body[1:].split(">", 1)[0] if body.startswith("<") else body[:k]))
        i = j
    return out
def _unquote_mapped(text: str) -> tuple[str, list[int]]:
    chars, idx_map, i, n = [], [], 0, len(text)
    while i < n:
        if text[i] == "%" and i + 2 < n and text[i + 1] in _HEX and text[i + 2] in _HEX:
            b0, start_i, i = int(text[i + 1 : i + 3], 16), i, i + 3
            if b0 < 0x80: chars.append(chr(b0)); idx_map.append(start_i); continue
            bs = bytearray([b0])
            while i + 2 < n and text[i] == "%" and text[i + 1] in _HEX and text[i + 2] in _HEX and (bx := int(text[i + 1 : i + 3], 16)) >= 0x80: bs.append(bx); i += 3
            dec = bs.decode("utf-8", errors="replace"); chars.append(dec); idx_map.extend([start_i] * len(dec))
        else: chars.append(text[i]); idx_map.append(i); i += 1
    return "".join(chars), idx_map
def _expand_ivs(ivs: list[tuple[int, int]]) -> set[int]:
    if not ivs: return set()
    out, (s_lo, s_hi) = set(), (s := sorted(ivs))[0]
    for lo, hi in s[1:]: (s_hi := max(s_hi, hi)) if lo <= s_hi + 1 else (out.update(range(s_lo, s_hi + 1)), (s_lo := lo), (s_hi := hi))
    return out | set(range(s_lo, s_hi + 1))
def _secret_line_flags(text: str, *, is_test: bool = False, _py: bool = True) -> tuple[set[int], set[int]]:
    if not text: return set(), set()
    starts, hit_ivs, full_ivs, sp = _line_starts(text), [], [], _surrogates_to_space(text)
    for view_s, imap, is_raw in [(text, None, True)] + ([(sp, None, False)] if sp != text else []) + ([(u[0], u[1], False)] if ("%" in sp and (u := _unquote_mapped(sp))) else []):
        max_end, prev_iv, prev_full = -1, (0, -1), False
        for ms, me in _iter_secret_matches(view_s, None, is_test=is_test):
            lo_i, hi_i = (imap[ms], imap[max(ms, me - 1)]) if imap is not None else (ms, max(ms, me - 1)); iv, is_f = (ln_lo := bisect.bisect_right(starts, lo_i), ln_hi := bisect.bisect_right(starts, hi_i)), False; hit_ivs.append(iv)
            if ms < max_end: full_ivs.extend(([prev_iv] if (not prev_full and prev_iv[0] <= prev_iv[1]) else []) + [iv]); prev_full = is_f = True
            elif (not is_raw) or ln_lo != ln_hi: full_ivs.append(iv); is_f = True
            if me > max_end: max_end, prev_iv, prev_full = me, iv, is_f
    py_h = py_concat_secret_lines(text, is_test=is_test) if (_py and _has_py_secret_cand(text)) else set(); return (_expand_ivs(hit_ivs) | py_h), (_expand_ivs(full_ivs) | py_h)
secret_lines_in_text, has_secret_raw, public_path, has_home_path, _repl_home, _eol, _redact_lns = (lambda t, *, is_test=False, _py=True: _secret_line_flags(t, is_test=is_test, _py=_py)[0]), (lambda s, *, is_test=False, _py=True: bool(secret_lines_in_text(s, is_test=is_test, _py=_py))), (lambda r: "<REDACTED_SECRET>" if has_secret_raw(r, is_test=False) else safe_utf8(r)), (lambda s: bool(HOME_PATH_RE.search(s) or ("%" in s and HOME_PATH_RE.search(unquote(s))))), (lambda m: "<REDACTED_HOME>/" if m.group(0).endswith(("/", "\\")) else "<REDACTED_HOME>"), (lambda ln: "\r\n" if ln.endswith("\r\n") else ("\n" if ln.endswith("\n") else ("\r" if ln.endswith("\r") else ""))), (lambda s, hit_lns: "".join(("<REDACTED_SECRET>" + _eol(ln)) if i in hit_lns else ln for i, ln in enumerate(s.splitlines(keepends=True), 1)) if (s and hit_lns) else s)
def scrub_secrets(text: str, *, _py: bool = True) -> tuple[str, int]:
    if not text or not (sec_lns := (sf := _secret_line_flags(text, is_test=False, _py=_py))[0]): return text, 0
    full_lns, out_lns, n_red = sf[1], [], 0
    for idx, ln in enumerate(text.splitlines(keepends=True), 1):
        if idx not in sec_lns: out_lns.append(ln); continue
        eol, body = (e := _eol(ln)), (ln[: len(ln) - len(e)] if e else ln); ok_p = idx not in full_lns and "%" not in body and SECRET_RE.search(body) and (cn := SECRET_RE.subn("<REDACTED_SECRET>", body))[1] > 0 and not has_secret_raw(cn[0], is_test=False, _py=_py); out_lns.append((cn[0] if ok_p else "<REDACTED_SECRET>") + eol); n_red += (cn[1] if ok_p else 1)
    res = "".join(out_lns); rem = secret_lines_in_text(res, is_test=False, _py=_py); res, n_red = (_redact_lns(res, rem), n_red + len(rem)) if rem else (res, n_red)
    return ("<REDACTED_SECRET>", n_red + 1) if (rem and has_secret_raw(res, is_test=False, _py=_py)) else (res, n_red)
def scrub_text(text: str, *, _py: bool = True) -> tuple[str, int]:
    out, n1, c = *scrub_secrets(text, _py=_py), [0]
    if "%" in out and HOME_PATH_RE.search(unquote(out)): out = _ENC_TOK_RE.sub(lambda m: "<REDACTED_HOME>" if ("%" in (t := m.group(0)) and HOME_PATH_RE.search(unquote(t)) and not c.__setitem__(0, c[0] + 1)) else m.group(0), out)
    out, n2 = HOME_PATH_RE.subn(_repl_home, out); return out, (n1 + c[0] + n2)
def scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, str): return ("<REDACTED_SECRET>" if has_secret_raw(obj, is_test=False) else safe_utf8(obj)) if any(0xD800 <= ord(c) <= 0xDFFF for c in obj) else scrub_secrets(obj)[0]
    if not isinstance(obj, dict): return [scrub_json_obj(x) for x in obj] if isinstance(obj, list) else obj
    out: dict[str, Any] = {}
    for k, v in obj.items(): bk = scrub_json_obj(str(k)); out[next(c for c in (bk, *(f"{bk}#{i}" for i in range(2, len(out) + 3))) if c not in out)] = scrub_json_obj(v)
    return out
def _res_inside(p: Path, root: Path, raise_oserror: bool) -> bool:
    try: return p.resolve().is_relative_to(root)
    except (FileNotFoundError, ValueError, RuntimeError): return False
    except OSError as exc: return _rethrow(exc) if raise_oserror else False
def has_link_below(p: Path, root: Path) -> bool:
    try: rel_parts, cur = p.relative_to(root).parts, root; return any(is_link_or_junction(cur := cur / part) for part in rel_parts)
    except ValueError: return True
def path_stays_inside(p: Path, root: Path, *, raise_oserror: bool = False) -> bool:
    try: rel_parts, cur = p.relative_to(root).parts, root; return _res_inside(p, root, raise_oserror) if not any((is_link_or_junction(cur := cur / part, raise_oserror=True) if raise_oserror else is_link_or_junction(cur)) and not _res_inside(cur, root, raise_oserror) for part in rel_parts) else False
    except ValueError: return False
def scrub_streams(stdout: str | None, stderr: str | None) -> str:
    a, b = (stdout or "").strip(), (stderr or "").strip(); j_hits, n_a, n_b = (secret_lines_in_text(f"{a}\n{b}", is_test=False) if (a and b) else set()), len(a.splitlines()), len(b.splitlines()); s1, s2 = (_redact_lns(scrub_text(a)[0], {i for i in j_hits if i <= n_a}) if a else ""), (_redact_lns(scrub_text(b)[0], {i - n_a for i in j_hits if i > n_a}) if b else "")
    if a and b and j_hits and (len(s1.splitlines()) != n_a or len(s2.splitlines()) != n_b): s1, s2 = ("<REDACTED_SECRET>" if any(i <= n_a for i in j_hits) else s1), ("<REDACTED_SECRET>" if any(i > n_a for i in j_hits) else s2)
    return scrub_text(joined)[0] if (joined := "\n".join(x for x in (s1, s2) if x)) else ""
def _check_target_file(p: Path, label: Path) -> str | None:
    try: return f"pack target refuses symlink/junction: {label}" if is_link_or_junction(p) else (f"pack target is not a regular file: {label}" if (p.exists() and not p.is_file()) else (f"pack target has multiple hardlinks (refusing shared inode): {label}" if (p.exists() and os.lstat(p).st_nlink > 1) else None))
    except OSError as exc: return f"pack target unreadable: {exc}"
def _safe_res(p: Path) -> Path | None:
    try: return p.resolve()
    except (OSError, RuntimeError): return None
def validate_pack_target(out_path: Path, repo_root: Path | None = None, repo_raw: Path | None = None) -> tuple[Path | None, str | None]:
    try:
        raw, anc = out_path.expanduser(), out_path.expanduser().parent
        if err := ((f"pack target is not a regular file: {out_path}" if raw.name in ("", ".", "..") else None) or _check_target_file(raw, out_path) or (f"pack parent is a dangling symlink: {out_path}" if (is_link_or_junction(anc) and not anc.exists()) else None)): return None, err
        while not anc.exists() and anc.parent != anc: anc = anc.parent
        if anc.exists() and not anc.is_dir(): return None, f"pack parent is not a directory: {out_path}"
        if err := _check_target_file(final_target := (real_parent := raw.parent.resolve()) / raw.name, out_path): return None, err
        if repo_root is not None:
            rr, syn_abs, raw_full = repo_root.expanduser().resolve(), Path(os.path.abspath(str(raw))), (raw if raw.is_absolute() else (Path.cwd() / raw)); bases, entered, cur = {rr, Path(os.path.abspath(str(repo_root.expanduser())))} | ({Path(os.path.abspath(str(repo_raw.expanduser())))} if repo_raw is not None else set()), False, (Path(raw_full.anchor) if raw_full.anchor else Path("."))
            for part in raw_full.parts[1 if raw_full.anchor else 0 : -1]:
                if Path(os.path.normpath(str(cur := cur / part))) in bases or ((cur_res := _safe_res(cur)) is not None and cur_res == rr): entered = True; continue
                if (entered := entered or (cur_res is not None and cur_res.is_relative_to(rr))) and is_link_or_junction(cur) and (cur_res is None or not cur_res.is_relative_to(rr)): return None, f"pack parent link/junction escapes repository: {out_path}"
            if (entered or any(syn_abs.is_relative_to(b) for b in bases)) and not real_parent.is_relative_to(rr): return None, f"pack resolved parent escapes repository: {out_path}"
        return final_target, None
    except (OSError, RuntimeError, ValueError) as exc: return None, f"invalid pack target: {exc}"
