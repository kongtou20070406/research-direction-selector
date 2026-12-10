"""First-ETA slip ledger (`rds eta`) preventing hidden cumulative schedule drift.

Every milestone update compares against the FIRST ETA ever promised (never the previous revision),
flagging `SLIP` when cumulative slip exceeds 10% of the initial time budget (and >= 5 min) and
`OVERDUE` when current time passes the latest ETA. Display-only; never blocks execution.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

LEDGER_REL = Path(".rds") / "eta_ledger.jsonl"
SLIP_RATIO_THRESHOLD = 0.10
SLIP_MIN_MINUTES = 5.0


def parse_eta_spec(spec: str, *, now: dt.datetime | None = None) -> dt.datetime:
    """Parse `+90m`, `+3h`, `+1.5h`, `HH:MM`, or ISO-8601 timestamp into local datetime."""
    ref = now or dt.datetime.now().replace(microsecond=0)
    s = spec.strip()
    m_rel = re.fullmatch(r"\+(\d+(?:\.\d+)?)\s*([mhd])", s, re.I)
    if m_rel:
        val = float(m_rel.group(1))
        unit = m_rel.group(2).lower()
        secs = val * (60.0 if unit == "m" else (3600.0 if unit == "h" else 86400.0))
        return (ref + dt.timedelta(seconds=secs)).replace(microsecond=0)
    m_hm = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError(f"Invalid HH:MM time: {spec!r}")
        cand = ref.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= ref:
            cand += dt.timedelta(days=1)
        return cand
    return dt.datetime.fromisoformat(s).replace(microsecond=0)


def record_eta(project_dir: Path, milestone: str, eta_spec: str, *, note: str = "", now: dt.datetime | None = None) -> dict[str, Any]:
    ref = now or dt.datetime.now().replace(microsecond=0)
    target = parse_eta_spec(eta_spec, now=ref)
    ledger = project_dir / LEDGER_REL
    ledger.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "milestone": milestone.strip(),
        "action": "set",
        "recorded_at": ref.isoformat(),
        "eta": target.isoformat(),
        "note": note.strip(),
    }
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def close_eta(project_dir: Path, milestone: str, *, now: dt.datetime | None = None) -> dict[str, Any]:
    ref = now or dt.datetime.now().replace(microsecond=0)
    ledger = project_dir / LEDGER_REL
    ledger.parent.mkdir(parents=True, exist_ok=True)
    row = {"milestone": milestone.strip(), "action": "done", "recorded_at": ref.isoformat()}
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def summarize_etas(project_dir: Path, *, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    ref = now or dt.datetime.now().replace(microsecond=0)
    ledger = project_dir / LEDGER_REL
    if not ledger.is_file():
        return []
    state: dict[str, dict[str, Any]] = {}
    for line in ledger.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        ms = str(row.get("milestone") or "").strip()
        if not ms:
            continue
        act = str(row.get("action") or "set")
        if act == "done":
            state.pop(ms, None)
            continue
        rec = dt.datetime.fromisoformat(str(row["recorded_at"]))
        eta = dt.datetime.fromisoformat(str(row["eta"]))
        if ms not in state:
            state[ms] = {
                "milestone": ms,
                "first_recorded_at": rec,
                "first_eta": eta,
                "latest_eta": eta,
                "updates": 1,
                "note": str(row.get("note") or ""),
            }
        else:
            state[ms]["latest_eta"] = eta
            state[ms]["updates"] += 1
            if row.get("note"):
                state[ms]["note"] = str(row["note"])

    out: list[dict[str, Any]] = []
    for ms, info in state.items():
        first_eta: dt.datetime = info["first_eta"]
        latest_eta: dt.datetime = info["latest_eta"]
        initial_budget_min = max(1.0, (first_eta - info["first_recorded_at"]).total_seconds() / 60.0)
        slip_min = round((latest_eta - first_eta).total_seconds() / 60.0, 1)
        slip_pct = round(slip_min / initial_budget_min * 100.0, 1)
        is_slip = slip_min >= SLIP_MIN_MINUTES and (slip_min / initial_budget_min) > SLIP_RATIO_THRESHOLD
        is_overdue = ref > latest_eta
        flags = ([f"SLIP(+{slip_min:.0f}m/{slip_pct:.0f}%)"] if is_slip else []) + (["OVERDUE"] if is_overdue else [])
        out.append({
            "milestone": ms,
            "first_eta": first_eta.isoformat(),
            "latest_eta": latest_eta.isoformat(),
            "updates": info["updates"],
            "slip_min": slip_min,
            "slip_pct": slip_pct,
            "slip": is_slip,
            "overdue": is_overdue,
            "flags": flags,
            "note": info["note"],
        })
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds eta", description="Track milestone ETAs against the FIRST promised ETA (flags SLIP and OVERDUE).")
    sub = ap.add_subparsers(dest="action")
    p_set = sub.add_parser("set", help="Record or update an ETA for a milestone (+90m, +3h, HH:MM, or ISO).")
    p_set.add_argument("milestone")
    p_set.add_argument("eta")
    p_set.add_argument("--note", default="")
    p_set.add_argument("--dir", type=Path, default=Path("."))

    p_done = sub.add_parser("done", help="Close a completed milestone.")
    p_done.add_argument("milestone")
    p_done.add_argument("--dir", type=Path, default=Path("."))

    p_st = sub.add_parser("status", help="Show open milestones with first-ETA slip status.")
    p_st.add_argument("--dir", type=Path, default=Path("."))
    p_st.add_argument("--json", action="store_true", dest="as_json")

    args = ap.parse_args(argv)
    if not args.action:
        args = ap.parse_args(["status"])
    if args.action == "set":
        row = record_eta(args.dir.resolve(), args.milestone, args.eta, note=args.note)
        print(f"[ok] ETA set: {row['milestone']} -> {row['eta']}")
        return 0
    if args.action == "done":
        close_eta(args.dir.resolve(), args.milestone)
        print(f"[ok] ETA closed: {args.milestone}")
        return 0
    items = summarize_etas(args.dir.resolve())
    if args.as_json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return 0
    if not items:
        print("No open ETA milestones.")
        return 0
    for it in items:
        flg = " ".join(it["flags"]) or "ON_TRACK"
        print(f"- {it['milestone']}: first={it['first_eta']} latest={it['latest_eta']} [{flg}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
