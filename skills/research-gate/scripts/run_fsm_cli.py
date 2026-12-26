"""CLI parser and output formatting for `run_fsm.py` (`rds program run`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True


def _seal_kw(a: argparse.Namespace) -> dict[str, Any]:
    return {
        "proposition": a.proposition,
        "pass_line": a.pass_line,
        "falsify_line": a.falsify_line,
        "command": a.command or "",
        "eval_files": a.eval_file or None,
        "repo_root": a.repo_root,
        "goal_link": a.goal_link,
        "intent": a.intent,
        "stage": a.stage,
        "degraded_from": a.degraded_from,
        "proofline_ratio": a.proofline_ratio,
        "est_total_min": a.est_total_min,
        "shortcut_ok": None if a.shortcut_ok is None else (a.shortcut_ok == "true"),
        "overrides": a.override,
        "strict": a.strict,
        "run_id": a.run_id,
        "expected_lift": a.expected_lift,
    }


def build_parser(*, valid_intents: tuple[str, ...], default_ttl_sec: int) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="rds program run",
        description="3-state crash-safe experiment runtime FSM (SEALED -> ACTIVE -> TERMINAL).",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("seal", "exec", "start", "attach", "heartbeat", "finish", "status", "reap"):
        p = sub.add_parser(name)
        p.add_argument("runs_root" if name == "reap" else "run_dir", type=Path)
        p.add_argument("--json", action="store_true")
        if name != "reap":
            p.add_argument("--repo-root", type=Path, default=None)
        if name in ("exec", "start", "attach", "heartbeat", "finish", "reap"):
            p.add_argument("--lease-store", type=Path, default=None)
        if name in ("seal", "exec", "start"):
            req = name == "seal"
            p.add_argument("--command", default="" if req else None)
            p.add_argument("--run-id", default="")
            p.add_argument("--proposition", required=req, default="")
            p.add_argument("--pass-line", required=req, default="")
            p.add_argument("--falsify-line", required=req, default="")
            p.add_argument("--eval-file", action="append", type=Path, default=[])
            p.add_argument("--goal-link", default="")
            p.add_argument("--intent", choices=valid_intents, default="ceiling_lift")
            p.add_argument("--expected-lift", default="")
            p.add_argument("--stage", default="")
            p.add_argument("--degraded-from", default="")
            p.add_argument("--proofline-ratio", type=float, default=None)
            p.add_argument("--est-total-min", type=float, default=None)
            p.add_argument("--shortcut-ok", choices=("true", "false"), default=None)
            p.add_argument("--override", action="append", default=[])
            p.add_argument("--strict", action="store_true")
            if req:
                p.add_argument("--force", action="store_true")
            else:
                if name == "exec":
                    p.add_argument("--detach", action="store_true")
                p.add_argument("--resume", action="store_true")
                p.add_argument("--timeout-sec", type=float, default=None)
                p.add_argument("--ttl-sec", type=int, default=default_ttl_sec)
                p.add_argument("--resource-key", default="local:default")
                p.add_argument("--owner", default="")
                p.add_argument("--env", action="append", default=[])
        elif name in ("attach", "heartbeat", "finish"):
            p.add_argument("--fencing-token", default=None)
            if name == "attach":
                p.add_argument("--timeout-sec", type=float, default=None)
                p.add_argument("--poll-sec", type=float, default=0.2)
            elif name == "heartbeat":
                p.add_argument("--ttl-sec", type=int, default=None)
            else:
                p.add_argument("--rc", type=int, default=None)
                p.add_argument("--force-kill", action="store_true")
        elif name == "status":
            p.add_argument("--strict", action="store_true")
        else:
            p.add_argument("--now", type=float, default=None)
            p.add_argument("--kill-expired", action="store_true")
    return ap


def run_cli(fsm: Any, argv: list[str] | None = None) -> int:
    a = build_parser(
        valid_intents=fsm.program.VALID_RUN_INTENTS,
        default_ttl_sec=fsm.DEFAULT_TTL_SEC,
    ).parse_args(argv)
    if a.cmd == "seal":
        res = fsm.seal_run(a.run_dir, force=a.force, **_seal_kw(a))
    elif a.cmd in ("exec", "start"):
        sk = _seal_kw(a) if (a.proposition or a.pass_line or a.falsify_line) else None
        env_extra = {k.strip(): v for item in a.env if "=" in item for k, v in [item.split("=", 1)]} or None
        res = fsm.exec_run(
            a.run_dir, command=a.command, detach=(True if a.cmd == "start" else a.detach),
            timeout_sec=a.timeout_sec, ttl_sec=a.ttl_sec, resource_key=a.resource_key,
            owner=a.owner, repo_root=a.repo_root, lease_store=a.lease_store, seal_kwargs=sk,
            env_extra=env_extra, resume=a.resume, overrides=a.override, strict=a.strict,
        )
    elif a.cmd == "attach":
        res = fsm.attach_run(
            a.run_dir, repo_root=a.repo_root, lease_store=a.lease_store,
            fencing_token=a.fencing_token, timeout_sec=a.timeout_sec, poll_sec=a.poll_sec,
        )
    elif a.cmd == "heartbeat":
        res = fsm.heartbeat_run(
            a.run_dir, repo_root=a.repo_root, lease_store=a.lease_store,
            fencing_token=a.fencing_token, ttl_sec=a.ttl_sec,
        )
    elif a.cmd == "finish":
        res = fsm.finish_run(
            a.run_dir, rc=a.rc, repo_root=a.repo_root, lease_store=a.lease_store,
            fencing_token=a.fencing_token, force_kill=a.force_kill,
        )
    elif a.cmd == "status":
        res = fsm.inspect_run(a.run_dir, repo_root=a.repo_root, strict=a.strict)
    else:
        res = fsm.reap_runs(a.runs_root, lease_store=a.lease_store, now=a.now, kill_expired=a.kill_expired)

    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        tag = "OK" if res.get("ok") else f"ERR:{res.get('code') or res.get('terminal_status') or 'FAIL'}"
        st_lbl = res.get("state") or ("reaped=" + str(res.get("count", 0)))
        extra = f" ({res['terminal_status']})" if res.get("terminal_status") else ""
        err = f" — {res['error']}" if res.get("error") else ""
        print(f"RUN FSM [{tag}] {st_lbl}{extra}{err}")
        for adv in res.get("advisories") or []:
            if isinstance(adv, dict) and adv.get("message"):
                ov = " (overridden)" if adv.get("overridden") else ""
                print(f"  ADVISORY [{adv.get('code') or 'WARN'}]{ov}: {adv['message']}")
    return 0 if res.get("ok") else (int(res["rc"]) if res.get("rc") else 1)
