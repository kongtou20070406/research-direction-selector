"""Knowledge registry: reusable primitives, dead ends, cross-project assets, and un-truncated counter-intuition insights."""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

KINDS = ("primitive", "dead_end", "asset", "practice")
STATUSES = ("active", "superseded", "retracted")
REQUIRED = ("id", "kind", "statement", "scope", "evidence", "source", "date", "status")
ID_RE = re.compile(r"^[A-Z]{1,3}-\d{3,}$")
TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_\-.]*|\d+(?:\.\d+)?|[\u4e00-\u9fff]{2,}")
KIND_LABEL = {"primitive": "保留的原语", "dead_end": "排除的做法（禁区）", "asset": "跨项目资产", "practice": "外部最佳实践"}
_ANTI_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)


def load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out: list[dict] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if isinstance(obj, dict):
            out.append(obj)
    return out


def check(entries: list[dict]) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    for idx, e in enumerate(entries, 1):
        missing = [k for k in REQUIRED if k not in e]
        if missing:
            errors.append(f"entry {idx}: missing keys {missing}")
            continue
        eid = str(e["id"])
        if not ID_RE.match(eid):
            errors.append(f"entry {idx}: invalid id {eid!r}")
        if eid in seen:
            errors.append(f"duplicate id: {eid}")
        seen.add(eid)
        if e["kind"] not in KINDS:
            errors.append(f"{eid}: invalid kind {e['kind']!r}")
        if e["status"] not in STATUSES:
            errors.append(f"{eid}: invalid status {e['status']!r}")
        if not str(e["statement"]).strip():
            errors.append(f"{eid}: empty statement")
        if not isinstance(e["evidence"], list) or not e["evidence"]:
            errors.append(f"{eid}: non-empty evidence list required")
    return errors


def search(files_or_entries: list[Path] | list[dict], query: str, *, kind: str = "", limit: int = 12) -> list:
    toks = [t.lower() for t in TOKEN_RE.findall(query or "")]
    as_entries = bool(files_or_entries) and isinstance(files_or_entries[0], dict)
    items = files_or_entries if as_entries else [e for f in files_or_entries for e in load(Path(f))]
    ranked: list[tuple[int, str, dict]] = []
    for e in items:
        if not isinstance(e, dict) or str(e.get("status", "active")) != "active" or str(e.get("superseded_by") or "").strip():
            continue
        if kind and e.get("kind") != kind:
            continue
        blob = f"{e.get('id','')} {e.get('statement','')} {e.get('scope','')} {' '.join(e.get('tags') or [])}".lower()
        hits = sum(1 for t in toks if t in blob)
        if toks and hits == 0:
            continue
        score = hits * 4 + (3 if _ANTI_RE.search(str(e.get("statement") or "")) else 0)
        ranked.append((score, str(e.get("date") or ""), e))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top = ranked[: max(0, int(limit))]
    return [(r[0], r[2]) for r in top] if as_entries else [r[2] for r in top]


def next_id(entries: list[dict], prefix: str = "K") -> str:
    nums = [int(m.group(1)) for e in entries if (m := re.fullmatch(rf"{re.escape(prefix)}-(\d+)", str(e.get("id") or "")))]
    return f"{prefix}-{(max(nums) if nums else 0) + 1:03d}"


def add_entry(
    path: Path, *, kind: str, statement: str, scope: str, evidence: list[str],
    source: str = "project", tags: list[str] | None = None, prefix: str = "K",
) -> dict:
    entries = load(path)
    norm = statement.strip()
    for e in entries:
        if str(e.get("statement") or "").strip() == norm:
            return e
    entry = {
        "id": next_id(entries, prefix=prefix),
        "kind": kind,
        "statement": norm,
        "scope": scope.strip(),
        "evidence": evidence,
        "source": source.strip(),
        "date": _dt.date.today().isoformat(),
        "status": "active",
        "tags": list(tags or []),
    }
    errs = check([*entries, entry])
    if errs:
        raise ValueError("; ".join(errs))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def add(
    path: Path, kind: str, statement: str, scope: str, evidence: list[str],
    source: str = "project", prefix: str | None = None, tags: list[str] | None = None,
) -> tuple[str, str]:
    """Compatibility wrapper returning ('existing'|'added', entry_id) for knowledge_sync callers."""
    norm = statement.strip()
    existing = load(path)
    for e in existing:
        if str(e.get("statement") or "").strip() == norm:
            return "existing", str(e.get("id") or "")
    pfx = prefix or ("X" if kind in ("asset", "practice") else "K")
    created = add_entry(path, kind=kind, statement=norm, scope=scope, evidence=evidence, source=source, tags=tags, prefix=pfx)
    return "added", str(created["id"])


def supersede_entry(path: Path, entry_id: str, *, superseded_by: str, reason: str = "") -> dict:
    """Mark an existing entry `superseded` with `superseded_by` pointer while preserving JSONL history."""
    entries = load(path)
    target = entry_id.strip()
    updated: dict | None = None
    for e in entries:
        if str(e.get("id") or "").strip() == target:
            e["status"] = "superseded"
            e["superseded_by"] = superseded_by.strip()
            if reason.strip():
                e["superseded_reason"] = reason.strip()
            e["superseded_at"] = _dt.date.today().isoformat()
            updated = e
            break
    if updated is None:
        raise KeyError(f"entry {target!r} not found in {path}")
    errs = check(entries)
    if errs:
        raise ValueError("; ".join(errs))
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8", newline="\n")
    return updated


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Knowledge registry CLI (0 LLM tokens).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_chk = sub.add_parser("check")
    p_chk.add_argument("files", nargs="+", type=Path)
    p_s = sub.add_parser("search")
    p_s.add_argument("files", nargs="+", type=Path)
    p_s.add_argument("-q", "--query", default="")
    p_s.add_argument("--kind", default="")
    p_s.add_argument("--limit", type=int, default=12)
    p_a = sub.add_parser("add")
    p_a.add_argument("file", type=Path)
    p_a.add_argument("--kind", required=True, choices=KINDS)
    p_a.add_argument("--statement", required=True)
    p_a.add_argument("--scope", required=True)
    p_a.add_argument("--evidence", nargs="+", required=True)
    p_a.add_argument("--source", default="project")
    p_a.add_argument("--tags", nargs="*", default=[])
    p_a.add_argument("--prefix", default="K")
    p_sup = sub.add_parser("supersede")
    p_sup.add_argument("file", type=Path)
    p_sup.add_argument("entry_id", help="Existing ID to retire (e.g. K-077)")
    p_sup.add_argument("--by", required=True, help="Superseding entry ID (e.g. PROJ-A:K-013)")
    p_sup.add_argument("--reason", default="", help="Brief reason for supersession")
    args = ap.parse_args(argv)

    if args.cmd == "check":
        errs = [e for f in args.files for e in check(load(f))]
        print(f"KNOWLEDGE_CHECK {'PASS' if not errs else 'FAIL'} errors={len(errs)}")
        for e in errs:
            print(f"  - {e}")
        return 0 if not errs else 1
    if args.cmd == "search":
        hits = search(args.files, args.query, kind=args.kind, limit=args.limit)
        for h in hits:
            print(f"- {h['id']} [{h['kind']}] {h['statement']} (scope: {h['scope']})")
        return 0
    if args.cmd == "supersede":
        entry = supersede_entry(args.file, args.entry_id, superseded_by=args.by, reason=args.reason)
        print(json.dumps(entry, ensure_ascii=False))
        return 0
    entry = add_entry(args.file, kind=args.kind, statement=args.statement, scope=args.scope, evidence=args.evidence, source=args.source, tags=args.tags, prefix=args.prefix)
    print(json.dumps(entry, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
