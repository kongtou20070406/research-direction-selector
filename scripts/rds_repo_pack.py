"""Structured, secret-scrubbed context packager for read-only whole-repo external review (stdlib only)."""

from __future__ import annotations

import os
import re
import stat
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import unquote

sys.dont_write_bytecode = True

SECRET_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2}))(?:sk-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{20,}|gh[pous]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}"
    r"|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}"
    r"|(?i:Authorization\s*[:=]\s*Bearer(?:\s+|%20|\+))[A-Za-z0-9._~+/=-]{4,}"
    r"|(?i:Bearer)(?:\s+|%20)(?:[A-Za-z0-9._~+/=-]{24,}|(?=[A-Za-z0-9._~+/=-]*[0-9_~+/=-])[A-Za-z0-9._~+/=-]{11,}[A-Za-z0-9_~+/=-]))"
)
HOME_PATH_RE = re.compile(
    r"(?i:[A-Za-z]:[/\\]{1,4}u" + r"sers[/\\]{1,4}(?:[^/\\:*?\"<>|\r\n]{1,40}[/\\]|[^\s/\\\"'`:,;\]>)]+))"
    r"|(?:/U" + r"sers/|/ho" + r"me/)[A-Za-z0-9._-]+/?"
)
_CONFIRMED_PRIO = {"PYTHON-SYNTAX-ERROR": 0, "SECRET-TOKEN-LEAK": 1, "INVARIANT-CHECK-FAILED": 2, "INVARIANT-TEST-FAILED": 2, "FILE-OVER-MAX-LINES": 3, "UNUSED-ARGPARSE-FLAG": 4, "LOCAL-HOME-PATH": 5, "BROKEN-DOC-LINK": 6}
_SUSPICION_PRIO = {"CAUSAL-UNWEIGHTED-SUM": 0, "PARITY-SILENT-DETACH-SKIP": 1, "SWALLOWED-EXCEPT": 2, "DUPLICATE-HELPER": 3, "LOCAL-HOME-PATH": 4, "STALE-ARTIFACT-OR-ARCHIVE-LINK": 5, "FILE-BLOAT-HOTSPOT": 6}


def _esc_char(c: str) -> str:
    o = ord(c)
    return f"\\x{o - 0xDC00:02x}" if 0xDC80 <= o <= 0xDCFF else (f"\\u{o:04x}" if 0xD800 <= o <= 0xDFFF else c)


def safe_utf8(s: str) -> str:
    """Replace all lone surrogate code points (U+D800..U+DFFF) so string is strictly UTF-8 encodable."""
    try: s.encode("utf-8"); return s
    except UnicodeEncodeError: return "".join(_esc_char(c) for c in s)


def safe_rel_key(s: str) -> str:
    """Injectively encode POSIX relative paths/exts (escaping literal `\\` and all surrogates)."""
    if "\\" not in s:
        try: s.encode("utf-8"); return s
        except UnicodeEncodeError: pass
    return "".join("\\\\" if c == "\\" else _esc_char(c) for c in s)


def is_link_or_junction(p: Path) -> bool:
    """Return True for POSIX/Windows symlinks and Windows directory junctions/reparse points."""
    try:
        if p.is_symlink(): return True
        return bool((rp := getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)) and (getattr(os.lstat(p), "st_file_attributes", 0) & rp))
    except OSError: return False


def _repl_home(m: re.Match[str]) -> str: return "<REDACTED_HOME>/" if m.group(0).endswith(("/", "\\")) else "<REDACTED_HOME>"


def scrub_text(text: str) -> tuple[str, int]:
    out, n1 = SECRET_RE.subn("<REDACTED_SECRET>", text)
    out, n2 = HOME_PATH_RE.subn(_repl_home, out)
    return out, (n1 + n2)


def scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, str): return SECRET_RE.sub("<REDACTED_SECRET>", safe_utf8(obj))
    if isinstance(obj, list): return [scrub_json_obj(x) for x in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            nk, idx = scrub_json_obj(str(k)), 2
            while nk in out: nk = f"{scrub_json_obj(str(k))}#{idx}"; idx += 1
            out[nk] = scrub_json_obj(v)
        return out
    return obj


def validate_pack_target(out_path: Path, repo_root: Path | None = None, repo_raw: Path | None = None) -> tuple[Path | None, str | None]:
    """Validate `--pack` destination without following symlinks/junctions or overwriting dirs/hardlinks."""
    raw = out_path.expanduser()
    if is_link_or_junction(raw): return None, f"pack target refuses symlink/junction: {out_path}"
    if is_link_or_junction(raw.parent) and not raw.parent.exists(): return None, f"pack parent is a dangling symlink: {out_path}"
    if raw.exists():
        if not raw.is_file(): return None, f"pack target is not a regular file: {out_path}"
        try:
            if os.lstat(raw).st_nlink > 1: return None, f"pack target has multiple hardlinks (refusing shared inode): {out_path}"
        except OSError as exc: return None, f"pack target unreadable: {exc}"
    anc = raw.parent
    while not anc.exists() and anc.parent != anc: anc = anc.parent
    if anc.exists() and not anc.is_dir(): return None, f"pack parent is not a directory: {out_path}"
    real_parent = raw.parent.resolve()
    if repo_root is not None:
        rr = repo_root.expanduser().resolve()
        bases = {rr, Path(os.path.abspath(str(repo_root.expanduser())))}
        if repo_raw is not None: bases.add(Path(os.path.abspath(str(repo_raw.expanduser()))))
        syn_abs, raw_full = Path(os.path.abspath(str(raw))), (raw if raw.is_absolute() else (Path.cwd() / raw))
        lexical_inside, entered = any(syn_abs.is_relative_to(b) for b in bases), False
        cur = Path(raw_full.anchor) if raw_full.anchor else Path(".")
        for part in raw_full.parts[1 if raw_full.anchor else 0 : -1]:
            cur, cur_res = cur / part, None
            try: cur_res = cur.resolve()
            except OSError: pass
            if Path(os.path.normpath(str(cur))) in bases or (cur_res is not None and cur_res == rr): entered = True; continue
            if cur_res is not None and cur_res.is_relative_to(rr): entered = True
            if entered and is_link_or_junction(cur) and (cur_res is None or not cur_res.is_relative_to(rr)):
                return None, f"pack parent link/junction escapes repository: {out_path}"
        if (entered or lexical_inside) and not real_parent.is_relative_to(rr): return None, f"pack resolved parent escapes repository: {out_path}"
    return real_parent / raw.name, None


def _snippet(repo_root: Path, rel_path: str, line_no: int, *, radius: int = 2, text_cache: dict[str, str] | None = None) -> tuple[str, int]:
    raw_text = text_cache.get(rel_path) if text_cache is not None else None
    if raw_text is None:
        root, p = repo_root.resolve(), repo_root / rel_path
        if is_link_or_junction(p) or not p.is_file(): return "", 0
        try:
            rp = p.resolve()
            if not rp.is_relative_to(root): return "", 0
            raw_text = rp.read_text(encoding="utf-8", errors="replace")
        except OSError: return "", 0
    raw_lines = raw_text.splitlines()
    lo, hi, out, n_red = max(0, line_no - 1 - radius), min(len(raw_lines), line_no + radius), [], 0
    for i in range(lo, hi):
        clean_ln, n = scrub_text(raw_lines[i])
        if "%" in clean_ln and SECRET_RE.search(unquote(clean_ln)): clean_ln, n = "<REDACTED_LINE_WITH_ENCODED_SECRET>", n + 1
        n_red += n; out.append(f"{i + 1:>4d}: {clean_ln[:140]}")
    return "\n".join(out), n_red


def _select_balanced(items: list[dict[str, Any]], prio: dict[str, int], *, max_total: int, max_per_rule: int) -> list[dict[str, Any]]:
    seen, chosen = Counter(), []
    for item in sorted(items, key=lambda x: (prio.get(x.get("code", ""), 9), x.get("path", ""), int(x.get("line") or 0))):
        if seen[item.get("code", "")] >= max_per_rule: continue
        seen[item.get("code", "")] += 1; chosen.append(item)
        if len(chosen) >= max_total: break
    return chosen


def build_audit_context_markdown(report: dict[str, Any], repo_root: Path, *, max_chars: int = 24000, context_name: str = "audit-context.md", text_cache: dict[str, str] | None = None) -> tuple[str, int]:
    """Build a fixed-budget, secret-scrubbed Markdown dossier suitable for `rds ask --pure --context`."""
    cs, confirmed, suspicions, unchecked = report.get("checked_summary") or {}, report.get("confirmed") or [], report.get("suspicions") or [], report.get("unchecked") or []
    largest_code, largest_all = report.get("largest_code_files") or report.get("largest_files") or [], report.get("largest_files") or []
    inv_exec, fan_in, snip_red = cs.get("invariants_executed") or [], Counter(d for deps in (report.get("import_graph") or {}).values() for d in deps), 0
    parts: list[str] = [
        "# Whole-Repository Audit Context Dossier", "",
        f"- **Repository**: `{safe_utf8(repo_root.name)}` (git rev `{report.get('git_rev') or 'nogit'}`, mode `{report.get('source_mode')}`)",
        f"- **Scanned**: {cs.get('files_scanned', 0)} text files ({cs.get('python_ast_parsed', 0)}/{cs.get('python_files', cs.get('python_ast_parsed', 0))} Python AST parsed, {cs.get('total_lines', 0)} total lines; skipped={cs.get('skipped_count', 0)}, unreadable={cs.get('unreadable_count', 0)})",
        f"- **Extension mix**: {', '.join(f'{k}:{v}' for k, v in (cs.get('ext_counts') or {}).items())}",
        f"- **Triage counts**: Confirmed={len(confirmed)} | Suspicions={len(suspicions)} | Unchecked={len(unchecked)}", "",
        "## 1. Largest Code Files & Import Hubs", "", "| File | Lines | Bytes |", "|---|---:|---:|",
        *[f"| `{lf['path']}` | {lf['lines']} | {lf['bytes']} |" for lf in largest_code[:10]],
    ]
    code_paths = {x["path"] for x in largest_code[:10]}
    if big_data := [x for x in largest_all if x["path"] not in code_paths and x["lines"] >= 2000][:4]:
        parts.extend(["", "**Largest non-code data/doc files**: " + ", ".join(f"`{x['path']}` ({x['lines']}L)" for x in big_data)])
    if fan_in: parts.extend(["", "**Top local import hubs (fan-in)**: " + ", ".join(f"`{m}` ({c})" for m, c in fan_in.most_common(10))])
    for title, items, prio, lim, skip_snips in ((f"## 2. Confirmed Defects ({len(confirmed)})", confirmed, _CONFIRMED_PRIO, 24, {"SECRET-TOKEN-LEAK"}), (f"## 3. Suspicions & Architectural Hotspots ({len(suspicions)})", suspicions, _SUSPICION_PRIO, 28, {"FILE-BLOAT-HOTSPOT", "SECRET-TOKEN-LEAK"})):
        parts.extend(["", title, ""])
        if not items: parts.append("- None flagged."); continue
        parts.extend(["Summary by rule: " + ", ".join(f"`{k}`={v}" for k, v in Counter(x["code"] for x in items).most_common()), ""])
        snips: Counter[str] = Counter()
        for it in _select_balanced(items, prio, max_total=lim, max_per_rule=6):
            parts.append(f"- **{it['code']}** `{it['path']}:{it['line']}` — {it['message']}")
            if it["code"] not in skip_snips and snips[it["code"]] < 3:
                snip, n_red = _snippet(repo_root, it["path"], int(it.get("line") or 1), text_cache=text_cache)
                snip_red += n_red
                if snip: parts.append(f"```text\n{snip}\n```"); snips[it["code"]] += 1
    parts.extend(["", "## 4. Unchecked Blind Spots (Focus External Review Here)", ""])
    if inv_exec: parts.append("- Executed invariants: " + ", ".join(f"`{x['name']}` (rc={x['rc']})" for x in inv_exec))
    parts.extend(f"- {u}" for u in unchecked)
    if skipped_sample := (report.get("skipped_files") or []): parts.append("- Sample skipped files: " + ", ".join(f"`{s['path']}` ({s['reason']})" for s in skipped_sample[:12]))
    parts.extend(["", "## 5. Suggested External Review Command", "", "```bash", f'rds ask --pure --model codex/gpt-6.3-astra --context {safe_utf8(context_name)} "Challenge each finding and identify missed architectural/scientific risks."', "```"])
    scrubbed, n_doc = scrub_text(safe_utf8("\n".join(parts) + "\n"))
    budget = max(2000, int(max_chars))
    if len(scrubbed) > budget: tail = "\n\n... [truncated to context budget]\n"; scrubbed = scrubbed[: budget - len(tail)].rstrip() + tail
    return scrubbed, (snip_red + n_doc)


def write_audit_context(report: dict[str, Any], repo_root: Path, out_path: Path, *, max_chars: int = 24000, text_cache: dict[str, str] | None = None, repo_raw: Path | None = None) -> dict[str, Any]:
    """Atomically write secret-scrubbed Markdown dossier to validated `out_path` and return metadata."""
    safe_out, err = validate_pack_target(out_path, repo_root=repo_root, repo_raw=repo_raw)
    if err or safe_out is None: raise ValueError(err or "invalid pack target")
    md, redacted_n = build_audit_context_markdown(report, repo_root, max_chars=max_chars, context_name=safe_out.name, text_cache=text_cache)
    safe_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(safe_out.parent), prefix=".rds_pack_", suffix=".tmp", delete=False) as tf:
            tmp_name = tf.name; tf.write(md)
        os.replace(tmp_name, safe_out)
    except Exception:
        if tmp_name and os.path.exists(tmp_name): os.unlink(tmp_name)
        raise
    return {"out_path": safe_utf8(str(safe_out)), "chars": len(md), "redacted_count": redacted_n}
