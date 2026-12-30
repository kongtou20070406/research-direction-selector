"""Pluggable multi-harness CLI driver for RDS Swarm (`pi`, `codex`, `claude`, `gemini`; 0-token, stdlib-only).

Unified 5 primitives:
- `probe_harnesses()`  : detect installed & authenticated CLIs, versions, configured models & latency
- `spawn(...)`         : launch isolated worker turn with native session persistence & pair-level fallback
- `resume(...)`        : wake a suspended coroutine in-place via native harness session ID
- `cancel(...)`        : terminate child process tree + supervisor cleanly
- `parse_stream(...)`  : extract normalized text, JSON, session_id, token_usage, and tool_calls
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_harness_route as _route  # noqa: E402
import rds_profile  # noqa: E402
import rds_swarm_runtime as rt  # noqa: E402

SUPPORTED_HARNESSES = _route.SUPPORTED_HARNESSES
VALID_HARNESS_OPTS = _route.VALID_HARNESS_OPTS
gemini_executable = _route.gemini_executable
harness_executable = _route.harness_executable
probe_harnesses = _route.probe_harnesses
select_harness = _route.select_harness
classify_role_bucket = _route.classify_role_bucket
infer_harness_for_model = _route.infer_harness_for_model
is_model_compatible_with_harness = _route.is_model_compatible_with_harness
read_pi_configured_models = _route.read_pi_configured_models
_default_model_for_harness = _route._default_model_for_harness
_model_preferred_harness = _route._model_preferred_harness
_quota_router_mod = _route._quota_router_mod

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_LARGE_PROMPT_BYTES = 8_000
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_WIN_RESERVED_STEMS = frozenset(["con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))])
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_AUTH_ERROR_RE = re.compile(
    r"(?:\b401\b|\bunauthorized\b|\bunauthenticated\b|not\s+logged\s+in|\"loggedIn\"\s*:\s*false|"
    r"auth(?:entication)?\s+(?:failed|required|error)|invalid\s+api\s+key|please\s+log\s+in)",
    re.I,
)


def is_auth_error(text: str) -> bool:
    """Return True when CLI stderr/stdout indicates missing login or authentication failure."""
    return bool(_AUTH_ERROR_RE.search(text or ""))


def validate_session_id(session_id: str | None) -> str | None:
    """Validate an external harness session ID as a single safe basename (rejects paths, flags, device names)."""
    raw = (session_id or "").strip()
    if (
        not raw or raw.startswith("-") or raw in {".", ".."} or "/" in raw or "\\" in raw or ".." in raw
        or Path(raw).name != raw or raw.split(".", 1)[0].lower() in _WIN_RESERVED_STEMS
        or not _SESSION_ID_RE.fullmatch(raw)
    ):
        return None
    return raw


def extract_json(text: str) -> dict[str, Any] | None:
    """Extract the final valid JSON object from assistant text (bare or fenced)."""
    s = (text or "").strip()
    if not s:
        return None
    cands = [s, *[m.group(1) for m in _FENCED_JSON_RE.finditer(s)]]
    for cand in reversed(cands):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    lo, hi = s.find("{"), s.rfind("}")
    if lo >= 0 and hi > lo:
        try:
            obj = json.loads(s[lo : hi + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _int_or_zero(val: Any) -> int:
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def _merge_usage(acc: dict[str, int], raw: Any) -> None:
    if not isinstance(raw, dict):
        return
    inp = _int_or_zero(raw.get("input_tokens") if "input_tokens" in raw else raw.get("input"))
    out = _int_or_zero(raw.get("output_tokens") if "output_tokens" in raw else raw.get("output"))
    cached = _int_or_zero(
        raw.get("cached_input_tokens")
        or raw.get("cache_read_input_tokens")
        or raw.get("cacheRead")
        or raw.get("cached")
    )
    tot = _int_or_zero(raw.get("total_tokens") or raw.get("totalTokens") or raw.get("total"))
    if tot == 0:
        tot = inp + out
    acc["input_tokens"] += inp
    acc["output_tokens"] += out
    acc["cached_input_tokens"] += cached
    acc["total_tokens"] += tot


def parse_stream(harness: str, raw: str) -> dict[str, Any]:
    """Parse JSONL / JSON stream output from `pi`, `codex`, `claude`, or `gemini` into one canonical shape."""
    h = (harness or "pi").strip().lower()
    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    usage = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "total_tokens": 0}
    session_id: str | None = None
    events: list[dict[str, Any]] = []

    raw_s = (raw or "").strip()
    if raw_s.startswith("{") and raw_s.endswith("}") and "\n" not in raw_s:
        try:
            one = json.loads(raw_s)
            if isinstance(one, dict):
                events.append(one)
        except ValueError:
            pass
    if not events:
        for line in (raw or "").splitlines():
            s = line.strip()
            if not s.startswith("{"):
                continue
            try:
                ev = json.loads(s)
            except ValueError:
                continue
            if isinstance(ev, dict):
                events.append(ev)

    has_result_ev = any(str(x.get("type") or "") == "result" for x in events)
    gemini_delta_buf: list[str] = []

    def _flush_gemini_delta() -> None:
        if not gemini_delta_buf:
            return
        joined = "".join(gemini_delta_buf)
        gemini_delta_buf.clear()
        if joined.strip():
            texts.append(joined)

    for ev in events:
        etype = str(ev.get("type") or "")
        for cand_sid in (ev.get("session_id"), ev.get("sessionId"), ev.get("thread_id")):
            valid_sid = validate_session_id(str(cand_sid)) if cand_sid is not None else None
            if valid_sid:
                session_id = valid_sid
        if etype == "session" and ev.get("id"):
            valid_sid = validate_session_id(str(ev["id"]))
            if valid_sid:
                session_id = valid_sid

        if h == "codex" or etype.startswith(("thread.", "item.", "turn.")):
            if etype == "item.completed" and isinstance(ev.get("item"), dict):
                item = ev["item"]
                itype = str(item.get("type") or "")
                if itype == "agent_message" and isinstance(item.get("text"), str) and item["text"].strip():
                    texts.append(item["text"])
                elif itype in ("command_execution", "mcp_tool_call", "file_change", "tool_call"):
                    tool_calls.append({"name": str(item.get("tool") or itype), "args": item.get("command") or item.get("arguments")})
            elif etype == "turn.completed":
                _merge_usage(usage, ev.get("usage"))
            continue

        if h == "gemini":
            if etype == "tool_use":
                _flush_gemini_delta()
                tool_calls.append({"name": str(ev.get("tool_name") or ev.get("name") or ""), "args": ev.get("parameters") or ev.get("args")})
            elif etype == "message" and ev.get("role") in ("assistant", "model"):
                c = ev.get("content")
                if isinstance(c, str):
                    if ev.get("delta") is True:
                        gemini_delta_buf.append(c)
                    else:
                        _flush_gemini_delta()
                        if c.strip():
                            texts.append(c)
            elif etype == "result" or (not etype and isinstance(ev.get("response"), str)):
                _flush_gemini_delta()
                resp = ev.get("response") or ev.get("result") or ev.get("text")
                if isinstance(resp, str) and resp.strip():
                    texts.append(resp)
                _merge_usage(usage, ev.get("stats") or ev.get("usage"))
            continue

        if h == "claude" or etype in ("assistant", "result", "system"):
            if etype == "assistant" and isinstance(ev.get("message"), dict):
                msg = ev["message"]
                content = msg.get("content")
                if isinstance(content, list):
                    chunk_parts: list[str] = []
                    for blk in content:
                        if not isinstance(blk, dict):
                            continue
                        if blk.get("type") == "text" and isinstance(blk.get("text"), str):
                            chunk_parts.append(blk["text"])
                        elif blk.get("type") == "tool_use":
                            tool_calls.append({"name": str(blk.get("name") or ""), "args": blk.get("input")})
                    joined = "".join(chunk_parts).strip()
                    if joined:
                        texts.append(joined)
                elif isinstance(content, str) and content.strip():
                    texts.append(content)
                if not has_result_ev:
                    _merge_usage(usage, msg.get("usage"))
            elif etype == "result":
                resp = ev.get("result") or ev.get("response")
                if isinstance(resp, str) and resp.strip():
                    texts.append(resp)
                _merge_usage(usage, ev.get("usage") or ev.get("stats"))
            continue
        if etype in ("tool_execution_start", "tool_call"):
            tool_calls.append({"name": str(ev.get("toolName") or ev.get("name") or ""), "args": ev.get("args")})
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else None
        if etype == "message_end" and msg and msg.get("role") == "assistant":
            _merge_usage(usage, msg.get("usage"))
            content = msg.get("content")
            if isinstance(content, list):
                chunk = "".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                if chunk.strip():
                    texts.append(chunk)
            elif isinstance(content, str) and content.strip():
                texts.append(content)

    _flush_gemini_delta()
    final_text = texts[-1].strip() if texts else raw_s
    return {
        "text": final_text,
        "json": extract_json(final_text),
        "session_id": session_id,
        "token_usage": usage,
        "tool_calls": tool_calls[:64],
    }


def _codex_provider_flags(*, fast: bool | None = None, effort: str = "") -> list[str]:
    eff_fast = rds_profile.resolve_fast_option(fast)
    flags = rds_profile.codex_tier_flags(eff_fast)
    active = rds_profile.detect_provider_backend()
    if active == "magpie":
        codex_cfg = rds_profile.load_codex_config()
        if not (eff_fast is True and "/backend-api/codex" in str(codex_cfg.get("openai_base_url") or "")):
            flags.extend(["-c", 'model_provider="magpie"'])
    elif custom := rds_profile.profile_str("codex_model_provider", "").strip():
        flags.extend(["-c", f'model_provider="{custom}"'])
    if effort:
        flags.extend(["-c", f'model_reasoning_effort="{effort}"'])
    return flags


def _clean_model(model: str) -> str:
    m = (model or "").strip()
    return "" if (not m or rds_profile.is_unmapped_role(m) or m.lower() == "auto") else m


def _empty_usage() -> dict[str, int]:
    return {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "total_tokens": 0}


def build_spawn_cmd(
    harness: str, prompt: str, *, cwd: Path, model: str = "", tools: str = rt.READONLY_TOOLS,
    write_enabled: bool = False, session_dir: Path | None = None, session_id: str = "",
    system_prompt: str = "", fast: bool | None = None, effort: str = "", which_fn=None,
) -> tuple[list[str], bool, str | None]:
    """Build headless spawn argv for a harness. Returns `(argv, use_stdin, preallocated_session_id)`."""
    h = (harness or "pi").strip().lower()
    exe, eff_model = harness_executable(h, which_fn=which_fn), _clean_model(model)

    if h == "pi":
        cmd = [*exe, "-p", "--mode", "json", "--no-extensions"]
        alloc_sid: str | None = None
        if session_dir is not None:
            alloc_sid = validate_session_id(session_id) or f"pi_{uuid.uuid4().hex[:12]}"
            cmd.extend(["--session-dir", str(session_dir), "--session-id", alloc_sid])
        elif validate_session_id(session_id):
            alloc_sid = validate_session_id(session_id)
            cmd.extend(["--session-id", str(alloc_sid)])
        else:
            cmd.append("--no-session")
        cmd.extend(["--tools", tools or (rt.WRITE_TOOLS if write_enabled else rt.READONLY_TOOLS)])
        if eff_model:
            cmd.extend(["--model", eff_model])
        if system_prompt:
            cmd.extend(["--append-system-prompt", system_prompt])
        use_stdin = len(prompt.encode("utf-8")) > _LARGE_PROMPT_BYTES
        if not use_stdin:
            cmd.append(prompt)
        return cmd, use_stdin, alloc_sid

    if h == "codex":
        pflags = _codex_provider_flags(fast=fast, effort=effort)
        use_mp = 'model_provider="magpie"' in pflags
        sandbox = "workspace-write" if write_enabled else "read-only"
        cmd = [*exe, "exec", "--json", "--skip-git-repo-check", "-C", str(cwd), "-s", sandbox]
        if eff_model:
            cmd.extend(["-m", rds_profile.strip_codex_model_prefix(eff_model, keep_prefix=use_mp)])
        return [*cmd, *pflags, "-"], True, None

    if h == "claude":
        cmd = [*exe, "-p", "--output-format", "stream-json", "--verbose"]
        if eff_model:
            cmd.extend(["--model", eff_model])
        cmd.extend(["--permission-mode", "acceptEdits"] if write_enabled else ["--tools", "Read,Grep,Glob"])
        if system_prompt:
            cmd.extend(["--append-system-prompt", system_prompt])
        return cmd, True, None

    if h == "gemini":
        cmd = [*exe, "-p", "", "--output-format", "stream-json"]
        if eff_model:
            cmd.extend(["--model", eff_model])
        if write_enabled:
            cmd.append("--yolo")
        return cmd, True, None

    raise ValueError(f"unsupported harness: {harness}")


def build_resume_cmd(
    harness: str, session_id: str, prompt: str, *, cwd: Path, model: str = "",
    tools: str = rt.READONLY_TOOLS, write_enabled: bool = False,
    session_dir: Path | None = None, fast: bool | None = None, effort: str = "", which_fn=None,
) -> tuple[list[str], bool]:
    """Build headless native-session resume argv for a harness. Returns `(argv, use_stdin)`."""
    del cwd
    h, sid = (harness or "pi").strip().lower(), validate_session_id(session_id)
    if not sid:
        raise ValueError("valid non-empty session_id is required for resume")
    exe, eff_model = harness_executable(h, which_fn=which_fn), _clean_model(model)

    if h == "pi":
        cmd = [*exe, "-p", "--mode", "json", "--no-extensions"]
        if session_dir is not None:
            cmd.extend(["--session-dir", str(session_dir)])
        cmd.extend(["--session", sid, "--tools", tools or (rt.WRITE_TOOLS if write_enabled else rt.READONLY_TOOLS)])
        if eff_model:
            cmd.extend(["--model", eff_model])
        use_stdin = len(prompt.encode("utf-8")) > _LARGE_PROMPT_BYTES
        if not use_stdin:
            cmd.append(prompt)
        return cmd, use_stdin

    if h == "codex":
        pflags = _codex_provider_flags(fast=fast, effort=effort)
        use_mp = 'model_provider="magpie"' in pflags
        cmd = [*exe, "exec", "resume", "--json", "--skip-git-repo-check"]
        if eff_model:
            cmd.extend(["-m", rds_profile.strip_codex_model_prefix(eff_model, keep_prefix=use_mp)])
        return [*cmd, *pflags, sid, "-"], True

    if h == "claude":
        cmd = [*exe, "-p", "--output-format", "stream-json", "--verbose", "--resume", sid]
        if eff_model:
            cmd.extend(["--model", eff_model])
        cmd.extend(["--permission-mode", "acceptEdits"] if write_enabled else ["--tools", "Read,Grep,Glob"])
        return cmd, True

    if h == "gemini":
        cmd = [*exe, "-p", "", "--output-format", "stream-json", "--resume", sid]
        if eff_model:
            cmd.extend(["--model", eff_model])
        if write_enabled:
            cmd.append("--yolo")
        return cmd, True

    raise ValueError(f"unsupported harness: {harness}")


def _fail_result(
    harness: str, role: str, model: str, rc: int | None, elapsed: float, sid: str | None, error: str
) -> dict[str, Any]:
    return {
        "ok": False, "harness": harness, "role": role, "model": model, "returncode": rc,
        "elapsed_sec": round(elapsed, 2), "text": "", "json": None, "session_id": sid,
        "token_usage": _empty_usage(), "tokens_used": 0, "tool_calls": [], "stderr": "", "error": error,
    }


def _exec_cmd(
    cmd: list[str], *, harness: str, prompt: str, use_stdin: bool, cwd: Path, model: str, role: str,
    timeout: int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT,
    effort: str = "", fallback_sid: str | None = None, on_spawn=None, on_activity=None, runner=None,
    _raw_diag: list[str] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    win_kw = {"creationflags": _WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        if runner is not None:
            eff_to = None if (timeout is not None and float(timeout) <= 0) else timeout
            kw = dict(cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=eff_to, env=env, **win_kw)
            proc = runner(cmd, input=prompt, **kw) if use_stdin else runner(cmd, stdin=subprocess.DEVNULL, **kw)
            stdout, stderr, rc = proc.stdout or "", proc.stderr or "", proc.returncode
        else:
            eff_idle = rds_profile.rds_exec.effective_idle_timeout(
                model, idle_timeout, timeout, explicit=(idle_timeout is not rds_profile.rds_exec.UNSET_IDLE_TIMEOUT), effort=effort
            )
            act_kw = {"on_activity": on_activity} if on_activity is not None else {}
            proc = rds_profile.run_subprocess_with_watchdog(
                cmd,
                input_text=(prompt if use_stdin else ""),
                timeout=timeout,
                idle_timeout=eff_idle,
                use_stdin=use_stdin,
                on_spawn=on_spawn,
                cwd=str(cwd),
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=env,
                **act_kw,
                **win_kw,
            )
            stdout, stderr, rc = proc.stdout or "", proc.stderr or "", proc.returncode
    except rds_profile.IdleTimeoutExpired as exc:
        return _fail_result(
            harness, role, model, 124, time.perf_counter() - t0, fallback_sid,
            f"IdleTimeoutExpired: stalled with no output for {exc.idle_timeout:g}s",
        )
    except subprocess.TimeoutExpired:
        return _fail_result(harness, role, model, 124, time.perf_counter() - t0, fallback_sid, f"TimeoutExpired: exceeded {timeout}s")
    except OSError as exc:
        return _fail_result(harness, role, model, None, time.perf_counter() - t0, fallback_sid, f"{type(exc).__name__}: {exc}")

    parsed = parse_stream(harness, stdout)
    ok = rc == 0 and bool(parsed["text"])
    err_s = (stderr or "").strip()
    if _raw_diag is not None:
        _raw_diag.append(err_s)
    return {
        "ok": ok, "harness": harness, "role": role, "model": model, "returncode": rc,
        "elapsed_sec": round(time.perf_counter() - t0, 2), "text": parsed["text"], "json": parsed["json"],
        "session_id": parsed["session_id"] or fallback_sid, "token_usage": parsed["token_usage"],
        "tokens_used": int(parsed["token_usage"]["total_tokens"]), "tool_calls": parsed["tool_calls"],
        "stderr": err_s[-400:],
        "error": None if ok else (err_s[-240:] or f"rc={rc}"),
    }


def spawn(
    harness: str, prompt: str, *, cwd: Path, model: str = "", tools: str = rt.READONLY_TOOLS,
    write_enabled: bool = False, timeout: int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT,
    session_dir: Path | None = None,
    session_id: str = "", role: str = "worker", system_prompt: str = "",
    fast: bool | None = None, effort: str = "",
    on_spawn=None, on_activity=None, runner=None,
    fallback_harnesses: tuple[str, ...] | list[str] = (),
    fallback_pairs: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (), which_fn=None,
) -> dict[str, Any]:
    """Spawn a worker turn on `(harness, model)`, falling back across pairs on missing CLI, 401/auth, or 429 rate-limit."""
    pair_chain: list[tuple[str, str]] = [(harness, model)]
    seen: set[tuple[str, str]] = {(harness, (model or "").strip().lower())}
    for fh, fm in fallback_pairs:
        if fh in SUPPORTED_HARNESSES:
            sig = (fh, (fm or "").strip().lower())
            if sig not in seen:
                seen.add(sig)
                pair_chain.append((fh, fm))
    for fh in fallback_harnesses:
        if fh in SUPPORTED_HARNESSES and not any(ph == fh for ph, _ in pair_chain):
            pair_chain.append((fh, _default_model_for_harness(fh, write_enabled=write_enabled)))

    attempts: list[dict[str, Any]] = []
    acc_usage, qr, last = _empty_usage(), _quota_router_mod(), None
    for idx, (h, h_model) in enumerate(pair_chain):
        h_sdir = (Path(session_dir) / h) if session_dir is not None else None
        if h_sdir is not None and h == "pi":
            h_sdir.mkdir(parents=True, exist_ok=True)
        cmd, use_stdin, alloc_sid = build_spawn_cmd(
            h, prompt, cwd=cwd, model=h_model, tools=tools, write_enabled=write_enabled,
            session_dir=h_sdir, session_id=session_id if idx == 0 else "", system_prompt=system_prompt,
            fast=fast, effort=effort, which_fn=which_fn,
        )
        raw_diag: list[str] = []
        res = _exec_cmd(
            cmd, harness=h, prompt=prompt, use_stdin=use_stdin, cwd=cwd, model=h_model, role=role,
            timeout=timeout, idle_timeout=idle_timeout, effort=effort, fallback_sid=alloc_sid,
            on_spawn=on_spawn, on_activity=on_activity, runner=runner, _raw_diag=raw_diag,
        )
        u = res.get("token_usage") or {}
        for k in acc_usage:
            acc_usage[k] += _int_or_zero(u.get(k))
        attempts.append({
            "harness": h, "model": h_model, "ok": res["ok"], "returncode": res["returncode"],
            "tokens_used": int(res.get("tokens_used") or 0), "error": res.get("error"),
        })
        last = res
        if res["ok"] or idx + 1 >= len(pair_chain):
            break
        full_stderr = raw_diag[-1] if raw_diag else (res.get("stderr") or "")
        err_blob = f"{res.get('error') or ''}\n{full_stderr}\n{res.get('text') or ''}"
        is_missing = "FileNotFoundError" in err_blob or "OSError" in err_blob
        is_auth, is_rl = is_auth_error(err_blob), bool(qr and qr.is_rate_limit_error(err_blob))
        if (is_rl or is_auth) and qr is not None:
            try:
                qr.record_rate_limit(h_model or h, reason=err_blob.strip()[:120])
            except Exception:
                pass
        if not (is_missing or is_auth or is_rl):
            break
    assert last is not None
    last["token_usage"], last["tokens_used"], last["attempts"] = acc_usage, int(acc_usage["total_tokens"]), attempts
    return last


def resume(
    harness: str, session_id: str, prompt: str, *, cwd: Path, model: str = "",
    tools: str = rt.READONLY_TOOLS, write_enabled: bool = False,
    timeout: int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT,
    session_dir: Path | None = None, role: str = "worker",
    fast: bool | None = None, effort: str = "",
    on_spawn=None, on_activity=None, runner=None, which_fn=None,
) -> dict[str, Any]:
    """Resume an existing coroutine in-place via native harness session ID."""
    h = (harness or "pi").strip().lower()
    h_sdir = (Path(session_dir) / h) if (session_dir is not None and h == "pi") else session_dir
    cmd, use_stdin = build_resume_cmd(
        h, session_id, prompt, cwd=cwd, model=model, tools=tools,
        write_enabled=write_enabled, session_dir=h_sdir, fast=fast, effort=effort, which_fn=which_fn,
    )
    return _exec_cmd(
        cmd, harness=h, prompt=prompt, use_stdin=use_stdin, cwd=cwd, model=model, role=role,
        timeout=timeout, idle_timeout=idle_timeout, effort=effort, fallback_sid=validate_session_id(session_id),
        on_spawn=on_spawn, on_activity=on_activity, runner=runner,
    )


def cancel(pid: int | None, child_pid: int | None = None, *, runner=None, pid_alive_fn=None) -> dict[str, Any]:
    """Terminate child process tree first, then supervisor PID."""
    attempted, still_alive = rt.kill_process_tree(child_pid, pid, runner=runner, pid_alive_fn=pid_alive_fn)
    return {"ok": not still_alive, "attempted_pids": attempted, "still_alive": still_alive}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds ops probe-harnesses", description="Probe available & authenticated local harness CLIs for RDS Swarm.")
    sub = ap.add_subparsers(dest="cmd")
    p_pr = sub.add_parser("probe", help="Probe installed & authenticated harness CLIs (pi, codex, claude, gemini)")
    p_pr.add_argument("--no-version", action="store_true")
    p_pr.add_argument("--no-auth", action="store_true")
    p_pr.add_argument("--timeout", type=float, default=4.0)
    p_pr.add_argument("--json", action="store_true")
    args = ap.parse_args(argv or ["probe"])
    rep = probe_harnesses(
        include_version=not getattr(args, "no_version", False),
        include_auth=not getattr(args, "no_auth", False),
        timeout=getattr(args, "timeout", 4.0),
    )
    if getattr(args, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"RDS HARNESSES (total_probe_ms={rep['total_probe_ms']}ms):")
        for h in SUPPORTED_HARNESSES:
            info = rep["harnesses"][h]
            ver = f" {info['version']}" if info["version"] else ""
            auth_note = f" [{info['auth_detail']}]" if info.get("auth_detail") else ""
            print(f"  {h:7s} {info['status']:7s} {info['probe_ms']:6.1f}ms{ver}{auth_note}  ({info['path'] or 'not installed'})")
        pairs = rep.get("recommended_pairs") or {}
        print("Recommended (harness x model):")
        for role_k in ("coding", "math", "review", "long-context", "fast", "research"):
            if role_k in pairs:
                p = pairs[role_k]
                print(f"  {role_k:12s}: {p['harness']} x {p['model'] or '(cli-default)'}  ({p['reason']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
