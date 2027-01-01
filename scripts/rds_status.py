"""Zero-token 10-second Decision Card cockpit (`rds status`): GOAL/program/stall/paper pulse and next runnable command."""

from __future__ import annotations

import argparse
import heapq
import importlib.util
import json
import os
import re
import stat
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from doctor import find_goal_gate_lines, read_jsonl_tail  # noqa: E402
import rds_freshness  # noqa: E402
import rds_frontier  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_workspace  # noqa: E402
import rds_zero_to_one as _rz1  # noqa: E402

BRIEF_LIMITS: dict[str, int] = {
    "project": 32,
    "stage": 16,
    "state": 16,
    "next": 88,
    "blocker": 64,
}
BRIEF_MAX_BYTES = 300


def byte_bpe_upper_bound(text: str) -> int:
    """Deterministic UTF-8 byte upper bound for byte-level BPE tokenizers without expanding normalization."""
    return len(text.encode("utf-8"))


def _extract_brief_fields(st: dict) -> dict[str, str]:
    surface = st.get("surface") if isinstance(st.get("surface"), dict) else {}
    gates = st.get("gates") if isinstance(st.get("gates"), dict) else {}
    fresh = st.get("freshness") if isinstance(st.get("freshness"), dict) else {}
    defects = st.get("top_defects") if isinstance(st.get("top_defects"), list) else []

    if "project" in st: project = "" if st["project"] is None else str(st["project"])
    else:
        raw_root = str(st.get("project_root") or "").strip()
        project = Path(raw_root).name if raw_root else ""

    if "stage" in st: stage = "" if st["stage"] is None else str(st["stage"])
    elif surface.get("polish_active"): stage = "polish"
    elif gates.get("review_gate") or gates.get("review_score_6") is not None: stage = "review"
    elif st.get("paper_dir") and gates.get("pitch_ready") is not None: stage = "paper"
    elif st.get("paper_dir"): stage = "pitch"
    elif st.get("program"): stage = "program"
    elif surface.get("goal"): stage = "explore"
    else: stage = "init"

    if "state" in st: state = "" if st["state"] is None else str(st["state"])
    elif st.get("requires_human"): state = "needs_human"
    elif defects: state = "blocked"
    elif st.get("stall"): state = "stalled"
    elif fresh.get("stale"): state = "stale"
    elif st.get("advisories"): state = "advisory"
    else: state = "ok"

    nxt = ("" if st["next"] is None else str(st["next"])) if "next" in st else str(st.get("next_cmd") or "")
    blocker = ("" if st["blocker"] is None else str(st["blocker"])) if "blocker" in st else (str(defects[0]) if defects else "")
    return {"project": project, "stage": stage, "state": state, "next": nxt, "blocker": blocker}


def build_status_brief(st: dict) -> str:
    """Serialize compact status projection <=300 UTF-8 bytes including trailing LF (worst-case 294B)."""
    fields = _extract_brief_fields(st if isinstance(st, dict) else {})
    out: dict[str, object] = {}
    truncated = False
    for key, limit in BRIEF_LIMITS.items():
        raw_val = fields.get(key) or ""
        safe_val = raw_val.encode("utf-8", errors="replace").decode("utf-8")
        used = 0
        chars: list[str] = []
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


def _load_hub_md_mod():
    ops_dir = REPO_ROOT / "extras" / "ops"
    p = ops_dir / "research_hub_md.py"
    if not p.is_file():
        return None
    if str(ops_dir) not in sys.path:
        sys.path.insert(0, str(ops_dir))
    spec = importlib.util.spec_from_file_location("_rds_st_hub_md", p)
    if not spec or not spec.loader:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_hub_projection(root: Path, *, vault: Path | None = None, include_all: bool = False) -> dict | None:
    eff_vault = vault
    if eff_vault is None:
        raw = rds_profile.profile_str("vault", "").strip()
        eff_vault = Path(raw).expanduser() if raw else None
    if eff_vault is None or not eff_vault.is_dir():
        return None
    mod = _load_hub_md_mod()
    if mod is None:
        return None
    state = mod.load_hub_state(eff_vault)
    if not state:
        return None
    return mod.summarize_hub_for_ai(state, project_root=root, include_all=include_all)


def _load_gate_mod(name: str):
    return rds_fs_util.load_gate_module(REPO_ROOT, name, prefix="_rds_st_")


def _first_line(path: Path, limit: int = 160) -> str:
    if not path.is_file():
        return ""
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = raw.strip().lstrip("#>-* ").strip()
        if len(s) >= 6:
            return s[:limit]
    return ""


def _is_reparse_or_symlink(st: os.stat_result) -> bool:
    return rds_fs_util.stat_is_reparse_or_link(st)


def _read_json(path: Path | None, *, max_bytes: int = 2 * 1024 * 1024) -> dict | None:
    return rds_fs_util.read_json_safe(path, max_bytes=max_bytes, reject_links=True)


def _is_regular_non_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
        return (not _is_reparse_or_symlink(st)) and stat.S_ISREG(st.st_mode)
    except OSError:
        return False


def _scan_recent_run_states(root: Path, *, max_runs: int = 5, max_scan_entries: int = 200) -> dict:
    """Read-only bounded heap scan of up to `max_runs` newest runs/*/run_state.json (<=256 KB, skips symlinks)."""
    limit, entry_cap = max(0, int(max_runs)), max(1, int(max_scan_entries))
    runs_dir = root / "runs"
    out: dict[str, list] = {"recent_runs": [], "advisories": [], "defects": []}
    if limit == 0:
        return out
    try:
        rst = os.lstat(runs_dir)
        if _is_reparse_or_symlink(rst):
            out["advisories"].append("SYMLINK_RUN_STATE: runs directory is a symlink/reparse point; skipped")
            return out
        if not stat.S_ISDIR(rst.st_mode):
            return out
    except OSError:
        return out

    heap: list[tuple[int, str, str, str]] = []
    symlink_notes: list[str] = []
    scanned, truncated = 0, False
    try:
        with os.scandir(runs_dir) as it:
            for ent in it:
                if scanned >= entry_cap:
                    truncated = True
                    break
                scanned += 1
                try:
                    dst = os.lstat(ent.path)
                    if ent.is_symlink() or _is_reparse_or_symlink(dst):
                        if len(symlink_notes) < limit:
                            symlink_notes.append(f"SYMLINK_RUN_STATE: runs/{ent.name} is a symlink/reparse point; skipped")
                        continue
                    if not stat.S_ISDIR(dst.st_mode):
                        continue
                    spath = Path(ent.path) / "run_state.json"
                    try:
                        fst = os.lstat(spath)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        item = (dst.st_mtime_ns, ent.name, ent.path, "unreadable")
                        if len(heap) < limit: heapq.heappush(heap, item)
                        elif item[:2] > heap[0][:2]: heapq.heapreplace(heap, item)
                        continue
                    if _is_reparse_or_symlink(fst):
                        if len(symlink_notes) < limit:
                            symlink_notes.append(f"SYMLINK_RUN_STATE: runs/{ent.name}/run_state.json is a symlink/reparse point; skipped")
                        continue
                    kind = "non_regular" if not stat.S_ISREG(fst.st_mode) else ("oversized" if fst.st_size > 256 * 1024 else "ok")
                    item = (fst.st_mtime_ns, ent.name, ent.path, kind)
                    if len(heap) < limit: heapq.heappush(heap, item)
                    elif item[:2] > heap[0][:2]: heapq.heapreplace(heap, item)
                except OSError:
                    continue
    except OSError:
        return out

    if truncated:
        out["advisories"].append(f"RUN_SCAN_TRUNCATED: runs/ exceeds {entry_cap} entries; scanned first {entry_cap} entries")
    out["advisories"].extend(symlink_notes)

    for _, name, rpath_s, kind in sorted(heap, key=lambda x: (x[0], x[1]), reverse=True):
        rdir = Path(rpath_s)
        if kind != "ok":
            out["defects"].append(f"UNVERIFIABLE_RUN_STATE: {name} has {kind} run_state.json")
            continue
        data = _read_json(rdir / "run_state.json", max_bytes=256 * 1024)
        if data is None:
            out["defects"].append(f"UNVERIFIABLE_RUN_STATE: {name} has corrupt or unreadable run_state.json")
            continue
        run_id = str(data.get("run_id") or rdir.name).strip() or rdir.name
        state = str(data.get("state") or "").strip().upper()
        if state not in ("SEALED", "ACTIVE", "TERMINAL"):
            out["defects"].append(f"UNVERIFIABLE_RUN_STATE: {run_id} has invalid state {state!r}")
            continue
        term = str(data.get("terminal_status") or "").strip().lower()
        if state == "TERMINAL" and not term:
            meta = _read_json(rdir / "run_meta.json", max_bytes=256 * 1024)
            term = str((meta or {}).get("terminal_status") or "").strip().lower()
        has_cal = _is_regular_non_symlink(rdir / "calibration.json")
        out["recent_runs"].append({"run_id": run_id, "state": state, "terminal_status": term, "calibrated": has_cal})
        if state == "TERMINAL" and term == "succeeded" and not has_cal:
            out["advisories"].append(f"UNCALIBRATED_RUN: {run_id} reached TERMINAL without calibration.json; run rds program calibrate --run-spec runs/{rdir.name}")
        elif state == "TERMINAL" and term == "abandoned":
            out["advisories"].append(f"ABANDONED_RUN: {run_id} abandoned after lease/process loss; inspect or start a new run dir")
        elif state == "TERMINAL" and term == "tampered":
            out["defects"].append(f"TAMPERED_RUN: {run_id} failed post-run eval_files integrity verification")
    return out


_SHELL_UNSAFE_RE = re.compile(r'[\s&()^|<>;"\'`]')


def _quote_cmd_path(path: Path | str) -> str:
    s = str(path)
    return '"' + s.replace('"', '\\"') + '"' if _SHELL_UNSAFE_RE.search(s) else s


def collect_status(target: Path | None = None, *, vault: Path | None = None, include_all: bool = False) -> dict:
    ws = rds_workspace.discover_workspace(target)
    root = Path(ws["project_root"])
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else None

    goal_path = root / "GOAL.md"
    goal = _first_line(goal_path)
    beliefs = _first_line(root / "BELIEFS.md") or _first_line(root / "NOTEBOOK.md") or _first_line(root / "STATUS.md")
    results = _read_json(root / "RESULTS.json")
    pitch = _read_json(Path(ws["latest_pitch"])) if ws.get("latest_pitch") else None
    panel = _read_json(Path(ws["latest_panel"])) if ws.get("latest_panel") else None
    advisor = _read_json(Path(ws["latest_advisor"])) if ws.get("latest_advisor") else None

    prog_path = root / "program.json"
    prog_summary: dict | None = None
    stall_info: dict = {"flagged": False, "run": [], "family": ""}
    defects: list[str] = []
    advisories: list[str] = []
    requires_human = False
    next_cmd = ""

    if prog_path.is_file():
        prog_mod = _load_gate_mod("program")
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
            "ok": chk["ok"],
            "counts": roll["counts"],
            "ready_leaves": roll["ready_leaves"][:6],
            "unproven": [u["id"] for u in roll["unproven_nodes"][:6]],
            "next_probes": next_probes,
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

    run_scan = _scan_recent_run_states(root, max_runs=5)
    for d in run_scan["defects"]:
        if d not in defects:
            defects.append(d)
    for adv in run_scan["advisories"]:
        if adv not in advisories:
            advisories.append(adv)

    ledger_path = root / "ledger" / "experiments.jsonl"
    if ledger_path.is_file():
        dsp = _load_gate_mod("data_shortcut_probe")
        lrows, ledger_trunc = read_jsonl_tail(ledger_path)
        if ledger_trunc:
            advisories.append("LEDGER_SCAN_TRUNCATED: ledger/experiments.jsonl exceeded 2 MiB / 2,000-line bound; stall check scanned newest tail only")
        stall_info = dsp.check_stall_history(lrows)
        if stall_info.get("flagged"):
            defects.append(f"Tuning stall detected on `{stall_info['family']}` (span={stall_info['span']}, runs={stall_info['run']})")
        if stall_info.get("boomerang"):
            advisories.append(
                f"ASYMMETRIC_PATIENCE_CHECK: `{stall_info['family']}` shows limited change on comparable evals "
                f"after a 1-shot `{stall_info['challenger']}` attempt; verify valid falsification vs engineering blocker."
            )

    if goal_path.is_file():
        gtxt = goal_path.read_text(encoding="utf-8-sig", errors="replace")
        if find_goal_gate_lines(gtxt):
            advisories.append("GOAL.md mixes process gates with scientific north star; keep gates in RDS interlocks/calibrators")

    if panel:
        _tri = panel.get("triage") if isinstance(panel.get("triage"), dict) else {}
        _pacc = _tri.get("patch_accumulation") if isinstance(_tri.get("patch_accumulation"), dict) else {}
        if _pacc.get("triggered") or _tri.get("advisor_recommended"):
            p_mt = Path(ws["latest_panel"]).stat().st_mtime_ns if ws.get("latest_panel") and Path(ws["latest_panel"]).is_file() else 0
            a_mt = Path(ws["latest_advisor"]).stat().st_mtime_ns if ws.get("latest_advisor") and Path(ws["latest_advisor"]).is_file() else 0
            if a_mt < p_mt:
                advisories.append(f"ADVISOR_RECOMMENDED: patch accumulation detected; run `rds review {_quote_cmd_path(pdir or root)} --mode advisor --compact`")

    paper_next_hint, decisions_count, abstract_status = "", 0, None
    root_open_qs, session_pins_info = [], {}
    try:
        import rds_session_pins as _rsp
        root_open_qs, session_pins_info, brk_msg = _rsp.collect_pins_and_breaker_status(root)
        if brk_msg:
            defects.insert(0, brk_msg)
    except Exception:
        pass
    if not root_open_qs and (root_qf := root / ".rds" / "user_questions.jsonl").is_file():
        root_open_qs = [r for r in read_jsonl_tail(root_qf)[0] if isinstance(r, dict) and r.get("status") == "open"]
    if root_open_qs:
        defects.insert(0, f"OPEN_USER_QUESTION: answer `{root_open_qs[0].get('id', 'Q')}` first ({str(root_open_qs[0].get('question', ''))[:72]})")
    if pdir:
        try:
            import rds_paper_cockpit as _rpc_st
            abs_m = _rpc_st.build_manuscript_view(pdir).get("abstract") or {}
            if abs_m.get("present"):
                abstract_status = {
                    k: abs_m[k] for k in ("words", "sentences", "max_sent_words", "arxiv_chars", "band", "gauge") if k in abs_m
                }
                if abs_m.get("band") == "overlong":
                    defects.append(f"ABSTRACT_OVERLONG: {abs_m['gauge']}")
                elif abs_m.get("band") == "warn":
                    advisories.insert(0, f"ABSTRACT_LONG: {abs_m['gauge']}")
        except Exception:
            pass
        q_file = pdir / ".rds" / "user_questions.jsonl"
        if q_file.is_file() and not root_open_qs:
            open_qs = [r for r in read_jsonl_tail(q_file)[0] if isinstance(r, dict) and r.get("status") == "open"]
            if open_qs:
                root_open_qs = open_qs
                defects.insert(0, f"OPEN_USER_QUESTION: answer `{open_qs[0].get('id', 'Q')}` first ({str(open_qs[0].get('question', ''))[:72]})")
        dec_file = pdir / ".rds" / "decisions.jsonl"
        if dec_file.is_file():
            decisions_count = len(read_jsonl_tail(dec_file)[0])
        next_md_p = pdir / ".rds" / "NEXT.md"
        if next_md_p.is_file():
            nxt_lines = [ln.strip() for ln in next_md_p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()]
            paper_next_hint = " | ".join(ln for ln in nxt_lines if ln.startswith(("#", "- BLOCKING", "- NEXT")))[:220] or _first_line(next_md_p, 160)
        grant_p = pdir / ".rds" / "human_grant.json"
        basis_p = pdir / ".rds" / "paper_basis.json"
        if basis_p.is_file():
            b_obj = _read_json(basis_p) or {}
            g_obj = _read_json(grant_p) or {}
            if g_obj.get("granted_by") != "human_turn" or g_obj.get("stale_after_recurate") or (
                g_obj.get("scope") != "copyedit" and g_obj.get("basis_sha16") != b_obj.get("basis_sha16")
            ):
                requires_human = True
                advisories.insert(
                    0,
                    "AWAITING_HUMAN_GRANT: show <=22L Chinese Card for Thesis/Foil sign-off; autonomously compress proofs & stage .rds/candidates/wave1/ (do not idle)",
                )
    q_pdir = _quote_cmd_path(pdir) if pdir else ""
    q_root = _quote_cmd_path(root)
    q_target = _quote_cmd_path(pdir or root)
    q_goal = _quote_cmd_path(goal_path)
    q_prog = _quote_cmd_path(prog_path)
    if root_open_qs:
        requires_human = False
        next_cmd = f"rds pin resolve {root_open_qs[0].get('id', 'latest')} \"<answer>\" --target {q_root}"
    elif stall_info.get("flagged") and prog_path.is_file():
        leaves = (prog_summary or {}).get("ready_leaves") or []
        target_prop = leaves[0] if leaves else ""
        next_cmd = f"rds program split {q_prog}" + (f" --id {target_prop}" if target_prop else "") + " --out-dir scratch/split"
    elif pdir and requires_human:
        next_cmd = f"rds paper curate {q_pdir}"
    elif pdir and not pitch:
        next_cmd = f"rds pitch {q_pdir}"
    elif panel:
        triage = panel.get("triage") if isinstance(panel.get("triage"), dict) else {}
        gate = triage.get("recommended_gate")
        ev_cnt = int((triage.get("counts") or {}).get("fatal_or_major_evidence", 0))
        if gate == "return_to_experiment_loop" and ev_cnt > 0:
            defects.append(f"Gate 2 open: {ev_cnt} fatal/major [EVIDENCE] blocker(s)")
            requires_human = True
            next_cmd = f"rds program split {q_prog} --out-dir scratch/split" if prog_path.is_file() else f'rds ask --repo {q_root} "falsify evidence blocker"'
        elif ws.get("polish_snapshot"):
            next_cmd = f"rds polish-check {q_target} --compare --json"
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
        next_cmd = "rds formal --mode solve"

    hub_proj = _load_hub_projection(root, vault=vault, include_all=include_all)
    cur_proj = (hub_proj or {}).get("current_project") if isinstance(hub_proj, dict) else None
    is_tool_repo = (
        isinstance(cur_proj, dict)
        and (cur_proj.get("role") == "tool" or cur_proj.get("mode") == "tool")
    ) or ((root / "CHARTER.md").is_file() and (root / "scripts" / "check_routes.py").is_file())
    if is_tool_repo and next_cmd == "rds formal --mode solve":
        next_cmd = "rds doctor --env --no-tasks"
    z01_pivot = _rz1.inject_status_pivot_if_stalled(stall_info, session_pins_info, advisories, is_tool_repo=is_tool_repo)

    fresh_prof = {**(rds_profile.load_profile() or {}), "vault": str(vault)} if vault is not None else None
    fresh = rds_freshness.scan_freshness(root, profile=fresh_prof)
    if fresh.get("stale"):
        advisories.insert(0, f"STALE_LEDGER: {fresh['summary_line']}")
        if fresh.get("ref_lag_hours", 0.0) >= 12.0 and len(fresh.get("newer_artifacts") or []) >= 2:
            defects.append(f"Stale top-level ledger: {fresh['summary_line']}")
    if fresh.get("hub_stale"):
        advisories.append("STALE_HUB: Vault hub_state.json lags newest project evidence; refresh via `rds hub`")
    tl = rds_frontier.build_timeline(root, profile=fresh_prof, hours=72, limit=8)
    fr_info = tl.get("frontier_freshness") or {}
    if fr_info.get("stale"):
        advisories.append(
            f"STALE_FRONTIER: external frontier log is {fr_info['age_days']}d old (>{fr_info['stale_days']}d); run `rds frontier scan --days 90 --query \"...\"`"
        )
    rds_profile.auto_upgrade_profile_if_safe()
    upg = rds_profile.check_upgrade_reinit()
    if upg.get("requires_human") and not rds_profile._is_on_dev_branch():
        advisories.insert(
            0,
            f"RDS upgrade ({upg['reason']}): guide researcher through delta re-init (`{upg['apply_cmd']}`)",
        )

    return {
        "project_root": str(root),
        "paper_dir": str(pdir) if pdir else None,
        "surface": {
            "goal": goal,
            "beliefs": beliefs,
            "has_results_json": results is not None,
            "polish_active": bool(ws.get("polish_snapshot")),
            "paper_next": paper_next_hint,
            "decisions_logged": decisions_count,
            "abstract": abstract_status,
            "session_pins": session_pins_info,
        },
        "program": prog_summary,
        "recent_runs": run_scan["recent_runs"],
        "stall": stall_info if stall_info.get("flagged") else None,
        "zero_to_one_pivot": z01_pivot,
        "cold_read": None,
        "gates": {
            "pitch_ready": bool((pitch or {}).get("pitch", {}).get("ready_to_draft")) if pitch else None,
            "review_score_6": (panel or {}).get("consensus_score_6"),
            "review_gate": ((panel or {}).get("triage") or {}).get("recommended_gate") if panel else None,
            "advisor_verdict": (advisor or {}).get("consensus_verdict") if advisor else None,
        },
        "freshness": fresh,
        "frontier": fr_info,
        "timeline": tl.get("events") or [],
        "hub": hub_proj,
        "upgrade_reinit": upg if (upg.get("requires_human") and not rds_profile._is_on_dev_branch()) else None,
        "top_defects": defects[:5],
        "advisories": advisories[:4],
        "requires_human": requires_human,
        "next_cmd": next_cmd,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-token 10-second project cockpit (`rds status`).")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--vault", type=Path, default=None, help="Optional vault path to read canonical `.rds/hub_state.json`")
    ap.add_argument("--all", action="store_true", help="Include all active RDS projects from canonical `hub_state.json`")
    ap.add_argument("--recover", action="store_true", help="Emit <=15-line post-compaction Locked Constraint Header")
    ap.add_argument("--ai", action="store_true", help="Emit compact JSON pulse synced with `hub_state.json`")
    ap.add_argument("--json", action="store_true", help="Alias for --ai")
    density = ap.add_mutually_exclusive_group()
    density.add_argument("--brief", action="store_true", help="With --ai/--json, emit <=300 UTF-8 byte brief JSON")
    density.add_argument("--verbose", action="store_true", help="With --ai/--json, emit full status JSON")
    args = ap.parse_args(argv)
    if args.brief and not (args.ai or args.json):
        ap.error("--brief requires --ai (or --json)")
    if args.recover:
        import rds_session_pins as _rsp
        hdr = _rsp.render_recovery_header(args.target)
        if args.ai or args.json:
            print(json.dumps({"ok": True, "recovery_header": hdr, "pins": _rsp.load_pins(args.target)}, ensure_ascii=False, separators=(",", ":")))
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
        print(
            f"Program : confirmed={c['confirmed']} unproven={c['unproven']} falsified={c['falsified']} "
            f"ood={c['out_of_domain']} ready={st['program']['ready_leaves']}"
        )
    print(f"Gates   : pitch={st['gates']['pitch_ready']} | review={st['gates']['review_score_6']} ({st['gates']['review_gate']})")
    if st.get("hub"):
        h = st["hub"]
        cmp = h.get("compute") or {}
        print(
            f"Hub     : synced {h.get('generated_at')} | projects={h.get('active_projects')} | "
            f"Colab={cmp.get('colab_cu')} CU (run={cmp.get('running_total')}/q={cmp.get('queued_total')}) | alerts={len(h.get('quota_alerts') or [])}"
        )
        if args.all and h.get("all_projects"):
            for pr in h["all_projects"]:
                print(f"  - {pr['name']} ({pr['mode']}): {pr['focus'] or pr['paper_gate'] or '—'}")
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
