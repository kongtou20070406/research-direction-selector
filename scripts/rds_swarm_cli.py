"""CLI parser, JSON-RPC dispatcher, and pi extension installer extracted from `rds_swarm.py`."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_fs_util  # noqa: E402
import rds_harness  # noqa: E402
import rds_swarm_tree as tree  # noqa: E402

VALID_MODES = tree.VALID_MODES
_err = tree._err
_parse_context_ref_cli = tree.parse_context_ref_cli


def _svc():
    import rds_swarm  # noqa: E402

    return rds_swarm


def install_pi(dest: str | Path | None = None) -> dict[str, Any]:
    """Install bundled pi subagent/swarm extensions and role cards into ~/.pi/agent/ safely."""
    is_link = rds_fs_util.is_reparse_or_link
    src_pi = _REPO_ROOT / "extras" / "pi"
    raw_target = Path(dest) if dest else (Path.home() / ".pi" / "agent")
    raw_abs = Path(os.path.abspath(str(raw_target)))
    for anc in (raw_abs, *raw_abs.parents):
        if os.name != "nt" and len(anc.parts) <= 2:
            continue
        if is_link(anc):
            raise RuntimeError(f"refusing symlink/junction target ancestor: {anc}")
    raw_abs.mkdir(parents=True, exist_ok=True)
    if is_link(raw_abs) or not raw_abs.is_dir():
        raise RuntimeError(f"refusing invalid target: {raw_abs}")
    target, copied = raw_abs.resolve(), []
    use_dir_fd = (
        hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and (os.replace in getattr(os, "supports_dir_fd", set()))
    )
    for sub in ("extensions/subagent", "extensions/swarm", "agents"):
        sdir = src_pi / sub
        if not sdir.is_dir():
            continue
        cur = target
        for part in Path(sub).parts:
            cur = cur / part
            if is_link(cur):
                raise RuntimeError(f"refusing symlink/junction directory: {cur}")
            cur.mkdir(exist_ok=True)
            if is_link(cur) or not cur.resolve().is_relative_to(target):
                raise RuntimeError(f"install directory escaped target: {cur}")
        expected_dir = cur.resolve()
        dfd = os.open(str(cur), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if use_dir_fd else None
        try:
            for f in sorted(sdir.iterdir()):
                if not f.is_file() or is_link(f):
                    continue
                dst, data = cur / f.name, f.read_bytes()
                if dfd is not None:
                    try:
                        if stat.S_ISLNK(os.lstat(f.name, dir_fd=dfd).st_mode):
                            raise RuntimeError(f"refusing symlink destination: {dst}")
                    except FileNotFoundError:
                        pass
                elif is_link(dst):
                    raise RuntimeError(f"refusing symlink/junction destination: {dst}")
                fd, tmp_s = tempfile.mkstemp(prefix=f".{f.name}.", suffix=".tmp", dir=str(cur))
                tmp_p, fd_owned = Path(tmp_s), False
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fd_owned = True
                        fh.write(data)
                        fh.flush()
                        orig_st = os.fstat(fh.fileno())
                    if dfd is not None:
                        tmp_st = os.lstat(tmp_p.name, dir_fd=dfd)
                        if not stat.S_ISREG(tmp_st.st_mode) or (tmp_st.st_dev, tmp_st.st_ino) != (orig_st.st_dev, orig_st.st_ino):
                            raise RuntimeError(f"staging file replaced before rename: {tmp_p}")
                        os.replace(tmp_p.name, f.name, src_dir_fd=dfd, dst_dir_fd=dfd)
                    else:
                        tmp_st = os.lstat(tmp_p)
                        bad_state = (
                            is_link(cur)
                            or cur.resolve() != expected_dir
                            or is_link(dst)
                            or is_link(tmp_p)
                            or tmp_p.resolve().parent != expected_dir
                            or not stat.S_ISREG(tmp_st.st_mode)
                            or (tmp_st.st_dev, tmp_st.st_ino) != (orig_st.st_dev, orig_st.st_ino)
                        )
                        if bad_state:
                            raise RuntimeError(f"install path changed or linked: {dst}")
                        os.replace(tmp_p, dst)
                except BaseException:
                    if not fd_owned:
                        with contextlib.suppress(OSError):
                            os.close(fd)
                    with contextlib.suppress(OSError):
                        if dfd is not None:
                            os.unlink(tmp_p.name, dir_fd=dfd)
                        else:
                            tmp_p.unlink(missing_ok=True)
                    raise
                copied.append(str(dst))
        finally:
            if dfd is not None:
                os.close(dfd)
    return {"ok": True, "dest": str(target), "files": copied}


def _exit_code(res: dict[str, Any]) -> int:
    if res.get("ok"):
        return 0
    ec = str(res.get("error_code") or "")
    return 2 if ec == "INVALID_ARGUMENT" else (3 if ec == "INTERNAL_ERROR" else 1)


def _dispatch_rpc(cmd: str, payload: dict[str, Any]) -> dict[str, Any]:
    svc = _svc()
    p = dict(payload)
    if cmd == "harnesses":
        return svc.swarm_harnesses(
            include_version=bool(p.get("include_version", True)),
            timeout=float(p.get("timeout", 4.0)),
        )
    if cmd == "init":
        return svc.swarm_init(
            title=str(p.get("title") or ""), project_root=p.get("project_root"), model=str(p.get("model") or ""),
            harness=str(p.get("harness") or "pi"), workspace_mode=str(p.get("workspace_mode") or "branch"),
            base_ref=str(p.get("base_ref") or ""), max_parallel=int(p.get("max_parallel", 4)),
            max_workers=int(p.get("max_workers", 32)), max_depth=int(p.get("max_depth", 3)),
            token_budget=int(p.get("token_budget", 0)),
            global_token_budget=int(p.get("global_token_budget", 0)),
            fast=p.get("fast"), effort=str(p.get("effort") or ""),
            ir_contract=str(p.get("ir_contract") or ""),
            timeout_sec=int(p.get("timeout_sec", 300)),
            verify_cmd=str(p.get("verify_cmd") or ""), request_id=str(p.get("request_id") or ""), db_path=p.get("db_path"),
        )
    sid = str(p.get("swarm_id") or "")
    if cmd == "add":
        return svc.swarm_add(
            sid, name=str(p.get("name") or ""), n=p.get("n"), brief=str(p.get("brief") or ""),
            tasks=p.get("tasks"), from_workers=p.get("from"), write=bool(p.get("write", False)),
            harness=str(p.get("harness") or ""), model=str(p.get("model") or ""),
            workspace_mode=str(p.get("workspace_mode") or ""), verify_cmd=str(p.get("verify_cmd") or ""),
            context_refs=p.get("context_refs"), token_budget=p.get("token_budget"), max_depth=p.get("max_depth"),
            suspend=bool(p.get("suspend", False)), auto_rework=int(p.get("auto_rework", 0)),
            fast=p.get("fast"), effort=str(p.get("effort") or ""),
            ir_contract=str(p.get("ir_contract") or ""), write_scope=p.get("write_scope"),
            timeout_sec=p.get("timeout_sec"), request_id=str(p.get("request_id") or ""),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "expand":
        return svc.swarm_expand(
            sid, name=str(p.get("name") or ""), from_workers=p.get("from") or [], n=p.get("n"),
            brief=str(p.get("brief") or ""), tasks=p.get("tasks"), write=bool(p.get("write", False)),
            allow_unverified=bool(p.get("allow_unverified", False)), harness=str(p.get("harness") or ""),
            model=str(p.get("model") or ""), workspace_mode=str(p.get("workspace_mode") or ""),
            verify_cmd=str(p.get("verify_cmd") or ""), context_refs=p.get("context_refs"),
            token_budget=p.get("token_budget"), max_depth=p.get("max_depth"),
            suspend=bool(p.get("suspend", False)), auto_rework=int(p.get("auto_rework", 0)),
            fast=p.get("fast"), effort=str(p.get("effort") or ""),
            ir_contract=str(p.get("ir_contract") or ""), write_scope=p.get("write_scope"),
            timeout_sec=p.get("timeout_sec"), request_id=str(p.get("request_id") or ""),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "call":
        return svc.swarm_call(
            sid, parent_worker=str(p.get("parent_worker") or ""), name=str(p.get("name") or ""),
            brief=str(p.get("brief") or ""), harness=str(p.get("harness") or ""), model=str(p.get("model") or ""),
            workspace_mode=str(p.get("workspace_mode") or ""), write=bool(p.get("write", False)),
            suspend=bool(p.get("suspend", True)), context_refs=p.get("context_refs"),
            token_budget=p.get("token_budget"), max_depth=p.get("max_depth"),
            verify_cmd=str(p.get("verify_cmd") or ""), auto_rework=int(p.get("auto_rework", 0)),
            fast=p.get("fast"), effort=str(p.get("effort") or ""),
            ir_contract=str(p.get("ir_contract") or ""), write_scope=p.get("write_scope"),
            timeout_sec=p.get("timeout_sec"), request_id=str(p.get("request_id") or ""),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "resume":
        return svc.swarm_resume(
            sid, worker=str(p.get("worker") or ""), message=str(p.get("message") or ""),
            context_refs=p.get("context_refs"), suspend=p.get("suspend"), write=p.get("write"),
            verify_cmd=str(p.get("verify_cmd") or ""), auto_rework=p.get("auto_rework"),
            fast=p.get("fast"), effort=str(p.get("effort") or ""),
            timeout_sec=p.get("timeout_sec"), request_id=str(p.get("request_id") or ""),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "a2a":
        return svc.swarm_a2a(
            sid, to_worker=str(p.get("to_worker") or ""), message=str(p.get("message") or ""),
            from_worker=str(p.get("from_worker") or "coordinator"), context_refs=p.get("context_refs"),
            wake=bool(p.get("wake", True)), request_id=str(p.get("request_id") or ""),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "status":
        return svc.swarm_status(sid, wave=p.get("wave"), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "health":
        return svc.swarm_health(
            sid, stall_sec=int(p.get("stall_sec", 180)), auto_trip_budget=bool(p.get("auto_trip_budget", True)),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "board":
        return svc.swarm_board(
            sid, after=int(p.get("after", 0)), limit=int(p.get("limit", 50)),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "post":
        return svc.swarm_post(
            sid, body=str(p.get("body") or ""), author=str(p.get("author") or "coordinator"),
            artifacts=p.get("artifacts"), project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "prune":
        return svc.swarm_prune(
            sid, worker=str(p.get("worker") or ""), reason=str(p.get("reason") or ""),
            evidence=str(p.get("evidence") or ""), do_not_retry=bool(p.get("do_not_retry", True)),
            cleanup=bool(p.get("cleanup", False)), project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "kill":
        return svc.swarm_kill(
            sid, worker=str(p.get("worker") or ""), reason=str(p.get("reason") or "killed"),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "verify":
        return svc.swarm_verify(
            sid, worker=str(p.get("worker") or ""), cmd=str(p.get("cmd") or ""),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "summary":
        return svc.swarm_summary(sid, project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "model":
        return svc.swarm_model(sid, model=str(p.get("model") or ""), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "finalize":
        return svc.swarm_finalize(sid, cleanup=bool(p.get("cleanup", False)), project_root=p.get("project_root"), db_path=p.get("db_path"))
    return _err("INVALID_ARGUMENT", f"unknown rpc command: {cmd}")


def _add_common_db(p: argparse.ArgumentParser) -> None:
    p.add_argument("--project-root", default=None)
    p.add_argument("--db", default=None)
    p.add_argument("--json", action="store_true")


def _add_fast_effort(p: argparse.ArgumentParser) -> None:
    fg = p.add_mutually_exclusive_group()
    fg.add_argument("--fast", dest="fast", action="store_true", default=None, help="Enable Codex priority Fast Mode")
    fg.add_argument("--no-fast", dest="fast", action="store_false", default=None, help="Disable Codex priority Fast Mode")
    p.add_argument("--effort", default="", help="Reasoning effort override (low|medium|high|xhigh|ultra)")


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="rds swarm", description="User-triggered RLM coroutine & multi-harness RDS Swarm coordinator.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_i = sub.add_parser("init")
    p_i.add_argument("--title", required=True)
    p_i.add_argument("--model", default="")
    p_i.add_argument("--harness", choices=rds_harness.VALID_HARNESS_OPTS, default="pi")
    p_i.add_argument("--workspace-mode", choices=VALID_MODES, default="branch")
    p_i.add_argument("--base-ref", default="")
    p_i.add_argument("--max-parallel", type=int, default=4)
    p_i.add_argument("--max-workers", type=int, default=32)
    p_i.add_argument("--max-depth", type=int, default=3)
    p_i.add_argument("--token-budget", type=int, default=0)
    p_i.add_argument("--global-token-budget", type=int, default=0)
    p_i.add_argument("--timeout", type=int, default=300)
    p_i.add_argument("--verify-cmd", default="")
    p_i.add_argument("--ir-contract", default="", help="Canonical shared IR path/spec for DDD value-stream workers")
    p_i.add_argument("--request-id", default="")
    _add_fast_effort(p_i)
    _add_common_db(p_i)

    for cname in ("add", "expand"):
        p = sub.add_parser(cname)
        p.add_argument("swarm_id")
        p.add_argument("--name", required=True)
        p.add_argument("--n", type=int, default=None)
        p.add_argument("--brief", default="")
        p.add_argument("--tasks", default="")
        p.add_argument("--task", action="append", default=[])
        p.add_argument("--from", dest="from_workers", action="append", default=[])
        p.add_argument("--write", action="store_true")
        if cname == "expand":
            p.add_argument("--allow-unverified", action="store_true")
        p.add_argument("--harness", default="")
        p.add_argument("--model", default="")
        p.add_argument("--workspace-mode", default="")
        p.add_argument("--verify-cmd", default="")
        p.add_argument("--ir-contract", default="", help="Canonical shared IR path/spec (anti-shadow-IR contract)")
        p.add_argument("--write-scope", action="append", default=[], help="Owned write glob(s) for single-writer lease")
        p.add_argument("--context-ref", dest="context_refs", action="append", default=[])
        p.add_argument("--token-budget", type=int, default=None)
        p.add_argument("--max-depth", type=int, default=None)
        p.add_argument("--suspend", action="store_true")
        p.add_argument("--auto-rework", type=int, default=0)
        p.add_argument("--timeout", type=int, default=None)
        p.add_argument("--request-id", default="")
        _add_fast_effort(p)
        _add_common_db(p)

    p_cl = sub.add_parser("call")
    p_cl.add_argument("swarm_id")
    p_cl.add_argument("--parent", required=True)
    p_cl.add_argument("--name", required=True)
    p_cl.add_argument("--brief", required=True)
    p_cl.add_argument("--harness", default="")
    p_cl.add_argument("--model", default="")
    p_cl.add_argument("--workspace-mode", default="")
    p_cl.add_argument("--write", action="store_true")
    p_cl.add_argument("--no-suspend", action="store_true")
    p_cl.add_argument("--context-ref", dest="context_refs", action="append", default=[])
    p_cl.add_argument("--token-budget", type=int, default=None)
    p_cl.add_argument("--max-depth", type=int, default=None)
    p_cl.add_argument("--verify-cmd", default="")
    p_cl.add_argument("--ir-contract", default="", help="Canonical shared IR path/spec (anti-shadow-IR contract)")
    p_cl.add_argument("--write-scope", action="append", default=[], help="Owned write glob(s) for single-writer lease")
    p_cl.add_argument("--auto-rework", type=int, default=0)
    p_cl.add_argument("--timeout", type=int, default=None)
    p_cl.add_argument("--request-id", default="")
    _add_fast_effort(p_cl)
    _add_common_db(p_cl)

    p_rs = sub.add_parser("resume")
    p_rs.add_argument("swarm_id")
    p_rs.add_argument("worker_pos", nargs="?")
    p_rs.add_argument("--worker", default="")
    p_rs.add_argument("--message", required=True)
    p_rs.add_argument("--context-ref", dest="context_refs", action="append", default=[])
    p_rs.add_argument("--suspend", dest="suspend_opt", action="store_true", default=None)
    p_rs.add_argument("--no-suspend", dest="suspend_opt", action="store_false")
    p_rs.add_argument("--write", dest="write_opt", action="store_true", default=None)
    p_rs.add_argument("--verify-cmd", default="")
    p_rs.add_argument("--auto-rework", type=int, default=None)
    p_rs.add_argument("--timeout", type=int, default=None)
    p_rs.add_argument("--request-id", default="")
    _add_fast_effort(p_rs)
    _add_common_db(p_rs)

    p_a2 = sub.add_parser("a2a")
    p_a2.add_argument("swarm_id")
    p_a2.add_argument("--from", dest="from_worker", default="coordinator")
    p_a2.add_argument("--to", dest="to_worker", required=True)
    p_a2.add_argument("--message", required=True)
    p_a2.add_argument("--context-ref", dest="context_refs", action="append", default=[])
    p_a2.add_argument("--no-wake", action="store_true")
    p_a2.add_argument("--request-id", default="")
    _add_common_db(p_a2)

    p_hn = sub.add_parser("harnesses")
    p_hn.add_argument("--no-version", action="store_true")
    p_hn.add_argument("--timeout", type=float, default=4.0)
    p_hn.add_argument("--json", action="store_true")

    p_st = sub.add_parser("status")
    p_st.add_argument("swarm_id")
    p_st.add_argument("--wave", type=int, default=None)
    _add_common_db(p_st)

    p_hl = sub.add_parser("health")
    p_hl.add_argument("swarm_id")
    p_hl.add_argument("--stall-sec", type=int, default=180)
    p_hl.add_argument("--no-trip", action="store_true")
    _add_common_db(p_hl)

    p_bd = sub.add_parser("board")
    p_bd.add_argument("swarm_id")
    p_bd.add_argument("--after", type=int, default=0)
    p_bd.add_argument("--limit", type=int, default=50)
    _add_common_db(p_bd)

    p_po = sub.add_parser("post")
    p_po.add_argument("swarm_id")
    p_po.add_argument("--author", default="coordinator")
    p_po.add_argument("--body", required=True)
    p_po.add_argument("--artifact", action="append", default=[])
    _add_common_db(p_po)

    p_pr = sub.add_parser("prune")
    p_pr.add_argument("swarm_id")
    p_pr.add_argument("worker_pos", nargs="?")
    p_pr.add_argument("--worker", default="")
    p_pr.add_argument("--reason", required=True)
    p_pr.add_argument("--evidence", required=True)
    p_pr.add_argument("--no-do-not-retry", action="store_true")
    p_pr.add_argument("--cleanup", action="store_true")
    _add_common_db(p_pr)

    p_kl = sub.add_parser("kill")
    p_kl.add_argument("swarm_id")
    p_kl.add_argument("worker_pos", nargs="?")
    p_kl.add_argument("--worker", default="")
    p_kl.add_argument("--reason", default="killed")
    _add_common_db(p_kl)

    p_vr = sub.add_parser("verify")
    p_vr.add_argument("swarm_id")
    p_vr.add_argument("worker_pos", nargs="?")
    p_vr.add_argument("--worker", default="")
    p_vr.add_argument("--cmd", dest="verify_override", default="")
    _add_common_db(p_vr)

    p_su = sub.add_parser("summary")
    p_su.add_argument("swarm_id")
    _add_common_db(p_su)

    p_md = sub.add_parser("model")
    p_md.add_argument("swarm_id")
    p_md.add_argument("new_model", nargs="?", default="")
    _add_common_db(p_md)

    p_fn = sub.add_parser("finalize")
    p_fn.add_argument("swarm_id")
    p_fn.add_argument("--cleanup", action="store_true")
    _add_common_db(p_fn)

    p_ip = sub.add_parser("install-pi")
    p_ip.add_argument("--dest", default=None)
    p_ip.add_argument("--json", action="store_true")

    sub.add_parser("mcp")
    p_rpc = sub.add_parser("_rpc")
    p_rpc.add_argument("rpc_cmd")
    return ap


def _read_tasks_opt(tasks_file: str, inline_tasks: list[str]) -> list[str]:
    out = [t for t in inline_tasks if t.strip()]
    if tasks_file:
        raw_s = (sys.stdin.read() if tasks_file == "-" else Path(tasks_file).read_text(encoding="utf-8-sig")).strip()
        if raw_s.startswith("["):
            out.extend(str(x).strip() for x in json.loads(raw_s) if str(x).strip())
        else:
            out.extend(ln.strip() for ln in raw_s.splitlines() if ln.strip())
    return out


def main(argv: list[str] | None = None) -> int:
    svc = _svc()
    ap = _build_parser()
    args = ap.parse_args(argv)
    if args.cmd == "mcp":
        import rds_swarm_mcp

        return rds_swarm_mcp.main([])
    if args.cmd == "_rpc":
        try:
            payload = json.loads(sys.stdin.read() or "{}")
            res = _dispatch_rpc(args.rpc_cmd, payload if isinstance(payload, dict) else {})
        except Exception as exc:
            res = _err("INVALID_ARGUMENT", f"invalid rpc payload: {type(exc).__name__}")
        print(json.dumps(res, ensure_ascii=False))
        return _exit_code(res)

    try:
        if args.cmd == "install-pi":
            res = install_pi(args.dest)
        elif args.cmd == "harnesses":
            res = svc.swarm_harnesses(include_version=not args.no_version, timeout=args.timeout)
        elif args.cmd == "init":
            res = svc.swarm_init(
                title=args.title, project_root=args.project_root, model=args.model, harness=args.harness,
                workspace_mode=args.workspace_mode, base_ref=args.base_ref, max_parallel=args.max_parallel,
                max_workers=args.max_workers, max_depth=args.max_depth, token_budget=args.token_budget,
                global_token_budget=args.global_token_budget, fast=args.fast, effort=args.effort,
                ir_contract=args.ir_contract,
                timeout_sec=args.timeout, verify_cmd=args.verify_cmd, request_id=args.request_id, db_path=args.db,
            )
        elif args.cmd in ("add", "expand"):
            tlist = _read_tasks_opt(args.tasks, args.task)
            fn = svc.swarm_expand if args.cmd == "expand" else svc.swarm_add
            kw: dict[str, Any] = dict(
                name=args.name, n=args.n, brief=args.brief, tasks=tlist or None, from_workers=args.from_workers,
                write=args.write, harness=args.harness, model=args.model, workspace_mode=args.workspace_mode,
                verify_cmd=args.verify_cmd, context_refs=_parse_context_ref_cli(args.context_refs),
                token_budget=args.token_budget, max_depth=args.max_depth, suspend=args.suspend,
                auto_rework=args.auto_rework, fast=args.fast, effort=args.effort,
                ir_contract=args.ir_contract, write_scope=args.write_scope,
                timeout_sec=args.timeout, request_id=args.request_id,
                project_root=args.project_root, db_path=args.db,
            )
            if args.cmd == "expand":
                kw["allow_unverified"] = args.allow_unverified
            res = fn(args.swarm_id, **kw)
        elif args.cmd == "call":
            res = svc.swarm_call(
                args.swarm_id, parent_worker=args.parent, name=args.name, brief=args.brief,
                harness=args.harness, model=args.model, workspace_mode=args.workspace_mode, write=args.write,
                suspend=not args.no_suspend, context_refs=_parse_context_ref_cli(args.context_refs),
                token_budget=args.token_budget, max_depth=args.max_depth, verify_cmd=args.verify_cmd,
                auto_rework=args.auto_rework, fast=args.fast, effort=args.effort,
                ir_contract=args.ir_contract, write_scope=args.write_scope,
                timeout_sec=args.timeout, request_id=args.request_id,
                project_root=args.project_root, db_path=args.db,
            )
        elif args.cmd == "resume":
            w = (args.worker or args.worker_pos or "").strip()
            res = svc.swarm_resume(
                args.swarm_id, worker=w, message=args.message, context_refs=_parse_context_ref_cli(args.context_refs),
                suspend=args.suspend_opt, write=args.write_opt, verify_cmd=args.verify_cmd,
                auto_rework=args.auto_rework, fast=args.fast, effort=args.effort,
                timeout_sec=args.timeout, request_id=args.request_id,
                project_root=args.project_root, db_path=args.db,
            )
        elif args.cmd == "a2a":
            res = svc.swarm_a2a(
                args.swarm_id, to_worker=args.to_worker, message=args.message, from_worker=args.from_worker,
                context_refs=_parse_context_ref_cli(args.context_refs), wake=not args.no_wake,
                request_id=args.request_id, project_root=args.project_root, db_path=args.db,
            )
        elif args.cmd == "status":
            res = svc.swarm_status(args.swarm_id, wave=args.wave, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "health":
            res = svc.swarm_health(
                args.swarm_id, stall_sec=args.stall_sec, auto_trip_budget=not args.no_trip,
                project_root=args.project_root, db_path=args.db,
            )
        elif args.cmd == "board":
            res = svc.swarm_board(args.swarm_id, after=args.after, limit=args.limit, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "post":
            res = svc.swarm_post(
                args.swarm_id, body=args.body, author=args.author, artifacts=args.artifact,
                project_root=args.project_root, db_path=args.db,
            )
        elif args.cmd == "prune":
            w = (args.worker or args.worker_pos or "").strip()
            res = svc.swarm_prune(
                args.swarm_id, worker=w, reason=args.reason, evidence=args.evidence,
                do_not_retry=not args.no_do_not_retry, cleanup=args.cleanup,
                project_root=args.project_root, db_path=args.db,
            )
        elif args.cmd == "kill":
            w = (args.worker or args.worker_pos or "").strip()
            res = svc.swarm_kill(args.swarm_id, worker=w, reason=args.reason, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "verify":
            w = (args.worker or args.worker_pos or "").strip()
            res = svc.swarm_verify(
                args.swarm_id, worker=w, cmd=args.verify_override, project_root=args.project_root, db_path=args.db,
            )
        elif args.cmd == "summary":
            res = svc.swarm_summary(args.swarm_id, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "model":
            res = svc.swarm_model(args.swarm_id, model=args.new_model, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "finalize":
            res = svc.swarm_finalize(args.swarm_id, cleanup=args.cleanup, project_root=args.project_root, db_path=args.db)
        else:
            res = _err("INVALID_ARGUMENT", f"unknown command: {args.cmd}")
    except Exception as exc:
        res = _err("INTERNAL_ERROR", f"internal swarm error ({type(exc).__name__})")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return _exit_code(res)
