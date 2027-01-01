"""5-primitive HarnessAdapter protocol, built-in CLI drivers, ACP stdio adapter, custom registry, and live failover."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Literal, Protocol, runtime_checkable

sys.dont_write_bytecode = True

from rds.compute import exec as _exec
from rds.compute import harness_route as _route
from rds.compute import metering as _metering
from rds.compute import quota as _quota
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile

from rds.compute.harness_route import (
    ALL_HARNESSES, CAPABILITY_TIERS, OPTIONAL_HARNESSES, SUPPORTED_HARNESSES, VALID_HARNESS_OPTS,
    HarnessProbeResult, HarnessQuotaSnapshot, ParsedStreamResult, SpawnRequest,
    _default_model_for_harness, _model_preferred_harness, agy_executable, classify_role_bucket,
    freehand_unsandboxed_allowed, gemini_executable, guard_freehand_sandbox, harness_executable,
    infer_harness_for_model, is_model_compatible_with_harness, load_custom_harnesses,
    next_escalation_tier, probe_harnesses, read_pi_configured_models, resolve_redteam_pair, select_harness,
)

BUILTIN_HARNESSES = SUPPORTED_HARNESSES
READONLY_TOOLS = "read,bash,grep,find,ls"
WRITE_TOOLS = "read,edit,write,bash,grep,find,ls"

_LARGE_PROMPT_BYTES = 8_000
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_WIN_RESERVED_STEMS = frozenset(["con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))])
_AUTH_ERROR_RE = re.compile(
    r"(?:\b401\b|\bunauthorized\b|\bunauthenticated\b|not\s+logged\s+in|\"loggedIn\"\s*:\s*false|"
    r"auth(?:entication)?\s+(?:failed|required|error)|invalid\s+api\s+key|please\s+log\s+in)",
    re.I,
)
_SESSION_EXPIRED_RE = re.compile(r"(?:session\s+(?:not\s+found|expired|missing)|unknown\s+conversation|invalid\s+session)", re.I)


def list_builtin_harnesses() -> tuple[str, ...]:
    return BUILTIN_HARNESSES


@runtime_checkable
class HarnessAdapter(Protocol):
    name: str
    protocol: Literal["cli", "acp", "openai-compat"]
    sandboxed_readonly: bool

    def probe(self, *, include_version: bool = True, include_auth: bool = True, timeout: float = 4.0) -> HarnessProbeResult: ...
    def spawn(self, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]: ...
    def resume(self, session_id: str, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]: ...
    def stream_events(self, raw_output: str) -> ParsedStreamResult: ...
    def quota(self, *, allow_network: bool = False) -> HarnessQuotaSnapshot: ...


def is_auth_error(text: str) -> bool:
    return bool(_AUTH_ERROR_RE.search(text or ""))


def validate_session_id(session_id: str | None) -> str | None:
    raw = (session_id or "").strip()
    bad = (
        not raw or raw.startswith("-") or raw in {".", ".."} or "/" in raw or "\\" in raw or ".." in raw
        or Path(raw).name != raw or raw.split(".", 1)[0].lower() in _WIN_RESERVED_STEMS
        or not _SESSION_ID_RE.fullmatch(raw)
    )
    return None if bad else raw


extract_json = _exec.extract_json_payload
_empty_usage = _metering.empty_usage_dict


def _int_or_zero(val: Any) -> int:
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def _clean_model(model: str) -> str:
    m = (model or "").strip()
    return "" if (not m or _profile.is_unmapped_role(m) or m.lower() == "auto") else m


def _pack_turn_result(
    *, ok: bool, harness: str, role: str, model: str, rc: int | None, elapsed: float, text: str,
    json_obj: dict[str, Any] | None, sid: str | None, usage: dict[str, int], tool_calls: list[dict[str, Any]],
    stderr: str, error: str | None, prompt_len: int = 0,
) -> dict[str, Any]:
    meter = _metering.compute_usage_meter(model, usage if any(usage.values()) else None, elapsed_sec=elapsed, estimated_prompt_chars=prompt_len, estimated_reply_chars=len(text))
    return {
        "ok": ok, "harness": harness, "role": role, "model": model, "model_tier": meter["model_tier"],
        "returncode": rc, "elapsed_sec": round(elapsed, 2), "text": text, "json": json_obj, "session_id": sid,
        "token_usage": usage, "tokens_used": int(usage["total_tokens"]), "usage_meter": meter,
        "usage_meter_line": _metering.format_usage_meter_line(meter), "tool_calls": tool_calls,
        "stderr": stderr[-400:], "error": error,
    }


def _append_nonempty(texts: list[str], val: Any) -> None:
    if isinstance(val, str) and val.strip():
        texts.append(val)


def parse_stream(harness: str, raw: str) -> dict[str, Any]:
    """Parse JSONL/JSON output from `pi`, `agy`, `codex`, `claude`, `gemini`, `freehand`, or custom CLI."""
    h = (harness or "pi").strip().lower()
    texts, tool_calls, usage = [], [], _empty_usage()
    session_id, stop_reason, error_message, events, delta_buf = None, "", "", [], []

    raw_s = (raw or "").strip()
    if raw_s.startswith("{") and raw_s.endswith("}"):
        with contextlib.suppress(ValueError):
            if isinstance(one := json.loads(raw_s), dict):
                events.append(one)
    if not events:
        for line in (raw or "").splitlines():
            if (s := line.strip()).startswith("{"):
                with contextlib.suppress(ValueError):
                    if isinstance(ev := json.loads(s), dict):
                        events.append(ev)

    has_result = any(str(x.get("type") or "") == "result" for x in events)
    has_fh_sum = any(
        str(x.get("type") or "") in ("result", "final", "turn.completed") and any(k in x for k in ("usage", "meter", "stats"))
        for x in events
    )

    def _flush() -> None:
        if delta_buf:
            _append_nonempty(texts, "".join(delta_buf))
            delta_buf.clear()

    for ev in events:
        etype = str(ev.get("type") or "")
        for cand in (ev.get("session_id"), ev.get("sessionId"), ev.get("thread_id"), ev.get("conversation_id"), ev.get("id") if etype == "session" else None):
            if cand is not None and (vsid := validate_session_id(str(cand))):
                session_id = vsid

        if h == "agy":
            if ev.get("error"):
                error_message = str(ev["error"])[:300]
            if str(ev.get("status") or "").upper() in ("ERROR", "FAILED"):
                stop_reason, error_message = "error", (error_message or str(ev.get("message") or "")[:300])
            if etype in ("tool_use", "tool_call", "tool_execution_start"):
                _flush()
                tname = str(ev.get("tool_name") or ev.get("toolName") or ev.get("name") or "")
                tool_calls.append({"name": tname, "args": ev.get("parameters") or ev.get("args") or ev.get("input")})
            elif etype in ("text_delta", "delta") and isinstance(ev.get("delta") or ev.get("text"), str):
                delta_buf.append(str(ev.get("delta") or ev.get("text")))
            else:
                role_ok = str(ev.get("role") or "").lower() in ("", "assistant", "model")
                for k in ("response", "text", "content"):
                    if isinstance(ev.get(k), str) and ev[k].strip() and (k == "response" or role_ok):
                        _flush()
                        texts.append(ev[k])
                        break
            if isinstance(ev.get("usage"), dict):
                _metering.merge_stream_usage(usage, ev["usage"])
        elif h == "freehand":
            role_ev = str(ev.get("role") or "").strip().lower()
            if etype in ("tool_call", "tool_use", "command"):
                tool_calls.append({"name": str(ev.get("name") or ev.get("tool") or etype), "args": ev.get("args") or ev.get("arguments") or ev.get("command")})
            elif (
                etype in ("assistant", "message", "result", "final", "turn.completed")
                or (not etype and isinstance(ev.get("text"), str))
            ) and role_ev in ("", "assistant", "model"):
                _append_nonempty(texts, ev.get("text") or ev.get("content") or ev.get("result") or ev.get("response"))
            if (etype in ("result", "final", "turn.completed") or not has_fh_sum) and any(k in ev for k in ("usage", "meter", "stats")):
                _metering.merge_stream_usage(usage, ev.get("usage") or ev.get("meter") or ev.get("stats"))
            elif not has_fh_sum and etype in ("meter", "usage"):
                _metering.merge_stream_usage(usage, ev)
        elif h == "codex" or (h not in ("claude", "gemini") and etype.startswith(("thread.", "item.", "turn."))):
            if etype == "item.completed" and isinstance(item := ev.get("item"), dict):
                itype = str(item.get("type") or "")
                if itype == "agent_message":
                    _append_nonempty(texts, item.get("text"))
                elif itype in ("command_execution", "mcp_tool_call", "file_change", "tool_call"):
                    tool_calls.append({"name": str(item.get("tool") or itype), "args": item.get("command") or item.get("arguments")})
            elif etype in ("message", "assistant", "result") and str(ev.get("role") or "").lower() in ("", "assistant", "model"):
                _append_nonempty(texts, ev.get("text") or ev.get("content") or ev.get("result"))
            elif etype == "turn.completed":
                _metering.merge_stream_usage(usage, ev.get("usage"))
            elif etype in ("error", "turn.failed"):
                stop_reason, error_message = "error", str(ev.get("message") or ev.get("error") or "")[:300]
        elif h == "gemini":
            if etype == "tool_use":
                _flush()
                tool_calls.append({"name": str(ev.get("tool_name") or ev.get("name") or ""), "args": ev.get("parameters") or ev.get("args")})
            elif etype == "message" and ev.get("role") in ("assistant", "model") and isinstance(c := ev.get("content"), str):
                delta_buf.append(c) if ev.get("delta") is True else (_flush(), _append_nonempty(texts, c))
            elif etype == "result" or (not etype and isinstance(ev.get("response"), str)):
                _flush()
                _append_nonempty(texts, ev.get("response") or ev.get("result") or ev.get("text"))
                _metering.merge_stream_usage(usage, ev.get("stats") or ev.get("usage"))
        elif h == "claude" or etype in ("assistant", "result", "system"):
            if etype == "assistant" and isinstance(msg := ev.get("message"), dict):
                content = msg.get("content")
                if isinstance(content, list):
                    parts = [b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
                    for b in (x for x in content if isinstance(x, dict) and x.get("type") == "tool_use"):
                        tool_calls.append({"name": str(b.get("name") or ""), "args": b.get("input")})
                    _append_nonempty(texts, "".join(parts))
                else:
                    _append_nonempty(texts, content)
                if not has_result:
                    _metering.merge_stream_usage(usage, msg.get("usage"))
            elif etype == "result":
                _append_nonempty(texts, ev.get("result") or ev.get("response"))
                _metering.merge_stream_usage(usage, ev.get("usage") or ev.get("stats"))
        else:
            if etype in ("tool_execution_start", "tool_call"):
                tool_calls.append({"name": str(ev.get("toolName") or ev.get("name") or ""), "args": ev.get("args")})
            elif etype == "auto_retry_end" and ev.get("success") is False and ev.get("finalError"):
                stop_reason, error_message = "error", str(ev["finalError"])[:300]
            if etype == "message_end" and isinstance(msg := ev.get("message"), dict) and msg.get("role") == "assistant":
                _metering.merge_stream_usage(usage, msg.get("usage"))
                stop_reason = str(msg["stopReason"]) if msg.get("stopReason") else stop_reason
                error_message = str(msg["errorMessage"])[:300] if msg.get("errorMessage") else error_message
                content = msg.get("content")
                if isinstance(content, list):
                    _append_nonempty(texts, "".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text"))
                else:
                    _append_nonempty(texts, content)

    _flush()
    if texts:
        final_text = texts[-1].strip()
    elif events:
        ev0 = events[0] if len(events) == 1 else None
        is_p = bool(ev0 and "type" not in ev0 and not any(k in ev0 for k in ("session_id", "thread_id", "conversation_id", "usage", "meter", "stats", "subtype")))
        final_text = raw_s if is_p else ""
    else:
        final_text = raw_s
    return {
        "text": final_text, "json": extract_json(final_text), "session_id": session_id,
        "token_usage": usage, "tool_calls": tool_calls[:64],
        "stop_reason": stop_reason, "error_message": error_message,
    }


def _codex_provider_flags(*, fast: bool | None = None, effort: str = "") -> list[str]:
    eff_fast = _profile.resolve_fast_option(fast)
    flags = _exec.codex_tier_flags(eff_fast)
    if _exec.detect_provider_backend() == "magpie":
        if not (eff_fast is True and "/backend-api/codex" in str(_profile.load_codex_config().get("openai_base_url") or "")):
            flags.extend(["-c", 'model_provider="magpie"'])
    elif custom := _profile.profile_str("codex_model_provider", "").strip():
        flags.extend(["-c", f'model_provider="{custom}"'])
    if effort:
        flags.extend(["-c", f'model_reasoning_effort="{effort}"'])
    return flags


def build_freehand_spawn_cmd(exe: list[str], *, model: str = "", write_enabled: bool = False, allow_unsandboxed: bool = False) -> tuple[list[str], bool, str | None]:
    guard_freehand_sandbox(write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed)
    return [*exe, *(["--model", model] if model else []), "-p", "-", "--json"], True, None


def build_freehand_resume_cmd(exe: list[str], session_id: str, *, model: str = "", write_enabled: bool = False, allow_unsandboxed: bool = False) -> tuple[list[str], bool]:
    guard_freehand_sandbox(write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed)
    return [*exe, *(["--model", model] if model else []), "--resume", session_id, "-p", "-", "--json"], True


class ResumeUnsupportedError(ValueError):
    """Raised when resume is requested on a harness lacking resume support."""


def _resolve_pi_tools(tools: str, *, write_enabled: bool, pure_reasoning: bool = False) -> list[str]:
    if pure_reasoning and not write_enabled:
        return ["--no-tools"]
    return ["--tools", (tools or "").strip() or (WRITE_TOOLS if write_enabled else READONLY_TOOLS)]


def _append_pi_model_flags(cmd: list[str], eff_model: str, effort: str) -> None:
    pi_meta = _route.resolve_pi_model_meta(eff_model) if eff_model else {}
    prov = str(pi_meta.get("provider") or "")
    if _route.is_disallowed_pi_bridge_model(eff_model, provider=prov):
        raise PermissionError(f"OFFICIAL_PATH_ONLY: `{eff_model}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
    if prov:
        cmd.extend(["--provider", prov])
    if eff_model:
        cmd.extend(["--model", str(pi_meta.get("id") or eff_model)])
    if thinking := _exec.map_effort_to_pi_thinking(effort, supported=pi_meta.get("thinking_map")):
        cmd.extend(["--thinking", thinking])


def _build_cli_cmd(
    harness: str, prompt: str, *, cwd: Path, model: str = "", tools: str = "",
    write_enabled: bool = False, allow_unsandboxed: bool = False, pure_reasoning: bool = False,
    with_mcp: bool = False, session_dir: Path | None = None, session_id: str = "",
    resume_sid: str | None = None, system_prompt: str = "", json_schema: str = "",
    fast: bool | None = None, effort: str = "", which_fn=None, custom_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[str], bool, str | None]:
    h = (harness or "pi").strip().lower()
    cmap = custom_map if custom_map is not None else (load_custom_harnesses() if h not in ALL_HARNESSES else {})
    if resume_sid and h in cmap and (cmap[h]["protocol"] == "openai-compat" or not cmap[h].get("resume_args")):
        raise ResumeUnsupportedError(f"RESUME_UNSUPPORTED: custom harness `{h}` does not support resume")
    exe, eff_model = harness_executable(h, which_fn=which_fn, custom_map=cmap), _clean_model(model)

    if h == "pi":
        if _route.is_disallowed_pi_bridge_model(eff_model):
            raise PermissionError(f"OFFICIAL_PATH_ONLY: `{eff_model}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
        cmd = [*exe, "-p", "--mode", "json", "--offline", "--no-extensions", "--no-themes", *([] if with_mcp else ["--no-mcp"])]
        alloc_sid: str | None = resume_sid
        if resume_sid:
            if session_dir is not None:
                cmd.extend(["--session-dir", str(session_dir)])
            cmd.extend(["--session", resume_sid, *_resolve_pi_tools(tools, write_enabled=write_enabled)])
        else:
            if session_dir is not None:
                alloc_sid = validate_session_id(session_id) or f"pi_{uuid.uuid4().hex[:12]}"
                cmd.extend(["--session-dir", str(session_dir), "--session-id", alloc_sid])
            elif alloc_sid := validate_session_id(session_id):
                cmd.extend(["--session-id", str(alloc_sid)])
            else:
                cmd.append("--no-session")
            cmd.extend(_resolve_pi_tools(tools, write_enabled=write_enabled, pure_reasoning=pure_reasoning))
        _append_pi_model_flags(cmd, eff_model, effort)
        if system_prompt and not resume_sid:
            cmd.extend(["--append-system-prompt", system_prompt])
        use_stdin = len(prompt.encode("utf-8")) > _LARGE_PROMPT_BYTES
        return (cmd if use_stdin else [*cmd, prompt]), use_stdin, alloc_sid

    if h == "agy":
        cmd = [
            *exe, "-p", "--output-format", "stream-json", *(["-r", resume_sid] if resume_sid else []),
            "--sandbox", "--disable-slash-commands", "--mode", ("accept-edits" if write_enabled else "plan"),
        ]
        if eff_model:
            cmd.extend(["--model", eff_model])
        if eff_effort := (effort or "").strip().lower():
            cmd.extend(["--effort", "max" if eff_effort == "ultra" else eff_effort])
        if json_schema and not resume_sid:
            cmd.extend(["--json-schema", json_schema])
        return cmd, True, resume_sid

    if h == "codex":
        pflags = _codex_provider_flags(fast=fast, effort=effort)
        use_mp = 'model_provider="magpie"' in pflags
        cmd = [*exe, "exec", *(["resume"] if resume_sid else []), "--json", "--skip-git-repo-check"]
        if not resume_sid:
            cmd.extend(["-C", str(cwd), "-s", ("workspace-write" if write_enabled else "read-only")])
        if eff_model:
            cmd.extend(["-m", _exec.strip_codex_model_prefix(eff_model, keep_prefix=use_mp)])
        return [*cmd, *pflags, *([resume_sid] if resume_sid else []), "-"], True, resume_sid

    if h == "claude":
        cmd = [*exe, "-p", "--output-format", "stream-json", "--verbose", *(["--resume", resume_sid] if resume_sid else []), *(["--model", eff_model] if eff_model else [])]
        cmd.extend(["--permission-mode", "acceptEdits"] if write_enabled else ["--tools", "Read,Grep,Glob"])
        if system_prompt and not resume_sid:
            cmd.extend(["--append-system-prompt", system_prompt])
        return cmd, True, resume_sid

    if h == "gemini":
        cmd = [
            *exe, "-p", "", "--output-format", "stream-json",
            *(["--resume", resume_sid] if resume_sid else []),
            *(["--model", eff_model] if eff_model else []), *(["--yolo"] if write_enabled else []),
        ]
        return cmd, True, resume_sid

    if h == "freehand":
        if resume_sid:
            cmd, use_in = build_freehand_resume_cmd(exe, resume_sid, model=eff_model, write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed)
            return cmd, use_in, resume_sid
        return build_freehand_spawn_cmd(exe, model=eff_model, write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed)

    if h in cmap:
        spec = cmap[h]
        if not write_enabled and not allow_unsandboxed and not spec["sandboxed_readonly"]:
            raise PermissionError(f"UNSANDBOXED_HARNESS_REFUSED: custom harness `{h}` is not sandboxed for read-only mode")
        raw_args = spec["resume_args"] if resume_sid else spec["spawn_args"]
        rendered = [tok.replace("{model}", eff_model).replace("{session_id}", resume_sid or "").replace("{cwd}", str(cwd)) for tok in raw_args]
        use_stdin = spec.get("prompt_via", "stdin") != "arg"
        return ([*exe, *rendered] if use_stdin else [*exe, *rendered, prompt]), use_stdin, resume_sid

    raise ValueError(f"unsupported harness: {harness}")


def build_spawn_cmd(harness: str, prompt: str, *, cwd: Path, tools: str = "", **kw: Any) -> tuple[list[str], bool, str | None]:
    return _build_cli_cmd(harness, prompt, cwd=cwd, tools=tools, **kw)


def build_resume_cmd(harness: str, session_id: str, prompt: str, *, cwd: Path, tools: str = "", **kw: Any) -> tuple[list[str], bool]:
    sid = validate_session_id(session_id)
    if not sid:
        raise ValueError("valid non-empty session_id is required for resume")
    cmd, use_stdin, _ = _build_cli_cmd(harness, prompt, cwd=cwd, tools=tools, resume_sid=sid, **kw)
    return cmd, use_stdin


def _fail_result(harness: str, role: str, model: str, rc: int | None, elapsed: float, sid: str | None, error: str) -> dict[str, Any]:
    return _pack_turn_result(
        ok=False, harness=harness, role=role, model=model, rc=rc, elapsed=elapsed,
        text="", json_obj=None, sid=sid, usage=_empty_usage(), tool_calls=[], stderr="", error=error,
    )


def _exec_cmd(
    cmd: list[str], *, harness: str, prompt: str, use_stdin: bool, cwd: Path, model: str, role: str,
    timeout: int = _exec.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT, effort: str = "",
    fallback_sid: str | None = None, on_spawn=None, on_activity=None, runner=None,
    extra_env: dict[str, str] | None = None, _raw_diag: list[str] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **(extra_env or {}))
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        if runner is not None:
            eff_to = None if (timeout is not None and float(timeout) <= 0) else timeout
            kw = dict(cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=eff_to, env=env, **win_kw)
            proc = runner(cmd, input=prompt, **kw) if use_stdin else runner(cmd, stdin=subprocess.DEVNULL, **kw)
        else:
            eff_idle = _exec.effective_idle_timeout(model, idle_timeout, timeout, explicit=(idle_timeout is not _exec.UNSET_IDLE_TIMEOUT), effort=effort)
            act_kw = {"on_activity": on_activity} if on_activity is not None else {}
            proc = _exec.run_subprocess_with_watchdog(
                cmd, input_text=(prompt if use_stdin else ""), timeout=timeout, idle_timeout=eff_idle,
                use_stdin=use_stdin, on_spawn=on_spawn, cwd=str(cwd), encoding="utf-8", errors="replace", shell=False, env=env, **act_kw, **win_kw,
            )
        stdout, stderr, rc = proc.stdout or "", proc.stderr or "", proc.returncode
    except _exec.IdleTimeoutExpired as exc:
        return _fail_result(harness, role, model, 124, time.perf_counter() - t0, fallback_sid, f"IdleTimeoutExpired: stalled with no output for {exc.idle_timeout:g}s")
    except subprocess.TimeoutExpired:
        return _fail_result(harness, role, model, 124, time.perf_counter() - t0, fallback_sid, f"TimeoutExpired: exceeded {timeout}s")
    except OSError as exc:
        return _fail_result(harness, role, model, None, time.perf_counter() - t0, fallback_sid, f"{type(exc).__name__}: {exc}")

    parsed = parse_stream(harness, stdout)
    stream_err = str(parsed.get("error_message") or "").strip()
    ok = (rc == 0) and bool(parsed["text"]) and (str(parsed.get("stop_reason") or "").lower() != "error") and not stream_err
    err_s = "\n".join(x for x in ((stderr or "").strip(), stream_err) if x).strip()
    if _raw_diag is not None:
        _raw_diag.append(err_s)
    return _pack_turn_result(
        ok=ok, harness=harness, role=role, model=model, rc=rc, elapsed=time.perf_counter() - t0,
        text=parsed["text"], json_obj=parsed["json"], sid=parsed["session_id"] or fallback_sid,
        usage=parsed["token_usage"], tool_calls=parsed["tool_calls"], stderr=err_s,
        error=None if ok else (err_s[-240:] or ("EMPTY_STREAM_RESPONSE" if rc == 0 else f"rc={rc}")), prompt_len=len(prompt),
    )


def spawn(
    harness: str, prompt: str, *, cwd: Path, model: str = "", tools: str = "",
    write_enabled: bool = False, allow_unsandboxed: bool = False, pure_reasoning: bool = False,
    with_mcp: bool = False, timeout: int = _exec.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT,
    session_dir: Path | None = None, session_id: str = "", role: str = "worker", system_prompt: str = "",
    json_schema: str = "", fast: bool | None = None, effort: str = "", on_spawn=None, on_activity=None, runner=None,
    fallback_harnesses: tuple[str, ...] | list[str] = (),
    fallback_pairs: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    which_fn=None, custom_path: Path | None = None,
) -> dict[str, Any]:
    h0 = (harness or "pi").strip().lower()
    cmap = load_custom_harnesses(path=custom_path) if (h0 not in ALL_HARNESSES or custom_path is not None) else {}
    known = set(ALL_HARNESSES) | set(cmap.keys())
    pair_chain: list[tuple[str, str]] = [(h0, model)]
    seen = {(h0, (model or "").strip().lower())}
    for fh_raw, fm in fallback_pairs:
        fh = (fh_raw or "").strip().lower()
        if fh in known and (sig := (fh, (fm or "").strip().lower())) not in seen:
            seen.add(sig)
            pair_chain.append((fh, fm))
    for fh_raw in fallback_harnesses:
        fh = (fh_raw or "").strip().lower()
        if fh in known and not any(ph == fh for ph, _ in pair_chain):
            pair_chain.append((fh, _default_model_for_harness(fh, write_enabled=write_enabled)))

    attempts, acc_usage, last = [], _empty_usage(), None
    sum_cost, any_known_cost, any_unk_cost, sum_el = 0.0, False, False, 0.0
    for idx, (h, h_model) in enumerate(pair_chain):
        h_sdir = _metering.resolve_harness_session_dir(session_dir, h, role, session_id if idx == 0 else "")
        if h_sdir is not None and h in ("pi", "freehand"):
            h_sdir.mkdir(parents=True, exist_ok=True)
        raw_diag: list[str] = []
        try:
            if h in cmap and cmap[h]["protocol"] in ("acp", "openai-compat"):
                req = SpawnRequest(
                    prompt=prompt, cwd=cwd, model=h_model, write_enabled=write_enabled,
                    allow_unsandboxed=allow_unsandboxed, role=role, timeout=timeout, idle_timeout=idle_timeout,
                )
                adapter = (
                    AcpStdioAdapter(h, cmap[h]["command"], sandboxed_readonly=cmap[h]["sandboxed_readonly"])
                    if cmap[h]["protocol"] == "acp"
                    else CustomRegistryAdapter(h, cmap[h])
                )
                res = adapter.spawn(req, on_spawn=on_spawn, on_activity=on_activity, runner=runner)
            else:
                cmd, use_stdin, alloc_sid = build_spawn_cmd(
                    h, prompt, cwd=cwd, model=h_model, tools=tools, write_enabled=write_enabled,
                    allow_unsandboxed=allow_unsandboxed, pure_reasoning=pure_reasoning, with_mcp=with_mcp,
                    session_dir=h_sdir, session_id=session_id if idx == 0 else "", system_prompt=system_prompt,
                    json_schema=json_schema, fast=fast, effort=effort, which_fn=which_fn, custom_map=cmap,
                )
                x_env = {"FREEHAND_SESSION": str(h_sdir)} if (h == "freehand" and h_sdir is not None) else None
                res = _exec_cmd(
                    cmd, harness=h, prompt=prompt, use_stdin=use_stdin, cwd=cwd, model=h_model, role=role,
                    timeout=timeout, idle_timeout=idle_timeout, effort=effort, fallback_sid=alloc_sid,
                    on_spawn=on_spawn, on_activity=on_activity, runner=runner, extra_env=x_env, _raw_diag=raw_diag,
                )
        except PermissionError as exc:
            res = _fail_result(h, role, h_model, 126, 0.0, None, f"PermissionError: {exc}")

        u, am = (res.get("token_usage") or {}), (res.get("usage_meter") or {})
        for k in acc_usage:
            acc_usage[k] = max(acc_usage[k], _int_or_zero(u.get(k))) if k == "peak_context_tokens" else (acc_usage[k] + _int_or_zero(u.get(k)))
        if isinstance(ac := am.get("turn_cost_usd"), (int, float)):
            sum_cost, any_known_cost = sum_cost + float(ac), True
        elif int(res.get("tokens_used") or 0) > 0 and am.get("turn_cost_unknown"):
            any_unk_cost = True
        sum_el += float(res.get("elapsed_sec") or 0.0)
        attempts.append({
            "harness": h, "model": h_model, "ok": res["ok"], "returncode": res["returncode"],
            "tokens_used": int(res.get("tokens_used") or 0), "turn_cost_usd": ac, "error": res.get("error"),
        })
        last = res
        if res["ok"] or idx + 1 >= len(pair_chain):
            break
        err_blob = f"{res.get('error') or ''}\n{raw_diag[-1] if raw_diag else (res.get('stderr') or '')}\n{res.get('text') or ''}"
        is_missing = any(tok in err_blob for tok in ("FileNotFoundError", "OSError", "UNSANDBOXED_HARNESS_REFUSED", "OFFICIAL_PATH_ONLY"))
        is_auth, is_rl = is_auth_error(err_blob), _quota.is_rate_limit_error(err_blob)
        if is_rl or is_auth:
            with contextlib.suppress(Exception):
                _quota.record_rate_limit(h_model or h, reason=err_blob.strip()[:120])
        if not (is_missing or is_auth or is_rl):
            break
    assert last is not None
    return _metering.finalize_spawn_attempts(last, model, acc_usage, attempts, sum_cost=sum_cost, any_known_cost=any_known_cost, any_unk_cost=any_unk_cost, sum_el=sum_el)


def resume(
    harness: str, session_id: str, prompt: str, *, cwd: Path, model: str = "", tools: str = "",
    write_enabled: bool = False, allow_unsandboxed: bool = False, with_mcp: bool = False,
    timeout: int = _exec.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT,
    session_dir: Path | None = None, role: str = "worker", fast: bool | None = None, effort: str = "",
    on_spawn=None, on_activity=None, runner=None, which_fn=None,
    fallback_pairs: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    reseed_prompt_fn: Callable[[str, str], str] | None = None, custom_path: Path | None = None,
) -> dict[str, Any]:
    """Resume a coroutine in-place, failing over via lossless reseed on 429/401/expired session."""
    h = (harness or "pi").strip().lower()
    cmap = load_custom_harnesses(path=custom_path) if (h not in ALL_HARNESSES or custom_path is not None) else {}
    h_sdir = _metering.resolve_harness_session_dir(session_dir, h, role, session_id)
    if h_sdir is not None and h == "freehand":
        Path(h_sdir).mkdir(parents=True, exist_ok=True)
    raw_diag: list[str] = []
    if h in cmap and (cmap[h]["protocol"] == "openai-compat" or not cmap[h].get("supports_resume")):
        err_msg = f"RESUME_UNSUPPORTED: custom harness `{h}` does not support resume"
        return {**_fail_result(h, role, model, None, 0.0, validate_session_id(session_id), err_msg), "error_code": "RESUME_UNSUPPORTED"}
    try:
        if h in cmap and cmap[h]["protocol"] == "acp":
            req = SpawnRequest(
                prompt=prompt, cwd=cwd, model=model, write_enabled=write_enabled,
                allow_unsandboxed=allow_unsandboxed, role=role, timeout=timeout, idle_timeout=idle_timeout,
            )
            res = AcpStdioAdapter(h, cmap[h]["command"], sandboxed_readonly=cmap[h]["sandboxed_readonly"]).resume(
                session_id, req, on_spawn=on_spawn, on_activity=on_activity, runner=runner
            )
        else:
            cmd, use_stdin = build_resume_cmd(
                h, session_id, prompt, cwd=cwd, model=model, tools=tools, write_enabled=write_enabled,
                allow_unsandboxed=allow_unsandboxed, with_mcp=with_mcp, session_dir=h_sdir,
                fast=fast, effort=effort, which_fn=which_fn, custom_map=cmap,
            )
            x_env = {"FREEHAND_SESSION": str(h_sdir)} if (h == "freehand" and h_sdir is not None) else None
            res = _exec_cmd(
                cmd, harness=h, prompt=prompt, use_stdin=use_stdin, cwd=cwd, model=model, role=role,
                timeout=timeout, idle_timeout=idle_timeout, effort=effort, fallback_sid=validate_session_id(session_id),
                on_spawn=on_spawn, on_activity=on_activity, runner=runner, extra_env=x_env, _raw_diag=raw_diag,
            )
    except ResumeUnsupportedError as exc:
        return {**_fail_result(h, role, model, None, 0.0, validate_session_id(session_id), str(exc)), "error_code": "RESUME_UNSUPPORTED"}
    except PermissionError as exc:
        return _fail_result(h, role, model, 126, 0.0, validate_session_id(session_id), f"PermissionError: {exc}")

    if res["ok"] or not fallback_pairs:
        return res
    err_blob = f"{res.get('error') or ''}\n{raw_diag[-1] if raw_diag else (res.get('stderr') or '')}\n{res.get('text') or ''}"
    is_rl, is_auth = _quota.is_rate_limit_error(err_blob), is_auth_error(err_blob)
    is_retryable = is_rl or is_auth or bool(_SESSION_EXPIRED_RE.search(err_blob)) or any(t in err_blob for t in ("FileNotFoundError", "OSError"))
    if not is_retryable:
        return res
    if is_rl or is_auth:
        with contextlib.suppress(Exception):
            _quota.record_rate_limit(model or h, reason=err_blob.strip()[:120])
    fb_list = [(fh, fm) for fh, fm in fallback_pairs if (fh, fm) != (h, model)]
    if not fb_list:
        return res
    next_h, next_m = fb_list[0]
    reseed_p = reseed_prompt_fn(next_h, next_m) if reseed_prompt_fn is not None else prompt
    fb_res = spawn(
        next_h, reseed_p, cwd=cwd, model=next_m, tools=tools, write_enabled=write_enabled,
        allow_unsandboxed=allow_unsandboxed, with_mcp=with_mcp, timeout=timeout, idle_timeout=idle_timeout,
        session_dir=session_dir, role=role, fast=fast, effort=effort, on_spawn=on_spawn, on_activity=on_activity,
        runner=runner, fallback_pairs=fb_list[1:], which_fn=which_fn, custom_path=custom_path,
    )
    fb_res["failover_from_resume"] = {"harness": h, "model": model, "session_id": session_id, "reason": res.get("error")}
    return fb_res


def cancel(pid: int | None, child_pid: int | None = None, *, runner=None, pid_alive_fn=None) -> dict[str, Any]:
    attempted: list[int] = []
    for p in (child_pid, pid):
        if isinstance(p, int) and p > 0 and p not in attempted:
            attempted.append(p)
            runner(p) if runner is not None else _fs.kill_pid_tree(p, sigkill_only=False, wait_sigterm=0.2, timeout=10.0)
    still = [p for p in attempted if pid_alive_fn(p)] if pid_alive_fn is not None else ([] if runner is not None else [p for p in attempted if _fs.pid_alive(p)])
    return {"ok": not still, "attempted_pids": attempted, "still_alive": still}


def _req_spawn_kw(req: SpawnRequest, *, include_spawn_only: bool, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
    kw: dict[str, Any] = dict(
        cwd=req.cwd, model=req.model, tools=req.tools or (WRITE_TOOLS if req.write_enabled else READONLY_TOOLS),
        write_enabled=req.write_enabled, allow_unsandboxed=req.allow_unsandboxed, with_mcp=req.with_mcp,
        timeout=req.timeout, idle_timeout=req.idle_timeout, session_dir=req.session_dir, role=req.role,
        fast=req.fast, effort=req.effort, on_spawn=on_spawn, on_activity=on_activity, runner=runner,
    )
    if include_spawn_only:
        kw.update(pure_reasoning=req.pure_reasoning, session_id=req.session_id, system_prompt=req.system_prompt, json_schema=req.json_schema)
    return kw


def _to_parsed_result(p: dict[str, Any]) -> ParsedStreamResult:
    return ParsedStreamResult(
        text=p["text"], json_payload=p["json"], session_id=p["session_id"], token_usage=p["token_usage"],
        tool_calls=p["tool_calls"], stop_reason=str(p.get("stop_reason") or ""), error_message=str(p.get("error_message") or ""),
    )


class CliHarnessAdapter:
    protocol: Literal["cli", "acp", "openai-compat"] = "cli"

    def __init__(self, name: str) -> None:
        h = (name or "").strip().lower()
        if h not in ALL_HARNESSES:
            raise ValueError(f"unsupported built-in harness: {name}")
        self.name, self.sandboxed_readonly = h, (h != "freehand")

    def probe(self, *, include_version: bool = True, include_auth: bool = True, timeout: float = 4.0) -> HarnessProbeResult:
        rep = probe_harnesses(include_version=include_version, include_auth=include_auth, include_optional=(self.name == "freehand"), include_custom=False, timeout=timeout)
        info = rep["harnesses"].get(self.name) or rep["optional_harnesses"].get(self.name) or {}
        return HarnessProbeResult(
            name=self.name, installed=bool(info.get("installed")), auth_ok=bool(info.get("auth_ok")),
            available=bool(info.get("available")), status=str(info.get("status") or "MISSING"),
            version=str(info.get("version") or ""), auth_detail=str(info.get("auth_detail") or ""),
            configured_models=list(info.get("configured_models") or []),
            probe_ms=float(info.get("probe_ms") or 0.0), sandboxed_readonly=self.sandboxed_readonly,
        )

    def spawn(self, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        return spawn(self.name, req.prompt, **_req_spawn_kw(req, include_spawn_only=True, on_spawn=on_spawn, on_activity=on_activity, runner=runner))

    def resume(self, session_id: str, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        return resume(self.name, session_id, req.prompt, **_req_spawn_kw(req, include_spawn_only=False, on_spawn=on_spawn, on_activity=on_activity, runner=runner))

    def stream_events(self, raw_output: str) -> ParsedStreamResult:
        return _to_parsed_result(parse_stream(self.name, raw_output))

    def quota(self, *, allow_network: bool = False) -> HarnessQuotaSnapshot:
        cd = _quota.load_cooldowns()
        if self.name == "agy":
            accs = _quota.fetch_agy_usage() if allow_network else []
            summary = _quota.summarize_providers(accs, cooldowns=cd)["providers"]
            pinfo = summary.get("agy-gemini") or summary.get("agy-claude") or summary.get("agy") or {}
            src = "agy_usage" if accs else "local_cooldown"
        else:
            accs = []
            quotas, _ = _quota.fetch_gateway_state(allow_network=allow_network, fresh_only=not allow_network)
            pinfo = _quota.summarize_providers(quotas, cooldowns=cd)["providers"].get(self.name) or {}
            src = "magpie" if pinfo else "local_cooldown"
        return HarnessQuotaSnapshot(
            harness=self.name, available=bool(pinfo.get("available", self.name not in cd)),
            pace_status=str(pinfo.get("pace_status") or "BALANCED"), remaining_pct=pinfo.get("remaining_pct"),
            cooled_down=bool(pinfo.get("cooled_down", self.name in cd)), source=src, accounts=accs,
        )


class AcpStdioAdapter:
    """Standard Agent Client Protocol (ACP) stdio JSON-RPC 2.0 adapter (`agy acp --stdio` or any ACP agent)."""

    protocol: Literal["cli", "acp", "openai-compat"] = "acp"

    def __init__(self, name: str, command: list[str], *, sandboxed_readonly: bool = True) -> None:
        self.name, self.command, self.sandboxed_readonly = name, list(command), bool(sandboxed_readonly)

    def _run_acp_exchange(self, req: SpawnRequest, *, session_id: str | None = None, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        if not req.write_enabled and not req.allow_unsandboxed and not self.sandboxed_readonly:
            raise PermissionError(f"UNSANDBOXED_HARNESS_REFUSED: ACP harness `{self.name}` is not sandboxed for read-only mode")
        t0 = time.perf_counter()
        init_msg = {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "rds", "version": "8.0.0"}},
        }
        sess_msg = (
            {"jsonrpc": "2.0", "id": 2, "method": "session/load", "params": {"sessionId": session_id, "cwd": str(req.cwd), "mcpServers": []}}
            if session_id
            else {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(req.cwd), "mcpServers": []}}
        )
        raw_out, stderr_txt, rc, active_sid = "", "", 0, session_id
        if runner is not None:
            p_msg = {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": req.prompt}]}}
            payload_in = "\n".join(json.dumps(m, ensure_ascii=False) for m in (init_msg, sess_msg, *([p_msg] if session_id else []))) + "\n"
            proc = runner(self.command, input=payload_in, cwd=str(req.cwd), capture_output=True, text=True, timeout=(req.timeout or None))
            raw_out, stderr_txt, rc = (proc.stdout or ""), (proc.stderr or ""), proc.returncode
        else:
            win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
            try:
                proc_p = subprocess.Popen(
                    self.command, cwd=str(req.cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", shell=False, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
                )
            except OSError as exc:
                return _fail_result(self.name, req.role, req.model, None, time.perf_counter() - t0, session_id, f"{type(exc).__name__}: {exc}")
            if on_spawn and proc_p.pid:
                with contextlib.suppress(Exception):
                    on_spawn(int(proc_p.pid))
            raw_lines, stderr_parts, out_q = [], [], queue.Queue()
            def _drain(stream: Any, is_out: bool) -> None:
                try:
                    if is_out:
                        for ln in stream:
                            out_q.put(ln)
                    else:
                        while chunk := stream.read(4096):
                            stderr_parts.append(chunk)
                except OSError:
                    pass
                finally:
                    if is_out:
                        out_q.put(None)
            t_out = threading.Thread(target=_drain, args=(proc_p.stdout, True), daemon=True)
            t_err = threading.Thread(target=_drain, args=(proc_p.stderr, False), daemon=True)
            t_out.start()
            t_err.start()
            wall_dl = (time.monotonic() + float(req.timeout)) if (req.timeout and float(req.timeout) > 0) else None
            idle_cap = _exec.effective_idle_timeout(
                req.model, req.idle_timeout, req.timeout,
                explicit=(req.idle_timeout is not _exec.UNSET_IDLE_TIMEOUT), effort=req.effort,
            )
            err_msg, completed_prompt = "", False
            try:
                assert proc_p.stdin is not None
                def _send(obj: dict[str, Any]) -> None:
                    proc_p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                    proc_p.stdin.flush()
                def _read_until(tid: int) -> tuple[dict[str, Any] | None, str]:
                    last_act = time.monotonic()
                    while True:
                        now_m = time.monotonic()
                        waits = [w for w in ((wall_dl - now_m) if wall_dl else None, (idle_cap - (now_m - last_act)) if idle_cap else None) if w is not None]
                        if waits and min(waits) <= 0:
                            return None, "ACP_TIMEOUT: deadline exceeded waiting for JSON-RPC response"
                        try:
                            ln = out_q.get(timeout=min(0.25, min(waits)) if waits else 0.25)
                        except queue.Empty:
                            continue
                        if ln is None:
                            return None, ""
                        last_act = time.monotonic()
                        raw_lines.append(ln)
                        if on_activity:
                            with contextlib.suppress(Exception):
                                on_activity(ln.strip()[:160])
                        with contextlib.suppress(ValueError):
                            if isinstance(obj := json.loads(ln), dict) and obj.get("id") == tid:
                                return obj, ""
                _send(init_msg)
                ir, terr = _read_until(1)
                if terr or not ir or ir.get("error"):
                    err_msg = terr or f"ACP initialize failed: {ir}"
                else:
                    _send(sess_msg)
                    sr, terr = _read_until(2)
                    if terr or not sr or sr.get("error"):
                        err_msg = terr or f"ACP session failed: {sr}"
                    else:
                        if not active_sid and isinstance(sr.get("result"), dict):
                            active_sid = validate_session_id(str(sr["result"].get("sessionId") or ""))
                        p_req = {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": active_sid or "", "prompt": [{"type": "text", "text": req.prompt}]}}
                        _send(p_req)
                        pr, terr = _read_until(3)
                        if terr:
                            err_msg = terr
                        elif not pr or pr.get("error"):
                            err_msg = f"ACP_INCOMPLETE_RESPONSE: {pr.get('error') if pr else 'missing terminal prompt response (id=3)'}"
                        else:
                            completed_prompt = True
            finally:
                with contextlib.suppress(OSError):
                    if proc_p.stdin:
                        proc_p.stdin.close()
                _exec.kill_process_tree(proc_p)
                t_out.join(timeout=1.0)
                t_err.join(timeout=1.0)
            raw_out, stderr_txt = "".join(raw_lines), "".join(stderr_parts)
            if err_msg or not completed_prompt:
                rc_e = 124 if err_msg.startswith("ACP_TIMEOUT") else 1
                return _fail_result(self.name, req.role, req.model, rc_e, time.perf_counter() - t0, active_sid, err_msg or "ACP_INCOMPLETE_RESPONSE")

        parsed = self.stream_events(raw_out)
        ok = (rc == 0) and bool(parsed.text) and not parsed.error_message
        err = None if ok else (parsed.error_message or stderr_txt[-240:] or ("ACP_EMPTY_RESPONSE" if rc == 0 else f"rc={rc}"))
        return _pack_turn_result(
            ok=ok, harness=self.name, role=req.role, model=req.model, rc=(rc if runner is not None else (0 if ok else 1)),
            elapsed=time.perf_counter() - t0, text=parsed.text, json_obj=parsed.json_payload,
            sid=parsed.session_id or active_sid, usage=parsed.token_usage, tool_calls=parsed.tool_calls,
            stderr=stderr_txt, error=err, prompt_len=len(req.prompt),
        )

    def probe(self, *, include_version: bool = True, include_auth: bool = True, timeout: float = 4.0) -> HarnessProbeResult:
        del include_version, include_auth, timeout
        found = bool(self.command and (Path(self.command[0]).is_file() or bool(_route._binary_present(self.name) or os.path.exists(self.command[0]))))
        return HarnessProbeResult(
            name=self.name, installed=found, auth_ok=found, available=found,
            status=("READY" if found else "MISSING"), sandboxed_readonly=self.sandboxed_readonly,
        )

    def spawn(self, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        return self._run_acp_exchange(req, session_id=None, on_spawn=on_spawn, on_activity=on_activity, runner=runner)

    def resume(self, session_id: str, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        return self._run_acp_exchange(req, session_id=validate_session_id(session_id), on_spawn=on_spawn, on_activity=on_activity, runner=runner)

    def stream_events(self, raw_output: str) -> ParsedStreamResult:
        chunks, tool_calls, usage, sid, stop_reason, err_msg = [], [], _empty_usage(), None, "", ""
        for line in (raw_output or "").splitlines():
            if not (s := line.strip()).startswith("{"):
                continue
            try:
                ev = json.loads(s)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("error"):
                err_msg = str(ev["error"])[:300]
            if isinstance(res := ev.get("result"), dict):
                sid = validate_session_id(str(res["sessionId"])) or sid if res.get("sessionId") else sid
                stop_reason = str(res["stopReason"]) if res.get("stopReason") else stop_reason
                if isinstance(res.get("usage"), dict):
                    _metering.merge_stream_usage(usage, res["usage"])
            if ev.get("method") == "session/update" and isinstance(params := ev.get("params"), dict):
                sid = validate_session_id(str(params["sessionId"])) or sid if params.get("sessionId") else sid
                upd = params.get("update") if isinstance(params.get("update"), dict) else params
                utype, content = str(upd.get("sessionUpdate") or upd.get("type") or ""), upd.get("content")
                if utype in ("agent_message_chunk", "text_delta", "message"):
                    txt = content.get("text") if isinstance(content, dict) else (content if isinstance(content, str) else upd.get("text"))
                    if isinstance(txt, str):
                        chunks.append(txt)
                elif utype in ("tool_call", "tool_call_update"):
                    tool_calls.append({"name": str(upd.get("title") or upd.get("toolName") or upd.get("name") or "tool"), "args": upd.get("rawInput") or upd.get("args")})
        final_text = "".join(chunks).strip()
        return ParsedStreamResult(
            text=final_text, json_payload=extract_json(final_text), session_id=sid,
            token_usage=usage, tool_calls=tool_calls[:64], stop_reason=stop_reason, error_message=err_msg,
        )

    def quota(self, *, allow_network: bool = False) -> HarnessQuotaSnapshot:
        del allow_network
        return HarnessQuotaSnapshot(harness=self.name, available=True, source="acp")


class CustomRegistryAdapter:
    """Declarative `~/.rds/harnesses.json` adapter supporting `cli-jsonl`, `acp`, and `openai-compat`."""

    def __init__(self, name: str, spec: dict[str, Any]) -> None:
        self.name, self.spec = name, dict(spec)
        proto = str(spec.get("protocol") or "cli-jsonl")
        self.protocol: Literal["cli", "acp", "openai-compat"] = "acp" if proto == "acp" else ("openai-compat" if proto == "openai-compat" else "cli")
        self.sandboxed_readonly = bool(spec.get("sandboxed_readonly") is True)

    def _acp(self) -> AcpStdioAdapter:
        return AcpStdioAdapter(self.name, self.spec["command"], sandboxed_readonly=self.sandboxed_readonly)

    def probe(self, *, include_version: bool = True, include_auth: bool = True, timeout: float = 4.0) -> HarnessProbeResult:
        del include_version, include_auth, timeout
        auth_envs = self.spec.get("auth_env") or []
        auth_ok = True if not auth_envs else any(bool(os.environ.get(ek, "").strip()) for ek in auth_envs)
        installed = bool(self.spec.get("base_url")) if self.protocol == "openai-compat" else bool(self.spec.get("command"))
        return HarnessProbeResult(
            name=self.name, installed=installed, auth_ok=auth_ok, available=bool(installed and auth_ok),
            status=("READY" if (installed and auth_ok) else ("UNAUTH" if installed else "MISSING")),
            configured_models=list(self.spec.get("models") or []), sandboxed_readonly=self.sandboxed_readonly,
        )

    def spawn(self, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        if not req.write_enabled and not req.allow_unsandboxed and not self.sandboxed_readonly:
            raise PermissionError(f"UNSANDBOXED_HARNESS_REFUSED: custom harness `{self.name}` is not sandboxed for read-only mode")
        if self.protocol == "acp":
            return self._acp().spawn(req, on_spawn=on_spawn, on_activity=on_activity, runner=runner)
        if self.protocol == "openai-compat":
            t0, key_env = time.perf_counter(), str(self.spec.get("api_key_env") or "OPENAI_API_KEY")
            base_url, def_m = str(self.spec.get("base_url") or ""), (req.model or (self.spec["models"][0] if self.spec.get("models") else ""))
            with _exec.isolated_temp_dir(prefix="rds_custom_http_") as td:
                out_f = td / "reply.txt"
                proc = _exec.run_openai_http(
                    req.prompt, model=def_m, sandbox=("workspace-write" if req.write_enabled else "read-only"),
                    out_file=out_f, timeout=(req.timeout or _exec.DEFAULT_IDLE_TIMEOUT),
                    credentials_fn=lambda: (os.environ.get(key_env, "").strip(), base_url, def_m),
                )
                txt = out_f.read_text(encoding="utf-8", errors="replace").strip() if out_f.is_file() else (proc.stdout or "").strip()
            usage = _empty_usage()
            _metering.merge_stream_usage(usage, getattr(proc, "token_usage", None))
            ok = proc.returncode == 0 and bool(txt)
            return _pack_turn_result(
                ok=ok, harness=self.name, role=req.role, model=def_m, rc=proc.returncode, elapsed=time.perf_counter() - t0,
                text=txt, json_obj=extract_json(txt), sid=None, usage=usage, tool_calls=[],
                stderr=(proc.stderr or ""), error=None if ok else (proc.stderr or f"rc={proc.returncode}")[-240:], prompt_len=len(req.prompt),
            )
        return spawn(self.name, req.prompt, **_req_spawn_kw(req, include_spawn_only=True, on_spawn=on_spawn, on_activity=on_activity, runner=runner))

    def resume(self, session_id: str, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        if self.protocol == "acp":
            return self._acp().resume(session_id, req, on_spawn=on_spawn, on_activity=on_activity, runner=runner)
        if self.protocol == "openai-compat" or not self.spec.get("resume_args"):
            msg = f"RESUME_UNSUPPORTED: custom harness `{self.name}` does not support resume"
            return {**_fail_result(self.name, req.role, req.model, None, 0.0, validate_session_id(session_id), msg), "error_code": "RESUME_UNSUPPORTED"}
        return resume(self.name, session_id, req.prompt, **_req_spawn_kw(req, include_spawn_only=False, on_spawn=on_spawn, on_activity=on_activity, runner=runner))

    def stream_events(self, raw_output: str) -> ParsedStreamResult:
        return self._acp().stream_events(raw_output) if self.protocol == "acp" else _to_parsed_result(parse_stream(self.name, raw_output))

    def quota(self, *, allow_network: bool = False) -> HarnessQuotaSnapshot:
        del allow_network
        cd = _quota.load_cooldowns()
        return HarnessQuotaSnapshot(harness=self.name, available=(self.name not in cd), cooled_down=(self.name in cd), source="custom")


def get_adapter(name: str, *, use_acp: bool = False, custom_path: Path | None = None) -> HarnessAdapter:
    h = (name or "").strip().lower()
    if h == "agy" and use_acp:
        return AcpStdioAdapter("agy", [*agy_executable(), "acp", "--stdio", "--process-per-session", "--sandbox"], sandboxed_readonly=True)
    if h in ALL_HARNESSES:
        return CliHarnessAdapter(h)
    cmap = load_custom_harnesses(path=custom_path)
    if h in cmap:
        return CustomRegistryAdapter(h, cmap[h])
    raise ValueError(f"unknown harness adapter: {name}")


def list_registered_harnesses(*, custom_path: Path | None = None) -> list[str]:
    try:
        custom_names = sorted(load_custom_harnesses(path=custom_path).keys())
    except (OSError, PermissionError, ValueError):
        custom_names = []
    return [*ALL_HARNESSES, *custom_names]


main = _route.main

if __name__ == "__main__":
    raise SystemExit(main())
