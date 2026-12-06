"""Knowledge registry: what a research project has learned, kept as reusable entries (0 LLM tokens).

The experiment ledger records what happened, run by run. The registry records what to reuse or avoid
next time, one entry per line of a JSONL file:

    {"id": "K-007", "kind": "dead_end", "statement": "...", "scope": "benchmark-A, sequence-model",
     "evidence": ["card/043"], "source": "proj-alpha", "date": "2026-11-24", "status": "active",
     "tags": ["training-budget"]}

Kinds:
  primitive  a mechanism that worked and should be reused (a single scalar, a loss term, a schedule)
  dead_end   something tried and ruled out, with the scope where it failed
  asset      code, data or a method from another project worth carrying over
  practice   an external best practice (a recipe, a protocol) with its source

Commands:
  check  FILE...                      schema, unique ids, evidence present
  search FILE... -q "query" [--kind]  ranked keyword match; use it before designing a card
  add    FILE --kind K --statement S --scope S --evidence E [E ...] [--source P] [--tags T ...]
         (or: add FILE --from-card CARD_OR_MD [--shared-file SHARED_FILE])
         appends with the next id, skips an entry whose statement already exists, re-checks the file
  ingest-markdown LOCAL_FILE [MD_FILE] [--from-card MD_FILE] [--shared-file SHARED_FILE]
         zero-LLM deposit of structured lessons from a closed card (## 结卡沉淀) or NOTEBOOK.md
  render FILE...                      Markdown grouped by kind (for a status page)

Search several files to reach other projects: a project registry (ids K-001...) plus a shared
cross-project one (pass ``--prefix X`` so its ids read X-001... and never collide).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

KINDS = ("primitive", "dead_end", "asset", "practice")
STATUSES = ("active", "superseded", "retracted")
REQUIRED = ("id", "kind", "statement", "scope", "evidence", "source", "date", "status")
ID_RE = re.compile(r"^[A-Z]{1,3}-\d{3,}$")
PLACEHOLDER_RE = re.compile(r"^[（(]?\s*(?:待结卡填|待填|待补|todo|tbd|\.{3,})\s*[）)]?$", re.IGNORECASE)
NONE_ITEM_RE = re.compile(r"^(?:无|无。|none|n/a|-)$", re.IGNORECASE)
TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_\-.]*|\d+(?:\.\d+)?|[一-鿿]{2,}")
KIND_LABEL = {"primitive": "保留的原语", "dead_end": "排除的做法（禁区）", "asset": "跨项目资产", "practice": "外部最佳实践"}
CARD_BUCKETS: dict[str, tuple[str, str]] = {
    "保留的原语": ("primitive", "local"),
    "原语": ("primitive", "local"),
    "primitives": ("primitive", "local"),
    "primitive": ("primitive", "local"),
    "排除的做法": ("dead_end", "local"),
    "排除的做法（禁区）": ("dead_end", "local"),
    "禁区": ("dead_end", "local"),
    "dead ends": ("dead_end", "local"),
    "dead-ends": ("dead_end", "local"),
    "dead_end": ("dead_end", "local"),
    "跨项目可复用": ("asset", "shared"),
    "跨项目资产": ("asset", "shared"),
    "cross-project assets": ("asset", "shared"),
    "cross-project": ("asset", "shared"),
    "asset": ("asset", "shared"),
    "外部最佳实践": ("practice", "shared"),
    "最佳实践": ("practice", "shared"),
    "best practices": ("practice", "shared"),
    "practice": ("practice", "shared"),
}
_STD_CARD_KEYS = (("primitive", "local"), ("dead_end", "local"), ("asset", "shared"))
_NOTEBOOK_PRIMITIVE_RE = re.compile(r"承重机制|保留的原语|verified.*mechanism|core\s+mechanism|\bprimitives?\b", re.I)
_NOTEBOOK_DEAD_END_RE = re.compile(r"排坑|禁区|排除的做法|dead[- ]?ends?|\bpitfalls?\b", re.I)
_DEFAULT_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("ablation", "消融"),
    ("baseline", "基线"),
    ("kernel", "triton", "cuda", "算子"),
    ("vram", "oom", "显存"),
    ("latency", "throughput", "时延", "吞吐"),
    ("calibration", "calibrat", "校准"),
)
_SYNONYM_GROUPS = _DEFAULT_SYNONYM_GROUPS
SYNONYMS_FILENAME = "knowledge_synonyms.json"


def _parse_synonym_payload(payload: object) -> list[tuple[str, ...]]:
    """Parse external synonym config (list of lists, {'synonyms'|'groups': ...}, or {term: [aliases]})."""
    raw_groups: list[list[str]] = []
    if isinstance(payload, dict):
        seq = payload.get("synonyms") if "synonyms" in payload else payload.get("groups")
        if isinstance(seq, list):
            for item in seq:
                if isinstance(item, list):
                    raw_groups.append([str(x) for x in item])
        else:
            for key, val in payload.items():
                if isinstance(val, list):
                    raw_groups.append([str(key), *[str(x) for x in val]])
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, list):
                raw_groups.append([str(x) for x in item])

    out: list[tuple[str, ...]] = []
    for grp in raw_groups:
        cleaned = tuple(dict.fromkeys(t.strip().lower() for t in grp if isinstance(t, str) and len(t.strip()) >= 2))
        if len(cleaned) >= 2:
            out.append(cleaned)
    return out


def load_synonym_groups(
    registry_paths: list[Path] | tuple[Path, ...] | None = None,
    *,
    synonyms_file: Path | None = None,
) -> tuple[tuple[str, ...], ...]:
    """Combine the domain-neutral ML fallback with optional project `knowledge_synonyms.json` files."""
    groups: list[tuple[str, ...]] = list(_DEFAULT_SYNONYM_GROUPS)
    seen_files: set[Path] = set()
    candidates: list[tuple[Path, bool]] = []

    if synonyms_file is not None:
        candidates.append((Path(synonyms_file), True))
    env_syn = os.environ.get("RDS_KNOWLEDGE_SYNONYMS", "").strip()
    if env_syn:
        candidates.append((Path(env_syn), False))
    for reg in registry_paths or ():
        reg_p = Path(reg).resolve()
        for folder in (reg_p.parent, reg_p.parent.parent):
            candidates.append((folder / SYNONYMS_FILENAME, False))
            candidates.append((folder / ".agents" / SYNONYMS_FILENAME, False))
    cwd = Path.cwd()
    candidates.append((cwd / SYNONYMS_FILENAME, False))
    candidates.append((cwd / ".agents" / SYNONYMS_FILENAME, False))

    for cand, explicit in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved in seen_files:
            continue
        seen_files.add(resolved)
        if not resolved.is_file():
            if explicit:
                raise ValueError(f"synonyms file not found: {cand}")
            continue
        try:
            payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            if explicit:
                raise ValueError(f"invalid synonyms JSON {cand}: {exc}") from exc
            continue
        groups.extend(_parse_synonym_payload(payload))
    return tuple(dict.fromkeys(groups))


def _stem_en(word: str) -> str:
    if len(word) < 5 or not word.isalpha():
        return ""
    if word.endswith("ies") and len(word) >= 6:
        return word[:-3] + "y"
    for suf in ("ation", "ition", "ing", "ed", "es"):
        if word.endswith(suf) and len(word) - len(suf) >= 4:
            return word[: -len(suf)]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) - 1 >= 4:
        return word[:-1]
    return ""


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path}:{n}: bad JSON ({e})")
    return out


def check(entries: list[dict]) -> list[str]:
    problems, seen = [], set()
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            problems.append(f"entry {n}: expected a JSON object")
            continue
        eid = e.get("id", "?")
        for k in REQUIRED:
            if k not in e or e[k] in ("", None, []):
                problems.append(f"{eid}: missing {k}")
        if not isinstance(eid, str) or not ID_RE.match(eid):
            problems.append(f"{eid}: id must look like K-001 (a 1-3 letter prefix per registry)")
        elif eid in seen:
            problems.append(f"{eid}: duplicate id")
        else:
            seen.add(eid)
        if e.get("kind") not in KINDS:
            problems.append(f"{eid}: kind must be one of {KINDS}")
        if e.get("status") not in STATUSES:
            problems.append(f"{eid}: status must be one of {STATUSES}")
        if not isinstance(e.get("evidence"), list):
            problems.append(f"{eid}: evidence must be a list")
        if e.get("status") == "superseded" and not e.get("superseded_by"):
            problems.append(f"{eid}: superseded needs superseded_by")
        if e.get("status") == "active" and PLACEHOLDER_RE.match(str(e.get("statement", "")).strip()):
            problems.append(f"{eid}: placeholder statement not allowed on active entry")
    return problems


_EXT_STOP = frozenset({"py", "md", "sh", "json", "jsonl", "tex", "png", "pdf", "pt", "npz", "csv", "txt", "html", "yml", "yaml", "toml"})


def _tokens(text: str) -> set[str]:
    toks = set()
    for t in TOKEN.findall(text.lower()):
        toks.add(t)
        if re.fullmatch(r"[一-鿿]+", t):  # Chinese: add bigrams so phrases match inside longer runs
            toks.update(t[i:i + 2] for i in range(len(t) - 1))
        elif re.search(r"[a-z]", t):
            parts = [p for p in re.split(r"[-_.]", t) if len(p) >= 2 and not p.isdigit() and p not in _EXT_STOP]
            for p in parts:
                toks.add(p)
            for cand in (t, *parts):
                stem = _stem_en(cand)
                if stem:
                    toks.add(stem)
    return toks


def _expand_query_tokens(
    q: set[str],
    raw_query: str,
    synonym_groups: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
) -> set[str]:
    low = (raw_query or "").lower()
    extra: set[str] = set()
    active_groups = _SYNONYM_GROUPS if synonym_groups is None else synonym_groups
    for group in active_groups:
        if any(term in q or (len(term) >= 2 and term in low) for term in group):
            for term in group:
                extra.add(term)
                extra.update(_tokens(term))
    return extra - q


def search(
    entries: list[dict],
    query: str,
    kind: str | None = None,
    limit: int = 10,
    include_inactive: bool = False,
    *,
    synonym_groups: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
    synonyms_file: Path | None = None,
) -> list[tuple[int, dict]]:
    q = _tokens(query)
    if synonym_groups is None and synonyms_file is not None:
        synonym_groups = load_synonym_groups(synonyms_file=synonyms_file)
    q_syn = _expand_query_tokens(q, query, synonym_groups=synonym_groups) if q else set()
    hits = []
    for e in entries:
        if kind and e.get("kind") != kind:
            continue
        if not include_inactive and e.get("status") != "active":
            continue
        tag_toks = _tokens(" ".join(e.get("tags", [])))
        hay = _tokens(" ".join([e.get("statement", ""), e.get("scope", "")])) | tag_toks
        direct = len(q & hay) + len(q & tag_toks)
        syn = len(q_syn & hay)
        score = direct + syn
        if score:
            hits.append((score, e))
    hits.sort(key=lambda x: (-x[0], x[1].get("id", "")))
    return hits[:limit]


def next_id(entries: list[dict], prefix: str = "K") -> str:
    nums = [int(str(e["id"]).split("-")[1]) for e in entries if ID_RE.match(str(e.get("id", "")))]
    return f"{prefix}-{(max(nums) + 1 if nums else 1):03d}"


def add(path: Path, kind: str, statement: str, scope: str, evidence: list[str], source: str,
        tags: list[str] | None = None, date: str | None = None, prefix: str = "K") -> tuple[str, str]:
    """Append one entry. Returns (state, id): state is 'added' or 'exists'. Raises ValueError if invalid."""
    entries = load(path)
    norm = " ".join(statement.split())
    for e in entries:
        if " ".join(e.get("statement", "").split()) == norm:
            return "exists", e["id"]
    entry = {"id": next_id(entries, prefix), "kind": kind, "statement": norm, "scope": scope, "evidence": list(evidence),
             "source": source, "date": date or _dt.date.today().isoformat(), "status": "active",
             "tags": list(tags or [])}
    problems = check(entries + [entry])
    if problems:
        raise ValueError("; ".join(problems))
    path.parent.mkdir(parents=True, exist_ok=True)
    need_nl = False
    if path.is_file() and path.stat().st_size > 0:
        with path.open("rb") as rf:
            rf.seek(-1, os.SEEK_END)
            need_nl = rf.read(1) != b"\n"
    with path.open("a", encoding="utf-8", newline="\n") as f:
        if need_nl:
            f.write("\n")
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return "added", entry["id"]


def _split_scope(item: str, default_scope: str) -> tuple[str, str]:
    parts = re.split(r"\s*[｜|]\s*(?:范围|scope)[：:]\s*", item, maxsplit=1, flags=re.I)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 and parts[1].strip() else (item.strip(), default_scope)


def _section_body(text: str, titles: tuple[str, ...]) -> str | None:
    for title in titles:
        m = re.search(rf"^##\s*{re.escape(title)}[^\n]*\n(.*?)(?=^#{{1,2}}\s|\Z)", text, re.S | re.M | re.I)
        if m:
            return m.group(1)
    return None


def parse_markdown_lessons(text: str, *, default_scope: str = "general", section: str | None = None) -> dict:
    """Parse structured lessons from a card's '## 结卡沉淀' section or NOTEBOOK.md headings."""
    clean = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    titles = (section,) if section else ("结卡沉淀", "Card Lessons", "Knowledge Deposit", "Lessons")
    body = _section_body(clean, titles)
    if body is not None:
        items: list[dict[str, str]] = []
        answered = {k: False for k in _STD_CARD_KEYS}
        current: tuple[str, str] | None = None
        for line in body.splitlines():
            top = re.match(r"^[-*]\s+(?:\*\*)?([^*：:（(]+?)(?:\*\*)?(?:\s*[（(][^）)]*[）)])?\s*(?:[：:]\s*(.*))?$", line)
            if top:
                key_raw = top.group(1).strip().lower()
                bucket = CARD_BUCKETS.get(top.group(1).strip()) or CARD_BUCKETS.get(key_raw)
                if bucket is not None:
                    current = bucket
                    tail = (top.group(2) or "").strip()
                    if tail:
                        if NONE_ITEM_RE.match(tail):
                            if current in answered:
                                answered[current] = True
                        elif not PLACEHOLDER_RE.match(tail):
                            stmt, sc = _split_scope(tail, default_scope)
                            items.append({"kind": current[0], "target": current[1], "statement": stmt, "scope": sc})
                            if current in answered:
                                answered[current] = True
                    continue
            sub = re.match(r"^\s+[-*]\s+(.*\S)", line)
            if current is not None and sub:
                val = sub.group(1).strip()
                if NONE_ITEM_RE.match(val):
                    if current in answered:
                        answered[current] = True
                elif val and not PLACEHOLDER_RE.match(val):
                    stmt, sc = _split_scope(val, default_scope)
                    items.append({"kind": current[0], "target": current[1], "statement": stmt, "scope": sc})
                    if current in answered:
                        answered[current] = True
        return {"mode": "card", "filled": all(answered.values()), "items": items}

    nb_items: list[dict[str, str]] = []
    current_kind: str | None = None
    for line in clean.splitlines():
        head = re.match(r"^##\s+(.+?)\s*$", line)
        if head:
            htitle = head.group(1)
            if _NOTEBOOK_PRIMITIVE_RE.search(htitle):
                current_kind = "primitive"
            elif _NOTEBOOK_DEAD_END_RE.search(htitle):
                current_kind = "dead_end"
            else:
                current_kind = None
            continue
        if current_kind:
            bullet = re.match(r"^[-*]\s+(.*\S)", line)
            if bullet:
                val = bullet.group(1).strip()
                if val and not NONE_ITEM_RE.match(val) and not PLACEHOLDER_RE.match(val):
                    stmt, sc = _split_scope(val, default_scope)
                    nb_items.append({"kind": current_kind, "target": "local", "statement": stmt, "scope": sc})
    return {"mode": "notebook", "filled": bool(nb_items), "items": nb_items}


def ingest_markdown(
    local_path: Path,
    markdown_path: Path,
    *,
    shared_path: Path | None = None,
    source: str = "",
    default_scope: str = "",
    evidence: list[str] | None = None,
    prefix: str = "K",
    shared_prefix: str = "X",
    date: str | None = None,
    section: str | None = None,
) -> dict:
    """Deposit structured lessons from a closed card or NOTEBOOK.md into JSONL registries."""
    if not markdown_path.is_file():
        raise ValueError(f"markdown file not found: {markdown_path}")
    card_match = re.match(r"^(\d{3,})_", markdown_path.name)
    card_id = card_match.group(1) if card_match else ""
    base_source = source or local_path.stem or local_path.resolve().parents[1].name
    inferred_scope = default_scope or (f"卡片 {card_id} 的设定" if card_id else base_source)
    inferred_evidence = list(evidence) if evidence else ([f"card/{card_id}"] if card_id else [markdown_path.name])
    parsed = parse_markdown_lessons(markdown_path.read_text(encoding="utf-8-sig"), default_scope=inferred_scope, section=section)

    added, exists = [], []
    for item in parsed["items"]:
        is_shared = item["target"] == "shared" and shared_path is not None
        target = shared_path if is_shared else local_path
        pfx = shared_prefix if is_shared else prefix
        item_src = f"{base_source}/card{card_id}" if (is_shared and card_id and not source) else base_source
        state, eid = add(
            target,
            item["kind"],
            item["statement"],
            item["scope"],
            inferred_evidence,
            item_src,
            [],
            date,
            prefix=pfx,
        )
        (added if state == "added" else exists).append(eid)
    return {
        "source_file": str(markdown_path),
        "mode": parsed["mode"],
        "filled": parsed["filled"],
        "added": added,
        "exists": exists,
    }


def render(entries: list[dict]) -> str:
    lines = []
    for kind in KINDS:
        group = [e for e in entries if e.get("kind") == kind and e.get("status") == "active"]
        if not group:
            continue
        lines.append(f"### {KIND_LABEL[kind]}（{len(group)}）\n")
        lines.append("| 编号 | 内容 | 适用范围 | 证据 | 来源 |")
        lines.append("|---|---|---|---|---|")
        for e in group:
            cells = [e["id"], e["statement"], e["scope"], ", ".join(e["evidence"]), e["source"]]
            lines.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("files", nargs="+", type=Path)
    s = sub.add_parser("search"); s.add_argument("files", nargs="+", type=Path)
    s.add_argument("-q", "--query", required=True); s.add_argument("--kind", choices=KINDS)
    s.add_argument("--limit", type=int, default=10); s.add_argument("--all", action="store_true")
    s.add_argument("--synonyms", type=Path, default=None, help="optional project knowledge_synonyms.json file")
    a = sub.add_parser("add"); a.add_argument("file", type=Path)
    a.add_argument("--kind", choices=KINDS); a.add_argument("--statement")
    a.add_argument("--scope"); a.add_argument("--evidence", nargs="+")
    a.add_argument("--from-card", dest="from_card", type=Path, help="ingest structured lessons from a card or NOTEBOOK.md")
    a.add_argument("--shared-file", dest="shared_file", type=Path, help="optional cross-project registry for shared assets")
    a.add_argument("--shared-prefix", dest="shared_prefix", default="X")
    a.add_argument("--source", default=""); a.add_argument("--prefix", default="K"); a.add_argument("--tags", nargs="*", default=[])
    im = sub.add_parser("ingest-markdown"); im.add_argument("file", type=Path)
    im.add_argument("markdown_pos", nargs="?", type=Path, default=None)
    im.add_argument("--from-card", "--markdown", dest="markdown_opt", type=Path, default=None)
    im.add_argument("--shared-file", dest="shared_file", type=Path, default=None)
    im.add_argument("--scope", default=""); im.add_argument("--evidence", nargs="*", default=[])
    im.add_argument("--source", default=""); im.add_argument("--prefix", default="K")
    im.add_argument("--shared-prefix", dest="shared_prefix", default="X")
    im.add_argument("--section", default=None); im.add_argument("--require-filled", action="store_true")
    r = sub.add_parser("render"); r.add_argument("files", nargs="+", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "check":
        bad = 0
        for f in args.files:
            probs = check(load(f))
            for p in probs:
                print(f"{f}: {p}")
            bad += len(probs)
        print("KNOWLEDGE " + ("PASS" if not bad else f"FAIL {bad}"))
        return 1 if bad else 0
    if args.cmd == "search":
        entries = [e for f in args.files for e in load(f)]
        try:
            groups = load_synonym_groups(args.files, synonyms_file=args.synonyms)
        except ValueError as e:
            print(f"KNOWLEDGE_SEARCH ERROR {e}")
            return 1
        hits = search(entries, args.query, args.kind, args.limit, args.all, synonym_groups=groups)
        for score, e in hits:
            print(f"{e['id']} [{e['kind']}] ({e['source']}) {e['statement']} — 范围：{e['scope']}；证据：{', '.join(e['evidence'])}")
        print(f"KNOWLEDGE_SEARCH {len(hits)} hit(s)")
        return 0
    if args.cmd == "add":
        if args.from_card is not None:
            try:
                res = ingest_markdown(
                    args.file,
                    args.from_card,
                    shared_path=args.shared_file,
                    source=args.source,
                    default_scope=args.scope or "",
                    evidence=args.evidence,
                    prefix=args.prefix,
                    shared_prefix=args.shared_prefix,
                )
            except ValueError as e:
                print(f"KNOWLEDGE_ADD REFUSED {e}")
                return 1
            print("KNOWLEDGE_INGEST " + json.dumps(res, ensure_ascii=False))
            return 0
        missing = [name for name, val in (("--kind", args.kind), ("--statement", args.statement),
                                          ("--scope", args.scope), ("--evidence", args.evidence)) if not val]
        if missing:
            ap.error(f"add requires {', '.join(missing)} (unless --from-card is given)")
        try:
            state, eid = add(args.file, args.kind, args.statement, args.scope, args.evidence,
                             args.source or args.file.resolve().parents[1].name, args.tags, prefix=args.prefix)
        except ValueError as e:
            print(f"KNOWLEDGE_ADD REFUSED {e}")
            return 1
        print(f"KNOWLEDGE_ADD {state} {eid}")
        return 0
    if args.cmd == "ingest-markdown":
        md_target = args.markdown_opt or args.markdown_pos
        if md_target is None:
            ap.error("ingest-markdown requires a markdown path (positional or --from-card/--markdown)")
        try:
            res = ingest_markdown(
                args.file,
                md_target,
                shared_path=args.shared_file,
                source=args.source,
                default_scope=args.scope,
                evidence=args.evidence or None,
                prefix=args.prefix,
                shared_prefix=args.shared_prefix,
                section=args.section,
            )
        except ValueError as e:
            print(f"KNOWLEDGE_INGEST REFUSED {e}")
            return 1
        print("KNOWLEDGE_INGEST " + json.dumps(res, ensure_ascii=False))
        return 1 if (args.require_filled and not res["filled"]) else 0
    print(render([e for f in args.files for e in load(f)]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
