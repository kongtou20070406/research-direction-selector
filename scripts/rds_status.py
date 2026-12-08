"""Zero-token 10-second Decision Card cockpit (`rds status`): GOAL/BELIEFS/RESULTS pulse and next runnable command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_workspace  # noqa: E402


def _first_line(path: Path, limit: int = 160) -> str:
    if not path.is_file():
        return ""
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = raw.strip().lstrip("#>-* ").strip()
        if len(s) >= 6:
            return s[:limit]
    return ""


def _read_json(path: Path | None) -> dict | None:
    if not path or not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def collect_status(target: Path | None = None) -> dict:
    ws = rds_workspace.discover_workspace(target)
    root = Path(ws["project_root"])
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else None

    goal = _first_line(root / "GOAL.md")
    beliefs = _first_line(root / "BELIEFS.md") or _first_line(root / "NOTEBOOK.md") or _first_line(root / "STATUS.md")
    results = _read_json(root / "RESULTS.json")
    pitch = _read_json(Path(ws["latest_pitch"])) if ws.get("latest_pitch") else None
    panel = _read_json(Path(ws["latest_panel"])) if ws.get("latest_panel") else None

    defects: list[str] = []
    requires_human = False
    next_cmd = ""

    if pdir and not pitch:
        next_cmd = f"rds pitch {pdir}"
    elif panel:
        triage = panel.get("triage") if isinstance(panel.get("triage"), dict) else {}
        gate = triage.get("recommended_gate")
        ev_cnt = int((triage.get("counts") or {}).get("fatal_or_major_evidence", 0))
        if gate == "return_to_experiment_loop" and ev_cnt > 0:
            defects.append(f"Gate 2 open: {ev_cnt} fatal/major [EVIDENCE] blocker(s)")
            requires_human = True
            next_cmd = f"rds flow falsify {pdir or root}"
        elif ws.get("polish_snapshot"):
            next_cmd = f"rds polish-check {pdir or root} --compare --json"
        else:
            next_cmd = f"rds gate {pdir or root} --milestone --no-sorry"
    elif pdir:
        next_cmd = f"rds gate {pdir} --milestone --no-sorry"
    else:
        next_cmd = f"rds formal --mode solve"

    return {
        "project_root": str(root),
        "paper_dir": str(pdir) if pdir else None,
        "surface": {
            "goal": goal,
            "beliefs": beliefs,
            "has_results_json": results is not None,
            "polish_active": bool(ws.get("polish_snapshot")),
        },
        "gates": {
            "pitch_ready": bool((pitch or {}).get("pitch", {}).get("ready_to_draft")) if pitch else None,
            "review_score_6": (panel or {}).get("consensus_score_6"),
            "review_gate": ((panel or {}).get("triage") or {}).get("recommended_gate") if panel else None,
        },
        "top_defects": defects[:5],
        "requires_human": requires_human,
        "next_cmd": next_cmd,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-token 10-second project cockpit (`rds status`).")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--ai", action="store_true", help="Emit compact <1.5KB JSON pulse")
    ap.add_argument("--json", action="store_true", help="Alias for --ai")
    args = ap.parse_args(argv)

    st = collect_status(args.target)
    if args.ai or args.json:
        print(json.dumps(st, ensure_ascii=False, separators=(",", ":")))
        return 0
    print(f"Project : {Path(st['project_root']).name}")
    if st["surface"]["goal"]:
        print(f"Goal    : {st['surface']['goal']}")
    if st["surface"]["beliefs"]:
        print(f"Beliefs : {st['surface']['beliefs']}")
    print(f"Gates   : pitch={st['gates']['pitch_ready']} | review={st['gates']['review_score_6']} ({st['gates']['review_gate']})")
    if st["top_defects"]:
        print("Defects : " + "; ".join(st["top_defects"]))
    print(f"Next    : {st['next_cmd']}  (requires_human={st['requires_human']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
