"""Core isolated `pi -p --mode json` worker engine, JSONL parser, state checkpoints, and pack installer."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
from uuid import uuid4

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (HERE, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import ops_common  # noqa: E402
import rds_profile  # noqa: E402

_WIN_KW = ops_common.WIN_NO_WINDOW
DEFAULT_TIMEOUT_SEC = 180


def _pi_default_model() -> str:
    """Read pi's configured defaultModel from ~/.pi/agent/settings.json if present."""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_PI_SETTINGS_PATH"):
        return ""
    raw_path = os.environ.get("RDS_PI_SETTINGS_PATH", "").strip()
    p = Path(raw_path) if raw_path else (Path.home() / ".pi" / "agent" / "settings.json")
    try:
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            return str(data.get("defaultModel") or "").strip()
    except (OSError, ValueError):
        pass
    return ""


def resolve_pi_model(cli_model: str = "") -> str:
    """Resolve model override: explicit --model > RDS_PI_MODEL > profile pi-worker (unless matching pi default)."""
    explicit = (cli_model or os.environ.get("RDS_PI_MODEL", "")).strip()
    if explicit:
        return explicit
    mapped = rds_profile.role_model("pi-worker")
    if not mapped or rds_profile.is_unmapped_role(mapped):
        return ""
    if mapped == _pi_default_model():
        return ""
    return mapped


def parse_pi_jsonl(raw_stdout: str) -> dict[str, Any]:
    """Deterministically parse `pi -p --mode json` LF-delimited JSONL output."""
    final_text = ""
    model = ""
    provider = ""
    stop_reason = ""
    error_message = ""
    turns = 0
    tool_calls = 0
    usage = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "cost": 0.0, "totalTokens": 0}
    events_seen = 0

    for raw_line in (raw_stdout or "").splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        events_seen += 1
        etype = ev.get("type")
        if etype == "tool_execution_start":
            tool_calls += 1
        elif etype == "message_end" and isinstance(ev.get("message"), dict):
            msg = ev["message"]
            if msg.get("role") == "assistant":
                turns += 1
                if msg.get("model"):
                    model = str(msg["model"])
                if msg.get("provider"):
                    provider = str(msg["provider"])
                if msg.get("stopReason"):
                    stop_reason = str(msg["stopReason"])
                if msg.get("errorMessage"):
                    error_message = str(msg["errorMessage"])
                u = msg.get("usage")
                if isinstance(u, dict):
                    usage["input"] += int(u.get("input") or 0)
                    usage["output"] += int(u.get("output") or 0)
                    usage["cacheRead"] += int(u.get("cacheRead") or 0)
                    usage["cacheWrite"] += int(u.get("cacheWrite") or 0)
                    cost_obj = u.get("cost")
                    if isinstance(cost_obj, dict):
                        usage["cost"] += float(cost_obj.get("total") or 0.0)
                    elif isinstance(cost_obj, (int, float)):
                        usage["cost"] += float(cost_obj)
                    usage["totalTokens"] = int(u.get("totalTokens") or usage["totalTokens"])
                chunks = [
                    part["text"]
                    for part in (msg.get("content") or [])
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str) and part["text"].strip()
                ]
                if chunks:
                    final_text = "\n".join(chunks).strip()

    return {
        "text": final_text,
        "assistant_turns": turns,
        "tool_calls": tool_calls,
        "model": model,
        "provider": provider,
        "stop_reason": stop_reason,
        "error_message": error_message,
        "usage": usage,
        "events_seen": events_seen,
    }


def extract_json_object(text: str) -> tuple[dict[str, Any] | None, str]:
    """Extract a single JSON object from raw text, fenced ```json blocks, or balanced braces."""
    raw = (text or "").strip()
    if not raw:
        return None, "empty assistant output"
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed, ""
    except ValueError:
        pass
    for match in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", raw, flags=re.I):
        try:
            parsed = json.loads(match.group(1).strip())
            if isinstance(parsed, dict):
                return parsed, ""
        except ValueError:
            continue
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        try:
            parsed = json.loads(raw[start : end + 1])
            if isinstance(parsed, dict):
                return parsed, ""
        except ValueError as exc:
            return None, f"json parse failed: {exc}"
    return None, "no JSON object found in output"


def build_pi_cmd(
    *,
    prompt: str,
    model: str = "",
    thinking: str = "",
    tools: list[str] | None = None,
    no_tools: bool = False,
    allow_mcp: bool = False,
    allow_skills: bool = False,
    allow_context_files: bool = False,
    system_prompt_file: Path | None = None,
) -> list[str]:
    """Build an isolated, deterministic `pi -p --mode json --no-session` command vector."""
    cmd = [*rds_profile.pi_executable(), "-p", "--mode", "json", "--no-session"]
    if not allow_context_files:
        cmd.append("--no-context-files")
    if not allow_skills:
        cmd.append("--no-skills")
    if not allow_mcp:
        cmd.append("--no-mcp")
    if no_tools:
        cmd.append("--no-tools")
    elif tools:
        cmd.extend(["--tools", ",".join(tools)])
    if model:
        cmd.extend(["--model", model])
    if thinking:
        cmd.extend(["--thinking", thinking])
    if system_prompt_file is not None:
        cmd.extend(["--append-system-prompt", str(system_prompt_file)])
    if prompt:
        cmd.append(prompt)
    return cmd


MAX_CLI_PROMPT_CHARS = 8000


def run_pi_worker(
    *,
    worker_id: str,
    prompt: str,
    cwd: Path,
    run_dir: Path,
    system_prompt: str = "",
    model: str = "",
    thinking: str = "",
    tools: list[str] | None = None,
    no_tools: bool = False,
    allow_mcp: bool = False,
    allow_skills: bool = False,
    allow_context_files: bool = False,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    expect_json: bool = True,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Run one bounded isolated `pi` worker, save raw JSONL on disk, and return a structured gist."""
    run_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", worker_id)
    sys_file: Path | None = None
    tmp_dir: Path | None = None
    t0 = time.monotonic()
    use_stdin = len(prompt) > MAX_CLI_PROMPT_CHARS
    try:
        if system_prompt.strip():
            tmp_dir = Path(tempfile.mkdtemp(prefix="rds_pi_sys_"))
            sys_file = tmp_dir / f"{safe_id}.md"
            sys_file.write_text(system_prompt.strip() + "\n", encoding="utf-8")
        cmd = build_pi_cmd(
            prompt="" if use_stdin else prompt,
            model=model, thinking=thinking, tools=tools, no_tools=no_tools,
            allow_mcp=allow_mcp, allow_skills=allow_skills, allow_context_files=allow_context_files,
            system_prompt_file=sys_file,
        )
        run_kw: dict[str, Any] = {
            "cwd": str(cwd), "capture_output": True,
            "text": True, "encoding": "utf-8", "errors": "replace", "timeout": int(timeout_sec), "check": False,
        }
        if use_stdin:
            run_kw["input"] = prompt
        else:
            run_kw["stdin"] = subprocess.DEVNULL
        if runner is subprocess.run:
            run_kw.update(_WIN_KW)
        try:
            proc = runner(cmd, **run_kw)
            rc, stdout, stderr, timed_out = int(proc.returncode), proc.stdout or "", proc.stderr or "", False
        except subprocess.TimeoutExpired as exc:
            rc = 124
            stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = f"worker '{worker_id}' timed out after {timeout_sec}s"
            timed_out = True
        except OSError as exc:
            rc, stdout, stderr, timed_out = 127, "", f"cannot spawn pi worker: {exc}", False
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    wall = round(time.monotonic() - t0, 2)
    raw_log = run_dir / f"{safe_id}.jsonl"
    raw_log.write_text(stdout, encoding="utf-8")
    parsed_stream = parse_pi_jsonl(stdout)
    text = parsed_stream["text"]
    parsed_obj, parse_err = extract_json_object(text) if (expect_json and text) else (None, "")

    failed = (
        timed_out
        or rc != 0
        or parsed_stream["stop_reason"] in {"error", "aborted"}
        or (expect_json and parsed_obj is None)
    )
    err = ""
    if timed_out:
        err = stderr
    elif rc != 0:
        err = parsed_stream["error_message"] or stderr.strip()[:300] or f"pi exited {rc}"
    elif parsed_stream["stop_reason"] in {"error", "aborted"}:
        err = parsed_stream["error_message"] or f"stop_reason={parsed_stream['stop_reason']}"
    elif expect_json and parsed_obj is None:
        err = parse_err or "expected JSON output"

    result = {
        "worker_id": worker_id,
        "ok": not failed,
        "exit_code": rc,
        "timed_out": timed_out,
        "wall_sec": wall,
        "model": parsed_stream["model"] or model,
        "provider": parsed_stream["provider"],
        "turns": parsed_stream["assistant_turns"],
        "tool_calls": parsed_stream["tool_calls"],
        "usage": parsed_stream["usage"],
        "parsed": parsed_obj,
        "text_preview": text[:600],
        "error": err,
        "raw_log": str(raw_log),
        "reused": False,
    }
    ops_common.write_atomic(run_dir / f"{safe_id}.json", json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


def init_run_dir(cwd: Path, flow: str, *, out_dir: str = "", resume: str = "") -> tuple[Path, dict[str, Any]]:
    if resume:
        rdir = Path(resume).expanduser()
        if not rdir.is_absolute():
            cand = cwd / ".gate_cache" / "pi_flows" / resume
            rdir = cand if cand.is_dir() else (cwd / rdir)
        rdir = rdir.resolve()
        rdir.mkdir(parents=True, exist_ok=True)
        state_file = rdir / "state.json"
        if state_file.is_file():
            try:
                st = json.loads(state_file.read_text(encoding="utf-8-sig"))
                if isinstance(st, dict):
                    return rdir, st
            except (OSError, ValueError):
                pass
        return rdir, {"run_id": rdir.name, "flow": flow, "units": {}}

    rdir = Path(out_dir).expanduser().resolve() if out_dir else (cwd / ".gate_cache" / "pi_flows" / f"{flow}_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}").resolve()
    rdir.mkdir(parents=True, exist_ok=True)
    return rdir, {"run_id": rdir.name, "flow": flow, "created_at": datetime.now().isoformat(timespec="seconds"), "units": {}}


def save_state(run_dir: Path, state: dict[str, Any]) -> None:
    ops_common.write_atomic(run_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2) + "\n")


def cached_unit(state: dict[str, Any], unit_id: str) -> dict[str, Any] | None:
    unit = (state.get("units") or {}).get(unit_id)
    if isinstance(unit, dict) and unit.get("ok") is True:
        reused = dict(unit)
        reused["reused"] = True
        return reused
    return None


def install_pi_pack(*, pi_agent_dir: Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Install/sync extras/pi/{extensions/subagent,agents} into ~/.pi/agent/."""
    src_root = REPO_ROOT / "extras" / "pi"
    dst_root = (pi_agent_dir or (Path.home() / ".pi" / "agent")).expanduser().resolve()
    copied: list[str] = []
    for rel_dir in ("extensions/subagent", "agents"):
        sdir = src_root / rel_dir
        ddir = dst_root / rel_dir
        if not sdir.is_dir():
            continue
        if not dry_run:
            ddir.mkdir(parents=True, exist_ok=True)
        for f in sorted(sdir.iterdir()):
            if f.is_file():
                target = ddir / f.name
                if not dry_run:
                    shutil.copy2(f, target)
                copied.append(str(target))
    return {"ok": True, "dry_run": dry_run, "target_dir": str(dst_root), "files": copied}
