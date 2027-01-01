"""Monotonic cumulative issue ledger, author locks, Freeze-the-Claim & prior-art dossier (`rds.doc.ledger`).

Unifies `rds_issue_ledger.py`, `rds_issue_reconcile.py`, and claims/voice/prior-art/ingest logic from
`rds_paper_claims.py` without circular imports. Uses `rds.kernel.fs`, `rds.kernel.workspace`,
`rds.doc.tex_parse`, and `rds.memory.frontier`.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Sequence

from rds.doc import tex_parse
from rds.kernel import fs as _fs
from rds.kernel import workspace as _ws
import importlib as _importlib

def _frontier_mod():
    return _importlib.import_module('rds.memory.frontier')

SCHEMA_VERSION = "rds-issue-ledger/v1"
ISSUE_STATUSES = frozenset({"open", "fixed_unverified", "verified_closed", "regressed", "wontfix"})
ISSUE_KINDS = frozenset({"setup", "bridge", "register", "framing", "coherence", "proportion", "patch_scar", "exhibit", "tone", "fact", "other"})
ISSUE_SOURCES = frozenset({"human", "reader", "review", "advisor", "deterministic"})
LOCK_TARGETS = frozenset({"title", "figure", "framing", "scope", "terminology", "other"})
LEDGER_VERDICTS = frozenset({"still_open", "fixed", "regressed", "holds"})
LOCK_VERDICTS = frozenset({"holds", "violated"})
_ACTIVE_AUDIT_STATUSES = frozenset({"open", "fixed_unverified", "verified_closed", "regressed"})
_CLOSED_STATUSES = frozenset({"verified_closed", "fixed_unverified"})
_MAX_LEDGER_BYTES = 1024 * 1024
_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)

GROUNDING_ORDER = ("G0", "G1", "G2", "G3", "G4")
GROUNDING_RANK = {g: i for i, g in enumerate(GROUNDING_ORDER)}
CLAIM_STATUSES = frozenset({"active", "amended", "retracted"})
CLAIM_VERDICTS = frozenset({"supported", "qualifier_drifted", "partial_evidence", "unsupported"})
OUTLINE_FLAGS = frozenset({"ok", "missing_bridge", "redundant", "misplaced", "multi_job"})
EVIDENCE_KINDS = frozenset({"table", "figure", "theorem", "experiment", "citation", "ablation", "other"})
MAX_VOICE_ANCHORS = 6
_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "over", "under", "using", "based",
    "method", "model", "models", "paper", "approach", "learning", "neural", "network", "networks",
    "data", "results", "show", "shows", "across", "without", "towards", "via", "our", "are", "was",
})
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
_TITLE_RE = re.compile(r"\\title(?:\[[^\]]*\])?\{([^}]{4,240})\}", re.S)

FORMATIVE_REVIEW_CLAUSE = (
    "AAAI-26 NO-SCORE FORMATIVE DIAGNOSTIC MODE (ANTI-PAPER-LAUNDERING):\n"
    "- Do NOT output numerical acceptance scores or 1-6 ratings (`score_6: null`, `subscores: {}`). "
    "Evaluate strictly via claim-evidence coverage, qualifier preservation, prior-art contrast, and concrete Major/Minor blockers.\n"
    "- ANTI-LAUNDERING RULE: Fluent, polished prose NEVER compensates for missing controls, unverified constants, "
    "broken causal bridges, or dropped scope qualifiers. Check every central claim against its cited table/proof.\n"
    "- Emit `claim_evidence_matrix`: list EVERY load-bearing claim from Abstract/Intro/Method/Experiments/Conclusion "
    "with `{claim_id, location, proposition, qualifiers, evidence_ref, grounding (G0-G4), verdict "
    "(supported|qualifier_drifted|partial_evidence|unsupported), note}`.\n"
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_ws(text: str) -> str:
    return " ".join((text or "").split())


def _slug_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")[:64]


def _check_no_symlink(path: Path) -> None:
    if _fs.is_reparse_or_link(path):
        raise ValueError(f"Refusing symlink ledger path: {path}")
    if path.parent.exists() and _fs.is_reparse_or_link(path.parent):
        raise ValueError(f"Refusing symlink ledger directory: {path.parent}")


def _empty_ledger() -> dict[str, Any]:
    now = _utc_now()
    return {"schema": SCHEMA_VERSION, "created_at": now, "updated_at": now, "locks": [], "issues": [], "claims": [], "voice_anchors": []}


def _validate_patterns(patterns: Sequence[str]) -> list[str]:
    clean: list[str] = []
    for raw in patterns:
        pat = str(raw or "").strip()
        if not pat:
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
    hi = max((int(m.group(1)) for it in items if (m := pat.match(str(it.get("id") or "").strip()))), default=0)
    return f"{prefix}-{hi + 1:03d}"


def _norm_grounding(raw: Any, default: str = "G2") -> str:
    s = str(raw or "").strip().upper()
    return s if s in GROUNDING_RANK else default


def _norm_qualifiers(raw: Any) -> dict[str, str]:
    d = raw if isinstance(raw, dict) else {}
    return {
        "scope": str(d.get("scope") or "").strip(),
        "quantity": str(d.get("quantity") or "").strip(),
        "comparison_baseline": str(d.get("comparison_baseline") or d.get("baseline") or "").strip(),
        "condition": str(d.get("condition") or "").strip(),
    }


def resolve_ledger_path(target: Path | None = None, *, for_write: bool = False) -> Path:
    if target is not None:
        resolved = target.expanduser().resolve()
        pdir = resolved if resolved.is_dir() else resolved.parent
    else:
        ws = _ws.discover_workspace()
        pdir = Path(ws["paper_dir"] or ws["project_root"]).resolve()
    ws = _ws.discover_workspace(pdir)
    proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else pdir
    local_p, proj_p = pdir / ".rds" / "issue_ledger.json", proj / ".rds" / "issue_ledger.json"
    if local_p.exists() or local_p.is_symlink():
        return local_p
    if proj_p.exists() or proj_p.is_symlink():
        return proj_p
    return local_p


def load_ledger(target: Path | None = None) -> tuple[dict[str, Any], Path, bool]:
    """Load issue ledger fail-closed: empty scaffold if absent, ValueError if corrupt or symlink."""
    lpath = resolve_ledger_path(target, for_write=False)
    _check_no_symlink(lpath)
    if not lpath.exists():
        return _empty_ledger(), lpath, False
    if not lpath.is_file() or lpath.stat().st_size > _MAX_LEDGER_BYTES:
        raise ValueError(f"Issue ledger invalid or exceeds {_MAX_LEDGER_BYTES} bytes: {lpath}")
    try:
        obj = json.loads(lpath.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Corrupt issue ledger JSON at {lpath}: {exc}") from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("issues"), list) or not isinstance(obj.get("locks"), list):
        raise ValueError(f"Malformed issue ledger schema at {lpath}: expected dict with `issues` and `locks` lists")
    obj.setdefault("schema", SCHEMA_VERSION)
    obj.setdefault("claims", [])
    obj.setdefault("voice_anchors", [])
    return obj, lpath, True


def save_ledger_atomic(path: Path, ledger: dict[str, Any]) -> Path:
    _check_no_symlink(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink(path)
    ledger["schema"] = SCHEMA_VERSION
    ledger["updated_at"] = _utc_now()
    _fs.atomic_write_json(path, ledger)
    return path


def _upsert_family_issue(
    ledger: dict[str, Any], *, family_key: str, kind: str, scope: str, summary: str,
    source: str, manuscript_sha: str, now: str, rule: str = "",
    forb: list[str] | tuple[str, ...] = (), req: list[str] | tuple[str, ...] = (),
) -> tuple[dict[str, Any], bool, bool]:
    """Upsert issue by `family_key`; returns `(issue_item, created, regressed_existing)`."""
    fkey = _slug_key(family_key)
    for existing in ledger["issues"]:
        if fkey and _slug_key(str(existing.get("family_key") or "")) == fkey and existing.get("status") != "wontfix":
            existing["updated_at"] = now
            if manuscript_sha:
                existing["last_seen_sha"] = manuscript_sha
            if rule and not existing.get("rule"):
                existing["rule"] = rule.strip()
            existing["forbidden_patterns"] = _validate_patterns(list(existing.get("forbidden_patterns") or []) + list(forb))
            existing["required_patterns"] = _validate_patterns(list(existing.get("required_patterns") or []) + list(req))
            if existing.get("status") in _CLOSED_STATUSES:
                existing["status"] = "regressed"
                existing["recurrence_count"] = int(existing.get("recurrence_count") or 0) + 1
                existing.setdefault("history", []).append({"at": now, "status": "regressed", "source": source, "note": summary[:180]})
                return existing, False, True
            return existing, False, False
    item: dict[str, Any] = {
        "id": _next_id(ledger["issues"], "ISS"),
        "family_key": fkey, "source": source if source in ISSUE_SOURCES else "human",
        "kind": kind if kind in ISSUE_KINDS else "other",
        "scope": str(scope or "global").strip() or "global",
        "summary": summary[:220], "rule": str(rule or "").strip(),
        "status": "open", "recurrence_count": 0,
        "forbidden_patterns": _validate_patterns(forb), "required_patterns": _validate_patterns(req),
        "first_seen_sha": manuscript_sha, "last_seen_sha": manuscript_sha,
        "created_at": now, "updated_at": now,
        "history": [{"at": now, "status": "open", "source": source, "note": summary[:180]}],
    }
    ledger["issues"].append(item)
    return item, True, False


def _apply_claim_amendment(hit: dict[str, Any], updates: dict[str, Any], reason: str, now: str) -> None:
    diff: dict[str, dict[str, str]] = {}
    new_prop = updates.get("proposition") or updates.get("prop")
    if new_prop is not None and str(new_prop).strip() and str(new_prop).strip() != hit.get("proposition"):
        diff["proposition"] = {"old": str(hit.get("proposition") or ""), "new": str(new_prop).strip()}
        hit["proposition"] = str(new_prop).strip()
    quals = _norm_qualifiers(hit.get("qualifiers"))
    for k, alias in (("scope", "scope"), ("quantity", "quantity"), ("comparison_baseline", "baseline"), ("condition", "condition")):
        val = updates.get(k) if k in updates else updates.get(alias)
        if val is not None and str(val).strip() != quals.get(k, ""):
            diff[f"qualifiers.{k}"] = {"old": quals.get(k, ""), "new": str(val).strip()}
            quals[k] = str(val).strip()
    hit["qualifiers"] = quals
    ev_new = updates.get("evidence_ref") if "evidence_ref" in updates else updates.get("evidence")
    if ev_new is not None and str(ev_new).strip() != str(hit.get("evidence_ref") or ""):
        diff["evidence_ref"] = {"old": str(hit.get("evidence_ref") or ""), "new": str(ev_new).strip()}
        hit["evidence_ref"] = str(ev_new).strip()
    if updates.get("grounding") is not None:
        g_lvl = str(updates["grounding"]).strip().upper()
        if g_lvl not in GROUNDING_RANK:
            raise ValueError(f"Invalid grounding level {g_lvl!r}; expected one of {GROUNDING_ORDER}")
        if g_lvl != hit.get("grounding"):
            diff["grounding"], hit["grounding"] = {"old": str(hit.get("grounding") or "G0"), "new": g_lvl}, g_lvl
    if updates.get("status") is not None:
        st = str(updates["status"]).strip().lower()
        if st not in CLAIM_STATUSES:
            raise ValueError(f"Invalid claim status {st!r}; expected one of {sorted(CLAIM_STATUSES)}")
        if st != hit.get("status"):
            diff["status"], hit["status"] = {"old": str(hit.get("status") or "active"), "new": st}, st
    elif diff and hit.get("status") == "active":
        hit["status"] = "amended"
    hit["updated_at"] = now
    hit.setdefault("amendments", []).append({"at": now, "reason": reason[:200], "diff": diff})


def _apply_issue_mark(hit: dict[str, Any], status: str, *, note: str, source: str, now: str, manuscript_sha: str = "") -> None:
    prev = str(hit.get("status") or "open")
    hit["status"], hit["updated_at"] = status, now
    if manuscript_sha:
        hit["last_seen_sha"] = manuscript_sha
    if status == "regressed" and prev != "regressed":
        hit["recurrence_count"] = int(hit.get("recurrence_count") or 0) + 1
    hit.setdefault("history", []).append({"at": now, "from": prev, "status": status, "source": source, "note": str(note or "").strip()[:180]})


def add_issue(
    target: Path | None, *, summary: str, kind: str = "other", scope: str = "global",
    source: str = "human", rule: str = "", family_key: str = "",
    forbidden_patterns: Sequence[str] = (), required_patterns: Sequence[str] = (), manuscript_sha: str = "",
) -> dict[str, Any]:
    clean_summary = str(summary or "").strip()
    if not clean_summary:
        raise ValueError("Issue summary must not be empty")
    ledger, lpath, _ = load_ledger(target)
    item, created, _ = _upsert_family_issue(
        ledger, family_key=family_key, kind=str(kind or "other").strip().lower(), scope=scope,
        summary=clean_summary, source=str(source or "human").strip().lower(), manuscript_sha=manuscript_sha,
        now=_utc_now(), rule=rule, forb=forbidden_patterns, req=required_patterns,
    )
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": created, "path": str(lpath), "issue": item}


def add_lock(
    target: Path | None, *, target_kind: str = "other", rule: str, exact: str = "",
    forbidden_patterns: Sequence[str] = (), required_patterns: Sequence[str] = (), source: str = "human",
) -> dict[str, Any]:
    clean_rule = str(rule or "").strip()
    t_kind = str(target_kind or "other").strip().lower()
    if not clean_rule or t_kind not in LOCK_TARGETS:
        raise ValueError(f"Lock requires non-empty rule and target in {sorted(LOCK_TARGETS)}")
    ledger, lpath, _ = load_ledger(target)
    now = _utc_now()
    lock = {
        "id": _next_id(ledger["locks"], "LOCK"), "target": t_kind, "rule": clean_rule, "exact": str(exact or "").strip(),
        "forbidden_patterns": _validate_patterns(forbidden_patterns), "required_patterns": _validate_patterns(required_patterns),
        "source": str(source or "human").strip().lower(), "active": True, "created_at": now, "updated_at": now,
        "history": [{"at": now, "event": "locked", "note": clean_rule[:180]}],
    }
    ledger["locks"].append(lock)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "lock": lock}


def mark_issue(target: Path | None, issue_id: str, status: str, *, note: str = "", source: str = "human", manuscript_sha: str = "") -> dict[str, Any]:
    eff_st = str(status or "").strip().lower()
    if eff_st not in ISSUE_STATUSES:
        raise ValueError(f"Invalid status {status!r}; expected one of {sorted(ISSUE_STATUSES)}")
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        raise ValueError(f"No issue ledger found at {lpath}")
    hit = next((it for it in ledger["issues"] if str(it.get("id") or "").upper() == str(issue_id or "").strip().upper()), None)
    if hit is None:
        raise ValueError(f"Unknown issue ID {issue_id!r} in {lpath}")
    _apply_issue_mark(hit, eff_st, note=note, source=source, now=_utc_now(), manuscript_sha=manuscript_sha)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "issue": hit}


def unlock_lock(target: Path | None, lock_id: str, *, reason: str = "") -> dict[str, Any]:
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        raise ValueError(f"No issue ledger found at {lpath}")
    hit = next((lk for lk in ledger["locks"] if str(lk.get("id") or "").upper() == str(lock_id or "").strip().upper()), None)
    if hit is None:
        raise ValueError(f"Unknown lock ID {lock_id!r} in {lpath}")
    now = _utc_now()
    hit["active"], hit["updated_at"] = False, now
    hit.setdefault("history", []).append({"at": now, "event": "unlocked", "note": str(reason or "").strip()[:180]})
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "lock": hit}


def add_claim(
    target: Path | None, *, proposition: str, scope: str = "", quantity: str = "",
    comparison_baseline: str = "", condition: str = "", evidence_ref: str = "",
    evidence_kind: str = "experiment", grounding: str = "G2", required_patterns: Sequence[str] = (),
) -> dict[str, Any]:
    prop, g_lvl = str(proposition or "").strip(), str(grounding or "G2").strip().upper()
    if not prop or g_lvl not in GROUNDING_RANK:
        raise ValueError(f"Claim requires non-empty proposition and grounding in {GROUNDING_ORDER}")
    ledger, lpath, _ = load_ledger(target)
    claims = ledger.setdefault("claims", [])
    now = _utc_now()
    item = {
        "id": _next_id(claims, "CLM"), "proposition": prop,
        "qualifiers": _norm_qualifiers({"scope": scope, "quantity": quantity, "comparison_baseline": comparison_baseline, "condition": condition}),
        "evidence_ref": str(evidence_ref or "").strip(),
        "evidence_kind": ek if (ek := str(evidence_kind or "experiment").strip().lower()) in EVIDENCE_KINDS else "other",
        "grounding": g_lvl, "required_patterns": _validate_patterns(required_patterns),
        "status": "active", "created_at": now, "updated_at": now, "amendments": [],
    }
    claims.append(item)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "claim": item}


def amend_claim(target: Path | None, claim_id: str, *, reason: str, **updates: Any) -> dict[str, Any]:
    why = str(reason or "").strip()
    if not why:
        raise ValueError("Claim amendment requires a non-empty --reason")
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        raise ValueError(f"No issue ledger found at {lpath}")
    hit = next((c for c in ledger.setdefault("claims", []) if str(c.get("id") or "").upper() == str(claim_id or "").strip().upper()), None)
    if hit is None:
        raise ValueError(f"Unknown claim ID {claim_id!r} in {lpath}")
    _apply_claim_amendment(hit, updates, why, _utc_now())
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "claim": hit}


def add_voice_anchor(target: Path | None, *, before: str, after: str, note: str = "", scope: str = "global") -> dict[str, Any]:
    b_txt, a_txt = str(before or "").strip(), str(after or "").strip()
    if not b_txt or not a_txt:
        raise ValueError("Voice anchor requires both non-empty --before and --after text")
    ledger, lpath, _ = load_ledger(target)
    anchors = ledger.setdefault("voice_anchors", [])
    item = {
        "id": _next_id(anchors, "VA"), "scope": str(scope or "global").strip() or "global",
        "before": b_txt[:360], "after": a_txt[:360],
        "note": str(note or "").strip()[:180], "created_at": _utc_now(),
    }
    anchors.append(item)
    ledger["voice_anchors"] = anchors[-MAX_VOICE_ANCHORS:]
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "voice_anchor": item}


def ingest_batch(target: Path | None, payload: Any) -> dict[str, Any]:
    """Atomically ingest a single-shot AI turn batch (locks/issues/claims/amendments/voice_anchors/marks)."""
    if not isinstance(payload, dict):
        raise ValueError("Ingest payload must be a JSON object")
    sections = ("locks", "issues", "claims", "amendments", "voice_anchors", "marks")
    if unknown := sorted(set(payload.keys()) - set(sections)):
        raise ValueError(f"Unknown ingest key(s): {', '.join(unknown)}")
    for k in sections:
        if k in payload and not isinstance(payload[k], list):
            raise ValueError(f"Ingest field `{k}` must be a list")
    if not any(payload.get(k) for k in sections):
        raise ValueError("Ingest payload contains no entries")
    orig, lpath, _ = load_ledger(target)
    ledger = copy.deepcopy(orig)
    for k in ("locks", "issues", "claims", "voice_anchors"):
        ledger.setdefault(k, [])
    now = _utc_now()
    added: dict[str, list[str]] = {"locks": [], "issues": [], "claims": [], "voice_anchors": []}
    updated: dict[str, list[str]] = {"issues": [], "amendments": [], "marks": []}
    skipped = 0

    for raw in payload.get("locks") or []:
        if not isinstance(raw, dict):
            raise ValueError("Each lock entry must be a JSON object")
        rule = str(raw.get("rule") or "").strip()
        exact = str(raw.get("exact") or "").strip()
        tk = str(raw.get("target") or "other").strip().lower()
        if not rule or tk not in LOCK_TARGETS:
            raise ValueError(f"Lock requires non-empty `rule` and valid `target` (got {tk!r})")
        dup_lk = any(
            lk.get("active", True) and lk.get("target") == tk
            and _norm_ws(str(lk.get("rule") or "")) == _norm_ws(rule)
            and _norm_ws(str(lk.get("exact") or "")) == _norm_ws(exact)
            for lk in ledger["locks"]
        )
        if dup_lk:
            skipped += 1; continue
        lid = _next_id(ledger["locks"], "LOCK")
        ledger["locks"].append({
            "id": lid, "target": tk, "rule": rule, "exact": exact,
            "forbidden_patterns": _validate_patterns(raw.get("forbidden_patterns") or raw.get("forbid") or []),
            "required_patterns": _validate_patterns(raw.get("required_patterns") or raw.get("require") or []),
            "source": str(raw.get("source") or "human").strip().lower(), "active": True,
            "created_at": now, "updated_at": now, "history": [{"at": now, "event": "locked", "note": rule[:180]}],
        })
        added["locks"].append(lid)

    for raw in payload.get("issues") or []:
        if not isinstance(raw, dict) or not (summary := str(raw.get("summary") or "").strip()):
            raise ValueError("Each issue entry must be an object with non-empty `summary`")
        fkey = str(raw.get("family_key") or raw.get("family") or "")
        if not _slug_key(fkey) and any(_norm_ws(str(e.get("summary") or "")).lower() == _norm_ws(summary).lower() and e.get("status") != "wontfix" for e in ledger["issues"]):
            skipped += 1
            continue
        item, created, _ = _upsert_family_issue(
            ledger, family_key=fkey, kind=str(raw.get("kind") or "other").strip().lower(),
            scope=str(raw.get("scope") or "global"), summary=summary, source=str(raw.get("source") or "human").strip().lower(),
            manuscript_sha="", now=now, rule=str(raw.get("rule") or ""),
            forb=raw.get("forbidden_patterns") or raw.get("forbid") or [], req=raw.get("required_patterns") or raw.get("require") or [],
        )
        (added["issues"] if created else updated["issues"]).append(str(item["id"]))

    for raw in payload.get("claims") or []:
        if not isinstance(raw, dict):
            raise ValueError("Each claim entry must be a JSON object")
        prop, g_lvl = str(raw.get("proposition") or raw.get("prop") or "").strip(), str(raw.get("grounding") or "G2").strip().upper()
        if not prop or g_lvl not in GROUNDING_RANK:
            raise ValueError(f"Claim requires non-empty `proposition` and valid `grounding` (got {g_lvl!r})")
        if any(c.get("status") != "retracted" and _norm_ws(str(c.get("proposition") or "")).lower() == _norm_ws(prop).lower() for c in ledger["claims"]):
            skipped += 1
            continue
        q_in = raw.get("qualifiers") if isinstance(raw.get("qualifiers"), dict) else raw
        cid = _next_id(ledger["claims"], "CLM")
        ledger["claims"].append({
            "id": cid, "proposition": prop, "qualifiers": _norm_qualifiers(q_in),
            "evidence_ref": str(raw.get("evidence_ref") or raw.get("evidence") or "").strip(),
            "evidence_kind": ek if (ek := str(raw.get("evidence_kind") or "experiment").strip().lower()) in EVIDENCE_KINDS else "other",
            "grounding": g_lvl, "required_patterns": _validate_patterns(raw.get("required_patterns") or raw.get("require") or []),
            "status": "active", "created_at": now, "updated_at": now, "amendments": [],
        })
        added["claims"].append(cid)

    for raw in payload.get("amendments") or []:
        if not isinstance(raw, dict) or not (cid := str(raw.get("id") or "").strip().upper()) or not (why := str(raw.get("reason") or "").strip()):
            raise ValueError("Amendment entry requires object with non-empty `id` and `reason`")
        hit = next((c for c in ledger["claims"] if str(c.get("id") or "").upper() == cid), None)
        if hit is None:
            raise ValueError(f"Unknown claim ID {cid!r} in amendments")
        _apply_claim_amendment(hit, raw, why, now)
        updated["amendments"].append(str(hit["id"]))

    for raw in payload.get("voice_anchors") or []:
        if not isinstance(raw, dict) or not (b_txt := str(raw.get("before") or "").strip()) or not (a_txt := str(raw.get("after") or "").strip()):
            raise ValueError("Voice anchor requires object with non-empty `before` and `after`")
        if any(_norm_ws(str(v.get("before") or "")) == _norm_ws(b_txt) and _norm_ws(str(v.get("after") or "")) == _norm_ws(a_txt) for v in ledger["voice_anchors"]):
            skipped += 1
            continue
        vid = _next_id(ledger["voice_anchors"], "VA")
        ledger["voice_anchors"].append({
            "id": vid, "scope": str(raw.get("scope") or "global").strip() or "global",
            "before": b_txt[:360], "after": a_txt[:360],
            "note": str(raw.get("note") or "").strip()[:180], "created_at": now,
        })
        added["voice_anchors"].append(vid)
    ledger["voice_anchors"] = ledger["voice_anchors"][-MAX_VOICE_ANCHORS:]

    for raw in payload.get("marks") or []:
        if not isinstance(raw, dict) or (st := str(raw.get("status") or "").strip().lower()) not in ISSUE_STATUSES:
            raise ValueError("Mark entry requires valid `id` and `status`")
        iid = str(raw.get("id") or "").strip().upper()
        hit = next((it for it in ledger["issues"] if str(it.get("id") or "").upper() == iid), None)
        if hit is None:
            raise ValueError(f"Unknown issue ID {iid!r} in marks")
        _apply_issue_mark(hit, st, note=str(raw.get("note") or ""), source="human", now=now)
        updated["marks"].append(str(hit["id"]))

    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "added": added, "updated": updated, "skipped_duplicates": skipped}


def extract_main_manuscript_text(target: Path | None = None, *, include_appendix: bool = False) -> str:
    if target is not None:
        resolved = target.expanduser().resolve()
    else:
        ws = _ws.discover_workspace()
        resolved = Path(ws["main_tex"] or ws["paper_dir"] or ws["project_root"]).resolve()
    if resolved.is_file():
        if resolved.suffix.lower() == ".tex":
            text = tex_parse.expand_tex_inputs(resolved, strip_comments=True, mask_macros=True, strip_comment_envs=True, max_depth=8)
        else:
            text = resolved.read_text(encoding="utf-8-sig", errors="replace")
    else:
        root_tex = tex_parse.resolve_main_tex(resolved, require_doc_root=True)
        if root_tex is not None:
            text = tex_parse.expand_tex_inputs(root_tex, strip_comments=True, mask_macros=True, strip_comment_envs=True, max_depth=8)
        else:
            tex_files = sorted(
                p for p in resolved.rglob("*.tex")
                if not (tex_parse.EXCLUDED_TEX_DIRS & set(p.relative_to(resolved).parts[:-1]))
                and not tex_parse.is_zh_tex(p.relative_to(resolved))
            )
            text = "\n\n".join(tex_parse.expand_tex_inputs(p, strip_comments=True, mask_macros=True, strip_comment_envs=True, max_depth=8) for p in tex_files)
    if not include_appendix and (m := _APP_CUT_RE.search(text)) and m.start() > 400:
        text = text[: m.start()]
    return text.strip()


def _check_patterns_on_text(text: str, norm_text: str, *, exact: str = "", forbidden_patterns: Sequence[str] = (), required_patterns: Sequence[str] = ()) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    if exact and _norm_ws(exact) not in norm_text:
        hits.append({"check": "exact_missing", "pattern": exact, "match": ""})
    hits.extend({"check": "forbidden_hit", "pattern": p, "match": m.group(0)[:120]} for p in forbidden_patterns if (m := re.search(p, text, re.I | re.M)))
    hits.extend({"check": "required_missing", "pattern": p, "match": ""} for p in required_patterns if not re.search(p, text, re.I | re.M))
    return hits


def check_claims_deterministic(ledger: dict[str, Any], text: str, norm_text: str) -> tuple[int, list[dict[str, Any]]]:
    checked, breaches = 0, []
    for clm in ledger.get("claims") or []:
        if not isinstance(clm, dict) or clm.get("status") == "retracted" or not (req := clm.get("required_patterns") or []):
            continue
        checked += 1
        if hits := _check_patterns_on_text(text, norm_text, required_patterns=req):
            breaches.append({"id": str(clm.get("id") or "?"), "proposition": str(clm.get("proposition") or "")[:140], "hits": hits})
    return checked, breaches


def check_ledger_deterministic(
    target: Path | None = None, *, main_text: str | None = None, include_appendix: bool = False,
    update_on_regression: bool = False, manuscript_sha: str = "",
) -> dict[str, Any]:
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        return {
            "ok": True, "clean_for_regression": True, "ledger_exists": False, "path": str(lpath),
            "checked_locks": 0, "checked_issues": 0, "checked_claims": 0,
            "lock_breaches": [], "regressions": [], "claim_breaches": [], "open_guard_hits": [],
        }
    text = extract_main_manuscript_text(target, include_appendix=include_appendix) if main_text is None else main_text
    norm_text, now, mutated = _norm_ws(text), _utc_now(), False
    lock_breaches, regressions, open_hits = [], [], []
    checked_locks = checked_issues = 0
    for lk in ledger["locks"]:
        if not lk.get("active", True):
            continue
        checked_locks += 1
        hits = _check_patterns_on_text(
            text, norm_text, exact=str(lk.get("exact") or ""),
            forbidden_patterns=lk.get("forbidden_patterns") or [],
            required_patterns=lk.get("required_patterns") or [],
        )
        if hits:
            lock_breaches.append({"id": lk["id"], "target": lk.get("target", "other"), "rule": lk.get("rule", ""), "hits": hits})
    for iss in ledger["issues"]:
        st = str(iss.get("status") or "open")
        forb, req = iss.get("forbidden_patterns") or [], iss.get("required_patterns") or []
        if st == "wontfix" or (not forb and not req):
            continue
        checked_issues += 1
        if not (hits := _check_patterns_on_text(text, norm_text, forbidden_patterns=forb, required_patterns=req)):
            continue
        entry = {"id": iss["id"], "status": st, "summary": iss.get("summary", ""), "hits": hits}
        if st in _CLOSED_STATUSES:
            regressions.append(entry)
            if update_on_regression:
                _apply_issue_mark(iss, "regressed", note=hits[0]["pattern"][:120], source="deterministic", now=now, manuscript_sha=manuscript_sha)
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


def format_claims_and_voice_for_brief(ledger: dict[str, Any]) -> str:
    claims = [c for c in (ledger.get("claims") or []) if isinstance(c, dict) and c.get("status") != "retracted"]
    anchors = [v for v in (ledger.get("voice_anchors") or []) if isinstance(v, dict)]
    lines: list[str] = []
    if claims:
        lines.append(f"### Frozen Claim-Evidence Contracts ({len(claims)} — DO NOT DRIFT QUALIFIERS OR DROP GROUNDING)")
        for c in claims[:20]:
            q_parts = [f"{k}={v}" for k, v in _norm_qualifiers(c.get("qualifiers")).items() if v]
            q_s = (' | Qualifiers: ' + ', '.join(q_parts)) if q_parts else ''
            lines.append(f"- **{c['id']}**: {c.get('proposition', '')}{q_s} | Evidence: {c.get('evidence_ref') or 'unset'} [{c.get('grounding', 'G2')}]")
    if anchors:
        lines.append(f"### Author Voice & Framing Anchors ({len(anchors)} — EMULATE THIS REGISTER)")
        for v in anchors[-MAX_VOICE_ANCHORS:]:
            v_note = f" ({v['note']})" if v.get("note") else ""
            lines.extend([
                f"- **{v['id']}** [{v.get('scope', 'global')}]{v_note}:",
                f'  - Avoid : "{v.get("before", "")}"',
                f'  - Prefer: "{v.get("after", "")}"',
            ])
    return "\n".join(lines) + ("\n" if lines else "")


def format_ledger_for_brief(ledger: dict[str, Any]) -> str:
    active_locks = [lk for lk in (ledger.get("locks") or []) if isinstance(lk, dict) and lk.get("active", True)]
    issues = [it for it in (ledger.get("issues") or []) if isinstance(it, dict) and it.get("status") != "wontfix"]
    extra_md = format_claims_and_voice_for_brief(ledger).rstrip()
    if not active_locks and not issues and not extra_md:
        return ""
    open_reg = sorted(
        [it for it in issues if it.get("status") in ("regressed", "open")],
        key=lambda x: (0 if x.get("status") == "regressed" else 1, -int(x.get("recurrence_count") or 0), str(x.get("id") or "")),
    )
    closed = [it for it in issues if it.get("status") in _CLOSED_STATUSES]
    lines = ["## Cumulative Anti-Regression Ledger (Target ALL Items in One Pass)"]
    if active_locks:
        lines.append("### Immutable Author Locks (NEVER VIOLATE)")
        for lk in active_locks[:20]:
            ex = f' | exact="{str(lk["exact"])[:80]}"' if lk.get("exact") else ""
            lines.append(f"- **{lk['id']}** [{lk.get('target', 'other')}]: {lk.get('rule', '')}{ex}")
    if open_reg:
        lines.append(f"### Open & Regressed Issues ({len(open_reg)} — FIX ALL IN THIS PASS)")
        for it in open_reg[:30]:
            st_lbl = f"REGRESSED x{int(it.get('recurrence_count') or 0)}" if it.get("status") == "regressed" else "OPEN"
            rl = f" | Rule: {it['rule']}" if it.get("rule") else ""
            lines.append(f"- **{it['id']}** [{st_lbl} | {it.get('scope', 'global')} | {it.get('kind', 'other')}]: {it.get('summary', '')}{rl}")
    if closed:
        lines.append(f"### Verified-Closed Invariants ({len(closed)} — DO NOT REGRESS)")
        for it in closed[:25]:
            kp = f" | Keep: {it['rule']}" if it.get("rule") else ""
            lines.append(f"- **{it['id']}** [CLOSED | {it.get('scope', 'global')}]: {it.get('summary', '')}{kp}")
    if extra_md:
        lines.append(extra_md)
    return "\n".join(lines) + "\n"


def select_claims_for_prompt(ledger: dict[str, Any], *, max_claims: int = 30, max_chars: int = 5_000) -> tuple[str, list[str]]:
    claims = [c for c in (ledger.get("claims") or []) if isinstance(c, dict) and c.get("status") != "retracted"]
    if not claims:
        return "", []
    lines = [
        "--- FROZEN CLAIM-EVIDENCE CONTRACTS (CHECK EVERY ID FOR VERIFICATION-TARGET DRIFT) ---",
        "Verify EVERY active `CLM-NNN` below in `claim_evidence_matrix`. Flag `qualifier_drifted` if any "
        "scope/quantity/baseline/condition qualifier was silently dropped or weakened, or if evidence grounding "
        "fell below the recorded floor (`G0 < G1 < G2 < G3 < G4`).",
    ]
    footer, cur_len, included = "--- END FROZEN CLAIMS ---", 0, []
    cur_len = sum(len(x) + 1 for x in lines) + len(footer)
    for c in claims[:max_claims]:
        q_s = ", ".join(f"{k}={v}" for k, v in _norm_qualifiers(c.get("qualifiers")).items() if v) or "none"
        ln = f"  - {c['id']} [floor={c.get('grounding', 'G2')} ev={c.get('evidence_ref') or 'unset'} | qualifiers: {q_s}]: {str(c.get('proposition') or '')[:160]}"
        if cur_len + len(ln) + 1 > max_chars:
            break
        lines.append(ln)
        cur_len += len(ln) + 1
        included.append(str(c["id"]))
    lines.append(footer)
    return "\n".join(lines), included


def format_claims_for_prompt(ledger: dict[str, Any]) -> str:
    return select_claims_for_prompt(ledger)[0]


def select_ledger_for_reader_prompt(ledger: dict[str, Any], *, max_locks: int = 30, max_issues: int = 50, max_chars: int = 8_000) -> tuple[str, list[str], list[str]]:
    active_locks = [lk for lk in (ledger.get("locks") or []) if isinstance(lk, dict) and lk.get("active", True)]
    audit_issues = [it for it in (ledger.get("issues") or []) if isinstance(it, dict) and it.get("status") in _ACTIVE_AUDIT_STATUSES]
    claims_blk = format_claims_for_prompt(ledger)
    if not active_locks and not audit_issues:
        return claims_blk, [], []
    lines = [
        "--- CUMULATIVE ISSUE LEDGER & AUTHOR LOCKS (MANDATORY FULL-LEDGER AUDIT) ---",
        "You MUST return `ledger_verdicts` covering EVERY issue ID listed below (no omissions!) and "
        "`lock_verdicts` covering EVERY lock ID listed below. For `verified_closed`/`fixed_unverified` issues, "
        "use `holds` if still fixed or `regressed` if the defect returned. For `open`/`regressed` issues, use `fixed` or `still_open`.",
        'Required extra JSON keys: `"ledger_verdicts": [{"id": "ISS-001", "verdict": "still_open|fixed|regressed|holds", '
        '"evidence": "short quote/section"}], "lock_verdicts": [{"id": "LOCK-001", "verdict": "holds|violated", '
        '"evidence": "short quote/section"}]`',
    ]
    footer = "--- END CUMULATIVE ISSUE LEDGER ---"
    cur_len = sum(len(x) + 1 for x in lines) + len(footer)
    inc_locks: list[str] = []
    inc_issues: list[str] = []
    for hdr, items, is_lock in (("ACTIVE AUTHOR LOCKS:", active_locks[:max_locks], True), ("CUMULATIVE ISSUES TO AUDIT:", audit_issues[:max_issues], False)):
        if items and cur_len + len(hdr) + 1 <= max_chars:
            lines.append(hdr)
            cur_len += len(hdr) + 1
            for it in items:
                if is_lock:
                    ex = f' exact="{str(it["exact"])[:90]}"' if it.get("exact") else ""
                    ln = f"  - {it['id']} [{it.get('target', 'other')}]: {it.get('rule', '')}{ex}"
                else:
                    rc = int(it.get("recurrence_count") or 0)
                    rec_s = f" recur={rc}" if rc else ""
                    rl = f" | rule={str(it['rule'])[:120]}" if it.get("rule") else ""
                    ln = (
                        f"  - {it['id']} [status={it.get('status')}{rec_s} scope={it.get('scope', 'global')} "
                        f"kind={it.get('kind', 'other')}]: {str(it.get('summary') or '')[:140]}{rl}"
                    )
                if cur_len + len(ln) + 1 > max_chars:
                    break
                lines.append(ln)
                cur_len += len(ln) + 1
                (inc_locks if is_lock else inc_issues).append(str(it["id"]))
    lines.append(footer)
    base_txt = "\n".join(lines)
    return (f"{base_txt}\n\n{claims_blk}" if claims_blk else base_txt), inc_issues, inc_locks


def format_ledger_for_reader_prompt(ledger: dict[str, Any]) -> str:
    return select_ledger_for_reader_prompt(ledger)[0]


def load_ledger_prompt_context(target: Path) -> tuple[dict[str, Any] | None, str]:
    ledger, _, existed = load_ledger(target)
    return (ledger, format_ledger_for_reader_prompt(ledger)) if existed else (None, "")


def load_ledger_brief_payload(paper_dir: Path | None) -> dict[str, Any] | None:
    if paper_dir is None:
        return None
    ledger, lpath, existed = load_ledger(paper_dir)
    if not existed:
        return None
    return {"path": str(lpath), "loaded": True, "locks": ledger.get("locks") or [], "issues": ledger.get("issues") or [], "markdown": format_ledger_for_brief(ledger)}


def build_prior_art_dossier(target: Path, manuscript_text: str, *, max_items: int = 6, live_arxiv: bool = False) -> tuple[list[dict[str, Any]], str]:
    resolved = target.expanduser().resolve()
    pdir = resolved if resolved.is_dir() else resolved.parent
    ws = _ws.discover_workspace(pdir)
    proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else pdir
    m = _TITLE_RE.search(manuscript_text or "")
    title = re.sub(r"\s+", " ", re.sub(r"\\[a-zA-Z]+\{([^}]*)\}", r"\1", m.group(1))).strip() if m else ""
    counts: dict[str, int] = {}
    for tok in _WORD_RE.findall(f"{title} {(manuscript_text or '')[:3500]}"):
        if (low := tok.lower()) not in _STOP_WORDS and len(low) >= 4:
            counts[low] = counts.get(low, 0) + (3 if low in title.lower() else 1)
    terms = [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]
    if not terms:
        return [], ""
    query_str = " ".join(terms[:6])
    entries, seen_keys = [], set()
    for root_cand in dict.fromkeys((pdir, pdir.parent, proj)):
        for row in _frontier_mod().load_frontier(root_cand):
            ek = _frontier_mod().normalize_paper_id(str(row.get("id") or row.get("title") or ""))
            if ek and ek not in seen_keys:
                seen_keys.add(ek)
                entries.append(row)
    _fm = _frontier_mod()
    scored = [
        (sc, r) for r in entries
        if (sc := _fm._score_tokens(query_str, f"{r.get('title', '')} {r.get('finding', '')} {r.get('mechanism', '')} {r.get('tags', '')}")) > 0
    ]
    scored.sort(key=lambda x: (x[0], str(x[1].get("date") or ""), str(x[1].get("title") or "")), reverse=True)
    picks = [
        {
            "id": str(r.get("id") or ""), "title": str(r.get("title") or "").strip()[:140],
            "date": str(r.get("date") or ""), "finding": str(r.get("finding") or r.get("mechanism") or "").strip()[:220],
            "source": "frontier_local",
        }
        for _, r in scored[:max_items]
    ]
    if live_arxiv and len(picks) < max_items:
        seen_ids = {_fm.normalize_paper_id(p["id"] or p["title"]) for p in picks}
        try:
            fetched = _fm.fetch_arxiv_recent(title or query_str, days=365, max_results=max_items, timeout=12)
        except Exception:
            fetched = []
        for fr in fetched:
            key = _fm.normalize_paper_id(str(fr.get("id") or fr.get("title") or ""))
            if key and key not in seen_ids:
                seen_ids.add(key)
                picks.append({
                    "id": str(fr.get("id") or ""), "title": str(fr.get("title") or "").strip()[:140],
                    "date": str(fr.get("date") or ""), "finding": str(fr.get("summary") or fr.get("finding") or "").strip()[:220],
                    "source": "arxiv_live",
                })
                if len(picks) >= max_items:
                    break
    if not picks:
        return [], ""
    lines = [
        "--- GROUNDED PRIOR-ART DOSSIER (EXTERNAL PUBLISHED WORK ONLY) ---",
        "Use these verified published papers to check baseline fairness, novelty framing, and field conventions "
        "(do NOT fabricate unseen field norms; flag strawman baselines if a cited prior already uses a stronger setup):",
    ]
    for p in picks:
        pid = f"[{p['id']}] " if p.get("id") else ""
        pdt = f" ({str(p['date'])[:10]})" if p.get("date") else ""
        lines.append(f"  - {pid}{p['title']}{pdt}: {p['finding']}")
    lines.append("--- END PRIOR-ART DOSSIER ---")
    return picks, "\n".join(lines)[:3_500]


def prepare_review_context(
    target: Path, text: str, *, iso_dir: Path, with_prior_art: bool = True, live_prior_art: bool = False
) -> tuple[list[dict[str, Any]], str, dict[str, Any], str]:
    pa_items, pa_text = build_prior_art_dossier(target, text, live_arxiv=live_prior_art) if with_prior_art else ([], "")
    if pa_text:
        (iso_dir / "prior_art_dossier.md").write_text(pa_text + "\n", encoding="utf-8")
    ledger_obj, _, _ = load_ledger(target)
    return pa_items, pa_text, ledger_obj, format_claims_for_prompt(ledger_obj)


def reconcile_reader_with_ledger(
    target: Path, *, manuscript_sha: str, main_text: str, global_raw: Any,
    defect_families: list[dict[str, Any]], unresolved_provenance: list[dict[str, Any]],
    sync_ledger: bool = True, audited_issue_ids: Sequence[str] | None = None, audited_lock_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Reconcile Stage 2 semantic verdicts + 0-token guards with `.rds/issue_ledger.json` (fail-closed)."""
    ledger, lpath, existed = load_ledger(target)
    det = check_ledger_deterministic(target, main_text=main_text, update_on_regression=False, manuscript_sha=manuscript_sha)
    det_reg_ids = {r["id"].upper() for r in det["regressions"]}
    det_open_ids = {r["id"].upper() for r in det["open_guard_hits"]}
    det_lock_ids = {b["id"].upper() for b in det["lock_breaches"]}
    active_locks = [lk for lk in ledger["locks"] if isinstance(lk, dict) and lk.get("active", True)]
    audit_issues = [it for it in ledger["issues"] if isinstance(it, dict) and it.get("status") in _ACTIVE_AUDIT_STATUSES]
    if audited_issue_ids is None or audited_lock_ids is None:
        _, p_iss, p_lk = select_ledger_for_reader_prompt(ledger)
    else:
        p_iss, p_lk = list(audited_issue_ids), list(audited_lock_ids)
    exp_iss = {i.strip().upper() for i in (p_iss if audited_issue_ids is None else audited_issue_ids)}
    exp_lk = {k.strip().upper() for k in (p_lk if audited_lock_ids is None else audited_lock_ids)}

    def _parse_map(raw: Any, valid: frozenset[str]) -> dict[str, dict[str, str]]:
        return {
            str(x["id"]).strip().upper(): {"verdict": v, "evidence": str(x.get("evidence") or "").strip()[:200]}
            for x in (raw if isinstance(raw, list) else [])
            if isinstance(x, dict) and x.get("id") and (v := str(x.get("verdict") or "").strip().lower()) in valid
        }
    lv_map = _parse_map(global_raw.get("ledger_verdicts") if isinstance(global_raw, dict) else None, LEDGER_VERDICTS)
    lk_map = _parse_map(global_raw.get("lock_verdicts") if isinstance(global_raw, dict) else None, LOCK_VERDICTS)
    missing_iss = [str(it["id"]) for it in audit_issues if str(it["id"]).upper() in exp_iss and str(it["id"]).upper() not in lv_map]
    missing_lk = [str(lk["id"]) for lk in active_locks if str(lk["id"]).upper() in exp_lk and str(lk["id"]).upper() not in lk_map]
    omitted_iss = [str(it["id"]) for it in audit_issues if str(it["id"]).upper() not in exp_iss]
    omitted_lk = [str(lk["id"]) for lk in active_locks if str(lk["id"]).upper() not in exp_lk]
    violated_lk = [str(lk["id"]) for lk in active_locks if lk_map.get(str(lk["id"]).upper(), {}).get("verdict") == "violated" or str(lk["id"]).upper() in det_lock_ids]
    regressed_ids: list[str] = []
    closed_ids: list[str] = []
    false_overrides: list[str] = []
    upserted_ids: list[str] = []
    now, mutated = _utc_now(), False
    for it in audit_issues:
        iid, prev_st, sem = str(it["id"]).upper(), str(it.get("status") or "open"), lv_map.get(str(it["id"]).upper())
        sem_v, ev = (sem["verdict"], sem["evidence"]) if sem else ("", "")
        if prev_st in _CLOSED_STATUSES:
            if sem_v in ("regressed", "still_open") or iid in det_reg_ids:
                regressed_ids.append(str(it["id"]))
                if sync_ledger:
                    _apply_issue_mark(it, "regressed", note=ev or "regression detected", source="reader", now=now, manuscript_sha=manuscript_sha)
                    mutated = True
            elif prev_st == "fixed_unverified" and sem_v in ("holds", "fixed") and iid not in det_reg_ids and iid not in det_open_ids:
                closed_ids.append(str(it["id"]))
                if sync_ledger:
                    _apply_issue_mark(it, "verified_closed", note=ev or "verified closed", source="reader", now=now, manuscript_sha=manuscript_sha)
                    mutated = True
        elif sem_v == "fixed":
            if iid in det_open_ids:
                false_overrides.append(str(it["id"]))
            else:
                closed_ids.append(str(it["id"]))
                if sync_ledger:
                    _apply_issue_mark(it, "verified_closed", note=ev or "verified fixed", source="reader", now=now, manuscript_sha=manuscript_sha)
                    mutated = True
    for fam in defect_families:
        if not isinstance(fam, dict) or not str(fam.get("family") or "").strip():
            continue
        fkey = _slug_key(str(fam["family"]))
        if not sync_ledger:
            for ex in ledger["issues"]:
                if fkey and _slug_key(str(ex.get("family_key") or "")) == fkey and ex.get("status") in _CLOSED_STATUSES and str(ex["id"]) not in regressed_ids:
                    regressed_ids.append(str(ex["id"]))
            continue
        secs = fam.get("sections") if isinstance(fam.get("sections"), list) else []
        item, created, reg_hit = _upsert_family_issue(
            ledger, family_key=str(fam["family"]), kind=str(fam.get("kind") or "other").strip().lower(),
            scope=", ".join(str(s) for s in secs[:3]) or "global",
            summary=str(fam.get("summary") or fam["family"]).strip(),
            source="reader", manuscript_sha=manuscript_sha, now=now,
        )
        if created:
            upserted_ids.append(str(item["id"])); mutated = True
        if reg_hit and str(item["id"]) not in regressed_ids:
            regressed_ids.append(str(item["id"])); mutated = True
    if sync_ledger:
        for up in unresolved_provenance:
            if not isinstance(up, dict) or not str(up.get("item") or "").strip():
                continue
            item_name = str(up["item"]).strip()
            item, created, reg_hit = _upsert_family_issue(
                ledger, family_key=f"provenance_{item_name}", kind="setup",
                scope=str(up.get("location") or "global").strip(),
                summary=f"Unresolved provenance: {item_name} ({str(up.get('needed') or 'verify source').strip()})",
                source="reader", manuscript_sha=manuscript_sha, now=now,
            )
            if created:
                upserted_ids.append(str(item["id"])); mutated = True
            if reg_hit and str(item["id"]) not in regressed_ids:
                regressed_ids.append(str(item["id"])); mutated = True
        if mutated or (not existed and upserted_ids):
            save_ledger_atomic(lpath, ledger)
    complete = not missing_iss and not missing_lk
    return {
        "ok": complete and not regressed_ids and not violated_lk, "complete": complete, "ledger_existed_before": existed,
        "ledger_path": str(lpath), "audited_issues": len(audit_issues) - len(omitted_iss), "audited_locks": len(active_locks) - len(omitted_lk),
        "total_active_issues": len(audit_issues), "total_active_locks": len(active_locks), "omitted_ledger_ids": omitted_iss,
        "omitted_lock_ids": omitted_lk, "regressed_ids": regressed_ids, "violated_lock_ids": violated_lk,
        "missing_ledger_ids": missing_iss, "missing_lock_ids": missing_lk, "closed_ids": closed_ids,
        "false_closure_overrides": false_overrides, "upserted_ids": upserted_ids, "deterministic_check": det,
    }


def reconcile_claims_with_ledger(
    target: Path, *, claim_rows: list[dict[str, Any]], main_text: str, audited_claim_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Fail-closed reconciliation of `claim_evidence_matrix` against frozen `CLM-NNN` contracts."""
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
            "verdict": str(r.get("verdict") or ""), "grounding": str(r.get("grounding") or "G0"),
            "proposition": str(r.get("proposition") or "")[:140],
        }
        for r in claim_rows
        if isinstance(r, dict)
        and (str(r.get("verdict") or "").lower() in ("unsupported", "qualifier_drifted") or _norm_grounding(r.get("grounding"), "G0") == "G0")
    ]
    complete = not missing_ids
    return {
        "ok": complete and not drifted_ids and not det_breaches, "complete": complete, "ledger_exists": existed, "ledger_path": str(lpath),
        "audited_claims": len(active_claims) - len(omitted_ids), "total_active_claims": len(active_claims), "omitted_claim_ids": omitted_ids,
        "det_checked_claims": det_checked, "det_claim_breaches": det_breaches, "missing_claim_ids": missing_ids,
        "drifted_claim_ids": drifted_ids, "grounding_downgrades": downgrades, "unsupported_claims": unsupported,
    }


def _strip_tex_comments(text: str) -> str:
    return tex_parse.strip_tex_comments(text)


def run_outline_impl(panel_or_target: Any, target: Path | None = None, **kw: Any) -> dict[str, Any]:
    """Compatibility wrapper forwarding legacy `(review_panel, target, ...)` or `(target, ...)` calls."""
    import importlib
    rp_mod = importlib.import_module("rds.doc.review_prefix")
    eff_target = target if target is not None else panel_or_target
    if "prompt_builder" not in kw and callable(globals().get("build_outline_prompt")):
        kw["prompt_builder"] = globals()["build_outline_prompt"]
    return rp_mod.run_outline_impl(Path(eff_target), **kw)


def __getattr__(name: str) -> Any:
    if name in ("build_outline_prompt", "validate_outline_payload"):
        import importlib
        return getattr(importlib.import_module("rds.doc.review_prefix"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main(argv: list[str] | None = None) -> int:
    return _importlib.import_module("rds.doc.ledger_cli").main(argv)
