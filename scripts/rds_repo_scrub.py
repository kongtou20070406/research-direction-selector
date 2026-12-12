"""Shared secret/path scrubbing, UTF-8 key encoding, Markdown link parsing, and safe target validation (stdlib only)."""
from __future__ import annotations
import bisect, os, re, stat, sys  # noqa: E401
from pathlib import Path; from typing import Any; from urllib.parse import unquote; sys.dont_write_bytecode = True  # noqa: E401, E702
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path: sys.path.insert(0, _HERE)
_SECRET_BODY = r"(?:sk-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{20,}|gh[pous]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))[A-Za-z0-9._~+/=-]{4,}|(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-]))"
SECRET_RE, _OVERLAP_ANCHOR_RE = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2})|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4}))" + _SECRET_BODY), re.compile(r"(?=(?i:Authorization|Bearer)|sk-|hf_|gh[pous]_|github_pat_|glpat-|xox[baprs]-|AIza|AKIA)")
_LEFT_OK_RE, _AUTH_KEY_RE, _UNANCHORED_PH_RE, _PREFIX_PH_RE = re.compile(r"(?:^|[^A-Za-z0-9]|%[0-9A-Fa-f]{2}|\\x[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4})$"), re.compile(r"(?:^|[^A-Za-z0-9])authorization$", re.I), re.compile(r"(?:1234567890|abcdefghij|placeholder|00000000)", re.I), re.compile(r"(?:sk|hf|gh[pous])[-_](?:test|fake|dummy|example)", re.I)
_AUTH_HDR_RE, _B64_RE, _AKIA_RE, _BEARER_RE = re.compile(r"(?i:Authorization[\"']?\s*[:=]\s*[\"']?Bearer(?:\s+|%20|\+))"), re.compile(r"[A-Za-z0-9._~+/=-]+"), re.compile(r"AKIA[0-9A-Z]{16}"), re.compile(r"(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-])")
_TOK_SPECS = (("sk-", re.compile(r"sk-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("hf_", re.compile(r"hf_"), re.compile(r"[A-Za-z0-9]+"), 20), ("gh_", re.compile(r"gh[pous]_"), re.compile(r"[A-Za-z0-9]+"), 20), ("ghp", re.compile(r"github_pat_"), re.compile(r"[A-Za-z0-9_]+"), 20), ("glp", re.compile(r"glpat-"), re.compile(r"[A-Za-z0-9_-]+"), 20), ("xox", re.compile(r"xox[baprs]-"), re.compile(r"[A-Za-z0-9-]+"), 16), ("aiz", re.compile(r"AIza"), re.compile(r"[0-9A-Za-z_-]+"), 30))
HOME_PATH_RE = re.compile(r"(?i:[A-Za-z]:[/\\]{1,4}u" + r"sers[/\\]{1,4}(?:[^/\\:*?\"<>|\r\n]{1,40}[/\\]|[^\s/\\\"'`:,;\]>)|\[{}*?<]+))|(?:/U" + r"sers/|/ho" + r"me/)[^\s/\\\"'`:,;\]>)|\[{}*?<]+/?")
_ENC_TOK_RE, _MD_ESC_RE, _HEX, _PHYS_LN_RE = re.compile(r"[^\s\"'`<>()\[\]{}]+"), re.compile(r"\\([()\[\] ])"), frozenset("0123456789abcdefABCDEF"), re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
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
    j, pos = "".join(buf), 0; bo = {0, *(pos := pos + len(c) for c in buf)}; sp = _surrogates_to_space(j); u = _unquote_mapped(sp) if "%" in sp else None
    return any(next(_iter_secret_matches(vs, vo, is_test=is_test), None) is not None for vs, vo in [(j, bo)] + ([(sp, bo)] if sp != j else []) + ([(u[0], {k for k, oi in enumerate(u[1]) if oi in bo and (k == 0 or u[1][k - 1] != oi)})] if u else []))
def _pysec(): import rds_repo_pysec; return rds_repo_pysec
def _dec_py_str(tok_s: str) -> str: return _pysec()._dec_py_str(tok_s)
def _tok_concat_hits(phys_lines: list[str], phys_starts: list[int], base: int, sp_starts: list[int], *, is_test: bool) -> tuple[set[int], int | None, bool]: return _pysec()._tok_concat_hits(phys_lines, phys_starts, base, sp_starts, is_test=is_test)
def py_concat_secret_lines(text: str, *, is_test: bool = False, _in_blk: bool = False, redact_trunc: bool = True) -> set[int]: return _pysec().py_concat_secret_lines(text, is_test=is_test, _in_blk=_in_blk, redact_trunc=redact_trunc)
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
    ss, ps = line_index(text) if idx is None else idx
    r = max(0, min(ln - 1, len(ps) - 1)); lhk = ("lh", r)
    lh = bcache.get(lhk) if bcache is not None else None
    if lh is None:
        lh = phys_to_sp_bounds(text, r + 1, r + 1, idx=(ss, ps))
        if bcache is not None: bcache[lhk] = lh
    lo, hi = lh
    if lo == hi or col <= 0: return lo
    if is_char_col: return bisect.bisect_right(ss, ps[r] + min(max(0, col - (1 if is_end else 0)), max(0, (ps[r + 1] if r + 1 < len(ps) else len(text)) - ps[r] - 1)))
    key = ("b", r); bs = bcache.get(key) if bcache is not None else None
    if bs is None:
        pl = phys_lines[r] if phys_lines is not None else text[ps[r] : (ps[r + 1] if r + 1 < len(ps) else len(text))]
        if pl.isascii(): bs = [s - ps[r] for s in ss[lo - 1 : hi]]
        else:
            bs, pc, ab = [], 0, 0
            for s in ss[lo - 1 : hi]: nc = s - ps[r]; ab += len(pl[pc:nc].encode("utf-8")); bs.append(ab); pc = nc
        if bcache is not None: bcache[key] = bs
    c_eff = max(0, col - 1) if is_end else col
    return lo if (len(bs) <= 1 or c_eff < bs[1]) else (lo + bisect.bisect_right(bs, c_eff) - 1)
def iter_md_links(line: str) -> list[str]:
    out, i, n, lb_scan, last_lb, no_gt, no_tc, rp_lo, rp_hi = [], 0, len(line), 0, -1, False, set(), -1, -1
    while (pos := line.find("](", i)) >= 0:
        if (flb := line.rfind("[", lb_scan, pos)) >= 0: last_lb = flb
        lb_scan = pos + 2
        if (pos > 0 and line[pos - 1] == "\\") or last_lb < 0 or (last_lb > 0 and line[last_lb - 1] == "!"): i = pos + 2; (last_lb := -1) if not (pos > 0 and line[pos - 1] == "\\") else None; continue
        j, depth, in_q, ang = pos + 2, 1, "", ""
        while j < n and line[j].isspace(): j += 1
        if j < n and line[j] == "<":
            if no_gt: i = pos + 2; last_lb = -1; continue
            k0 = j = j + 1
            while j < n and line[j] not in "><": j += 2 if (line[j] == "\\" and j + 1 < n) else 1
            if j < n and line[j] == ">":
                ang, j = line[k0:j], j + 1; j_gt = j
                while j < n and line[j].isspace(): j += 1
                had_ws, rew = j > j_gt, -1
                if had_ws and j < n and line[j] in ('"', "'", "("):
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
                if j < n and line[j] == ")": out.append(_MD_ESC_RE.sub(r"\1", ang)); i = lb_scan = j + 1; last_lb = -1; continue
                i = lb_scan = (rew if rew >= 0 else max(pos + 2, j)); last_lb = -1; continue
            no_gt = no_gt or j >= n; i, last_lb = pos + 2, -1; continue
        while j < n and depth > 0: ch = line[j]; in_q, depth, j = (in_q, depth, j + 2) if (ch == "\\" and j + 1 < n) else ((("" if ch == in_q else in_q) if in_q else (ch if (ch in ('"', "'") and j > pos + 2 and line[j - 1].isspace()) else "")), (depth + (0 if in_q else (1 if ch == "(" else (-1 if ch == ")" else 0)))), j + 1)
        if depth == 0:
            if ang: out.append(_MD_ESC_RE.sub(r"\1", ang))
            elif body := line[pos + 2 : j - 1].strip():
                k = 0
                while k < len(body) and not body[k].isspace(): k += 2 if (body[k] == "\\" and k + 1 < len(body)) else 1
                out.append(_MD_ESC_RE.sub(r"\1", body[:k]))
        i = lb_scan = j; last_lb = -1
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
def _secret_line_flags(text: str, *, is_test: bool = False, _py: bool = True, redact_trunc: bool = True) -> tuple[set[int], set[int]]:
    if not text: return set(), set()
    starts, hit_ivs, full_ivs, sp = _line_starts(text), [], [], _surrogates_to_space(text)
    for view_s, imap, is_raw in [(text, None, True)] + ([(sp, None, False)] if sp != text else []) + ([(u[0], u[1], False)] if ("%" in sp and (u := _unquote_mapped(sp))) else []):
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
    res = "".join(out_lns); rem = secret_lines_in_text(res, is_test=False, _py=_py); res, n_red = (_redact_lns(res, rem), n_red + len(rem)) if rem else (res, n_red)
    return ("<REDACTED_SECRET>", n_red + 1) if (rem and has_secret_raw(res, is_test=False, _py=_py)) else (res, n_red)
def scrub_text(text: str, *, _py: bool = True) -> tuple[str, int]:
    out, n1, c = *scrub_secrets(text, _py=_py), [0]
    if "%" in out and HOME_PATH_RE.search(unquote(out)): out = _ENC_TOK_RE.sub(lambda m: "<REDACTED_HOME>" if ("%" in (t := m.group(0)) and HOME_PATH_RE.search(unquote(t)) and not c.__setitem__(0, c[0] + 1)) else m.group(0), out)
    out, n2 = HOME_PATH_RE.subn(_repl_home, out); return out, (n1 + c[0] + n2)
def scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, str): return ("<REDACTED_SECRET>" if has_secret_raw(obj, is_test=False) else safe_utf8(obj)) if any(0xD800 <= ord(c) <= 0xDFFF for c in obj) else scrub_secrets(obj)[0]
    if not isinstance(obj, dict): return [scrub_json_obj(x) for x in obj] if isinstance(obj, list) else obj
    out, seen_k = {}, {}
    for k, v in obj.items():
        bk = scrub_json_obj(str(k)); idx = seen_k.get(bk, 1)
        while (nk := bk if idx == 1 else f"{bk}#{idx}") in out: idx += 1
        seen_k[bk] = idx + 1; out[nk] = scrub_json_obj(v)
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
