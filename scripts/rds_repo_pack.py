"""Structured, secret-scrubbed context packager for read-only whole-repo external review (stdlib only)."""

from __future__ import annotations

import os
import shlex
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import unquote

sys.dont_write_bytecode = True
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from rds_repo_scrub import (  # noqa: E402, F401
    HOME_PATH_RE, SECRET_RE, has_home_path, has_link_below, has_secret_raw,
    is_link_or_junction, path_stays_inside, public_path, py_concat_secret_lines,
    safe_rel_key, safe_utf8, scrub_json_obj, scrub_secrets, scrub_text,
    secret_lines_in_text, validate_pack_target,
)

_CONFIRMED_PRIO = {
    "PYTHON-SYNTAX-ERROR": 0, "SECRET-TOKEN-LEAK": 1, "INVARIANT-CHECK-FAILED": 2,
    "INVARIANT-TEST-FAILED": 2, "FILE-OVER-MAX-LINES": 3, "UNUSED-ARGPARSE-FLAG": 4,
    "LOCAL-HOME-PATH": 5, "BROKEN-DOC-LINK": 6,
}
_SUSPICION_PRIO = {
    "CAUSAL-UNWEIGHTED-SUM": 0, "PARITY-SILENT-DETACH-SKIP": 1, "SWALLOWED-EXCEPT": 2,
    "DUPLICATE-HELPER": 3, "LOCAL-HOME-PATH": 4, "STALE-ARTIFACT-OR-ARCHIVE-LINK": 5,
    "FILE-BLOAT-HOTSPOT": 6,
}


def _snippet(
    repo_root: Path, rel_path: str, line_no: int, *, radius: int = 2,
    text_cache: dict[str, str] | None = None, extra_sec_lines: set[int] | None = None,
) -> tuple[str, int]:
    if text_cache is not None:
        if rel_path not in text_cache:
            return "", 0
        raw_text = text_cache[rel_path]
    else:
        root, p = repo_root.resolve(), repo_root / rel_path
        if has_link_below(p, root) or not path_stays_inside(p, root):
            return "", 0
        try:
            if not p.is_file():
                return "", 0
            rp = p.resolve()
            if not rp.is_relative_to(root) or rp.stat().st_size > 512 * 1024:
                return "", 0
            raw_bytes = rp.read_bytes()
        except OSError:
            return "", 0
        if b"\x00" in raw_bytes[:4096]:
            return "", 0
        raw_text = raw_bytes.decode("utf-8", errors="replace")
    raw_lines = raw_text.splitlines()
    py_sec = extra_sec_lines if extra_sec_lines is not None else (py_concat_secret_lines(raw_text, is_test=False) if rel_path.endswith(".py") else set())
    sec_lines = secret_lines_in_text(raw_text, is_test=False) | py_sec
    lo, hi, out, n_red = max(0, line_no - 1 - radius), min(len(raw_lines), line_no + radius), [], 0
    for i in range(lo, hi):
        raw_ln = raw_lines[i]
        if (i + 1) in sec_lines:
            clean_ln, n = "<REDACTED_SECRET> (line redacted)", 1
        elif "%" in raw_ln and (SECRET_RE.search(raw_ln) or SECRET_RE.search(unquote(raw_ln))):
            clean_ln, n = "<REDACTED_SECRET> (encoded line redacted)", 1
        else:
            clean_ln, n = scrub_text(raw_ln)
        n_red += n
        out.append(f"{i + 1:>4d}: {clean_ln[:140]}")
    return "\n".join(out), n_red


def _select_balanced(
    items: list[dict[str, Any]], prio: dict[str, int], *, max_total: int, max_per_rule: int,
) -> list[dict[str, Any]]:
    seen, chosen = Counter(), []
    for item in sorted(items, key=lambda x: (prio.get(x.get("code", ""), 9), x.get("path", ""), int(x.get("line") or 0))):
        code = item.get("code", "")
        if seen[code] >= max_per_rule:
            continue
        seen[code] += 1
        chosen.append(item)
        if len(chosen) >= max_total:
            break
    return chosen


def build_audit_context_markdown(
    report: dict[str, Any], repo_root: Path, *, max_chars: int = 24000,
    context_name: str = "audit-context.md", text_cache: dict[str, str] | None = None,
    extra_sec_lines: dict[str, set[int]] | None = None,
) -> tuple[str, int]:
    """Build a fixed-budget, secret-scrubbed Markdown dossier suitable for `rds ask --pure --context`."""
    cs = report.get("checked_summary") or {}
    confirmed, suspicions, unchecked = report.get("confirmed") or [], report.get("suspicions") or [], report.get("unchecked") or []
    largest_code = report.get("largest_code_files") or report.get("largest_files") or []
    largest_all, inv_exec = report.get("largest_files") or [], cs.get("invariants_executed") or []
    fan_in: Counter[str] = Counter(d for deps in (report.get("import_graph") or {}).values() for d in deps)
    snip_red = 0

    parts: list[str] = [
        "# Whole-Repository Audit Context Dossier", "",
        f"- **Repository**: `{public_path(repo_root.name)}` (git rev `{report.get('git_rev') or 'nogit'}`, mode `{report.get('source_mode')}`)",
        f"- **Scanned**: {cs.get('files_scanned', 0)} text files ({cs.get('python_ast_parsed', 0)}/{cs.get('python_files', cs.get('python_ast_parsed', 0))} Python AST parsed, {cs.get('total_lines', 0)} total lines; skipped={cs.get('skipped_count', 0)}, unreadable={cs.get('unreadable_count', 0)})",
        f"- **Extension mix**: {', '.join(f'{k}:{v}' for k, v in (cs.get('ext_counts') or {}).items())}",
        f"- **Triage counts**: Confirmed={len(confirmed)} | Suspicions={len(suspicions)} | Unchecked={len(unchecked)}", "",
        "## 1. Largest Code Files & Import Hubs", "", "| File | Lines | Bytes |", "|---|---:|---:|",
        *[f"| `{lf['path']}` | {lf['lines']} | {lf['bytes']} |" for lf in largest_code[:10]],
    ]
    code_paths = {x["path"] for x in largest_code[:10]}
    if big_data := [x for x in largest_all if x["path"] not in code_paths and x["lines"] >= 2000][:4]:
        parts.extend(["", "**Largest non-code data/doc files**: " + ", ".join(f"`{x['path']}` ({x['lines']}L)" for x in big_data)])
    if fan_in:
        parts.extend(["", "**Top local import hubs (fan-in)**: " + ", ".join(f"`{m}` ({c})" for m, c in fan_in.most_common(10))])

    for title, items, prio, lim, skip_snips in (
        (f"## 2. Confirmed Defects ({len(confirmed)})", confirmed, _CONFIRMED_PRIO, 24, {"SECRET-TOKEN-LEAK"}),
        (f"## 3. Suspicions & Architectural Hotspots ({len(suspicions)})", suspicions, _SUSPICION_PRIO, 28, {"FILE-BLOAT-HOTSPOT", "SECRET-TOKEN-LEAK"}),
    ):
        parts.extend(["", title, ""])
        if not items:
            parts.append("- None flagged.")
            continue
        parts.extend(["Summary by rule: " + ", ".join(f"`{k}`={v}" for k, v in Counter(x["code"] for x in items).most_common()), ""])
        snips: Counter[str] = Counter()
        for it in _select_balanced(items, prio, max_total=lim, max_per_rule=6):
            parts.append(f"- **{it['code']}** `{it['path']}:{it['line']}` — {it['message']}")
            if it["code"] not in skip_snips and snips[it["code"]] < 3:
                ex_lns = extra_sec_lines.get(it["path"]) if extra_sec_lines is not None else None
                snip, n_red = _snippet(repo_root, it["path"], int(it.get("line") or 1), text_cache=text_cache, extra_sec_lines=ex_lns)
                snip_red += n_red
                if snip:
                    parts.append(f"```text\n{snip}\n```")
                    snips[it["code"]] += 1

    parts.extend(["", "## 4. Unchecked Blind Spots (Focus External Review Here)", ""])
    if inv_exec:
        parts.append("- Executed invariants: " + ", ".join(f"`{x['name']}` (rc={x['rc']})" for x in inv_exec))
    parts.extend(f"- {u}" for u in unchecked)
    if skipped_sample := (report.get("skipped_files") or []):
        parts.append("- Sample skipped files: " + ", ".join(f"`{s['path']}` ({s['reason']})" for s in skipped_sample[:12]))
    ctx_has_sec = has_secret_raw(context_name, is_test=False)
    safe_ctx = "<REDACTED_SECRET>" if ctx_has_sec else safe_utf8(context_name)
    parts.extend(["", "## 5. Suggested External Review Command", ""])
    if ctx_has_sec or "," in safe_ctx or has_home_path(context_name):
        parts.append("- Copy-paste command omitted because the pack path contains `,` (splits `--context` in `rds ask`) or sensitive path/token text; rename/copy to a comma-free path before passing to `--context`.")
    else:
        parts.extend(["```bash", f'rds ask --pure --model codex/gpt-6.3-astra --context {shlex.quote(safe_ctx)} "Challenge each finding and identify missed architectural/scientific risks."', "```"])
    scrubbed, n_doc = scrub_text(safe_utf8("\n".join(parts) + "\n"))
    budget = max(2000, int(max_chars))
    if len(scrubbed) > budget:
        tail = "\n\n... [truncated to context budget]\n"
        scrubbed = scrubbed[: budget - len(tail)].rstrip() + tail
    return scrubbed, (snip_red + n_doc)


def write_audit_context(
    report: dict[str, Any], repo_root: Path, out_path: Path, *, max_chars: int = 24000,
    text_cache: dict[str, str] | None = None, repo_raw: Path | None = None,
    extra_sec_lines: dict[str, set[int]] | None = None,
) -> dict[str, Any]:
    """Atomically write secret-scrubbed Markdown dossier to validated `out_path` and return metadata."""
    safe_out, err = validate_pack_target(out_path, repo_root=repo_root, repo_raw=repo_raw)
    if err or safe_out is None:
        raise ValueError(err or "invalid pack target")
    try:
        ctx_disp = safe_out.relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        ctx_disp = str(safe_out)
    md, redacted_n = build_audit_context_markdown(report, repo_root, max_chars=max_chars, context_name=ctx_disp, text_cache=text_cache, extra_sec_lines=extra_sec_lines)
    safe_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(safe_out.parent), prefix=".rds_pack_", suffix=".tmp", delete=False) as tf:
            tmp_name = tf.name
            tf.write(md)
        os.replace(tmp_name, safe_out)
    except Exception:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return {"out_path": public_path(str(safe_out)), "chars": len(md), "redacted_count": redacted_n}
