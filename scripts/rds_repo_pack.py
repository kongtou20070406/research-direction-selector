"""Structured, secret-scrubbed context packager for read-only whole-repo external review (stdlib only)."""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pous]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._-]{24,})\b"
)
HOME_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]{1,4}U" + r"sers[/\\]{1,4}[^/\s\\\"']+[/\\]{0,2}|/U" + r"sers/[A-Za-z0-9._-]+/|/ho" + r"me/[A-Za-z0-9._-]+/)"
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


def scrub_text(text: str) -> tuple[str, int]:
    """Redact API secret tokens and local user-home paths before writing external-model context."""
    out, n1 = SECRET_RE.subn("<REDACTED_SECRET>", text)
    out, n2 = HOME_PATH_RE.subn("<REDACTED_HOME>/", out)
    return out, (n1 + n2)


def _snippet(repo_root: Path, rel_path: str, line_no: int, radius: int = 2) -> str:
    p = repo_root / rel_path
    if not p.is_file():
        return ""
    try:
        raw_lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    lo, hi = max(0, line_no - 1 - radius), min(len(raw_lines), line_no + radius)
    return "\n".join(f"{i + 1:>4d}: {raw_lines[i][:140]}" for i in range(lo, hi))


def _select_balanced(items: list[dict[str, Any]], prio: dict[str, int], *, max_total: int, max_per_rule: int) -> list[dict[str, Any]]:
    ordered = sorted(items, key=lambda x: (prio.get(x.get("code", ""), 9), x.get("path", ""), int(x.get("line") or 0)))
    seen_per_rule: Counter[str] = Counter()
    chosen: list[dict[str, Any]] = []
    for item in ordered:
        code = item.get("code", "")
        if seen_per_rule[code] >= max_per_rule:
            continue
        seen_per_rule[code] += 1
        chosen.append(item)
        if len(chosen) >= max_total:
            break
    return chosen


def build_audit_context_markdown(
    report: dict[str, Any], repo_root: Path, *, max_chars: int = 24000, context_name: str = "audit-context.md",
) -> tuple[str, int]:
    """Build a fixed-budget, secret-scrubbed Markdown dossier suitable for `rds ask --pure --context`."""
    cs = report.get("checked_summary") or {}
    confirmed = report.get("confirmed") or []
    suspicions = report.get("suspicions") or []
    unchecked = report.get("unchecked") or []
    largest_code = report.get("largest_code_files") or report.get("largest_files") or []
    largest_all = report.get("largest_files") or []
    imp_graph = report.get("import_graph") or {}
    inv_exec = cs.get("invariants_executed") or []

    fan_in: Counter[str] = Counter()
    for deps in imp_graph.values():
        for d in deps:
            fan_in[d] += 1

    parts: list[str] = [
        "# Whole-Repository Audit Context Dossier",
        "",
        f"- **Repository**: `{repo_root.name}` (git rev `{report.get('git_rev') or 'nogit'}`, mode `{report.get('source_mode')}`)",
        f"- **Scanned**: {cs.get('files_scanned', 0)} text files ({cs.get('python_ast_parsed', 0)} Python AST, {cs.get('total_lines', 0)} total lines; skipped={cs.get('skipped_count', 0)}, unreadable={cs.get('unreadable_count', 0)})",
        f"- **Extension mix**: {', '.join(f'{k}:{v}' for k, v in (cs.get('ext_counts') or {}).items())}",
        f"- **Triage counts**: Confirmed={len(confirmed)} | Suspicions={len(suspicions)} | Unchecked={len(unchecked)}",
        "",
        "## 1. Largest Code Files & Import Hubs",
        "",
        "| File | Lines | Bytes |",
        "|---|---:|---:|",
    ]
    for lf in largest_code[:10]:
        parts.append(f"| `{lf['path']}` | {lf['lines']} | {lf['bytes']} |")
    code_paths = {x["path"] for x in largest_code[:10]}
    big_data = [x for x in largest_all if x["path"] not in code_paths and x["lines"] >= 2000][:4]
    if big_data:
        parts.extend(["", "**Largest non-code data/doc files**: " + ", ".join(f"`{x['path']}` ({x['lines']}L)" for x in big_data)])
    if fan_in:
        parts.extend(["", "**Top local import hubs (fan-in)**: " + ", ".join(f"`{m}` ({c})" for m, c in fan_in.most_common(10))])

    parts.extend(["", f"## 2. Confirmed Defects ({len(confirmed)})", ""])
    if not confirmed:
        parts.append("- None detected by deterministic static checks.")
    else:
        c_by_code = Counter(d["code"] for d in confirmed)
        parts.append("Summary by rule: " + ", ".join(f"`{k}`={v}" for k, v in c_by_code.most_common()))
        parts.append("")
        snip_per_rule: Counter[str] = Counter()
        for d in _select_balanced(confirmed, _CONFIRMED_PRIO, max_total=24, max_per_rule=6):
            parts.append(f"- **{d['code']}** `{d['path']}:{d['line']}` — {d['message']}")
            if snip_per_rule[d["code"]] < 3:
                snip = _snippet(repo_root, d["path"], int(d.get("line") or 1))
                if snip:
                    parts.append(f"```text\n{snip}\n```")
                    snip_per_rule[d["code"]] += 1

    parts.extend(["", f"## 3. Suspicions & Architectural Hotspots ({len(suspicions)})", ""])
    if not suspicions:
        parts.append("- None flagged.")
    else:
        s_by_code = Counter(s["code"] for s in suspicions)
        parts.append("Summary by rule: " + ", ".join(f"`{k}`={v}" for k, v in s_by_code.most_common()))
        parts.append("")
        snip_per_rule = Counter()
        for s in _select_balanced(suspicions, _SUSPICION_PRIO, max_total=28, max_per_rule=6):
            parts.append(f"- **{s['code']}** `{s['path']}:{s['line']}` — {s['message']}")
            if s["code"] != "FILE-BLOAT-HOTSPOT" and snip_per_rule[s["code"]] < 3:
                snip = _snippet(repo_root, s["path"], int(s.get("line") or 1))
                if snip:
                    parts.append(f"```text\n{snip}\n```")
                    snip_per_rule[s["code"]] += 1

    parts.extend(["", "## 4. Unchecked Blind Spots (Focus External Review Here)", ""])
    if inv_exec:
        parts.append("- Executed invariants: " + ", ".join(f"`{x['name']}` (rc={x['rc']})" for x in inv_exec))
    for u in unchecked:
        parts.append(f"- {u}")
    skipped_sample = report.get("skipped_files") or []
    if skipped_sample:
        parts.append("- Sample skipped files: " + ", ".join(f"`{s['path']}` ({s['reason']})" for s in skipped_sample[:12]))

    parts.extend([
        "",
        "## 5. Suggested External Review Command",
        "",
        "```bash",
        f'rds ask --pure --model codex/gpt-6.3-astra --context {context_name} "Challenge each finding and identify missed architectural/scientific risks."',
        "```",
    ])

    raw_md = "\n".join(parts) + "\n"
    scrubbed, redacted_n = scrub_text(raw_md)
    budget = max(2000, int(max_chars))
    if len(scrubbed) > budget:
        tail = "\n\n... [truncated to context budget]\n"
        scrubbed = scrubbed[: budget - len(tail)].rstrip() + tail
    return scrubbed, redacted_n


def write_audit_context(
    report: dict[str, Any], repo_root: Path, out_path: Path, *, max_chars: int = 24000,
) -> dict[str, Any]:
    """Write secret-scrubbed Markdown dossier to `out_path` and return metadata."""
    out = out_path.expanduser().resolve()
    md, redacted_n = build_audit_context_markdown(report, repo_root, max_chars=max_chars, context_name=out.name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    return {"out_path": str(out), "chars": len(md), "redacted_count": redacted_n}
