"""Shared secret/path scrubbing, UTF-8 key encoding, Markdown link parsing, and safe target validation (stdlib only)."""
from __future__ import annotations
import ast, bisect, collections, io, keyword, os, re, stat, sys, tokenize  # noqa: E401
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
_FS_START, _FS_MID, _FS_END, _CLOSE = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_MIDDLE", -1), getattr(tokenize, "FSTRING_END", -1), {"(": ")", "[": "]", "{": "}"}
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
            continue
        if (spec := ("auth", hm.end(), _B64_RE, 4) if (c0 in "Aa" and (hm := _AUTH_HDR_RE.match(vs, p))) else next(((fk, pm.end(), bre, mb) for fk, pre, bre, mb in _TOK_SPECS if (pm := pre.match(vs, p))), None)) is None: continue
        fk, h_end, bre, mb = spec; end, lph, emitted = fam_state.get(fk, (-1, -1, False))
        if h_end > end:
            bm = bre.match(vs, h_end); end, lph, emitted = (bm.end() if bm else h_end), -1, False
            if is_test and (end - h_end) >= mb: lph = max((phm.start() for phm in _UNANCHORED_PH_RE.finditer(vs, p, end)), default=-1)
            fam_state[fk] = (end, lph, False)
        if emitted or (end - h_end) < mb or (is_test and (p <= lph or _PREFIX_PH_RE.match(vs, p))): continue
        fam_state[fk] = (end, lph, True); yield p, end
def _buf_has_secret(buf: list[str], *, is_test: bool) -> bool:
    joined, pos = "".join(buf), 0; b_offs = {0, *(pos := pos + len(c) for c in buf)}
    sp = _surrogates_to_space(joined); views: list[tuple[str, set[int]]] = [(joined, b_offs)] + ([(sp, b_offs)] if sp != joined else [])
    if "%" in sp: dec, imap = _unquote_mapped(sp); views.append((dec, {j for j, oi in enumerate(imap) if oi in b_offs and (j == 0 or imap[j - 1] != oi)}))
    return any(next(_iter_secret_matches(vs, v_offs, is_test=is_test), None) is not None for vs, v_offs in views)
def _tok_concat_hits(phys_lines: list[str], phys_starts: list[int], base: int, sp_starts: list[int], *, is_test: bool) -> tuple[set[int], int | None, bool]:
    hits, buf, span, has_esc, f_stack, plus_p, closed_p, str_d, prev_call, at_stmt, w_str_d = set(), [], [], False, [], False, False, 0, False, True, 0
    auth_ctx, auth_span, ann_ok, auth_sep, ann_stk, last_row, err_row, is_ind, n_p, it = 0, [], False, "", [], 0, None, False, len(phys_lines), iter(range(base, len(phys_lines)))
    tok_gen, pend, pend_err = tokenize.generate_tokens(lambda: phys_lines[i] if (i := next(it, -1)) >= 0 else ""), collections.deque(), None
    def _trng(tok: tokenize.TokenInfo) -> range:
        o0 = phys_starts[min(base + tok.start[0] - 1, n_p - 1)] + tok.start[1]; return range(bisect.bisect_right(sp_starts, o0), bisect.bisect_right(sp_starts, max(o0, phys_starts[min(base + tok.end[0] - 1, n_p - 1)] + tok.end[1] - 1)) + 1)
    def _has_stmt_colon() -> bool:
        nonlocal last_row, pend_err; d, saw_c = 0, False
        try:
            for nt in tok_gen:
                pend.append(nt); last_row = max(last_row, nt.end[0])
                if nt.type == tokenize.OP: d, saw_c = (d + 1 if nt.string in _CLOSE else (max(0, d - 1) if nt.string in ")]}" else d)), (saw_c or (d == 0 and nt.string == ":"))
                if nt.type in (tokenize.NEWLINE, tokenize.ENDMARKER): break
        except (IndentationError, tokenize.TokenError, ValueError) as exc: pend_err = exc
        return saw_c
    def _flush() -> tuple[bool, list[int], bool]:
        nonlocal has_esc
        if not buf: return False, [], False
        if (len(buf) >= 2 or has_esc) and _buf_has_secret(buf, is_test=is_test): hits.update(span)
        if auth_ctx == 2 and _buf_has_secret(["Authorization: ", *buf], is_test=is_test): hits.update(auth_span); hits.update(span)
        was_a, prev_s = (auth_ctx not in (2, 3, 4)) and bool(_AUTH_KEY_RE.search("".join(buf).strip())), list(span)
        buf.clear(); span.clear(); has_esc = False; return was_a, prev_s, True
    try:
        while pend or pend_err is not None or (nt := next(tok_gen, None)) is not None:
            if not pend and pend_err is not None: raise pend_err
            tok = pend.popleft() if pend else nt; last_row = max(last_row, tok.end[0])
            if tok.type in (tokenize.STRING, _FS_START):
                if closed_p: _flush(); closed_p, str_d = False, 0
                plus_p, prev_call, at_stmt, w_str_d = False, False, False, 0
                if auth_ctx == 1 or (auth_ctx == 4 and not ann_stk): auth_ctx, auth_span, ann_ok, auth_sep, ann_stk = 0, [], False, "", []
                if tok.type == tokenize.STRING: has_esc = has_esc or ("\\" in tok.string); buf.append(_dec_py_str(tok.string)); span.extend(_trng(tok))
                else: q = tok.string.lstrip("fFrRuUbB"); f_stack.append((q or '"', "r" in tok.string[: len(tok.string) - len(q)].lower()))
            elif tok.type == _FS_MID: q, is_r = f_stack[-1] if f_stack else ('"', False); has_esc = has_esc or ((not is_r) and "\\" in tok.string); buf.append(_dec_fmid(tok.string, q, is_r)); span.extend(_trng(tok))
            elif tok.type == _FS_END: f_stack.pop() if f_stack else None
            elif tok.type in (tokenize.NL, tokenize.COMMENT, tokenize.ENCODING): continue
            elif tok.type == tokenize.OP and tok.string == "+" and buf and not f_stack: plus_p, closed_p, prev_call, at_stmt, w_str_d = True, False, False, False, 0
            elif tok.type == tokenize.OP and tok.string == "(" and not f_stack and not prev_call and (not buf or plus_p): str_d += 1; at_stmt, w_str_d = False, 0; ann_stk.append("g" if auth_ctx == 2 else ")") if auth_ctx in (2, 3, 4) else None
            elif tok.type == tokenize.OP and tok.string == ")" and buf and not f_stack and str_d > 0: str_d -= 1; closed_p, prev_call, at_stmt, w_str_d = True, True, False, 0; ann_stk.pop() if (auth_ctx in (2, 3, 4) and ann_stk and ann_stk[-1] in (")", "g")) else None
            else:
                prev_sd, prev_wd = str_d, w_str_d; plus_p, closed_p = False, False; was_a, prev_s, had_b = _flush(); op = tok.string if tok.type == tokenize.OP else ""
                w_str_d, str_d = (prev_sd if (prev_sd > 0 and not had_b and tok.type == tokenize.NAME and not keyword.iskeyword(tok.string)) else 0), (prev_wd if (prev_wd > 0 and op == ":=") else 0)
                is_soft = at_stmt and tok.type == tokenize.NAME and tok.string in ("match", "case") and _has_stmt_colon()
                prev_call = (tok.type == tokenize.NAME and not keyword.iskeyword(tok.string) and not is_soft) or op in (")", "]")
                at_stmt = tok.type in (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT) or (at_stmt and (op in (">", ">>", "...") or (tok.type == tokenize.NAME and tok.string == "E" and tok.start[1] == 0)))
                if was_a: auth_ctx, auth_span, ann_ok, auth_sep, ann_stk = (2, prev_s, False, op, []) if op in (":", "=", ",") else ((1, prev_s, op == "]", "", []) if op in (")", "]") else (0, [], False, "", []))
                elif tok.type == tokenize.NAME and _AUTH_KEY_RE.search(tok.string) and auth_ctx not in (3, 4): auth_ctx, auth_span, ann_ok, auth_sep, ann_stk = 1, list(_trng(tok)), True, "", []
                elif auth_ctx == 1 and op in (")", "]"): ann_ok = ann_ok or (op == "]")
                elif auth_ctx == 1 and op in (":", "=", ","): auth_ctx, auth_sep, ann_stk = 2, op, []
                elif auth_ctx == 2 and (auth_sep == "=" or (auth_sep == ":" and not ann_ok and ann_stk and all(x == "g" for x in ann_stk))) and not had_b and tok.type == tokenize.NAME and not keyword.iskeyword(tok.string): auth_ctx = 4
                elif auth_ctx == 2 and ann_ok and auth_sep == ":" and had_b and op in ("=", "|"): auth_ctx, auth_sep, ann_stk = (2, "=", []) if op == "=" else (3, ":", ann_stk)
                elif auth_ctx == 2 and ann_ok and auth_sep == ":" and had_b and ann_stk and (op == ann_stk[-1] or (op == ")" and ann_stk[-1] == "g")): auth_ctx = 3; ann_stk.pop()
                elif auth_ctx == 2 and ann_ok and auth_sep == ":" and not had_b and (tok.type == tokenize.NAME or op == "["): auth_ctx = 3; ann_stk.append("]") if op == "[" else None
                elif (auth_ctx in (3, 4) and op == "=" and not ann_stk) or (auth_ctx == 4 and prev_wd > 0 and op == ":=" and ann_stk and all(x == "g" for x in ann_stk)): auth_ctx, auth_sep = 2, "="
                elif auth_ctx in (3, 4) and op in _CLOSE: ann_stk.append(_CLOSE[op])
                elif auth_ctx in (3, 4) and ann_stk and (op == ann_stk[-1] or (op == ")" and ann_stk[-1] == "g")): ann_stk.pop()
                elif auth_ctx in (3, 4) and ((ann_stk and tok.type not in (tokenize.NEWLINE, tokenize.ENDMARKER, tokenize.ERRORTOKEN)) or tok.type == tokenize.NAME or op == "." or (auth_ctx == 3 and op == "|")): pass
                else: auth_ctx, auth_span, ann_ok, auth_sep, ann_stk = 0, [], False, "", []
    except IndentationError as exc: err_row, is_ind = int(getattr(exc, "lineno", 0) or (last_row + 1)), True
    except tokenize.TokenError as exc: err_row = int(exc.args[1][0]) if (len(exc.args) > 1 and isinstance(exc.args[1], tuple)) else (last_row + 1)
    except ValueError: err_row = last_row + 1
    finally: _flush()
    return hits, err_row, is_ind
def py_concat_secret_lines(text: str, *, is_test: bool = False) -> set[int]:
    if not text or not _has_py_secret_cand(text): return set()
    sp_starts, phys_lines, phys_starts, pos, rd = _line_starts(text), [], [], 0, io.StringIO(text).readline
    while ln := rd(): phys_lines.append(ln); phys_starts.append(pos); pos += len(ln)
    n_p = len(phys_lines); suf_q, suf_a, suf_b, suf_bs, rq, ra, rb, rbs = [0] * n_p, [False] * n_p, [False] * n_p, [False] * n_p, 0, False, False, False
    for i in range(n_p - 1, -1, -1):
        low = phys_lines[i].lower(); rq += phys_lines[i].count('"') + phys_lines[i].count("'"); ra, rb, rbs = ra or ("authorization" in low), rb or ("bearer" in low or "%" in phys_lines[i]), rbs or ("\\" in phys_lines[i]); suf_q[i], suf_a[i], suf_b[i], suf_bs[i] = rq, ra, rb, rbs
    hits, err_lns, cur = set(), set(), 0
    while cur < n_p and (suf_q[cur] >= 4 or (suf_q[cur] >= 2 and (suf_bs[cur] or (suf_a[cur] and suf_b[cur])))):
        h, err_r, is_ind = _tok_concat_hits(phys_lines, phys_starts, cur, sp_starts, is_test=is_test); hits.update(h)
        if err_r is None: break
        err_lns.update(phys_to_sp_lines(text, e_ln := min(n_p, cur + err_r), e_ln, idx=(sp_starts, phys_starts))); cur += max(1, (err_r - 1) if is_ind else err_r)
    if err_lns: hits.update(idx for idx, ln in enumerate(text.splitlines(), 1) if idx in err_lns and idx not in hits and _has_py_secret_cand(ln) and _tok_concat_hits([ln.lstrip()], [0], 0, [0], is_test=is_test)[0])
    return hits
def line_index(text: str) -> tuple[list[int], list[int]]: return _line_starts(text), [0, *(m.end() for m in re.finditer(r"\r\n|\n|\r", text))]
def phys_to_sp_bounds(text: str, r0: int, r1: int, *, idx: tuple[list[int], list[int]] | None = None) -> tuple[int, int]:
    sp_starts, p_starts = line_index(text) if idx is None else idx; o0 = p_starts[max(0, min(r0 - 1, len(p_starts) - 1))]; o1 = (p_starts[r1] - 1) if r1 < len(p_starts) else max(o0, len(text) - 1)
    return bisect.bisect_right(sp_starts, o0), bisect.bisect_right(sp_starts, max(o0, o1))
def phys_to_sp_lines(text: str, r0: int, r1: int, *, idx: tuple[list[int], list[int]] | None = None) -> set[int]: return set(range((b := phys_to_sp_bounds(text, r0, r1, idx=idx))[0], b[1] + 1))
def _esc_char(c: str) -> str: return f"\\x{o - 0xDC00:02x}" if 0xDC80 <= (o := ord(c)) <= 0xDCFF else (f"\\u{o:04x}" if 0xD800 <= o <= 0xDFFF else c)
def _surrogates_to_space(s: str) -> str: return "".join(" " if 0xD800 <= ord(c) <= 0xDFFF else c for c in s)
def safe_utf8(s: str) -> str:
    try: return s if (s.encode("utf-8") or True) else s
    except UnicodeEncodeError: return "".join(_esc_char(c) for c in s)
def safe_rel_key(s: str) -> str: return safe_utf8(s) if "\\" not in s else "".join("\\\\" if c == "\\" else _esc_char(c) for c in s)
def is_link_or_junction(p: Path, *, raise_oserror: bool = False) -> bool:
    try: return True if p.is_symlink() else bool((rp := getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)) and (getattr(os.lstat(p), "st_file_attributes", 0) & rp))
    except FileNotFoundError: return False
    except OSError:
        if raise_oserror: raise
        return False
def _line_starts(text: str) -> list[int]:
    pos = 0; return [pos - len(ln) for ln in text.splitlines(keepends=True) if (pos := pos + len(ln)) >= 0] or [0]
def iter_md_links(line: str) -> list[str]:
    out, i, n = [], 0, len(line)
    while (pos := line.find("](", i)) >= 0:
        if (pos > 0 and line[pos - 1] == "\\") or (lb := line.rfind("[", 0, pos)) < 0 or (lb > 0 and line[lb - 1] == "!"): i = pos + 2; continue
        j, depth, in_q = pos + 2, 1, ""
        while j < n and depth > 0:
            if (ch := line[j]) == "\\" and j + 1 < n: j += 2; continue
            if in_q: in_q = "" if ch == in_q else in_q
            elif ch in ('"', "'"): in_q = ch
            elif ch in "()": depth += 1 if ch == "(" else -1
            j += 1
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
            if (b0 := int(text[i + 1 : i + 3], 16)) < 0x80: chars.append(chr(b0)); idx_map.append(i); i += 3; continue
            start_i, bs, i = i, bytearray([b0]), i + 3
            while i + 2 < n and text[i] == "%" and text[i + 1] in _HEX and text[i + 2] in _HEX and (bx := int(text[i + 1 : i + 3], 16)) >= 0x80: bs.append(bx); i += 3
            dec = bs.decode("utf-8", errors="replace"); chars.append(dec); idx_map.extend([start_i] * len(dec))
        else: chars.append(text[i]); idx_map.append(i); i += 1
    return "".join(chars), idx_map
def _expand_ivs(ivs: list[tuple[int, int]]) -> set[int]:
    if not ivs: return set()
    out: set[int] = set(); s_lo, s_hi = (s := sorted(ivs))[0]
    for lo, hi in s[1:]:
        if lo <= s_hi + 1: s_hi = max(s_hi, hi)
        else: out.update(range(s_lo, s_hi + 1)); s_lo, s_hi = lo, hi
    out.update(range(s_lo, s_hi + 1)); return out
def _secret_line_flags(text: str, *, is_test: bool = False, _py: bool = True) -> tuple[set[int], set[int]]:
    if not text: return set(), set()
    starts, hit_ivs, full_ivs, sp = _line_starts(text), [], [], _surrogates_to_space(text)
    views: list[tuple[str, list[int] | None, bool]] = [(text, None, True)] + ([(sp, None, False)] if sp != text else [])
    if "%" in sp: dec, imap = _unquote_mapped(sp); views.append((dec, imap, False))
    for view_s, imap, is_raw in views:
        max_end, prev_iv, prev_full = -1, (0, -1), False
        for ms, me in _iter_secret_matches(view_s, None, is_test=is_test):
            lo_i, hi_i = (imap[ms], imap[max(ms, me - 1)]) if imap is not None else (ms, max(ms, me - 1))
            iv, is_f = (ln_lo := bisect.bisect_right(starts, lo_i), ln_hi := bisect.bisect_right(starts, hi_i)), False; hit_ivs.append(iv)
            if ms < max_end: full_ivs.extend(([prev_iv] if (not prev_full and prev_iv[0] <= prev_iv[1]) else []) + [iv]); prev_full = is_f = True
            elif (not is_raw) or ln_lo != ln_hi: full_ivs.append(iv); is_f = True
            if me > max_end: max_end, prev_iv, prev_full = me, iv, is_f
    hits, full = _expand_ivs(hit_ivs), _expand_ivs(full_ivs)
    if _py and _has_py_secret_cand(text): py_h = py_concat_secret_lines(text, is_test=is_test); hits.update(py_h); full.update(py_h)
    return hits, full
def secret_lines_in_text(text: str, *, is_test: bool = False) -> set[int]: return _secret_line_flags(text, is_test=is_test)[0]
def has_secret_raw(s: str, *, is_test: bool = False) -> bool: return bool(secret_lines_in_text(s, is_test=is_test))
def public_path(raw_s: str) -> str: return "<REDACTED_SECRET>" if has_secret_raw(raw_s, is_test=False) else safe_utf8(raw_s)
def has_home_path(s: str) -> bool: return bool(HOME_PATH_RE.search(s) or ("%" in s and HOME_PATH_RE.search(unquote(s))))
def _repl_home(m: re.Match[str]) -> str: return "<REDACTED_HOME>/" if m.group(0).endswith(("/", "\\")) else "<REDACTED_HOME>"
def _eol(ln: str) -> str: return "\r\n" if ln.endswith("\r\n") else ("\n" if ln.endswith("\n") else ("\r" if ln.endswith("\r") else ""))
def scrub_secrets(text: str) -> tuple[str, int]:
    if not text or not (sec_lns := (sf := _secret_line_flags(text, is_test=False))[0]): return text, 0
    full_lns, out_lns, n_red = sf[1], [], 0
    for idx, ln in enumerate(text.splitlines(keepends=True), 1):
        if idx not in sec_lns: out_lns.append(ln); continue
        eol = _eol(ln); body = ln[: len(ln) - len(eol)] if eol else ln
        if idx not in full_lns and "%" not in body and SECRET_RE.search(body):
            clean, n = SECRET_RE.subn("<REDACTED_SECRET>", body)
            if n > 0 and not has_secret_raw(clean, is_test=False): out_lns.append(clean + eol); n_red += n; continue
        out_lns.append("<REDACTED_SECRET>" + eol); n_red += 1
    res = "".join(out_lns)
    if rem := secret_lines_in_text(res, is_test=False):
        res, n_red = _redact_lns(res, rem), n_red + len(rem)
        if has_secret_raw(res, is_test=False): return "<REDACTED_SECRET>", n_red + 1
    return res, n_red
def scrub_text(text: str) -> tuple[str, int]:
    out, n1 = scrub_secrets(text); c = [0]
    if "%" in out and HOME_PATH_RE.search(unquote(out)): out = _ENC_TOK_RE.sub(lambda m: "<REDACTED_HOME>" if ("%" in (t := m.group(0)) and HOME_PATH_RE.search(unquote(t)) and not c.__setitem__(0, c[0] + 1)) else m.group(0), out)
    out, n2 = HOME_PATH_RE.subn(_repl_home, out); return out, (n1 + c[0] + n2)
def scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, str): return ("<REDACTED_SECRET>" if has_secret_raw(obj, is_test=False) else safe_utf8(obj)) if any(0xD800 <= ord(c) <= 0xDFFF for c in obj) else scrub_secrets(obj)[0]
    if isinstance(obj, list): return [scrub_json_obj(x) for x in obj]
    if not isinstance(obj, dict): return obj
    out: dict[str, Any] = {}
    for k, v in obj.items():
        base_k, idx = scrub_json_obj(str(k)), 2; nk = base_k
        while nk in out: nk, idx = f"{base_k}#{idx}", idx + 1
        out[nk] = scrub_json_obj(v)
    return out
def _res_inside(p: Path, root: Path, raise_oserror: bool) -> bool:
    try: return p.resolve().is_relative_to(root)
    except (FileNotFoundError, ValueError, RuntimeError): return False
    except OSError:
        if raise_oserror: raise
        return False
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
    if p.exists() and not p.is_file(): return f"pack target is not a regular file: {label}"
    try: return f"pack target has multiple hardlinks (refusing shared inode): {label}" if (p.exists() and os.lstat(p).st_nlink > 1) else None
    except OSError as exc: return f"pack target unreadable: {exc}"
def validate_pack_target(out_path: Path, repo_root: Path | None = None, repo_raw: Path | None = None) -> tuple[Path | None, str | None]:
    try:
        raw = out_path.expanduser()
        if raw.name in ("", ".", ".."): return None, f"pack target is not a regular file: {out_path}"
        if err := _check_target_file(raw, out_path): return None, err
        if is_link_or_junction(raw.parent) and not raw.parent.exists(): return None, f"pack parent is a dangling symlink: {out_path}"
        anc = raw.parent
        while not anc.exists() and anc.parent != anc: anc = anc.parent
        if anc.exists() and not anc.is_dir(): return None, f"pack parent is not a directory: {out_path}"
        real_parent = raw.parent.resolve(); final_target = real_parent / raw.name
        if err := _check_target_file(final_target, out_path): return None, err
        if repo_root is not None:
            rr, syn_abs, raw_full = repo_root.expanduser().resolve(), Path(os.path.abspath(str(raw))), (raw if raw.is_absolute() else (Path.cwd() / raw))
            bases = {rr, Path(os.path.abspath(str(repo_root.expanduser())))} | ({Path(os.path.abspath(str(repo_raw.expanduser())))} if repo_raw is not None else set())
            lexical_inside, entered, cur = any(syn_abs.is_relative_to(b) for b in bases), False, (Path(raw_full.anchor) if raw_full.anchor else Path("."))
            for part in raw_full.parts[1 if raw_full.anchor else 0 : -1]:
                cur, cur_res = cur / part, None
                try: cur_res = cur.resolve()
                except (OSError, RuntimeError): pass
                if Path(os.path.normpath(str(cur))) in bases or (cur_res is not None and cur_res == rr): entered = True; continue
                entered = entered or (cur_res is not None and cur_res.is_relative_to(rr))
                if entered and is_link_or_junction(cur) and (cur_res is None or not cur_res.is_relative_to(rr)): return None, f"pack parent link/junction escapes repository: {out_path}"
            if (entered or lexical_inside) and not real_parent.is_relative_to(rr): return None, f"pack resolved parent escapes repository: {out_path}"
        return final_target, None
    except (OSError, RuntimeError, ValueError) as exc: return None, f"invalid pack target: {exc}"
