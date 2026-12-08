"""Load canonical scientific taste (primary-source aphorisms) and un-truncated empirical anchors."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TASTE_PATH = REPO_ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
_ANTI_DEFAULT_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)
_QUOTE_RE = re.compile(r"^-\s+\*\*([^*]+)\*\*([^:：]*)[:：]\s*(.+)$")


def _load_profile_dict() -> dict:
    try:
        if str(Path(__file__).resolve().parent) not in sys.path:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
        import rds_profile

        prof = rds_profile.load_profile()
        return prof if isinstance(prof, dict) else {}
    except Exception:
        return {}


def resolve_taste_path(project_root: Path | None = None, profile: dict | None = None) -> Path:
    """Resolve personal or project TASTE.md override, falling back to canonical primary-source aphorisms."""
    if project_root:
        for cand in (project_root / "TASTE.md", project_root / ".rds" / "TASTE.md"):
            if cand.is_file():
                return cand
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    custom = prof.get("taste_file")
    if isinstance(custom, str) and custom.strip():
        p = Path(custom.strip())
        if not p.is_absolute() and isinstance(prof.get("private_refs_dir"), str):
            p = Path(prof["private_refs_dir"]).parent / p
        if p.is_file():
            return p
    return DEFAULT_TASTE_PATH


def parse_aphorisms(text: str) -> list[dict[str, str]]:
    """Extract structured {section, author, meta, quote} items from scientific-taste.md."""
    items: list[dict[str, str]] = []
    section = "Epistemology"
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        m = _QUOTE_RE.match(line)
        if m:
            items.append({
                "section": section,
                "author": m.group(1).strip(),
                "meta": m.group(2).strip(),
                "quote": m.group(3).strip(),
            })
    return items


def load_taste_text(project_root: Path | None = None, profile: dict | None = None) -> str:
    path = resolve_taste_path(project_root=project_root, profile=profile)
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and str(obj.get("status", "active")) == "active":
            out.append(obj)
    return out


def discover_kb_files(project_root: Path | None = None, profile: dict | None = None) -> list[Path]:
    """Find project and cross-project knowledge JSONL registries without leaking personal paths."""
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        rp = p.resolve()
        if rp.is_file() and rp not in seen:
            seen.add(rp)
            found.append(rp)

    if project_root:
        for rel in ("knowledge.jsonl", "ledger/knowledge.jsonl", ".rds/knowledge.jsonl"):
            _add(project_root / rel)

    vault_raw = prof.get("vault")
    if isinstance(vault_raw, str) and vault_raw.strip():
        v = Path(vault_raw.strip())
        for data_dir in (v / "知识库" / "_数据", v / "knowledge" / "_data"):
            if not data_dir.is_dir():
                continue
            proj_name = project_root.name if project_root else ""
            if proj_name:
                _add(data_dir / f"{proj_name}.jsonl")
            for cross in ("跨项目.jsonl", "cross-project.jsonl"):
                _add(data_dir / cross)
    return found


def _str_list(val) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    return [val.strip()] if isinstance(val, str) and val.strip() else []


def select_empirical_anchors(
    *,
    query: str = "",
    project_root: Path | None = None,
    profile: dict | None = None,
    kb_files: list[Path] | None = None,
    limit: int = 3,
    max_chars: int = 0,
) -> list[dict[str, str]]:
    """Return un-truncated empirical counter-intuition / dead-end / primitive anchors (max_chars<=0 keeps full text)."""
    if limit <= 0:
        return []
    files = kb_files if kb_files is not None else discover_kb_files(project_root=project_root, profile=profile)
    tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_.-]{2,}|[\u4e00-\u9fff]{2,}", query or "")]
    scored: list[tuple[int, str, dict]] = []
    for path in files:
        for row in _read_jsonl(path):
            stmt = str(row.get("statement") or "").strip()
            if not stmt or "待结卡" in stmt:
                continue
            scope = str(row.get("scope") or "").strip()
            tags = " ".join(_str_list(row.get("tags")))
            blob = f"{stmt} {scope} {tags}".lower()
            score = 0
            if _ANTI_DEFAULT_RE.search(stmt):
                score += 6
            if row.get("kind") in ("dead_end", "primitive"):
                score += 2
            for tok in tokens:
                if tok in blob:
                    score += 4
            if not tokens and score == 0:
                continue
            if tokens and score <= 2:
                continue
            scored.append((score, str(row.get("date") or ""), row))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    out: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for _, _, row in scored:
        rid = str(row.get("id") or "")
        if rid and rid in seen_ids:
            continue
        if rid:
            seen_ids.add(rid)
        stmt = str(row.get("statement") or "").strip()
        if max_chars > 0 and len(stmt) > max_chars:
            stmt = stmt[: max_chars - 1].rstrip() + "…"
        out.append({
            "id": rid,
            "kind": str(row.get("kind") or ""),
            "scope": str(row.get("scope") or ""),
            "statement": stmt,
        })
        if len(out) >= limit:
            break
    return out


def build_taste_block(
    *,
    query: str = "",
    project_root: Path | None = None,
    profile: dict | None = None,
    compact: bool = False,
    anchor_limit: int = 3,
) -> str:
    """Compile primary-source scientific taste + un-truncated empirical anchors for any agent."""
    raw = load_taste_text(project_root=project_root, profile=profile)
    parts: list[str] = []
    if compact:
        quotes = parse_aphorisms(raw)
        if quotes:
            parts.append("Epistemic Priors (primary-source):")
            for q in quotes:
                first_sent = q["quote"].split(" / ")[0].strip()
                parts.append(f"- {q['author']}: {first_sent}")
    elif raw:
        parts.append(raw)
    anchors = select_empirical_anchors(query=query, project_root=project_root, profile=profile, limit=anchor_limit)
    if anchors:
        parts.append("\nEmpirical Counter-Intuition Anchors (un-truncated):")
        for a in anchors:
            prefix = f"{a['id']} [{a['kind']}]" if a["id"] else f"[{a['kind']}]"
            parts.append(f"- {prefix} {a['statement']}")
    return "\n".join(parts).strip()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Show active primary-source scientific taste constitution and empirical anchors.")
    ap.add_argument("--query", "-q", default="", help="Optional topic query to rank empirical counter-intuition anchors.")
    ap.add_argument("--project", type=Path, default=None, help="Project root for local TASTE.md / knowledge.jsonl.")
    ap.add_argument("--compact", action="store_true", help="Compact output for tight prompt budgets.")
    ap.add_argument("--anchors", type=int, default=3, help="Max empirical anchors to attach.")
    ap.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = ap.parse_args(argv)

    path = resolve_taste_path(project_root=args.project)
    raw = load_taste_text(project_root=args.project)
    anchors = select_empirical_anchors(query=args.query, project_root=args.project, limit=args.anchors)
    if args.json:
        print(json.dumps({
            "taste_path": str(path),
            "aphorisms": parse_aphorisms(raw),
            "empirical_anchors": anchors,
        }, ensure_ascii=False, indent=2))
        return 0
    print(build_taste_block(query=args.query, project_root=args.project, compact=args.compact, anchor_limit=args.anchors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
