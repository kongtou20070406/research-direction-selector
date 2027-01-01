"""Zero-token live retry-cascade, swarm-chatter, shell-hygiene & overnight autonomy supervisor (`rds decide`).

Unifies runtime telemetry across providers (closing the Codex `is_error=0` blind spot and async
`exit 0` reminder crash hiding), enforces 3-error `TRIP_DIAGNOSE` / 5-error `TRIP_HALT_ESCALATE`
circuit breakers, guards Conway IR/glob boundaries, auto-renews active overnight job leases, and
parks genuine Pareto / `GOAL.md` forks without mutating `GOAL.md`.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import fnmatch
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import rds_fs_util  # noqa: E402
import rds_research_audit  # noqa: E402
import rds_workspace  # noqa: E402

_HIDDEN_CRASH_RE = re.compile(
    r"(?:Traceback\s*\(most\s+recent\s+call\s+last\)|CUDA\s+out\s+of\s+memory|OutOfMemoryError|"
    r"FakeTensorMode|UnsupportedOperatorException|RuntimeError:|AssertionError:|TypeError:)",
    re.I,
)
_BASH_DOUBLE_QUOTED_PS_VAR_RE = re.compile(r'\bbash\s+-[lc]+\s+"[^"]*(?<!\\)\$[A-Za-z_][A-Za-z0-9_]*[^"]*"')
_IR_CLASS_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*(?:IR|IntermediateRep|GraphIR|ScheduleIR|SpecIR)$")


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _events_path(project_root: Path) -> Path:
    return Path(project_root).resolve() / ".rds" / "runtime_events.jsonl"


def inspect_output_for_hidden_crash(exit_code: int, stdout_text: str = "", stderr_text: str = "") -> dict[str, Any]:
    """Catch async/wrapped `exit 0` crashes (OOM, FakeTensor meta dispatch, Python tracebacks)."""
    combined = f"{stdout_text or ''}\n{stderr_text or ''}"
    m = _HIDDEN_CRASH_RE.search(combined)
    hidden = bool(int(exit_code) == 0 and m is not None)
    sig = m.group(0) if m else ""
    bucket = "ok"
    if int(exit_code) != 0 or hidden:
        low = combined.lower()
        if "out of memory" in low or "outofmemoryerror" in low:
            bucket = "cuda_oom"
        elif "faketensor" in low or "unsupportedoperatorexception" in low:
            bucket = "faketensor_meta_crash"
        elif "timeout" in low or "timed out" in low:
            bucket = "timeout_or_hang"
        elif "parsererror" in low or "syntaxerror" in low:
            bucket = "shell_quoting_syntax"
        else:
            bucket = "command_or_runtime_error"
    return {
        "effective_failed": int(exit_code) != 0 or hidden,
        "hidden_exit0_crash": hidden,
        "error_bucket": bucket,
        "crash_signature": sig,
    }


def record_runtime_event(
    project_root: Path,
    *,
    cmd_family: str,
    exit_code: int = 0,
    stdout_text: str = "",
    stderr_text: str = "",
    provider: str = "local",
    worker_id: str = "main",
    duration_ms: int = 0,
    edits_delta: int = 0,
    board_reads: int = 0,
    board_posts: int = 0,
    agent_tokens: int = 0,
    is_detached_gpu_job: bool = False,
) -> dict[str, Any]:
    root = Path(project_root).resolve()
    diag = inspect_output_for_hidden_crash(exit_code, stdout_text, stderr_text)
    ev = {
        "ts_utc": _utc_now(),
        "provider": provider,
        "worker_id": worker_id,
        "cmd_family": cmd_family,
        "raw_exit_code": int(exit_code),
        "effective_failed": diag["effective_failed"],
        "hidden_exit0_crash": diag["hidden_exit0_crash"],
        "error_bucket": diag["error_bucket"],
        "crash_signature": diag["crash_signature"],
        "duration_ms": int(duration_ms),
        "edits_delta": int(edits_delta),
        "board_reads": int(board_reads),
        "board_posts": int(board_posts),
        "agent_tokens": int(agent_tokens),
        "is_detached_gpu_job": bool(is_detached_gpu_job),
    }
    ep = _events_path(root)
    ep.parent.mkdir(parents=True, exist_ok=True)
    with ep.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return ev


def load_runtime_events(project_root: Path) -> list[dict[str, Any]]:
    ep = _events_path(project_root)
    if not ep.is_file():
        return []
    out: list[dict[str, Any]] = []
    for ln in ep.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if ln.strip():
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    out.append(obj)
            except ValueError:
                continue
    return out


def evaluate_runtime_breakers(
    project_root: Path,
    *,
    worker_id: str | None = None,
    max_worker_wall_s: float = 900.0,
    max_worker_tokens: int = 2_000_000,
) -> dict[str, Any]:
    """Evaluate 3-error TRIP_DIAGNOSE, 5-error TRIP_HALT_ESCALATE, chatter >3:1/5:1, and zombie LLM worker caps."""
    root = Path(project_root).resolve()
    events = load_runtime_events(root)
    scoped = [e for e in events if worker_id is None or e.get("worker_id") == worker_id]
    failed = [e for e in scoped if e.get("effective_failed")]

    streak = 0
    last_key: tuple[str, str] | None = None
    for ev in reversed(scoped):
        if not ev.get("effective_failed"):
            break
        key = (str(ev.get("cmd_family") or ""), str(ev.get("error_bucket") or ""))
        if last_key is None or key == last_key:
            streak += 1
            last_key = key
        else:
            break

    total_reads = sum(int(e.get("board_reads") or 0) for e in scoped)
    total_posts = sum(int(e.get("board_posts") or 0) for e in scoped)
    total_edits = sum(int(e.get("edits_delta") or 0) for e in scoped)
    llm_wall_s = sum(int(e.get("duration_ms") or 0) for e in scoped if not e.get("is_detached_gpu_job")) / 1000.0
    llm_tokens = sum(int(e.get("agent_tokens") or 0) for e in scoped if not e.get("is_detached_gpu_job"))

    read_post_ratio = round(total_reads / max(1, total_posts), 2) if total_reads > 0 else 0.0
    chatter_tripped = bool(
        (total_reads >= 15 and total_edits == 0 and read_post_ratio > 3.0)
        or (total_reads >= 20 and (total_reads / max(1, total_edits + total_posts)) > 5.0)
    )
    zombie_tripped = bool(llm_wall_s > max_worker_wall_s or llm_tokens > max_worker_tokens)

    trips: list[str] = []
    if len(failed) >= 5:
        trips.append("TRIP_HALT_ESCALATE")
    elif streak >= 3:
        trips.append("TRIP_DIAGNOSE")
    if chatter_tripped:
        trips.append("TRIP_CHATTER_BUDGET")
    if zombie_tripped:
        trips.append("TRIP_WORKER_BUDGET")

    partial_ir_path = ""
    if any(t in ("TRIP_HALT_ESCALATE", "TRIP_WORKER_BUDGET", "TRIP_CHATTER_BUDGET") for t in trips):
        p_ir = root / ".rds" / f"partial_ir_{worker_id or 'main'}.json"
        p_ir.parent.mkdir(parents=True, exist_ok=True)
        p_ir.write_text(
            json.dumps({
                "worker_id": worker_id or "main",
                "trips": trips,
                "failed_count": len(failed),
                "identical_streak": streak,
                "last_failure": failed[-1] if failed else None,
                "dumped_at": _utc_now(),
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        partial_ir_path = str(p_ir)

    return {
        "ok": not trips,
        "trips": trips,
        "identical_bucket_streak": streak,
        "total_failures": len(failed),
        "read_post_ratio": read_post_ratio,
        "llm_wall_s": round(llm_wall_s, 2),
        "llm_tokens": llm_tokens,
        "partial_ir_path": partial_ir_path,
    }


def check_shell_command_hygiene(command_line: str) -> dict[str, Any]:
    """Pre-exec shell check catching unescaped PowerShell/outer-shell `$var` inside double-quoted `bash -c`."""
    cmd = command_line or ""
    if m := _BASH_DOUBLE_QUOTED_PS_VAR_RE.search(cmd):
        return {
            "ok": False,
            "code": "SHELL_UNESCAPED_VAR_IN_BASH_QUOTES",
            "snippet": m.group(0)[:120],
            "fix": "Use single-quoted `@' ... '@ | python -` or single-quoted `bash -lc '...'` so outer shell never strips `$var`.",
        }
    return {"ok": True, "code": "OK"}


def check_worker_ir_boundary(
    modified_files: dict[str, str],
    *,
    canonical_ir_globs: list[str],
    owned_write_globs: list[str] | None = None,
) -> dict[str, Any]:
    """AST & write-lease check preventing Conway shadow-IR invention and out-of-scope file edits."""
    errors: list[str] = []
    ir_globs = [g.replace("\\", "/").strip("/") for g in canonical_ir_globs if g.strip()]
    write_globs = [g.replace("\\", "/").strip("/") for g in (owned_write_globs or []) if g.strip()]

    for rel_raw, src in modified_files.items():
        rel = rel_raw.replace("\\", "/").strip("/")
        if write_globs and not any(fnmatch.fnmatchcase(rel, g) or rel.startswith(g.rstrip("*") + "/") for g in write_globs):
            errors.append(f"WRITE_SCOPE_VIOLATION: `{rel}` outside owned_write_globs {write_globs}")
        in_canonical_ir = any(fnmatch.fnmatchcase(rel, g) or rel.startswith(g.rstrip("*") + "/") for g in ir_globs)
        if rel.endswith(".py") and not in_canonical_ir:
            try:
                tree = ast.parse(src)
            except SyntaxError as exc:
                errors.append(f"SYNTAX_ERROR: `{rel}` ({exc.msg})")
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and _IR_CLASS_RE.match(node.name):
                    errors.append(
                        f"WORKER_IR_BOUNDARY_VIOLATION: shadow IR class `{node.name}` defined in `{rel}` "
                        f"outside canonical IR owner {ir_globs}"
                    )
    return {"ok": not errors, "errors": errors}


def renew_job_lease(
    lease: dict[str, Any],
    *,
    heartbeat_alive: bool,
    step_progress_delta: int = 0,
    extend_seconds: int = 25_200,
) -> dict[str, Any]:
    """Auto-renew long (>7h) overnight GPU job wait slices silently while job heartbeat advances."""
    if not heartbeat_alive:
        return {"ok": False, "action": "LEASE_EXPIRED_RECOVER_OR_CLOSE", "permission_stalls": 0}
    updated = dict(lease)
    updated["ttl_seconds"] = int(lease.get("ttl_seconds") or 0) + int(extend_seconds)
    updated["renewals"] = int(lease.get("renewals") or 0) + 1
    updated["last_step_delta"] = int(step_progress_delta)
    updated["renewed_at"] = _utc_now()
    return {"ok": True, "action": "SILENT_AUTO_RENEWED", "permission_stalls": 0, "lease": updated}


def park_overnight_proposal(
    project_root: Path,
    *,
    proposal_id: str,
    title: str,
    rationale: str,
    options_md: str = "",
    ready_leaves: list[str] | None = None,
) -> dict[str, Any]:
    """Stage Pareto / GOAL / benchmark-change proposals into `.rds/candidates/overnight_<id>/` leaving `GOAL.md` untouched."""
    root = Path(project_root).resolve()
    goal_p = root / "GOAL.md"
    goal_sha_before = hashlib.sha256(goal_p.read_bytes()).hexdigest() if goal_p.is_file() else ""
    pid = re.sub(r"[^A-Za-z0-9._-]", "_", (proposal_id or "fork").strip())
    cdir = root / ".rds" / "candidates" / f"overnight_{pid}"
    cdir.mkdir(parents=True, exist_ok=True)
    prop_md = "\n".join([
        f"# Overnight Decision Card — {title}",
        f"- Parked at: {_utc_now()}",
        f"- Rationale: {rationale}",
        *(["", options_md.strip()] if options_md.strip() else []),
        "",
    ])
    (cdir / "proposal.md").write_text(prop_md, encoding="utf-8")
    goal_sha_after = hashlib.sha256(goal_p.read_bytes()).hexdigest() if goal_p.is_file() else ""
    leaves = list(ready_leaves or [])
    return {
        "ok": True,
        "parked_path": str(cdir / "proposal.md"),
        "goal_immutable_verified": goal_sha_before == goal_sha_after,
        "next_autonomous_leaf": leaves[0] if leaves else None,
        "permission_stalls": 0,
    }


def decide_top_level(
    target: Path | None,
    summary: str,
    *,
    overnight: bool = False,
    ready_leaves: list[str] | None = None,
    record: bool = True,
    **decision_kwargs: Any,
) -> dict[str, Any]:
    ws = rds_workspace.discover_workspace(target)
    root = Path(ws["project_root"]).resolve()
    res = rds_research_audit.evaluate_decision(summary, **decision_kwargs)
    if record and root.is_dir():
        dpath = root / ".rds" / "decisions.jsonl"
        dpath.parent.mkdir(parents=True, exist_ok=True)
        with dpath.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"created_at": _utc_now(), **res}, ensure_ascii=False) + "\n")
    if overnight and res["verdict"] == "ESCALATE_PARETO_FORK":
        park = park_overnight_proposal(
            root,
            proposal_id=hashlib.sha256(summary.encode("utf-8")).hexdigest()[:8],
            title=res["summary"][:80],
            rationale=", ".join(res["pareto_reasons"]),
            ready_leaves=ready_leaves,
        )
        res["overnight_parked"] = park
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds decide", description="Top-level 0-token 4-gate autonomy & overnight triage.")
    ap.add_argument("summary")
    ap.add_argument("--target", type=Path, default=None)
    ap.add_argument("--chosen", default="elevate_proof")
    ap.add_argument("--alt", default="none")
    ap.add_argument("--elevation-available", action="store_true")
    ap.add_argument("--gpu-min", type=float, default=0.0)
    ap.add_argument("--probe-min", type=float, default=0.0)
    ap.add_argument("--subtasks", type=int, default=1)
    ap.add_argument("--parallel-workers", type=int, default=1)
    ap.add_argument("--rationale", default="")
    ap.add_argument("--deadline", action="store_true")
    ap.add_argument("--unprobed", action="store_true")
    ap.add_argument("--falsify-line", default="")
    ap.add_argument("--ab-poll", action="store_true")
    ap.add_argument("--changes-goal-or-sampling", action="store_true")
    ap.add_argument("--deletes-prose-or-component", action="store_true")
    ap.add_argument("--failures", type=int, default=0)
    ap.add_argument("--overnight", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = decide_top_level(
        args.target, args.summary, overnight=args.overnight, record=not args.dry_run,
        chosen_kind=args.chosen, alternative_kind=args.alt, elevation_available=args.elevation_available,
        gpu_minutes=args.gpu_min, cpu_probe_minutes=args.probe_min,
        subtasks=args.subtasks, parallel_workers=args.parallel_workers,
        rationale=args.rationale, deadline_freeze=args.deadline,
        probed_yet=not args.unprobed,
        falsification_line=args.falsify_line, ab_poll=args.ab_poll,
        changes_goal_or_sampling=args.changes_goal_or_sampling,
        deletes_prose_or_verified_component=args.deletes_prose_or_component,
        consecutive_failures=args.failures,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2 if args.json else None))
    return 0 if res.get("quality_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
