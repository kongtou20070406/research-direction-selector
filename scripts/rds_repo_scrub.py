"""Shared secret/path scrubbing, UTF-8 key encoding, Markdown link parsing, and safe target validation (stdlib only)."""
from __future__ import annotations
import ast, bisect, io, keyword, os, re, stat, sys, tokenize  # noqa: E401
from pathlib import Path
from typing import Any
from urllib.parse import unquote
sys.dont_write_bytecode = True
_SECRET_BODY = r"(?:sk-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{20,}|gh[pous]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))[A-Za-z0-9._~+/=-]{4,}|(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-]))"
SECRET_RE = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2})|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4}))" + _SECRET_BODY)
_OVERLAP_ANCHOR_RE = re.compile(r"(?=(?i:Authorization|Bearer)|sk-|hf_|gh[pous]_|github_pat_|glpat-|xox[baprs]-|AIza|AKIA)")
_LEFT_OK_RE, _AUTH_KEY_RE = re.compile(r"(?:^|[^A-Za-z0-9]|%[0-9A-Fa-f]{2}|\\x[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4})$"), re.compile(r"(?:^|[^A-Za-z0-9])authorization$", re.I)
_UNANCHORED_PH_RE, _PREFIX_PH_RE = re.compile(r"(?:1234567890|abcdefghij|placeholder|00000000)", re.I), re.compile(r"(?:sk|hf|gh[pous])[-_](?:test|fake|dummy|example)", re.I)
_AUTH_HDR_RE, _B64_RE, _AKIA_RE = re.compile(r"(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))"), re.compile(r"[A-Za-z0-9._~+/=-]+"), re.compile(r"AKIA[0-9A-Z]{16}")
_BEARER_RE = re.compile(r"(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-])")
_TOK_SPECS = (("sk-", re.compile(r"sk-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("hf_", re.compile(r"hf_"), re.compile(r"[A-Za-z0-9]+"), 20), ("gh_", re.compile(r"gh[pous]_"), re.compile(r"[A-Za-z0-9]+"), 20), ("ghp", re.compile(r"github_pat_"), re.compile(r"[A-Za-z0-9_]+"), 20), ("glp", re.compile(r"glpat-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("xox", re.compile(r"xox[baprs]-"), re.compile(r"[A-Za-z0-9-]+"), 16), ("aiz", re.compile(r"AIza"), re.compile(r"[0-9A-Za-z_-]+"), 30))
HOME_PATH_RE = re.compile(r"(?i:[A-Za-z]:[/\\]{1,4}u" + r"sers[/\\]{1,4}(?:[^/\\:*?\"<>|\r\n]{1,40}[/\\]|[^\s/\\\"'`:,;\]>)|\[{}*?<]+))|(?:/U" + r"sers/|/ho" + r"me/)[^\s/\\\"'`:,;\]>)|\[{}*?<]+/?")
_ENC_TOK_RE, _MD_ESC_RE, _HEX = re.compile(r"[^\s\"'`<>()\[\]{}]+"), re.compile(r"\\([()\[\] ])"), frozenset("0123456789abcdefABCDEF")
_FS_START, _FS_MID, _FS_END = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_MIDDLE", -1), getattr(tokenize, "FSTRING_END", -1)
_PYTEST_DIAG_RE, _SKIP_TK = re.compile(r"^[ \t]*(?:E[ \t]+(?:>[ \t]+)?|>{1,3}[ \t]+|\.{3}[ \t]+)"), frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING, tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT})
def _has_py_secret_cand(s: str) -> bool: return (qc := s.count('"') + s.count("'")) >= 4 or (qc >= 2 and ("\\" in s or ("authorization" in s.lower() and ("bearer" in s.lower() or "%" in s))))
def _dec_fmid(mid: str, q: str, is_raw: bool) -> str:
    try: return mid if (is_raw or "\\" not in mid) else (v if isinstance((v := ast.literal_eval(q + mid + q)), str) else mid)
    except (SyntaxError, ValueError): return mid
def _dec_py_str(tok_s: str) -> str:
    try: v = ast.literal_eval(tok_s); return v.decode("latin-1") if isinstance(v, bytes) else (v if isinstance(v, str) else "")
    except (SyntaxError, ValueError):
        try:
            if isinstance((nd := ast.parse(tok_s, mode="eval").body), ast.JoinedStr) and all(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in nd.values): return "".join(x.value for x in nd.values)
        except SyntaxError: pass
        s = tok_s.lstrip("rRfFbBuU"); return next((s[len(q) : -len(q)] for q in ('"""', "'''", '"', "'") if len(s) >= 2 * len(q) and s.startswith(q) and s.endswith(q)), "")
def _iter_secret_matches(vs: str, v_offs: set[int] | None, *, is_test: bool):
    fam_state: dict[str, tuple[int, int, bool]] = {}
    for am in _OVERLAP_ANCHOR_RE.finditer(vs):
        p = am.start(); c0 = vs[p]
        if not ((v_offs is not None and p in v_offs) or _LEFT_OK_RE.search(vs, max(0, p - 6), p)): continue
        if c0 in "Bb" or (c0 == "A" and vs.startswith("AKIA", p)):
            if (m := (_BEARER_RE if c0 in "Bb" else _AKIA_RE).match(vs, p)) and not (is_test and _UNANCHORED_PH_RE.search(vs, p, m.end())): yield p, m.end()
        elif (spec := ("auth", hm.end(), _B64_RE, 4) if (c0 in "Aa" and (hm := _AUTH_HDR_RE.match(vs, p))) else next(((fk, pm.end(), bre, mb) for fk, pre, bre, mb in _TOK_SPECS if (pm := pre.match(vs, p))), None)) is not None:
            fk, h_end, bre, mb = spec; end, lph, emitted = fam_state.get(fk, (-1, -1, False))
            if h_end > end: bm = bre.match(vs, h_end); end, emitted = (bm.end() if bm else h_end), False; lph = max((phm.start() for phm in _UNANCHORED_PH_RE.finditer(vs, p, end)), default=-1) if (is_test and (end - h_end) >= mb) else -1; fam_state[fk] = (end, lph, False)
            if not (emitted or (end - h_end) < mb or (is_test and (p <= lph or _PREFIX_PH_RE.match(vs, p)))): fam_state[fk] = (end, lph, True); yield p, end
def _buf_has_secret(buf: list[str], *, is_test: bool) -> bool:
    joined, pos = "".join(buf), 0; b_offs = {0, *(pos := pos + len(c) for c in buf)}; sp = _surrogates_to_space(joined)
    views: list[tuple[str, set[int]]] = [(joined, b_offs)] + ([(sp, b_offs)] if sp != joined else []) + ([(u[0], {j for j, oi in enumerate(u[1]) if oi in b_offs and (j == 0 or u[1][j - 1] != oi)})] if ("%" in sp and (u := _unquote_mapped(sp))) else [])
    return any(next(_iter_secret_matches(vs, v_offs, is_test=is_test), None) is not None for vs, v_offs in views)
def _ast_secret_lines(text: str, sp_starts: list[int], phys_lines: list[str], phys_starts: list[int], *, line_base: int = 0, is_test: bool) -> set[int] | None:
    try: tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError): return None
    idx, hits, is_c, absorbed, order, stk, n_pl, chk_a, bcache = (sp_starts, phys_starts), set(), {}, set(), [], [(tree, False)], len(phys_lines), {}, {}
    while stk: nd, seen = stk.pop(); (order.append(nd) if seen else (stk.append((nd, True)), stk.extend((ch, False) for ch in ast.iter_child_nodes(nd) if not (isinstance(nd, ast.JoinedStr) and isinstance(ch, ast.Constant)))))
    _is_mix = lambda nd: isinstance(nd, (ast.JoinedStr, ast.NamedExpr)) or (isinstance(nd, ast.BinOp) and isinstance(nd.op, ast.Add))
    _fv_ok = lambda nd: isinstance(nd, ast.FormattedValue) and nd.conversion in (-1, 115) and (nd.format_spec is None or (isinstance(nd.format_spec, ast.JoinedStr) and not nd.format_spec.values))
    _fv_go = lambda nd: _fv_ok(nd) and is_c.get(id(nd.value)) != "b" and (is_c.get(id(nd.value)) == "s" or _is_mix(nd.value))
    for nd in order:
        if isinstance(nd, ast.Constant) and isinstance(nd.value, (str, bytes)): is_c[id(nd)] = "s" if isinstance(nd.value, str) else "b"
        elif _fv_go(nd): (is_c.__setitem__(id(nd), "s") if is_c.get(id(nd.value)) == "s" else None); absorbed.add(id(nd.value))
        elif isinstance(nd, ast.JoinedStr): (is_c.__setitem__(id(nd), "s") if nd.values and all((isinstance(v, ast.Constant) and isinstance(v.value, str)) or (isinstance(v, ast.FormattedValue) and is_c.get(id(v)) == "s") for v in nd.values) else None); absorbed.update(id(v) for v in nd.values if _fv_ok(v))
        elif isinstance(nd, ast.BinOp) and isinstance(nd.op, ast.Add): (is_c.__setitem__(id(nd), ct) if (ct := is_c.get(id(nd.left))) and ct == is_c.get(id(nd.right)) else None); absorbed.update((id(nd.left), id(nd.right)))
        elif isinstance(nd, ast.NamedExpr): (is_c.__setitem__(id(nd), ct) if (ct := is_c.get(id(nd.value))) else None); (absorbed.add(id(nd.value)) if (is_c.get(id(nd.value)) or _is_mix(nd.value)) else None)
    _span = lambda nd: phys_to_sp_lines(text, line_base + nd.lineno, line_base + (getattr(nd, "end_lineno", None) or nd.lineno), idx=idx)
    _slc = lambda r, a, b: phys_lines[r][a:b] if phys_lines[r].isascii() else (bcache[r] if r in bcache else bcache.setdefault(r, phys_lines[r].encode("utf-8")))[a:b].decode("utf-8", errors="replace")
    _nsrc = lambda nd: _slc(r0, nd.col_offset, getattr(nd, "end_col_offset", None)) if (r0 := min(nd.lineno - 1, n_pl - 1)) == (r1 := min((getattr(nd, "end_lineno", None) or nd.lineno) - 1, n_pl - 1)) else (_slc(r0, nd.col_offset, None) + "".join(phys_lines[r0 + 1 : r1]) + _slc(r1, None, getattr(nd, "end_col_offset", None)))
    def _cparts(nd: ast.Constant) -> tuple[list[str], bool]:
        val, seg = (nd.value.decode("latin-1") if isinstance(nd.value, bytes) else nd.value), _nsrc(nd)
        try: return (ps, True) if (seg.count('"') + seg.count("'") >= 4 and not (seg[:3] in ('"""', "'''") and seg.endswith(seg[:3]) and seg.count(seg[:3]) == 2) and len(ps := [_dec_py_str(t.string) for t in tokenize.generate_tokens(io.StringIO(seg).readline) if t.type == tokenize.STRING]) >= 2) else ([val], ("\\" in seg))
        except (tokenize.TokenError, IndentationError, ValueError): return [val], ("\\" in seg)
    def _runs(root: ast.AST) -> tuple[list[tuple[list[str], list[ast.AST], bool]], bool]:
        runs, chunks, nds, esc, rct, lead_ok, saw_any, st = [], [], [], False, "", False, False, [(root, None)]
        def _cut() -> None: nonlocal chunks, nds, esc, rct; (runs.append((chunks, nds, esc)) if chunks else None); chunks, nds, esc, rct = [], [], False, ""
        while st:
            cur, req = st.pop()
            if isinstance(cur, tuple) or (isinstance(cur, ast.Constant) and isinstance(cur.value, (str, bytes))):
                ct, ch, sn, he = cur if isinstance(cur, tuple) else ("s" if isinstance(cur.value, str) else "b", (cp := _cparts(cur))[0], cur, cp[1])
                if (req and ct != req) or (rct and ct != rct): _cut()
                if req and ct != req: saw_any = True; continue
                lead_ok, saw_any, rct, esc = lead_ok or (not saw_any), True, ct, esc or he; chunks.extend(ch); nds.append(sn)
            elif isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add): st.extend(((cur.right, req), (cur.left, req)))
            elif isinstance(cur, ast.NamedExpr) and (is_c.get(id(cur.value)) or _is_mix(cur.value)): (((_cut() if (rct and ct != rct) else None), nds.append(cur)) if (ct := is_c.get(id(cur.value))) and (not req or ct == req) else None); st.append((cur.value, req))
            elif _fv_go(cur): esc = True; st.append((cur.value, "s"))
            elif isinstance(cur, ast.JoinedStr) and req != "b": seg = _nsrc(cur); he = ("\\" in seg) or (seg.count('"') + seg.count("'") >= 4); st.extend((("s", [v.value], v, he), "s") if (isinstance(v, ast.Constant) and isinstance(v.value, str)) else (v, "s") for v in reversed(cur.values))
            else: _cut(); saw_any = True
        _cut(); return runs, lead_ok
    _is_astr = lambda nd: bool(is_c.get(id(nd)) and (rs := _runs(nd)[0]) and _AUTH_KEY_RE.search("".join(rs[0][0]).strip()))
    _is_atgt = lambda t: (isinstance(t, ast.Name) and bool(_AUTH_KEY_RE.search(t.id))) or (isinstance(t, ast.Attribute) and bool(_AUTH_KEY_RE.search(t.attr))) or (isinstance(t, ast.Subscript) and _is_astr(t.slice))
    def _chk_auth(snodes: list[ast.AST], vnd: ast.AST) -> None:
        if (vid := id(vnd)) not in chk_a: rs, lok = _runs(vnd); chk_a[vid] = bool(lok and rs and _buf_has_secret(["Authorization: ", *rs[0][0]], is_test=is_test)); ([hits.update(_span(s)) for s in rs[0][1]] if chk_a[vid] else None)
        if chk_a[vid]: [hits.update(_span(s)) for s in snodes if hasattr(s, "lineno")]
    def _pair_assign(t0: ast.AST, v0: ast.AST) -> None:
        st = [(t0, v0)]
        while st:
            t, v = st.pop()
            while isinstance(v, ast.NamedExpr): v = v.value
            if _is_atgt(t): _chk_auth([t], v)
            elif isinstance(t, (ast.Tuple, ast.List)) and isinstance(v, (ast.Tuple, ast.List)) and not any(isinstance(e, ast.Starred) for e in v.elts):
                si = [i for i, e in enumerate(t.elts) if isinstance(e, ast.Starred)]
                st.extend(zip(t.elts, v.elts) if (not si and len(t.elts) == len(v.elts)) else ((*zip(t.elts[: si[0]], v.elts[: si[0]]), *(zip(t.elts[si[0] + 1 :], v.elts[-tl:]) if (tl := len(t.elts) - 1 - si[0]) else ())) if (len(si) == 1 and len(v.elts) >= len(t.elts) - 1) else ()))
    for nd in order:
        if id(nd) not in absorbed and (is_c.get(id(nd)) or isinstance(nd, ast.JoinedStr) or (isinstance(nd, ast.BinOp) and isinstance(nd.op, ast.Add))): [([hits.update(_span(s)) for s in nds] if ((len(ch) >= 2 or he) and _buf_has_secret(ch, is_test=is_test)) else None) for ch, nds, he in _runs(nd)[0]]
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
                if tok.type == tokenize.STRING: has_esc = has_esc or ("\\" in tok.string); buf.append(_dec_py_str(tok.string)); span.extend(_trng(tok))
                else: q = tok.string.lstrip("fFrRuUbB"); f_stack.append((q or '"', "r" in tok.string[: len(tok.string) - len(q)].lower()))
            elif tok.type in (_FS_MID, _FS_END): (f_stack.pop() if f_stack else None) if tok.type == _FS_END else ((q := (f_stack[-1] if f_stack else ('"', False))), (has_esc := has_esc or ((not q[1]) and "\\" in tok.string)), buf.append(_dec_fmid(tok.string, q[0], q[1])), span.extend(_trng(tok)))
            elif tok.type in (tokenize.NL, tokenize.COMMENT, tokenize.ENCODING): continue
            elif tok.type == tokenize.OP and tok.string == "+" and buf and not f_stack: plus_p, closed_p, prev_call = True, False, False
            elif tok.type == tokenize.OP and tok.string == "(" and not f_stack and not prev_call and (not buf or plus_p): str_d += 1
            elif tok.type == tokenize.OP and tok.string == ")" and buf and not f_stack and str_d > 0: str_d -= 1; closed_p, prev_call = True, True
            else:
                plus_p, closed_p, str_d = False, False, 0; was_a, prev_s = _flush(); op = tok.string if tok.type == tokenize.OP else ""; prev_call = (tok.type == tokenize.NAME and not keyword.iskeyword(tok.string)) or op in (")", "]")
                auth_ctx, auth_span = ((2, prev_s) if op in (":", "=", ",") else ((1, prev_s) if op in (")", "]") else (0, []))) if was_a else ((1, list(_trng(tok))) if (tok.type == tokenize.NAME and _AUTH_KEY_RE.search(tok.string)) else ((2, auth_span) if (auth_ctx == 1 and op in (":", "=", ",")) else ((auth_ctx, auth_span) if (auth_ctx == 1 and op in (")", "]")) else (0, []))))
    except IndentationError as exc: err_row, is_ind = int(getattr(exc, "lineno", 0) or (last_row + 1)), True
    except (tokenize.TokenError, ValueError) as exc: err_row = None if (isinstance(exc, tokenize.TokenError) and "multi-line statement" in str(exc)) else (int(exc.args[1][0]) if (isinstance(exc, tokenize.TokenError) and len(exc.args) > 1 and isinstance(exc.args[1], tuple)) else (last_row + 1))
    finally: _flush()
    return hits, err_row, is_ind
def _diag_line_has_secret(body: str, *, is_test: bool) -> bool:
    b0, ts = body.rstrip("\r\n"), []
    try: ts = [t for t in tokenize.generate_tokens(io.StringIO(b0).readline) if t.type not in _SKIP_TK]
    except (tokenize.TokenError, IndentationError, ValueError): pass
    ends_c, kw = bool(ts and ts[-1].type == tokenize.OP and ts[-1].string == ":"), (ts[0].string if (ts and ts[0].type == tokenize.NAME) else "")
    for c in [b0] + ([b0 + "\n    case _: pass\n"] if ends_c and kw == "match" else (["match 0:\n    " + b0 + "\n        pass\n"] if ends_c and kw == "case" else ([b0 + "\n    pass\n"] if ends_c else []))):
        if (bh := _ast_secret_lines(c, _line_starts(c), c.splitlines(keepends=True) or [c], _line_starts(c), is_test=is_test)) is not None: return bool(bh)
    return bool(_tok_concat_hits([b0], [0], 0, [0], is_test=is_test)[0])
def py_concat_secret_lines(text: str, *, is_test: bool = False) -> set[int]:
    if not text or not _has_py_secret_cand(text): return set()
    sp_starts, phys_lines, phys_starts, pos, rd = _line_starts(text), [], [], 0, io.StringIO(text).readline
    while ln := rd(): phys_lines.append(ln); phys_starts.append(pos); pos += len(ln)
    if (ast_h := _ast_secret_lines(text, sp_starts, phys_lines, phys_starts, is_test=is_test)) is not None: return ast_h
    n_p, hits, err_lns, cur = len(phys_lines), set(), set(), 0; suf_q, suf_a, suf_b, suf_bs, rq, ra, rb, rbs = [0] * n_p, [False] * n_p, [False] * n_p, [False] * n_p, 0, False, False, False
    for i in range(n_p - 1, -1, -1): low = phys_lines[i].lower(); rq += phys_lines[i].count('"') + phys_lines[i].count("'"); ra, rb, rbs = ra or ("authorization" in low), rb or ("bearer" in low or "%" in phys_lines[i]), rbs or ("\\" in phys_lines[i]); suf_q[i], suf_a[i], suf_b[i], suf_bs[i] = rq, ra, rb, rbs
    while cur < n_p and (suf_q[cur] >= 4 or (suf_q[cur] >= 2 and (suf_bs[cur] or (suf_a[cur] and suf_b[cur])))):
        h, err_r, is_ind = _tok_concat_hits(phys_lines, phys_starts, cur, sp_starts, is_test=is_test); hits.update(h)
        if err_r is None: (hits.update(tail_h) if (cur > 0 and (tail_h := _ast_secret_lines("".join(phys_lines[cur:]), sp_starts, phys_lines[cur:], phys_starts, line_base=cur, is_test=is_test)) is not None) else None); break
        if (e_ln := cur + err_r) <= n_p: err_lns.update(phys_to_sp_lines(text, e_ln, e_ln, idx=(sp_starts, phys_starts)))
        cur += max(1, (err_r - 1) if is_ind else err_r)
    for idx, ln in enumerate(text.splitlines(), 1):
        if idx not in hits and _has_py_secret_cand(ln) and (((m := _PYTEST_DIAG_RE.match(ln)) and _diag_line_has_secret(ln[m.end() :].lstrip(), is_test=is_test)) or (m is None and idx in err_lns and _tok_concat_hits([ln.lstrip()], [0], 0, [0], is_test=is_test)[0])): hits.add(idx)
    return hits
def line_index(text: str) -> tuple[list[int], list[int]]: return _line_starts(text), [0, *(m.end() for m in re.finditer(r"\r\n|\n|\r", text))]
def phys_to_sp_bounds(text: str, r0: int, r1: int, *, idx: tuple[list[int], list[int]] | None = None) -> tuple[int, int]: sp_starts, p_starts = line_index(text) if idx is None else idx; o0 = p_starts[max(0, min(r0 - 1, len(p_starts) - 1))]; return bisect.bisect_right(sp_starts, o0), bisect.bisect_right(sp_starts, max(o0, (p_starts[r1] - 1) if r1 < len(p_starts) else max(o0, len(text) - 1)))
def phys_to_sp_lines(text: str, r0: int, r1: int, *, idx: tuple[list[int], list[int]] | None = None) -> set[int]: return set(range((b := phys_to_sp_bounds(text, r0, r1, idx=idx))[0], b[1] + 1))
def _esc_char(c: str) -> str: return f"\\x{o - 0xDC00:02x}" if 0xDC80 <= (o := ord(c)) <= 0xDCFF else (f"\\u{o:04x}" if 0xD800 <= o <= 0xDFFF else c)
def _surrogates_to_space(s: str) -> str: return "".join(" " if 0xD800 <= ord(c) <= 0xDFFF else c for c in s)
def safe_utf8(s: str) -> str:
    try: return s if (s.encode("utf-8") or True) else s
    except UnicodeEncodeError: return "".join(_esc_char(c) for c in s)
def safe_rel_key(s: str) -> str: return safe_utf8(s) if "\\" not in s else "".join("\\\\" if c == "\\" else _esc_char(c) for c in s)
def _rethrow(e: BaseException) -> bool: raise e
def is_link_or_junction(p: Path, *, raise_oserror: bool = False) -> bool:
    try: return True if p.is_symlink() else bool((rp := getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)) and (getattr(os.lstat(p), "st_file_attributes", 0) & rp))
    except FileNotFoundError: return False
    except OSError as exc: return _rethrow(exc) if raise_oserror else False
def _line_starts(text: str) -> list[int]: pos = 0; return [pos - len(ln) for ln in text.splitlines(keepends=True) if (pos := pos + len(ln)) >= 0] or [0]
def iter_md_links(line: str) -> list[str]:
    out, i, n = [], 0, len(line)
    while (pos := line.find("](", i)) >= 0:
        if (pos > 0 and line[pos - 1] == "\\") or (lb := line.rfind("[", 0, pos)) < 0 or (lb > 0 and line[lb - 1] == "!"): i = pos + 2; continue
        j, depth, in_q = pos + 2, 1, ""
        while j < n and depth > 0:
            if (ch := line[j]) == "\\" and j + 1 < n: j += 2
            else: in_q, depth, j = (("" if ch == in_q else in_q) if in_q else (ch if ch in ('"', "'") else "")), (depth + (0 if in_q else (1 if ch == "(" else (-1 if ch == ")" else 0)))), j + 1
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
def secret_lines_in_text(text: str, *, is_test: bool = False, _py: bool = True) -> set[int]: return _secret_line_flags(text, is_test=is_test, _py=_py)[0]
def has_secret_raw(s: str, *, is_test: bool = False, _py: bool = True) -> bool: return bool(secret_lines_in_text(s, is_test=is_test, _py=_py))
def public_path(raw_s: str) -> str: return "<REDACTED_SECRET>" if has_secret_raw(raw_s, is_test=False) else safe_utf8(raw_s)
def has_home_path(s: str) -> bool: return bool(HOME_PATH_RE.search(s) or ("%" in s and HOME_PATH_RE.search(unquote(s))))
def _repl_home(m: re.Match[str]) -> str: return "<REDACTED_HOME>/" if m.group(0).endswith(("/", "\\")) else "<REDACTED_HOME>"
def _eol(ln: str) -> str: return "\r\n" if ln.endswith("\r\n") else ("\n" if ln.endswith("\n") else ("\r" if ln.endswith("\r") else ""))
def scrub_secrets(text: str, *, _py: bool = True) -> tuple[str, int]:
    if not text or not (sec_lns := (sf := _secret_line_flags(text, is_test=False, _py=_py))[0]): return text, 0
    full_lns, out_lns, n_red = sf[1], [], 0
    for idx, ln in enumerate(text.splitlines(keepends=True), 1):
        if idx not in sec_lns: out_lns.append(ln); continue
        eol, body = (e := _eol(ln)), (ln[: len(ln) - len(e)] if e else ln); ok_p = idx not in full_lns and "%" not in body and SECRET_RE.search(body) and (cn := SECRET_RE.subn("<REDACTED_SECRET>", body))[1] > 0 and not has_secret_raw(cn[0], is_test=False, _py=_py)
        out_lns.append((cn[0] if ok_p else "<REDACTED_SECRET>") + eol); n_red += (cn[1] if ok_p else 1)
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
    for k, v in obj.items():
        nk = base_k = scrub_json_obj(str(k)); idx = 2
        while nk in out: nk, idx = f"{base_k}#{idx}", idx + 1
        out[nk] = scrub_json_obj(v)
    return out
def _res_inside(p: Path, root: Path, raise_oserror: bool) -> bool:
    try: return p.resolve().is_relative_to(root)
    except (FileNotFoundError, ValueError, RuntimeError): return False
    except OSError as exc: return _rethrow(exc) if raise_oserror else False
def _redact_lns(s: str, hit_lns: set[int]) -> str: return "".join(("<REDACTED_SECRET>" + _eol(ln)) if i in hit_lns else ln for i, ln in enumerate(s.splitlines(keepends=True), 1)) if (s and hit_lns) else s
def has_link_below(p: Path, root: Path) -> bool:
    try: rel_parts, cur = p.relative_to(root).parts, root; return any(is_link_or_junction(cur := cur / part) for part in rel_parts)
    except ValueError: return True
def path_stays_inside(p: Path, root: Path, *, raise_oserror: bool = False) -> bool:
    try: rel_parts, cur = p.relative_to(root).parts, root; return _res_inside(p, root, raise_oserror) if not any((is_link_or_junction(cur := cur / part, raise_oserror=True) if raise_oserror else is_link_or_junction(cur)) and not _res_inside(cur, root, raise_oserror) for part in rel_parts) else False
    except ValueError: return False
def scrub_streams(stdout: str | None, stderr: str | None) -> str:
    a, b = (stdout or "").strip(), (stderr or "").strip()
    j_hits, n_a, n_b = (secret_lines_in_text(f"{a}\n{b}", is_test=False) if (a and b) else set()), len(a.splitlines()), len(b.splitlines())
    s1, s2 = (_redact_lns(scrub_text(a)[0], {i for i in j_hits if i <= n_a}) if a else ""), (_redact_lns(scrub_text(b)[0], {i - n_a for i in j_hits if i > n_a}) if b else "")
    if a and b and j_hits and (len(s1.splitlines()) != n_a or len(s2.splitlines()) != n_b): s1, s2 = ("<REDACTED_SECRET>" if any(i <= n_a for i in j_hits) else s1), ("<REDACTED_SECRET>" if any(i > n_a for i in j_hits) else s2)
    return scrub_text(joined)[0] if (joined := "\n".join(x for x in (s1, s2) if x)) else ""
def _check_target_file(p: Path, label: Path) -> str | None:
    if is_link_or_junction(p): return f"pack target refuses symlink/junction: {label}"
    try: return f"pack target is not a regular file: {label}" if (p.exists() and not p.is_file()) else (f"pack target has multiple hardlinks (refusing shared inode): {label}" if (p.exists() and os.lstat(p).st_nlink > 1) else None)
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
        real_parent, final_target = (rp := raw.parent.resolve()), rp / raw.name
        if err := _check_target_file(final_target, out_path): return None, err
        if repo_root is not None:
            rr, syn_abs, raw_full = repo_root.expanduser().resolve(), Path(os.path.abspath(str(raw))), (raw if raw.is_absolute() else (Path.cwd() / raw))
            bases, entered, cur = {rr, Path(os.path.abspath(str(repo_root.expanduser())))} | ({Path(os.path.abspath(str(repo_raw.expanduser())))} if repo_raw is not None else set()), False, (Path(raw_full.anchor) if raw_full.anchor else Path("."))
            for part in raw_full.parts[1 if raw_full.anchor else 0 : -1]:
                cur = cur / part; cur_res = _safe_res(cur)
                if Path(os.path.normpath(str(cur))) in bases or (cur_res is not None and cur_res == rr): entered = True; continue
                if (entered := entered or (cur_res is not None and cur_res.is_relative_to(rr))) and is_link_or_junction(cur) and (cur_res is None or not cur_res.is_relative_to(rr)): return None, f"pack parent link/junction escapes repository: {out_path}"
            if (entered or any(syn_abs.is_relative_to(b) for b in bases)) and not real_parent.is_relative_to(rr): return None, f"pack resolved parent escapes repository: {out_path}"
        return final_target, None
    except (OSError, RuntimeError, ValueError) as exc: return None, f"invalid pack target: {exc}"
