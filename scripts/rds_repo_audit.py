"""Deterministic 0-token whole-repository health & risk scanner (stdlib only; Confirmed / Suspicions / Unchecked)."""
from __future__ import annotations
import argparse, bisect, hashlib, io, json, os, re, subprocess as _sp, sys, tempfile, tokenize
from collections import Counter, defaultdict; from pathlib import Path; from urllib.parse import unquote; from xml.etree import ElementTree as ET; sys.dont_write_bytecode = True
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_pack, rds_repo_pyast, rds_repo_scrub; _pk, _pa, _sc = rds_repo_pack, rds_repo_pyast, rds_repo_scrub
_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", "env", "node_modules", "dist", "build", ".gate_cache", ".worktrees", "checkpoints", "wandb", ".rds", ".egg-info"})
_TEXT_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".sh", ".ps1", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".md", ".tex", ".bib", ".txt", ".csv", ".tsv", ".lean", ".sql", ".html", ".css"})
_CODE_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".sh", ".ps1", ".lean", ".tex", ".sql"})
_ARTIFACT_EXTS = frozenset({".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".npy", ".tar", ".gz", ".zip", ".bin", ".parquet", ".h5", ".onnx", ".png", ".jpg", ".jpeg", ".pdf", ".svg"})
_SKIP_LINK_DOCS = frozenset({"NOTICE.md", "LICENSE.md", "THIRD_PARTY.md", "CHANGELOG.md"})
_MAX_SCAN_BYTES, _FND, _rc = 512 * 1024, (FileNotFoundError, NotADirectoryError), re.compile
_SCHEME_RE, _WIN_DRIVE_RE = _rc(r"^[a-zA-Z][a-zA-Z0-9+.-]+:"), _rc(r"^[a-zA-Z]:")
_f, _disp_id, _scan_python_ast = _pa._f, _pa._disp_id, _pa._scan_python_ast
_srk, _hrs, _path_stays_inside, _has_link_below, _scs, _sbs, _tn = _sc.safe_rel_key, _sc.has_secret_raw, _sc.path_stays_inside, _sc.has_link_below, _sc.scrub_streams, _sc.scrub_secrets, (lambda e: type(e).__name__)
def _usage_err(msg, **extra): return {"ok": False, "usage_error": _sc.scrub_secrets(msg)[0], "confirmed": [], "suspicions": [], "unchecked": [], **extra}
def _safe_rel(p, root):
 try: rr0 = p.relative_to(root).as_posix(); return _srk(rr0), rr0
 except ValueError: return None, ""
def _has_ancestor_git(repo):
 if os.environ.get("GIT_DIR"): return True
 for d in (repo, *repo.parents):
  try: os.lstat(d / ".git"); return True
  except FileNotFoundError: continue
  except OSError: return True
 return False
def _git_info(repo):
 is_git, rev = _has_ancestor_git(repo), ""
 try: is_git = is_git or _sp.check_output(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"], text=True, stderr=_sp.DEVNULL, timeout=10).strip().lower() == "true"
 except (_sp.SubprocessError, OSError): pass
 if not is_git: return "", None, None
 try: r = _sp.check_output(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], text=True, stderr=_sp.DEVNULL, timeout=10).strip(); rev = r if re.fullmatch(r"[0-9a-fA-F]{4,40}", r) else ""
 except (_sp.SubprocessError, OSError): pass
 try: return rev, [repo / p for p in dict.fromkeys(os.fsdecode(part) for part in _sp.check_output(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], stderr=_sp.DEVNULL, timeout=15).split(b"\0") if part)], None
 except (_sp.SubprocessError, OSError) as exc: return rev, None, f"git ls-files failed in git repository ({_tn(exc)}); refused unfiltered filesystem walk to protect .gitignore boundary"
def _walk_pruned(root):
 out, werr = [], []
 def _on_err(exc):
  fn = str(getattr(exc, "filename", "") or "")
  lbl = "<REDACTED_SECRET>" if (fn and _hrs(fn, is_test=False)) else ((_safe_rel(Path(fn), root)[0] if fn else None) or _tn(exc))
  werr.append(f"Directory unreadable during filesystem walk ({lbl}: {_tn(exc)}).")
 for dp, dns, fns in os.walk(root, followlinks=False, onerror=_on_err):
  base = Path(dp)
  dns[:] = [d for d in sorted(dns) if d not in _SKIP_DIRS and not _pk.is_link_or_junction(base / d)]
  out.extend(base / fn for fn in sorted(fns))
 return out, werr
def _collect_inventory(repo, *, max_bytes=_MAX_SCAN_BYTES, ex_in=None, ex_ab=None):
 root = repo.expanduser().resolve(); git_rev, listed, git_err = _git_info(root)
 if git_err: return {"repo_root": str(root), "git_rev": git_rev, "source_mode": "git_ls_files_failed", "git_error": git_err, "files": [], "skipped": [], "unreadable": [], "decode_notes": [], "walk_errors": [], "raw_to_pub": {}, "secret_rels": [], "ext_counts": {}, "total_lines": 0}
 cands, we = (listed, []) if listed is not None else _walk_pruned(root)
 ex_a, ex_i, files, sk_l, unr, dn, sr_l, ec, r2p, tl, si = ex_ab or set(), ex_in or set(), [], [], [], [], [], Counter(), {}, 0, 0
 _sk = lambda p_, r_, s_: sk_l.append({"path": p_, "reason": r_, "secret_name": s_})
 _unr = lambda p_, e_, s_: unr.append({"path": p_, "error": type(e_).__name__ if s_ else _sbs(str(e_))[0], "secret_name": s_})
 for p in cands:
  rel, rr = _safe_rel(p, root)
  if not rel or any(part in _SKIP_DIRS for part in Path(rel).parts[:-1]): continue
  is_t, sn = (rr.startswith("tests/") or "/tests/" in rr), _hrs(rr, is_test=False)
  pub = (f"<REDACTED_SECRET_PATH#{si}>" if (si := si + 1) else rel) if sn else rel; r2p[rr] = pub
  if sn: sr_l.append(rr)
  if not _path_stays_inside(p, root): _sk(pub, "symlink_outside_repo", sn); continue
  if _has_link_below(p, root): _sk(pub, "symlink_skipped", sn); continue
  try:
   if not p.exists(): _sk(pub, "deleted_in_worktree", sn); continue
   if not p.is_file(): continue
   res = p.resolve(); st = res.stat()
   if res in ex_a or (st.st_dev, st.st_ino) in ex_i: continue
   sz = st.st_size
  except OSError as exc: _unr(pub, exc, sn); continue
  rext = _srk(p.suffix.lower()) or "(no_ext)"; dext = "(redacted_ext)" if (sn and rext not in _TEXT_EXTS) else rext; ec[dext] += 1
  if sz > max_bytes: _sk(pub, f"oversized ({sz // 1024} KB > {max_bytes // 1024} KB)", sn); continue
  if rext not in _TEXT_EXTS and p.name not in ("Makefile", "Dockerfile", "LICENSE"): _sk(pub, f"non_text_ext ({dext})", sn); continue
  try: raw = res.read_bytes()
  except OSError as exc: _unr(pub, exc, sn); continue
  if b"\x00" in raw[:4096]: _sk(pub, "binary_content", sn); continue
  if rext == ".py":
   try: enc, _ = tokenize.detect_encoding(io.BytesIO(raw).readline); text = raw.decode(enc, errors="replace")
   except (SyntaxError, LookupError, UnicodeError, ValueError) as exc: dn.append(f"{pub}: Python codec decode fallback ({_tn(exc)})"); text = raw.decode("utf-8-sig", errors="replace")
  else: text = raw.decode("utf-8", errors="replace")
  nl = len(text.splitlines()); tl += nl
  files.append({"path": pub, "abs": res, "ext": rext, "bytes": sz, "lines": nl, "sha256": hashlib.sha256(raw).hexdigest()[:12], "text": text, "raw": raw if rext == ".py" else b"", "secret_name": sn, "is_test": is_t or p.name.startswith("test_")})
 return {"repo_root": str(root), "git_rev": git_rev, "source_mode": "git_ls_files" if listed is not None else "filesystem_walk", "git_error": None, "files": files, "skipped": sk_l, "unreadable": unr, "decode_notes": dn, "walk_errors": we, "raw_to_pub": r2p, "secret_rels": sr_l, "ext_counts": dict(ec.most_common(12)), "total_lines": tl}
_strip_ref_defs, _strip_md_code_spans = _pk._strip_ref_defs, _pk._strip_md_code_spans
_H6_RE = _rc(r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?=[ \t>]|/>|$)", re.I)
_H7_RE = _rc(r"(?:<[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*(?:[ \t]*=[ \t]*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*[ \t]*/?>|</[A-Za-z][A-Za-z0-9-]*[ \t]*>)[ \t]*$")
_USE_DFD = (os.stat in getattr(os, "supports_dir_fd", ())) and (os.stat in getattr(os, "supports_follow_symlinks", ())) and (os.open in getattr(os, "supports_dir_fd", ())) and hasattr(os, "O_DIRECTORY")
def _path_inside_cached(cand, root, trie):
 parts = cand.relative_to(root).parts
 if not parts: return True
 nd = trie
 for part in parts:
  if (ch := nd[2].get(part)) is None: break
  if isinstance(st := ch[0], BaseException): raise st
  if st is False: return False
  nd = ch
 else:
  if nd[1] is not None: return _sc._rethrow(nd[1]) if isinstance(nd[1], BaseException) else nd[1]
 def _mk(ok_d, ok_t):
  u = trie
  for part in parts: u = u[2].setdefault(part, [ok_d, None, {}]); (u.__setitem__(0, ok_d) if u[0] is None else None)
  u[1] = ok_t; return ok_t
 if not _USE_DFD or len(parts) <= 16:
  try:
   if not cand.exists(): return _mk(None, False)
   res = cand.resolve(strict=True)
  except (*_FND, RuntimeError): return _mk(None, False)
  except OSError as exc: _mk(None, exc); raise
  if not res.is_relative_to(root): return _mk(None, False)
  nc = os.path.normcase
  if nc(str(res)) == nc(str(cand)) and not _sc.is_link_or_junction(cand, raise_oserror=True): return _mk(True, True)
  try:
   pr = cand.parent.resolve(strict=True)
   if not pr.is_relative_to(root): return _mk(None, False)
   if nc(str(pr)) == nc(str(cand.parent)) and not _sc.is_link_or_junction(cand.parent, raise_oserror=True): return _mk(True, True)
  except (*_FND, RuntimeError): pass
  except OSError as exc: _mk(None, exc); raise
 u, cur, dfd = trie, None, (os.open(root, os.O_RDONLY | os.O_DIRECTORY) if _USE_DFD else -1)
 try:
  for i, part in enumerate(parts):
   if (ch := u[2].get(part)) is None or ch[0] is None:
    try:
     if dfd >= 0:
      st_ = os.stat(part, dir_fd=dfd, follow_symlinks=False); is_l = (st_.st_mode & 0o170000) == 0o120000
      ok_d = (not is_l) or (_sc._res_inside(root.joinpath(*parts[: i + 1]), root, True) and (i + 1 < len(parts) or bool(os.stat(part, dir_fd=dfd))))
     else: cur = root.joinpath(*parts[: i + 1]) if cur is None else (cur / part); os.lstat(cur); ok_d = not (_sc.is_link_or_junction(cur, raise_oserror=True) and not _sc._res_inside(cur, root, True))
    except _FND: u[2][part] = [False, False, {}]; return False
    except OSError as exc: u[2][part] = [exc, exc, {}]; raise
    if ch is None: ch = [ok_d, None if ok_d else False, {}]; u[2][part] = ch
    else: ch[0] = ok_d; (ch.__setitem__(1, False) if not ok_d else None)
   elif cur is not None: cur = cur / part
   if isinstance(st0 := ch[0], BaseException): raise st0
   if not st0: return False
   u = ch
   if dfd >= 0 and i + 1 < len(parts):
    try: nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY, dir_fd=dfd); os.close(dfd); dfd = nfd
    except _FND: return _mk(None, False)
    except OSError as exc: _mk(None, exc); raise
  u[1] = True; return True
 finally:
  if dfd >= 0: os.close(dfd)
def _scan_text_privacy_and_links(repo_root, item, *, strict_public, trie=None):
 cf, sp, lns, rel, text, is_test = [], [], [], item["path"], item["text"], bool(item.get("is_test"))
 tr_c = trie if trie is not None else [True, True, {}]
 _rec = lambda dst, cd, ln, msg: dst.append(_f(cd, rel, ln, msg))
 if item.get("secret_name"): _rec(cf, "SECRET-TOKEN-LEAK", 1, "Potential API/auth secret token embedded in filename")
 csec = _sc.secret_lines_in_text(text, is_test=is_test, redact_trunc=False)
 [_rec(cf, "SECRET-TOKEN-LEAK", ln, "Potential API/auth secret token committed in file") for ln in sorted(csec)]
 [_rec(sp, "TRUNCATED-SECRET-EXPRESSION", ln, "Complex expression with secret prefix hit static evaluation budget (branch/length/numeric cap); conservatively redacted in packs") for ln in sorted(_sc.secret_lines_in_text(text, is_test=is_test, redact_trunc=True) - csec)]
 if not is_test: [_rec(cf if strict_public else sp, "LOCAL-HOME-PATH", ln, "Hardcoded local user-home path reduces portability / leaks username") for ln, raw in enumerate(text.splitlines(), 1) if _sc.has_home_path(raw)]
 if is_test or item["ext"] != ".md" or item["abs"].name in _SKIP_LINK_DOCS: return cf, sp, lns
 in_arc, f_ch, f_len, f_seq, fbq, osq, obq, pbq, he, h_seq, hbq, bq_re, lm_re, fn_re, h1_s, h4_s, atx_re, setx_re, pl, paras, rdefs = any(any(k in part.lower() for k in ("backup", "archive")) for part in Path(rel).parts[:-1]), "", 0, [], False, [], False, 0, "", [], False, _rc(r"[ ]{0,3}>[ ]?"), _rc(r"[ ]{0,3}([-+*]|([0-9]{1,9})[.)])([ ]+)"), _rc(r"[ ]{0,3}(`{3,}|~{3,})(.*)$"), _rc(r"<(pre|script|style|textarea)(?=[ \t>]|$)", re.I), _rc(r"<![A-Za-z]"), _rc(r"#{1,6}(?:[ \t]|$)"), _rc(r"(?:=+|-+)[ \t]*$"), [], [], set()
 _coal = lambda sq: (lambda out: ([out.__setitem__(-1, ("ind", out[-1][1] + w)) if (k == "ind" and out and out[-1][0] == "ind") else out.append((k, w)) for k, w, *_ in sq], out)[1])([])
 def _match_seq(exp, nw, sq):
  p = 0
  for kind, w in sq:
   if kind == "bq":
    if mb := bq_re.match(exp, p): p = mb.end()
    else: return -1
   elif p < nw:
    if nw - p >= w and not exp[p : p + w].strip(): p += w
    else: return -1
  return p
 def _flush_para():
  nonlocal pbq
  if not pl: pbq = 0; return
  raw_p = _strip_ref_defs("\n".join(r for _, r in pl), rdefs); paras.append((list(pl), raw_p, _strip_md_code_spans(raw_p))); pl.clear(); pbq = 0
 for ln, raw in enumerate(text.splitlines(), 1):
  exp, pos = raw.expandtabs(4), 0; nw = len(exp.rstrip(" "))
  if f_ch:
   if nw == 0 and not fbq: continue
   if (p_f := _match_seq(exp, nw, f_seq)) >= 0:
    if (mf := fn_re.match(exp, p_f)) and mf.group(1)[0] == f_ch and len(mf.group(1)) >= f_len and not mf.group(2).strip(): f_ch, f_len, f_seq, fbq = "", 0, [], False
    continue
   f_ch, f_len, f_seq, fbq = "", 0, [], False
  if he:
   if nw == 0 and not hbq:
    if he == "BLANK": he, h_seq, hbq = "", [], False
    continue
   if (p_h := _match_seq(exp, nw, h_seq)) >= 0:
    rh = exp[p_h:]
    if he == "BLANK":
     if not rh.strip(): he, h_seq, hbq = "", [], False
     continue
    if (he in rh.lower()) if he.startswith("</") else (he in rh): he, h_seq, hbq = "", [], False
    continue
   he, h_seq, hbq = "", [], False
  if nw == 0:
   _flush_para()
   if obq: osq, obq = osq[: next(i for i, x in enumerate(osq) if x[0] == "bq")], False
   continue
  tb_c, tb_n, tb_p3, k_t = "", 0, -1, nw - 1
  while k_t >= 0:
   ch_t = exp[k_t]
   if ch_t == " ": k_t -= 1
   elif ch_t in "-_*" and (not tb_c or ch_t == tb_c):
    tb_c, tb_n = ch_t, tb_n + 1
    if tb_n == 3: tb_p3 = k_t
    k_t -= 1
   else: break
  tb_s = k_t + 1
  _is_tb = lambda p_: tb_n >= 3 and (p2 := next((p_ + d for d in range(4) if p_ + d < nw and exp[p_ + d] != " "), -1)) >= 0 and tb_s <= p2 <= tb_p3
  seq, ai, nc_c = [], False, False
  for kind, w, d_ in osq:
   if kind == "bq":
    if mb := bq_re.match(exp, pos): seq.append(("bq", 0, "")); pos = mb.end()
    else: break
   elif nw - pos >= w and not exp[pos : pos + w].strip(): seq.append(("ind", w, d_)); pos += w
   else: break
  ex_d = osq[len(seq)][2] if (len(seq) < len(osq) and osq[len(seq)][0] == "ind") else ""
  while pos < nw:
   if mb := bq_re.match(exp, pos): seq.append(("bq", 0, "")); pos = mb.end(); nc_c = True; ex_d = ""
   elif _is_tb(pos): break
   elif (ml := lm_re.match(exp, pos)) and not (pl and not nc_c and ((ml.group(2) and int(ml.group(2)) != 1 and not (ex_d and ml.group(1)[-1] == ex_d)) or ml.end() >= nw)): n_pos = (ml.start(3) + 1) if len(ml.group(3)) >= 5 else ml.end(); seq.append(("ind", n_pos - pos, ml.group(1)[-1] if ml.group(2) else "")); pos = n_pos; ai = nc_c = True; ex_d = ""
   else: break
  cbq, rest, prev_o = sum(1 for x in seq if x[0] == "bq"), exp[pos:], osq
  osq, obq = seq, cbq > 0
  if (mf := fn_re.match(exp, pos)) and (mf.group(1)[0] == "~" or "`" not in mf.group(2)): _flush_para(); f_ch, f_len, f_seq, fbq = mf.group(1)[0], len(mf.group(1)), _coal(seq), cbq > 0; continue
  if not rest.strip(): _flush_para(); continue
  if ai or (pl and cbq > pbq): _flush_para()
  lp = len(rest) - len(rest.lstrip(" ")); rl = rest[lp:]
  if _is_tb(pos): _flush_para(); continue
  if lp < 4 and rl.startswith("<"):
   hend = (f"</{m1.group(1).lower()}>" if (m1 := h1_s.match(rl)) else ("-->" if rl.startswith("<!--") else ("?>" if rl.startswith("<?") else ("]]>" if rl.startswith("<![CDATA[") else (">" if h4_s.match(rl) else ("BLANK" if (_H6_RE.match(rl) or (not pl and _H7_RE.match(rl))) else ""))))))
   if hend:
    _flush_para(); tail_h = rl[2:] if hend == "-->" else rl
    if hend == "BLANK" or not ((hend in tail_h.lower()) if hend.startswith("</") else (hend in tail_h)): he, h_seq, hbq = hend, _coal(seq), cbq > 0
    continue
  if pl and lp < 4 and setx_re.match(rl): _flush_para(); continue
  if not pl and lp >= 4: continue
  is_atx = lp < 4 and bool(atx_re.match(rl))
  if is_atx: _flush_para()
  if pl and not ai and len(seq) < len(prev_o) and seq == prev_o[: len(seq)]: osq, obq = prev_o, any(x[0] == "bq" for x in prev_o)
  if not pl: pbq = cbq
  pl.append((ln, rest))
  if is_atx: _flush_para()
 _flush_para()
 for pl_, raw_p, clean_p in paras:
  l_offs = _sc._line_starts(clean_p)
  for op_pos, href in _sc.iter_md_links_pos(clean_p, ref_defs=rdefs, raw_s=raw_p):
   ln = pl_[min(bisect.bisect_right(l_offs, op_pos) - 1, len(pl_) - 1)][0]
   if not href or href.startswith(("#", "<")) or _SCHEME_RE.match(href): continue
   tr = unquote(href.split("#", 1)[0].split("?", 1)[0].strip())
   if not tr or any(ch in tr for ch in ("*", "{", "}", "<", ">", "\x01")): continue
   st_ = ("<REDACTED_SECRET>" if (_hrs(href, is_test=False) or _hrs(tr, is_test=False)) else _pk.scrub_text(tr)[0])[:80]
   if "\x00" in tr or tr.startswith(("\\\\", "//")) or _WIN_DRIVE_RE.match(tr): _rec(cf, "BROKEN-DOC-LINK", ln, f"Malformed or external Markdown link `{st_}` escapes repository boundary"); continue
   cand = Path(os.path.normpath(os.path.join(str(repo_root if tr.startswith("/") else item["abs"].parent), tr.lstrip("/"))))
   if not cand.is_relative_to(repo_root): _rec(cf, "BROKEN-DOC-LINK", ln, f"Relative Markdown link `{st_}` escapes repository root"); continue
   try: cand_ok = _path_inside_cached(cand, repo_root, tr_c)
   except OSError as exc: lns.append(f"Markdown link target unreadable in `{rel}:{ln}` (`{st_}`: {_tn(exc)})."); continue
   if not cand_ok: is_arc = in_arc or Path(tr).suffix.lower() in _ARTIFACT_EXTS; _rec(sp if is_arc else cf, "STALE-ARTIFACT-OR-ARCHIVE-LINK" if is_arc else "BROKEN-DOC-LINK", ln, f"Relative link `{st_}` missing locally (archived artifact or backup doc)" if is_arc else f"Relative Markdown link `{st_}` does not exist in repository")
 return cf, sp, lns
def _junit_counts(xml_p, inv_mods=None):
 root = ET.parse(xml_p).getroot()
 if root.tag == "testsuites":
  if any(c.tag != "testsuite" for c in root): raise ValueError("bad child")
  suites = list(root)
 elif root.tag == "testsuite": suites = [root]
 else: raise ValueError(f"bad root: {root.tag}")
 if not suites or any(ch is not s and ch.tag == "testsuite" for s in suites for ch in s.iter()): raise ValueError("nested suite")
 tot_t = tot_s = tot_f = tot_e = inv_t = inv_s = 0
 for s in suites:
  if "tests" not in s.attrib or any(c.tag not in ("testcase", "properties", "system-out", "system-err") for c in s): raise ValueError("bad suite")
  t, sk, fl, er = int(s.attrib["tests"]), int(s.attrib.get("skipped", "0")), int(s.attrib.get("failures", "0")), int(s.attrib.get("errors", "0"))
  if min(t, sk, fl, er) < 0 or sk > t or fl > t - sk or er > t - sk: raise ValueError("bad counts")
  tcs = [c for c in s if c.tag == "testcase"]
  if len(list(s.iter("testcase"))) != len(tcs) or any(ch.tag not in ("failure", "error", "skipped", "system-out", "system-err", "properties") for c in tcs for ch in c) or any(len(list(s.iter(tg))) != sum(len(c.findall(tg)) for c in tcs) for tg in ("failure", "error", "skipped")) or any(len(c.findall("skipped")) > 1 or len(c.findall("failure")) > 1 or len(c.findall("error")) > 1 or (c.find("skipped") is not None and (c.find("failure") is not None or c.find("error") is not None)) for c in tcs): raise ValueError("bad testcase")
  if (not tcs and t > 0 and fl + er == 0) or (tcs and (len(tcs) != t or sum(len(c.findall("failure")) for c in tcs) != fl or sum(len(c.findall("error")) for c in tcs) != er or sum(1 for c in tcs if c.find("skipped") is not None) != sk)): raise ValueError("count mismatch")
  if inv_mods is not None:
   for c in tcs:
    if (cn := (c.attrib.get("classname") or "").strip()) and any(cn == m or cn.startswith(m + ".") for m in inv_mods): inv_t += 1; inv_s += int(c.find("skipped") is not None)
  tot_t += t; tot_s += sk; tot_f += fl; tot_e += er
 if root.tag == "testsuites" and any(k in root.attrib and int(root.attrib[k]) != exp for k, exp in (("tests", tot_t), ("skipped", tot_s), ("failures", tot_f), ("errors", tot_e))): raise ValueError("root mismatch")
 return (inv_t, inv_s, tot_f + tot_e) if inv_mods is not None else (tot_t, tot_s, tot_f + tot_e)
def _match_inv_node(fn, raw_r, safe_r):
 norms, b_raw, b_safe = {fn, fn.replace("\\", "/")}, raw_r.rsplit("/", 1)[-1], safe_r.rsplit("/", 1)[-1]
 cands = {raw_r, safe_r, raw_r.replace("/", "\\"), safe_r.replace("/", "\\"), b_raw, b_safe}
 return bool(norms & cands) or any(x.endswith(sep + b) for x in norms for sep in ("/", "\\") for b in (b_raw, b_safe))
def _run_optin_invariants(repo_root, *, raw_to_pub=None, has_repo_secret_names=False):
 cf, exd, nts, pyb, r_ = [], [], [], [sys.executable, "-E", "-s", "-X", "utf8", "-B"], repo_root; _an = nts.append
 tdir, rinv, ssk, invs = r_ / "tests", [], False, []
 try:
  if _pk.is_link_or_junction(tdir): ssk = True
  elif tdir.is_dir() and _path_stays_inside(tdir, r_): rinv = sorted(tdir.glob("*invariant*.py"))
 except OSError as exc: _an(f"tests/ invariant discovery failed ({_tn(exc)}).")
 for p in rinv:
  if not _path_stays_inside(p, r_) or _has_link_below(p, r_): ssk = True; continue
  try:
   if p.is_file(): invs.append(p)
  except OSError: _an(f"Invariant test candidate unreadable ({_safe_rel(p, r_)[0] or 'tests/'}).")
 if ssk: _an("Skipped invariant test file(s) or tests/ directory symlinked or escaping repository boundary.")
 r2p, inv_e = raw_to_pub or {}, []
 for p in invs:
  rr = p.relative_to(r_).as_posix(); sr, is_s = _srk(rr), _hrs(rr, is_test=False)
  inv_e.append((rr, sr, r2p[rr] if (rr in r2p and (not is_s or r2p[rr].startswith("<REDACTED_SECRET"))) else ("<REDACTED_SECRET>" if is_s else sr), is_s))
 hsec, cr = has_repo_secret_names or any(e[3] for e in inv_e), r_ / "scripts" / "check_routes.py"
 try: cr_ok = cr.is_file()
 except OSError as exc: _an(f"scripts/check_routes.py unreadable ({_tn(exc)})."); cr_ok = False
 _run_sp = lambda cmd, to, env=None: _sp.run(cmd, cwd=str(r_), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=to, **({"env": env} if env is not None else {}))
 if cr_ok:
  if not _path_stays_inside(cr, r_) or _has_link_below(cr, r_): _an("Skipped scripts/check_routes.py because it is a symlink or resolves outside repository boundary.")
  else:
   try:
    cp = _run_sp([*pyb, str(cr), "--repo-only"], 60); exd.append({"name": "scripts/check_routes.py --repo-only", "rc": cp.returncode})
    if cp.returncode != 0: cf.append({"code": "INVARIANT-CHECK-FAILED", "path": "scripts/check_routes.py", "line": 1, "message": f"scripts/check_routes.py failed (rc={cp.returncode}); raw output suppressed because repository contains secret-named files" if hsec else _scs(cp.stdout, cp.stderr)[:240]})
   except (_sp.TimeoutExpired, OSError) as exc: _an(f"scripts/check_routes.py did not complete ({_tn(exc)}).")
 _NO_HOOK = "No auto-discoverable invariant hooks (scripts/check_routes.py or tests/*invariant*.py) found under --run-invariants"
 if not invs:
  if not exd and not nts: _an(_NO_HOOK)
  return cf, exd, nts
 pyi, env_i = [sys.executable, "-I", "-X", "utf8", "-B"], {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
 rn_ = "import json,pathlib as P,sys,pytest\nsys.path.insert(0,sys.argv[1])\ne,m,r,b=P.Path(sys.argv[2]),{},[],[0]\nclass _P:\n def pytest_collection_finish(s,session):\n  for i in session.items:\n   if(p:=getattr(i,'path',None)or getattr(i,'fspath',None))is not None:m[i.nodeid]=str(P.Path(str(p)).resolve())\n def pytest_runtest_logreport(s,report):\n  if report.outcome=='failed':b[0]+=1\n  elif report.when=='call'and report.outcome=='passed'and report.nodeid in m:r.append(m[report.nodeid])\ntry:rc=pytest.main(sys.argv[3:],plugins=[_P()])\nfinally:e.write_text(json.dumps({'ran':r,'bad':b[0]}),encoding='utf-8')\nraise SystemExit(rc)"
 try:
  prb = _run_sp([*pyi, "-c", "import pytest; assert hasattr(pytest, 'main')"], 15, env=env_i)
  if prb.returncode != 0:
   perr = _scs(prb.stdout, prb.stderr)
   _an("Invariant tests skipped: pytest is not installed in isolated Python environment." if ((perr.splitlines()[-1].strip() if perr else "") == "ModuleNotFoundError: No module named 'pytest'") else f"Invariant tests skipped: pytest import failed in isolated environment ({'raw output suppressed: secret filename in repo' if hsec else perr[-180:]}).")
  else:
   with tempfile.TemporaryDirectory(prefix="rds_inv_") as td:
    xml_p, ev_p = Path(td) / "junit.xml", Path(td) / "inv_ev.json"
    cp = _run_sp([*pyi, "-c", rn_, str(r_), str(ev_p), f"--rootdir={r_}", "-o", "addopts=", "-p", "no:cacheprovider", "-q", "-r", "fE", f"--junitxml={xml_p}", *[str(p) for p in invs]], 90, env=env_i)
    cm, x_ok, n_t, n_sk, x_bad, ev_ok, ev_ran, ev_bad, inv_abs = _scs(cp.stdout, cp.stderr), False, 0, 0, 0, False, 0, 0, {os.path.normcase(str(p.resolve())) for p in invs}
    try:
     if xml_p.is_file(): n_t, n_sk, x_bad = _junit_counts(xml_p); x_ok = True
    except (ET.ParseError, OSError, ValueError, LookupError) as xexc: _an(f"Invariant JUnit XML unreadable ({_tn(xexc)}).")
    try:
     if ev_p.is_file() and isinstance(ed := json.loads(ev_p.read_text(encoding="utf-8")), dict) and isinstance(er := ed.get("ran"), list) and all(isinstance(x, str) for x in er) and isinstance(eb := ed.get("bad"), int) and not isinstance(eb, bool) and eb >= 0: ev_ran, ev_bad, ev_ok = sum(1 for fp in er if os.path.normcase(fp) in inv_abs), eb, True
    except (OSError, ValueError, TypeError): pass
    t_bad, sd = max(x_bad, ev_bad), (f"rc={cp.returncode}, target_passed={ev_ran}, tests={n_t}, skipped={n_sk}, bad={max(x_bad, ev_bad)} (raw output suppressed: secret filename in repo)" if hsec else cm[-200:])
    if cp.returncode == 1 or t_bad > 0 or cp.returncode not in (0, 2, 3, 4, 5):
     exd.append({"name": f"pytest ({len(invs)} invariant test file(s))", "rc": cp.returncode}); raw_o = f"{cp.stdout or ''}\n{cp.stderr or ''}"; summ = raw_o.rsplit("short test summary info", 1)[-1] if "short test summary info" in raw_o else ""
     h_rel = next((pub for fn in re.findall(r"^(?:FAILED|ERROR)\s+([^\s:]+)(?:::|\s|$)", summ, re.M) for rr, sr, pub, _ in inv_e if _match_inv_node(fn, rr, sr)), inv_e[0][2] if len(inv_e) == 1 else "tests/")
     pfx = f"JUnit/hook reported {t_bad} failure(s)/error(s) despite rc={cp.returncode}: " if (cp.returncode in (0, 5) and t_bad > 0) else ""
     cf.append({"code": "INVARIANT-TEST-FAILED", "path": h_rel, "line": 1, "message": (pfx + sd).strip()[:240]})
    elif cp.returncode == 5: _an(f"Invariant test files found ({len(invs)}), but pytest collected 0 tests.")
    elif cp.returncode in (2, 3, 4): _an(f"Invariant pytest stopped before test completion (rc={cp.returncode}): {sd[:180]}")
    elif not (x_ok and ev_ok): _an("Invariant pytest exited 0 without readable JUnit XML evidence or hook evidence; executed test count unverified.")
    elif ev_ran == 0 or max(0, n_t - n_sk) == 0: _an(f"Invariant pytest exited 0 with 0 executed non-skipped tests (target_passed={ev_ran}, tests={n_t}, skipped={n_sk}).")
    else: exd.append({"name": f"pytest ({len(invs)} invariant test file(s))", "rc": 0})
 except (_sp.TimeoutExpired, OSError) as exc: _an(f"Invariant pytest execution did not complete ({_tn(exc)}).")
 if not exd and not nts: _an(_NO_HOOK)
 return cf, exd, nts
def run_repo_audit(repo, *, pack_out=None, run_invariants=False, strict_public=False, soft_lines=600, max_lines=1000, max_pack_chars=24000):
 try:
  root = repo.expanduser().resolve()
  if not root.is_dir(): return _usage_err(f"repo directory does not exist: {repo}")
 except (OSError, RuntimeError) as exc: return _usage_err(f"invalid repo path: {exc}")
 ex_a, ex_i = set(), set()
 if pack_out is not None:
  try:
   sp, pe = _pk.validate_pack_target(pack_out, repo_root=root, repo_raw=repo)
   if pe or sp is None: return _usage_err(pe or f"invalid pack target: {pack_out}")
   ex_a.add(sp); (ex_i.add(((st := sp.stat()).st_dev, st.st_ino)) if sp.exists() else None)
  except (OSError, RuntimeError) as exc: return _usage_err(f"invalid pack target: {exc}")
 inv = _collect_inventory(root, ex_in=ex_i, ex_ab=ex_a)
 if inv.get("git_error"): return _usage_err(inv["git_error"], source_mode=inv["source_mode"], unchecked=[_sbs(inv["git_error"])[0]])
 files, py_f = inv["files"], [f for f in inv["files"] if f["ext"] == ".py"]
 mt, ds = {}, {}
 for f in py_f:
  pf_ = Path(f["path"]); pps = pf_.parts[:-1]; c_ps = pps if pf_.stem == "__init__" else (*pps, pf_.stem)
  if c_ps:
   u_ = mt
   for p_ in c_ps: u_ = u_.setdefault(p_, {})
   u_[""] = (".".join(c_ps), f["path"])
   if pf_.stem != "__init__" and pps: ds.setdefault(pps, {})[pf_.stem] = (".".join(c_ps), f["path"])
  u_ = mt
  for k_, p_ in enumerate(pps, 1): u_ = u_.setdefault(p_, {}); u_.setdefault("", (".".join(pps[:k_]), None))
 stems = (mt, ds)
 cf, sp, ig, pnts, py_ok = [], [], {}, list(inv.get("decode_notes") or []), 0
 freg = defaultdict(list)
 cf.extend({"code": "SECRET-TOKEN-LEAK", "path": e["path"], "line": 1, "message": "Potential API/auth secret token embedded in filename"} for e in (*inv["skipped"], *inv["unreadable"]) if e.get("secret_name"))
 trie = [True, True, {}]
 for f in files:
  ct, st_, ln_ = _scan_text_privacy_and_links(root, f, strict_public=strict_public, trie=trie); cf.extend(ct); sp.extend(st_); pnts.extend(ln_)
  if f["ext"] == ".py":
   cp_, sp_, imps, tfs, pok, pn = _scan_python_ast(f["path"], f["text"], raw_bytes=f.get("raw"), is_test=bool(f.get("is_test")), soft_lines=soft_lines, max_lines=max_lines, repo_stems=stems)
   cf.extend(cp_); sp.extend(sp_); py_ok += int(pok); (pnts.append(pn) if pn else None); (ig.__setitem__(f["path"], imps) if imps else None)
   for fn_n, ln, na, toks in tfs: freg[fn_n].append((f["path"], ln, na, toks))
 for fn_n, ents in sorted(freg.items()):
  if len(ents) < 2: continue
  mt, floc, lim = set(), None, min(len(ents), 24)
  for i in range(lim):
   p1, ln1, a1, t1 = ents[i]
   for j in range(i + 1, lim):
    p2, _, a2, t2 = ents[j]
    if p1 != p2 and a1 == a2 and (len(t1 & t2) / max(1, len(t1 | t2))) >= 0.65: mt.update((p1, p2)); floc = floc or (p1, ln1)
  if len(mt) >= 2 and floc is not None: sp.append({"code": "DUPLICATE-HELPER", "path": floc[0], "line": floc[1], "message": f"Structurally similar helper `{_disp_id(fn_n)}` duplicated across {len(mt)} files: {', '.join(sorted(mt)[:4])}"})
 inv_r, uchk = [], ["Static analysis cannot certify runtime numerical/gradient parity, GPU kernel behavior, or dataset train/val split independence.", "Static secret scanning covers literals and single-expression Python concatenations; secrets assembled across statements, loops, files, or runtime calls are not tracked.", *pnts, *(inv.get("walk_errors") or [])]
 if run_invariants: ci, inv_r, eu = _run_optin_invariants(root, raw_to_pub=inv.get("raw_to_pub"), has_repo_secret_names=bool(inv.get("secret_rels"))); cf.extend(ci); uchk.extend(eu)
 else: uchk.append("Runtime invariants and full unit test suite were NOT executed (pass --run-invariants or run pytest).")
 if inv["skipped"]: uchk.append(f"{len(inv['skipped'])} file(s) skipped (binary, non-text extension, oversized >512KB, deleted, or external symlink).")
 if inv["unreadable"]: uchk.append(f"{len(inv['unreadable'])} file(s) were unreadable on disk.")
 _top10 = lambda xs: [{"path": f["path"], "lines": f["lines"], "bytes": f["bytes"]} for f in sorted(xs, key=lambda x: -x["lines"])[:10]]
 rep = {"ok": not cf, "repo_root": _sc.public_path(str(root)), "git_rev": inv["git_rev"], "source_mode": inv["source_mode"], "checked_summary": {"files_scanned": len(files), "python_files": len(py_f), "python_ast_parsed": py_ok, "total_lines": inv["total_lines"], "skipped_count": len(inv["skipped"]), "unreadable_count": len(inv["unreadable"]), "ext_counts": inv["ext_counts"], "invariants_executed": inv_r}, "largest_code_files": _top10([f for f in files if f["ext"] in _CODE_EXTS]), "largest_files": _top10(files), "import_graph": ig, "confirmed": cf, "suspicions": sp, "unchecked": uchk, "skipped_files": [{"path": s["path"], "reason": s["reason"]} for s in inv["skipped"][:40]], "unreadable_files": [{"path": u["path"], "error": u["error"]} for u in inv["unreadable"][:20]]}
 if pack_out is not None:
  try: rep["pack"] = _pk.write_audit_context(rep, root, pack_out, max_chars=max_pack_chars, text_cache={f["path"]: f["text"] for f in files}, repo_raw=repo)
  except (OSError, ValueError) as exc: return _usage_err(f"failed to write pack dossier: {exc}")
 return rep
def format_report_text(rep):
 if rep.get("usage_error"): return _sc.safe_utf8(_sbs(f"rds verify --repo: {rep['usage_error']}")[0])
 cs = rep.get("checked_summary") or {}
 lines = [
  f"REPO AUDIT [{'PASS' if rep.get('ok') else 'FAIL'}] root={rep.get('repo_root')} rev={rep.get('git_rev') or 'nogit'}",
  f"  Checked  : {cs.get('files_scanned', 0)} files ({cs.get('python_ast_parsed', 0)}/{cs.get('python_files', cs.get('python_ast_parsed', 0))} .py AST, {cs.get('total_lines', 0)} lines, skipped={cs.get('skipped_count', 0)}, unreadable={cs.get('unreadable_count', 0)})",
  f"  Confirmed: {len(rep.get('confirmed') or [])} | Suspicions: {len(rep.get('suspicions') or [])} | Unchecked: {len(rep.get('unchecked') or [])}",
  *[f"  [CONFIRMED] {d['code']} {d['path']}:{d['line']} — {d['message']}" for d in (rep.get("confirmed") or [])[:15]],
  *[f"  [SUSPICION] {s['code']} {s['path']}:{s['line']} — {s['message']}" for s in (rep.get("suspicions") or [])[:15]],
  *[f"  [UNCHECKED] {u}" for u in (rep.get("unchecked") or [])[:8]],
 ]
 if pk := rep.get("pack"): lines.append(f"  [PACKED]    {pk['out_path']} ({pk['chars']} chars, redacted={pk['redacted_count']})")
 return _sc.safe_utf8(_sbs("\n".join(lines))[0])
class _ScrubParser(argparse.ArgumentParser):
 def _print_message(self, message, file=None):
  if message: (file or sys.stderr).write(_sc.safe_utf8(_sbs(message)[0]))
def main(argv=None):
 ap = _ScrubParser(description="0-token whole-repository health & risk audit.")
 for k, flag_kw in (("repo", {"nargs": "?", "type": Path, "default": Path(".")}), ("--pack", {"type": Path}), ("--run-invariants", {"action": "store_true"}), ("--strict-public", {"action": "store_true"}), ("--soft-lines", {"type": int, "default": 600}), ("--max-lines", {"type": int, "default": 1000}), ("--max-pack-chars", {"type": int, "default": 24000}), ("--json", {"action": "store_true"})): ap.add_argument(k, **flag_kw)
 args = ap.parse_args(argv)
 rep = run_repo_audit(args.repo, pack_out=args.pack, run_invariants=bool(args.run_invariants), strict_public=bool(args.strict_public), soft_lines=args.soft_lines, max_lines=args.max_lines, max_pack_chars=args.max_pack_chars)
 out_s = json.dumps(_pk.scrub_json_obj(rep), ensure_ascii=False, indent=2) if args.json else format_report_text(rep)
 print(out_s, file=sys.stderr if (rep.get("usage_error") and not args.json) else sys.stdout)
 return 2 if rep.get("usage_error") else (0 if rep.get("ok") else 1)
if __name__ == "__main__": raise SystemExit(main())
