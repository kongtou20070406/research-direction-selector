"""Swarm runtime helpers: model resolution, prompt assembly, process-tree killing, verifier, and supervisor spawn."""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_compute_leases  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
DEFAULT_FALLBACK_MODEL = "stepthesis/step-5"
READONLY_TOOLS = "read,grep,find,ls"
WRITE_TOOLS = "read,edit,write,bash,grep,find,ls"


def resolve_swarm_model(explicit_model: str = "") -> str:
    """Resolve model in strict priority: explicit -> swarm-worker -> pi-worker -> stepthesis/step-5."""
    exp = (explicit_model or "").strip()
    if exp:
        return exp
    for role in ("swarm-worker", "pi-worker"):
        cand = (rds_profile.role_model(role) or "").strip()
        if cand and cand != role and not rds_profile.is_unmapped_role(cand):
            return cand
    return DEFAULT_FALLBACK_MODEL


def truncate_gist(text: str, *, max_lines: int = 12, max_chars: int = 1600) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    lines = raw.splitlines()
    truncated = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    out = "\n".join(lines).strip()
    if len(out) > max_chars:
        out = out[: max_chars - 14].rstrip()
        truncated = True
    return f"{out}\n[truncated]" if truncated else out


def sanitize_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in list(raw.items())[:24]:
        key = str(k).strip()[:64]
        if not key:
            continue
        if isinstance(v, bool):
            clean[key] = v
        elif isinstance(v, (int, float)) and math.isfinite(float(v)):
            clean[key] = v
        elif isinstance(v, str):
            clean[key] = v.strip()[:120]
    return clean


def parse_worker_protocol(text: str, parsed_json: dict[str, Any] | None) -> dict[str, Any]:
    """Parse structured worker output (`gist`, `artifact_paths`, `mentions`, `metrics`) with safe fallback."""
    obj = parsed_json if isinstance(parsed_json, dict) else {}
    gist_raw = str(obj.get("gist") or text or "").strip()
    gist = truncate_gist(gist_raw)
    arts = [str(p).strip() for p in (obj.get("artifact_paths") or []) if isinstance(p, str) and str(p).strip()][:20]
    mentions = [str(m).strip().lstrip("@") for m in (obj.get("mentions") or []) if isinstance(m, str) and str(m).strip()][:12]
    metrics = sanitize_metrics(obj.get("metrics"))
    return {"gist": gist, "artifact_paths": arts, "mentions": mentions, "metrics": metrics}


def kill_process_tree(
    child_pid: int | None, supervisor_pid: int | None, *, runner=None, pid_alive_fn=None
) -> tuple[list[int], list[int]]:
    """Terminate worker child process tree first, then supervisor; return `(attempted_pids, still_alive_pids)`."""
    attempted: list[int] = []
    seen: set[int] = set()
    targets = [p for p in (child_pid, supervisor_pid) if isinstance(p, int) and p > 0]
    for pid in targets:
        if pid in seen:
            continue
        seen.add(pid)
        attempted.append(pid)
        if runner is not None:
            runner(pid)
            continue
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, stdin=subprocess.DEVNULL, shell=False,
                creationflags=_WIN_NO_WINDOW, timeout=10, check=False,
            )
            time.sleep(0.05)
        else:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(pid, sig)
                except ProcessLookupError:
                    break
                except OSError:
                    try:
                        os.kill(pid, sig)
                    except OSError:
                        break
                if sig == signal.SIGTERM:
                    time.sleep(0.2)
    if pid_alive_fn is not None:
        still_alive = [pid for pid in attempted if pid_alive_fn(pid)]
    elif runner is not None:
        still_alive = []
    else:
        still_alive = [pid for pid in attempted if rds_compute_leases._pid_alive(pid)]
    return attempted, still_alive


def run_verifier(cmd: str, cwd: Path, *, timeout_sec: int = 120) -> dict[str, Any]:
    """Execute trusted local verifier command; kill whole process tree on timeout and extract optional JSON metrics."""
    cmd_s = (cmd or "").strip()
    if not cmd_s:
        return {"status": "skipped", "returncode": None, "metrics": {}}
    if os.name == "nt":
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        proc_cmd: list[str] | str = f'"{comspec}" /d /s /c "{cmd_s}"'
        extra: dict[str, Any] = {"creationflags": _WIN_NO_WINDOW | _WIN_NEW_GROUP}
    else:
        proc_cmd = ["/bin/sh", "-c", cmd_s]
        extra = {"start_new_session": True}
    try:
        proc = subprocess.Popen(
            proc_cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, shell=False, **extra,
        )
    except OSError as exc:
        return {"status": "failed", "returncode": 127, "metrics": {}, "error": type(exc).__name__}
    try:
        stdout, _stderr = proc.communicate(timeout=max(1, int(timeout_sec)))
    except subprocess.TimeoutExpired:
        kill_process_tree(proc.pid, None)
        try:
            proc.communicate(timeout=3)
        except Exception:
            pass
        return {"status": "failed", "returncode": 124, "metrics": {}, "error": "VERIFIER_TIMEOUT"}

    metrics: dict[str, Any] = {}
    for line in reversed((stdout or "").splitlines()):
        s = line.strip()
        if not s:
            continue
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    metrics = sanitize_metrics(obj.get("metrics") if isinstance(obj.get("metrics"), dict) else obj)
            except ValueError:
                pass
        break
    return {
        "status": "passed" if proc.returncode == 0 else "failed",
        "returncode": int(proc.returncode),
        "metrics": metrics,
    }


def build_worker_prompt(
    *,
    swarm: dict[str, Any],
    worker: dict[str, Any],
    parent_rows: list[dict[str, Any]],
    tombstones: list[dict[str, Any]],
    pending_mentions: list[str],
    patch_paths: list[str] = (),
) -> str:
    """Assemble isolated worker prompt carrying taste anchor, tombstones, parent lineage, and strict JSON output contract."""
    parts: list[str] = []
    taste = rds_taste.build_taste_block(query=worker["brief"][:200], project_root=Path(swarm["project_root"]), compact=True, anchor_limit=2)
    if taste:
        parts.append(f"## Active Scientific Taste\n{taste}")
    parts.append(
        f"## Swarm Assignment\n"
        f"- Swarm: {swarm['title']} ({swarm['swarm_id']})\n"
        f"- Worker: {worker['worker_name']} (wave {worker['wave']}, workspace={worker['workspace_mode']})\n"
        f"- Workdir: {worker['workdir']}"
    )
    if tombstones:
        lines = ["## Pruned Branch Tombstones (MANDATORY CONSTRAINTS)"]
        for t in tombstones:
            rule = "DO NOT RETRY" if t.get("do_not_retry") else "ONLY RETRY WITH NEW DISCRIMINATING EVIDENCE"
            lines.append(
                f"- [tombstone#{t['id']}] branch={t['branch']} | {rule} | "
                f"reason={t['reason']} | evidence={t['evidence']}"
            )
        parts.append("\n".join(lines))
    if parent_rows:
        lines = ["## Parent Wave Results (Build Directly on These Verified Findings)"]
        for p in parent_rows:
            p_arts = p.get("artifact_paths") or "[]"
            lines.append(f"- Parent `{p['worker_name']}` (wave {p['wave']}, verifier={p.get('verifier_status')}):\n  gist: {(p.get('gist') or '').strip()}\n  artifacts: {p_arts}")
        if patch_paths:
            lines.append("- Parent diff patches staged at: " + ", ".join(patch_paths))
        parts.append("\n".join(lines))
    if pending_mentions:
        lines = ["## New Board Mentions / Follow-Up Instructions"]
        for msg in pending_mentions:
            lines.append(f"- {msg}")
        parts.append("\n".join(lines))
    parts.append(f"## Brief\n{worker['brief']}")
    parts.append(
        "## Required Final Output Protocol (JSON only)\n"
        "Return a single JSON object as your final answer:\n"
        '{"gist": "<=12 concise lines of factual findings/changes", '
        '"artifact_paths": ["repo-relative/path"], '
        '"mentions": ["optional-peer-worker"], '
        '"metrics": {"optional_metric": 0.0}}'
    )
    return "\n\n".join(parts) + "\n"


def spawn_supervisor(
    *,
    db_path: Path,
    swarm_id: str,
    worker_name: str,
    launch_id: str,
    log_path: Path,
    write_enabled: bool = False,
) -> int:
    """Spawn detached Python supervisor process for one swarm worker."""
    runner_script = _HERE / "rds_swarm_runner.py"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        sys.executable, "-E", "-s", "-X", "utf8", "-B", str(runner_script),
        "--db", str(db_path),
        "--swarm-id", swarm_id,
        "--worker-name", worker_name,
        "--launch-id", launch_id,
    ]
    if write_enabled:
        argv.append("--write")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "close_fds": True, "shell": False, "env": env}
    if os.name == "nt":
        kw["creationflags"] = _WIN_NO_WINDOW | _WIN_NEW_GROUP
    else:
        kw["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(argv, stdout=log_fh, stderr=log_fh, **kw)
    return int(proc.pid)
