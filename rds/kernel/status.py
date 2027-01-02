"""Zero-token project status (`rds status`) & compaction-proof SessionPins (`rds pin`)."""

from __future__ import annotations
import argparse, hashlib, importlib, json, os, re, sys
from pathlib import Path
from typing import Any
sys.dont_write_bytecode = True
import rds.kernel.doctor as _doctor, rds.kernel.fs as _fs, rds.kernel.profile as _profile, rds.kernel.state as _state, rds.kernel.workspace as _ws

scan_freshness, REPO_ROOT = _doctor.scan_freshness, Path(__file__).resolve().parents[2]
BRIEF_LIMITS, BRIEF_MAX_BYTES = {"project": 32, "stage": 16, "state": 16, "next": 88, "blocker": 64}, 300
_SHELL_UNSAFE_RE, _TAIL_NUM_RE = re.compile(r'[\s&()^|<>;"\'`]'), re.compile(r"(\d+)$")
_PIN_KEYS = ("domain_profile", "locked_invariants", "active_goals", "open_user_questions", "closed_tombstones")
_is_safe_file = _fs.is_safe_project_file
_clean = lambda text, default="": " ".join((text or default).split()).strip()
_sha16_obj = lambda obj: hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
pins_path = lambda project_root: Path(project_root).resolve() / ".rds" / "session_pins.json"


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


def resolve_project_root(target: Path | None = None) -> tuple[Path, Path | None]:
    ws = _ws.discover_workspace(target)
    root = Path(ws["project_root"]).resolve()
    pdir = Path(ws["paper_dir"]).resolve() if ws.get("paper_dir") else ((root / "paper").resolve() if (root / "paper").is_dir() else None)
    return root, pdir


def _safe_write_text(path: Path, root: Path, content: str) -> None:
    root_r = root.resolve()
    _fs.assert_no_symlink_or_reparse(path, check_leaf=path.exists())
    if not path.parent.resolve().is_relative_to(root_r):
        raise ValueError(f"refusing path outside project root: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _next_id(items: list[dict[str, Any]], prefix: str) -> str:
    return f"{prefix}{max((int(m.group(1)) for it in items if (m := _TAIL_NUM_RE.search(str(it.get('id') or '')))), default=0) + 1:02d}"


def load_pins(target: Path | None = None) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    raw = _fs.read_json_safe(pp) if _is_safe_file(pp := pins_path(root), root) else None
    data = dict(raw) if isinstance(raw, dict) else {}
    prof = _ws.infer_project_profile(root, explicit=str(data.get("domain_profile") or ""))
    goals = list(data.get("active_goals") or [])
    if not goals and _is_safe_file(gp := root / "GOAL.md", root):
        goals = [s[:160] for ln in gp.read_text(encoding="utf-8-sig", errors="replace").splitlines() if len(s := ln.strip().lstrip("#>-* ").strip()) >= 6][:3]
    qs = [q for q in (data.get("open_user_questions") or []) if isinstance(q, dict)]
    seen = {str(q.get("id") or "") for q in qs if q.get("id")}
    mx_q = max((int(m.group(1)) for q in qs if (m := _TAIL_NUM_RE.search(str(q.get("id") or "")))), default=0)
    for ql in [root / ".rds" / "user_questions.jsonl", *([pdir / ".rds" / "user_questions.jsonl"] if pdir else [])]:
        if not _is_safe_file(ql, root):
            continue
        for row in _doctor.read_jsonl_tail(ql)[0]:
            qtxt, qid = str(row.get("question") or "").strip(), str(row.get("id") or "").strip()
            matched = (
                next((e for e in qs if qid and str(e.get("id") or "") == qid and (not qtxt or str(e.get("question") or "").strip() == qtxt)), None)
                or next((e for e in qs if qtxt and str(e.get("question") or "").strip() == qtxt), None)
            )
            if matched is not None:
                if row.get("status") == "answered" and matched.get("status") != "answered":
                    matched.update(status="answered", answer=row.get("answer") or "answered", answered_at=row.get("answered_at") or _fs.utc_now())
            elif qtxt:
                if not qid or qid in seen:
                    mx_q += 1
                    qid = f"Q{mx_q:02d}"
                elif m_n := _TAIL_NUM_RE.search(qid):
                    mx_q = max(mx_q, int(m_n.group(1)))
                qs.append({**row, "id": qid})
                seen.add(qid)
    out = {
        "schema": "rds.session_pins.v1", "project_root": str(root), "domain_profile": prof["profile"],
        "locked_invariants": [i for i in (data.get("locked_invariants") or []) if isinstance(i, dict) and i.get("active", True)],
        "active_goals": goals[:5], "open_user_questions": qs,
        "closed_tombstones": [t for t in (data.get("closed_tombstones") or []) if isinstance(t, dict)],
        "style_locks": list(data.get("style_locks") or ["lead_with_facts_no_sycophancy", "standard_terminology_zero_coinage"]),
        "active_ir_refs": [r for r in (data.get("active_ir_refs") or []) if isinstance(r, dict)],
    }
    out["pins_sha16"], out["updated_at"] = _sha16_obj({k: out[k] for k in _PIN_KEYS}), str(data.get("updated_at") or _fs.utc_now())
    return out


def save_pins(project_root: Path, pins: dict[str, Any]) -> dict[str, Any]:
    root = Path(project_root).resolve()
    pins["updated_at"], pins["pins_sha16"] = _fs.utc_now(), _sha16_obj({k: pins.get(k) for k in _PIN_KEYS})
    _safe_write_text(pins_path(root), root, json.dumps(pins, ensure_ascii=False, indent=2) + "\n")
    return pins


def _sync_qjsonl(root: Path, pdir: Path | None, qs: list[dict[str, Any]], *, existing_only: bool) -> None:
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in qs)
    for ql in [root / ".rds" / "user_questions.jsonl", *([pdir / ".rds" / "user_questions.jsonl"] if pdir and pdir.is_dir() else [])]:
        if not existing_only or ql.parent.is_dir():
            _safe_write_text(ql, root, body)


def add_invariant(target: Path | None, text: str, *, scope: str = "global", required_token: str = "") -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    if not (clean := _clean(text)):
        raise ValueError("invariant text must be non-empty")
    pins = load_pins(root)
    rec = {"id": _next_id(pins["locked_invariants"], "INV-"), "text": clean, "scope": scope, "required_token": required_token.strip(), "active": True, "created_at": _fs.utc_now()}
    pins["locked_invariants"].append(rec)
    save_pins(root, pins)
    return rec


def remove_invariant(target: Path | None, key: str) -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    pins, needle = load_pins(root), (key or "").strip().lower()
    rem = [i["id"] for i in pins["locked_invariants"] if str(i.get("id") or "").lower() == needle or (needle and needle in str(i.get("text") or "").lower())]
    pins["locked_invariants"] = [i for i in pins["locked_invariants"] if i.get("id") not in set(rem)]
    save_pins(root, pins)
    return {"ok": bool(rem), "removed": rem, "remaining": len(pins["locked_invariants"])}


def add_tombstone(target: Path | None, hypothesis: str, *, falsified_by: str, metric_summary: str = "", un_prune_trigger: str = "") -> dict[str, Any]:
    root, _ = resolve_project_root(target)
    if not (hyp := _clean(hypothesis)):
        raise ValueError("tombstone hypothesis must be non-empty")
    pins = load_pins(root)
    rec = {
        "id": _next_id(pins["closed_tombstones"], "TOMB-"), "hypothesis": hyp, "falsified_by": _clean(falsified_by, "empirical_probe"),
        "metric_summary": _clean(metric_summary), "un_prune_trigger": _clean(un_prune_trigger, "new structural mechanism overturning premise"), "closed_at": _fs.utc_now(),
    }
    pins["closed_tombstones"].append(rec)
    save_pins(root, pins)
    try:
        _state.record_mechanism_tombstone(
            root, mechanism_class=hyp, human_summary=rec["metric_summary"] or rec["un_prune_trigger"], evidence_refs=[rec["falsified_by"]],
            reopen_if=[rec["un_prune_trigger"]], hypothesis=hyp, falsified_by=rec["falsified_by"], un_prune_trigger=rec["un_prune_trigger"], tombstone_id=rec["id"],
        )
    except (OSError, ValueError):
        pass
    return rec


def add_question(target: Path | None, question: str) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    if not (q := _clean(question)):
        raise ValueError("question text must be non-empty")
    pins = load_pins(root)
    rec = {"id": _next_id(pins["open_user_questions"], "Q"), "question": q, "status": "open", "created_at": _fs.utc_now(), "answer": ""}
    pins["open_user_questions"].append(rec)
    save_pins(root, pins)
    _sync_qjsonl(root, pdir, pins["open_user_questions"], existing_only=False)
    return rec


def resolve_question(target: Path | None, qid: str, answer_summary: str) -> dict[str, Any]:
    root, pdir = resolve_project_root(target)
    pins, tid = load_pins(root), "" if (qid or "").strip() in ("", "latest") else (qid or "").strip()
    qs = pins["open_user_questions"]
    hit = next((r for r in (qs if tid else reversed(qs)) if (tid and r.get("id") == tid) or (not tid and r.get("status") == "open")), None)
    if hit is None:
        raise ValueError(f"no matching open question found for {qid!r}")
    hit.update(status="answered", answer=_clean(answer_summary, "answered"), answered_at=_fs.utc_now())
    save_pins(root, pins)
    _sync_qjsonl(root, pdir, qs, existing_only=True)
    return hit


def open_questions(target: Path | None = None) -> list[dict[str, Any]]:
    return [q for q in load_pins(target)["open_user_questions"] if q.get("status") == "open"]


def collect_pins_and_breaker_status(project_root: Path) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    pins = load_pins(project_root)
    open_qs = [q for q in (pins.get("open_user_questions") or []) if q.get("status") == "open"]
    summary = {
        "domain_profile": pins.get("domain_profile"), "pins_sha16": pins.get("pins_sha16"),
        "locked_invariants_count": len(pins.get("locked_invariants") or []),
        "open_questions_count": len(open_qs), "tombstones_count": len(pins.get("closed_tombstones") or []),
    }
    brk_msg = ""
    if callable(eval_fn := getattr(_try_import("rds.solve.supervisor"), "evaluate_runtime_breakers", None)):
        try:
            brk = eval_fn(project_root)
            if isinstance(brk, dict) and not brk.get("ok", True):
                brk_msg = f"RUNTIME_BREAKER: {', '.join(brk.get('trips') or [])} (failures={brk.get('total_failures')}, streak={brk.get('identical_bucket_streak')})"
        except Exception:
            pass
    return open_qs, summary, brk_msg


def render_recovery_header(target: Path | None = None) -> str:
    pins = load_pins(target)
    lines = [
        f"[RDS RECOVERY · profile={pins['domain_profile']} · pins={pins['pins_sha16']}]",
        *([f"- North Star: {pins['active_goals'][0][:130]}"] if pins["active_goals"] else []),
        *(f"- ANSWER FIRST [{q['id']}]: {str(q.get('question') or '')[:120]}" for q in pins["open_user_questions"] if q.get("status") == "open"),
        *(f"- LOCKED [{i['id']}]: {str(i.get('text') or '')[:120]}" for i in pins["locked_invariants"][:5]),
        *(f"- TOMBSTONE [{t['id']}] DO NOT REVIVE `{t['hypothesis'][:55]}`" for t in pins["closed_tombstones"][:3]),
    ]
    return "\n".join(lines[:15]) + "\n"


def byte_bpe_upper_bound(text: str) -> int:
    return len(text.encode("utf-8"))


def build_status_brief(st: dict) -> str:
    s = st if isinstance(st, dict) else {}
    surf, gates, fresh = (s.get(k) if isinstance(s.get(k), dict) else {} for k in ("surface", "gates", "freshness"))
    defects, pr_raw = (s.get("top_defects") if isinstance(s.get("top_defects"), list) else []), str(s.get("project_root") or "").strip()
    def_stage = "review" if gates.get("review_gate") else ("paper" if s.get("paper_dir") else ("explore" if surf.get("goal") else "init"))
    def_state = (
        "needs_human" if s.get("requires_human")
        else ("blocked" if defects else ("stalled" if s.get("stall") else ("stale" if fresh.get("stale") else ("advisory" if s.get("advisories") else "ok"))))
    )
    defs = {
        "project": Path(pr_raw).name if pr_raw else "", "stage": def_stage, "state": def_state,
        "next": str(s.get("next_cmd") or ""), "blocker": str(defects[0]) if defects else "",
    }
    fields = {k: (("" if s[k] is None else str(s[k])) if k in s else defs[k]) for k in BRIEF_LIMITS}
    out, trunc = {}, False
    for key, lim in BRIEF_LIMITS.items():
        used, chs = 0, []
        for ch in fields[key].encode("utf-8", errors="replace").decode("utf-8"):
            if used + (c := len(json.dumps(ch, ensure_ascii=False).encode("utf-8")) - 2) > lim:
                trunc = True
                break
            chs.append(ch)
            used += c
        out[key] = "".join(chs)
    out["truncated"] = trunc
    wire = json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n"
    if byte_bpe_upper_bound(wire) > BRIEF_MAX_BYTES:
        raise ValueError(f"Brief output exceeds byte budget: {byte_bpe_upper_bound(wire)} > {BRIEF_MAX_BYTES}")
    return wire


def _first_line(path: Path, limit: int = 160) -> str:
    if not path.is_file():
        return ""
    return next((s[:limit] for r in path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if len(s := r.strip().lstrip("#>-* ").strip()) >= 6), "")


def _quote_cmd(p: Path | str) -> str:
    s = str(p)
    return '"' + s.replace('"', '\\"') + '"' if _SHELL_UNSAFE_RE.search(s) else s


def collect_status(target: Path | None = None, *, vault: Path | None = None, include_all: bool = False) -> dict:
    del include_all
    ws = _ws.discover_workspace(target)
    root, pdir, goal_p = Path(ws["project_root"]), (Path(ws["paper_dir"]) if ws.get("paper_dir") else None), Path(ws["project_root"]) / "GOAL.md"
    goal, beliefs = _first_line(goal_p), (_first_line(root / "BELIEFS.md") or _first_line(root / "NOTEBOOK.md") or _first_line(root / "STATUS.md"))
    panel = _fs.read_json_safe(Path(ws["latest_panel"]), reject_links=True) if ws.get("latest_panel") else None
    glossary: Any = ""
    if (root / ".rds" / "state.json").is_file():
        try:
            glossary = _state.render_active_glossary(_state.load_state(root))
        except Exception:
            pass
    defects, advisories, stall_info = [], [], {"flagged": False, "run": [], "family": ""}
    if (lp := root / "ledger" / "experiments.jsonl").is_file():
        lrows, trunc = _doctor.read_jsonl_tail(lp)
        if trunc:
            advisories.append("LEDGER_SCAN_TRUNCATED")
        if callable(chk := getattr(_try_import("rds.solve.symbolic"), "check_stall_history", None)):
            stall_info = chk(lrows)
            if stall_info.get("flagged"):
                defects.append(f"Tuning stall on `{stall_info['family']}` (span={stall_info['span']})")
    if (pp := root / "program.json").is_file():
        prog = _fs.read_json_safe(pp, reject_links=True)
        if not isinstance(prog, dict) or not str(prog.get("north_star") or "").strip() or not prog.get("propositions"):
            defects.append("program.json missing north_star or propositions")
    if goal_p.is_file() and _doctor.find_goal_gate_lines(goal_p.read_text(encoding="utf-8-sig", errors="replace")):
        advisories.append("GOAL.md mixes process gates with scientific north star")
    open_qs, pins_info, brk_msg = collect_pins_and_breaker_status(root)
    if brk_msg:
        defects.insert(0, brk_msg)
    if open_qs:
        defects.insert(0, f"OPEN_USER_QUESTION: answer `{open_qs[0].get('id', 'Q')}` first ({str(open_qs[0].get('question', ''))[:72]})")
    fresh_prof = {**(_profile.load_profile() or {}), "vault": str(vault)} if vault is not None else None
    fresh = _doctor.scan_freshness(root, profile=fresh_prof)
    if fresh.get("stale"):
        advisories.insert(0, f"STALE_LEDGER: {fresh['summary_line']}")
    fr_info: dict = {}
    if callable(ff := getattr(_try_import("rds.memory.frontier"), "frontier_freshness", None)):
        try:
            fr_info = ff(root, profile=fresh_prof) or {}
        except Exception:
            pass
    if fr_info.get("stale"):
        advisories.append(f"STALE_FRONTIER: {fr_info['age_days']}d old (>{fr_info['stale_days']}d)")
    next_cmd = (
        f'rds pin resolve {open_qs[0].get("id", "latest")} "<answer>" --target {_quote_cmd(root)}' if open_qs
        else (f"rds gate {_quote_cmd(pdir)} --milestone --no-sorry" if pdir else "rds memory graph pack")
    )
    has_res = _fs.read_json_safe(root / "RESULTS.json", reject_links=True) is not None
    return {
        "project_root": str(root), "paper_dir": str(pdir) if pdir else None,
        "surface": {"goal": goal, "beliefs": beliefs, "has_results_json": has_res, "session_pins": pins_info, "state_glossary": glossary},
        "program": None, "stall": stall_info if stall_info.get("flagged") else None,
        "gates": {"review_score_6": (panel or {}).get("consensus_score_6"), "review_gate": ((panel or {}).get("triage") or {}).get("recommended_gate") if panel else None},
        "freshness": fresh, "frontier": fr_info, "domains": _state.DEFAULT_REGISTRAR.collect_domain_statuses(root),
        "top_defects": defects[:5], "advisories": advisories[:4], "requires_human": False, "next_cmd": next_cmd,
    }


def _extract_pin_globals(argv: list[str]) -> tuple[Path | None, bool, list[str]]:
    target, want_json, rest, i = None, False, [], 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--json":
            want_json, i = True, i + 1
        elif tok == "--target" and i + 1 < len(argv):
            target, i = Path(argv[i + 1]), i + 2
        elif tok.startswith("--target="):
            target, i = Path(tok.split("=", 1)[1]), i + 1
        else:
            rest.append(tok)
            i += 1
    return target, want_json, rest


def main_pin(argv: list[str] | None = None) -> int:
    target, want_json, cleaned = _extract_pin_globals(list(sys.argv[1:] if argv is None else argv))
    ap = argparse.ArgumentParser(prog="rds pin", description="Compaction-proof SessionPins manager.")
    sub = ap.add_subparsers(dest="subcmd")
    p_add = sub.add_parser("add")
    p_add.add_argument("text")
    for fl, df in (("--scope", "global"), ("--token", "")):
        p_add.add_argument(fl, default=df)
    sub.add_parser("rm").add_argument("key")
    sub.add_parser("question").add_argument("text")
    p_res = sub.add_parser("resolve")
    p_res.add_argument("qid")
    p_res.add_argument("answer")
    p_tb = sub.add_parser("tombstone")
    p_tb.add_argument("hypothesis")
    for fl, df in (("--by", "empirical_probe"), ("--metric", ""), ("--unprune", "")):
        p_tb.add_argument(fl, default=df)
    sub.add_parser("profile").add_argument("profile", choices=_ws.PROJECT_PROFILES)
    sub.add_parser("show")
    sub.add_parser("recover")
    args = ap.parse_args(cleaned)
    sc = args.subcmd or "show"
    try:
        if sc == "recover":
            hdr = render_recovery_header(target)
            print(json.dumps({"ok": True, "header": hdr}, ensure_ascii=False) if want_json else hdr, end="\n" if want_json else "")
            return 0
        if sc == "profile":
            root, _ = resolve_project_root(target)
            res: Any = save_pins(root, {**load_pins(root), "domain_profile": args.profile})
        else:
            res = {
                "add": lambda: add_invariant(target, args.text, scope=args.scope, required_token=args.token),
                "rm": lambda: remove_invariant(target, args.key),
                "question": lambda: add_question(target, args.text),
                "resolve": lambda: resolve_question(target, args.qid, args.answer),
                "tombstone": lambda: add_tombstone(target, args.hypothesis, falsified_by=args.by, metric_summary=args.metric, un_prune_trigger=args.unprune),
            }.get(sc, lambda: load_pins(target))()
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) if want_json else f"rds pin: {exc}", file=sys.stdout if want_json else sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-token project status (`rds status`).")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--vault", type=Path, default=None)
    for fl in ("--all", "--recover", "--ai", "--json"):
        ap.add_argument(fl, action="store_true")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--brief", action="store_true")
    grp.add_argument("--verbose", action="store_true")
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
        out_s = build_status_brief(st) if (args.brief and not args.verbose) else (json.dumps(st, ensure_ascii=False, separators=(",", ":")) + "\n")
        if hasattr(sys.stdout, "buffer"):
            sys.stdout.buffer.write(out_s.encode("utf-8"))
            sys.stdout.buffer.flush()
        else:
            sys.stdout.write(out_s)
        return 0
    print(f"Project : {Path(st['project_root']).name}")
    for lbl, val in (("Goal   ", st["surface"]["goal"]), ("Defects", "; ".join(st["top_defects"])), ("Hints  ", "; ".join(st["advisories"]))):
        if val:
            print(f"{lbl} : {val}")
    print(f"Next    : {st['next_cmd']}  (requires_human={st['requires_human']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
