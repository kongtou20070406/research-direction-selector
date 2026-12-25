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

import rds_latex_lib  # noqa: E402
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
_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)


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
    return local_p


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
    return rds_latex_lib.strip_tex_comments(text or "")


def _expand_tex_file(tex_path: Path, *, seen: set[Path] | None = None, depth: int = 0) -> str:
    if depth > 8:
        return ""
    return rds_latex_lib.expand_tex_inputs(
        tex_path, seen=seen, strip_comments=True, mask_macros=True, strip_comment_envs=True, max_depth=max(0, 8 - depth),
    )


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
        root_tex = rds_latex_lib.resolve_main_tex(resolved, require_doc_root=True)
        if root_tex is not None:
            text = _expand_tex_file(root_tex)
        else:
            excl = rds_latex_lib.EXCLUDED_TEX_DIRS
            tex_files = sorted(
                p for p in resolved.rglob("*.tex")
                if not (excl & set(p.relative_to(resolved).parts[:-1])) and not rds_latex_lib.is_zh_tex(p.relative_to(resolved))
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


sys.modules.setdefault("rds_issue_ledger", sys.modules[__name__])
from rds_issue_reconcile import (  # noqa: E402, F401
    _upsert_family_issue,
    check_ledger_deterministic,
    format_ledger_for_brief,
    format_ledger_for_reader_prompt,
    load_ledger_brief_payload,
    load_ledger_prompt_context,
    reconcile_reader_with_ledger,
    select_ledger_for_reader_prompt,
)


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
            claims, anchors = ledger.get("claims") or [], ledger.get("voice_anchors") or []
            out = {
                "ok": True, "exists": existed, "path": str(lpath),
                "locks": ledger["locks"], "issues": issues, "claims": claims, "voice_anchors": anchors,
            }
            plain = format_ledger_for_brief({"locks": ledger["locks"], "issues": issues, "claims": claims, "voice_anchors": anchors}) or f"ISSUE LEDGER [EMPTY]: {lpath}"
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
