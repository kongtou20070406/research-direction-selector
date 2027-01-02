"""Zero-token Decision Card cockpit (`rds status`) & compaction-proof SessionPins (`rds pin`)."""

from __future__ import annotations

import argparse
import hashlib
import heapq
import importlib
import importlib.util
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.doctor as _doctor
import rds.kernel.fs as _fs
import rds.kernel.profile as _profile
import rds.kernel.state as _state
import rds.kernel.workspace as _ws

scan_freshness = _doctor.scan_freshness

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIEF_LIMITS: dict[str, int] = {"project": 32, "stage": 16, "state": 16, "next": 88, "blocker": 64}
BRIEF_MAX_BYTES = 300
_SYCOPHANCY_RE = re.compile(r"(?:完全赞同|一针见血|正中靶心|踩得太对了|直觉太准|问在根子上了|太敏锐了|洞察力惊人)")
_SHELL_UNSAFE_RE = re.compile(r'[\s&()^|<>;"\'`]')


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


def _sha16_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def resolve_project_root(target: Path | None = None) -> tuple[Path, Path | None]:
    ws = _ws.discover_workspace(target)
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
            and not _fs.stat_is_reparse_or_link(st, str(path))
            and path.resolve().is_relative_to(root.resolve())
        )
    except OSError:
        return False


def _read_jsonl_safe_project(path: Path, root: Path | None = None) -> list[dict[str, Any]]:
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


def _safe_write_project_text(path: Path, root: Path, content: str) -> None:
    root_r = root.resolve()
    par = path.parent
    if par.exists() and (par.is_symlink() or not par.resolve().is_relative_to(root_r)):
        raise ValueError(f"refusing symlinked parent directory outside project root: {par}")
    par.mkdir(parents=True, exist_ok=True)
    if path.exists():
        st = os.lstat(path)
        if path.is_symlink() or _fs.stat_is_reparse_or_link(st, str(path)) or not path.resolve().is_relative_to(root_r):
            raise ValueError(f"refusing symlinked or escaping file write: {path}")
    path.write_text(content, encoding="utf-8")


def _next_numbered_id(items: list[dict[str, Any]], prefix: str) -> str:
    max_n = max((int(m.group(1)) for it in items if (m := re.search(r"(\d+)$", str(it.get("id") or "")))), default=0)
    return f"{prefix}{max_n + 1:02d}"


def load_pins(target: Path | None = None) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    pp = pins_path(root)
    raw = _fs.read_json_safe(pp) if _is_safe_project_file(pp, root) else None
    data = dict(raw) if isinstance(raw, dict) else {}
    prof = _ws.infer_project_profile(root, explicit=str(data.get("domain_profile") or ""))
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
    max_q_num = max((int(m.group(1)) for q in qs if (m := re.search(r"(\d+)$", str(q.get("id") or "")))), default=0)
    for q_loc in [root / ".rds" / "user_questions.jsonl", *([pdir / ".rds" / "user_questions.jsonl"] if pdir else [])]:
        for row in _read_jsonl_safe_project(q_loc, root):
            qtxt, qid = str(row.get("question") or "").strip(), str(row.get("id") or "").strip()
            matched = (
                next(
                    (
                        ex for ex in qs
                        if str(ex.get("id") or "") == qid
                        and (not qtxt or str(ex.get("question") or "").strip() == qtxt)
                    ),
                    None,
                )
                if qid
                else None
            ) or next((ex for ex in qs if qtxt and str(ex.get("question") or "").strip() == qtxt), None)
            if matched is not None:
                if row.get("status") == "answered" and matched.get("status") != "answered":
                    matched["status"] = "answered"
                    matched["answer"] = row.get("answer") or "answered"
                    matched["answered_at"] = row.get("answered_at") or _fs.utc_now()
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
    out["updated_at"] = str(data.get("updated_at") or _fs.utc_now())
    return out


def save_pins(project_root: Path, pins: dict[str, Any]) -> dict[str, Any]:
    root = Path(project_root).resolve()
    pins["updated_at"] = _fs.utc_now()
    pins["pins_sha16"] = _sha16_obj({
        k: pins.get(k) for k in ("domain_profile", "locked_invariants", "active_goals", "open_user_questions", "closed_tombstones")
    })
    _safe_write_project_text(pins_path(root), root, json.dumps(pins, ensure_ascii=False, indent=2) + "\n")
    return pins


def add_invariant(target: Path | None, text: str, *, scope: str = "global", required_token: str = "") -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    pins = load_pins(root)
    clean = " ".join((text or "").split()).strip()
    if not clean:
        raise ValueError("invariant text must be non-empty")
    invs = list(pins["locked_invariants"])
    rec = {"id": _next_numbered_id(invs, "INV-"), "text": clean, "scope": scope, "required_token": required_token.strip(), "active": True, "created_at": _fs.utc_now()}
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
    target: Path | None, hypothesis: str, *, falsified_by: str, metric_summary: str = "", un_prune_trigger: str = "",
) -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    pins = load_pins(root)
    hyp = " ".join((hypothesis or "").split()).strip()
    if not hyp:
        raise ValueError("tombstone hypothesis must be non-empty")
    tombs = list(pins["closed_tombstones"])
    rec = {
        "id": _next_numbered_id(tombs, "TOMB-"),
        "hypothesis": hyp,
        "falsified_by": " ".join((falsified_by or "empirical_probe").split()).strip(),
        "metric_summary": " ".join((metric_summary or "").split()).strip(),
        "un_prune_trigger": " ".join((un_prune_trigger or "new structural mechanism overturning premise").split()).strip(),
        "closed_at": _fs.utc_now(),
    }
    tombs.append(rec)
    pins["closed_tombstones"] = tombs
    save_pins(root, pins)
    try:
        _state.record_mechanism_tombstone(
            root,
            mechanism_class=hyp,
            human_summary=rec["metric_summary"] or rec["un_prune_trigger"],
            evidence_refs=[rec["falsified_by"]],
            reopen_if=[rec["un_prune_trigger"]],
            hypothesis=hyp,
            falsified_by=rec["falsified_by"],
            un_prune_trigger=rec["un_prune_trigger"],
            tombstone_id=rec["id"],
        )
    except (OSError, ValueError):
        pass
    return rec


def add_question(target: Path | None, question: str) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    pins = load_pins(root)
    q = " ".join((question or "").split()).strip()
    if not q:
        raise ValueError("question text must be non-empty")
    qs = list(pins["open_user_questions"])
    rec = {"id": _next_numbered_id(qs, "Q"), "question": q, "status": "open", "created_at": _fs.utc_now(), "answer": ""}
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
    for r in (qs if tid else list(reversed(qs))):
        if (tid and r.get("id") == tid) or (not tid and r.get("status") == "open"):
            r["status"] = "answered"
            r["answer"] = " ".join((answer_summary or "").split()).strip() or "answered"
            r["answered_at"] = _fs.utc_now()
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
    pins_obj = load_pins(project_root)
    open_qs = [q for q in (pins_obj.get("open_user_questions") or []) if q.get("status") == "open"]
    summary = {
        "domain_profile": pins_obj.get("domain_profile"),
        "pins_sha16": pins_obj.get("pins_sha16"),
        "locked_invariants_count": len(pins_obj.get("locked_invariants") or []),
        "open_questions_count": len(open_qs),
        "tombstones_count": len(pins_obj.get("closed_tombstones") or []),
    }
    brk_msg = ""
    sup = _try_import("rds.solve.supervisor")
    eval_fn = getattr(sup, "evaluate_runtime_breakers", None) if sup is not None else None
    if callable(eval_fn):
        try:
            brk = eval_fn(project_root)
            if isinstance(brk, dict) and not brk.get("ok", True):
                brk_msg = f"RUNTIME_BREAKER: {', '.join(brk.get('trips') or [])} (failures={brk.get('total_failures')}, streak={brk.get('identical_bucket_streak')})"
        except Exception:
            pass
    return open_qs, summary, brk_msg


def render_recovery_header(target: Path | None = None) -> str:
    """Render a `<=15`-line compaction-proof Locked Constraint Header (`rds status --recover`)."""
    pins = load_pins(target)
    lines = [f"[RDS RECOVERY · profile={pins['domain_profile']} · pins={pins['pins_sha16']}]"]
    if pins["active_goals"]:
        lines.append(f"- North Star: {pins['active_goals'][0][:130]}")
    for q in [q for q in pins["open_user_questions"] if q.get("status") == "open"][:2]:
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
    target: Path | None, response_text: str, *, proposed_branch: str = "", trigger_satisfied: bool = False,
) -> dict[str, Any]:
    pins = load_pins(target)
    txt = response_text or ""
    errors: list[str] = []
    if m := _SYCOPHANCY_RE.search("\n".join(txt.splitlines()[:3])):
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


def main_pin(argv: list[str] | None = None) -> int:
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
    ap.add_argument("--target", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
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
    p_tb = sub.add_parser("tombstone", help="Record a falsified branch tombstone")
    p_tb.add_argument("hypothesis")
    p_tb.add_argument("--by", default="empirical_probe")
    p_tb.add_argument("--metric", default="")
    p_tb.add_argument("--unprune", default="")
    p_pr = sub.add_parser("profile", help="Pin explicit domain profile")
    p_pr.add_argument("profile", choices=_ws.PROJECT_PROFILES)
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


def byte_bpe_upper_bound(text: str) -> int:
    return len(text.encode("utf-8"))


def _extract_brief_fields(st: dict) -> dict[str, str]:
    surface = st.get("surface") if isinstance(st.get("surface"), dict) else {}
    gates = st.get("gates") if isinstance(st.get("gates"), dict) else {}
    fresh = st.get("freshness") if isinstance(st.get("freshness"), dict) else {}
    defects = st.get("top_defects") if isinstance(st.get("top_defects"), list) else []

    if "project" in st:
        project = "" if st["project"] is None else str(st["project"])
    else:
        raw_root = str(st.get("project_root") or "").strip()
        project = Path(raw_root).name if raw_root else ""

    if "stage" in st:
        stage = "" if st["stage"] is None else str(st["stage"])
    elif surface.get("polish_active"):
        stage = "polish"
    elif gates.get("review_gate") or gates.get("review_score_6") is not None:
        stage = "review"
    elif st.get("paper_dir") and gates.get("pitch_ready") is not None:
        stage = "paper"
    elif st.get("paper_dir"):
        stage = "pitch"
    elif st.get("program"):
        stage = "program"
    elif surface.get("goal"):
        stage = "explore"
    else:
        stage = "init"

    if "state" in st:
        state = "" if st["state"] is None else str(st["state"])
    elif st.get("requires_human"):
        state = "needs_human"
    elif defects:
        state = "blocked"
    elif st.get("stall"):
        state = "stalled"
    elif fresh.get("stale"):
        state = "stale"
    elif st.get("advisories"):
        state = "advisory"
    else:
        state = "ok"

    nxt = ("" if st["next"] is None else str(st["next"])) if "next" in st else str(st.get("next_cmd") or "")
    blocker = ("" if st["blocker"] is None else str(st["blocker"])) if "blocker" in st else (str(defects[0]) if defects else "")
    return {"project": project, "stage": stage, "state": state, "next": nxt, "blocker": blocker}


def build_status_brief(st: dict) -> str:
    """Serialize compact status projection <=300 UTF-8 bytes including trailing LF."""
    fields = _extract_brief_fields(st if isinstance(st, dict) else {})
    out: dict[str, object] = {}
    truncated = False
    for key, limit in BRIEF_LIMITS.items():
        safe_val = (fields.get(key) or "").encode("utf-8", errors="replace").decode("utf-8")
        used, chars = 0, []
        for ch in safe_val:
            cost = len(json.dumps(ch, ensure_ascii=False).encode("utf-8")) - 2
            if used + cost > limit:
                truncated = True
                break
            chars.append(ch)
            used += cost
        out[key] = "".join(chars)
    out["truncated"] = truncated
    wire = json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n"
    if byte_bpe_upper_bound(wire) > BRIEF_MAX_BYTES:
        raise ValueError(f"Brief output exceeds byte budget: {byte_bpe_upper_bound(wire)} > {BRIEF_MAX_BYTES}")
    return wire


def _first_line(path: Path, limit: int = 160) -> str:
    if not path.is_file():
        return ""
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = raw.strip().lstrip("#>-* ").strip()
        if len(s) >= 6:
            return s[:limit]
    return ""


def _read_json(path: Path | None, *, max_bytes: int = 2 * 1024 * 1024) -> dict | None:
    return _fs.read_json_safe(path, max_bytes=max_bytes, reject_links=True)


def _quote_cmd_path(path: Path | str) -> str:
    s = str(path)
    return '"' + s.replace('"', '\\"') + '"' if _SHELL_UNSAFE_RE.search(s) else s


def collect_status(target: Path | None = None, *, vault: Path | None = None, include_all: bool = False) -> dict:
    del include_all
    ws = _ws.discover_workspace(target)
    root = Path(ws["project_root"])
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else None

    goal_path = root / "GOAL.md"
    goal = _first_line(goal_path)
    beliefs = _first_line(root / "BELIEFS.md") or _first_line(root / "NOTEBOOK.md") or _first_line(root / "STATUS.md")
    results = _read_json(root / "RESULTS.json")
    panel = _read_json(Path(ws["latest_panel"])) if ws.get("latest_panel") else None

    state_glossary = ""
    if (root / ".rds" / "state.json").is_file():
        try:
            state_glossary = _state.render_active_glossary(_state.load_state(root))
        except Exception:
            state_glossary = ""

    prog_path = root / "program.json"
    prog_summary: dict | None = None
    stall_info: dict = {"flagged": False, "run": [], "family": ""}
    defects: list[str] = []
    advisories: list[str] = []
    requires_human = False
    next_cmd = ""

    if prog_path.is_file():
        prog_mod = _try_import("rds.solve.program")
        if prog_mod is not None:
            chk = prog_mod.check_program(prog_path, root=root)
            loaded_prog = prog_mod.load(prog_path)
            roll = prog_mod.rollup_propositions(loaded_prog)
            prop_map = {str(p.get("id")): p for p in (loaded_prog.get("propositions") or []) if isinstance(p, dict)}
            next_probes = [
                f"{u['id']}: {prop_map[u['id']]['next_probe']}"
                for u in roll["unproven_nodes"][:6]
                if isinstance(prop_map.get(u["id"]), dict) and str(prop_map[u["id"]].get("next_probe") or "").strip()
            ]
            prog_summary = {
                "ok": chk["ok"], "counts": roll["counts"], "ready_leaves": roll["ready_leaves"][:6],
                "unproven": [u["id"] for u in roll["unproven_nodes"][:6]], "next_probes": next_probes,
                "legacy_count": len(roll["legacy_statuses"]),
            }
            if not chk["ok"]:
                defects.append(f"program.json invalid: {chk['errors'][0]}")
            if roll["legacy_statuses"]:
                advisories.append(f"{len(roll['legacy_statuses'])} legacy status(es) in program.json; run `rds program check {_quote_cmd_path(prog_path)}`")
            try:
                align = prog_mod.align_program(prog_path, runs_dir=root / "runs")
                for adv in (align.get("advisories") or []):
                    if adv not in advisories:
                        advisories.append(adv)
            except Exception:
                pass

    ledger_path = root / "ledger" / "experiments.jsonl"
    if ledger_path.is_file():
        sym = _try_import("rds.solve.symbolic")
        lrows, ledger_trunc = _doctor.read_jsonl_tail(ledger_path)
        if ledger_trunc:
            advisories.append("LEDGER_SCAN_TRUNCATED: ledger/experiments.jsonl exceeded 2 MiB / 2,000-line bound")
        if sym is not None and hasattr(sym, "check_stall_history"):
            stall_info = sym.check_stall_history(lrows)
            if stall_info.get("flagged"):
                defects.append(f"Tuning stall detected on `{stall_info['family']}` (span={stall_info['span']}, runs={stall_info['run']})")
            if stall_info.get("boomerang"):
                advisories.append(f"ASYMMETRIC_PATIENCE_CHECK: `{stall_info['family']}` flat after 1-shot `{stall_info['challenger']}`.")

    if goal_path.is_file() and _doctor.find_goal_gate_lines(goal_path.read_text(encoding="utf-8-sig", errors="replace")):
        advisories.append("GOAL.md mixes process gates with scientific north star; keep gates in RDS interlocks/calibrators")

    paper_next_hint, decisions_count, abstract_status = "", 0, None
    root_open_qs, session_pins_info, brk_msg = collect_pins_and_breaker_status(root)
    if brk_msg:
        defects.insert(0, brk_msg)
    if not root_open_qs and (root_qf := root / ".rds" / "user_questions.jsonl").is_file():
        root_open_qs = [r for r in _doctor.read_jsonl_tail(root_qf)[0] if isinstance(r, dict) and r.get("status") == "open"]
    if root_open_qs:
        defects.insert(0, f"OPEN_USER_QUESTION: answer `{root_open_qs[0].get('id', 'Q')}` first ({str(root_open_qs[0].get('question', ''))[:72]})")
    if pdir:
        pb_mod = _try_import("rds.doc.paper_basis")
        if pb_mod is not None and hasattr(pb_mod, "build_manuscript_view"):
            try:
                abs_m = pb_mod.build_manuscript_view(pdir).get("abstract") or {}
                if abs_m.get("present"):
                    abstract_status = {k: abs_m[k] for k in ("words", "sentences", "max_sent_words", "arxiv_chars", "band", "gauge") if k in abs_m}
                    if abs_m.get("band") == "overlong":
                        defects.append(f"ABSTRACT_OVERLONG: {abs_m['gauge']}")
                    elif abs_m.get("band") == "warn":
                        advisories.insert(0, f"ABSTRACT_LONG: {abs_m['gauge']}")
            except Exception:
                pass
        if (q_file := pdir / ".rds" / "user_questions.jsonl").is_file() and not root_open_qs:
            open_qs = [r for r in _doctor.read_jsonl_tail(q_file)[0] if isinstance(r, dict) and r.get("status") == "open"]
            if open_qs:
                root_open_qs = open_qs
                defects.insert(0, f"OPEN_USER_QUESTION: answer `{open_qs[0].get('id', 'Q')}` first ({str(open_qs[0].get('question', ''))[:72]})")
        if (dec_file := pdir / ".rds" / "decisions.jsonl").is_file():
            decisions_count = len(_doctor.read_jsonl_tail(dec_file)[0])
        if (next_md_p := pdir / ".rds" / "NEXT.md").is_file():
            nxt_lines = [ln.strip() for ln in next_md_p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()]
            paper_next_hint = " | ".join(ln for ln in nxt_lines if ln.startswith(("#", "- BLOCKING", "- NEXT")))[:220] or _first_line(next_md_p, 160)
        if (basis_p := pdir / ".rds" / "paper_basis.json").is_file():
            b_obj, g_obj = _read_json(basis_p) or {}, _read_json(pdir / ".rds" / "human_grant.json") or {}
            if g_obj.get("granted_by") != "human_turn" or g_obj.get("stale_after_recurate") or (
                g_obj.get("scope") != "copyedit" and g_obj.get("basis_sha16") != b_obj.get("basis_sha16")
            ):
                requires_human = True
                advisories.insert(0, "AWAITING_HUMAN_GRANT: show <=22L Chinese Card for Thesis/Foil sign-off")

    q_pdir, q_root, q_target, q_goal, q_prog = (
        _quote_cmd_path(pdir) if pdir else "", _quote_cmd_path(root),
        _quote_cmd_path(pdir or root), _quote_cmd_path(goal_path), _quote_cmd_path(prog_path),
    )
    if root_open_qs:
        requires_human = False
        next_cmd = f"rds pin resolve {root_open_qs[0].get('id', 'latest')} \"<answer>\" --target {q_root}"
    elif stall_info.get("flagged") and prog_path.is_file():
        leaves = (prog_summary or {}).get("ready_leaves") or []
        next_cmd = f"rds program split {q_prog}" + (f" --id {leaves[0]}" if leaves else "") + " --out-dir scratch/split"
    elif pdir and requires_human:
        next_cmd = f"rds paper curate {q_pdir}"
    elif panel:
        triage = panel.get("triage") if isinstance(panel.get("triage"), dict) else {}
        ev_cnt = int((triage.get("counts") or {}).get("fatal_or_major_evidence", 0))
        if triage.get("recommended_gate") == "return_to_experiment_loop" and ev_cnt > 0:
            defects.append(f"Gate 2 open: {ev_cnt} fatal/major [EVIDENCE] blocker(s)")
            requires_human = True
            next_cmd = f"rds program split {q_prog} --out-dir scratch/split" if prog_path.is_file() else f'rds ask --repo {q_root} "falsify evidence blocker"'
        else:
            next_cmd = f"rds gate {q_target} --milestone --no-sorry"
    elif pdir:
        next_cmd = f"rds gate {q_pdir} --milestone --no-sorry"
    elif prog_summary and prog_summary.get("next_probes"):
        next_cmd = f"probe: {prog_summary['next_probes'][0]}"
    elif prog_summary and prog_summary["ready_leaves"]:
        next_cmd = f"rds program split {q_prog} --id {prog_summary['ready_leaves'][0]} --out-dir scratch/split"
    elif prog_summary and prog_summary["unproven"]:
        next_cmd = f"rds program rollup {q_prog}"
    elif goal_path.is_file() and not prog_path.is_file():
        next_cmd = f"rds program split {q_goal} --out-dir scratch/split"
    else:
        next_cmd = "rds doctor --env --no-tasks"

    is_tool_repo = (root / "CHARTER.md").is_file() and (root / "scripts" / "check_routes.py").is_file()
    z01_pivot = None
    z01 = _try_import("rds.solve.zero_to_one")
    if z01 is not None and hasattr(z01, "inject_status_pivot_if_stalled"):
        try:
            z01_pivot = z01.inject_status_pivot_if_stalled(stall_info, session_pins_info, advisories, is_tool_repo=is_tool_repo)
        except Exception:
            z01_pivot = None

    fresh_prof = {**(_profile.load_profile() or {}), "vault": str(vault)} if vault is not None else None
    fresh = _doctor.scan_freshness(root, profile=fresh_prof)
    if fresh.get("stale"):
        advisories.insert(0, f"STALE_LEDGER: {fresh['summary_line']}")
        if fresh.get("ref_lag_hours", 0.0) >= 12.0 and len(fresh.get("newer_artifacts") or []) >= 2:
            defects.append(f"Stale top-level ledger: {fresh['summary_line']}")

    fr_info: dict = {}
    fr_mod = _try_import("rds.memory.frontier")
    if fr_mod is not None and hasattr(fr_mod, "frontier_freshness"):
        try:
            fr_info = fr_mod.frontier_freshness(root, profile=fresh_prof) or {}
        except Exception:
            pass
    if fr_info.get("stale"):
        advisories.append(f"STALE_FRONTIER: external frontier log is {fr_info['age_days']}d old (>{fr_info['stale_days']}d)")
    _profile.auto_upgrade_profile_if_safe()
    upg = _profile.check_upgrade_reinit()
    if upg.get("requires_human") and not _profile._is_on_dev_branch():
        advisories.insert(0, f"RDS upgrade ({upg['reason']}): `{upg['apply_cmd']}`")

    return {
        "project_root": str(root),
        "paper_dir": str(pdir) if pdir else None,
        "surface": {
            "goal": goal, "beliefs": beliefs, "has_results_json": results is not None,
            "polish_active": False, "paper_next": paper_next_hint,
            "decisions_logged": decisions_count, "abstract": abstract_status,
            "session_pins": session_pins_info, "state_glossary": state_glossary,
        },
        "program": prog_summary,
        "recent_runs": [],
        "stall": stall_info if stall_info.get("flagged") else None,
        "zero_to_one_pivot": z01_pivot,
        "cold_read": None,
        "gates": {
            "pitch_ready": None,
            "review_score_6": (panel or {}).get("consensus_score_6"),
            "review_gate": ((panel or {}).get("triage") or {}).get("recommended_gate") if panel else None,
            "advisor_verdict": None,
        },
        "freshness": fresh,
        "frontier": fr_info,
        "timeline": [],
        "hub": None,
        "domains": _state.DEFAULT_REGISTRAR.collect_domain_statuses(root),
        "upgrade_reinit": upg if (upg.get("requires_human") and not _profile._is_on_dev_branch()) else None,
        "top_defects": defects[:5],
        "advisories": advisories[:4],
        "requires_human": requires_human,
        "next_cmd": next_cmd,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-token 10-second project cockpit (`rds status`).")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--vault", type=Path, default=None)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--recover", action="store_true")
    ap.add_argument("--ai", action="store_true")
    ap.add_argument("--json", action="store_true")
    density = ap.add_mutually_exclusive_group()
    density.add_argument("--brief", action="store_true")
    density.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    if args.brief and not (args.ai or args.json):
        ap.error("--brief requires --ai (or --json)")
    if args.recover:
        hdr = render_recovery_header(args.target)
        if args.ai or args.json:
            print(json.dumps({"ok": True, "recovery_header": hdr, "pins": load_pins(args.target)}, ensure_ascii=False, separators=(",", ":")))
        else:
            sys.stdout.write(hdr)
        return 0
    st = collect_status(args.target, vault=args.vault, include_all=args.all)
    if args.ai or args.json:
        if args.brief and not args.verbose:
            wire = build_status_brief(st)
            buf = getattr(sys.stdout, "buffer", None)
            if buf is not None:
                buf.write(wire.encode("utf-8"))
                buf.flush()
            else:
                sys.stdout.write(wire)
            return 0
        print(json.dumps(st, ensure_ascii=False, separators=(",", ":")))
        return 0
    print(f"Project : {Path(st['project_root']).name}")
    if st["surface"]["goal"]:
        print(f"Goal    : {st['surface']['goal']}")
    if st["surface"]["beliefs"]:
        print(f"Beliefs : {st['surface']['beliefs']}")
    if st["surface"].get("abstract"):
        print(f"Abstract: {st['surface']['abstract']['gauge']}")
    if st["program"]:
        c = st["program"]["counts"]
        print(f"Program : confirmed={c['confirmed']} unproven={c['unproven']} falsified={c['falsified']} ood={c['out_of_domain']} ready={st['program']['ready_leaves']}")
    print(f"Gates   : review={st['gates']['review_score_6']} ({st['gates']['review_gate']})")
    if st.get("freshness", {}).get("stale"):
        print(f"Fresh   : STALE — {st['freshness']['summary_line']}")
    if st["top_defects"]:
        print("Defects : " + "; ".join(st["top_defects"]))
    if st["advisories"]:
        print("Hints   : " + "; ".join(st["advisories"]))
    print(f"Next    : {st['next_cmd']}  (requires_human={st['requires_human']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
