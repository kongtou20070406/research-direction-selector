"""5-primitive HarnessAdapter protocol, built-in CLI drivers, ACP stdio adapter, custom registry, and live failover."""
from __future__ import annotations
import contextlib, json, os, queue, re, subprocess, sys, threading, time, uuid
from pathlib import Path
from typing import Any, Callable, Literal, Protocol, runtime_checkable
sys.dont_write_bytecode = True
from rds.compute import exec as _exec, harness_route as _route, metering as _metering, quota as _quota
from rds.kernel import fs as _fs, profile as _profile
from rds.compute.harness_route import (
    ALL_HARNESSES, CAPABILITY_TIERS, OPTIONAL_HARNESSES, SUPPORTED_HARNESSES, VALID_HARNESS_OPTS, HarnessProbeResult,
    HarnessQuotaSnapshot, ParsedStreamResult, SpawnRequest, _default_model_for_harness, _model_preferred_harness,
    agy_executable, classify_role_bucket, gemini_executable, harness_executable, infer_harness_for_model,
    is_model_compatible_with_harness, load_custom_harnesses, next_escalation_tier, probe_harnesses,
    read_pi_configured_models, resolve_redteam_pair, select_harness,
)
BUILTIN_HARNESSES, _LARGE_PROMPT_BYTES = SUPPORTED_HARNESSES, 8_000
READONLY_TOOLS, WRITE_TOOLS = "read,bash,grep,find,ls", "read,edit,write,bash,grep,find,ls"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_WIN_RESERVED = frozenset(["con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))])
_AUTH_ERR_RE = re.compile(
    r"(?:\b401\b|\bunauthorized\b|\bunauthenticated\b|not\s+logged\s+in|\"loggedIn\"\s*:\s*false|"
    r"auth(?:entication)?\s+(?:failed|required|error)|invalid\s+api\s+key|please\s+log\s+in)", re.I,
)
_SESSION_EXPIRED_RE = re.compile(r"(?:session\s+(?:not\s+found|expired|missing)|unknown\s+conversation|invalid\s+session)", re.I)
_META_KEYS = ("session_id", "thread_id", "conversation_id", "usage", "meter", "stats", "subtype")
extract_json, _empty_usage, list_builtin_harnesses = _exec.extract_json_payload, _metering.empty_usage_dict, (lambda: BUILTIN_HARNESSES)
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
class ResumeUnsupportedError(ValueError):
    """Raised when resume is requested on a harness lacking resume support."""
is_auth_error = lambda text: bool(_AUTH_ERR_RE.search(text or ""))
def validate_session_id(session_id: str | None) -> str | None:
    r = (session_id or "").strip()
    bad = (not r or r[0] == "-" or r in {".", ".."} or "/" in r or "\\" in r or ".." in r or Path(r).name != r
           or r.split(".", 1)[0].lower() in _WIN_RESERVED or not _SESSION_ID_RE.fullmatch(r))
    return None if bad else r
_pick = lambda d, *ks: next((v for k in ks if (v := d.get(k)) is not None and v != ""), None)
_clean_model = lambda m: "" if (not (s := (m or "").strip()) or _profile.is_unmapped_role(s) or s.lower() == "auto") else s
_load_cmap = lambda h, cp: load_custom_harnesses(path=cp) if (h not in ALL_HARNESSES or cp is not None) else {}
def _assert_ro_sandbox(label: str, name: str, sandboxed: bool, write_enabled: bool, allow_unsandboxed: bool) -> None:
    if not write_enabled and not allow_unsandboxed and not sandboxed:
        raise PermissionError(f"UNSANDBOXED_HARNESS_REFUSED: {label} `{name}` is not sandboxed for read-only mode")
def _pack(
    ok: bool, harness: str, role: str, model: str, rc: int | None, elapsed: float, text: str = "", json_obj: dict[str, Any] | None = None,
    sid: str | None = None, usage: dict[str, int] | None = None, tool_calls: list[dict[str, Any]] | None = None,
    stderr: str = "", error: str | None = None, prompt_len: int = 0,
) -> dict[str, Any]:
    u = usage if usage is not None else _empty_usage()
    meter = _metering.compute_usage_meter(model, u if any(u.values()) else None, elapsed_sec=elapsed, estimated_prompt_chars=prompt_len, estimated_reply_chars=len(text))
    return {"ok": ok, "harness": harness, "role": role, "model": model, "model_tier": meter["model_tier"], "returncode": rc, "elapsed_sec": round(elapsed, 2),
            "text": text, "json": json_obj, "session_id": sid, "token_usage": u, "tokens_used": int(u["total_tokens"]), "usage_meter": meter,
            "usage_meter_line": _metering.format_usage_meter_line(meter), "tool_calls": tool_calls or [], "stderr": stderr[-400:], "error": error}
def _iter_json_dicts(raw: str) -> list[dict[str, Any]]:
    raw_s = (raw or "").strip()
    with contextlib.suppress(ValueError):
        if raw_s.startswith("{") and raw_s.endswith("}") and isinstance(one := json.loads(raw_s), dict):
            return [one]
    out = []
    for ln in (raw or "").splitlines():
        with contextlib.suppress(ValueError):
            out.append(ev) if (s := ln.strip()).startswith("{") and isinstance(ev := json.loads(s), dict) else None
    return out
_join_blocks = lambda c: "".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text") if isinstance(c, list) else c
def parse_stream(harness: str, raw: str) -> dict[str, Any]:
    h, texts, tools, usage, mu = (harness or "pi").strip().lower(), [], [], _empty_usage(), _metering.merge_stream_usage
    sid, stop, err, buf, raw_s, events = None, "", "", [], (raw or "").strip(), _iter_json_dicts(raw)
    has_res = any(str(x.get("type") or "") == "result" for x in events)
    _put = lambda v: texts.append(v) if isinstance(v, str) and v.strip() else None
    _tool = lambda n, a: tools.append({"name": str(n or ""), "args": a})
    _flush = lambda: (_put("".join(buf)), buf.clear()) if buf else None
    _ftool = lambda n, a: (_flush(), _tool(n, a))
    for ev in events:
        et = str(ev.get("type") or "")
        for c in (ev.get("session_id"), ev.get("sessionId"), ev.get("thread_id"), ev.get("conversation_id"), ev.get("id") if et == "session" else None):
            sid = v if (c is not None and (v := validate_session_id(str(c)))) else sid
        if h == "agy":
            err = str(ev["error"])[:300] if ev.get("error") else err
            if str(ev.get("status") or "").upper() in ("ERROR", "FAILED"):
                stop, err = "error", (err or str(ev.get("message") or "")[:300])
            if et in ("tool_use", "tool_call", "tool_execution_start"):
                _ftool(_pick(ev, "tool_name", "toolName", "name"), _pick(ev, "parameters", "args", "input"))
            elif et in ("text_delta", "delta") and isinstance(d := _pick(ev, "delta", "text"), str):
                buf.append(d)
            elif (rok := str(ev.get("role") or "").lower() in ("", "assistant", "model")) or isinstance(ev.get("response"), str):
                ks = ("response", "text", "content") if rok else ("response",)
                (_flush(), texts.append(t)) if (isinstance(t := _pick(ev, *ks), str) and t.strip()) else None
            mu(usage, ev.get("usage"))
        elif h == "codex" or (h not in ("claude", "gemini") and et.startswith(("thread.", "item.", "turn."))):
            if et == "item.completed" and isinstance(it := ev.get("item"), dict):
                itp = str(it.get("type") or "")
                _put(it.get("text")) if itp == "agent_message" else (
                    _tool(it.get("tool") or itp, _pick(it, "command", "arguments"))
                    if itp in ("command_execution", "mcp_tool_call", "file_change", "tool_call") else None
                )
            elif et in ("message", "assistant", "result") and str(ev.get("role") or "").lower() in ("", "assistant", "model"):
                _put(_pick(ev, "text", "content", "result"))
            elif et == "turn.completed":
                mu(usage, ev.get("usage"))
            elif et in ("error", "turn.failed"):
                stop, err = "error", str(_pick(ev, "message", "error") or "")[:300]
        elif h == "gemini":
            if et == "tool_use":
                _ftool(_pick(ev, "tool_name", "name"), _pick(ev, "parameters", "args"))
            elif et == "message" and ev.get("role") in ("assistant", "model") and isinstance(c := ev.get("content"), str):
                buf.append(c) if ev.get("delta") is True else (_flush(), _put(c))
            elif et == "result" or (not et and isinstance(ev.get("response"), str)):
                _flush()
                _put(_pick(ev, "response", "result", "text"))
                mu(usage, _pick(ev, "stats", "usage"))
        elif h == "claude" or et in ("assistant", "result", "system"):
            if et == "assistant" and isinstance(msg := ev.get("message"), dict):
                c = msg.get("content")
                _put(_join_blocks(c))
                if isinstance(c, list):
                    tools.extend({"name": str(b.get("name") or ""), "args": b.get("input")} for b in c if isinstance(b, dict) and b.get("type") == "tool_use")
                mu(usage, msg.get("usage")) if not has_res else None
            elif et == "result":
                _put(_pick(ev, "result", "response"))
                mu(usage, _pick(ev, "usage", "stats"))
        else:
            _tool(_pick(ev, "toolName", "name"), ev.get("args")) if et in ("tool_execution_start", "tool_call") else None
            if et == "auto_retry_end" and ev.get("success") is False and ev.get("finalError"):
                stop, err = "error", str(ev["finalError"])[:300]
            if et == "message_end" and isinstance(msg := ev.get("message"), dict) and msg.get("role") == "assistant":
                mu(usage, msg.get("usage"))
                stop = str(msg["stopReason"]) if msg.get("stopReason") else stop
                err = str(msg["errorMessage"])[:300] if msg.get("errorMessage") else err
                _put(_join_blocks(msg.get("content")))
    _flush()
    e0 = events[0] if len(events) == 1 else None
    ftxt = texts[-1].strip() if texts else (raw_s if (not events or (e0 and "type" not in e0 and not any(k in e0 for k in _META_KEYS))) else "")
    return {"text": ftxt, "json": extract_json(ftxt), "session_id": sid, "token_usage": usage, "tool_calls": tools[:64], "stop_reason": stop, "error_message": err}
def _build_cli_cmd(
    harness: str, prompt: str, *, cwd: Path, model: str = "", tools: str = "", write_enabled: bool = False,
    allow_unsandboxed: bool = False, pure_reasoning: bool = False, with_mcp: bool = False,
    session_dir: Path | None = None, session_id: str = "", resume_sid: str | None = None,
    system_prompt: str = "", json_schema: str = "", fast: bool | None = None, effort: str = "",
    which_fn=None, custom_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[str], bool, str | None]:
    h = (harness or "pi").strip().lower()
    cmap = custom_map if custom_map is not None else (load_custom_harnesses() if h not in ALL_HARNESSES else {})
    if resume_sid and h in cmap and (cmap[h]["protocol"] == "openai-compat" or not cmap[h].get("resume_args")):
        raise ResumeUnsupportedError(f"RESUME_UNSUPPORTED: custom harness `{h}` does not support resume")
    exe, eff_m = harness_executable(h, which_fn=which_fn, custom_map=cmap), _clean_model(model)
    m_fl, r_fl = (["--model", eff_m] if eff_m else []), (["--resume", resume_sid] if resume_sid else [])
    sp_fl = ["--append-system-prompt", system_prompt] if (system_prompt and not resume_sid) else []
    if h == "pi":
        pm = _route.resolve_pi_model_meta(eff_m) if eff_m else {}
        prov = str(pm.get("provider") or "")
        if _route.is_disallowed_pi_bridge_model(eff_m) or _route.is_disallowed_pi_bridge_model(eff_m, provider=prov):
            raise PermissionError(f"OFFICIAL_PATH_ONLY: `{eff_m}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
        alloc_sid: str | None = resume_sid or (validate_session_id(session_id) or (f"pi_{uuid.uuid4().hex[:12]}" if session_dir is not None else None))
        sdir = ["--session-dir", str(session_dir)] if session_dir is not None else []
        s_fl = [*sdir, "--session", resume_sid] if resume_sid else ([*sdir, "--session-id", alloc_sid] if alloc_sid else ["--no-session"])
        t_val = (tools or "").strip() or (WRITE_TOOLS if write_enabled else READONLY_TOOLS)
        t_fl = ["--no-tools"] if (pure_reasoning and not write_enabled and not resume_sid) else ["--tools", t_val]
        th = _exec.map_effort_to_pi_thinking(effort, supported=pm.get("thinking_map"))
        cmd = [*exe, "-p", "--mode", "json", "--offline", "--no-extensions", "--no-themes", *([] if with_mcp else ["--no-mcp"]), *s_fl, *t_fl,
               *(["--provider", prov] if prov else []), *(["--model", str(pm.get("id") or eff_m)] if eff_m else []), *(["--thinking", th] if th else []), *sp_fl]
        use_in = len(prompt.encode("utf-8")) > _LARGE_PROMPT_BYTES
        return (cmd if use_in else [*cmd, prompt]), use_in, alloc_sid
    if h == "agy":
        ee = (effort or "").strip().lower()
        return [*exe, "-p", "--output-format", "stream-json", *(["-r", resume_sid] if resume_sid else []), "--sandbox", "--disable-slash-commands",
                "--mode", ("accept-edits" if write_enabled else "plan"), *m_fl, *(["--effort", ("max" if ee == "ultra" else ee)] if ee else []),
                *(["--json-schema", json_schema] if (json_schema and not resume_sid) else [])], True, resume_sid
    if h == "codex":
        pf, use_magpie = _exec._codex_provider_flags(fast=fast, effort=effort)
        return [*exe, "exec", *(["resume"] if resume_sid else []), "--json", "--skip-git-repo-check",
                *([] if resume_sid else ["-C", str(cwd), "-s", ("workspace-write" if write_enabled else "read-only")]),
                *(["-m", _exec.strip_codex_model_prefix(eff_m, keep_prefix=use_magpie)] if eff_m else []), *pf, *([resume_sid] if resume_sid else []), "-"], True, resume_sid
    if h == "claude":
        w_fl = ["--permission-mode", "acceptEdits"] if write_enabled else ["--tools", "Read,Grep,Glob"]
        return [*exe, "-p", "--output-format", "stream-json", "--verbose", *r_fl, *m_fl, *w_fl, *sp_fl], True, resume_sid
    if h == "gemini":
        return [*exe, "-p", "", "--output-format", "stream-json", *r_fl, *m_fl, *(["--yolo"] if write_enabled else [])], True, resume_sid
    if h in cmap:
        sp = cmap[h]
        _assert_ro_sandbox("custom harness", h, bool(sp["sandboxed_readonly"]), write_enabled, allow_unsandboxed)
        rend = [t.replace("{model}", eff_m).replace("{session_id}", resume_sid or "").replace("{cwd}", str(cwd)) for t in (sp["resume_args"] if resume_sid else sp["spawn_args"])]
        use_in = sp.get("prompt_via", "stdin") != "arg"
        return ([*exe, *rend] if use_in else [*exe, *rend, prompt]), use_in, resume_sid
    raise ValueError(f"unsupported harness: {harness}")
build_spawn_cmd = _build_cli_cmd
def build_resume_cmd(harness: str, session_id: str, prompt: str, *, cwd: Path, tools: str = "", **kw: Any) -> tuple[list[str], bool]:
    if not (sid := validate_session_id(session_id)):
        raise ValueError("valid non-empty session_id is required for resume")
    return _build_cli_cmd(harness, prompt, cwd=cwd, tools=tools, resume_sid=sid, **kw)[:2]
def _exec_cmd(
    cmd: list[str], *, harness: str, prompt: str, use_stdin: bool, cwd: Path, model: str, role: str,
    timeout: int = _exec.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT, effort: str = "",
    fallback_sid: str | None = None, on_spawn=None, on_activity=None, runner=None,
    extra_env: dict[str, str] | None = None, _raw_diag: list[str] | None = None,
) -> dict[str, Any]:
    t0, env = time.perf_counter(), dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **(extra_env or {}))
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        if runner is not None:
            to_v = None if (timeout is not None and float(timeout) <= 0) else timeout
            kw = dict(cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=to_v, env=env, **win_kw)
            proc = runner(cmd, input=prompt, **kw) if use_stdin else runner(cmd, stdin=subprocess.DEVNULL, **kw)
        else:
            eff_i = _exec.effective_idle_timeout(model, idle_timeout, timeout, explicit=(idle_timeout is not _exec.UNSET_IDLE_TIMEOUT), effort=effort)
            act_kw = {"on_activity": on_activity} if on_activity is not None else {}
            proc = _exec.run_subprocess_with_watchdog(
                cmd, input_text=(prompt if use_stdin else ""), timeout=timeout, idle_timeout=eff_i, use_stdin=use_stdin,
                on_spawn=on_spawn, cwd=str(cwd), encoding="utf-8", errors="replace", shell=False, env=env, **act_kw, **win_kw,
            )
        stdout, stderr, rc = proc.stdout or "", proc.stderr or "", proc.returncode
    except (subprocess.TimeoutExpired, OSError) as exc:
        erc = 124 if isinstance(exc, subprocess.TimeoutExpired) else None
        em = (
            f"IdleTimeoutExpired: stalled with no output for {exc.idle_timeout:g}s" if isinstance(exc, _exec.IdleTimeoutExpired)
            else (f"TimeoutExpired: exceeded {timeout}s" if isinstance(exc, subprocess.TimeoutExpired) else f"{type(exc).__name__}: {exc}")
        )
        return _pack(False, harness, role, model, erc, time.perf_counter() - t0, sid=fallback_sid, error=em)
    parsed = parse_stream(harness, stdout)
    s_err = str(parsed.get("error_message") or "").strip()
    ok = (rc == 0) and bool(parsed["text"]) and (str(parsed.get("stop_reason") or "").lower() != "error") and not s_err
    err_s = "\n".join(x for x in ((stderr or "").strip(), s_err) if x).strip()
    _raw_diag.append(err_s) if _raw_diag is not None else None
    err_msg = None if ok else (err_s[-240:] or ("EMPTY_STREAM_RESPONSE" if rc == 0 else f"rc={rc}"))
    return _pack(
        ok, harness, role, model, rc, time.perf_counter() - t0, parsed["text"], parsed["json"],
        parsed["session_id"] or fallback_sid, parsed["token_usage"], parsed["tool_calls"], err_s, err_msg, len(prompt),
    )
def _should_failover(res: dict[str, Any], raw_diag: list[str], h: str, model: str, *, include_expired: bool = False) -> bool:
    blob = f"{res.get('error') or ''}\n{raw_diag[-1] if raw_diag else (res.get('stderr') or '')}\n{res.get('text') or ''}"
    is_rl, is_auth = _quota.is_rate_limit_error(blob), is_auth_error(blob)
    if is_rl or is_auth:
        with contextlib.suppress(Exception):
            _quota.record_rate_limit(model or h, reason=blob.strip()[:120])
    miss = ("FileNotFoundError", "OSError") if include_expired else ("FileNotFoundError", "OSError", "UNSANDBOXED_HARNESS_REFUSED", "OFFICIAL_PATH_ONLY")
    return is_rl or is_auth or any(t in blob for t in miss) or (include_expired and bool(_SESSION_EXPIRED_RE.search(blob)))
def _spawn_openai_compat(name: str, spec: dict[str, Any], req: SpawnRequest) -> dict[str, Any]:
    _assert_ro_sandbox("custom harness", name, bool(spec.get("sandboxed_readonly")), req.write_enabled, req.allow_unsandboxed)
    t0, key_env, base_url = time.perf_counter(), str(spec.get("api_key_env") or "OPENAI_API_KEY"), str(spec.get("base_url") or "")
    def_m = req.model or (spec["models"][0] if spec.get("models") else "")
    with _exec.isolated_temp_dir(prefix="rds_custom_http_") as td:
        out_f = td / "reply.txt"
        proc = _exec.run_openai_http(
            req.prompt, model=def_m, sandbox=("workspace-write" if req.write_enabled else "read-only"), out_file=out_f,
            timeout=(req.timeout or _exec.DEFAULT_IDLE_TIMEOUT), credentials_fn=lambda: (os.environ.get(key_env, "").strip(), base_url, def_m),
        )
        txt = out_f.read_text(encoding="utf-8", errors="replace").strip() if out_f.is_file() else (proc.stdout or "").strip()
    usage = _empty_usage()
    _metering.merge_stream_usage(usage, getattr(proc, "token_usage", None))
    ok = proc.returncode == 0 and bool(txt)
    err = None if ok else (proc.stderr or f"rc={proc.returncode}")[-240:]
    return _pack(ok, name, req.role, def_m, proc.returncode, time.perf_counter() - t0, txt, extract_json(txt), None, usage, [], proc.stderr or "", err, len(req.prompt))
def _dispatch_safe(
    h: str, req: SpawnRequest, *, resume_sid: str | None, cmap: dict[str, dict[str, Any]],
    raw_diag: list[str], on_spawn=None, on_activity=None, runner=None, which_fn=None,
) -> dict[str, Any]:
    vsid = validate_session_id(resume_sid) if resume_sid is not None else None
    try:
        if h in cmap and cmap[h]["protocol"] in ("acp", "openai-compat"):
            if cmap[h]["protocol"] == "acp":
                adp = AcpStdioAdapter(h, cmap[h]["command"], sandboxed_readonly=cmap[h]["sandboxed_readonly"])
                return adp._run_acp_exchange(req, session_id=resume_sid, on_spawn=on_spawn, on_activity=on_activity, runner=runner)
            return _spawn_openai_compat(h, cmap[h], req)
        bkw = dict(
            cwd=req.cwd, model=req.model, tools=req.tools, write_enabled=req.write_enabled, allow_unsandboxed=req.allow_unsandboxed,
            with_mcp=req.with_mcp, session_dir=req.session_dir, fast=req.fast, effort=req.effort, which_fn=which_fn, custom_map=cmap,
        )
        if resume_sid is not None:
            cmd, use_in, fb_sid = *build_resume_cmd(h, resume_sid, req.prompt, **bkw), vsid
        else:
            cmd, use_in, fb_sid = build_spawn_cmd(
                h, req.prompt, pure_reasoning=req.pure_reasoning, session_id=req.session_id,
                system_prompt=req.system_prompt, json_schema=req.json_schema, **bkw,
            )
        return _exec_cmd(
            cmd, harness=h, prompt=req.prompt, use_stdin=use_in, cwd=req.cwd, model=req.model, role=req.role, timeout=req.timeout,
            idle_timeout=req.idle_timeout, effort=req.effort, fallback_sid=fb_sid, on_spawn=on_spawn, on_activity=on_activity, runner=runner, _raw_diag=raw_diag,
        )
    except ResumeUnsupportedError as exc:
        return {**_pack(False, h, req.role, req.model, None, 0.0, sid=vsid, error=str(exc)), "error_code": "RESUME_UNSUPPORTED"}
    except PermissionError as exc:
        return _pack(False, h, req.role, req.model, 126, 0.0, sid=vsid, error=f"PermissionError: {exc}")
def spawn(
    harness: str, prompt: str, *, cwd: Path, model: str = "", tools: str = "", write_enabled: bool = False,
    allow_unsandboxed: bool = False, pure_reasoning: bool = False, with_mcp: bool = False,
    timeout: int = _exec.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT,
    session_dir: Path | None = None, session_id: str = "", role: str = "worker", system_prompt: str = "",
    json_schema: str = "", fast: bool | None = None, effort: str = "", on_spawn=None, on_activity=None, runner=None,
    fallback_harnesses: tuple[str, ...] | list[str] = (), fallback_pairs: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    which_fn=None, custom_path: Path | None = None,
) -> dict[str, Any]:
    h0 = (harness or "pi").strip().lower()
    cmap = _load_cmap(h0, custom_path)
    known, pair_chain, seen = (set(ALL_HARNESSES) | set(cmap)), [(h0, model)], {(h0, (model or "").strip().lower())}
    for fh_r, fm in fallback_pairs:
        if (fh := (fh_r or "").strip().lower()) in known and (sig := (fh, (fm or "").strip().lower())) not in seen:
            seen.add(sig)
            pair_chain.append((fh, fm))
    for fh_r in fallback_harnesses:
        if (fh := (fh_r or "").strip().lower()) in known and not any(ph == fh for ph, _ in pair_chain):
            pair_chain.append((fh, _default_model_for_harness(fh, write_enabled=write_enabled)))
    attempts, acc_u, last, sum_c, any_k, any_u, sum_el = [], _empty_usage(), None, 0.0, False, False, 0.0
    for idx, (h, hm) in enumerate(pair_chain):
        h_sdir = _metering.resolve_harness_session_dir(session_dir, h, role, session_id if idx == 0 else "")
        h_sdir.mkdir(parents=True, exist_ok=True) if (h_sdir is not None and h == "pi") else None
        raw_diag: list[str] = []
        req = SpawnRequest(
            prompt, cwd, hm, effort, fast, write_enabled, allow_unsandboxed, pure_reasoning,
            tools, with_mcp, system_prompt, json_schema, h_sdir, (session_id if idx == 0 else ""), role, timeout, idle_timeout,
        )
        res = _dispatch_safe(h, req, resume_sid=None, cmap=cmap, raw_diag=raw_diag, on_spawn=on_spawn, on_activity=on_activity, runner=runner, which_fn=which_fn)
        u, am = (res.get("token_usage") or {}), (res.get("usage_meter") or {})
        for k in acc_u:
            acc_u[k] = max(acc_u[k], _metering._iz(u.get(k))) if k == "peak_context_tokens" else (acc_u[k] + _metering._iz(u.get(k)))
        ac, tks = am.get("turn_cost_usd"), int(res.get("tokens_used") or 0)
        if isinstance(ac, (int, float)):
            sum_c, any_k = sum_c + float(ac), True
        elif tks > 0 and am.get("turn_cost_unknown"):
            any_u = True
        sum_el += float(res.get("elapsed_sec") or 0.0)
        attempts.append({
            "harness": h, "model": hm, "ok": res["ok"], "returncode": res["returncode"],
            "tokens_used": tks, "turn_cost_usd": ac, "error": res.get("error"),
        })
        last = res
        if res["ok"] or idx + 1 >= len(pair_chain) or not _should_failover(res, raw_diag, h, hm):
            break
    assert last is not None
    return _metering.finalize_spawn_attempts(last, model, acc_u, attempts, sum_cost=sum_c, any_known_cost=any_k, any_unk_cost=any_u, sum_el=sum_el)
def resume(
    harness: str, session_id: str, prompt: str, *, cwd: Path, model: str = "", tools: str = "", write_enabled: bool = False,
    allow_unsandboxed: bool = False, with_mcp: bool = False, timeout: int = _exec.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT, session_dir: Path | None = None, role: str = "worker",
    fast: bool | None = None, effort: str = "", on_spawn=None, on_activity=None, runner=None, which_fn=None,
    fallback_pairs: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    reseed_prompt_fn: Callable[[str, str], str] | None = None, custom_path: Path | None = None,
) -> dict[str, Any]:
    h, vsid = (harness or "pi").strip().lower(), validate_session_id(session_id)
    cmap, h_sdir, raw_diag = _load_cmap(h, custom_path), _metering.resolve_harness_session_dir(session_dir, h, role, session_id), []
    if h in cmap and (cmap[h]["protocol"] == "openai-compat" or not cmap[h].get("supports_resume")):
        err = f"RESUME_UNSUPPORTED: custom harness `{h}` does not support resume"
        return {**_pack(False, h, role, model, None, 0.0, sid=vsid, error=err), "error_code": "RESUME_UNSUPPORTED"}
    req = SpawnRequest(prompt, cwd, model, effort, fast, write_enabled, allow_unsandboxed, False, tools, with_mcp, "", "", h_sdir, "", role, timeout, idle_timeout)
    res = _dispatch_safe(h, req, resume_sid=session_id, cmap=cmap, raw_diag=raw_diag, on_spawn=on_spawn, on_activity=on_activity, runner=runner, which_fn=which_fn)
    if res["ok"] or not fallback_pairs or not _should_failover(res, raw_diag, h, model, include_expired=True):
        return res
    if not (fb_list := [(fh, fm) for fh, fm in fallback_pairs if (fh, fm) != (h, model)]):
        return res
    nh, nm = fb_list[0]
    fb_res = spawn(
        nh, (reseed_prompt_fn(nh, nm) if reseed_prompt_fn is not None else prompt), cwd=cwd, model=nm, tools=tools,
        write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed, with_mcp=with_mcp, timeout=timeout,
        idle_timeout=idle_timeout, session_dir=session_dir, role=role, fast=fast, effort=effort, on_spawn=on_spawn,
        on_activity=on_activity, runner=runner, fallback_pairs=fb_list[1:], which_fn=which_fn, custom_path=custom_path,
    )
    fb_res["failover_from_resume"] = {"harness": h, "model": model, "session_id": session_id, "reason": res.get("error")}
    return fb_res
def cancel(pid: int | None, child_pid: int | None = None, *, runner=None, pid_alive_fn=None) -> dict[str, Any]:
    attempted = []
    for p in (child_pid, pid):
        if isinstance(p, int) and p > 0 and p not in attempted:
            attempted.append(p)
            runner(p) if runner is not None else _fs.kill_pid_tree(p, sigkill_only=False, wait_sigterm=0.2, timeout=10.0)
    still = [p for p in attempted if pid_alive_fn(p)] if pid_alive_fn is not None else ([] if runner is not None else [p for p in attempted if _fs.pid_alive(p)])
    return {"ok": not still, "attempted_pids": attempted, "still_alive": still}
_rpc_msg = lambda mid, m, p: {"jsonrpc": "2.0", "id": mid, "method": m, "params": p}
class AcpStdioAdapter:
    """Standard Agent Client Protocol (ACP) stdio JSON-RPC 2.0 adapter."""
    protocol: Literal["cli", "acp", "openai-compat"] = "acp"
    def __init__(self, name: str, command: list[str], *, sandboxed_readonly: bool = True) -> None:
        self.name, self.command, self.sandboxed_readonly = name, list(command), bool(sandboxed_readonly)
    def _run_acp_exchange(self, req: SpawnRequest, *, session_id: str | None = None, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        _assert_ro_sandbox("ACP harness", self.name, self.sandboxed_readonly, req.write_enabled, req.allow_unsandboxed)
        t0, sid = time.perf_counter(), session_id
        _res = lambda ok, rc, **kw: _pack(ok, self.name, req.role, req.model, rc, time.perf_counter() - t0, **kw)
        init_m = _rpc_msg(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "rds", "version": "8.0"}})
        sess_m = _rpc_msg(2, "session/load" if session_id else "session/new", {**({"sessionId": session_id} if session_id else {}), "cwd": str(req.cwd), "mcpServers": []})
        mk_p = lambda s: _rpc_msg(3, "session/prompt", {"sessionId": s, "prompt": [{"type": "text", "text": req.prompt}]})
        raw_out, stderr_txt, rc = "", "", 0
        if runner is not None:
            pin = "\n".join(json.dumps(m, ensure_ascii=False) for m in (init_m, sess_m, *([mk_p(session_id)] if session_id else []))) + "\n"
            proc = runner(self.command, input=pin, cwd=str(req.cwd), capture_output=True, text=True, timeout=(req.timeout or None))
            raw_out, stderr_txt, rc = (proc.stdout or ""), (proc.stderr or ""), proc.returncode
        else:
            win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
            try:
                pp = subprocess.Popen(
                    self.command, cwd=str(req.cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", shell=False, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
                )
            except OSError as exc:
                return _res(False, None, sid=session_id, error=f"{type(exc).__name__}: {exc}")
            with contextlib.suppress(Exception):
                on_spawn(int(pp.pid)) if (on_spawn and pp.pid) else None
            raw_lns, err_pts, out_q = [], [], queue.Queue()
            def _drain(s: Any, is_o: bool) -> None:
                with contextlib.suppress(OSError):
                    [out_q.put(ln) for ln in s] if is_o else err_pts.append(s.read())
                out_q.put(None) if is_o else None
            ts = [threading.Thread(target=_drain, args=(st, io_), daemon=True) for st, io_ in ((pp.stdout, True), (pp.stderr, False))]
            [t.start() for t in ts]
            wall_dl = (time.monotonic() + float(req.timeout)) if (req.timeout and float(req.timeout) > 0) else None
            idle_cap = _exec.effective_idle_timeout(req.model, req.idle_timeout, req.timeout, explicit=(req.idle_timeout is not _exec.UNSET_IDLE_TIMEOUT), effort=req.effort)
            err_msg, completed = "", False
            try:
                assert pp.stdin is not None
                for lbl, fn in (("initialize", lambda: init_m), ("session", lambda: sess_m), ("prompt", lambda: mk_p(sid or ""))):
                    obj = fn()
                    pp.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                    pp.stdin.flush()
                    tid, last_a, ro, terr = obj["id"], time.monotonic(), None, ""
                    while True:
                        now_m = time.monotonic()
                        ws = [w for w in ((wall_dl - now_m) if wall_dl else None, (idle_cap - (now_m - last_a)) if idle_cap else None) if w is not None]
                        if ws and min(ws) <= 0:
                            terr = "ACP_TIMEOUT: deadline exceeded waiting for JSON-RPC response"
                            break
                        with contextlib.suppress(queue.Empty):
                            if (ln := out_q.get(timeout=min(0.25, min(ws)) if ws else 0.25)) is None:
                                break
                            last_a = time.monotonic()
                            raw_lns.append(ln)
                            with contextlib.suppress(Exception):
                                on_activity(ln.strip()[:160]) if on_activity else None
                            with contextlib.suppress(ValueError):
                                if isinstance(ev := json.loads(ln), dict) and ev.get("id") == tid:
                                    ro = ev
                                    break
                    if terr or not ro or ro.get("error"):
                        p_err = ro.get("error") if ro else "missing terminal prompt response (id=3)"
                        err_msg = terr or (f"ACP_INCOMPLETE_RESPONSE: {p_err}" if lbl == "prompt" else f"ACP {lbl} failed: {ro}")
                        break
                    sid = validate_session_id(str(ro["result"].get("sessionId") or "")) if (lbl == "session" and not sid and isinstance(ro.get("result"), dict)) else sid
                    completed = (lbl == "prompt")
            finally:
                with contextlib.suppress(OSError):
                    pp.stdin.close() if pp.stdin else None
                _exec.kill_process_tree(pp)
                [t.join(timeout=1.0) for t in ts]
            raw_out, stderr_txt = "".join(raw_lns), "".join(err_pts)
            if err_msg or not completed:
                return _res(False, 124 if err_msg.startswith("ACP_TIMEOUT") else 1, sid=sid, error=err_msg or "ACP_INCOMPLETE_RESPONSE")
        parsed = self.stream_events(raw_out)
        ok = (rc == 0) and bool(parsed.text) and not parsed.error_message
        err = None if ok else (parsed.error_message or stderr_txt[-240:] or ("ACP_EMPTY_RESPONSE" if rc == 0 else f"rc={rc}"))
        return _res(
            ok, (rc if runner is not None else (0 if ok else 1)), text=parsed.text, json_obj=parsed.json_payload, sid=parsed.session_id or sid,
            usage=parsed.token_usage, tool_calls=parsed.tool_calls, stderr=stderr_txt, error=err, prompt_len=len(req.prompt),
        )
    def probe(self, *, include_version: bool = True, include_auth: bool = True, timeout: float = 4.0) -> HarnessProbeResult:
        found = bool(self.command and (Path(self.command[0]).is_file() or bool(_route._binary_present(self.name) or os.path.exists(self.command[0]))))
        return HarnessProbeResult(self.name, found, found, found, "READY" if found else "MISSING", sandboxed_readonly=self.sandboxed_readonly)
    def spawn(self, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        return self._run_acp_exchange(req, session_id=None, on_spawn=on_spawn, on_activity=on_activity, runner=runner)
    def resume(self, session_id: str, req: SpawnRequest, *, on_spawn=None, on_activity=None, runner=None) -> dict[str, Any]:
        return self._run_acp_exchange(req, session_id=session_id, on_spawn=on_spawn, on_activity=on_activity, runner=runner)
    def stream_events(self, raw_output: str) -> ParsedStreamResult:
        chunks, tools, usage, sid, stop, err = [], [], _empty_usage(), None, "", ""
        for ev in _iter_json_dicts(raw_output):
            err = str(ev["error"])[:300] if ev.get("error") else err
            if isinstance(r := ev.get("result"), dict):
                sid = (validate_session_id(str(r["sessionId"])) or sid) if r.get("sessionId") else sid
                stop = str(r["stopReason"]) if r.get("stopReason") else stop
                _metering.merge_stream_usage(usage, r.get("usage"))
            if ev.get("method") == "session/update" and isinstance(ps := ev.get("params"), dict):
                sid = (validate_session_id(str(ps["sessionId"])) or sid) if ps.get("sessionId") else sid
                u = ps.get("update") if isinstance(ps.get("update"), dict) else ps
                ut, c = str(_pick(u, "sessionUpdate", "type") or ""), u.get("content")
                if ut in ("agent_message_chunk", "text_delta", "message"):
                    t = c.get("text") if isinstance(c, dict) else (c if isinstance(c, str) else u.get("text"))
                    chunks.append(t) if isinstance(t, str) else None
                elif ut in ("tool_call", "tool_call_update"):
                    tools.append({"name": str(_pick(u, "title", "toolName", "name") or "tool"), "args": _pick(u, "rawInput", "args")})
        ftxt = "".join(chunks).strip()
        return ParsedStreamResult(ftxt, extract_json(ftxt), sid, usage, tools[:64], stop, err)
    def quota(self, *, allow_network: bool = False) -> HarnessQuotaSnapshot:
        return HarnessQuotaSnapshot(harness=self.name, available=True, source="acp")
def list_registered_harnesses(*, custom_path: Path | None = None) -> list[str]:
    with contextlib.suppress(OSError, PermissionError, ValueError):
        return [*ALL_HARNESSES, *sorted(load_custom_harnesses(path=custom_path).keys())]
    return list(ALL_HARNESSES)
main = _route.main
if __name__ == "__main__":
    raise SystemExit(main())
