"""Zero-token project cockpit (`rds status`): one-screen pulse and single recommended next step."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import rds_workspace  # noqa: E402


def _read_json(path_str: str | None) -> dict[str, Any] | None:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _active_sessions(project_root: Path) -> list[dict[str, Any]]:
    try:
        import sessions  # noqa: E402

        items = sessions.list_active(project_root) if hasattr(sessions, "list_active") else []
        return list(items) if isinstance(items, list) else []
    except Exception:
        return []


def compute_status(start: Path | None = None) -> dict[str, Any]:
    """Inspect current research/paper state and derive the single clearest next action."""
    ws = rds_workspace.discover_workspace(start)
    root = Path(ws["project_root"])
    pitch_data = _read_json(ws["latest_pitch"])
    panel_data = _read_json(ws["latest_panel"])
    compare_data = _read_json(ws["latest_compare"])
    active_sess = _active_sessions(root)

    gates: dict[str, Any] = {"gate1_pitch": None, "gate2_review": None, "gate3_compare": None}
    if pitch_data and isinstance(pitch_data.get("pitch"), dict):
        p = pitch_data["pitch"]
        gates["gate1_pitch"] = {
            "ready_to_draft": bool(p.get("ready_to_draft", False)),
            "packaging_risk": p.get("packaging_risk", "none"),
            "exhibit_gaps": len(p.get("exhibit_gaps") or []),
            "plain_essence": str(p.get("plain_essence") or "")[:140],
        }
    if panel_data:
        stop = panel_data.get("stop_signal") or {}
        triage = panel_data.get("triage") or {}
        revs = [r for r in (panel_data.get("reviews") or []) if isinstance(r, dict) and r.get("ok")]
        scores = [f"{r.get('persona')}:{r.get('score_6')}/6" for r in revs]
        gates["gate2_review"] = {
            "scores": scores,
            "round": stop.get("round_number"),
            "ready_to_freeze": bool(stop.get("ready_to_freeze", False)),
            "recommended_gate": triage.get("recommended_gate") or ("ready_to_freeze" if stop.get("ready_to_freeze") else "polish_only"),
            "evidence_blockers": len(triage.get("evidence_blockers") or []),
            "story_prose_blockers": len(triage.get("story_prose_blockers") or []),
        }
    if compare_data:
        gates["gate3_compare"] = {
            "votes": compare_data.get("votes") or {},
            "recommended_action": compare_data.get("recommended_action"),
        }

    # Derive one crisp next action (human stays in the loop; never auto-executes destructive steps)
    next_cmd = "rds doctor --env"
    next_why = "Verify local research environment and project wiring."
    gr = ws["gate_report"]
    g1, g2, g3 = gates["gate1_pitch"], gates["gate2_review"], gates["gate3_compare"]

    if ws["paper_dir"]:
        if ws["polish_snapshot"]:
            next_cmd = "rds gate --polish"
            next_why = "Active polish snapshot detected — verify 0 drift in tables/math/cites/numbers, then run `rds review --compare`."
        elif ws["prose_snapshot"]:
            next_cmd = "rds typeset --verify"
            next_why = "Active prose snapshot detected — verify typesetting pass kept prose tokens identical."
        elif gr and gr["errors"] > 0:
            next_cmd = "rds gate --fix --compile"
            next_why = f"paper_gate_report shows {gr['errors']} blocking error(s); fix and recompile first."
        elif g2 and g2["recommended_gate"] == "review_error":
            next_cmd = "rds review"
            next_why = "Latest Gate 2 review failed (0 valid reviewer responses) — re-run blind review before trusting freeze state."
        elif g2 and g2["recommended_gate"] == "return_to_experiment_loop":
            next_cmd = "rds formal"
            next_why = f"Gate 2 flagged {g2['evidence_blockers']} [EVIDENCE] blocker(s) — pause prose edits and close evidence gaps in experiments first."
        elif g3 and g3.get("recommended_action") == "discard_overclaim":
            next_cmd = "git diff"
            next_why = "Gate 3 pairwise review flagged soundness_regression (overclaim) on candidate — inspect diff and revert or tighten claims."
        elif g1 is None and g2 is None:
            next_cmd = "rds pitch"
            next_why = "No Gate 1 Pitch or Gate 2 Review recorded yet — run a 1-call Page-1 cold-read before polishing."
        elif g1 is not None and (not g1["ready_to_draft"] or g1["exhibit_gaps"] > 0) and g2 is None:
            next_cmd = "rds pitch"
            next_why = f"Gate 1 Pitch flagged {g1['exhibit_gaps']} exhibit gap(s) / packaging={g1['packaging_risk']} — resolve before full drafting."
        elif g2 is None:
            next_cmd = "rds review"
            next_why = "Pitch passed; run Gate 2 blind review for [EVIDENCE] vs [STORY/PROSE] triage."
        elif g2["recommended_gate"] == "polish_only":
            next_cmd = "rds polish-start"
            next_why = f"Gate 2 has 0 major evidence blockers ({g2['story_prose_blockers']} clarity item(s)) — snapshot facts before pure polish."
        elif g2["ready_to_freeze"] and gr and gr["sorry"] > 0:
            next_cmd = "rds gate --no-sorry"
            next_why = f"Review is freeze-ready but {gr['sorry']} `% gate-sorry` deferral(s) remain open."
        elif g2["ready_to_freeze"]:
            next_cmd = "rds gate --no-sorry --compile"
            next_why = "All gates clear — run final `--no-sorry` verification and 30-second Page 1–2 human cold-read."
    else:
        if ws["status_in_progress"]:
            next_cmd = "rds formal --mode solve"
            next_why = f"Active experiment in progress ({ws['status_in_progress']}); run fast solve-mode formal/invariant check when ready."
        elif ws["program_counts"]:
            next_cmd = "rds doctor"
            next_why = "Program repository detected; check proposition tree health and knowledge sync."

    return {
        "workspace": ws,
        "active_sessions": len(active_sess),
        "gates": gates,
        "next_action": {"command": next_cmd, "reason": next_why},
    }


def render_status_text(st: dict[str, Any]) -> str:
    ws = st["workspace"]
    g1, g2, g3 = st["gates"]["gate1_pitch"], st["gates"]["gate2_review"], st["gates"]["gate3_compare"]
    lines = [
        f"RDS COCKPIT :: {ws['project_name']}  [mode={ws['mode']}]",
        f"  Root   : {ws['project_root']}",
    ]
    if ws["focus"]:
        lines.append(f"  Focus  : {ws['focus'][:110]}")
    if ws["status_in_progress"] or ws["status_unbooked"]:
        parts = []
        if ws["status_in_progress"]:
            parts.append(f"in-progress={ws['status_in_progress']}")
        if ws["status_unbooked"]:
            parts.append(f"unbooked={ws['status_unbooked']}")
        lines.append(f"  Cards  : {' | '.join(parts)}")
    if ws["program_counts"]:
        lines.append("  Program: " + ", ".join(f"{k}={v}" for k, v in sorted(ws["program_counts"].items())))
    if st["active_sessions"]:
        lines.append(f"  Peers  : {st['active_sessions']} active parallel session(s)")

    if ws["paper_dir"]:
        tex_label = Path(ws["main_tex"]).name if ws["main_tex"] else "(no main.tex)"
        bib_label = Path(ws["bib"]).name if ws["bib"] else "(none)"
        lines.append(f"  Paper  : {ws['paper_dir']}  ({tex_label} | bib={bib_label} | dirty .tex={len(ws['dirty_tex_files'])})")
        if gr := ws["gate_report"]:
            lines.append(f"  Gate   : errors={gr['errors']} | sorry={gr['sorry']} | warnings={gr['warnings']}")
        locks = [name for name, present in (("polish_snapshot", ws["polish_snapshot"]), ("prose_snapshot", ws["prose_snapshot"])) if present]
        if locks:
            lines.append(f"  Locks  : active {', '.join(locks)}")
        g_parts = []
        g_parts.append(
            f"G1-Pitch={'READY' if g1['ready_to_draft'] else 'REVISE'}(gaps={g1['exhibit_gaps']})" if g1 else "G1-Pitch=—"
        )
        g_parts.append(
            f"G2-Review={','.join(g2['scores']) or 'ok'}[{g2['recommended_gate']}]" if g2 else "G2-Review=—"
        )
        g_parts.append(
            f"G3-Compare={g3['recommended_action']}(n={g3['votes'].get('total', 0)})" if g3 else "G3-Compare=—"
        )
        lines.append("  Gates  : " + " | ".join(g_parts))

    na = st["next_action"]
    lines.extend([
        "",
        f"NEXT -> {na['command']}",
        f"  Why : {na['reason']}",
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", type=Path, nargs="?", default=None, help="Optional project or paper path (default: CWD)")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable status JSON")
    args = ap.parse_args(argv)
    st = compute_status(args.target)
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
    else:
        print(render_status_text(st))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
