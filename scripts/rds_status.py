"""Zero-token project cockpit (`rds status`): one-screen pulse and single recommended next step."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
_SCRIPTS = str(_SCRIPTS_DIR)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import rds_workspace  # noqa: E402

_REPORT_ERR_LINE_RE = re.compile(r"^\s*[-*]\s+\*\*ERROR\*\*|^\s*ERROR[:\s]|^\s*\|\s*ERROR\s*\|", re.I)


def runner_prefix() -> str:
    """Return an immediately runnable `rds` invocation prefix for AI agents on this machine."""
    if shutil.which("rds"):
        return "rds"
    cli_path = (_SCRIPTS_DIR / "rds_cli.py").as_posix()
    py_path = Path(sys.executable).as_posix()
    return f'"{py_path}" -B "{cli_path}"'


def _runnable_cmd(logical_cmd: str) -> str:
    if logical_cmd.startswith("rds "):
        return f"{runner_prefix()} {logical_cmd[4:]}"
    return logical_cmd


def _extract_top_defects(
    ws: dict[str, Any],
    pitch_data: dict[str, Any] | None,
    panel_data: dict[str, Any] | None,
    *,
    limit: int = 5,
) -> list[str]:
    """Extract up to `limit` concrete blocking lines so AI agents avoid reading multiple report files."""
    out: list[str] = []
    if panel_data and isinstance(panel_data.get("triage"), dict):
        for b in panel_data["triage"].get("evidence_blockers") or []:
            if isinstance(b, dict) and b.get("issue"):
                out.append(f"[EVIDENCE/{b.get('severity', 'major')}] ({b.get('location', '?')}) {str(b['issue']).strip()[:120]}")
                if len(out) >= limit:
                    return out
    if pitch_data and isinstance(pitch_data.get("pitch"), dict):
        for g in pitch_data["pitch"].get("exhibit_gaps") or []:
            if str(g).strip():
                out.append(f"[G1-GAP] {str(g).strip()[:120]}")
                if len(out) >= limit:
                    return out
    gr = ws.get("gate_report")
    if isinstance(gr, dict) and gr.get("errors", 0) > 0 and gr.get("path"):
        rep_p = Path(gr["path"])
        if rep_p.is_file():
            try:
                in_err_sec = False
                for raw in rep_p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                    ln = raw.strip()
                    if ln.startswith("## "):
                        in_err_sec = ln == "## ERROR"
                        continue
                    if ln and (_REPORT_ERR_LINE_RE.search(ln) or ln.startswith("- [ERROR]") or (in_err_sec and ln.startswith("- "))):
                        out.append(ln[:140])
                        if len(out) >= limit:
                            return out
            except OSError:
                pass
    return out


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


def compute_status(start: Path | None = None, *, include_git: bool = True) -> dict[str, Any]:
    """Inspect current research/paper state and derive an AI-first next action + human escalation flag."""
    ws = rds_workspace.discover_workspace(start, include_git=include_git)
    root = Path(ws["project_root"])
    pitch_data = _read_json(ws["latest_pitch"])
    panel_data = _read_json(ws["latest_panel"])
    compare_data = _read_json(ws["latest_compare"])
    active_sess = _active_sessions(root) if include_git else []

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

    # Derive one crisp AI-first next action (tools serve AI silently; escalate to human only at real decisions)
    next_cmd = "rds doctor --env"
    next_why = "Verify local research environment and project wiring."
    requires_human = False
    ai_action = "Run silently and fix environment/wiring issues before bothering the researcher."
    human_prompt: str | None = None
    gr = ws["gate_report"]
    g1, g2, g3 = gates["gate1_pitch"], gates["gate2_review"], gates["gate3_compare"]

    if ws["paper_dir"]:
        if ws["polish_snapshot"]:
            next_cmd = "rds polish-check --json"
            next_why = "Active polish snapshot detected — verify 0 drift in tables/math/cites/numbers, then run pairwise compare."
            requires_human = False
            ai_action = "Run polish-check silently; fix any factual drift yourself, then run --compare and present only the decision summary to the researcher."
        elif ws["prose_snapshot"]:
            next_cmd = "rds typeset --verify"
            next_why = "Active prose snapshot detected — verify typesetting pass kept prose tokens identical."
            requires_human = False
            ai_action = "Run typeset --verify silently and fix any unintended prose token change before replying."
        elif gr and gr["errors"] > 0:
            next_cmd = "rds gate --fix --compile"
            next_why = f"paper_gate_report shows {gr['errors']} blocking error(s); fix and recompile first."
            requires_human = False
            ai_action = "Fix the blocking paper_gate defects directly and re-run gate silently until errors == 0."
        elif g2 and g2["recommended_gate"] == "review_error":
            next_cmd = "rds review"
            next_why = "Latest Gate 2 review failed (0 valid reviewer responses) — re-run blind review before trusting freeze state."
            requires_human = False
            ai_action = "Re-run blind review silently; only escalate if the backend fails repeatedly."
        elif g2 and g2["recommended_gate"] == "return_to_experiment_loop":
            next_cmd = "rds formal"
            next_why = f"Gate 2 flagged {g2['evidence_blockers']} [EVIDENCE] blocker(s) — pause prose edits and close evidence gaps in experiments first."
            requires_human = True
            ai_action = "Present Bucket A [EVIDENCE] blockers in plain language and confirm the minimal experiment plan before touching prose."
            human_prompt = f"Gate 2 flagged {g2['evidence_blockers']} evidence blocker(s); confirm which experiment(s) to run before resuming prose edits."
        elif g3 and g3.get("recommended_action") == "discard_overclaim":
            next_cmd = "git diff"
            next_why = "Gate 3 pairwise review flagged soundness_regression (overclaim) on candidate — inspect diff and revert or tighten claims."
            requires_human = True
            ai_action = "Inspect git diff, summarize the flagged overclaim in 2 lines, and ask the researcher whether to tighten or revert (never auto git reset)."
            human_prompt = "Blind A/B comparison flagged an overclaim regression on the polished draft; choose whether to tighten the claim or revert."
        elif g1 is None and g2 is None:
            next_cmd = "rds pitch"
            next_why = "No Gate 1 Pitch or Gate 2 Review recorded yet — run a 1-call Page-1 cold-read before polishing."
            requires_human = True
            ai_action = "Run Gate 1 pitch silently, then show the researcher the 5-sentence plain-language mirror and any exhibit gaps to confirm framing."
            human_prompt = "Confirm whether the cold-reader's plain_essence matches your intended core claim before drafting the full body."
        elif g1 is not None and (not g1["ready_to_draft"] or g1["exhibit_gaps"] > 0) and g2 is None:
            next_cmd = "rds pitch"
            next_why = f"Gate 1 Pitch flagged {g1['exhibit_gaps']} exhibit gap(s) / packaging={g1['packaging_risk']} — resolve before full drafting."
            requires_human = True
            ai_action = "Surface Gate 1 exhibit gaps to the researcher and align on which experiment/framing fix comes first."
            human_prompt = f"Gate 1 flagged {g1['exhibit_gaps']} exhibit gap(s) (packaging={g1['packaging_risk']}); confirm how to close them."
        elif g2 is None:
            next_cmd = "rds review"
            next_why = "Pitch passed; run Gate 2 blind review for [EVIDENCE] vs [STORY/PROSE] triage."
            requires_human = False
            ai_action = "Run Gate 2 blind review silently and return Bucket A ([EVIDENCE]) vs Bucket B ([STORY/PROSE]) triage to the researcher."
        elif g2["recommended_gate"] == "polish_only":
            next_cmd = "rds polish-start"
            next_why = f"Gate 2 has 0 major evidence blockers ({g2['story_prose_blockers']} clarity item(s)) — snapshot facts before pure polish."
            requires_human = False
            ai_action = "Run polish-start silently before editing prose, polish clarity items, then run polish-check --compare."
        elif g2["ready_to_freeze"] and gr and gr["sorry"] > 0:
            next_cmd = "rds gate --no-sorry"
            next_why = f"Review is freeze-ready but {gr['sorry']} `% gate-sorry` deferral(s) remain open."
            requires_human = False
            ai_action = "Resolve remaining % gate-sorry placeholders and run gate --no-sorry silently before freeze sign-off."
        elif g2["ready_to_freeze"]:
            next_cmd = "rds gate --no-sorry --compile"
            next_why = "All gates clear — run final `--no-sorry` verification and 30-second Page 1–2 human cold-read."
            requires_human = True
            ai_action = "Run final --no-sorry --compile silently, then hand the compiled PDF to the researcher for a 30-second Page 1–2 sign-off."
            human_prompt = "All deterministic and blind-review gates are clear; ready for your final 30-second Page 1–2 cold-read sign-off."
    else:
        if ws["status_in_progress"]:
            next_cmd = "rds formal --mode solve"
            next_why = f"Active experiment in progress ({ws['status_in_progress']}); run fast solve-mode formal/invariant check when ready."
            requires_human = False
            ai_action = "Run solve-mode formal/invariant checks silently before launching or modifying experiments."
        elif ws["program_counts"]:
            next_cmd = "rds doctor"
            next_why = "Program repository detected; check proposition tree health and knowledge sync."
            requires_human = False
            ai_action = "Inspect program proposition health silently if needed; keep conversation focused on the researcher's question."

    top_defects = _extract_top_defects(ws, pitch_data, panel_data)
    checklist: list[dict[str, Any]] = []
    if ws["paper_dir"]:
        g1_state = "missing" if g1 is None else ("ok" if (g1["ready_to_draft"] and g1["exhibit_gaps"] == 0) else "revise")
        gate_state = "unrun" if gr is None else ("ok" if gr["errors"] == 0 else "err")
        g2_state = (
            "unrun" if g2 is None else (
                "evidence_blocked" if g2["recommended_gate"] == "return_to_experiment_loop"
                else ("err" if g2["recommended_gate"] == "review_error"
                      else ("ok" if g2["ready_to_freeze"] else "polish"))
            )
        )
        lock_state = "open" if (ws["polish_snapshot"] or ws["prose_snapshot"]) else "clean"
        checklist = [
            {"id": "g1_pitch", "label": "Gate 1 pitch cold-read (`rds pitch`)", "done": g1_state == "ok", "state": g1_state},
            {"id": "gate", "label": "Deterministic gate (`rds gate --milestone --fix`)", "done": gate_state == "ok", "state": gate_state},
            {"id": "g2_review", "label": "Gate 2 blind review (`rds review`)", "done": g2_state == "ok", "state": g2_state},
            {"id": "locks", "label": "Polish/prose fact locks closed", "done": lock_state == "clean", "state": lock_state},
        ]
    return {
        "runner": runner_prefix(),
        "workspace": ws,
        "active_sessions": len(active_sess),
        "gates": gates,
        "checklist": checklist,
        "top_defects": top_defects,
        "next_action": {
            "command": next_cmd,
            "runnable": _runnable_cmd(next_cmd),
            "requires_human": requires_human,
            "ai_action": ai_action,
            "human_prompt": human_prompt,
            "reason": next_why,
        },
    }


def compact_ai_payload(st: dict[str, Any]) -> dict[str, Any]:
    """Return a strictly bounded (<1.5 KB) JSON payload optimized for AI agent tool calls."""
    ws = st["workspace"]
    quota_block: dict[str, Any] | None = None
    try:
        import quota_router as _qr  # noqa: E402

        qrep = _qr.build_quota_report(refresh=False, allow_network=False)
        if qrep.get("gateway_online"):
            quota_block = {
                "mode": qrep.get("mode", "advisory"),
                "conserve": [f"{a['provider']}[{a['plan']}]" for a in (qrep.get("conserve_alerts") or [])[:2]],
                "surplus": [s["provider"] for s in (qrep.get("surplus_pools") or [])[:2]],
                "rec": {k: v["model"] for k, v in (qrep.get("recommended") or {}).items() if k in ("coding", "review")},
                "cooldowns": qrep.get("active_cooldowns") or [],
            }
    except Exception:
        pass
    proxy_block: dict[str, Any] | None = None
    try:
        import proxy_probe as _pp  # noqa: E402

        prep = _pp.build_proxy_report(refresh=False, allow_network=False)
        if prep.get("warnings"):
            proxy_block = {"warnings": prep["warnings"][:2]}
    except Exception:
        pass
    na = st["next_action"]
    out_payload: dict[str, Any] = {
        "project": ws["project_name"],
        "mode": ws["mode"],
        "runner": st["runner"],
        "focus": (ws["focus"] or "")[:100],
        "paper": {
            "dir": ws["paper_dir"],
            "main_tex": Path(ws["main_tex"]).name if ws["main_tex"] else None,
            "gate": {k: ws["gate_report"][k] for k in ("errors", "sorry", "warnings")} if ws["gate_report"] else None,
            "locks": [k for k, present in (("polish_snapshot", ws["polish_snapshot"]), ("prose_snapshot", ws["prose_snapshot"])) if present],
            "dirty_tex": ws["dirty_tex_files"][:4],
        } if ws["paper_dir"] else None,
        "gates": {k: v for k, v in st["gates"].items() if v is not None},
        "checklist": {c["id"]: c["state"] for c in st.get("checklist") or []} if st.get("checklist") else None,
        "top_defects": st["top_defects"][:3],
        "quota": quota_block,
        "next": {
            "command": na["command"],
            "runnable": na["runnable"],
            "requires_human": na["requires_human"],
            "ai_action": (na["ai_action"] or "")[:100],
            "human_prompt": na["human_prompt"],
        },
    }
    if proxy_block:
        out_payload["proxy"] = proxy_block
    return out_payload


_PAPER_PROMPT_RE = re.compile(
    r"论文|摘要|引言|正文|附录|审稿|润色|排版|编译|投稿|重画|画图|图表|压页|参考文献|"
    r"\b(?:paper|tex|pdf|bib|latex|gate|pitch|review|polish|typeset|figure|rebuttal|icml|neurips|iclr|arxiv)\b",
    re.I,
)


def brief_status_lines(root: Path, cfg: dict[str, Any] | None = None, *, prompt: str = "") -> list[str]:
    """Return combined 0–3 concise paper-gate, quota-pacing & proxy-alert lines for PreInvocation."""
    lines = brief_paper_lines(root, cfg, prompt=prompt)
    try:
        import quota_router as _qr  # noqa: E402

        lines.extend(_qr.brief_quota_lines())
    except Exception:
        pass
    try:
        import proxy_probe as _pp  # noqa: E402

        lines.extend(_pp.brief_proxy_lines())
    except Exception:
        pass
    return lines


def brief_paper_lines(root: Path, _cfg: dict[str, Any] | None = None, *, prompt: str = "") -> list[str]:
    """Return 0 or 1 concise paper-gate line (<5 ms); stays quiet during non-paper coding turns when errors==0."""
    st = compute_status(root, include_git=False)
    ws = st["workspace"]
    if not ws["paper_dir"]:
        return []
    gr = ws["gate_report"]
    g1, g2, g3 = st["gates"]["gate1_pitch"], st["gates"]["gate2_review"], st["gates"]["gate3_compare"]
    has_signal = bool(ws["gate_cfg"] or gr or g1 or g2 or g3 or ws["polish_snapshot"] or ws["prose_snapshot"])
    if not has_signal:
        return []
    has_blocker = bool((gr and gr["errors"] > 0) or ws["polish_snapshot"] or ws["prose_snapshot"])
    if prompt and not has_blocker and not _PAPER_PROMPT_RE.search(prompt):
        return []
    parts = [Path(ws["paper_dir"]).name]
    if gr:
        parts.append(f"err={gr['errors']},sorry={gr['sorry']}")
    if g1:
        parts.append(f"G1={'READY' if g1['ready_to_draft'] else 'REVISE'}(gaps={g1['exhibit_gaps']})")
    else:
        parts.append("G1=MISSING")
    if g2:
        parts.append(f"G2={','.join(g2['scores']) or 'err'}[{g2['recommended_gate']}]")
    if g3:
        parts.append(f"G3={g3['recommended_action']}")
    locks = [n for n, p in (("polish_snapshot", ws["polish_snapshot"]), ("prose_snapshot", ws["prose_snapshot"])) if p]
    if locks:
        parts.append("锁=" + ",".join(locks))
    na = st["next_action"]
    tag = "需拍板" if na["requires_human"] else "AI静默"
    return [f"- 论文门禁：{' | '.join(parts)} -> {tag}: `{na['command']}`（勿让研究者敲命令）"]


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
        if st.get("checklist"):
            lines.append("  Checks : " + " | ".join(f"[{'x' if c['done'] else ' '}] {c['id']}={c['state']}" for c in st["checklist"]))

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
    ap.add_argument("--json", action="store_true", help="Emit full machine-readable status JSON")
    ap.add_argument("--ai", action="store_true", help="Emit compact (<1.5 KB) AI-agent JSON with runner, defects, and requires_human")
    args = ap.parse_args(argv)
    st = compute_status(args.target)
    if args.ai:
        print(json.dumps(compact_ai_payload(st), ensure_ascii=False, indent=2))
    elif args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
    else:
        print(render_status_text(st))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
