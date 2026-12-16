"""Read-only stack & project retro health check (`rds doctor`): skills, routes, taste, companions, patches, and schema."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_routes  # noqa: E402
import rds_frontier  # noqa: E402
import rds_migrate  # noqa: E402
import rds_profile  # noqa: E402
import rds_resources  # noqa: E402
import rds_storage  # noqa: E402
import rds_taste  # noqa: E402
import rds_workspace  # noqa: E402
import sync_skills  # noqa: E402

_PATCH_DATE_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})")


def _load_gate_mod(name: str):
    p = REPO_ROOT / "skills" / "research-gate" / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_rds_doc_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _check_skills() -> tuple[str, str]:
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = int(sync_skills.status() or 0)
        return ("OK", "installed links and copies match") if rc == 0 else ("WARN", "skill mirrors out of sync; run `rds sync`")
    except SystemExit as exc:
        return ("OK", "installed links and copies match") if int(exc.code or 0) == 0 else ("WARN", "skill mirrors out of sync")
    except Exception as exc:
        return ("WARN", f"sync check error: {exc}")


def _check_routes() -> tuple[str, str]:
    try:
        errs = check_routes.run_checks()
        return ("OK", "repo link and path checks passed") if not errs else ("FAIL", f"{len(errs)} route/contract error(s): {errs[0][:90]}")
    except Exception as exc:
        return ("FAIL", str(exc))


def _check_taste() -> tuple[str, str]:
    tp = rds_taste.resolve_taste_path()
    quotes = rds_taste.parse_aphorisms(rds_taste.load_taste_text())
    return ("OK", f"{len(quotes)} primary-source aphorisms ({tp.name})") if quotes else ("WARN", f"empty taste file: {tp}")


def _check_env(*, detailed: bool = False) -> tuple[str, str]:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    backend = rds_profile.detect_provider_backend()
    tools = ("rds", "proofline", "obelisk", "cadence", "pi", "xelatex", "gh") if detailed else ("rds", "proofline", "obelisk", "cadence", "pi")
    statuses = []
    for c in tools:
        if c == "rds":
            ok = bool(shutil.which("rds"))
            statuses.append("rds=OK" if ok else "rds=missing(run `rds ops install-cli`)")
            continue
        if c == "proofline":
            ok = bool(shutil.which("proofline") or importlib.util.find_spec("proofline"))
        elif c == "cadence":
            ok = bool(shutil.which("paper-ai-detector") or importlib.util.find_spec("paper_ai_detector"))
        else:
            ok = bool(shutil.which(c))
        statuses.append(f"{c}={'OK' if ok else 'missing'}")
    return ("OK", f"python {py_ver}, backend={backend}, tools: {', '.join(statuses)}")


def _check_resources() -> tuple[str, str]:
    info = rds_resources.resolve_active_guard(rds_profile.load_profile(), include_storage=False)
    return ("OK", rds_resources.format_guard_summary(info["resources"], info["guard"]))


def _check_storage() -> tuple[str, str]:
    st = rds_storage.resolve_storage_guard(rds_profile.load_profile())
    summary = rds_storage.format_storage_summary(st)
    alerts = st.get("alerts") or []
    return ("WARN", f"{summary}; ALERTS: {'; '.join(alerts)}") if alerts else ("OK", summary)


def _check_frontier() -> tuple[str, str]:
    fr = rds_frontier.frontier_freshness()
    if fr["total"] == 0:
        return ("OK", "no frontier.jsonl yet (seed via `rds frontier scan` / `rds frontier add`)")
    if fr["stale"]:
        return ("WARN", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago > {fr['stale_days']}d) — run `rds frontier scan`")
    return ("OK", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago)")


def _check_upgrade() -> tuple[str, str]:
    upg = rds_profile.check_upgrade_reinit()
    if upg.get("requires_human"):
        return ("WARN", f"{upg['reason']} — guide user through delta re-init (`{upg['apply_cmd']}`)")
    if upg.get("auto_upgradeable"):
        return ("OK", f"v{upg['installed_version']} (minor auto-upgrade ready on main/rds sync; profile={upg['profile_version']})")
    return ("OK", f"v{upg['installed_version']} (profile={upg['profile_version'] or 'none'})")


def _check_tasks(*, skip: bool = False, probe_gpuhub_fn=None) -> tuple[str, str]:
    if skip:
        return ("OK", "skipped (--no-tasks)")
    hub_dir = rds_profile.resolve_colab_hub_dir()
    pid_file = hub_dir / "daemon.pid"
    parts = [f"colab hub dir={hub_dir.name}, daemon_pid={'present' if pid_file.is_file() else 'none'}"]
    status = "OK"
    try:
        import rds_gpuhub

        gh_bin = rds_gpuhub.find_gpuctl()
        gh_cfg = rds_gpuhub.resolve_gpuhub_config()
        if probe_gpuhub_fn is not None or gh_bin or gh_cfg["url"]:
            st = (probe_gpuhub_fn or rds_gpuhub.probe_gpuhub)()
            if st.get("authenticated") and st.get("reachable"):
                free_tot = sum(int(c.get("free") or 0) for c in (st.get("classes") or []) if c.get("window_open"))
                spct = st.get("storage_used_pct")
                sp = f", storage {spct}%" if isinstance(spct, (int, float)) else ""
                parts.append(f"gpuhub=OK ({st.get('user') or 'signed-in'}, {free_tot} free GPUs{sp})")
            elif st.get("installed") and not st.get("authenticated"):
                status = "WARN"
                parts.append(f"gpuhub=LOGIN_REQUIRED (`gpuctl login --url {gh_cfg['url'] or '<URL>'}`)")
            else:
                status = "WARN"
                parts.append(f"gpuhub=UNREACHABLE ({str(st.get('error') or 'probe failed')[:60]})")
    except Exception as exc:
        status = "WARN"
        parts.append(f"gpuhub=ERROR ({str(exc)[:60]})")
    return (status, " | ".join(parts))


def run_project_retro(project_dir: Path, *, today: dt.date | None = None) -> list[tuple[str, str, str]]:
    """Run 0-token retro diagnostics on a project: program schema, stalls, @rds-patch age, GOAL purity, legacy cards."""
    root = project_dir.expanduser().resolve()
    now_d = today or dt.date.today()
    rows: list[tuple[str, str, str]] = []
    if not root.is_dir():
        return [("project", "FAIL", f"project directory not found: {root}")]

    prog_p = root / "program.json"
    if prog_p.is_file():
        pm = _load_gate_mod("program")
        chk = pm.check_program(prog_p, root=root)
        roll = pm.rollup_propositions(pm.load(prog_p))
        c = roll["counts"]
        detail = (
            f"confirmed={c['confirmed']} unproven={c['unproven']} falsified={c['falsified']} "
            f"ood={c['out_of_domain']} ready={len(roll['ready_leaves'])}"
        )
        if not chk["ok"]:
            rows.append(("program", "FAIL", f"{detail}; errors={chk['errors'][:2]}"))
        elif roll["legacy_statuses"]:
            rows.append(("program", "WARN", f"{detail}; {len(roll['legacy_statuses'])} legacy status(es) -> run `rds migrate {root} --apply`"))
        else:
            rows.append(("program", "OK", detail))
    else:
        rows.append(("program", "OK", "no program.json (probe/paper mode)"))

    patches_dir = root / ".agents" / "patches"
    if patches_dir.is_dir():
        stale: list[str] = []
        total_p = 0
        for f in sorted(patches_dir.iterdir()):
            if not f.is_file():
                continue
            total_p += 1
            head = "\n".join(f.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:15])
            m = _PATCH_DATE_RE.search(head)
            if m:
                try:
                    age = (now_d - dt.date.fromisoformat(m.group(1))).days
                    if age > 30:
                        stale.append(f"{f.name}({age}d)")
                except ValueError:
                    pass
        if stale:
            rows.append(("patches", "WARN", f"{total_p} patch(es); >30d review/promote: {', '.join(stale)}"))
        else:
            rows.append(("patches", "OK", f"{total_p} patch(es), all <=30d"))

    goal_p = root / "GOAL.md"
    if goal_p.is_file():
        gtxt = goal_p.read_text(encoding="utf-8-sig", errors="replace")
        if rds_migrate.find_goal_gate_lines(gtxt):
            rows.append(("goal", "WARN", "GOAL.md contains workflow gate tokens; keep GOAL pure and move gates to RDS interlocks/calibrators"))
        else:
            rows.append(("goal", "OK", "GOAL.md free of workflow gate clutter"))

    cards_dir = root / "cards"
    if cards_dir.is_dir():
        n_cards = len([p for p in cards_dir.glob("*.md") if p.name.upper() != "TEMPLATE.MD"])
        brief = {}
        bp = root / ".agents" / "brief.json"
        if bp.is_file():
            try:
                brief = json.loads(bp.read_text(encoding="utf-8-sig"))
            except ValueError:
                brief = {}
        if n_cards > 0 and brief.get("experiment_record") != "run_spec":
            rows.append(("records", "WARN", f"{n_cards} legacy markdown card(s); new runs can use automatic `rds program seal-run` (run_spec.sealed.json)"))
        else:
            rows.append(("records", "OK", f"experiment_record={brief.get('experiment_record', 'default')} (legacy cards={n_cards} read-only)"))

    ledger_p = root / "ledger" / "experiments.jsonl"
    if ledger_p.is_file():
        dsp = _load_gate_mod("data_shortcut_probe")
        lrows = []
        for ln in ledger_p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if ln.strip():
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        lrows.append(obj)
                except ValueError:
                    pass
        st = dsp.check_stall_history(lrows)
        if st.get("flagged"):
            rows.append(("stall", "WARN", f"stall on `{st['family']}` (span={st['span']}); run `rds program split`"))
        else:
            rows.append(("stall", "OK", f"checked {len(lrows)} ledger row(s), no stall"))
        if st.get("boomerang"):
            rows.append((
                "boomerang",
                "INFO",
                f"advisory (ASYMMETRIC_PATIENCE_CHECK): `{st['family']}` flat on comparable evals after 1-shot `{st['challenger']}`; verify falsification vs engineering blocker",
            ))

    import rds_freshness

    fr = rds_freshness.scan_freshness(root)
    if fr.get("stale"):
        rows.append(("freshness", "WARN", fr["summary_line"]))
    else:
        rows.append(("freshness", "OK", f"top-level ledgers up to date ({fr.get('ref_ledger') or 'no ledger'})"))

    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the local RDS research stack and optional project retro health (0 LLM tokens, read-only).")
    ap.add_argument("--env", action="store_true", help="Include expanded companion & toolchain status")
    ap.add_argument("--no-tasks", action="store_true", help="Skip background scheduler/daemon inspection")
    ap.add_argument("--project", type=Path, default=None, help="Project directory to inspect for schema/patch/stall health")
    ap.add_argument("--retro", action="store_true", help="Run full project retro audit (auto-discovers project if --project omitted)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    rows = [
        ("skills", *_check_skills()),
        ("routes", *_check_routes()),
        ("taste", *_check_taste()),
        ("env", *_check_env(detailed=bool(args.env))),
        ("resources", *_check_resources()),
        ("storage", *_check_storage()),
        ("frontier", *_check_frontier()),
        ("upgrade", *_check_upgrade()),
        ("tasks", *_check_tasks(skip=bool(args.no_tasks))),
    ]
    if args.project is not None or args.retro:
        proj = args.project
        if proj is None:
            proj = Path(rds_workspace.discover_workspace()["project_root"])
        rows.extend(run_project_retro(proj))

    if args.json:
        print(json.dumps([{"check": k, "status": s, "details": d} for k, s, d in rows], ensure_ascii=False, indent=2))
    else:
        print(f"{'CHECK':10s} {'STATUS':6s} DETAILS")
        for k, s, d in rows:
            print(f"{k:10s} {s:6s} {d}")
    return 1 if any(s == "FAIL" for _, s, _ in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
