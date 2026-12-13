"""Structured, secret-scrubbed context packager for read-only whole-repo external review (stdlib only)."""
from __future__ import annotations
import os, re, shlex, sys, tempfile
from collections import Counter; from pathlib import Path; from typing import Any; from urllib.parse import unquote; sys.dont_write_bytecode = True
if (_HERE := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, _HERE)
import rds_repo_scrub as _sc
from rds_repo_scrub import (HOME_PATH_RE, SECRET_RE, has_home_path, has_link_below, has_secret_raw, is_link_or_junction, path_stays_inside, public_path, py_concat_secret_lines, safe_rel_key, safe_utf8, scrub_json_obj, scrub_secrets, scrub_text, secret_lines_in_text, validate_pack_target)
_TAG_NM, _ATTR_NM, _ATTR_UV = re.compile(r"[A-Za-z][A-Za-z0-9-]*"), re.compile(r"[A-Za-z_:][A-Za-z0-9_.:-]*"), re.compile(r"[^\s\"'=<>`]+")
def _strip_ref_defs(s):
    p, n, pm = 0, len(s), _sc._MD_PUNCT
    while p < n:
        i = p
        while i < n and i - p < 3 and s[i] == " ": i += 1
        if i >= n or s[i] != "[": break
        j, nw = i + 1, False
        while j < n and s[j] not in "[]" and j - i <= 1000:
            if s[j] == "\\" and j + 1 < n and s[j + 1] in pm: nw = True; j += 2; continue
            nw = nw or not s[j].isspace(); j += 1
        if not nw or j + 1 >= n or s[j : j + 2] != "]:": break
        j += 2; nl = 0
        while j < n and (s[j] in " \t" or (s[j] == "\n" and nl == 0)): nl += (s[j] == "\n"); j += 1
        if j >= n or s[j] == "\n": break
        if s[j] == "<":
            j += 1
            while j < n and s[j] not in "><\n": j += 2 if (s[j] == "\\" and j + 1 < n and s[j + 1] in pm) else 1
            if j >= n or s[j] != ">": break
            j += 1
        else:
            k0 = j
            while j < n and not s[j].isspace() and ord(s[j]) > 0x20 and ord(s[j]) != 0x7F: j += 2 if (s[j] == "\\" and j + 1 < n and s[j + 1] in pm) else 1
            if j == k0: break
        je = jt = j; nl2 = 0
        while je < n and s[je] in " \t": je += 1
        while jt < n and (s[jt] in " \t" or (s[jt] == "\n" and nl2 == 0)): nl2 += (s[jt] == "\n"); jt += 1
        if jt > j and jt < n and s[jt] in ('"', "'", "("):
            tc, jt = (")" if s[jt] == "(" else s[jt]), jt + 1
            while jt < n and s[jt] != tc and not (tc == ")" and s[jt] == "("): jt += 2 if (s[jt] == "\\" and jt + 1 < n and s[jt + 1] in pm) else 1
            if jt < n and s[jt] == tc:
                jt += 1
                while jt < n and s[jt] in " \t": jt += 1
                if jt == n or s[jt] == "\n": p = jt + (jt < n); continue
        if je == n or s[je] == "\n": p = je + (je < n); continue
        break
    return ("".join("\n" if c == "\n" else " " for c in s[:p]) + s[p:]) if p else s
def _strip_md_code_spans(s):
    if "`" not in s and "<" not in s: return s
    bk, i, n = {}, 0, len(s)
    while (j := s.find("`", i)) >= 0:
        e = j + 1
        while e < n and s[e] == "`": e += 1
        bk.setdefault(e - j, []).append((j, e)); i = e
    out, pos, ptr, nm, nq, lg, lw, i = [], 0, {k: 0 for k in bk}, [False] * 4, [False, False], s.rfind(">"), -1, 0
    _sp = lambda a, b: (out.append(s[pos:a]), out.append("\x01" + ("\n" * s[a:b].count("\n")) + "\x01"))
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] in ("`", "<", "\\"): lw = i + 1; i += 2; continue
        if ch == "<" and not (lw >= 1 and s[lw] == "(" and s[lw - 1] == "]"):
            hh = -1
            for ix, (op_, cl_, sk_) in enumerate((("<!--", "-->", 2), ("<?", "?>", 2), ("<![CDATA[", "]]>", 9))):
                if not nm[ix] and s.startswith(op_, i): (hh := ce + len(cl_)) if (ce := s.find(cl_, i + sk_)) >= 0 else nm.__setitem__(ix, True); break
            else:
                if not nm[3] and i + 2 < n and s[i + 1] == "!" and s[i + 2].isalpha(): (hh := ce + 1) if (ce := s.find(">", i + 3)) >= 0 else nm.__setitem__(3, True)
                elif i < lg and i + 1 < n and s[i + 1] == "/" and (mt := _TAG_NM.match(s, i + 2)):
                    j = mt.end()
                    while j < n and s[j].isspace(): j += 1
                    if j < n and s[j] == ">": hh = j + 1
                elif i < lg and i + 1 < n and s[i + 1].isalpha() and (mt := _TAG_NM.match(s, i + 1)):
                    j = mt.end()
                    while j < n:
                        j0 = j
                        while j < n and s[j].isspace(): j += 1
                        if j < n and s[j] == ">": hh = j + 1; break
                        if j + 1 < n and s[j : j + 2] == "/>": hh = j + 2; break
                        if j == j0 or not (ma := _ATTR_NM.match(s, j)): break
                        j = j1 = ma.end()
                        while j < n and s[j].isspace(): j += 1
                        if j >= n or s[j] != "=": j = j1; continue
                        j += 1
                        while j < n and s[j].isspace(): j += 1
                        if j >= n: break
                        if s[j] in ('"', "'"):
                            qi = int(s[j] == "'")
                            if nq[qi] or (ce := s.find(s[j], j + 1)) < 0: nq[qi] = True; break
                            j = ce + 1
                        elif (mu_ := _ATTR_UV.match(s, j)): j = mu_.end()
                        else: break
            if hh > i: _sp(i, hh); lw = hh - 1; pos = i = hh; continue
        if ch == "`":
            e = i + 1
            while e < n and s[e] == "`": e += 1
            ks, p = bk.get(e - i, ()), ptr.get(e - i, 0)
            while p < len(ks) and ks[p][0] < e: p += 1
            ptr[e - i] = p
            if p < len(ks): ce = ks[p][1]; _sp(i, ce); lw = ce - 1; pos = i = ce; continue
            lw = e - 1; i = e; continue
        if not ch.isspace(): lw = i
        i += 1
    return ("".join(out) + s[pos:]) if out else s
_CONFIRMED_PRIO = {"PYTHON-SYNTAX-ERROR": 0, "SECRET-TOKEN-LEAK": 1, "INVARIANT-CHECK-FAILED": 2, "INVARIANT-TEST-FAILED": 2, "FILE-OVER-MAX-LINES": 3, "UNUSED-ARGPARSE-FLAG": 4, "LOCAL-HOME-PATH": 5, "BROKEN-DOC-LINK": 6}
_SUSPICION_PRIO = {"CAUSAL-UNWEIGHTED-SUM": 0, "PARITY-SILENT-DETACH-SKIP": 1, "SWALLOWED-EXCEPT": 2, "DUPLICATE-HELPER": 3, "LOCAL-HOME-PATH": 4, "STALE-ARTIFACT-OR-ARCHIVE-LINK": 5, "FILE-BLOAT-HOTSPOT": 6}
def _snippet(repo_root: Path, rel_path: str, line_no: int, *, radius: int = 2, text_cache=None, extra_sec_lines=None):
    if text_cache is not None:
        if rel_path not in text_cache: return "", 0
        rt = text_cache[rel_path]
    else:
        root, p = repo_root.resolve(), repo_root / rel_path
        if has_link_below(p, root) or not path_stays_inside(p, root): return "", 0
        try:
            if not p.is_file() or not (rp := p.resolve()).is_relative_to(root) or rp.stat().st_size > 512 * 1024: return "", 0
            raw_bytes = rp.read_bytes()
        except OSError: return "", 0
        if b"\x00" in raw_bytes[:4096]: return "", 0
        rt = raw_bytes.decode("utf-8", errors="replace")
    rl, sl = rt.splitlines(), secret_lines_in_text(rt, is_test=False) | (extra_sec_lines or set())
    lo, hi, out, n_red = max(0, line_no - 1 - radius), min(len(rl), line_no + radius), [], 0
    for i in range(lo, hi):
        raw_ln = rl[i]
        if (i + 1) in sl: cl, n = "<REDACTED_SECRET> (line redacted)", 1
        elif "%" in raw_ln and (SECRET_RE.search(raw_ln) or SECRET_RE.search(unquote(raw_ln))): cl, n = "<REDACTED_SECRET> (encoded line redacted)", 1
        else: cl, n = scrub_text(raw_ln, _py=False)
        n_red += n; out.append(f"{i + 1:>4d}: {cl[:140]}")
    return "\n".join(out), n_red
def _select_balanced(items, prio, *, max_total: int, max_per_rule: int):
    seen, ch = Counter(), []
    for item in sorted(items, key=lambda x: (prio.get(x.get("code", ""), 9), x.get("path", ""), int(x.get("line") or 0))):
        if seen[code := item.get("code", "")] >= max_per_rule: continue
        seen[code] += 1; ch.append(item)
        if len(ch) >= max_total: break
    return ch
def build_audit_context_markdown(report: dict[str, Any], repo_root: Path, *, max_chars: int = 24000, context_name: str = "audit-context.md", text_cache=None, extra_sec_lines=None):
    rg = report.get; cs, cf, sp, uc = rg("checked_summary") or {}, rg("confirmed") or [], rg("suspicions") or [], rg("unchecked") or []
    lc, la, ix, sred = rg("largest_code_files") or rg("largest_files") or [], rg("largest_files") or [], cs.get("invariants_executed") or [], 0
    fi = Counter(d for deps in (rg("import_graph") or {}).values() for d in deps)
    parts = [
        "# Whole-Repository Audit Context Dossier", "",
        f"- **Repository**: `{public_path(repo_root.name)}` (git rev `{rg('git_rev') or 'nogit'}`, mode `{rg('source_mode')}`)",
        f"- **Scanned**: {cs.get('files_scanned', 0)} text files ({cs.get('python_ast_parsed', 0)}/{cs.get('python_files', cs.get('python_ast_parsed', 0))} Python AST parsed, {cs.get('total_lines', 0)} total lines; skipped={cs.get('skipped_count', 0)}, unreadable={cs.get('unreadable_count', 0)})",
        f"- **Extension mix**: {', '.join(f'{k}:{v}' for k, v in (cs.get('ext_counts') or {}).items())}",
        f"- **Triage counts**: Confirmed={len(cf)} | Suspicions={len(sp)} | Unchecked={len(uc)}", "",
        "## 1. Largest Code Files & Import Hubs", "", "| File | Lines | Bytes |", "|---|---:|---:|",
        *[f"| `{lf['path']}` | {lf['lines']} | {lf['bytes']} |" for lf in lc[:10]],
    ]
    cp, pe, pa = {x["path"] for x in lc[:10]}, parts.extend, parts.append
    if bd := [x for x in la if x["path"] not in cp and x["lines"] >= 2000][:4]: pe(["", "**Largest non-code data/doc files**: " + ", ".join(f"`{x['path']}` ({x['lines']}L)" for x in bd)])
    if fi: pe(["", "**Top local import hubs (fan-in)**: " + ", ".join(f"`{m}` ({c})" for m, c in fi.most_common(10))])
    for title, items, prio, lim, ss in ((f"## 2. Confirmed Defects ({len(cf)})", cf, _CONFIRMED_PRIO, 24, {"SECRET-TOKEN-LEAK"}), (f"## 3. Suspicions & Architectural Hotspots ({len(sp)})", sp, _SUSPICION_PRIO, 28, {"FILE-BLOAT-HOTSPOT", "SECRET-TOKEN-LEAK"})):
        pe(["", title, ""])
        if not items: pa("- None flagged."); continue
        pe(["Summary by rule: " + ", ".join(f"`{k}`={v}" for k, v in Counter(x["code"] for x in items).most_common()), ""])
        snips = Counter()
        for it in _select_balanced(items, prio, max_total=lim, max_per_rule=6):
            pa(f"- **{it['code']}** `{it['path']}:{it['line']}` — {it['message']}")
            if it["code"] not in ss and snips[it["code"]] < 3:
                snip, n_red = _snippet(repo_root, it["path"], int(it.get("line") or 1), text_cache=text_cache, extra_sec_lines=(extra_sec_lines.get(it["path"]) if extra_sec_lines is not None else None)); sred += n_red
                if snip: pa(f"```text\n{snip}\n```"); snips[it["code"]] += 1
    pe(["", "## 4. Unchecked Blind Spots (Focus External Review Here)", ""])
    if ix: pa("- Executed invariants: " + ", ".join(f"`{x['name']}` (rc={x['rc']})" for x in ix))
    pe(f"- {u}" for u in uc)
    if sks := (rg("skipped_files") or []): pa("- Sample skipped files: " + ", ".join(f"`{s['path']}` ({s['reason']})" for s in sks[:12]))
    chs = has_secret_raw(context_name, is_test=False); sctx = "<REDACTED_SECRET>" if chs else safe_utf8(context_name)
    pe(["", "## 5. Suggested External Review Command", ""])
    if chs or "," in sctx or has_home_path(context_name): pa("- Copy-paste command omitted because the pack path contains `,` (splits `--context` in `rds ask`) or sensitive path/token text; rename/copy to a comma-free path before passing to `--context`.")
    else: pe(["```bash", f'rds ask --pure --model codex/gpt-6.3-astra --context {shlex.quote(sctx)} "Challenge each finding and identify missed architectural/scientific risks."', "```"])
    scrubbed, n_doc = scrub_text(safe_utf8("\n".join(parts) + "\n")); budget = max(2000, int(max_chars))
    if len(scrubbed) > budget: tail = "\n\n... [truncated to context budget]\n"; scrubbed = scrubbed[: budget - len(tail)].rstrip() + tail
    return scrubbed, (sred + n_doc)
def write_audit_context(report: dict[str, Any], repo_root: Path, out_path: Path, *, max_chars: int = 24000, text_cache=None, repo_raw=None, extra_sec_lines=None):
    sout, err = validate_pack_target(out_path, repo_root=repo_root, repo_raw=repo_raw)
    if err or sout is None: raise ValueError(err or "invalid pack target")
    try: cdis = sout.relative_to(repo_root.resolve()).as_posix()
    except ValueError: cdis = str(sout)
    md, rn = build_audit_context_markdown(report, repo_root, max_chars=max_chars, context_name=cdis, text_cache=text_cache, extra_sec_lines=extra_sec_lines)
    sout.parent.mkdir(parents=True, exist_ok=True); tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(sout.parent), prefix=".rds_pack_", suffix=".tmp", delete=False) as tf: tmp_name = tf.name; tf.write(md)
        os.replace(tmp_name, sout)
    except Exception:
        if tmp_name and os.path.exists(tmp_name): os.unlink(tmp_name)
        raise
    return {"out_path": public_path(str(sout)), "chars": len(md), "redacted_count": rn}
