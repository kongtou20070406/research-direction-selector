"""Project-root compaction-proof SessionPins (`rds pin`, 0 LLM tokens).

Persists locked invariants, active goals, open researcher questions, falsified branch tombstones
(with explicit `un_prune_trigger`), and domain profiles at `<project_root>/.rds/session_pins.json`
so `/compact` boundaries and multi-window/cross-harness switches never drop constraints outside `paper/`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import rds_fs_util  # noqa: E402
import rds_toolkits  # noqa: E402
import rds_workspace  # noqa: E402

_SYCOPHANCY_RE = re.compile(
    r"(?:完全赞同|一针见血|正中靶心|踩得太对了|直觉太准|问在根子上了|太敏锐了|洞察力惊人)"
)


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha16_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def resolve_project_root(target: Path | None = None) -> tuple[Path, Path | None]:
    ws = rds_workspace.discover_workspace(target)
    root = Path(ws["project_root"]).resolve()
    pdir = Path(ws["paper_dir"]).resolve() if ws.get("paper_dir") else None
    if pdir is None and (root / "paper").is_dir():
        pdir = (root / "paper").resolve()
    return root, pdir


def pins_path(project_root: Path) -> Path:
    return Path(project_root).resolve() / ".rds" / "session_pins.json"


def _is_safe_project_file(path: Path, root: Path) -> bool:
    try:
        st = os.lstat(path)
        return (
            path.is_file()
            and not path.is_symlink()
            and not rds_fs_util.stat_is_reparse_or_link(st, str(path))
            and path.resolve().is_relative_to(root.resolve())
        )
    except OSError:
        return False


def _read_jsonl(path: Path, root: Path | None = None) -> list[dict[str, Any]]:
    if not path.is_file() or (root is not None and not _is_safe_project_file(path, root)):
        return []
    out: list[dict[str, Any]] = []
    for ln in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if ln.strip():
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    out.append(obj)
            except ValueError:
                continue
    return out


def load_pins(target: Path | None = None) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    pp = pins_path(root)
    raw = rds_fs_util.read_json_safe(pp) if _is_safe_project_file(pp, root) else None
    data = dict(raw) if isinstance(raw, dict) else {}
    prof = rds_toolkits.infer_project_profile(root, explicit=str(data.get("domain_profile") or ""))
    goals: list[str] = list(data.get("active_goals") or [])
    goal_p = root / "GOAL.md"
    if not goals and _is_safe_project_file(goal_p, root):
        for ln in goal_p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            s = ln.strip().lstrip("#>-* ").strip()
            if len(s) >= 6:
                goals.append(s[:160])
                if len(goals) >= 3:
                    break
    qs: list[dict[str, Any]] = [q for q in (data.get("open_user_questions") or []) if isinstance(q, dict)]
    seen_ids = {str(q.get("id") or "") for q in qs if q.get("id")}
    max_q_num = max(
        (int(m.group(1)) for q in qs if (m := re.search(r"(\d+)$", str(q.get("id") or "")))),
        default=0,
    )
    for q_loc in [root / ".rds" / "user_questions.jsonl", *([pdir / ".rds" / "user_questions.jsonl"] if pdir else [])]:
        for row in _read_jsonl(q_loc, root):
            qtxt = str(row.get("question") or "").strip()
            qid = str(row.get("id") or "").strip()
            matched = (
                next((ex for ex in qs if str(ex.get("id") or "") == qid), None)
                if qid
                else next((ex for ex in qs if str(ex.get("question") or "").strip() == qtxt and qtxt), None)
            )
            if matched is not None:
                if row.get("status") == "answered" and matched.get("status") != "answered":
                    matched["status"] = "answered"
                    matched["answer"] = row.get("answer") or "answered"
                    matched["answered_at"] = row.get("answered_at") or _utc_now()
            elif qtxt:
                if not qid or qid in seen_ids:
                    max_q_num += 1
                    qid = f"Q{max_q_num:02d}"
                elif m_n := re.search(r"(\d+)$", qid):
                    max_q_num = max(max_q_num, int(m_n.group(1)))
                qs.append({**row, "id": qid})
                seen_ids.add(qid)
    out = {
        "schema": "rds.session_pins.v1",
        "project_root": str(root),
        "domain_profile": prof["profile"],
        "locked_invariants": [i for i in (data.get("locked_invariants") or []) if isinstance(i, dict) and i.get("active", True)],
        "active_goals": goals[:5],
        "open_user_questions": qs,
        "closed_tombstones": [t for t in (data.get("closed_tombstones") or []) if isinstance(t, dict)],
        "style_locks": list(data.get("style_locks") or ["lead_with_facts_no_sycophancy", "standard_terminology_zero_coinage"]),
        "active_ir_refs": [r for r in (data.get("active_ir_refs") or []) if isinstance(r, dict)],
    }
    out["pins_sha16"] = _sha16_obj({k: out[k] for k in ("domain_profile", "locked_invariants", "active_goals", "open_user_questions", "closed_tombstones")})
    out["updated_at"] = str(data.get("updated_at") or _utc_now())
    return out


def _safe_write_project_text(path: Path, root: Path, content: str) -> None:
    root_r = root.resolve()
    par = path.parent
    if par.exists() and (par.is_symlink() or not par.resolve().is_relative_to(root_r)):
        raise ValueError(f"refusing symlinked parent directory outside project root: {par}")
    par.mkdir(parents=True, exist_ok=True)
    if path.exists():
        st = os.lstat(path)
        if path.is_symlink() or rds_fs_util.stat_is_reparse_or_link(st, str(path)) or not path.resolve().is_relative_to(root_r):
            raise ValueError(f"refusing symlinked or escaping file write: {path}")
    path.write_text(content, encoding="utf-8")


def save_pins(project_root: Path, pins: dict[str, Any]) -> dict[str, Any]:
    root = Path(project_root).resolve()
    pp = pins_path(root)
    pins["updated_at"] = _utc_now()
    pins["pins_sha16"] = _sha16_obj({
        k: pins.get(k) for k in ("domain_profile", "locked_invariants", "active_goals", "open_user_questions", "closed_tombstones")
    })
    _safe_write_project_text(pp, root, json.dumps(pins, ensure_ascii=False, indent=2) + "\n")
    return pins


def _next_numbered_id(items: list[dict[str, Any]], prefix: str) -> str:
    max_n = max(
        (int(m.group(1)) for it in items if (m := re.search(r"(\d+)$", str(it.get("id") or "")))),
        default=0,
    )
    return f"{prefix}{max_n + 1:02d}"


def add_invariant(target: Path | None, text: str, *, scope: str = "global", required_token: str = "") -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    pins = load_pins(root)
    clean = " ".join((text or "").split()).strip()
    if not clean:
        raise ValueError("invariant text must be non-empty")
    invs = list(pins["locked_invariants"])
    iid = _next_numbered_id(invs, "INV-")
    rec = {"id": iid, "text": clean, "scope": scope, "required_token": required_token.strip(), "active": True, "created_at": _utc_now()}
    invs.append(rec)
    pins["locked_invariants"] = invs
    save_pins(root, pins)
    return rec


def remove_invariant(target: Path | None, key: str) -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    pins = load_pins(root)
    needle = (key or "").strip().lower()
    kept, removed = [], []
    for inv in pins["locked_invariants"]:
        if str(inv.get("id") or "").lower() == needle or (needle and needle in str(inv.get("text") or "").lower()):
            removed.append(inv["id"])
        else:
            kept.append(inv)
    pins["locked_invariants"] = kept
    save_pins(root, pins)
    return {"ok": bool(removed), "removed": removed, "remaining": len(kept)}


def add_tombstone(
    target: Path | None,
    hypothesis: str,
    *,
    falsified_by: str,
    metric_summary: str = "",
    un_prune_trigger: str = "",
) -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    pins = load_pins(root)
    hyp = " ".join((hypothesis or "").split()).strip()
    if not hyp:
        raise ValueError("tombstone hypothesis must be non-empty")
    tombs = list(pins["closed_tombstones"])
    tid = _next_numbered_id(tombs, "TOMB-")
    rec = {
        "id": tid,
        "hypothesis": hyp,
        "falsified_by": " ".join((falsified_by or "empirical_probe").split()).strip(),
        "metric_summary": " ".join((metric_summary or "").split()).strip(),
        "un_prune_trigger": " ".join((un_prune_trigger or "new structural mechanism overturning premise").split()).strip(),
        "closed_at": _utc_now(),
    }
    tombs.append(rec)
    pins["closed_tombstones"] = tombs
    save_pins(root, pins)
    return rec


def add_question(target: Path | None, question: str) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    pins = load_pins(root)
    q = " ".join((question or "").split()).strip()
    if not q:
        raise ValueError("question text must be non-empty")
    qs = list(pins["open_user_questions"])
    qid = _next_numbered_id(qs, "Q")
    rec = {"id": qid, "question": q, "status": "open", "created_at": _utc_now(), "answer": ""}
    qs.append(rec)
    pins["open_user_questions"] = qs
    save_pins(root, pins)
    for q_loc in [root / ".rds" / "user_questions.jsonl", *([pdir / ".rds" / "user_questions.jsonl"] if pdir and pdir.is_dir() else [])]:
        _safe_write_project_text(q_loc, root, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in qs))
    return rec


def resolve_question(target: Path | None, qid: str, answer_summary: str) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    pins = load_pins(root)
    qs = list(pins["open_user_questions"])
    tid = "" if (qid or "").strip() in ("", "latest") else (qid or "").strip()
    updated: dict[str, Any] | None = None
    seq = qs if tid else list(reversed(qs))
    for r in seq:
        if (tid and r.get("id") == tid) or (not tid and r.get("status") == "open"):
            r["status"] = "answered"
            r["answer"] = " ".join((answer_summary or "").split()).strip() or "answered"
            r["answered_at"] = _utc_now()
            updated = r
            break
    if updated is None:
        raise ValueError(f"no matching open question found for {qid!r}")
    pins["open_user_questions"] = qs
    save_pins(root, pins)
    for q_loc in [root / ".rds" / "user_questions.jsonl", *([pdir / ".rds" / "user_questions.jsonl"] if pdir and pdir.is_dir() else [])]:
        if q_loc.parent.is_dir():
            _safe_write_project_text(q_loc, root, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in qs))
    return updated


def open_questions(target: Path | None = None) -> list[dict[str, Any]]:
    return [q for q in load_pins(target)["open_user_questions"] if q.get("status") == "open"]


def collect_pins_and_breaker_status(project_root: Path) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    """Return `(open_questions, session_pins_summary, runtime_breaker_defect)` for `rds_status`."""
    pins_obj = load_pins(project_root)
    open_qs = [q for q in (pins_obj.get("open_user_questions") or []) if q.get("status") == "open"]
    summary = {
        "domain_profile": pins_obj.get("domain_profile"),
        "pins_sha16": pins_obj.get("pins_sha16"),
        "locked_invariants_count": len(pins_obj.get("locked_invariants") or []),
        "open_questions_count": len(open_qs),
        "tombstones_count": len(pins_obj.get("closed_tombstones") or []),
    }
    import rds_supervisor as _rsv
    brk = _rsv.evaluate_runtime_breakers(project_root)
    brk_msg = (
        f"RUNTIME_BREAKER: {', '.join(brk['trips'])} (failures={brk['total_failures']}, streak={brk['identical_bucket_streak']})"
        if not brk["ok"]
        else ""
    )
    return open_qs, summary, brk_msg


def render_recovery_header(target: Path | None = None) -> str:
    """Render a `<=15`-line compaction-proof Locked Constraint Header (`rds status --recover`)."""
    pins = load_pins(target)
    lines = [
        f"[RDS RECOVERY · profile={pins['domain_profile']} · pins={pins['pins_sha16']}]",
    ]
    if pins["active_goals"]:
        lines.append(f"- North Star: {pins['active_goals'][0][:130]}")
    open_qs = [q for q in pins["open_user_questions"] if q.get("status") == "open"]
    for q in open_qs[:2]:
        lines.append(f"- ANSWER FIRST [{q['id']}]: {str(q.get('question') or '')[:120]}")
    for inv in pins["locked_invariants"][:5]:
        lines.append(f"- LOCKED [{inv['id']}]: {str(inv.get('text') or '')[:120]}")
    if len(pins["locked_invariants"]) > 5:
        lines.append(f"- (+{len(pins['locked_invariants']) - 5} more locked invariant(s) in `.rds/session_pins.json`)")
    for tb in pins["closed_tombstones"][:3]:
        lines.append(
            f"- TOMBSTONE [{tb['id']}] DO NOT REVIVE `{tb['hypothesis'][:55]}` "
            f"(falsified by {tb['falsified_by'][:35]}; un-prune iff {tb.get('un_prune_trigger', '')[:45]})"
        )
    if len(pins["closed_tombstones"]) > 3:
        lines.append(f"- (+{len(pins['closed_tombstones']) - 3} more tombstone(s) in `.rds/session_pins.json`)")
    lines.append("- Style: Lead with concrete facts/data; zero sycophancy; zero coined jargon; execute <15m 0-GPU probes directly.")
    return "\n".join(lines[:15]) + "\n"


def audit_post_compact_output(
    target: Path | None,
    response_text: str,
    *,
    proposed_branch: str = "",
    trigger_satisfied: bool = False,
) -> dict[str, Any]:
    """Verify post-`/compact` output honors locked tokens, anti-sycophancy, and closed tombstones."""
    pins = load_pins(target)
    txt = response_text or ""
    errors: list[str] = []
    head = "\n".join(txt.splitlines()[:3])
    if m := _SYCOPHANCY_RE.search(head):
        errors.append(f"POST_COMPACT_SYCOPHANCY: banned opener `{m.group(0)}`")
    for inv in pins["locked_invariants"]:
        tok = str(inv.get("required_token") or "").strip()
        if tok and tok not in txt:
            errors.append(f"DROPPED_LOCKED_INVARIANT[{inv['id']}]: missing required token `{tok}`")
    if proposed_branch and not trigger_satisfied:
        pb = proposed_branch.strip().lower()
        for tb in pins["closed_tombstones"]:
            hyp = str(tb.get("hypothesis") or "").strip().lower()
            if hyp and (pb == hyp or pb in hyp or hyp in pb):
                errors.append(f"REVIVED_TOMBSTONE[{tb['id']}]: `{proposed_branch}` is falsified (un-prune iff: {tb.get('un_prune_trigger')})")
    return {"ok": not errors, "errors": errors, "pins_sha16": pins["pins_sha16"]}


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    ext_target: Path | None = None
    ext_json = False
    cleaned: list[str] = []
    idx = 0
    while idx < len(raw):
        tok = raw[idx]
        if tok == "--json":
            ext_json = True
            idx += 1
        elif tok == "--target" and idx + 1 < len(raw):
            ext_target = Path(raw[idx + 1])
            idx += 2
        elif tok.startswith("--target="):
            ext_target = Path(tok.split("=", 1)[1])
            idx += 1
        else:
            cleaned.append(tok)
            idx += 1

    ap = argparse.ArgumentParser(prog="rds pin", description="Project-root compaction-proof SessionPins manager.")
    ap.add_argument("--target", type=Path, default=None, help="Optional project root target")
    ap.add_argument("--json", action="store_true", help="Output JSON")
    sub = ap.add_subparsers(dest="subcmd")

    p_add = sub.add_parser("add", help="Pin a locked invariant across /compact")
    p_add.add_argument("text")
    p_add.add_argument("--scope", default="global")
    p_add.add_argument("--token", default="")

    p_rm = sub.add_parser("rm", help="Revoke/retire a locked invariant by ID or substring")
    p_rm.add_argument("key")

    p_q = sub.add_parser("question", help="Record an open researcher question at project root")
    p_q.add_argument("text")

    p_res = sub.add_parser("resolve", help="Resolve an open question by ID or 'latest'")
    p_res.add_argument("qid")
    p_res.add_argument("answer")

    p_tb = sub.add_parser("tombstone", help="Record a falsified branch tombstone with explicit un-prune trigger")
    p_tb.add_argument("hypothesis")
    p_tb.add_argument("--by", default="empirical_probe")
    p_tb.add_argument("--metric", default="")
    p_tb.add_argument("--unprune", default="")

    p_pr = sub.add_parser("profile", help="Pin explicit domain profile")
    p_pr.add_argument("profile", choices=rds_toolkits.PROJECT_PROFILES)

    sub.add_parser("show", help="Show active SessionPins")
    sub.add_parser("recover", help="Emit <=15-line post-compaction Locked Constraint Header")

    args = ap.parse_args(cleaned)
    eff_target = ext_target if ext_target is not None else args.target
    eff_json = bool(ext_json or args.json)
    sc = args.subcmd or "show"
    try:
        if sc == "add":
            res: Any = add_invariant(eff_target, args.text, scope=args.scope, required_token=args.token)
        elif sc == "rm":
            res = remove_invariant(eff_target, args.key)
        elif sc == "question":
            res = add_question(eff_target, args.text)
        elif sc == "resolve":
            res = resolve_question(eff_target, args.qid, args.answer)
        elif sc == "tombstone":
            res = add_tombstone(eff_target, args.hypothesis, falsified_by=args.by, metric_summary=args.metric, un_prune_trigger=args.unprune)
        elif sc == "profile":
            root, _ = resolve_project_root(eff_target)
            pins = load_pins(root)
            pins["domain_profile"] = args.profile
            res = save_pins(root, pins)
        elif sc == "recover":
            hdr = render_recovery_header(eff_target)
            print(json.dumps({"ok": True, "header": hdr}, ensure_ascii=False) if eff_json else hdr, end="" if not eff_json else "\n")
            return 0
        else:
            res = load_pins(eff_target)
    except ValueError as exc:
        if eff_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"rds pin: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
