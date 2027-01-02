"""Monotonic cumulative issue ledger, author locks & frozen claim contracts (`rds.doc.ledger`)."""
from __future__ import annotations
import copy, json, re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
from rds.doc import tex_parse
from rds.kernel import fs as _fs, workspace as _ws
SCHEMA_VERSION = "rds-issue-ledger/v1"
ISSUE_STATUSES = frozenset({"open", "fixed_unverified", "verified_closed", "regressed", "wontfix"})
ISSUE_KINDS = frozenset({"setup", "bridge", "register", "framing", "coherence", "proportion", "patch_scar", "exhibit", "tone", "fact", "other"})
ISSUE_SOURCES = frozenset({"human", "reader", "review", "advisor", "deterministic"})
LOCK_TARGETS = frozenset({"title", "figure", "framing", "scope", "terminology", "other"})
_ACTIVE_AUDIT_STATUSES = frozenset({"open", "fixed_unverified", "verified_closed", "regressed"})
_CLOSED_STATUSES = frozenset({"verified_closed", "fixed_unverified"})
_MAX_LEDGER_BYTES = 1024 * 1024
_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)
GROUNDING_ORDER = ("G0", "G1", "G2", "G3", "G4")
GROUNDING_RANK = {g: i for i, g in enumerate(GROUNDING_ORDER)}
CLAIM_STATUSES = frozenset({"active", "amended", "retracted"})
CLAIM_VERDICTS = frozenset({"supported", "qualifier_drifted", "partial_evidence", "unsupported"})
EVIDENCE_KINDS = frozenset({"table", "figure", "theorem", "experiment", "citation", "ablation", "other"})
MAX_VOICE_ANCHORS = 6
FORMATIVE_REVIEW_CLAUSE = (
    "NO-SCORE FORMATIVE DIAGNOSTIC MODE:\n"
    "- Evaluate strictly via claim-evidence coverage, qualifier preservation, and concrete Major/Minor blockers.\n"
    "- Fluent prose never compensates for missing controls, unverified constants, or dropped scope qualifiers.\n"
)
_utc_now = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
_norm_ws = lambda text: " ".join((text or "").split())
_clip = lambda text, lim: str(text or "").strip()[0:lim]
_slug_key = lambda text: re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")[0:64]
_norm_grounding = lambda raw, default="G2": (s if (s := str(raw or "").strip().upper()) in GROUNDING_RANK else default)
def _check_no_symlink(path: Path) -> None:
    if _fs.is_reparse_or_link(path) or (path.parent.exists() and _fs.is_reparse_or_link(path.parent)):
        raise ValueError(f"Refusing symlink ledger path: {path}")
def _validate_patterns(patterns: Sequence[str]) -> list[str]:
    clean: list[str] = []
    for raw in patterns:
        if not (pat := str(raw or "").strip()):
            continue
        try:
            re.compile(pat, re.I | re.M)
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern {pat!r}: {exc}") from exc
        if pat not in clean:
            clean.append(pat)
    return clean
def _next_id(items: list[dict[str, Any]], prefix: str) -> str:
    pat = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    return f"{prefix}-{max((int(m.group(1)) for it in items if (m := pat.match(str(it.get('id') or '').strip()))), default=0) + 1:03d}"
def _norm_qualifiers(raw: Any) -> dict[str, str]:
    d = raw if isinstance(raw, dict) else {}
    return {
        "scope": str(d.get("scope") or "").strip(), "quantity": str(d.get("quantity") or "").strip(),
        "comparison_baseline": str(d.get("comparison_baseline") or d.get("baseline") or "").strip(),
        "condition": str(d.get("condition") or "").strip(),
    }
def resolve_ledger_path(target: Path | None = None, *, for_write: bool = False) -> Path:
    resolved = target.expanduser().resolve() if target is not None else Path((w := _ws.discover_workspace())["paper_dir"] or w["project_root"]).resolve()
    pdir = resolved if resolved.is_dir() else resolved.parent
    ws = _ws.discover_workspace(pdir)
    proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else pdir
    local_p, proj_p = pdir / ".rds" / "issue_ledger.json", proj / ".rds" / "issue_ledger.json"
    return local_p if (local_p.exists() or local_p.is_symlink()) else (proj_p if (proj_p.exists() or proj_p.is_symlink()) else local_p)
def load_ledger(target: Path | None = None) -> tuple[dict[str, Any], Path, bool]:
    lpath = resolve_ledger_path(target, for_write=False)
    _check_no_symlink(lpath)
    if not lpath.exists():
        now = _utc_now()
        return {"schema": SCHEMA_VERSION, "created_at": now, "updated_at": now, "locks": [], "issues": [], "claims": [], "voice_anchors": []}, lpath, False
    if not lpath.is_file() or lpath.stat().st_size > _MAX_LEDGER_BYTES:
        raise ValueError(f"Issue ledger invalid or exceeds {_MAX_LEDGER_BYTES} bytes: {lpath}")
    try:
        obj = json.loads(lpath.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Corrupt issue ledger JSON at {lpath}: {exc}") from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("issues"), list) or not isinstance(obj.get("locks"), list):
        raise ValueError(f"Malformed issue ledger schema at {lpath}")
    for k, v in (("schema", SCHEMA_VERSION), ("claims", []), ("voice_anchors", [])):
        obj.setdefault(k, v)
    return obj, lpath, True
def save_ledger_atomic(path: Path, ledger: dict[str, Any]) -> Path:
    _check_no_symlink(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink(path)
    ledger["schema"], ledger["updated_at"] = SCHEMA_VERSION, _utc_now()
    _fs.atomic_write_json(path, ledger)
    return path
def _make_lock(ledger: dict[str, Any], tk: str, rule: str, exact: str, forb: Sequence[str], req: Sequence[str], src: str, now: str) -> dict[str, Any]:
    return {
        "id": _next_id(ledger["locks"], "LOCK"), "target": tk, "rule": rule, "exact": exact,
        "forbidden_patterns": _validate_patterns(forb), "required_patterns": _validate_patterns(req),
        "source": src, "active": True, "created_at": now, "updated_at": now, "history": [{"at": now, "event": "locked", "note": _clip(rule, 180)}],
    }
def _make_claim(ledger: dict[str, Any], prop: str, quals: Any, ev_ref: str, ev_kind: str, grounding: str, req: Sequence[str], now: str) -> dict[str, Any]:
    ek = str(ev_kind or "experiment").strip().lower()
    return {
        "id": _next_id(ledger.setdefault("claims", []), "CLM"), "proposition": prop, "qualifiers": _norm_qualifiers(quals),
        "evidence_ref": str(ev_ref or "").strip(), "evidence_kind": ek if ek in EVIDENCE_KINDS else "other",
        "grounding": grounding, "required_patterns": _validate_patterns(req), "status": "active", "created_at": now, "updated_at": now, "amendments": [],
    }
def _make_va(ledger: dict[str, Any], before: str, after: str, note: str, scope: str, now: str) -> dict[str, Any]:
    return {
        "id": _next_id(ledger.setdefault("voice_anchors", []), "VA"), "scope": str(scope or "global").strip() or "global",
        "before": _clip(before, 360), "after": _clip(after, 360), "note": _clip(note, 180), "created_at": now,
    }
def _upsert_family_issue(
    ledger: dict[str, Any], *, family_key: str, kind: str, scope: str, summary: str,
    source: str, manuscript_sha: str, now: str, rule: str = "", forb: Sequence[str] = (), req: Sequence[str] = (),
) -> tuple[dict[str, Any], bool, bool]:
    fkey = _slug_key(family_key)
    for ex in ledger["issues"]:
        if fkey and _slug_key(str(ex.get("family_key") or "")) == fkey and ex.get("status") != "wontfix":
            ex["updated_at"] = now
            if manuscript_sha:
                ex["last_seen_sha"] = manuscript_sha
            if rule and not ex.get("rule"):
                ex["rule"] = rule.strip()
            ex["forbidden_patterns"] = _validate_patterns(list(ex.get("forbidden_patterns") or []) + list(forb))
            ex["required_patterns"] = _validate_patterns(list(ex.get("required_patterns") or []) + list(req))
            if ex.get("status") in _CLOSED_STATUSES:
                ex["status"], ex["recurrence_count"] = "regressed", int(ex.get("recurrence_count") or 0) + 1
                ex.setdefault("history", []).append({"at": now, "status": "regressed", "source": source, "note": _clip(summary, 180)})
                return ex, False, True
            return ex, False, False
    item: dict[str, Any] = {
        "id": _next_id(ledger["issues"], "ISS"), "family_key": fkey, "source": source if source in ISSUE_SOURCES else "human",
        "kind": kind if kind in ISSUE_KINDS else "other", "scope": str(scope or "global").strip() or "global", "summary": _clip(summary, 220),
        "rule": str(rule or "").strip(), "status": "open", "recurrence_count": 0, "forbidden_patterns": _validate_patterns(forb),
        "required_patterns": _validate_patterns(req), "first_seen_sha": manuscript_sha, "last_seen_sha": manuscript_sha,
        "created_at": now, "updated_at": now, "history": [{"at": now, "status": "open", "source": source, "note": _clip(summary, 180)}],
    }
    ledger["issues"].append(item)
    return item, True, False
def _apply_claim_amendment(hit: dict[str, Any], updates: dict[str, Any], reason: str, now: str) -> None:
    diff: dict[str, dict[str, str]] = {}
    if (np_v := updates.get("proposition") or updates.get("prop")) is not None and (sp := str(np_v).strip()) and sp != hit.get("proposition"):
        diff["proposition"], hit["proposition"] = {"old": str(hit.get("proposition") or ""), "new": sp}, sp
    quals = _norm_qualifiers(hit.get("qualifiers"))
    for k, alias in (("scope", "scope"), ("quantity", "quantity"), ("comparison_baseline", "baseline"), ("condition", "condition")):
        val = updates.get(k) if k in updates else updates.get(alias)
        if val is not None and str(val).strip() != quals.get(k, ""):
            diff[f"qualifiers.{k}"], quals[k] = {"old": quals.get(k, ""), "new": str(val).strip()}, str(val).strip()
    hit["qualifiers"] = quals
    ev_new = updates.get("evidence_ref") if "evidence_ref" in updates else updates.get("evidence")
    if ev_new is not None and str(ev_new).strip() != str(hit.get("evidence_ref") or ""):
        diff["evidence_ref"], hit["evidence_ref"] = {"old": str(hit.get("evidence_ref") or ""), "new": str(ev_new).strip()}, str(ev_new).strip()
    for field, allowed, up, dflt in (("grounding", GROUNDING_RANK, True, "G0"), ("status", CLAIM_STATUSES, False, "active")):
        if updates.get(field) is not None:
            nv = str(updates[field]).strip()
            nv = nv.upper() if up else nv.lower()
            if nv not in allowed:
                raise ValueError(f"Invalid {field} {nv!r}")
            if nv != hit.get(field):
                diff[field], hit[field] = {"old": str(hit.get(field) or dflt), "new": nv}, nv
    if updates.get("status") is None and diff and hit.get("status") == "active":
        hit["status"] = "amended"
    hit["updated_at"] = now
    hit.setdefault("amendments", []).append({"at": now, "reason": _clip(reason, 200), "diff": diff})
def _apply_issue_mark(hit: dict[str, Any], status: str, *, note: str, source: str, now: str, manuscript_sha: str = "") -> None:
    prev = str(hit.get("status") or "open")
    hit["status"], hit["updated_at"] = status, now
    if manuscript_sha:
        hit["last_seen_sha"] = manuscript_sha
    if status == "regressed" and prev != "regressed":
        hit["recurrence_count"] = int(hit.get("recurrence_count") or 0) + 1
    hit.setdefault("history", []).append({"at": now, "from": prev, "status": status, "source": source, "note": _clip(note, 180)})
def add_issue(
    target: Path | None, *, summary: str, kind: str = "other", scope: str = "global", source: str = "human",
    rule: str = "", family_key: str = "", forbidden_patterns: Sequence[str] = (), required_patterns: Sequence[str] = (), manuscript_sha: str = "",
) -> dict[str, Any]:
    if not (clean_summary := str(summary or "").strip()):
        raise ValueError("Issue summary must not be empty")
    ledger, lpath, _ = load_ledger(target)
    item, created, _ = _upsert_family_issue(
        ledger, family_key=family_key, kind=str(kind or "other").strip().lower(), scope=scope, summary=clean_summary,
        source=str(source or "human").strip().lower(), manuscript_sha=manuscript_sha, now=_utc_now(), rule=rule, forb=forbidden_patterns, req=required_patterns,
    )
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": created, "path": str(lpath), "issue": item}
def ingest_review_findings(target: Path | None, blockers: Sequence[dict[str, Any]], *, manuscript_sha: str = "") -> list[str]:
    ledger, lpath, _ = load_ledger(target)
    now, ids = _utc_now(), []
    for b in blockers:
        if isinstance(b, dict) and (summary := str(b.get("issue") or b.get("summary") or "").strip()):
            loc = str(b.get("location") or b.get("where") or "global").strip() or "global"
            item, _, _ = _upsert_family_issue(
                ledger, family_key=f"{loc}_{summary}", kind="fact", scope=loc, summary=summary, source="review", manuscript_sha=manuscript_sha, now=now
            )
            ids.append(str(item["id"]))
    if ids:
        save_ledger_atomic(lpath, ledger)
    return ids
def add_lock(
    target: Path | None, *, target_kind: str = "other", rule: str, exact: str = "",
    forbidden_patterns: Sequence[str] = (), required_patterns: Sequence[str] = (), source: str = "human",
) -> dict[str, Any]:
    clean_rule, t_kind = str(rule or "").strip(), str(target_kind or "other").strip().lower()
    if not clean_rule or t_kind not in LOCK_TARGETS:
        raise ValueError(f"Lock requires non-empty rule and target in {sorted(LOCK_TARGETS)}")
    ledger, lpath, _ = load_ledger(target)
    lock = _make_lock(ledger, t_kind, clean_rule, str(exact or "").strip(), forbidden_patterns, required_patterns, str(source or "human").strip().lower(), _utc_now())
    ledger["locks"].append(lock)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "lock": lock}
def _find_by_id(items: list[dict[str, Any]], item_id: str, label: str, lpath: Path) -> dict[str, Any]:
    tid = str(item_id or "").strip().upper()
    if (hit := next((it for it in items if str(it.get("id") or "").upper() == tid), None)) is None:
        raise ValueError(f"Unknown {label} ID {item_id!r} in {lpath}")
    return hit
def mark_issue(target: Path | None, issue_id: str, status: str, *, note: str = "", source: str = "human", manuscript_sha: str = "") -> dict[str, Any]:
    if (eff_st := str(status or "").strip().lower()) not in ISSUE_STATUSES:
        raise ValueError(f"Invalid status {status!r}")
    ledger, lpath, existed = load_ledger(target)
    hit = _find_by_id(ledger["issues"] if existed else [], issue_id, "issue", lpath)
    _apply_issue_mark(hit, eff_st, note=note, source=source, now=_utc_now(), manuscript_sha=manuscript_sha)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "issue": hit}
def add_claim(
    target: Path | None, *, proposition: str, scope: str = "", quantity: str = "", comparison_baseline: str = "",
    condition: str = "", evidence_ref: str = "", evidence_kind: str = "experiment", grounding: str = "G2", required_patterns: Sequence[str] = (),
) -> dict[str, Any]:
    prop, g_lvl = str(proposition or "").strip(), str(grounding or "G2").strip().upper()
    if not prop or g_lvl not in GROUNDING_RANK:
        raise ValueError(f"Claim requires non-empty proposition and grounding in {GROUNDING_ORDER}")
    ledger, lpath, _ = load_ledger(target)
    quals = {"scope": scope, "quantity": quantity, "comparison_baseline": comparison_baseline, "condition": condition}
    item = _make_claim(ledger, prop, quals, evidence_ref, evidence_kind, g_lvl, required_patterns, _utc_now())
    ledger["claims"].append(item)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "claim": item}
def amend_claim(target: Path | None, claim_id: str, *, reason: str, **updates: Any) -> dict[str, Any]:
    if not (why := str(reason or "").strip()):
        raise ValueError("Claim amendment requires a non-empty --reason")
    ledger, lpath, existed = load_ledger(target)
    hit = _find_by_id(ledger.setdefault("claims", []) if existed else [], claim_id, "claim", lpath)
    _apply_claim_amendment(hit, updates, why, _utc_now())
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "claim": hit}
def add_voice_anchor(target: Path | None, *, before: str, after: str, note: str = "", scope: str = "global") -> dict[str, Any]:
    b_txt, a_txt = str(before or "").strip(), str(after or "").strip()
    if not b_txt or not a_txt:
        raise ValueError("Voice anchor requires non-empty --before and --after")
    ledger, lpath, _ = load_ledger(target)
    item = _make_va(ledger, b_txt, a_txt, note, scope, _utc_now())
    ledger["voice_anchors"] = [*ledger["voice_anchors"], item][-MAX_VOICE_ANCHORS:]
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "voice_anchor": item}
def ingest_batch(target: Path | None, payload: Any) -> dict[str, Any]:
    secs = ("locks", "issues", "claims", "amendments", "voice_anchors", "marks")
    bad = (
        not isinstance(payload, dict) or bool(set(payload.keys()) - set(secs))
        or any(k in payload and not isinstance(payload[k], list) for k in secs) or not any(payload.get(k) for k in secs)
    )
    if bad:
        raise ValueError("Invalid ingest payload")
    orig, lpath, _ = load_ledger(target)
    ledger = copy.deepcopy(orig)
    for k in ("locks", "issues", "claims", "voice_anchors"):
        ledger.setdefault(k, [])
    now, skipped = _utc_now(), 0
    added: dict[str, list[str]] = {"locks": [], "issues": [], "claims": [], "voice_anchors": []}
    updated: dict[str, list[str]] = {"issues": [], "amendments": [], "marks": []}
    for raw in payload.get("locks") or []:
        if not isinstance(raw, dict) or not (rule := str(raw.get("rule") or "").strip()) or (tk := str(raw.get("target") or "other").strip().lower()) not in LOCK_TARGETS:
            raise ValueError("Invalid lock entry")
        ex_s = str(raw.get("exact") or "").strip()
        dup = any(
            lk.get("active", True) and lk.get("target") == tk
            and _norm_ws(str(lk.get("rule") or "")) == _norm_ws(rule) and _norm_ws(str(lk.get("exact") or "")) == _norm_ws(ex_s)
            for lk in ledger["locks"]
        )
        if dup:
            skipped += 1
            continue
        lk = _make_lock(
            ledger, tk, rule, ex_s, raw.get("forbidden_patterns") or raw.get("forbid") or [],
            raw.get("required_patterns") or raw.get("require") or [], str(raw.get("source") or "human").strip().lower(), now,
        )
        ledger["locks"].append(lk)
        added["locks"].append(str(lk["id"]))
    for raw in payload.get("issues") or []:
        if not isinstance(raw, dict) or not (summary := str(raw.get("summary") or "").strip()):
            raise ValueError("Invalid issue entry")
        fkey = str(raw.get("family_key") or raw.get("family") or "")
        if not _slug_key(fkey) and any(_norm_ws(str(e.get("summary") or "")).lower() == _norm_ws(summary).lower() and e.get("status") != "wontfix" for e in ledger["issues"]):
            skipped += 1
            continue
        item, created, _ = _upsert_family_issue(
            ledger, family_key=fkey, kind=str(raw.get("kind") or "other").strip().lower(), scope=str(raw.get("scope") or "global"),
            summary=summary, source=str(raw.get("source") or "human").strip().lower(), manuscript_sha="", now=now, rule=str(raw.get("rule") or ""),
            forb=raw.get("forbidden_patterns") or raw.get("forbid") or [], req=raw.get("required_patterns") or raw.get("require") or [],
        )
        (added["issues"] if created else updated["issues"]).append(str(item["id"]))
    for raw in payload.get("claims") or []:
        prop = str(raw.get("proposition") or raw.get("prop") or "").strip() if isinstance(raw, dict) else ""
        g_lvl = str(raw.get("grounding") or "G2").strip().upper() if isinstance(raw, dict) else ""
        if not isinstance(raw, dict) or not prop or g_lvl not in GROUNDING_RANK:
            raise ValueError("Invalid claim entry")
        if any(c.get("status") != "retracted" and _norm_ws(str(c.get("proposition") or "")).lower() == _norm_ws(prop).lower() for c in ledger["claims"]):
            skipped += 1
            continue
        quals = raw.get("qualifiers") if isinstance(raw.get("qualifiers"), dict) else raw
        clm = _make_claim(
            ledger, prop, quals, str(raw.get("evidence_ref") or raw.get("evidence") or ""),
            str(raw.get("evidence_kind") or "experiment"), g_lvl, raw.get("required_patterns") or raw.get("require") or [], now,
        )
        ledger["claims"].append(clm)
        added["claims"].append(str(clm["id"]))
    for raw in payload.get("amendments") or []:
        if not isinstance(raw, dict) or not (cid := str(raw.get("id") or "").strip().upper()) or not (why := str(raw.get("reason") or "").strip()):
            raise ValueError("Invalid amendment entry")
        if (hit := next((c for c in ledger["claims"] if str(c.get("id") or "").upper() == cid), None)) is None:
            raise ValueError(f"Unknown claim ID {cid!r}")
        _apply_claim_amendment(hit, raw, why, now)
        updated["amendments"].append(str(hit["id"]))
    for raw in payload.get("voice_anchors") or []:
        if not isinstance(raw, dict) or not (b_txt := str(raw.get("before") or "").strip()) or not (a_txt := str(raw.get("after") or "").strip()):
            raise ValueError("Invalid voice_anchor entry")
        if any(_norm_ws(str(v.get("before") or "")) == _norm_ws(b_txt) and _norm_ws(str(v.get("after") or "")) == _norm_ws(a_txt) for v in ledger["voice_anchors"]):
            skipped += 1
            continue
        va = _make_va(ledger, b_txt, a_txt, str(raw.get("note") or ""), str(raw.get("scope") or "global"), now)
        ledger["voice_anchors"].append(va)
        added["voice_anchors"].append(str(va["id"]))
    ledger["voice_anchors"] = ledger["voice_anchors"][-MAX_VOICE_ANCHORS:]
    for raw in payload.get("marks") or []:
        if not isinstance(raw, dict) or (st := str(raw.get("status") or "").strip().lower()) not in ISSUE_STATUSES:
            raise ValueError("Invalid mark entry")
        if (hit := next((it for it in ledger["issues"] if str(it.get("id") or "").upper() == str(raw.get("id") or "").strip().upper()), None)) is None:
            raise ValueError("Unknown issue ID in marks")
        _apply_issue_mark(hit, st, note=str(raw.get("note") or ""), source="human", now=now)
        updated["marks"].append(str(hit["id"]))
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "added": added, "updated": updated, "skipped_duplicates": skipped}
def extract_main_manuscript_text(target: Path | None = None, *, include_appendix: bool = False) -> str:
    resolved = target.expanduser().resolve() if target is not None else Path((w := _ws.discover_workspace())["main_tex"] or w["paper_dir"] or w["project_root"]).resolve()
    kw = dict(strip_comments=True, mask_macros=True, strip_comment_envs=True, max_depth=8)
    if resolved.is_file():
        text = tex_parse.expand_tex_inputs(resolved, **kw) if resolved.suffix.lower() == ".tex" else resolved.read_text(encoding="utf-8-sig", errors="replace")
    elif (root_tex := tex_parse.resolve_main_tex(resolved, require_doc_root=True)) is not None:
        text = tex_parse.expand_tex_inputs(root_tex, **kw)
    else:
        tfs = sorted(
            p for p in resolved.rglob("*.tex")
            if not (tex_parse.EXCLUDED_TEX_DIRS & set(p.relative_to(resolved).parts[:-1])) and not tex_parse.is_zh_tex(p.relative_to(resolved))
        )
        text = "\n\n".join(tex_parse.expand_tex_inputs(p, **kw) for p in tfs)
    return text[: m.start()].strip() if (not include_appendix and (m := _APP_CUT_RE.search(text)) and m.start() > 400) else text.strip()
def _check_patterns_on_text(text: str, norm_text: str, *, exact: str = "", forbidden_patterns: Sequence[str] = (), required_patterns: Sequence[str] = ()) -> list[dict[str, str]]:
    hits = [{"check": "exact_missing", "pattern": exact, "match": ""}] if (exact and _norm_ws(exact) not in norm_text) else []
    hits.extend({"check": "forbidden_hit", "pattern": p, "match": _clip(m.group(0), 120)} for p in forbidden_patterns if (m := re.search(p, text, re.I | re.M)))
    hits.extend({"check": "required_missing", "pattern": p, "match": ""} for p in required_patterns if not re.search(p, text, re.I | re.M))
    return hits
def check_claims_deterministic(ledger: dict[str, Any], text: str, norm_text: str) -> tuple[int, list[dict[str, Any]]]:
    checked, breaches = 0, []
    for clm in ledger.get("claims") or []:
        if isinstance(clm, dict) and clm.get("status") != "retracted" and (req := clm.get("required_patterns") or []):
            checked += 1
            if hits := _check_patterns_on_text(text, norm_text, required_patterns=req):
                breaches.append({"id": str(clm.get("id") or "?"), "proposition": _clip(clm.get("proposition"), 140), "hits": hits})
    return checked, breaches
def check_ledger_deterministic(
    target: Path | None = None, *, main_text: str | None = None, include_appendix: bool = False, update_on_regression: bool = False, manuscript_sha: str = ""
) -> dict[str, Any]:
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        return {
            "ok": True, "clean_for_regression": True, "ledger_exists": False, "path": str(lpath), "checked_locks": 0,
            "checked_issues": 0, "checked_claims": 0, "lock_breaches": [], "regressions": [], "claim_breaches": [], "open_guard_hits": [],
        }
    text = extract_main_manuscript_text(target, include_appendix=include_appendix) if main_text is None else main_text
    norm_text, now, mutated = _norm_ws(text), _utc_now(), False
    lock_breaches, regressions, open_hits, checked_locks, checked_issues = [], [], [], 0, 0
    for lk in ledger["locks"]:
        if lk.get("active", True):
            checked_locks += 1
            hits = _check_patterns_on_text(
                text, norm_text, exact=str(lk.get("exact") or ""),
                forbidden_patterns=lk.get("forbidden_patterns") or [], required_patterns=lk.get("required_patterns") or [],
            )
            if hits:
                lock_breaches.append({"id": lk["id"], "target": lk.get("target", "other"), "rule": lk.get("rule", ""), "hits": hits})
    for iss in ledger["issues"]:
        st, forb, req = str(iss.get("status") or "open"), iss.get("forbidden_patterns") or [], iss.get("required_patterns") or []
        if st == "wontfix" or (not forb and not req):
            continue
        checked_issues += 1
        if not (hits := _check_patterns_on_text(text, norm_text, forbidden_patterns=forb, required_patterns=req)):
            continue
        entry = {"id": iss["id"], "status": st, "summary": iss.get("summary", ""), "hits": hits}
        if st in _CLOSED_STATUSES:
            regressions.append(entry)
            if update_on_regression:
                _apply_issue_mark(iss, "regressed", note=_clip(hits[0]["pattern"], 120), source="deterministic", now=now, manuscript_sha=manuscript_sha)
                mutated = True
        else:
            open_hits.append(entry)
    if mutated:
        save_ledger_atomic(lpath, ledger)
    checked_claims, claim_breaches = check_claims_deterministic(ledger, text, norm_text)
    clean_reg = not lock_breaches and not regressions and not claim_breaches
    return {
        "ok": clean_reg and not open_hits, "clean_for_regression": clean_reg, "ledger_exists": True, "path": str(lpath),
        "checked_locks": checked_locks, "checked_issues": checked_issues, "checked_claims": checked_claims,
        "lock_breaches": lock_breaches, "regressions": regressions, "claim_breaches": claim_breaches, "open_guard_hits": open_hits,
    }
def _pack_prompt_blocks(title: str, footer: str, sections: Sequence[tuple[str | None, list[tuple[str, str]]]], max_chars: int) -> tuple[str, list[list[str]]]:
    lines, cur_len, picked = [title], len(title) + 1 + len(footer), [[] for _ in sections]
    for s_idx, (hdr, entries) in enumerate(sections):
        if not entries:
            continue
        if hdr is not None:
            if cur_len + len(hdr) + 1 > max_chars:
                continue
            lines.append(hdr)
            cur_len += len(hdr) + 1
        for item_id, ln in entries:
            if cur_len + len(ln) + 1 > max_chars:
                break
            lines.append(ln)
            cur_len += len(ln) + 1
            picked[s_idx].append(item_id)
    lines.append(footer)
    return "\n".join(lines), picked
def select_claims_for_prompt(ledger: dict[str, Any], *, max_claims: int = 30, max_chars: int = 5_000) -> tuple[str, list[str]]:
    claims = [c for c in (ledger.get("claims") or []) if isinstance(c, dict) and c.get("status") != "retracted"][0:max_claims]
    if not claims:
        return "", []
    entries = [
        (
            str(c["id"]),
            f"  - {c['id']} [floor={c.get('grounding', 'G2')} ev={c.get('evidence_ref') or 'unset'} | "
            + (", ".join(f"{k}={v}" for k, v in _norm_qualifiers(c.get("qualifiers")).items() if v) or "none")
            + f"]: {_clip(c.get('proposition'), 160)}",
        )
        for c in claims
    ]
    txt, picked = _pack_prompt_blocks("--- FROZEN CLAIM-EVIDENCE CONTRACTS ---", "--- END FROZEN CLAIMS ---", [(None, entries)], max_chars)
    return txt, picked[0]
format_claims_for_prompt = lambda ledger: select_claims_for_prompt(ledger)[0]
def select_ledger_for_reader_prompt(ledger: dict[str, Any], *, max_locks: int = 30, max_issues: int = 50, max_chars: int = 8_000) -> tuple[str, list[str], list[str]]:
    locks = [lk for lk in (ledger.get("locks") or []) if isinstance(lk, dict) and lk.get("active", True)][0:max_locks]
    issues = [it for it in (ledger.get("issues") or []) if isinstance(it, dict) and it.get("status") in _ACTIVE_AUDIT_STATUSES][0:max_issues]
    claims_blk = format_claims_for_prompt(ledger)
    if not locks and not issues:
        return claims_blk, [], []
    sections = [
        ("ACTIVE AUTHOR LOCKS:", [(str(lk["id"]), f"  - {lk['id']} [{lk.get('target', 'other')}]: {lk.get('rule', '')}") for lk in locks]),
        ("CUMULATIVE ISSUES:", [(str(it["id"]), f"  - {it['id']} [{it.get('status')} {it.get('scope', 'global')}]: {_clip(it.get('summary'), 140)}") for it in issues]),
    ]
    base_txt, (inc_locks, inc_issues) = _pack_prompt_blocks("--- CUMULATIVE ISSUE LEDGER & AUTHOR LOCKS ---", "--- END CUMULATIVE ISSUE LEDGER ---", sections, max_chars)
    return (f"{base_txt}\n\n{claims_blk}" if claims_blk else base_txt), inc_issues, inc_locks
format_ledger_for_reader_prompt = lambda ledger: select_ledger_for_reader_prompt(ledger)[0]
def load_ledger_prompt_context(target: Path) -> tuple[dict[str, Any] | None, str]:
    ledger, _, existed = load_ledger(target)
    return (ledger, format_ledger_for_reader_prompt(ledger)) if existed else (None, "")
def reconcile_claims_with_ledger(target: Path, *, claim_rows: list[dict[str, Any]], main_text: str, audited_claim_ids: Sequence[str] | None = None) -> dict[str, Any]:
    ledger, lpath, existed = load_ledger(target)
    active_claims = [c for c in (ledger.get("claims") or []) if isinstance(c, dict) and c.get("status") != "retracted"]
    det_checked, det_breaches = check_claims_deterministic(ledger, main_text, _norm_ws(main_text))
    det_breach_ids = {b["id"].upper() for b in det_breaches}
    row_by_id = {str(r["claim_id"]).strip().upper(): r for r in claim_rows if isinstance(r, dict) and r.get("claim_id")}
    exp_ids = {str(c).strip().upper() for c in (audited_claim_ids if audited_claim_ids is not None else select_claims_for_prompt(ledger)[1])}
    missing_ids, omitted_ids, drifted_ids, downgrades = [], [], [], []
    for clm in active_claims:
        cid, obs = str(clm["id"]).strip().upper(), row_by_id.get(str(clm["id"]).strip().upper())
        if obs is None:
            (missing_ids if cid in exp_ids else omitted_ids).append(str(clm["id"]))
            if cid not in exp_ids and cid in det_breach_ids:
                drifted_ids.append(str(clm["id"]))
            continue
        obs_v, floor_g, obs_g = str(obs.get("verdict") or "").strip().lower(), _norm_grounding(clm.get("grounding"), "G2"), _norm_grounding(obs.get("grounding"), "G0")
        dropped_g = GROUNDING_RANK[obs_g] < GROUNDING_RANK[floor_g]
        if dropped_g:
            downgrades.append({"id": str(clm["id"]), "floor": floor_g, "observed": obs_g})
        if obs_v in ("qualifier_drifted", "unsupported", "partial_evidence") or dropped_g or cid in det_breach_ids:
            drifted_ids.append(str(clm["id"]))
    unsupported = [
        {
            "claim_id": str(r.get("claim_id") or "?"), "location": str(r.get("location") or "?"),
            "verdict": str(r.get("verdict") or ""), "grounding": str(r.get("grounding") or "G0"), "proposition": _clip(r.get("proposition"), 140),
        }
        for r in claim_rows
        if isinstance(r, dict) and (str(r.get("verdict") or "").lower() in ("unsupported", "qualifier_drifted") or _norm_grounding(r.get("grounding"), "G0") == "G0")
    ]
    complete = not missing_ids
    return {
        "ok": complete and not drifted_ids and not det_breaches, "complete": complete, "ledger_exists": existed, "ledger_path": str(lpath),
        "audited_claims": len(active_claims) - len(omitted_ids), "total_active_claims": len(active_claims), "omitted_claim_ids": omitted_ids,
        "det_checked_claims": det_checked, "det_claim_breaches": det_breaches, "missing_claim_ids": missing_ids,
        "drifted_claim_ids": drifted_ids, "grounding_downgrades": downgrades, "unsupported_claims": unsupported,
    }
