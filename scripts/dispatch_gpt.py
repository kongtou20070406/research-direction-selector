"""Slim Codex worker dispatcher with automatic Scientific Taste injection and protected-SHA acceptance."""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
RG_SCRIPTS = REPO_ROOT / "skills" / "research-gate" / "scripts"
for _p in (str(SCRIPTS_DIR), str(RG_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accept_worker_deliverable as awd  # noqa: E402
import rds_frontier_align  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402

_REAL_SUBPROCESS_RUN = subprocess.run


def _resolve_default_worker_model(sandbox: str) -> str:
    """Route read-only deep analysis to research/frontier/reviewer workers; keep write jobs on engineering-worker."""
    if sandbox != "read-only":
        return rds_profile.role_model("engineering-worker")
    prof = rds_profile.load_profile()
    if prof.get("quota_routing") is True and isinstance(prof.get("quota_pools"), dict) and prof["quota_pools"]:
        chosen = rds_profile.role_model("research-worker")
        if chosen and not rds_profile.is_unmapped_role(chosen):
            return chosen
    models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
    for role in ("research-worker", "frontier-worker", "independent-reviewer", "engineering-worker"):
        if models_map.get(role):
            chosen = rds_profile.role_model(role)
            if chosen and not rds_profile.is_unmapped_role(chosen):
                return chosen
    return rds_profile.role_model("engineering-worker")


def _append_ledger(ledger: Path | None, record: dict) -> None:
    if ledger is None:
        return
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def dispatch_worker(
    *,
    repo: Path,
    task_id: str,
    prompt: str,
    model: str = "",
    effort: str = "high",
    sandbox: str = "read-only",
    allow: list[str] | None = None,
    protect: list[str] | None = None,
    pytest_targets: list[str] | None = None,
    verify_cmd: str = "",
    timeout: float | int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: float | int = rds_profile.DEFAULT_IDLE_TIMEOUT,
    allow_dirty: bool = False,
    ledger: Path | None = None,
    runner=None,
) -> dict:
    repo = repo.resolve()
    eff_model = rds_profile.role_model(model) if model else _resolve_default_worker_model(sandbox)
    preexisting_dirty = awd.git_changed_files(repo)

    # Read-only workers tolerate parallel-session dirty trees; write workers fail fast unless explicitly allowed.
    if sandbox != "read-only" and not allow_dirty and preexisting_dirty:
        msg = (
            f"workspace-write refused on dirty tree (parallel session edits: {preexisting_dirty[:5]}). "
            "Use read-only mode, isolate a branch/worktree, commit/stash first, or pass --allow-dirty."
        )
        result = {
            "ok": False,
            "task_id": task_id,
            "model": eff_model,
            "sandbox": sandbox,
            "returncode": 2,
            "reply": "",
            "stderr": msg,
            "gate": {"ok": False, "changed": preexisting_dirty, "pytest_ok": True, "pytest_tail": "", "errors": [msg]},
            "verify_ok": True,
            "verify_tail": "",
            "timeout": timeout,
            "idle_timeout": idle_timeout,
            "timed_out_reason": "",
            "preexisting_dirty": preexisting_dirty[:20],
            "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
        }
        _append_ledger(ledger, {k: v for k, v in result.items() if k != "reply"})
        return result

    protected_before = awd.hash_paths(repo, protect or [])
    taste = rds_taste.build_taste_block(query=prompt[:200], project_root=repo, compact=True, anchor_limit=2)
    full_prompt = (f"{taste}\n\n" if taste else "") + prompt
    if allow:
        full_prompt += f"\n\nWrite scope (ONLY touch): {', '.join(allow)}"
    if protect:
        full_prompt += f"\nProtected (DO NOT MODIFY): {', '.join(protect)}"

    backend = rds_profile.detect_provider_backend()
    eff_runner = runner if runner is not None else (None if subprocess.run is _REAL_SUBPROCESS_RUN else subprocess.run)
    timed_out_reason = ""
    with tempfile.TemporaryDirectory(prefix=f"rds_disp_{task_id}_") as td:
        out_file = Path(td) / "reply.txt"
        cmd = rds_profile.build_codex_exec_cmd(
            cwd=repo, model=eff_model, effort=effort, sandbox=sandbox, out_file=out_file, ephemeral=True, backend=backend,
        )
        win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
        try:
            proc = rds_profile.run_agent_exec(
                cmd, prompt=full_prompt, cwd=repo, model=eff_model, effort=effort, sandbox=sandbox,
                out_file=out_file, timeout=timeout, idle_timeout=idle_timeout, runner=eff_runner, backend=backend,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
            )
            rc = proc.returncode
            reply = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
            raw_err = (proc.stderr or "").strip()
            err_lines = [ln for ln in raw_err.splitlines() if "WARN " not in ln]
            stderr = ("\n".join(err_lines) if err_lines else raw_err)[-600:]
        except rds_profile.IdleTimeoutExpired as exc:
            rc, reply, stderr, timed_out_reason = 1, "", f"{type(exc).__name__}: {exc}", "idle_timeout"
        except subprocess.TimeoutExpired as exc:
            rc, reply, stderr, timed_out_reason = 1, "", f"{type(exc).__name__}: {exc}", "wall_timeout"
        except OSError as exc:
            rc, reply, stderr = 1, "", f"{type(exc).__name__}: {exc}"

    gate = awd.accept_deliverable(
        repo,
        allow=allow if sandbox != "read-only" else None,
        protected_before=protected_before or None,
        pytest_targets=pytest_targets or None,
        read_only=(sandbox == "read-only"),
    )
    verify_ok = True
    verify_out = ""
    if verify_cmd and rc == 0 and gate["ok"]:
        vproc = subprocess.run(verify_cmd, cwd=repo, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False)
        verify_ok = vproc.returncode == 0
        verify_out = ((vproc.stdout or "") + "\n" + (vproc.stderr or "")).strip()[-800:]

    ok = (rc == 0) and gate["ok"] and verify_ok
    result = {
        "ok": ok,
        "task_id": task_id,
        "model": eff_model,
        "sandbox": sandbox,
        "returncode": rc,
        "reply": reply.strip()[:4000],
        "stderr": stderr,
        "gate": gate,
        "verify_ok": verify_ok,
        "verify_tail": verify_out,
        "timeout": timeout,
        "idle_timeout": idle_timeout,
        "timed_out_reason": timed_out_reason,
        "preexisting_dirty": preexisting_dirty[:20],
        "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    _append_ledger(ledger, {k: v for k, v in result.items() if k != "reply"})
    rds_frontier_align.record_offload_event(
        "dispatch_read_only" if sandbox == "read-only" else "dispatch_write",
        eff_model,
        transport=backend,
        meta={"ok": ok},
    )
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Dispatch one isolated worker and independently verify workspace edits.")
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--task-id", default="task")
    ap.add_argument("--prompt-file", type=Path, default=None)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--sandbox", choices=("read-only", "workspace-write"), default="workspace-write")
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--protect", action="append", default=[])
    ap.add_argument("--pytest-target", action="append", default=[])
    ap.add_argument("--verify-cmd", default="")
    ap.add_argument("--timeout", type=int, default=rds_profile.DEFAULT_EXEC_TIMEOUT, help="Wall-clock cap in seconds (0 = unlimited while streaming)")
    ap.add_argument("--idle-timeout", type=int, default=rds_profile.DEFAULT_IDLE_TIMEOUT, help="Streaming silence watchdog in seconds (0 = disabled)")
    ap.add_argument("--allow-dirty", action="store_true", help="Allow workspace-write on a pre-existing dirty git tree")
    ap.add_argument("--ledger", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    prompt = args.prompt_file.read_text(encoding="utf-8-sig") if args.prompt_file else args.prompt
    if not prompt.strip():
        ap.error("provide --prompt or --prompt-file")
    res = dispatch_worker(
        repo=args.repo, task_id=args.task_id, prompt=prompt, model=args.model, effort=args.effort,
        sandbox=args.sandbox, allow=args.allow or None, protect=args.protect or None,
        pytest_targets=args.pytest_target or None, verify_cmd=args.verify_cmd,
        timeout=args.timeout, idle_timeout=args.idle_timeout, allow_dirty=args.allow_dirty, ledger=args.ledger,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"DISPATCH [{res['task_id']}] {'PASS' if res['ok'] else 'FAIL'} model={res['model']} rc={res['returncode']}")
        if res["reply"]:
            print(res["reply"])
        if not res["ok"] and res.get("stderr"):
            print(f"  STDERR: {res['stderr']}", file=sys.stderr)
        for e in (res["gate"].get("errors") or []):
            print(f"  GATE_ERR: {e}", file=sys.stderr)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
