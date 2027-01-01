"""Unified Knowledge Registry + `<50ms` External TraceKB Reader & Compiler (`rds kb` / `rds memory trace`).

Unifies:
- `skills/research-gate/scripts/knowledge.py` (`load`, `check`, `search`, `next_id`, `add_entry`, `add`, `supersede_entry`).
- External Reasoning-Trace-KB federation (`RDS_TRACEKB_ROOT` env / profile `tracekb_root`, zero hardcoded local paths).
- Epistemic quarantine: `TraceHint` always carries `epistemic_status="UNVERIFIED_HINT"` (never coerced to `Evidence`).
- Canonical `TraceFactSheet` IR validation, 0-5 Markdown rendering, JSONL index compiler, and unified CLI covering
  `scan | export-evidence | compile | verify | search | distill | sync-obsidian | doctor`.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Literal, Mapping

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.memory import tracekb_distill as _tkd  # noqa: E402

KINDS = ("primitive", "dead_end", "asset", "practice")
STATUSES = ("active", "superseded", "retracted")
REQUIRED = ("id", "kind", "statement", "scope", "evidence", "source", "date", "status")
ID_RE = re.compile(r"^[A-Z]{1,3}-\d{3,}$")
TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_\-.]*|\d+(?:\.\d+)?|[\u4e00-\u9fff]{2,}")
KIND_LABEL = {"primitive": "保留的原语", "dead_end": "排除的做法（禁区）", "asset": "跨项目资产", "practice": "外部最佳实践"}
_ANTI_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)

TRACEKB_INDEX_FILES = (
    ("dead_end", "dead_ends.jsonl"),
    ("heuristic", "heuristics.jsonl"),
    ("primitive", "primitives.jsonl"),
    ("structural_lift", "traces.jsonl"),
)
_INDEX_CACHE: dict[tuple[str, int, int], list[dict[str, Any]]] = {}

OUTCOME_STATUSES = _tkd.OUTCOME_STATUSES
EPISTEMIC_STATES = _tkd.EPISTEMIC_STATES
PIVOT_TYPES = _tkd.PIVOT_TYPES
SELF_AUDIT_CATEGORIES = _tkd.SELF_AUDIT_CATEGORIES
HEURISTIC_CATEGORIES = _tkd.HEURISTIC_CATEGORIES

HintKind = Literal["dead_end", "heuristic", "primitive", "structural_lift"]


@dataclasses.dataclass(frozen=True)
class TraceHint:
    """Epistemically quarantined hint surfaced from TraceKB (NEVER treated as proved Evidence)."""

    source_id: str
    kind: HintKind
    condition: str
    action: str
    limitation: str
    epistemic_status: Literal["UNVERIFIED_HINT"] = "UNVERIFIED_HINT"


def is_unverified_hint(obj: Any) -> bool:
    """True when `obj` is a quarantined `TraceHint` that must never be promoted without fresh evidence."""
    if isinstance(obj, TraceHint):
        return obj.epistemic_status == "UNVERIFIED_HINT"
    if isinstance(obj, dict):
        return str(obj.get("epistemic_status") or "") == "UNVERIFIED_HINT"
    return False


def discover_tracekb(
    profile: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    explicit_root: Path | str | None = None,
) -> Path | None:
    """Resolve TraceKB root: explicit override -> `RDS_TRACEKB_ROOT` -> `profile['tracekb_root']` -> None."""
    eff_env = os.environ if env is None else env
    candidates: list[str] = []
    if explicit_root is not None and str(explicit_root).strip():
        candidates.append(str(explicit_root).strip())
    env_val = str(eff_env.get("RDS_TRACEKB_ROOT") or "").strip()
    if env_val:
        candidates.append(env_val)
    if isinstance(profile, Mapping):
        prof_val = str(profile.get("tracekb_root") or "").strip()
        if prof_val:
            candidates.append(prof_val)
    for raw in candidates:
        cand = Path(raw).expanduser()
        if cand.is_dir() and ((cand / "index").is_dir() or (cand / "factsheets").is_dir()):
            return cand.resolve()
    return None


def load(path: Path) -> list[dict[str, Any]]:
    """Load a JSONL knowledge file strictly (raises ValueError on corrupt JSON)."""
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _load_index_cached(path: Path, *, deadline_ts: float | None = None, max_bytes: int = 8 * 1024 * 1024) -> list[dict[str, Any]]:
    """Fault-tolerant mtime+size cached streaming JSONL reader honoring `deadline_ts`."""
    try:
        if not path.is_file():
            return []
        st = path.stat()
        key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
        if key in _INDEX_CACHE:
            return _INDEX_CACHE[key]
        rows: list[dict[str, Any]] = []
        bytes_read = 0
        timed_out = False
        with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if (idx & 127) == 0 and deadline_ts is not None and time.perf_counter() >= deadline_ts:
                    timed_out = True
                    break
                bytes_read += len(line)
                if deadline_ts is not None and bytes_read > max_bytes:
                    timed_out = True
                    break
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
        if not timed_out:
            if len(_INDEX_CACHE) >= 32:
                _INDEX_CACHE.clear()
            _INDEX_CACHE[key] = rows
        return rows
    except OSError:
        return []


def clear_index_cache() -> None:
    _INDEX_CACHE.clear()


def check(entries: list[dict[str, Any]]) -> list[str]:
    """Validate knowledge JSONL entries against the unified registry contract."""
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


def search(files_or_entries: list[Path] | list[dict[str, Any]], query: str, *, kind: str = "", limit: int = 12) -> list[Any]:
    toks = [t.lower() for t in TOKEN_RE.findall(query or "")]
    as_entries = bool(files_or_entries) and isinstance(files_or_entries[0], dict)
    items = files_or_entries if as_entries else [e for f in files_or_entries for e in load(Path(f))]
    ranked: list[tuple[int, str, dict[str, Any]]] = []
    for e in items:
        if not isinstance(e, dict) or str(e.get("status", "active")) != "active" or str(e.get("superseded_by") or "").strip():
            continue
        if kind and e.get("kind") != kind:
            continue
        blob = f"{e.get('id', '')} {e.get('statement', '')} {e.get('scope', '')} {' '.join(e.get('tags') or [])}".lower()
        hits = sum(1 for t in toks if t in blob)
        if toks and hits == 0:
            continue
        score = hits * 4 + (3 if _ANTI_RE.search(str(e.get("statement") or "")) else 0)
        ranked.append((score, str(e.get("date") or ""), e))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top = ranked[: max(0, int(limit))]
    return [(r[0], r[2]) for r in top] if as_entries else [r[2] for r in top]


def next_id(entries: list[dict[str, Any]], prefix: str = "K") -> str:
    nums = [int(m.group(1)) for e in entries if (m := re.fullmatch(rf"{re.escape(prefix)}-(\d+)", str(e.get("id") or "")))]
    return f"{prefix}-{(max(nums) if nums else 0) + 1:03d}"


def add_entry(
    path: Path,
    *,
    kind: str,
    statement: str,
    scope: str,
    evidence: list[str],
    source: str = "project",
    tags: list[str] | None = None,
    prefix: str = "K",
) -> dict[str, Any]:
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
    path: Path,
    kind: str,
    statement: str,
    scope: str,
    evidence: list[str],
    source: str = "project",
    prefix: str | None = None,
    tags: list[str] | None = None,
) -> tuple[str, str]:
    norm = statement.strip()
    for e in load(path):
        if str(e.get("statement") or "").strip() == norm:
            return "existing", str(e.get("id") or "")
    pfx = prefix or ("X" if kind in ("asset", "practice") else "K")
    created = add_entry(path, kind=kind, statement=norm, scope=scope, evidence=evidence, source=source, tags=tags, prefix=pfx)
    return "added", str(created["id"])


def supersede_entry(path: Path, entry_id: str, *, superseded_by: str, reason: str = "") -> dict[str, Any]:
    entries = load(path)
    target = entry_id.strip()
    updated: dict[str, Any] | None = None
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
    _fs.atomic_write_text(path, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))
    return updated


def _row_to_hint(hint_kind: HintKind, row: dict[str, Any]) -> TraceHint:
    rid = str(row.get("id") or f"T-{row.get('trace_id') or '000'}")
    stmt = str(row.get("statement") or row.get("title") or "").strip()
    scope = str(row.get("scope") or f"{row.get('project', '')} {row.get('outcome', '')}").strip()
    if hint_kind == "heuristic" and "->" in stmt:
        cond_part, act_part = stmt.split("->", 1)
        condition = cond_part.strip()
        action = act_part.strip()
    elif hint_kind == "dead_end":
        condition = scope or "matching mechanism context"
        action = f"avoid repeating: {stmt[:200]}"
    elif hint_kind == "primitive":
        condition = scope or "structural bottleneck"
        action = stmt[:240]
    else:
        condition = f"{row.get('project', '')} ({row.get('pivot_type', '')})".strip()
        action = stmt[:220]
    return TraceHint(
        source_id=f"tracekb:{rid}",
        kind=hint_kind,
        condition=condition[:240],
        action=action[:260],
        limitation=scope[:220] if scope else "unverified external trace hint; verify on current task",
        epistemic_status="UNVERIFIED_HINT",
    )


def retrieve_hints(
    query: str,
    *,
    root: Path | None,
    limit: int = 5,
    deadline_ms: int = 50,
    project: str = "",
) -> tuple[TraceHint, ...]:
    """Bounded `<50ms` TraceKB hint retrieval returning quarantined `TraceHint` objects."""
    if root is None or limit <= 0:
        return ()
    idx_dir = Path(root) / "index"
    if not idx_dir.is_dir():
        return ()
    t0 = time.perf_counter()
    deadline_ts = t0 + max(0.001, float(deadline_ms) / 1000.0)
    toks = [t.lower() for t in TOKEN_RE.findall(query or "")]
    proj_low = project.strip().lower()
    scored: list[tuple[int, str, TraceHint]] = []

    for hkind, fname in TRACEKB_INDEX_FILES:
        if time.perf_counter() >= deadline_ts:
            break
        rows = _load_index_cached(idx_dir / fname, deadline_ts=deadline_ts)
        for idx, row in enumerate(rows):
            if (idx & 63) == 0 and time.perf_counter() >= deadline_ts:
                break
            if str(row.get("status", "active")) not in ("active", ""):
                continue
            blob = json.dumps(row, ensure_ascii=False).lower()
            if proj_low and proj_low not in blob:
                continue
            hits = sum(1 for t in toks if t in blob)
            if toks and hits == 0:
                continue
            bonus = 2 if hkind == "dead_end" else (1 if hkind == "heuristic" else 0)
            scored.append((hits * 4 + bonus, str(row.get("date") or ""), _row_to_hint(hkind, row)))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return tuple(item[2] for item in scored[: int(limit)])


def split_session_ids(raw: str) -> list[str]:
    """Split stitched Codex session identifiers (e.g. `codex_a+codex_b`) into unique component IDs."""
    parts = [p.strip() for p in re.split(r"[+,\s]+", str(raw or "").strip()) if p.strip()]
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def search_tracekb(
    query: str,
    *,
    tracekb_root: Path | str | None = None,
    kind: str = "all",
    project: str = "",
    limit: int = 12,
) -> dict[str, Any]:
    """Fast `<50ms` lexical search across compiled TraceKB JSONL indices with env/profile discovery."""
    eff_root = discover_tracekb(explicit_root=tracekb_root)
    if eff_root is None:
        return {"ok": False, "root": None, "hits": []}
    hits = search_kb(eff_root, query, kind=kind, project=project, limit=limit)
    return {"ok": True, "root": str(eff_root), "hits": hits}


def search_kb(
    root: Path,
    query: str,
    *,
    kind: str = "all",
    project: str = "",
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Fast `<50ms` lexical search over compiled TraceKB JSONL indices."""
    toks = [t.lower() for t in TOKEN_RE.findall(query or "")]
    idx = Path(root) / "index"
    kind_map = {
        "dead_end": [idx / "dead_ends.jsonl"],
        "primitive": [idx / "primitives.jsonl"],
        "practice": [idx / "heuristics.jsonl"],
        "heuristic": [idx / "heuristics.jsonl"],
        "trace": [idx / "traces.jsonl"],
        "all": [idx / fn for _, fn in TRACEKB_INDEX_FILES],
    }
    scored: list[tuple[int, str, dict[str, Any]]] = []
    proj_low = project.strip().lower()
    for f in kind_map.get(kind, kind_map["all"]):
        for row in _load_index_cached(f):
            if str(row.get("status", "active")) not in ("active", ""):
                continue
            blob = json.dumps(row, ensure_ascii=False).lower()
            if proj_low and proj_low not in blob:
                continue
            hits = sum(1 for t in toks if t in blob)
            if toks and hits == 0:
                continue
            scored.append((hits * 4 + (2 if row.get("kind") == "dead_end" else 0), str(row.get("date") or ""), row))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [r[2] for r in scored[: max(1, int(limit))]]


def _req_str(obj: dict[str, Any], key: str, ctx: str, errs: list[str], *, min_len: int = 2) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or len(val.strip()) < min_len:
        errs.append(f"{ctx}.{key}: non-empty string (>={min_len} chars) required")
        return ""
    return val.strip()


def validate_factsheet(fs: dict[str, Any], *, label: str = "factsheet") -> list[str]:
    """Validate a Canonical IR `TraceFactSheet` dict against structural and epistemic rules."""
    errs: list[str] = []
    if not isinstance(fs, dict):
        return [f"{label}: top-level JSON must be an object"]
    tid = _req_str(fs, "trace_id", label, errs, min_len=3)
    if tid and not _tkd.TRACE_ID_RE.match(tid):
        errs.append(f"{label}.trace_id: must be 3 digits (got {tid!r})")
    slug = _req_str(fs, "slug", label, errs, min_len=3)
    if slug and not _tkd.SLUG_RE.match(slug):
        errs.append(f"{label}.slug: invalid slug {slug!r}")
    _req_str(fs, "project", label, errs, min_len=2)
    _req_str(fs, "title", label, errs, min_len=8)
    outcome = _req_str(fs, "outcome", label, errs, min_len=2)
    if outcome and outcome not in OUTCOME_STATUSES:
        errs.append(f"{label}.outcome: must be one of {OUTCOME_STATUSES} (got {outcome!r})")
    date_s = _req_str(fs, "date", label, errs, min_len=10)
    if date_s and not _tkd.DATE_RE.match(date_s):
        errs.append(f"{label}.date: expected YYYY-MM-DD (got {date_s!r})")
    tags = fs.get("tags")
    if not isinstance(tags, list) or not (2 <= len(tags) <= 12) or not all(isinstance(t, str) and t.strip() for t in tags):
        errs.append(f"{label}.tags: list of 2..12 non-empty strings required")
    glossary = fs.get("glossary")
    if not isinstance(glossary, list):
        errs.append(f"{label}.glossary: list required")
    else:
        for i, item in enumerate(glossary):
            if not isinstance(item, dict):
                errs.append(f"{label}.glossary[{i}]: object required")
                continue
            _req_str(item, "term", f"{label}.glossary[{i}]", errs, min_len=1)
            _req_str(item, "definition", f"{label}.glossary[{i}]", errs, min_len=4)
    prob = fs.get("problem")
    if not isinstance(prob, dict):
        errs.append(f"{label}.problem: object required")
    else:
        _req_str(prob, "core_goal", f"{label}.problem", errs, min_len=10)
        _req_str(prob, "invariants", f"{label}.problem", errs, min_len=8)
        bm = _req_str(prob, "baselines_and_metrics", f"{label}.problem", errs, min_len=8)
        if bm and not _tkd.METRIC_DIR_RE.search(bm):
            errs.append(f"{label}.problem.baselines_and_metrics: must specify metric direction (↑/↓) or formal criterion")
    dead_ends = fs.get("dead_ends")
    if not isinstance(dead_ends, list) or len(dead_ends) < 1:
        errs.append(f"{label}.dead_ends: non-empty list required")
    else:
        for i, de in enumerate(dead_ends):
            ctx = f"{label}.dead_ends[{i}]"
            if not isinstance(de, dict):
                errs.append(f"{ctx}: object required")
                continue
            sid = _req_str(de, "stage_id", ctx, errs, min_len=3)
            if sid and not _tkd.STAGE_ID_RE.match(sid):
                errs.append(f"{ctx}.stage_id: expected 1.1/1.2/... (got {sid!r})")
            _req_str(de, "name", ctx, errs, min_len=3)
            if not isinstance(de.get("is_local_patch"), bool):
                errs.append(f"{ctx}.is_local_patch: boolean required")
            _req_str(de, "attempt", ctx, errs, min_len=10)
            _req_str(de, "exact_cause", ctx, errs, min_len=12)
            _req_str(de, "reentry_boundary", ctx, errs, min_len=10)
    pivot = fs.get("pivot")
    if not isinstance(pivot, dict):
        errs.append(f"{label}.pivot: object required")
    else:
        pt = _req_str(pivot, "pivot_type", f"{label}.pivot", errs, min_len=2)
        if pt and pt not in PIVOT_TYPES:
            errs.append(f"{label}.pivot.pivot_type: must be one of {PIVOT_TYPES} (got {pt!r})")
        _req_str(pivot, "why_stop_patching", f"{label}.pivot", errs, min_len=12)
        _req_str(pivot, "new_object_definition", f"{label}.pivot", errs, min_len=12)
        eqs = pivot.get("core_equations")
        if not isinstance(eqs, list) or not (1 <= len(eqs) <= 3) or not all(isinstance(x, str) and x.strip() for x in eqs):
            errs.append(f"{label}.pivot.core_equations: list of 1..3 lines required")
        anchors = pivot.get("anchors")
        if not isinstance(anchors, list) or not (2 <= len(anchors) <= 5):
            errs.append(f"{label}.pivot.anchors: 2..5 verbatim anchor objects required")
        else:
            for i, anc in enumerate(anchors):
                actx = f"{label}.pivot.anchors[{i}]"
                if not isinstance(anc, dict):
                    errs.append(f"{actx}: object required")
                    continue
                q = _req_str(anc, "quote", actx, errs, min_len=12)
                if len(q) > 360:
                    errs.append(f"{actx}.quote: keep concise verbatim excerpt <=360 chars")
                has_ob = bool(str(anc.get("session_id") or "").strip() and str(anc.get("message_uuid") or "").strip())
                has_file = bool(str(anc.get("source_file") or "").strip())
                if not (has_ob or has_file):
                    errs.append(f"{actx}: must provide (session_id + message_uuid) or source_file")
    audits = fs.get("self_audits")
    if not isinstance(audits, list):
        errs.append(f"{label}.self_audits: list required")
    else:
        for i, au in enumerate(audits):
            actx = f"{label}.self_audits[{i}]"
            if not isinstance(au, dict):
                errs.append(f"{actx}: object required")
                continue
            cat = _req_str(au, "category", actx, errs, min_len=4)
            if cat and cat not in SELF_AUDIT_CATEGORIES:
                errs.append(f"{actx}.category: invalid category {cat!r}")
            _req_str(au, "detail", actx, errs, min_len=10)
    ledger = fs.get("evidence_ledger")
    if not isinstance(ledger, list) or len(ledger) < 2:
        errs.append(f"{label}.evidence_ledger: >=2 claims required")
    else:
        for i, row in enumerate(ledger):
            rctx = f"{label}.evidence_ledger[{i}]"
            if not isinstance(row, dict):
                errs.append(f"{rctx}: object required")
                continue
            _req_str(row, "claim", rctx, errs, min_len=4)
            st = _req_str(row, "status", rctx, errs, min_len=2)
            if st and st not in EPISTEMIC_STATES:
                errs.append(f"{rctx}.status: invalid status {st!r}")
            _req_str(row, "min_evidence", rctx, errs, min_len=6)
            _req_str(row, "remaining_dependency", rctx, errs, min_len=4)
    heur = fs.get("heuristics")
    if not isinstance(heur, list) or not (2 <= len(heur) <= 3):
        errs.append(f"{label}.heuristics: 2..3 transferable IF->DO rules required")
    else:
        for i, h in enumerate(heur):
            hctx = f"{label}.heuristics[{i}]"
            if not isinstance(h, dict):
                errs.append(f"{hctx}: object required")
                continue
            _req_str(h, "condition_if", hctx, errs, min_len=8)
            _req_str(h, "action_do", hctx, errs, min_len=8)
            hcat = _req_str(h, "category", hctx, errs, min_len=2)
            if hcat and hcat not in HEURISTIC_CATEGORIES:
                errs.append(f"{hctx}.category: invalid category {hcat!r}")
    prov = fs.get("provenance")
    if not isinstance(prov, dict):
        errs.append(f"{label}.provenance: object required")
    else:
        sids = prov.get("session_ids")
        if not isinstance(sids, list) or not sids or not all(isinstance(s, str) and s.strip() for s in sids):
            errs.append(f"{label}.provenance.session_ids: non-empty list required")
        _req_str(prov, "distilled_at", f"{label}.provenance", errs, min_len=10)
        _req_str(prov, "distilled_by", f"{label}.provenance", errs, min_len=2)
    return errs


def _esc_cell(text: str) -> str:
    return " ".join(str(text or "").replace("|", "\\|").splitlines()).strip()


def render_trace_markdown(fs: dict[str, Any]) -> str:
    """Deterministically render a validated `TraceFactSheet` into strict 0-5 human Markdown."""
    lines = [
        f"## Trace {fs['trace_id']} · {fs['title'].strip()}",
        "",
        f"- **所属方向**：{fs['project']} · **最终状态**：{fs['outcome']} · **记录日期**：{fs['date']} · **标签**：{' / '.join(fs['tags'])}",
        "",
        "### 0. 原始问题与约束边界（Problem & Invariants）",
        "",
    ]
    for g in fs.get("glossary") or []:
        lines.append(f"- **{g['term'].strip()}**：{g['definition'].strip()}")
    prob = fs["problem"]
    lines.extend([
        f"- **核心目标**：{prob['core_goal'].strip()}",
        f"- **硬不变量与约束**：{prob['invariants'].strip()}",
        f"- **评测口径与基线**：{prob['baselines_and_metrics'].strip()}",
        "",
        "### 1. 探索时间线与死路解剖",
        "",
    ])
    for de in fs["dead_ends"]:
        tag = "局部补丁" if de["is_local_patch"] else "路线假说"
        lines.extend([
            f"#### {de['stage_id']} {de['name'].strip()}（{tag}）",
            f"- **尝试方案**：{de['attempt'].strip()}",
            f"- **精确死因**：{de['exact_cause'].strip()}",
            f"- **复生条件**：{de['reentry_boundary'].strip()}",
            "",
        ])
    pv = fs["pivot"]
    lines.extend([
        "### 2. 决定性转折",
        "",
        f"- **转折类型**：{pv['pivot_type']}",
        f"- **为何停止打补丁**：{pv['why_stop_patching'].strip()}",
        f"- **新对象定义**：{pv['new_object_definition'].strip()}",
        *[f"- {eq.strip()}" for eq in pv["core_equations"]],
        "",
    ])
    for anc in pv["anchors"]:
        ctx = str(anc.get("context") or "").strip()
        lines.append(f'> [ANCHOR] "{anc["quote"].strip()}"{f"（{ctx}）" if ctx else ""}')
        lines.append("")
    lines.extend(["### 3. 自检急停记录", ""])
    audits = fs.get("self_audits") or []
    if audits:
        lines.extend(f"- **{au['category']}**：{au['detail'].strip()}" for au in audits)
    else:
        lines.append("本次轨迹未触发额外独立自检急停项。")
    lines.extend([
        "",
        "### 4. 证据账本（UNVERIFIED_HINT 需独立复验）",
        "",
        "| 命题 | 状态 | 最小证据 | 剩余依赖 |",
        "| :--- | :--- | :--- | :--- |",
        *[
            f"| {_esc_cell(r['claim'])} | {_esc_cell(r['status'])} | {_esc_cell(r['min_evidence'])} | {_esc_cell(r['remaining_dependency'])} |"
            for r in fs["evidence_ledger"]
        ],
        "",
        "### 5. 可迁移操作准则（IF -> DO）",
        "",
        *[f"- **[{h['category']}]** `IF` [{h['condition_if'].strip()}] -> `DO` [{h['action_do'].strip()}]" for h in fs["heuristics"]],
        "",
    ])
    return "\n".join(lines)


def load_all_factsheets(root: Path) -> list[tuple[Path, dict[str, Any]]]:
    fs_dir = Path(root) / "factsheets"
    if not fs_dir.is_dir():
        return []
    pairs = [(p, json.loads(p.read_text(encoding="utf-8-sig"))) for p in sorted(fs_dir.glob("*.json"))]
    pairs.sort(key=lambda item: str(item[1].get("trace_id") or item[0].name))
    return pairs


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    _fs.atomic_write_text(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def compile_kb(root: Path) -> dict[str, Any]:
    """Compile `factsheets/*.json` -> `traces/*.md`, `index/*.jsonl`, `INDEX.md`, and heuristics doc."""
    root = Path(root)
    pairs = load_all_factsheets(root)
    traces_rows, de_rows, prim_rows, heur_rows, prov_rows = [], [], [], [], []
    de_seq = p_seq = h_seq = 0
    for fs_path, fs in pairs:
        errs = validate_factsheet(fs, label=fs_path.name)
        if errs:
            raise ValueError(f"Invalid factsheet {fs_path.name}: " + "; ".join(errs[:5]))
        stem = f"{fs['trace_id']}_{fs['slug']}"
        md_path = root / "traces" / f"{stem}.md"
        _fs.atomic_write_text(md_path, render_trace_markdown(fs))
        counts = {s: 0 for s in EPISTEMIC_STATES}
        for row in fs["evidence_ledger"]:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        traces_rows.append({
            "trace_id": fs["trace_id"], "slug": fs["slug"], "project": fs["project"], "title": fs["title"],
            "outcome": fs["outcome"], "date": fs["date"], "pivot_type": fs["pivot"]["pivot_type"],
            "dead_end_count": len(fs["dead_ends"]), "anchor_count": len(fs["pivot"]["anchors"]),
            "self_audit_count": len(fs["self_audits"]), "epistemic_counts": counts, "tags": fs["tags"],
            "epistemic_status": "UNVERIFIED_HINT", "markdown": f"traces/{stem}.md", "factsheet": f"factsheets/{fs_path.name}",
        })
        for de in fs["dead_ends"]:
            de_seq += 1
            de_rows.append({
                "id": f"DE-{de_seq:03d}", "kind": "dead_end", "statement": f"{de['name']}：{de['exact_cause']}",
                "scope": f"复生条件：{de['reentry_boundary']}", "evidence": [f"Trace {fs['trace_id']} ({de['stage_id']})"],
                "source": f"trace:{fs['trace_id']}:{fs['project']}", "date": fs["date"], "status": "active",
                "tags": [*fs["tags"], fs["project"], "local_patch" if de["is_local_patch"] else "route_dead_end"],
                "trace_id": fs["trace_id"], "stage_id": de["stage_id"], "epistemic_status": "UNVERIFIED_HINT",
            })
        p_seq += 1
        prim_rows.append({
            "id": f"P-{p_seq:03d}", "kind": "primitive",
            "statement": f"[{fs['pivot']['pivot_type']}] {fs['pivot']['new_object_definition']}",
            "scope": f"{fs['project']} · 终态 {fs['outcome']} · {' ; '.join(fs['pivot']['core_equations'])}",
            "evidence": [f"Trace {fs['trace_id']} ({fs['outcome']})"],
            "source": f"trace:{fs['trace_id']}:{fs['project']}", "date": fs["date"], "status": "active",
            "tags": [*fs["tags"], fs["project"], fs["pivot"]["pivot_type"]],
            "trace_id": fs["trace_id"], "epistemic_status": "UNVERIFIED_HINT",
        })
        for h in fs["heuristics"]:
            h_seq += 1
            heur_rows.append({
                "id": f"H-{h_seq:03d}", "kind": "practice",
                "statement": f"IF [{h['condition_if']}] -> DO [{h['action_do']}]",
                "scope": f"类别：{h['category']}（提炼自 Trace {fs['trace_id']}）",
                "evidence": [f"Trace {fs['trace_id']} ({fs['project']})"],
                "source": f"trace:{fs['trace_id']}", "date": fs["date"], "status": "active",
                "tags": [h["category"], *fs["tags"]], "trace_id": fs["trace_id"],
                "category": h["category"], "epistemic_status": "UNVERIFIED_HINT",
            })
        prov_rows.append({
            "trace_id": fs["trace_id"], "slug": fs["slug"], "project": fs["project"],
            "factsheet_sha256": _tkd.sha256_file(fs_path), "markdown_sha256": _tkd.sha256_file(md_path),
            "session_ids": fs["provenance"]["session_ids"],
            "anchor_refs": [
                {k: a.get(k) for k in ("session_id", "message_uuid", "source_file", "role", "timestamp")}
                for a in fs["pivot"]["anchors"]
            ],
            "distilled_at": fs["provenance"]["distilled_at"], "distilled_by": fs["provenance"]["distilled_by"],
        })
    idx_dir = root / "index"
    _write_jsonl(idx_dir / "traces.jsonl", traces_rows)
    _write_jsonl(idx_dir / "dead_ends.jsonl", de_rows)
    _write_jsonl(idx_dir / "primitives.jsonl", prim_rows)
    _write_jsonl(idx_dir / "heuristics.jsonl", heur_rows)
    _write_jsonl(root / ".rds" / "provenance.jsonl", prov_rows)
    clear_index_cache()
    idx_lines = [
        "# Reasoning Trace 总目录", "",
        f"共 **{len(traces_rows)}** 条推理轨迹、**{len(de_rows)}** 条死路与 **{len(heur_rows)}** 条可迁移准则。", "",
        "| 编号 | 方向 | 走向 | 转折 | 标题 |", "| :--- | :--- | :--- | :--- | :--- |",
        *[f"| {t['trace_id']} | {t['project']} | {t['outcome']} | {t['pivot_type']} | [{_esc_cell(t['title'])}]({t['markdown']}) |" for t in traces_rows],
        "",
    ]
    _fs.atomic_write_text(root / "INDEX.md", "\n".join(idx_lines))
    h_lines = ["# 跨项目可迁移准则（IF -> DO）", ""]
    for cat in HEURISTIC_CATEGORIES:
        grp = [h for h in heur_rows if h.get("category") == cat]
        if grp:
            h_lines.extend([f"## {cat}（{len(grp)}）", "", *[f"- **{h['id']}**（Trace {h['trace_id']}）：{h['statement']}" for h in grp], ""])
    _fs.atomic_write_text(root / "heuristics" / "AGENT_HEURISTICS.md", "\n".join(h_lines))
    return {"traces": len(traces_rows), "dead_ends": len(de_rows), "primitives": len(prim_rows), "heuristics": len(heur_rows)}


def sync_obsidian(root: Path, vault: Path) -> dict[str, Any]:
    """Export a read-only summary view to an Obsidian vault without overwriting human notes."""
    if not vault.is_dir():
        return {"ok": False, "error": f"vault directory does not exist: {vault}"}
    traces = _load_index_cached(root / "index" / "traces.jsonl")
    dead_ends = _load_index_cached(root / "index" / "dead_ends.jsonl")
    heuristics = _load_index_cached(root / "index" / "heuristics.jsonl")
    out_file = vault / "00-思维轨迹与死路索引（自动生成）.md"
    lines = [
        "# 跨项目思维轨迹与死路索引（Reasoning Trace KB）", "",
        f"- 轨迹：**{len(traces)}** · 死路：**{len(dead_ends)}** · `IF -> DO` 准则：**{len(heuristics)}**", "",
        "| 编号 | 项目 | 走向 | 转折 | 结论 |", "| :--- | :--- | :--- | :--- | :--- |",
        *[f"| {t['trace_id']} | {t['project']} | {t['outcome']} | {t['pivot_type']} | {t['title']} |" for t in traces],
        "", "## 可迁移准则", "",
        *[f"- **{h['id']}**（Trace {h['trace_id']}）：{h['statement']}" for h in heuristics], "",
    ]
    _fs.atomic_write_text(out_file, "\n".join(lines))
    return {"ok": True, "path": str(out_file), "traces": len(traces), "heuristics": len(heuristics)}


def main_trace(argv: list[str] | None = None, *, doc_auditor: Any = None, worker_runner: Any = None) -> int:
    """Unified TraceKB CLI (`scan|export-evidence|compile|verify|search|distill|sync-obsidian|doctor`)."""
    ap = argparse.ArgumentParser(prog="rds memory trace", description="TraceKB reader, compiler, verifier & distiller.")
    ap.add_argument("--root", type=Path, default=None, help="Override TraceKB root (default: RDS_TRACEKB_ROOT / profile)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_scan = sub.add_parser("scan")
    p_scan.add_argument("--min-msgs", type=int, default=80)
    p_scan.add_argument("--limit", type=int, default=60)
    p_scan.add_argument("--include-all", action="store_true")
    p_scan.add_argument("--json", action="store_true")
    p_exp = sub.add_parser("export-evidence")
    p_exp.add_argument("session_id")
    p_exp.add_argument("--keywords", nargs="*", default=[])
    p_exp.add_argument("--max-items", type=int, default=75)
    p_exp.add_argument("--max-chars", type=int, default=1800)
    p_exp.add_argument("--out", default="")
    p_exp.add_argument("--json", action="store_true")
    p_cmp = sub.add_parser("compile")
    p_cmp.add_argument("--json", action="store_true")
    p_ver = sub.add_parser("verify")
    p_ver.add_argument("--skip-obelisk", action="store_true")
    p_ver.add_argument("--skip-rds-doc", action="store_true")
    p_ver.add_argument("--no-report", action="store_true")
    p_ver.add_argument("--json", action="store_true")
    p_sea = sub.add_parser("search")
    p_sea.add_argument("query", nargs="?", default="")
    p_sea.add_argument("--kind", default="all", choices=("all", "dead_end", "primitive", "practice", "heuristic", "trace"))
    p_sea.add_argument("--project", default="")
    p_sea.add_argument("--limit", type=int, default=12)
    p_sea.add_argument("--deadline-ms", type=int, default=50)
    p_sea.add_argument("--json", action="store_true")
    p_dis = sub.add_parser("distill")
    p_dis.add_argument("manifest")
    p_dis.add_argument("--workers", type=int, default=4)
    p_dis.add_argument("--model", default="stepthesis/step-5")
    p_obs = sub.add_parser("sync-obsidian")
    p_obs.add_argument("--vault", required=True)
    sub.add_parser("doctor")
    args = ap.parse_args(argv)
    eff_root = discover_tracekb(explicit_root=args.root)
    if args.cmd == "doctor":
        info = {"ok": bool(_tkd.resolve_obelisk_cmd()) and eff_root is not None, "tracekb_root": str(eff_root) if eff_root else None, "obelisk_cmd": _tkd.resolve_obelisk_cmd()}
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info["ok"] else 1
    if eff_root is None and args.cmd not in ("scan", "export-evidence"):
        print("TRACEKB_UNAVAILABLE: configure RDS_TRACEKB_ROOT or profile.tracekb_root", file=sys.stderr)
        return 1
    if args.cmd == "scan":
        res = _tkd.scan_candidates(min_msgs=args.min_msgs, limit=args.limit, include_non_research=args.include_all)
        if res["ok"] and eff_root is not None:
            _fs.atomic_write_json(eff_root / ".rds" / "candidates.json", res)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    if args.cmd == "export-evidence":
        res = _tkd.export_session_evidence(args.session_id, keywords=args.keywords, max_items=args.max_items, max_chars_per_msg=args.max_chars, out_path=Path(args.out) if args.out else None)
        print(json.dumps(res.get("bundle") if res["ok"] else res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    assert eff_root is not None
    if args.cmd == "compile":
        stats = compile_kb(eff_root)
        print(json.dumps({"ok": True, **stats}, ensure_ascii=False))
        return 0
    if args.cmd == "verify":
        eff_auditor = doc_auditor
        if eff_auditor is None and not args.skip_rds_doc:
            from rds.kernel import state as _state

            get_hook = getattr(_state.DEFAULT_REGISTRAR, "get_hook", None)
            if callable(get_hook):
                eff_auditor = get_hook("audit_human_document")
        rep = _tkd.run_gate(
            eff_root, validate_fn=validate_factsheet, render_fn=render_trace_markdown,
            load_factsheets_fn=load_all_factsheets, kb_check_fn=check,
            doc_auditor=eff_auditor, skip_obelisk=args.skip_obelisk,
            skip_rds_doc=args.skip_rds_doc, write_report=not args.no_report,
        )
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["ok"] else 1
    if args.cmd == "search":
        if args.json:
            hints = [dataclasses.asdict(h) for h in retrieve_hints(args.query, root=eff_root, limit=args.limit, deadline_ms=args.deadline_ms, project=args.project)]
            print(json.dumps({"hits": search_kb(eff_root, args.query, kind=args.kind, project=args.project, limit=args.limit), "hints": hints}, ensure_ascii=False, indent=2))
        else:
            for h in search_kb(eff_root, args.query, kind=args.kind, project=args.project, limit=args.limit):
                print(f"- {h.get('id') or 'T-' + str(h.get('trace_id'))} [{h.get('kind') or 'trace'}] {h.get('statement') or h.get('title')}")
        return 0
    if args.cmd == "distill":
        eff_runner = worker_runner
        if eff_runner is None:
            from rds.kernel import state as _state

            get_hook = getattr(_state.DEFAULT_REGISTRAR, "get_hook", None)
            if callable(get_hook):
                eff_runner = get_hook("tracekb_worker_runner")
        res = _tkd.distill_batch(
            eff_root, Path(args.manifest), validate_fn=validate_factsheet, render_fn=render_trace_markdown,
            worker_runner=eff_runner, max_workers=args.workers, model=args.model,
        )
        ok_n = sum(1 for r in res if r.get("ok"))
        print(json.dumps({"ok": ok_n == len(res), "succeeded": ok_n, "total": len(res), "results": res}, ensure_ascii=False, indent=2))
        return 0 if ok_n == len(res) else 1
    res = sync_obsidian(eff_root, Path(args.vault))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    """Unified `rds kb` CLI (supports both legacy `check|search|add|supersede` and TraceKB subcommands)."""
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and (raw[0] in ("scan", "export-evidence", "compile", "verify", "distill", "sync-obsidian", "doctor") or raw[0] == "--root"):
        return main_trace(raw)
    ap = argparse.ArgumentParser(prog="rds kb", description="Knowledge registry CLI (0 LLM tokens).")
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
    p_sup.add_argument("entry_id")
    p_sup.add_argument("--by", required=True)
    p_sup.add_argument("--reason", default="")
    args = ap.parse_args(raw)
    if args.cmd == "check":
        errs = [e for f in args.files for e in check(load(f))]
        print(f"KNOWLEDGE_CHECK {'PASS' if not errs else 'FAIL'} errors={len(errs)}")
        for e in errs:
            print(f"  - {e}")
        return 0 if not errs else 1
    if args.cmd == "search":
        for h in search(args.files, args.query, kind=args.kind, limit=args.limit):
            print(f"- {h['id']} [{h['kind']}] {h['statement']} (scope: {h['scope']})")
        return 0
    if args.cmd == "supersede":
        print(json.dumps(supersede_entry(args.file, args.entry_id, superseded_by=args.by, reason=args.reason), ensure_ascii=False))
        return 0
    print(json.dumps(add_entry(args.file, kind=args.kind, statement=args.statement, scope=args.scope, evidence=args.evidence, source=args.source, tags=args.tags, prefix=args.prefix), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
