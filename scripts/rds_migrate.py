"""Zero-destruction legacy project migration to RDS v8.1 (`rds migrate`).

Inspects existing research projects (legacy statuses, GOAL gate clutter, markdown cards, missing
Proofline 3x efficiency defaults) and applies safe, idempotent upgrades with automatic backup,
never modifying human-owned `GOAL.md` or deleting historical cards/ledgers.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import re
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_workspace  # noqa: E402

TARGET_SCHEMA = "v8.1"
_HARD_GATE_TOKEN_RE = re.compile(r"\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest)\b", re.I)
GOAL_GATE_LINE_RE = re.compile(
    r"(?:\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest|hard\s*gate)\b|硬门槛|硬性关口|门禁)", re.I
)
_NEGATED_GATE_RE = re.compile(
    r"(?:不作为|并非|不是|非阻断|无|免|跳过|严禁作为|not\s+a|no\s+workflow|never\s+a|exempt\s+from).{0,24}(?:硬门槛|硬性关口|门禁|hard\s*gate|workflow\s*gate|gate)",
    re.I,
)


def find_goal_gate_lines(text: str) -> list[dict]:
    """Return GOAL.md lines mixing workflow gates, ignoring explicit negated disclaimers."""
    hits: list[dict] = []
    for idx, raw in enumerate(text.splitlines(), 1):
        if not GOAL_GATE_LINE_RE.search(raw):
            continue
        if _NEGATED_GATE_RE.search(raw) and not _HARD_GATE_TOKEN_RE.search(raw):
            continue
        hits.append({"line": idx, "text": raw.strip()[:120]})
    return hits


def _load_program_mod():
    p = REPO_ROOT / "skills" / "research-gate" / "scripts" / "program.py"
    spec = importlib.util.spec_from_file_location("_rds_mig_program", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _infer_mode(root: Path, brief: dict) -> str:
    if str(brief.get("mode") or "").strip() in ("probe", "paper", "program"):
        return str(brief["mode"]).strip()
    if (root / "program.json").is_file():
        return "program"
    ws = rds_workspace.discover_workspace(root)
    if ws.get("paper_dir"):
        return "paper"
    return "probe"


def inspect_project(project_dir: Path | None = None) -> dict:
    """Read-only migration audit for an existing project directory."""
    root = (project_dir or Path(rds_workspace.discover_workspace()["project_root"])).expanduser().resolve()
    if not root.is_dir():
        return {"ok": False, "error": f"project directory not found: {root}"}

    brief_p = root / ".agents" / "brief.json"
    brief: dict = {}
    if brief_p.is_file():
        try:
            obj = json.loads(brief_p.read_text(encoding="utf-8-sig"))
            if isinstance(obj, dict):
                brief = obj
        except ValueError:
            brief = {}
    mode = _infer_mode(root, brief)

    prog_p = root / "program.json"
    legacy_statuses: list[dict] = []
    prog_schema = ""
    if prog_p.is_file():
        pm = _load_program_mod()
        pdata = pm.load(prog_p)
        prog_schema = str(pdata.get("schema") or "")
        roll = pm.rollup_propositions(pdata)
        legacy_statuses = roll["legacy_statuses"]

    goal_p = root / "GOAL.md"
    goal_gate_lines: list[dict] = (
        find_goal_gate_lines(goal_p.read_text(encoding="utf-8-sig", errors="replace"))
        if goal_p.is_file()
        else []
    )

    cards_dir = root / "cards"
    legacy_cards = sorted(p.name for p in cards_dir.glob("*.md") if p.name.upper() != "TEMPLATE.MD") if cards_dir.is_dir() else []
    patches_dir = root / ".agents" / "patches"
    patches = sorted(p.name for p in patches_dir.iterdir() if p.is_file()) if patches_dir.is_dir() else []

    steps: list[dict] = []
    if brief.get("rds_schema") != TARGET_SCHEMA or "efficiency_gate" not in brief or brief.get("experiment_record") != "run_spec":
        steps.append({
            "id": "upgrade_brief",
            "auto_safe": True,
            "summary": "Update .agents/brief.json with rds_schema=v8.1, Proofline 3x efficiency_gate defaults, and run_spec record mode (keeps legacy cards read-only).",
        })
    if prog_p.is_file() and (legacy_statuses or prog_schema != "research-program/v2"):
        steps.append({
            "id": "upgrade_program_four_state",
            "auto_safe": True,
            "summary": f"Normalize {len(legacy_statuses)} legacy status(es) in program.json to strict four-state (proved/done->confirmed, partial->unproven; never marks unproven as falsified).",
        })
    if goal_gate_lines:
        steps.append({
            "id": "review_goal_purity",
            "auto_safe": False,
            "summary": f"GOAL.md has {len(goal_gate_lines)} line(s) referencing workflow gates/thresholds; review with researcher before moving process gates out of GOAL.md.",
        })

    return {
        "ok": True,
        "project_root": str(root),
        "mode": mode,
        "target_schema": TARGET_SCHEMA,
        "brief_present": brief_p.is_file(),
        "current_brief_schema": brief.get("rds_schema") or "legacy",
        "program_present": prog_p.is_file(),
        "legacy_statuses": legacy_statuses,
        "legacy_cards_count": len(legacy_cards),
        "patches": patches,
        "goal_gate_lines": goal_gate_lines[:8],
        "migration_steps": steps,
        "needs_apply": any(s["auto_safe"] for s in steps),
        "agent_upgrade_guide": {
            "step_1_inspect": f"rds migrate {root} --report-json",
            "step_2_confirm_with_human": [
                "Confirm normalizing legacy program.json statuses to strict four-state (`confirmed / falsified / unproven / out_of_domain`) and enabling Proofline 3x pre-run efficiency checks?",
                "Confirm retiring manual markdown experiment cards for NEW runs in favor of automatic `run_spec.sealed.json` (existing cards/ stay untouched read-only)?",
                "If GOAL.md contains workflow gate rules (listed in `goal_gate_lines`), ask the researcher before trimming process gates out of human-owned GOAL.md.",
            ],
            "step_3_apply": f"rds migrate {root} --apply",
            "step_4_verify": f"rds doctor --project {root} --retro && rds status {root} --ai",
        },
    }


def apply_migration(project_dir: Path | None = None, *, mode: str = "") -> dict:
    """Safely upgrade `.agents/brief.json` and `program.json` with timestamped backups; never edits `GOAL.md`."""
    plan = inspect_project(project_dir)
    if not plan.get("ok"):
        return plan
    root = Path(plan["project_root"])
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / ".agents" / "migration_backup" / stamp
    changed: list[str] = []
    backed_up: list[str] = []

    def _backup(path: Path) -> None:
        if path.is_file():
            backup_dir.mkdir(parents=True, exist_ok=True)
            dest = backup_dir / path.name
            shutil.copy2(path, dest)
            backed_up.append(str(dest))

    # 1. Upgrade .agents/brief.json
    brief_p = root / ".agents" / "brief.json"
    brief: dict = {}
    if brief_p.is_file():
        _backup(brief_p)
        try:
            obj = json.loads(brief_p.read_text(encoding="utf-8-sig"))
            if isinstance(obj, dict):
                brief = obj
        except ValueError:
            brief = {}
    eff_mode = mode if mode in ("probe", "paper", "program") else plan["mode"]
    new_brief = dict(brief)
    new_brief.setdefault("mode", eff_mode)
    new_brief["rds_schema"] = TARGET_SCHEMA
    new_brief["four_state_verdicts"] = True
    new_brief["experiment_record"] = "run_spec"
    if plan["legacy_cards_count"] > 0:
        new_brief["legacy_cards_readonly"] = True
    new_brief.setdefault("efficiency_gate", {"max_floor_ratio": 3.0, "min_gate_min": 15.0})
    if new_brief != brief or not brief_p.is_file():
        brief_p.parent.mkdir(parents=True, exist_ok=True)
        brief_p.write_text(json.dumps(new_brief, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        changed.append(str(brief_p))

    # 2. Upgrade program.json statuses to strict four-state (non-destructive)
    prog_p = root / "program.json"
    migrated_props = 0
    if prog_p.is_file():
        pm = _load_program_mod()
        pdata = pm.load(prog_p)
        orig_blob = json.dumps(pdata, ensure_ascii=False, sort_keys=True)
        pdata["schema"] = "research-program/v2"
        for pr in pdata.get("propositions") or []:
            if not isinstance(pr, dict):
                continue
            raw_st = str(pr.get("status") or "open").strip().lower()
            if raw_st in pm.LEGACY_STATUS_MAP:
                new_st = pm.LEGACY_STATUS_MAP[raw_st]
                pr["status"] = new_st
                if raw_st == "partial" and not pr.get("unproven_reason"):
                    pr["unproven_reason"] = "legacy_partial"
                migrated_props += 1
        new_blob = json.dumps(pdata, ensure_ascii=False, sort_keys=True)
        if new_blob != orig_blob:
            _backup(prog_p)
            prog_p.write_text(json.dumps(pdata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            changed.append(str(prog_p))

    return {
        "ok": True,
        "project_root": str(root),
        "mode": eff_mode,
        "changed": changed,
        "migrated_propositions": migrated_props,
        "backup_dir": str(backup_dir) if backed_up else "",
        "goal_touched": False,
        "legacy_cards_touched": False,
        "manual_followups": [s for s in plan["migration_steps"] if not s["auto_safe"]],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Inspect or safely migrate an existing project to RDS v8.1.")
    ap.add_argument("project", nargs="?", type=Path, default=None, help="Target project directory (auto-discovered if omitted)")
    ap.add_argument("--report-json", action="store_true", help="Zero-edit JSON migration inspection report")
    ap.add_argument("--apply", action="store_true", help="Apply safe, backed-up migration to brief.json and program.json")
    ap.add_argument("--mode", choices=("", "probe", "paper", "program"), default="", help="Optional mode override during --apply")
    args = ap.parse_args(argv)

    res = apply_migration(args.project, mode=args.mode) if args.apply else inspect_project(args.project)
    if args.report_json or args.apply:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"Project : {res.get('project_root')} (mode={res.get('mode')}, brief={res.get('current_brief_schema')})")
        print(f"Program : present={res.get('program_present')} legacy_statuses={len(res.get('legacy_statuses') or [])} legacy_cards={res.get('legacy_cards_count')}")
        for step in res.get("migration_steps") or []:
            tag = "AUTO" if step["auto_safe"] else "HUMAN"
            print(f"  [{tag}] {step['id']}: {step['summary']}")
        if res.get("needs_apply"):
            print(f"Run `rds migrate {res['project_root']} --apply` after confirming with the researcher.")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
