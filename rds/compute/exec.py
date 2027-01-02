"""Activity-heartbeat subprocess watchdog, OpenAI HTTP runner, and local verifier."""
from __future__ import annotations
import contextlib, json, math, os, re, shutil, subprocess, sys, threading, time, urllib.error, urllib.request
from pathlib import Path
from typing import Any, Callable
sys.dont_write_bytecode = True
from rds.compute import quota as _quota
from rds.kernel import fs as _fs, profile as _profile
DEFAULT_EXEC_TIMEOUT, DEFAULT_IDLE_TIMEOUT, REASONING_IDLE_TIMEOUT, UNSET_IDLE_TIMEOUT = 0, 300, 900, object()
_REASONING_TOKENS = ("astra", "step-5", "reasoner", "thinking", "deep-think", "opus", "/o1", "/o3", "/o4", "-o1", "-o3", "-o4", "-r1", "/r1")
_HIGH_EFFORT, _AGY_PROVIDERS = frozenset({"high", "xhigh", "max", "ultra"}), frozenset({"agy", "agy-cli", "antigravity"})
_NON_CODEX_PFX = ("step-", "grok-", "kimi-", "glm-", "deepseek-", "claude-", "gemini-", "qwen", "minimax", "composer-", "mimo", "hy4", "llama", "mistral")
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_WIN_NEW_GROUP, REAL_SUBPROCESS_RUN = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200), subprocess.run
openai_http_credentials, detect_provider_backend = _profile.openai_http_credentials, _profile.detect_provider_backend
rmtree_quiet, make_isolated_dir, isolated_temp_dir = _fs.rmtree_quiet, _fs.make_isolated_dir, _fs.isolated_temp_dir
is_deep_reasoning_model = lambda m: bool(ml := (m or "").strip().lower()) and (ml in ("o1", "o3", "o4", "o3-mini", "o4-mini", "r1") or any(t in ml for t in _REASONING_TOKENS))
def effective_idle_timeout(model: str, idle_timeout: Any, timeout: float | int | None, *, explicit: bool = False, effort: str = "") -> float | None:
    is_unset = idle_timeout is UNSET_IDLE_TIMEOUT
    if not is_unset and (idle_timeout is None or float(idle_timeout) <= 0):
        return None
    idle_val = float(DEFAULT_IDLE_TIMEOUT) if is_unset else float(idle_timeout)
    if (explicit and not is_unset) or (not is_unset and idle_val != float(DEFAULT_IDLE_TIMEOUT)):
        return idle_val
    if is_deep_reasoning_model(model) or str(effort or "").strip().lower() in _HIGH_EFFORT:
        wall = float(timeout) if (timeout is not None and float(timeout) > 0) else 0.0
        return max(float(REASONING_IDLE_TIMEOUT), wall) if wall > 0 else float(REASONING_IDLE_TIMEOUT)
    return idle_val
class IdleTimeoutExpired(subprocess.TimeoutExpired):
    def __init__(self, cmd: Any, idle_timeout: float, *, elapsed: float = 0.0, output: Any = None, stderr: Any = None):
        super().__init__(cmd, idle_timeout, output=output, stderr=stderr)
        self.idle_timeout, self.elapsed = float(idle_timeout), float(elapsed)
    def __str__(self) -> str:
        return f"Command {self.cmd!r} stalled with no output for {self.idle_timeout:g}s (elapsed {self.elapsed:.1f}s)"
def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is None:
        _fs.kill_pid_tree(int(proc.pid), sigkill_only=True, timeout=5.0)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait(timeout=3)
def _hb_snap(paths: tuple[Path, ...]) -> tuple[tuple[bool, int, int], ...]:
    def _one(p: Path) -> tuple[bool, int, int]:
        with contextlib.suppress(OSError):
            return (True, (s := p.stat()).st_size, s.st_mtime_ns)
        return (False, 0, 0)
    return tuple(_one(p) for p in paths)
def run_subprocess_with_watchdog(
    cmd: list[str], *, input_text: str = "", timeout: float | int | None = DEFAULT_EXEC_TIMEOUT,
    idle_timeout: float | int | None = DEFAULT_IDLE_TIMEOUT, heartbeat_files: tuple[Path, ...] = (),
    poll_interval: float = 0.1, use_stdin: bool = True, on_spawn: Callable[[int], Any] | None = None,
    on_activity: Callable[[str], Any] | None = None, activity_interval: float = 2.0, **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    enc, errs = str(run_kwargs.pop("encoding", None) or "utf-8"), str(run_kwargs.pop("errors", None) or "replace")
    [run_kwargs.pop(k, None) for k in ("capture_output", "text", "universal_newlines", "check")]
    run_kwargs.setdefault("start_new_session", True) if os.name != "nt" else None
    proc = subprocess.Popen(cmd, stdin=(subprocess.PIPE if use_stdin else subprocess.DEVNULL), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **run_kwargs)
    with contextlib.suppress(Exception):
        on_spawn(int(proc.pid)) if (on_spawn is not None and proc.pid) else None
    start, state, min_gap, lock, out_c, err_c = time.monotonic(), [time.monotonic(), -1e9], max(0.0, float(activity_interval)), threading.Lock(), [], []
    dec = lambda bs: b"".join(bs).decode(enc, errors=errs)
    def _pulse(line: str | None = None) -> None:
        now_m = time.monotonic()
        with lock:
            state[0] = now_m
            fire = on_activity is not None and line is not None and (now_m - state[1]) >= min_gap
            state[1] = now_m if fire else state[1]
        with contextlib.suppress(Exception):
            on_activity(line) if (fire and on_activity is not None and line is not None) else None
    def _writer() -> None:
        assert proc.stdin is not None
        with contextlib.suppress(OSError):
            proc.stdin.write(input_text.encode(enc, errors=errs)) if input_text else None
            proc.stdin.close()
    def _reader(stream: Any, bucket: list[bytes]) -> None:
        rfn = getattr(stream, "read1", stream.read)
        with contextlib.suppress(OSError):
            while chunk := rfn(4096):
                bucket.append(chunk)
                lns = [s for ln in chunk.decode(enc, errors=errs).splitlines() if (s := " ".join(ln.split()).strip())] if on_activity else ()
                _pulse((lns[-1][:160] if lns else "") if on_activity else None)
        with contextlib.suppress(OSError):
            stream.close()
    ts = [
        *([threading.Thread(target=_writer, daemon=True)] if use_stdin else []),
        *(threading.Thread(target=_reader, args=(st, b), daemon=True) for st, b in ((proc.stdout, out_c), (proc.stderr, err_c))),
    ]
    [t.start() for t in ts]
    hb_p = tuple(Path(p) for p in heartbeat_files if p is not None)
    prev_hb, sleep_s = (_hb_snap(hb_p) if hb_p else ()), max(0.01, min(float(poll_interval), 0.25))
    wall_cap = float(timeout) if (timeout is not None and float(timeout) > 0) else None
    idle_cap = float(idle_timeout) if (idle_timeout is not None and float(idle_timeout) > 0) else None
    try:
        while proc.poll() is None:
            time.sleep(sleep_s)
            now = time.monotonic()
            if hb_p and (cur_hb := _hb_snap(hb_p)) != prev_hb:
                prev_hb = cur_hb
                _pulse("")
            with lock:
                silent = now - state[0]
            if (idle_cap is not None and silent >= idle_cap) or (wall_cap is not None and (now - start) >= wall_cap):
                kill_process_tree(proc)
                [t.join(timeout=1.0) for t in ts[-2:]]
                os_, es_ = dec(out_c), dec(err_c)
                if idle_cap is not None and silent >= idle_cap:
                    raise IdleTimeoutExpired(cmd, idle_cap, elapsed=now - start, output=os_, stderr=es_)
                assert wall_cap is not None
                raise subprocess.TimeoutExpired(cmd, wall_cap, output=os_, stderr=es_)
    finally:
        kill_process_tree(proc) if proc.poll() is None else None
        [t.join(timeout=2.0) for t in ts]
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout=dec(out_c), stderr=dec(err_c))
def run_openai_http(
    prompt: str, *, model: str, sandbox: str, out_file: Path, timeout: float | int | None,
    credentials_fn: Callable[[], tuple[str, str, str]] = openai_http_credentials, unmapped_fn: Callable[[str], bool] = _profile.is_unmapped_role,
) -> subprocess.CompletedProcess[str]:
    _cp = subprocess.CompletedProcess
    if sandbox != "read-only":
        return _cp(["openai-http"], 2, stdout="", stderr="openai-http backend supports read-only review/audit tasks only; install `codex`, `pi`, or `claude` CLI for writes.")
    api_key, base_url, def_m = credentials_fn()
    if not api_key:
        return _cp(["openai-http"], 2, stdout="", stderr="OPENAI_API_KEY is not set (configure OPENAI_API_KEY, ~/.env, or install `codex` / `pi` / `claude` CLI).")
    m = (model or "").strip()
    chosen = m if (m and not unmapped_fn(m)) else def_m
    body = json.dumps({"model": chosen, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions", data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=(float(timeout) if (timeout is not None and float(timeout) > 0) else None)) as resp:
            parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = parsed.get("choices") or []
        content = ((choices[0].get("message") or {}) if choices else {}).get("content") or ""
        content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict)) if isinstance(content, list) else str(content)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(content, encoding="utf-8")
        has_v = any(t in prompt for t in ("page-01.png", "Rendered manuscript page", "Rendered Page 1-2"))
        vis_w = "WARNING: openai-http backend is text-only; staged page PNGs were NOT visually inspected.\n" if has_v else ""
        proc = _cp(["openai-http", chosen], 0, stdout=content, stderr=vis_w)
        setattr(proc, "token_usage", parsed["usage"]) if isinstance(parsed.get("usage"), dict) else None
    except (urllib.error.HTTPError, OSError, ValueError, urllib.error.URLError) as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500] if isinstance(exc, urllib.error.HTTPError) and hasattr(exc, "read") else exc
        msg = f"HTTP {exc.code}: {detail}" if isinstance(exc, urllib.error.HTTPError) else f"{type(exc).__name__}: {exc}"
        proc = _cp(["openai-http", chosen], 1, stdout="", stderr=msg)
    setattr(proc, "actual_model", chosen)
    return proc
def is_codex_model(model: str, *, unmapped_fn: Callable[[str], bool] | None = None) -> bool:
    raw = (model or "").strip().lower()
    if not raw or (unmapped_fn or _profile.is_unmapped_role)(model):
        return True
    if "/" in raw:
        return raw.split("/", 1)[0] in ("codex", "openai", "openai-codex", "chatgpt")
    return (t := raw.split(":", 1)[0]).startswith(("gpt-", "o1", "o3", "o4", "codex")) or not t.startswith(_NON_CODEX_PFX)
def is_disallowed_pi_gemini(model: str, *, provider: str = "") -> bool:
    lm, lp = (model or "").strip().lower(), (provider or "").strip().lower()
    ps = lm.split("/")
    return (lp in _AGY_PROVIDERS and (not lm or "gemini" in lm)) or (bool(lm) and len(ps) >= 2 and ps[0] in _AGY_PROVIDERS and "gemini" in ps[-1])
def has_pi_cli(*, which_fn=None) -> bool:
    if exp := os.environ.get("RDS_PI_BIN", "").strip():
        return Path(exp).is_file() or bool((which_fn or shutil.which)(exp))
    return bool(which_fn("pi")) if which_fn is not None else (False if ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules) else bool(shutil.which("pi")))
def is_pi_cmd(cmd: list[str] | tuple[str, ...]) -> bool:
    head = " ".join(str(x).lower() for x in cmd[:3])
    is_m = "--mode" in cmd and ("text" in cmd or "json" in cmd) and ("--tools" in cmd or "--no-tools" in cmd)
    return "pi-coding-agent" in head or (bool(cmd) and Path(str(cmd[0])).stem.lower() == "pi") or is_m
_has_pi_cli, _is_pi_cmd = has_pi_cli, is_pi_cmd
def map_effort_to_pi_thinking(effort: str, *, supported: dict[str, Any] | None = None) -> str:
    norm = "max" if (raw := (effort or "").strip().lower()) == "ultra" else raw
    if norm not in ("off", "minimal", "low", "medium", "high", "xhigh", "max"):
        return ""
    if not (isinstance(supported, dict) and supported) or supported.get(norm):
        return norm
    fb = {
        "max": ("xhigh", "high", "medium", "low"), "xhigh": ("high", "max", "medium", "low"), "high": ("xhigh", "medium", "low"),
        "medium": ("high", "low"), "low": ("medium", "minimal", "off"), "minimal": ("low", "off"), "off": ("minimal", "low"),
    }
    return next((c for c in fb.get(norm, ()) if supported.get(c)), "")
def build_pi_exec_cmd(
    pi_exe: list[str], *, model: str, sandbox: str = "read-only", pure_reasoning: bool = False,
    mode: str = "text", effort: str = "", provider: str = "", with_mcp: bool = False, offline: bool = False,
) -> list[str]:
    if is_disallowed_pi_gemini(model, provider=provider):
        raise PermissionError(f"OFFICIAL_PATH_ONLY: `{model}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
    ro_t = "read,bash,grep,find,ls" if sandbox == "read-only" else "read,edit,write,bash,grep,find,ls"
    t_fl = ["--no-tools"] if (pure_reasoning and sandbox == "read-only") else ["--tools", ro_t]
    return [
        *pi_exe, "-p", "--mode", mode, "--no-extensions", "--no-session", *([] if with_mcp else ["--no-mcp"]),
        *(["--offline"] if offline else []), *(["--provider", provider] if provider else []), "--model", model,
        *(["--thinking", t] if (t := map_effort_to_pi_thinking(effort)) else []), *t_fl,
    ]
def swap_cmd_model(cmd: list[str], new_model: str) -> list[str]:
    if is_pi_cmd(cmd) and is_disallowed_pi_gemini(new_model):
        raise PermissionError(f"OFFICIAL_PATH_ONLY: `{new_model}` cannot route Gemini through `pi`")
    out = list(cmd)
    for flag in ("-m", "--model"):
        if flag in out and (idx := out.index(flag)) + 1 < len(out):
            out[idx + 1] = new_model
            return out
    if any("claude" in str(tok).lower() for tok in out[:2]):
        return [*out, "--model", new_model]
    return [*out[:-1], "-m", new_model, "-"] if (out and out[-1] == "-") else [*out, "-m", new_model]
def infer_failover_tier(model: str, sandbox: str, profile: dict[str, Any]) -> str:
    pools = profile.get("quota_pools") if isinstance(profile.get("quota_pools"), dict) else {}
    return next((str(tn) for tn, cs in pools.items() if isinstance(cs, list) and model in cs), "review" if sandbox == "read-only" else "coding")
def codex_tier_flags(fast: bool | None) -> list[str]:
    if fast is True:
        return ["--enable", "fast_mode", "-c", 'service_tier="priority"']
    return ["--disable", "fast_mode", "-c", 'service_tier="default"'] if fast is False else []
def strip_codex_model_prefix(model: str, *, keep_prefix: bool = False) -> str:
    s = (model or "").strip()
    return s if keep_prefix else (s.split("/", 1)[1] if s.lower().startswith(("codex/", "openai/")) and "/" in s else s)
def _codex_provider_flags(*, fast: bool | None = None, effort: str = "", backend: str | None = None) -> tuple[list[str], bool]:
    ef, active = _profile.resolve_fast_option(fast), (backend or detect_provider_backend())
    use_magpie = active == "magpie" and not (ef is True and "/backend-api/codex" in str(_profile.load_codex_config().get("openai_base_url") or ""))
    custom_p = _profile.profile_str("codex_model_provider", "").strip()
    pfl = ["-c", 'model_provider="magpie"'] if use_magpie else (["-c", f'model_provider="{custom_p}"'] if custom_p else [])
    return [*codex_tier_flags(ef), *pfl, *(["-c", f'model_reasoning_effort="{effort}"'] if effort else [])], use_magpie
def build_codex_exec_cmd(
    *, cwd: Path, model: str, effort: str = "", sandbox: str = "read-only", out_file: Path,
    ephemeral: bool = True, backend: str | None = None, pure_reasoning: bool = False,
    fast: bool | None = None, prefer_pi: bool = False, pi_mode: str = "text", which_fn=None,
) -> list[str]:
    active, eff_m = (backend or detect_provider_backend()), (model or "").strip()
    chosen = eff_m if (eff_m and not _profile.is_unmapped_role(eff_m)) else _profile.profile_str("default_model", "").strip()
    if active == "claude":
        cmd = [*_profile.claude_executable(), "-p", "--output-format", "text", *(["--model", chosen] if chosen else [])]
        return [*cmd, "--tools", "" if pure_reasoning else "Read,Grep,Glob"] if sandbox == "read-only" else [*cmd, "--permission-mode", "acceptEdits"]
    if active != "openai-http" and chosen and is_disallowed_pi_gemini(chosen):
        raise PermissionError(f"OFFICIAL_PATH_ONLY: `{chosen}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
    if active != "openai-http" and chosen and (prefer_pi or not is_codex_model(chosen)) and has_pi_cli(which_fn=which_fn):
        pi_exe = [str((which_fn or shutil.which)("pi") or "pi")] if which_fn is not None else _profile.pi_executable()
        return build_pi_exec_cmd(pi_exe, model=chosen, sandbox=sandbox, pure_reasoning=pure_reasoning, mode=pi_mode, effort=effort)
    pflags, use_magpie = _codex_provider_flags(fast=fast, effort=effort, backend=active)
    tier_fl, rest_fl = (pflags[:4], pflags[4:]) if (pflags and pflags[0] in ("--enable", "--disable")) else ([], pflags)
    return [
        *_profile.codex_executable(), "exec", *(["--ephemeral"] if ephemeral else []), "--skip-git-repo-check", "-C", str(cwd), *tier_fl,
        *(["-m", strip_codex_model_prefix(chosen, keep_prefix=use_magpie)] if chosen else []), *rest_fl,
        *(["--disable", "shell_tool", "--disable", "apps"] if (pure_reasoning and sandbox == "read-only") else []), "-s", sandbox, "-o", str(out_file), "-",
    ]
def _extract_pi_json_reply(stdout_txt: str) -> tuple[str, dict[str, Any] | None]:
    texts, usage = [], None
    for ln in (stdout_txt or "").splitlines():
        with contextlib.suppress(ValueError):
            if (s := ln.strip()).startswith("{") and isinstance(ev := json.loads(s), dict) and ev.get("type") == "message_end":
                if isinstance(msg := ev.get("message"), dict) and msg.get("role") == "assistant":
                    usage = msg["usage"] if isinstance(msg.get("usage"), dict) else usage
                    c = msg.get("content")
                    t = "".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text") if isinstance(c, list) else str(c or "")
                    texts.append(t) if isinstance(c, (list, str)) and t.strip() else None
    return (texts[-1].strip() if texts else ""), usage
def run_agent_exec(
    cmd: list[str], *, prompt: str, cwd: Path, model: str, effort: str = "", sandbox: str = "read-only",
    out_file: Path, timeout: float | int | None = DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = UNSET_IDLE_TIMEOUT,
    runner=None, backend: str | None = None, max_failovers: int = 2,
    on_spawn: Callable[[int], Any] | None = None, on_activity: Callable[[str], Any] | None = None, **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    eff_runner, active, req_model = (subprocess.run if runner is None else runner), (backend or detect_provider_backend()), (model or "").strip()
    prof, idle_exp = _profile.load_profile(), (idle_timeout is not UNSET_IDLE_TIMEOUT)
    deadline = (time.monotonic() + float(timeout)) if (timeout is not None and float(timeout) > 0) else None
    has_pools, is_http = (isinstance(prof.get("quota_pools"), dict) and bool(prof["quota_pools"])), (active == "openai-http" and eff_runner is subprocess.run)
    call_kw = dict(run_kwargs)
    call_kw.setdefault("cwd", str(cwd)) if (not is_http and cwd and Path(cwd).is_dir()) else None
    cur_cmd, cur_m, tried = list(cmd), req_model, ({req_model.lower()} if req_model else set())
    use_wd, attempts, actual_m, proc = (eff_runner is REAL_SUBPROCESS_RUN), 0, req_model, None
    for attempt in range(max(0, int(max_failovers)) + 1):
        if deadline is not None:
            if (rem := deadline - time.monotonic()) <= 0 and attempts > 0:
                break
            att_to: float | int | None = max(0.05, rem)
        else:
            att_to = effective_idle_timeout(cur_m, idle_timeout, timeout, explicit=idle_exp, effort=effort) if is_http else timeout
        attempts += 1
        if is_http:
            proc = run_openai_http(prompt, model=cur_m, sandbox=sandbox, out_file=out_file, timeout=att_to)
            actual_m = str(getattr(proc, "actual_model", "") or cur_m)
            tried.add(actual_m.lower()) if actual_m else None
        else:
            actual_m = cur_m
            if use_wd:
                eff_i = effective_idle_timeout(cur_m, idle_timeout, att_to, explicit=idle_exp, effort=effort)
                proc = run_subprocess_with_watchdog(
                    cur_cmd, input_text=prompt, timeout=att_to, idle_timeout=eff_i,
                    heartbeat_files=(out_file,), on_spawn=on_spawn, on_activity=on_activity, **call_kw,
                )
            else:
                proc = eff_runner(cur_cmd, input=prompt, timeout=(None if (att_to is not None and float(att_to) <= 0) else att_to), **call_kw)
            is_pi = is_pi_cmd(cur_cmd)
            if (active == "claude" or is_pi) and proc.returncode == 0 and not out_file.is_file():
                stdout_txt = getattr(proc, "stdout", None) or ""
                if is_pi and "--mode" in cur_cmd and "json" in cur_cmd:
                    pi_txt, pi_u = _extract_pi_json_reply(stdout_txt)
                    setattr(proc, "token_usage", pi_u) if pi_u else None
                    stdout_txt = pi_txt or stdout_txt
                if stdout_txt:
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_text(stdout_txt, encoding="utf-8")
        if proc.returncode == 0 or attempt >= max_failovers:
            break
        err_s = f"{getattr(proc, 'stderr', '') or ''}\n{getattr(proc, 'stdout', '') or ''}"
        cur_key = (actual_m or cur_m) if is_http else cur_m
        if not _quota.is_rate_limit_error(err_s):
            break
        _quota.record_rate_limit(cur_key, reason=err_s.strip()[:120]) if cur_key else None
        if not has_pools or (deadline is not None and (deadline - time.monotonic()) <= 0.1):
            break
        nxt = _quota.select_model(f"auto:{infer_failover_tier(cur_key, sandbox, prof)}", exclude=tried, profile=prof, allow_network=False).get("selected")
        if not nxt or nxt.lower() in tried:
            break
        print(f"[quota-failover] {cur_key or 'default'} -> {nxt} (rate limit/429)", file=sys.stderr)
        tried.add(nxt.lower())
        if not is_http:
            if (use_wd or is_pi_cmd(cur_cmd)) and is_codex_model(cur_m) != is_codex_model(nxt):
                cur_cmd = build_codex_exec_cmd(cwd=cwd, model=nxt, effort=effort, sandbox=sandbox, out_file=out_file, backend=active, pure_reasoning=("--no-tools" in cur_cmd))
            else:
                cur_cmd = swap_cmd_model(cur_cmd, nxt)
        cur_m = nxt
        with contextlib.suppress(OSError):
            out_file.unlink(missing_ok=True)
    assert proc is not None
    eff_be = active if is_http else ("pi" if is_pi_cmd(cur_cmd) else active)
    for k, v in (("requested_model", req_model), ("actual_model", actual_m), ("attempts", attempts), ("backend", eff_be)):
        with contextlib.suppress(Exception):
            setattr(proc, k, v)
    return proc
def extract_json_payload(text: str) -> dict[str, Any] | None:
    if not (s := (text or "").strip()):
        return None
    lo, hi = s.find("{"), s.rfind("}")
    cands = [*([s[lo:hi + 1]] if (lo >= 0 and hi > lo) else []), s, *(m.group(1) for m in _FENCED_JSON_RE.finditer(s))]
    for cand in reversed(cands):
        with contextlib.suppress(ValueError):
            if isinstance(obj := json.loads(cand), dict):
                return obj
    return None
def _sanitize_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: (v.strip()[:120] if isinstance(v, str) else v)
        for k, v in list(raw.items())[:24]
        if (key := str(k).strip()[:64]) and (isinstance(v, (bool, str)) or (isinstance(v, (int, float)) and math.isfinite(float(v))))
    }
def run_local_verifier(cmd: str, cwd: Path, *, timeout_sec: int = 120) -> dict[str, Any]:
    def _rec(st: str, rc: int | None, m=None, err: str = "", out: str = "", e: str | None = None) -> dict[str, Any]:
        return {"status": st, "returncode": rc, "metrics": m or {}, "stderr_tail": err, "stdout_tail": out, **({"error": e} if e else {})}
    if not (cmd_s := (cmd or "").strip()):
        return _rec("skipped", None)
    win_cmd = f'"{os.environ.get("ComSpec") or "cmd.exe"}" /d /s /c "{cmd_s}"'
    pcmd, extra = (win_cmd, {"creationflags": _fs.WIN_NO_WINDOW | _WIN_NEW_GROUP}) if os.name == "nt" else (["/bin/sh", "-c", cmd_s], {"start_new_session": True})
    try:
        proc = subprocess.Popen(
            pcmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, shell=False, **extra,
        )
    except OSError as exc:
        return _rec("failed", 127, err=str(exc)[:400], e=type(exc).__name__)
    try:
        stdout, stderr = proc.communicate(timeout=max(1, int(timeout_sec)))
    except subprocess.TimeoutExpired:
        _fs.kill_pid_tree(int(proc.pid), sigkill_only=False, wait_sigterm=0.2, timeout=10.0)
        with contextlib.suppress(Exception):
            proc.communicate(timeout=3)
        return _rec("failed", 124, err="VERIFIER_TIMEOUT", e="VERIFIER_TIMEOUT")
    metrics: dict[str, Any] = {}
    for line in reversed((stdout or "").splitlines()):
        if s := line.strip():
            if s.startswith("{") and s.endswith("}"):
                with contextlib.suppress(ValueError):
                    if isinstance(obj := json.loads(s), dict):
                        metrics = _sanitize_metrics(obj.get("metrics") if isinstance(obj.get("metrics"), dict) else obj)
            break
    return _rec("passed" if proc.returncode == 0 else "failed", int(proc.returncode), metrics, (stderr or "").strip()[-1600:], (stdout or "").strip()[-1200:])
