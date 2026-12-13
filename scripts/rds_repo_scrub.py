"""Shared secret/path scrubbing, UTF-8 key encoding, Markdown link parsing, and safe target validation (stdlib only)."""
from __future__ import annotations
import ast, bisect, keyword, os, re, stat, sys, tokenize  # noqa: E401
from pathlib import Path; from typing import Any; from urllib.parse import unquote; sys.dont_write_bytecode = True  # noqa: E401, E702
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
_SECRET_BODY = r"(?:sk-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{20,}|gh[pous]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))[A-Za-z0-9._~+/=-]{4,}|(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-]))"
SECRET_RE, _OVERLAP_ANCHOR_RE = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2})|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4}))" + _SECRET_BODY), re.compile(r"(?=(?i:Authorization|Bearer)|sk-|hf_|gh[pous]_|github_pat_|glpat-|xox[baprs]-|AIza|AKIA)")
_LEFT_OK_RE, _AUTH_KEY_RE, _UNANCHORED_PH_RE, _PREFIX_PH_RE = re.compile(r"(?:^|[^A-Za-z0-9]|%[0-9A-Fa-f]{2}|\\x[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4})$"), re.compile(r"(?:^|[^A-Za-z0-9])authorization$", re.I), re.compile(r"(?:1234567890|abcdefghij|placeholder|00000000)", re.I), re.compile(r"(?:sk|hf|gh[pous])[-_](?:test|fake|dummy|example)", re.I)
_is_auth_key = lambda s: bool(_AUTH_KEY_RE.search(st := s.strip()) or ("%" in st and _AUTH_KEY_RE.search(_unquote_mapped(st)[0].strip())))
_AUTH_HDR_RE, _B64_RE, _AKIA_RE, _BEARER_RE = re.compile(r"(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))"), re.compile(r"[A-Za-z0-9._~+/=-]+"), re.compile(r"AKIA[0-9A-Z]{16}"), re.compile(r"(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-])")
_TOK_SPECS = (("sk-", re.compile(r"sk-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("hf_", re.compile(r"hf_"), re.compile(r"[A-Za-z0-9]+"), 20), ("gh_", re.compile(r"gh[pous]_"), re.compile(r"[A-Za-z0-9]+"), 20), ("ghp", re.compile(r"github_pat_"), re.compile(r"[A-Za-z0-9_]+"), 20), ("glp", re.compile(r"glpat-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("xox", re.compile(r"xox[baprs]-"), re.compile(r"[A-Za-z0-9-]+"), 16), ("aiz", re.compile(r"AIza"), re.compile(r"[0-9A-Za-z_-]+"), 30))
HOME_PATH_RE = re.compile(r"(?i:[A-Za-z]:[/\\]{1,4}u" + r"sers[/\\]{1,4}(?:[^/\\:*?\"<>|\r\n]{1,40}[/\\]|[^\s/\\\"'`:,;\]>)|\[{}*?<]+))|(?:/U" + r"sers/|/ho" + r"me/)[^\s/\\\"'`:,;\]>)|\[{}*?<]+/?")
_ENC_TOK_RE, _MD_ESC_RE, _HEX, _PHYS_LN_RE, _ANSI_RE = re.compile(r"[^\s\"'`<>()\[\]{}]+"), re.compile(r"\\([()\[\] ])"), frozenset("0123456789abcdefABCDEF"), re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+"), re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_STR_FMT_RE, _NUM_FMT_RE, _Q_STRIP_RE, _TRUNC_ANCHOR_RE = re.compile(r"^(?:.?[<>^])?0?(\d*)(?:\.(\d+))?s?$"), re.compile(r"^(?:.?[<>^=])?[+\- ]?z?#?0?(\d*)[,_]?(?:\.(\d+))?[bcdeEfFgGnosxX%]?$"), re.compile(r'"(?:\\.|[^"\\])*(?:"|\\?$)|\'(?:\\.|[^\'\\])*(?:\'|\\?$)|#.*$'), re.compile(r"(?:^|[^A-Za-z0-9])(?:(?i:Authorization|Bearer)|sk-|hf_|gh[pous]_|github_pat_|glpat-|xox[baprs]-|AIza|AKIA)")
_FS_START, _FS_MID, _FS_END = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_MIDDLE", -1), getattr(tokenize, "FSTRING_END", -1)
_ANCHORS_MAIN = (("sk-", False), ("hf_", False), ("ghp_", False), ("gho_", False), ("ghu_", False), ("ghs_", False), ("github_pat_", False), ("glpat-", False), ("xoxb-", False), ("xoxa-", False), ("xoxp-", False), ("xoxr-", False), ("xoxs-", False), ("AIza", False), ("AKIA", False), ("bearer", True), ("authorization", True))
_fmt_num_cap, _is_asc_an = (lambda g: (0 if not (s := (g or "").lstrip("0")) else (4097 if len(s) > 4 else int(s)))), (lambda c: ("0" <= c <= "9") or ("A" <= c <= "Z") or ("a" <= c <= "z"))
_env_set, _env_with = (lambda d, k, v: (d.__setitem__(k, v) if (k in d or len(d) < 32) else None)), (lambda ev, k, v: (d := dict(ev), _env_set(d, k, v))[0])
def _merge_ev(a: dict[str, bool], b: dict[str, bool]) -> dict[str, bool] | None:
    if not a or not b: return dict(b if not a else a)
    return None if any(a[k] != b[k] for k in a if k in b) else (d := dict(a), [_env_set(d, k, v) for k, v in b.items()])[0]
def _fmt_spec_check(sp: str, is_str: bool) -> tuple[int, int, int | None]:
    if not (m := (_STR_FMT_RE if is_str else _NUM_FMT_RE).match(sp)): return 0, 0, None
    w, p = _fmt_num_cap(m.group(1)), (_fmt_num_cap(m.group(2)) if m.group(2) is not None else None); return (2, w, p) if (w > 4096 or (p is not None and p > 4096)) else (1, w, p)
def _fmt_val(v: Any, sp: str, conv: int = -1) -> tuple[str | None, bool]:
    if isinstance(v, int) and v.bit_length() > 16384: return None, True
    try: v0 = str(v) if conv == 115 else (repr(v) if conv == 114 else (ascii(v) if conv == 97 else v)); return (None, st == 2) if (st := _fmt_spec_check(sp, isinstance(v0, str))[0]) != 1 else ((r, False) if len(r := format(v0, sp)) <= 4096 else (None, True))
    except (ValueError, TypeError, OverflowError): return None, False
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
def _nfa_mul(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[int, ...]:
    out = []
    for row in a:
        m = 0
        while row: m |= b[(lb := row & -row).bit_length() - 1]; row ^= lb
        out.append(m)
    return tuple(out)
def _nfa_str(s: str, p: str, ci: bool) -> tuple[int, ...]:
    L, N, acc = len(p), len(p) + 2, 1 << (len(p) + 1)
    if not s: return tuple(1 << i for i in range(N))
    def _step(seg: str) -> tuple[int, ...]:
        rows = [1 << i for i in range(N)]
        for ch in seg:
            c, b01 = (ch.lower() if ci else ch), (2 if _is_asc_an(ch) else 1)
            for st in range(N):
                rm = rows[st]; nm = (acc if rm & acc else 0) | ((b01 | (4 if c == p[0] else 0)) if rm & 1 else 0) | (b01 if rm & 2 else 0)
                for k in range(2, L + 1): nm |= (1 << (k + 1)) if ((rm & (1 << k)) and c == p[k - 1]) else 0
                rows[st] = nm
        return tuple(rows)
    if len(s) <= 2 * L + 2: return _step(s)
    m_pre, m_suf, mid_b, mid_hit = _step(s[:L]), _step(s[-L:]), (2 if _is_asc_an(s[-L - 1]) else 1), bool(re.search((r"(?i)" if ci else "") + r"[^A-Za-z0-9]" + re.escape(p), s))
    return _nfa_mul(_nfa_mul(m_pre, tuple((acc if i == L + 1 else ((mid_b | (acc if mid_hit else 0)) if i <= 1 else 0)) for i in range(N))), m_suf)
def _ast_may_match_anchor(nd: ast.AST, mode: str, lits: list[str] | None = None) -> bool:
    anchors, ls = (("authorization", True),) if mode == "key" else ((("bearer", True),) if mode == "auth" else _ANCHORS_MAIN), (lits if lits is not None else [c.value.decode("latin-1") if isinstance(c.value, bytes) else c.value for c in ast.walk(nd) if isinstance(c, ast.Constant) and isinstance(c.value, (str, bytes))])
    if mode == "auth" and any("%" in s for s in ls): return True
    has_pct, order, stk = any("%" in s for s in ls), [], [(nd, False)]
    while stk: u, seen = stk.pop(); (order.append(u) if seen else (stk.append((u, True)), stk.extend((c, False) for c in reversed(list(ast.iter_child_nodes(u))))))
    ls_o = [c.value.decode("latin-1") if isinstance(c.value, bytes) else c.value for c in order if isinstance(c, ast.Constant) and isinstance(c.value, (str, bytes))]
    fv_d = {id(u): fv_r for u in order if isinstance(u, ast.FormattedValue) and isinstance(u.value, ast.Constant) and (u.format_spec is None or (isinstance(u.format_spec, ast.JoinedStr) and all(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in u.format_spec.values))) and (fv_r := _fmt_val(u.value.value, "" if u.format_spec is None else "".join(x.value for x in u.format_spec.values), u.conversion)[0]) is not None}
    for dec in ([False, True] if has_pct else [False]):
        v_ls = [_unquote_mapped(s)[0] if (dec and "%" in s) else s for s in (*ls_o, *fv_d.values())]; all_s = "".join(v_ls); all_l = all_s.lower()
        if dec and mode == "main" and (u_all := _unquote_mapped("".join(ls_o))[0]) != "".join(ls_o) and _TRUNC_ANCHOR_RE.search(u_all): return True
        for p, ci in [(p, ci) for p, ci in anchors if set(p) <= set(all_l if ci else all_s)]:
            L, N = len(p), len(p) + 2; acc, id_m = 1 << (L + 1), tuple(1 << i for i in range(N)); unk_m = tuple(acc if i == L + 1 else 3 for i in range(N)); dp: dict[int, tuple[int, ...]] = {}
            for u in order:
                uid = id(u)
                if isinstance(u, ast.Constant) and isinstance(u.value, (str, bytes)): s0 = u.value.decode("latin-1") if isinstance(u.value, bytes) else u.value; dp[uid] = _nfa_str(_unquote_mapped(s0)[0] if (dec and "%" in s0) else s0, p, ci)
                elif isinstance(u, ast.BinOp) and isinstance(u.op, ast.Add) and (id(u.left) in dp or id(u.right) in dp): dp[uid] = _nfa_mul(dp.get(id(u.left), unk_m), dp.get(id(u.right), unk_m))
                elif isinstance(u, ast.JoinedStr): m = id_m; [m := _nfa_mul(m, dp.get(id(v), unk_m)) for v in u.values]; dp[uid] = m
                elif isinstance(u, ast.FormattedValue): dp[uid] = _nfa_str(_unquote_mapped(fv_d[uid])[0] if (dec and "%" in fv_d[uid]) else fv_d[uid], p, ci) if uid in fv_d else (dp.get(id(u.value), unk_m) if u.format_spec is None else tuple(acc if i == L + 1 else (dp.get(id(u.value), unk_m)[i] | 3) for i in range(N)))
                elif isinstance(u, (ast.NamedExpr, ast.Starred)): (dp.__setitem__(uid, dp[id(u.value)]) if id(u.value) in dp else None)
                elif isinstance(u, ast.BinOp) and isinstance(u.op, ast.Mult):
                    ml, mr = dp.get(id(u.left)), dp.get(id(u.right)); sm = tuple(ml[i] | mr[i] for i in range(N)) if (ml is not None and mr is not None) else (ml if ml is not None else mr)
                    if sm is not None: sm2 = _nfa_mul(sm, sm); dp[uid] = tuple(sm[i] | sm2[i] | id_m[i] for i in range(N))
                elif isinstance(u, (ast.IfExp, ast.BoolOp, ast.Tuple, ast.List)):
                    vs_ = (u.body, u.orelse) if isinstance(u, ast.IfExp) else (u.values if isinstance(u, ast.BoolOp) else u.elts); ms = [dp[id(v)] for v in vs_ if id(v) in dp]
                    if ms: acc_m = [0] * N; [[acc_m.__setitem__(i, acc_m[i] | vm[i]) for i in range(N)] for vm in ms]; dp[uid] = tuple(acc_m)
                elif not ((isinstance(u, ast.Constant) and isinstance(u.value, (int, float))) or (isinstance(u, ast.UnaryOp) and isinstance(u.op, (ast.UAdd, ast.USub)) and id(u.operand) not in dp) or (isinstance(u, ast.BinOp) and isinstance(u.op, (ast.Add, ast.Sub, ast.FloorDiv)) and id(u.left) not in dp and id(u.right) not in dp)): dp[uid] = unk_m
            if dp.get(id(nd), (0,))[0] & acc: return True
    return False
_phys_split, _has_py_secret_cand = (lambda text: (lambda ms: ([m.group(0) for m in ms] or [""], [m.start() for m in ms] or [0]))(list(_PHYS_LN_RE.finditer(text)))), (lambda s: (qc := s.count('"') + s.count("'")) >= 4 or (qc >= 2 and ("\\" in s or "*" in s or ("{" in s and any(p in (sl := s.lower()) for p in ("f'", 'f"', "fr'", 'fr"'))) or ("authorization" in s.lower() and ("bearer" in s.lower() or "%" in s)))))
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
    j = "".join(buf); sp = _surrogates_to_space(j); cands = [j] + ([sp] if sp != j else []) + ([_ANSI_RE.sub(" ", sp), _ANSI_RE.sub("", sp)] if "\x1b" in sp else [])
    return any(next(_iter_secret_matches(vs, None, is_test=is_test), None) is not None for vs in cands + [_unquote_mapped(s0)[0] for s0 in cands if "%" in s0])
def _tok_concat_hits(phys_lines: list[str], phys_starts: list[int], base: int, sp_starts: list[int], *, is_test: bool) -> tuple[set[int], int | None, bool]:
    hits, buf, span, has_esc, f_stack, plus_p, closed_p, str_d, prev_call, auth_ctx, auth_span, last_row, err_row, is_ind, n_p, it = set(), [], [], False, [], False, False, 0, False, 0, [], 0, None, False, len(phys_lines), iter(range(base, len(phys_lines)))
    _trng = lambda tok: range(bisect.bisect_right(sp_starts, o0 := phys_starts[min(base + tok.start[0] - 1, n_p - 1)] + tok.start[1]), bisect.bisect_right(sp_starts, max(o0, phys_starts[min(base + tok.end[0] - 1, n_p - 1)] + tok.end[1] - 1)) + 1)
    def _flush() -> tuple[bool, list[int]]:
        nonlocal has_esc
        if not buf: return False, []
        hits.update(span) if (((len(buf) >= 2 or has_esc) and _buf_has_secret(buf, is_test=is_test)) or (auth_ctx == 2 and _buf_has_secret(["Authorization: ", *buf], is_test=is_test) and (hits.update(auth_span) or True))) else None; was_a, prev_s = (auth_ctx != 2) and _is_auth_key("".join(buf)), list(span); buf.clear(); span.clear(); has_esc = False; return was_a, prev_s
    try:
        for tok in tokenize.generate_tokens(lambda: phys_lines[i] if (i := next(it, -1)) >= 0 else ""):
            last_row = max(last_row, tok.end[0])
            if tok.type in (tokenize.STRING, _FS_START): (_flush() if closed_p else None); closed_p, str_d, plus_p, prev_call, (auth_ctx, auth_span) = False, (0 if closed_p else str_d), False, False, ((0, []) if auth_ctx == 1 else (auth_ctx, auth_span)); (((has_esc := has_esc or ("\\" in tok.string)), buf.append(_dec_py_str(tok.string)), span.extend(_trng(tok))) if tok.type == tokenize.STRING else ((q := tok.string.lstrip("fFrRuUbB")), f_stack.append((q or '"', "r" in tok.string[: len(tok.string) - len(q)].lower()))))
            elif tok.type in (_FS_MID, _FS_END): (f_stack.pop() if f_stack else None) if tok.type == _FS_END else ((q := (f_stack[-1] if f_stack else ('"', False))), (has_esc := has_esc or ((not q[1]) and "\\" in tok.string)), buf.append(_dec_fmid(tok.string, q[0], q[1])), span.extend(_trng(tok)))
            elif tok.type in (tokenize.NL, tokenize.COMMENT, tokenize.ENCODING): continue
            elif tok.type == tokenize.OP and not f_stack and ((tok.string == "+" and buf) or (tok.string == "(" and not prev_call and (not buf or plus_p)) or (tok.string == ")" and buf and str_d > 0)): plus_p, closed_p, prev_call, str_d = (True, False, False, str_d) if tok.string == "+" else ((plus_p, closed_p, prev_call, str_d + 1) if tok.string == "(" else (plus_p, True, True, str_d - 1))
            else: plus_p, closed_p, str_d = False, False, 0; was_a, prev_s = _flush(); op = tok.string if tok.type == tokenize.OP else ""; prev_call = (tok.type == tokenize.NAME and not keyword.iskeyword(tok.string)) or op in (")", "]"); auth_ctx, auth_span = ((2, prev_s) if op in (":", "=", ",") else ((1, prev_s) if op in (")", "]") else (0, []))) if was_a else ((1, list(_trng(tok))) if (tok.type == tokenize.NAME and _AUTH_KEY_RE.search(tok.string)) else ((2, auth_span) if (auth_ctx == 1 and op in (":", "=", ",")) else ((auth_ctx, auth_span) if (auth_ctx == 1 and op in (")", "]")) else (0, []))))
    except IndentationError as exc: err_row, is_ind = int(getattr(exc, "lineno", 0) or (last_row + 1)), True
    except (tokenize.TokenError, ValueError) as exc: err_row = None if (isinstance(exc, tokenize.TokenError) and "multi-line statement" in str(exc)) else (int(exc.args[1][0]) if (isinstance(exc, tokenize.TokenError) and len(exc.args) > 1 and isinstance(exc.args[1], tuple)) else (last_row + 1))
    finally: _flush()
    return hits, err_row, is_ind
def py_concat_secret_lines(text: str, *, is_test: bool = False, _in_blk: bool = False, redact_trunc: bool = True) -> set[int]: import rds_repo_pysec; return rds_repo_pysec.py_concat_secret_lines(text, is_test=is_test, _in_blk=_in_blk, redact_trunc=redact_trunc)
line_index, phys_to_sp_bounds, phys_to_sp_lines = (lambda t: (_line_starts(t), _phys_split(t)[1])), (lambda t, r0, r1, *, idx=None: (lambda ss, ps: (lambda o0: (bisect.bisect_right(ss, o0), bisect.bisect_right(ss, max(o0, (ps[r1] - 1) if r1 < len(ps) else max(o0, len(t) - 1)))))(ps[max(0, min(r0 - 1, len(ps) - 1))]))(*(line_index(t) if idx is None else idx))), (lambda t, r0, r1, *, idx=None: set(range((b := phys_to_sp_bounds(t, r0, r1, idx=idx))[0], b[1] + 1)))
_esc_char, _surrogates_to_space, _line_starts, safe_rel_key = (lambda c: f"\\x{o - 0xDC00:02x}" if 0xDC80 <= (o := ord(c)) <= 0xDCFF else (f"\\u{o:04x}" if 0xD800 <= o <= 0xDFFF else c)), (lambda s: "".join(" " if 0xD800 <= ord(c) <= 0xDFFF else c for c in s)), (lambda t: (lambda p: [p[0] - len(ln) for ln in t.splitlines(keepends=True) if not p.__setitem__(0, p[0] + len(ln))] or [0])([0])), (lambda s: safe_utf8(s) if "\\" not in s else "".join("\\\\" if c == "\\" else _esc_char(c) for c in s))
def safe_utf8(s: str) -> str:
    try: return s if (s.encode("utf-8") or True) else s
    except UnicodeEncodeError: return "".join(_esc_char(c) for c in s)
def _rethrow(e: BaseException) -> bool: raise e
def is_link_or_junction(p: Path, *, raise_oserror: bool = False) -> bool:
    try: return True if p.is_symlink() else bool((rp := getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)) and (getattr(os.lstat(p), "st_file_attributes", 0) & rp))
    except FileNotFoundError: return False
    except OSError as exc: return _rethrow(exc) if raise_oserror else False
def phys_pos_to_sp(text: str, ln: int, col: int = 0, *, phys_lines: list[str] | None = None, idx: tuple[list[int], list[int]] | None = None, bcache: dict[Any, Any] | None = None, is_char_col: bool = False, is_end: bool = False) -> int:
    ss, ps = line_index(text) if idx is None else idx; r = max(0, min(ln - 1, len(ps) - 1)); lhk = ("lh", r)
    if (lh := (bcache.get(lhk) if bcache is not None else None)) is None: lh = phys_to_sp_bounds(text, r + 1, r + 1, idx=(ss, ps)); (bcache.__setitem__(lhk, lh) if bcache is not None else None)
    if (lo := lh[0]) == (hi := lh[1]) or col <= 0: return lo
    if is_char_col: return bisect.bisect_right(ss, ps[r] + min(max(0, col - (1 if is_end else 0)), max(0, (ps[r + 1] if r + 1 < len(ps) else len(text)) - ps[r] - 1)))
    if (bs := (bcache.get(key := ("b", r)) if bcache is not None else None)) is None:
        pl = phys_lines[r] if phys_lines is not None else text[ps[r] : (ps[r + 1] if r + 1 < len(ps) else len(text))]
        bs = [s - ps[r] for s in ss[lo - 1 : hi]] if pl.isascii() else (lambda pc, ab, res: [((ab := ab + len(pl[pc : (nc := s - ps[r])].encode("utf-8"))), res.append(ab), (pc := nc)) for s in ss[lo - 1 : hi]] and res or res)(0, 0, [])
        if bcache is not None: bcache[key] = bs
    return lo if (len(bs) <= 1 or (c_eff := max(0, col - 1) if is_end else col) < bs[1]) else (lo + bisect.bisect_right(bs, c_eff) - 1)
_bs_odd = lambda s, p: ((p - len(s[:p].rstrip("\\"))) & 1) == 1
def iter_md_links(line: str) -> list[str]:
    out, i, n, lb_scan, last_lb, no_gt, no_tc, rp_lo, rp_hi = [], 0, len(line), 0, -1, False, set(), -1, -1
    while (pos := line.find("](", i)) >= 0:
        s_hi = pos
        while (flb := line.rfind("[", lb_scan, s_hi)) >= 0:
            if not _bs_odd(line, flb): last_lb = flb; break
            s_hi = flb
        lb_scan = pos + 2
        if _bs_odd(line, pos) or last_lb < 0 or (last_lb > 0 and line[last_lb - 1] == "!" and not _bs_odd(line, last_lb - 1)): i = pos + 2; (last_lb := -1) if not _bs_odd(line, pos) else None; continue
        j, dest, ok_d = pos + 2, "", False
        while j < n and line[j].isspace(): j += 1
        if j < n and line[j] == "<":
            if no_gt: i, last_lb = pos + 2, -1; continue
            k0 = j = j + 1
            while j < n and line[j] not in "><": j += 2 if (line[j] == "\\" and j + 1 < n) else 1
            if j < n and line[j] == ">": dest, j, ok_d = line[k0:j], j + 1, True
            else: no_gt = no_gt or j >= n; i, last_lb = pos + 2, -1; continue
        else:
            k0, p_d = j, 0
            while j < n and not line[j].isspace():
                if (ch := line[j]) == "\\" and j + 1 < n: j += 2; continue
                if (ch == "(" and (p_d := p_d + 1) > 8) or (ch == ")" and p_d == 0): break
                p_d -= int(ch == ")"); j += 1
            if p_d == 0 and j > k0: dest, ok_d = line[k0:j], True
            else: i, last_lb = pos + 2, -1; continue
        j_d, rew = j, -1
        while j < n and line[j].isspace(): j += 1
        if j > j_d and j < n and line[j] in ('"', "'", "("):
            tc, j_t = (")" if line[j] == "(" else line[j]), j + 1
            if tc in no_tc: i = lb_scan = j_t; last_lb = -1; continue
            if tc == ")" and rp_lo <= j_t <= rp_hi: j = rp_hi
            else:
                j = j_t
                while j < n and line[j] != tc and not (tc == ")" and line[j] == "("): j += 2 if (line[j] == "\\" and j + 1 < n) else 1
                if tc == ")": rp_lo, rp_hi = j_t, j
            if j >= n or line[j] != tc: (no_tc.add(tc) if j >= n else None); i = lb_scan = j_t; last_lb = -1; continue
            rew, j = j_t, j + 1
            while j < n and line[j].isspace(): j += 1
        if ok_d and j < n and line[j] == ")": out.append(_MD_ESC_RE.sub(r"\1", dest)); i = lb_scan = j + 1; last_lb = -1; continue
        i = lb_scan = (rew if rew >= 0 else pos + 2); last_lb = -1
    return out
def _unquote_mapped(text: str) -> tuple[str, list[int]]:
    chars, imap, i, n = [], [], 0, len(text)
    while i < n:
        if text[i] == "%" and i + 2 < n and text[i + 1] in _HEX and text[i + 2] in _HEX:
            b0, si, i = int(text[i + 1 : i + 3], 16), i, i + 3
            if b0 < 0x80: chars.append(chr(b0)); imap.append(si); continue
            bs = bytearray([b0])
            while i + 2 < n and text[i] == "%" and text[i + 1] in _HEX and text[i + 2] in _HEX and (bx := int(text[i + 1 : i + 3], 16)) >= 0x80: bs.append(bx); i += 3
            dec = bs.decode("utf-8", errors="replace"); chars.append(dec); imap.extend([si] * len(dec))
        else: chars.append(text[i]); imap.append(i); i += 1
    return "".join(chars), imap
def _strip_ansi_mapped(text: str, repl: str = "") -> tuple[str, list[int]]:
    out, imap, pos = [], [], 0
    for m in _ANSI_RE.finditer(text): (out.append(text[pos : m.start()]), imap.extend(range(pos, m.start()))) if m.start() > pos else None; ((out.append(repl), imap.append(m.start())) if repl else None); pos = m.end()
    return ("".join(out) + text[pos:], imap + list(range(pos, len(text)))) if pos < len(text) else ("".join(out), imap)
def _unescape_json_mapped(text: str) -> tuple[str, list[int]]:
    chars, imap, i, n = [], [], 0, len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n and (c1 := text[i + 1]):
            if c1 in ("\\", "/", '"', "t"): chars.append("\t" if c1 == "t" else c1); imap.append(i); i += 2; continue
            if c1 == "u" and i + 5 < n and all(ch in _HEX for ch in text[i + 2 : i + 6]): cp = int(text[i + 2 : i + 6], 16); sp2 = 0xD800 <= cp <= 0xDBFF and i + 11 < n and text[i + 6 : i + 8] == "\\u" and all(ch in _HEX for ch in text[i + 8 : i + 12]) and 0xDC00 <= (lo := int(text[i + 8 : i + 12], 16)) <= 0xDFFF; chars.append(chr(0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)) if sp2 else (" " if 0xD800 <= cp <= 0xDFFF else chr(cp))); imap.append(i); i += (12 if sp2 else 6); continue
        chars.append(text[i]); imap.append(i); i += 1
    return "".join(chars), imap
def _expand_ivs(ivs: list[tuple[int, int]]) -> set[int]:
    if not ivs: return set()
    out, (s_lo, s_hi) = set(), (s := sorted(ivs))[0]; [((s_hi := max(s_hi, hi)) if lo <= s_hi + 1 else (out.update(range(s_lo, s_hi + 1)), (s_lo := lo), (s_hi := hi))) for lo, hi in s[1:]]; return out | set(range(s_lo, s_hi + 1))
def _secret_line_flags(text: str, *, is_test: bool = False, _py: bool = True, redact_trunc: bool = True) -> tuple[set[int], set[int]]:
    if not text: return set(), set()
    starts, hit_ivs, full_ivs, sp = _line_starts(text), [], [], _surrogates_to_space(text)
    views, bases = ([(text, None, True)] + ([(sp, None, False)] if sp != text else [])), [(sp, None)]
    if "\x1b" in sp: [((a := _strip_ansi_mapped(sp, r)), views.append((a[0], a[1], False)), bases.append(a)) for r in (" ", "")]
    [(cm := ([bm[k] for k in jm[1]] if bm is not None else jm[1]), views.append((js, cm, False)), bases.append((js, cm))) for bs, bm in list(bases) if "\\" in bs and (js := (jm := _unescape_json_mapped(bs))[0]) != bs]
    [(us := (um := _unquote_mapped(bs))[0], views.append((us, [bm[k] for k in um[1]] if bm is not None else um[1], False))) for bs, bm in bases if "%" in bs]
    for view_s, imap, is_raw in views:
        max_end, prev_iv, prev_full = -1, (0, -1), False
        for ms, me in _iter_secret_matches(view_s, None, is_test=is_test):
            lo_i, hi_i = (imap[ms], imap[max(ms, me - 1)]) if imap is not None else (ms, max(ms, me - 1)); iv, is_f = (ln_lo := bisect.bisect_right(starts, lo_i), ln_hi := bisect.bisect_right(starts, hi_i)), False; hit_ivs.append(iv)
            if ms < max_end: full_ivs.extend(([prev_iv] if (not prev_full and prev_iv[0] <= prev_iv[1]) else []) + [iv]); prev_full = is_f = True
            elif (not is_raw) or ln_lo != ln_hi: full_ivs.append(iv); is_f = True
            if me > max_end: max_end, prev_iv, prev_full = me, iv, is_f
    py_h = py_concat_secret_lines(text, is_test=is_test, redact_trunc=redact_trunc) if (_py and _has_py_secret_cand(text)) else set(); return (_expand_ivs(hit_ivs) | py_h), (_expand_ivs(full_ivs) | py_h)
secret_lines_in_text, has_secret_raw, public_path, has_home_path, _repl_home, _eol, _redact_lns = (lambda t, *, is_test=False, _py=True, redact_trunc=True: _secret_line_flags(t, is_test=is_test, _py=_py, redact_trunc=redact_trunc)[0]), (lambda s, *, is_test=False, _py=True: bool(secret_lines_in_text(s, is_test=is_test, _py=_py))), (lambda r: "<REDACTED_SECRET>" if has_secret_raw(r, is_test=False) else safe_utf8(r)), (lambda s: bool(HOME_PATH_RE.search(s) or ("%" in s and HOME_PATH_RE.search(unquote(s))))), (lambda m: "<REDACTED_HOME>/" if m.group(0).endswith(("/", "\\")) else "<REDACTED_HOME>"), (lambda ln: "\r\n" if ln.endswith("\r\n") else ("\n" if ln.endswith("\n") else ("\r" if ln.endswith("\r") else ""))), (lambda s, hit_lns: "".join(("<REDACTED_SECRET>" + _eol(ln)) if i in hit_lns else ln for i, ln in enumerate(s.splitlines(keepends=True), 1)) if (s and hit_lns) else s)
def scrub_secrets(text: str, *, _py: bool = True) -> tuple[str, int]:
    if not text or not (sec_lns := (sf := _secret_line_flags(text, is_test=False, _py=_py))[0]): return text, 0
    full_lns, out_lns, n_red = sf[1], [], 0
    for idx, ln in enumerate(text.splitlines(keepends=True), 1):
        if idx not in sec_lns: out_lns.append(ln); continue
        eol, body = (e := _eol(ln)), (ln[: len(ln) - len(e)] if e else ln); ok_p = idx not in full_lns and "%" not in body and SECRET_RE.search(body) and (cn := SECRET_RE.subn("<REDACTED_SECRET>", body))[1] > 0 and not has_secret_raw(cn[0], is_test=False, _py=_py); out_lns.append((cn[0] if ok_p else "<REDACTED_SECRET>") + eol); n_red += (cn[1] if ok_p else 1)
    res = "".join(out_lns); rem = secret_lines_in_text(res, is_test=False, _py=_py); res, n_red = (_redact_lns(res, rem), n_red + len(rem)) if rem else (res, n_red); return ("<REDACTED_SECRET>", n_red + 1) if (rem and has_secret_raw(res, is_test=False, _py=_py)) else (res, n_red)
def scrub_text(text: str, *, _py: bool = True) -> tuple[str, int]:
    out, n1, c = *scrub_secrets(text, _py=_py), [0]; out = _ENC_TOK_RE.sub(lambda m: "<REDACTED_HOME>" if ("%" in (t := m.group(0)) and HOME_PATH_RE.search(unquote(t)) and not c.__setitem__(0, c[0] + 1)) else m.group(0), out) if ("%" in out and HOME_PATH_RE.search(unquote(out))) else out; out, n2 = HOME_PATH_RE.subn(_repl_home, out); return out, (n1 + c[0] + n2)
def scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, str): return ("<REDACTED_SECRET>" if has_secret_raw(obj, is_test=False) else safe_utf8(obj)) if any(0xD800 <= ord(c) <= 0xDFFF for c in obj) else scrub_secrets(obj)[0]
    if not isinstance(obj, dict): return [scrub_json_obj(x) for x in obj] if isinstance(obj, list) else obj
    out, seen_k = {}, {}
    for k, v in obj.items():
        ks, bk = str(k), scrub_json_obj(str(k)); idx = seen_k.get(bk, 1)
        while (nk := bk if idx == 1 else f"{bk}#{idx}") in out: idx += 1
        seen_k[bk] = idx + 1; out[nk] = "<REDACTED_SECRET>" if (_is_auth_key(ks) and isinstance(v, str) and has_secret_raw(f"Authorization: {v}", is_test=False)) else scrub_json_obj(v)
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
        if (anc.exists() and not anc.is_dir()) or (err := _check_target_file(final_target := (real_parent := raw.parent.resolve()) / raw.name, out_path)): return None, (f"pack parent is not a directory: {out_path}" if (anc.exists() and not anc.is_dir()) else err)
        if repo_root is not None:
            rr, syn_abs, raw_full = repo_root.expanduser().resolve(), Path(os.path.abspath(str(raw))), (raw if raw.is_absolute() else (Path.cwd() / raw)); bases, entered, cur = {rr, Path(os.path.abspath(str(repo_root.expanduser())))} | ({Path(os.path.abspath(str(repo_raw.expanduser())))} if repo_raw is not None else set()), False, (Path(raw_full.anchor) if raw_full.anchor else Path("."))
            for part in raw_full.parts[1 if raw_full.anchor else 0 : -1]:
                if Path(os.path.normpath(str(cur := cur / part))) in bases or ((cur_res := _safe_res(cur)) is not None and cur_res == rr): entered = True; continue
                if (entered := entered or (cur_res is not None and cur_res.is_relative_to(rr))) and is_link_or_junction(cur) and (cur_res is None or not cur_res.is_relative_to(rr)): return None, f"pack parent link/junction escapes repository: {out_path}"
            if (entered or any(syn_abs.is_relative_to(b) for b in bases)) and not real_parent.is_relative_to(rr): return None, f"pack resolved parent escapes repository: {out_path}"
        return final_target, None
    except (OSError, RuntimeError, ValueError) as exc: return None, f"invalid pack target: {exc}"
