"""Monotonic cumulative issue ledger & immutable author-lock guard (`rds issues`).

Persists per-paper issues and author locks in `<paper_dir>/.rds/issue_ledger.json` so every revision
targets the entire cumulative problem set (`open` + `regressed` to fix, `verified_closed` invariants +
`locks` to never regress), verified at 0-token deterministic speed and Stage 2 semantic reader speed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_workspace  # noqa: E402

SCHEMA_VERSION = "rds-issue-ledger/v1"
ISSUE_STATUSES = frozenset({"open", "fixed_unverified", "verified_closed", "regressed", "wontfix"})
ISSUE_KINDS = frozenset(
    {"setup", "bridge", "register", "framing", "coherence", "proportion", "patch_scar", "exhibit", "tone", "fact", "other"}
)
ISSUE_SOURCES = frozenset({"human", "reader", "review", "advisor", "deterministic"})
LOCK_TARGETS = frozenset({"title", "figure", "framing", "scope", "terminology", "other"})
LEDGER_VERDICTS = frozenset({"still_open", "fixed", "regressed", "holds"})
LOCK_VERDICTS = frozenset({"holds", "violated"})
_ACTIVE_AUDIT_STATUSES = frozenset({"open", "fixed_unverified", "verified_closed", "regressed"})
_CLOSED_STATUSES = frozenset({"verified_closed", "fixed_unverified"})
_MAX_LEDGER_BYTES = 1024 * 1024
_INPUT_RE = re.compile(r"\\(?:input|include)\{([^}]+)\}")
_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)
_COMMENT_RE = re.compile(r"(?<!\\)%.*$", re.M)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_ws(text: str) -> str:
    return " ".join((text or "").split())


def _slug_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")[:64]


def _check_no_symlink(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink ledger path: {path}")
    parent = path.parent
    if parent.exists() and parent.is_symlink():
        raise ValueError(f"Refusing symlink ledger directory: {parent}")


def _empty_ledger() -> dict[str, Any]:
    now = _utc_now()
    return {
        "schema": SCHEMA_VERSION,
        "created_at": now,
        "updated_at": now,
        "locks": [],
        "issues": [],
        "claims": [],
        "voice_anchors": [],
    }


def _validate_patterns(patterns: list[str] | tuple[str, ...]) -> list[str]:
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


def resolve_ledger_path(target: Path | None = None, *, for_write: bool = False) -> Path:
    """Resolve `<paper_dir>/.rds/issue_ledger.json` (fallback `<project_root>/.rds/issue_ledger.json`)."""
    if target is not None:
        resolved = target.expanduser().resolve()
        pdir = resolved if resolved.is_dir() else resolved.parent
    else:
        ws = rds_workspace.discover_workspace()
        pdir = Path(ws["paper_dir"] or ws["project_root"]).resolve()
    ws = rds_workspace.discover_workspace(pdir)
    proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else pdir
    local_p = pdir / ".rds" / "issue_ledger.json"
    proj_p = proj / ".rds" / "issue_ledger.json"
    if local_p.exists() or local_p.is_symlink():
        return local_p
    if proj_p.exists() or proj_p.is_symlink():
        return proj_p
    return local_p if for_write else local_p


def load_ledger(target: Path | None = None) -> tuple[dict[str, Any], Path, bool]:
    """Load issue ledger fail-closed: returns empty scaffold if absent, raises ValueError if corrupt/symlink."""
    lpath = resolve_ledger_path(target, for_write=False)
    _check_no_symlink(lpath)
    if not lpath.exists():
        return _empty_ledger(), lpath, False
    if not lpath.is_file():
        raise ValueError(f"Issue ledger path is not a regular file: {lpath}")
    if lpath.stat().st_size > _MAX_LEDGER_BYTES:
        raise ValueError(f"Issue ledger exceeds {_MAX_LEDGER_BYTES} bytes: {lpath}")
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
    """Atomically write issue ledger JSON with symlink guard."""
    _check_no_symlink(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink(path)
    ledger["schema"] = SCHEMA_VERSION
    ledger["updated_at"] = _utc_now()
    payload = json.dumps(ledger, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".issue_ledger_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return path


def _next_id(items: list[dict[str, Any]], prefix: str) -> str:
    hi = 0
    pat = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    for it in items:
        m = pat.match(str(it.get("id") or "").strip())
        if m:
            hi = max(hi, int(m.group(1)))
    return f"{prefix}-{hi + 1:03d}"


def add_issue(
    target: Path | None,
    *,
    summary: str,
    kind: str = "other",
    scope: str = "global",
    source: str = "human",
    rule: str = "",
    family_key: str = "",
    forbidden_patterns: list[str] | tuple[str, ...] = (),
    required_patterns: list[str] | tuple[str, ...] = (),
    manuscript_sha: str = "",
) -> dict[str, Any]:
    """Append an issue (or re-open/regress an existing matching `family_key`) monotonically."""
    clean_summary = str(summary or "").strip()
    if not clean_summary:
        raise ValueError("Issue summary must not be empty")
    eff_kind = str(kind or "other").strip().lower()
    if eff_kind not in ISSUE_KINDS:
        eff_kind = "other"
    eff_src = str(source or "human").strip().lower()
    if eff_src not in ISSUE_SOURCES:
        eff_src = "human"
    forb = _validate_patterns(forbidden_patterns)
    req = _validate_patterns(required_patterns)
    fkey = _slug_key(family_key)

    ledger, lpath, _ = load_ledger(target)
    now = _utc_now()
    if fkey:
        for existing in ledger["issues"]:
            if _slug_key(str(existing.get("family_key") or "")) == fkey and existing.get("status") != "wontfix":
                existing["updated_at"] = now
                if manuscript_sha:
                    existing["last_seen_sha"] = manuscript_sha
                if rule and not existing.get("rule"):
                    existing["rule"] = rule.strip()
                existing["forbidden_patterns"] = _validate_patterns(list(existing.get("forbidden_patterns") or []) + forb)
                existing["required_patterns"] = _validate_patterns(list(existing.get("required_patterns") or []) + req)
                if existing.get("status") in _CLOSED_STATUSES:
                    existing["status"] = "regressed"
                    existing["recurrence_count"] = int(existing.get("recurrence_count") or 0) + 1
                    existing.setdefault("history", []).append(
                        {"at": now, "status": "regressed", "source": eff_src, "note": clean_summary[:180]}
                    )
                save_ledger_atomic(lpath, ledger)
                return {"ok": True, "created": False, "path": str(lpath), "issue": existing}

    item: dict[str, Any] = {
        "id": _next_id(ledger["issues"], "ISS"),
        "family_key": fkey,
        "source": eff_src,
        "kind": eff_kind,
        "scope": str(scope or "global").strip() or "global",
        "summary": clean_summary,
        "rule": str(rule or "").strip(),
        "status": "open",
        "recurrence_count": 0,
        "forbidden_patterns": forb,
        "required_patterns": req,
        "first_seen_sha": manuscript_sha,
        "last_seen_sha": manuscript_sha,
        "created_at": now,
        "updated_at": now,
        "history": [{"at": now, "status": "open", "source": eff_src, "note": clean_summary[:180]}],
    }
    ledger["issues"].append(item)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "issue": item}


def add_lock(
    target: Path | None,
    *,
    target_kind: str = "other",
    rule: str,
    exact: str = "",
    forbidden_patterns: list[str] | tuple[str, ...] = (),
    required_patterns: list[str] | tuple[str, ...] = (),
    source: str = "human",
) -> dict[str, Any]:
    """Append an immutable author lock (title, Fig 1, framing stance, banned phrasing, etc.)."""
    clean_rule = str(rule or "").strip()
    if not clean_rule:
        raise ValueError("Lock rule must not be empty")
    t_kind = str(target_kind or "other").strip().lower()
    if t_kind not in LOCK_TARGETS:
        raise ValueError(f"Invalid lock target {target_kind!r}; expected one of {sorted(LOCK_TARGETS)}")
    forb = _validate_patterns(forbidden_patterns)
    req = _validate_patterns(required_patterns)

    ledger, lpath, _ = load_ledger(target)
    now = _utc_now()
    lock: dict[str, Any] = {
        "id": _next_id(ledger["locks"], "LOCK"),
        "target": t_kind,
        "rule": clean_rule,
        "exact": str(exact or "").strip(),
        "forbidden_patterns": forb,
        "required_patterns": req,
        "source": str(source or "human").strip().lower(),
        "active": True,
        "created_at": now,
        "updated_at": now,
        "history": [{"at": now, "event": "locked", "note": clean_rule[:180]}],
    }
    ledger["locks"].append(lock)
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "lock": lock}


def mark_issue(
    target: Path | None,
    issue_id: str,
    status: str,
    *,
    note: str = "",
    source: str = "human",
    manuscript_sha: str = "",
) -> dict[str, Any]:
    """Transition an issue's status monotonically (never deletes; increments recurrence on `regressed`)."""
    eff_st = str(status or "").strip().lower()
    if eff_st not in ISSUE_STATUSES:
        raise ValueError(f"Invalid status {status!r}; expected one of {sorted(ISSUE_STATUSES)}")
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        raise ValueError(f"No issue ledger found at {lpath}")
    want = str(issue_id or "").strip().upper()
    hit = next((it for it in ledger["issues"] if str(it.get("id") or "").upper() == want), None)
    if hit is None:
        raise ValueError(f"Unknown issue ID {issue_id!r} in {lpath}")
    now = _utc_now()
    prev = str(hit.get("status") or "open")
    hit["status"] = eff_st
    hit["updated_at"] = now
    if manuscript_sha:
        hit["last_seen_sha"] = manuscript_sha
    if eff_st == "regressed" and prev != "regressed":
        hit["recurrence_count"] = int(hit.get("recurrence_count") or 0) + 1
    hit.setdefault("history", []).append(
        {"at": now, "from": prev, "status": eff_st, "source": source, "note": str(note or "").strip()[:180]}
    )
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "issue": hit}


def unlock_lock(target: Path | None, lock_id: str, *, reason: str = "") -> dict[str, Any]:
    """Deactivate an author lock with audit trail (never deletes record)."""
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        raise ValueError(f"No issue ledger found at {lpath}")
    want = str(lock_id or "").strip().upper()
    hit = next((lk for lk in ledger["locks"] if str(lk.get("id") or "").upper() == want), None)
    if hit is None:
        raise ValueError(f"Unknown lock ID {lock_id!r} in {lpath}")
    now = _utc_now()
    hit["active"] = False
    hit["updated_at"] = now
    hit.setdefault("history", []).append({"at": now, "event": "unlocked", "note": str(reason or "").strip()[:180]})
    save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "lock": hit}


def _strip_tex_comments(text: str) -> str:
    return _COMMENT_RE.sub("", text or "")


def _expand_tex_file(tex_path: Path, *, seen: set[Path] | None = None, depth: int = 0) -> str:
    if depth > 8:
        return ""
    resolved = tex_path.expanduser().resolve()
    visited = set() if seen is None else seen
    if resolved in visited or not resolved.is_file():
        return ""
    visited.add(resolved)
    raw = _strip_tex_comments(resolved.read_text(encoding="utf-8-sig", errors="replace"))

    def _repl(match: re.Match[str]) -> str:
        rel = match.group(1).strip()
        cand = (resolved.parent / rel) if rel.endswith(".tex") else (resolved.parent / f"{rel}.tex")
        if cand.is_file():
            return "\n" + _expand_tex_file(cand, seen=visited, depth=depth + 1) + "\n"
        return match.group(0)

    return _INPUT_RE.sub(_repl, raw)


def extract_main_manuscript_text(target: Path | None = None, *, include_appendix: bool = False) -> str:
    """Expand main EN manuscript prose (excluding `sections_zh/`, `*_zh.tex`, comments, and optional Appendix)."""
    if target is not None:
        resolved = target.expanduser().resolve()
    else:
        ws = rds_workspace.discover_workspace()
        resolved = Path(ws["main_tex"] or ws["paper_dir"] or ws["project_root"]).resolve()

    if resolved.is_file():
        text = _expand_tex_file(resolved) if resolved.suffix.lower() == ".tex" else resolved.read_text(encoding="utf-8-sig", errors="replace")
    else:
        main_cands = [resolved / nm for nm in ("main_en.tex", "main.tex", "paper.tex") if (resolved / nm).is_file()]
        if main_cands:
            text = _expand_tex_file(main_cands[0])
        else:
            tex_files = sorted(
                p
                for p in resolved.rglob("*.tex")
                if "sections_zh" not in p.parts and not p.stem.endswith("_zh") and ".gate_backup" not in p.parts
            )
            text = "\n\n".join(_expand_tex_file(p) for p in tex_files)

    if not include_appendix:
        m = _APP_CUT_RE.search(text)
        if m and m.start() > 400:
            text = text[: m.start()]
    return text.strip()


def _check_patterns_on_text(
    text: str,
    norm_text: str,
    *,
    exact: str = "",
    forbidden_patterns: list[str] | tuple[str, ...] = (),
    required_patterns: list[str] | tuple[str, ...] = (),
) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    if exact and _norm_ws(exact) not in norm_text:
        hits.append({"check": "exact_missing", "pattern": exact, "match": ""})
    for pat in forbidden_patterns:
        m = re.search(pat, text, re.I | re.M)
        if m:
            hits.append({"check": "forbidden_hit", "pattern": pat, "match": m.group(0)[:120]})
    for pat in required_patterns:
        if not re.search(pat, text, re.I | re.M):
            hits.append({"check": "required_missing", "pattern": pat, "match": ""})
    return hits


def check_ledger_deterministic(
    target: Path | None = None,
    *,
    main_text: str | None = None,
    include_appendix: bool = False,
    update_on_regression: bool = False,
    manuscript_sha: str = "",
) -> dict[str, Any]:
    """Run 0-token deterministic guard checks for all active locks & non-wontfix issues."""
    ledger, lpath, existed = load_ledger(target)
    if not existed:
        return {
            "ok": True,
            "clean_for_regression": True,
            "ledger_exists": False,
            "path": str(lpath),
            "checked_locks": 0,
            "checked_issues": 0,
            "lock_breaches": [],
            "regressions": [],
            "open_guard_hits": [],
        }

    text = extract_main_manuscript_text(target, include_appendix=include_appendix) if main_text is None else main_text
    norm_text = _norm_ws(text)
    lock_breaches: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    open_guard_hits: list[dict[str, Any]] = []
    checked_locks = 0
    checked_issues = 0
    mutated = False
    now = _utc_now()

    for lk in ledger["locks"]:
        if not lk.get("active", True):
            continue
        checked_locks += 1
        hits = _check_patterns_on_text(
            text,
            norm_text,
            exact=str(lk.get("exact") or ""),
            forbidden_patterns=lk.get("forbidden_patterns") or [],
            required_patterns=lk.get("required_patterns") or [],
        )
        if hits:
            lock_breaches.append({"id": lk["id"], "target": lk.get("target", "other"), "rule": lk.get("rule", ""), "hits": hits})

    for iss in ledger["issues"]:
        st = str(iss.get("status") or "open")
        if st == "wontfix":
            continue
        forb = iss.get("forbidden_patterns") or []
        req = iss.get("required_patterns") or []
        if not forb and not req:
            continue
        checked_issues += 1
        hits = _check_patterns_on_text(text, norm_text, forbidden_patterns=forb, required_patterns=req)
        if not hits:
            continue
        entry = {"id": iss["id"], "status": st, "summary": iss.get("summary", ""), "hits": hits}
        if st in _CLOSED_STATUSES:
            regressions.append(entry)
            if update_on_regression:
                iss["status"] = "regressed"
                iss["recurrence_count"] = int(iss.get("recurrence_count") or 0) + 1
                iss["updated_at"] = now
                if manuscript_sha:
                    iss["last_seen_sha"] = manuscript_sha
                iss.setdefault("history", []).append(
                    {"at": now, "from": st, "status": "regressed", "source": "deterministic", "note": hits[0]["pattern"][:120]}
                )
                mutated = True
        else:
            open_guard_hits.append(entry)

    if mutated:
        save_ledger_atomic(lpath, ledger)

    import rds_paper_claims

    checked_claims, claim_breaches = rds_paper_claims.check_claims_deterministic(ledger, text, norm_text)
    clean_reg = len(lock_breaches) == 0 and len(regressions) == 0 and len(claim_breaches) == 0
    return {
        "ok": clean_reg and len(open_guard_hits) == 0,
        "clean_for_regression": clean_reg,
        "ledger_exists": True,
        "path": str(lpath),
        "checked_locks": checked_locks,
        "checked_issues": checked_issues,
        "checked_claims": checked_claims,
        "lock_breaches": lock_breaches,
        "regressions": regressions,
        "claim_breaches": claim_breaches,
        "open_guard_hits": open_guard_hits,
    }


def format_ledger_for_brief(ledger: dict[str, Any]) -> str:
    """Format cumulative locks, open/regressed issues, closed invariants, frozen claims, and voice anchors."""
    import rds_paper_claims

    active_locks = [lk for lk in (ledger.get("locks") or []) if isinstance(lk, dict) and lk.get("active", True)]
    issues = [it for it in (ledger.get("issues") or []) if isinstance(it, dict) and it.get("status") != "wontfix"]
    extra_md = rds_paper_claims.format_claims_and_voice_for_brief(ledger).rstrip()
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
            ex_s = f' | exact="{lk["exact"][:80]}"' if lk.get("exact") else ""
            lines.append(f"- **{lk['id']}** [{lk.get('target', 'other')}]: {lk.get('rule', '')}{ex_s}")
    if open_reg:
        lines.append(f"### Open & Regressed Issues ({len(open_reg)} — FIX ALL IN THIS PASS)")
        for it in open_reg[:30]:
            rc = int(it.get("recurrence_count") or 0)
            tag = f"REGRESSED x{rc}" if it.get("status") == "regressed" else "OPEN"
            rule_s = f" | Rule: {it['rule']}" if it.get("rule") else ""
            lines.append(f"- **{it['id']}** [{tag} | {it.get('scope', 'global')} | {it.get('kind', 'other')}]: {it.get('summary', '')}{rule_s}")
    if closed:
        lines.append(f"### Verified-Closed Invariants ({len(closed)} — DO NOT REGRESS)")
        for it in closed[:25]:
            rule_s = f" | Keep: {it['rule']}" if it.get("rule") else ""
            lines.append(f"- **{it['id']}** [CLOSED | {it.get('scope', 'global')}]: {it.get('summary', '')}{rule_s}")
    if extra_md:
        lines.append(extra_md)
    return "\n".join(lines) + "\n"


def format_ledger_for_reader_prompt(ledger: dict[str, Any]) -> str:
    """Format compact mandatory-verdict block for Stage 2 Global Editor prompt (`rds review --mode reader`)."""
    import rds_paper_claims

    active_locks = [lk for lk in (ledger.get("locks") or []) if isinstance(lk, dict) and lk.get("active", True)]
    audit_issues = [it for it in (ledger.get("issues") or []) if isinstance(it, dict) and it.get("status") in _ACTIVE_AUDIT_STATUSES]
    claims_blk = rds_paper_claims.format_claims_for_prompt(ledger)
    if not active_locks and not audit_issues:
        return claims_blk

    lines = [
        "--- CUMULATIVE ISSUE LEDGER & AUTHOR LOCKS (MANDATORY FULL-LEDGER AUDIT) ---",
        "You MUST return `ledger_verdicts` covering EVERY issue ID listed below (no omissions!) and `lock_verdicts` "
        "covering EVERY lock ID listed below. For `verified_closed`/`fixed_unverified` issues, use `holds` if still "
        "fixed or `regressed` if the defect returned. For `open`/`regressed` issues, use `fixed` or `still_open`.",
        'Required extra JSON keys: `"ledger_verdicts": [{"id": "ISS-001", "verdict": "still_open|fixed|regressed|holds", '
        '"evidence": "short quote/section"}], "lock_verdicts": [{"id": "LOCK-001", "verdict": "holds|violated", '
        '"evidence": "short quote/section"}]`',
    ]
    if active_locks:
        lines.append("ACTIVE AUTHOR LOCKS:")
        for lk in active_locks[:30]:
            ex_s = f' exact="{lk["exact"][:90]}"' if lk.get("exact") else ""
            lines.append(f"  - {lk['id']} [{lk.get('target', 'other')}]: {lk.get('rule', '')}{ex_s}")
    if audit_issues:
        lines.append("CUMULATIVE ISSUES TO AUDIT:")
        for it in audit_issues[:50]:
            rc = int(it.get("recurrence_count") or 0)
            rc_s = f" recur={rc}" if rc else ""
            rule_s = f" | rule={it['rule'][:120]}" if it.get("rule") else ""
            lines.append(
                f"  - {it['id']} [status={it.get('status')}{rc_s} scope={it.get('scope', 'global')} "
                f"kind={it.get('kind', 'other')}]: {str(it.get('summary') or '')[:140]}{rule_s}"
            )
    lines.append("--- END CUMULATIVE ISSUE LEDGER ---")
    base_txt = "\n".join(lines)[:8_000]
    return f"{base_txt}\n\n{claims_blk}" if claims_blk else base_txt


def load_ledger_prompt_context(target: Path) -> tuple[dict[str, Any] | None, str]:
    """Load ledger for Stage 2 prompt injection (fails closed on corrupt JSON; returns `(None, '')` if absent)."""
    ledger, _, existed = load_ledger(target)
    if not existed:
        return None, ""
    return ledger, format_ledger_for_reader_prompt(ledger)


def load_ledger_brief_payload(paper_dir: Path | None) -> dict[str, Any] | None:
    """Load ledger summary payload for `section_brief.py --paper` (fails closed on corrupt JSON)."""
    if paper_dir is None:
        return None
    ledger, lpath, existed = load_ledger(paper_dir)
    if not existed:
        return None
    return {
        "path": str(lpath),
        "loaded": True,
        "locks": ledger.get("locks") or [],
        "issues": ledger.get("issues") or [],
        "markdown": format_ledger_for_brief(ledger),
    }


def _upsert_family_issue(
    ledger: dict[str, Any],
    *,
    family_key: str,
    kind: str,
    scope: str,
    summary: str,
    source: str,
    manuscript_sha: str,
    now: str,
) -> tuple[str, bool, bool]:
    """Upsert a reader-discovered defect family; returns `(issue_id, created, regressed_existing)`."""
    fkey = _slug_key(family_key)
    for existing in ledger["issues"]:
        if fkey and _slug_key(str(existing.get("family_key") or "")) == fkey:
            if existing.get("status") == "wontfix":
                return str(existing["id"]), False, False
            existing["updated_at"] = now
            if manuscript_sha:
                existing["last_seen_sha"] = manuscript_sha
            if existing.get("status") in _CLOSED_STATUSES:
                existing["status"] = "regressed"
                existing["recurrence_count"] = int(existing.get("recurrence_count") or 0) + 1
                existing.setdefault("history", []).append(
                    {"at": now, "status": "regressed", "source": source, "note": f"reappeared: {summary[:140]}"}
                )
                return str(existing["id"]), False, True
            return str(existing["id"]), False, False

    new_id = _next_id(ledger["issues"], "ISS")
    eff_kind = kind if kind in ISSUE_KINDS else "other"
    ledger["issues"].append(
        {
            "id": new_id,
            "family_key": fkey,
            "source": source,
            "kind": eff_kind,
            "scope": scope or "global",
            "summary": summary[:220],
            "rule": "",
            "status": "open",
            "recurrence_count": 0,
            "forbidden_patterns": [],
            "required_patterns": [],
            "first_seen_sha": manuscript_sha,
            "last_seen_sha": manuscript_sha,
            "created_at": now,
            "updated_at": now,
            "history": [{"at": now, "status": "open", "source": source, "note": summary[:160]}],
        }
    )
    return new_id, True, False


def reconcile_reader_with_ledger(
    target: Path,
    *,
    manuscript_sha: str,
    main_text: str,
    global_raw: Any,
    defect_families: list[dict[str, Any]],
    unresolved_provenance: list[dict[str, Any]],
    sync_ledger: bool = True,
) -> dict[str, Any]:
    """Reconcile Stage 2 semantic verdicts + 0-token guards with `.rds/issue_ledger.json` (fail-closed)."""
    ledger, lpath, existed = load_ledger(target)
    det = check_ledger_deterministic(target, main_text=main_text, update_on_regression=False, manuscript_sha=manuscript_sha)
    det_reg_ids = {r["id"] for r in det["regressions"]}
    det_open_ids = {r["id"] for r in det["open_guard_hits"]}
    det_lock_ids = {b["id"] for b in det["lock_breaches"]}

    active_locks = [lk for lk in ledger["locks"] if isinstance(lk, dict) and lk.get("active", True)]
    audit_issues = [it for it in ledger["issues"] if isinstance(it, dict) and it.get("status") in _ACTIVE_AUDIT_STATUSES]

    raw_lv = global_raw.get("ledger_verdicts") if isinstance(global_raw, dict) else None
    raw_lk = global_raw.get("lock_verdicts") if isinstance(global_raw, dict) else None
    lv_map: dict[str, dict[str, str]] = {}
    if isinstance(raw_lv, list):
        for item in raw_lv:
            if isinstance(item, dict) and item.get("id"):
                verdict = str(item.get("verdict") or "").strip().lower()
                if verdict in LEDGER_VERDICTS:
                    lv_map[str(item["id"]).strip().upper()] = {
                        "verdict": verdict,
                        "evidence": str(item.get("evidence") or "").strip()[:200],
                    }
    lk_map: dict[str, dict[str, str]] = {}
    if isinstance(raw_lk, list):
        for item in raw_lk:
            if isinstance(item, dict) and item.get("id"):
                verdict = str(item.get("verdict") or "").strip().lower()
                if verdict in LOCK_VERDICTS:
                    lk_map[str(item["id"]).strip().upper()] = {
                        "verdict": verdict,
                        "evidence": str(item.get("evidence") or "").strip()[:200],
                    }

    missing_ledger_ids = [str(it["id"]) for it in audit_issues if str(it["id"]).upper() not in lv_map]
    missing_lock_ids = [str(lk["id"]) for lk in active_locks if str(lk["id"]).upper() not in lk_map]
    regressed_ids: list[str] = []
    violated_lock_ids: list[str] = []
    closed_ids: list[str] = []
    false_closure_overrides: list[str] = []
    now = _utc_now()
    mutated = False

    for lk in active_locks:
        lid = str(lk["id"]).upper()
        sem_bad = lk_map.get(lid, {}).get("verdict") == "violated"
        if sem_bad or lid in det_lock_ids:
            violated_lock_ids.append(str(lk["id"]))

    for it in audit_issues:
        iid = str(it["id"]).upper()
        prev_st = str(it.get("status") or "open")
        sem = lv_map.get(iid)
        sem_v = sem["verdict"] if sem else ""
        ev = sem["evidence"] if sem else ""

        if prev_st in _CLOSED_STATUSES:
            if sem_v in ("regressed", "still_open") or iid in det_reg_ids:
                regressed_ids.append(str(it["id"]))
                if sync_ledger:
                    it["status"] = "regressed"
                    it["recurrence_count"] = int(it.get("recurrence_count") or 0) + 1
                    it["updated_at"] = now
                    if manuscript_sha:
                        it["last_seen_sha"] = manuscript_sha
                    it.setdefault("history", []).append(
                        {"at": now, "from": prev_st, "status": "regressed", "source": "reader", "note": ev or "regression detected"}
                    )
                    mutated = True
        else:
            if sem_v == "fixed":
                if iid in det_open_ids:
                    false_closure_overrides.append(str(it["id"]))
                else:
                    closed_ids.append(str(it["id"]))
                    if sync_ledger:
                        it["status"] = "verified_closed"
                        it["updated_at"] = now
                        if manuscript_sha:
                            it["last_seen_sha"] = manuscript_sha
                        it.setdefault("history", []).append(
                            {"at": now, "from": prev_st, "status": "verified_closed", "source": "reader", "note": ev or "verified fixed"}
                        )
                        mutated = True

    upserted_ids: list[str] = []
    for fam in defect_families:
        if not isinstance(fam, dict) or not str(fam.get("family") or "").strip():
            continue
        fkey = _slug_key(str(fam["family"]))
        if not sync_ledger:
            for existing in ledger["issues"]:
                if fkey and _slug_key(str(existing.get("family_key") or "")) == fkey and existing.get("status") in _CLOSED_STATUSES:
                    if str(existing["id"]) not in regressed_ids:
                        regressed_ids.append(str(existing["id"]))
            continue
        secs = fam.get("sections") if isinstance(fam.get("sections"), list) else []
        scope = ", ".join(str(s) for s in secs[:3]) or "global"
        fid, created, reg_hit = _upsert_family_issue(
            ledger,
            family_key=str(fam["family"]),
            kind=str(fam.get("kind") or "other").strip().lower(),
            scope=scope,
            summary=str(fam.get("summary") or fam["family"]).strip(),
            source="reader",
            manuscript_sha=manuscript_sha,
            now=now,
        )
        if created:
            upserted_ids.append(fid)
            mutated = True
        if reg_hit and fid not in regressed_ids:
            regressed_ids.append(fid)
            mutated = True
    if sync_ledger:
        for up in unresolved_provenance:
            if not isinstance(up, dict) or not str(up.get("item") or "").strip():
                continue
            item_name = str(up["item"]).strip()
            fid, created, reg_hit = _upsert_family_issue(
                ledger,
                family_key=f"provenance_{item_name}",
                kind="setup",
                scope=str(up.get("location") or "global").strip(),
                summary=f"Unresolved provenance: {item_name} ({str(up.get('needed') or 'verify source').strip()})",
                source="reader",
                manuscript_sha=manuscript_sha,
                now=now,
            )
            if created:
                upserted_ids.append(fid)
                mutated = True
            if reg_hit and fid not in regressed_ids:
                regressed_ids.append(fid)
                mutated = True
        if mutated or (not existed and upserted_ids):
            save_ledger_atomic(lpath, ledger)

    complete = len(missing_ledger_ids) == 0 and len(missing_lock_ids) == 0
    ok = complete and len(regressed_ids) == 0 and len(violated_lock_ids) == 0
    return {
        "ok": ok,
        "complete": complete,
        "ledger_existed_before": existed,
        "ledger_path": str(lpath),
        "audited_issues": len(audit_issues),
        "audited_locks": len(active_locks),
        "regressed_ids": regressed_ids,
        "violated_lock_ids": violated_lock_ids,
        "missing_ledger_ids": missing_ledger_ids,
        "missing_lock_ids": missing_lock_ids,
        "closed_ids": closed_ids,
        "false_closure_overrides": false_closure_overrides,
        "upserted_ids": upserted_ids,
        "deterministic_check": det,
    }


def _emit(payload: dict[str, Any], *, as_json: bool, plain: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(plain)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds issues", description="Cumulative anti-regression issue ledger & author locks.")
    sub = ap.add_subparsers(dest="cmd")

    p_list = sub.add_parser("list", help="List author locks and cumulative issues.")
    p_list.add_argument("target", nargs="?", type=Path, default=None)
    p_list.add_argument("--status", default="all", choices=["all", "open", "regressed", "verified_closed", "fixed_unverified", "wontfix"])
    p_list.add_argument("--json", action="store_true")

    p_add = sub.add_parser("add", help="Add a cumulative issue (optionally with 0-token regex guards).")
    p_add.add_argument("target", nargs="?", type=Path, default=None)
    p_add.add_argument("--summary", required=True)
    p_add.add_argument("--kind", default="other", choices=sorted(ISSUE_KINDS))
    p_add.add_argument("--scope", default="global")
    p_add.add_argument("--source", default="human", choices=sorted(ISSUE_SOURCES))
    p_add.add_argument("--rule", default="")
    p_add.add_argument("--family", default="")
    p_add.add_argument("--forbid", action="append", default=[])
    p_add.add_argument("--require", action="append", default=[])
    p_add.add_argument("--json", action="store_true")

    p_lock = sub.add_parser("lock", help="Pin an immutable author lock (title, figure, framing, terminology, scope).")
    p_lock.add_argument("target", nargs="?", type=Path, default=None)
    p_lock.add_argument("--target", dest="lock_target", default="other", choices=sorted(LOCK_TARGETS))
    p_lock.add_argument("--rule", required=True)
    p_lock.add_argument("--exact", default="")
    p_lock.add_argument("--forbid", action="append", default=[])
    p_lock.add_argument("--require", action="append", default=[])
    p_lock.add_argument("--json", action="store_true")

    p_mark = sub.add_parser("mark", help="Transition an issue status monotonically (never deletes).")
    p_mark.add_argument("target", nargs="?", type=Path, default=None)
    p_mark.add_argument("--id", required=True, dest="issue_id")
    p_mark.add_argument("--status", required=True, choices=sorted(ISSUE_STATUSES))
    p_mark.add_argument("--note", default="")
    p_mark.add_argument("--json", action="store_true")

    p_unlock = sub.add_parser("unlock", help="Deactivate an author lock with audit reason.")
    p_unlock.add_argument("target", nargs="?", type=Path, default=None)
    p_unlock.add_argument("--id", required=True, dest="lock_id")
    p_unlock.add_argument("--reason", default="")
    p_unlock.add_argument("--json", action="store_true")

    p_chk = sub.add_parser("check", help="Run 0-token deterministic lock, regression, and claim guard check.")
    p_chk.add_argument("target", nargs="?", type=Path, default=None)
    p_chk.add_argument("--include-appendix", action="store_true")
    p_chk.add_argument("--update", action="store_true", help="Mark triggered closed issues as `regressed` in the ledger.")
    p_chk.add_argument("--json", action="store_true")

    import rds_paper_claims

    rds_paper_claims.register_claim_subparsers(sub)

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 0
    try:
        if args.cmd == "list":
            ledger, lpath, existed = load_ledger(args.target)
            issues = ledger["issues"] if args.status == "all" else [i for i in ledger["issues"] if i.get("status") == args.status]
            out = {"ok": True, "exists": existed, "path": str(lpath), "locks": ledger["locks"], "issues": issues}
            plain = format_ledger_for_brief({"locks": ledger["locks"], "issues": issues}) or f"ISSUE LEDGER [EMPTY]: {lpath}"
            _emit(out, as_json=args.json, plain=plain.rstrip())
            return 0
        if args.cmd == "add":
            res = add_issue(
                args.target,
                summary=args.summary,
                kind=args.kind,
                scope=args.scope,
                source=args.source,
                rule=args.rule,
                family_key=args.family,
                forbidden_patterns=args.forbid,
                required_patterns=args.require,
            )
            it = res["issue"]
            _emit(res, as_json=args.json, plain=f"ISSUE [{it['id']}] ({it['status']}): {it['summary']} -> {res['path']}")
            return 0
        if args.cmd == "lock":
            res = add_lock(
                args.target,
                target_kind=args.lock_target,
                rule=args.rule,
                exact=args.exact,
                forbidden_patterns=args.forbid,
                required_patterns=args.require,
            )
            lk = res["lock"]
            _emit(res, as_json=args.json, plain=f"LOCK [{lk['id']}] ({lk['target']}): {lk['rule']} -> {res['path']}")
            return 0
        if args.cmd == "mark":
            res = mark_issue(args.target, args.issue_id, args.status, note=args.note)
            it = res["issue"]
            _emit(res, as_json=args.json, plain=f"ISSUE [{it['id']}] -> {it['status']} (recur={it.get('recurrence_count', 0)})")
            return 0
        if args.cmd == "unlock":
            res = unlock_lock(args.target, args.lock_id, reason=args.reason)
            _emit(res, as_json=args.json, plain=f"LOCK [{res['lock']['id']}] unlocked")
            return 0
        if args.cmd == "check":
            res = check_ledger_deterministic(args.target, include_appendix=args.include_appendix, update_on_regression=args.update)
            tag = "PASS" if res["ok"] else "FAIL"
            msg = (
                f"ISSUES_CHECK [{tag}] locks={res['checked_locks']} issues={res['checked_issues']} "
                f"claims={res.get('checked_claims', 0)} lock_breaches={len(res['lock_breaches'])} "
                f"regressions={len(res['regressions'])} claim_breaches={len(res.get('claim_breaches', []))} "
                f"open_hits={len(res['open_guard_hits'])}"
            )
            _emit(res, as_json=args.json, plain=msg)
            return 0 if res["ok"] else 1
        if args.cmd in ("claim-add", "claim-amend", "voice-add", "ingest"):
            return rds_paper_claims.dispatch_claim_subcmd(args, _emit)
    except (ValueError, OSError) as exc:
        print(f"rds issues: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
