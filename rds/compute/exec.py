"""Activity-heartbeat subprocess watchdog, isolated tempdirs, OpenAI HTTP runner, and shared LLM JSON execution."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from rds.compute import quota as _quota
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile

DEFAULT_EXEC_TIMEOUT = 0
DEFAULT_IDLE_TIMEOUT = 300
REASONING_IDLE_TIMEOUT = 900
UNSET_IDLE_TIMEOUT = object()
_REASONING_MODEL_TOKENS = (
    "astra", "step-5", "reasoner", "thinking", "deep-think", "opus",
    "/o1", "/o3", "/o4", "-o1", "-o3", "-o4", "-r1", "/r1",
)
_HIGH_EFFORT_LEVELS = frozenset({"high", "xhigh", "max", "ultra"})
_NON_CODEX_BARE_PREFIXES = (
    "step-", "grok-", "kimi-", "glm-", "deepseek-", "claude-", "gemini-",
    "qwen", "minimax", "composer-", "mimo", "hy4", "llama", "mistral",
)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
REAL_SUBPROCESS_RUN = subprocess.run

# Delegate config-only backend/credential resolution to rds.kernel.profile (zero duplication)
openai_http_credentials = _profile.openai_http_credentials
detect_provider_backend = _profile.detect_provider_backend


def is_deep_reasoning_model(model: str) -> bool:
    ml = (model or "").strip().lower()
    if not ml:
        return False
    return ml in ("o1", "o3", "o4", "o3-mini", "o4-mini", "r1") or any(tok in ml for tok in _REASONING_MODEL_TOKENS)


def effective_idle_timeout(
    model: str, idle_timeout: Any, timeout: float | int | None, *, explicit: bool = False, effort: str = ""
) -> float | None:
    """Resolve streaming silence cap independently of wall-clock `timeout=0` (only explicit idle<=0 disables)."""
    is_unset = idle_timeout is UNSET_IDLE_TIMEOUT
    if not is_unset and (idle_timeout is None or float(idle_timeout) <= 0):
        return None
    idle_val = float(DEFAULT_IDLE_TIMEOUT) if is_unset else float(idle_timeout)
    if (explicit and not is_unset) or (not is_unset and idle_val != float(DEFAULT_IDLE_TIMEOUT)):
        return idle_val
    if is_deep_reasoning_model(model) or str(effort or "").strip().lower() in _HIGH_EFFORT_LEVELS:
        wall_val = float(timeout) if (timeout is not None and float(timeout) > 0) else 0.0
        return max(float(REASONING_IDLE_TIMEOUT), wall_val) if wall_val > 0 else float(REASONING_IDLE_TIMEOUT)
    return idle_val


class IdleTimeoutExpired(subprocess.TimeoutExpired):
    def __init__(self, cmd: Any, idle_timeout: float, *, elapsed: float = 0.0, output: Any = None, stderr: Any = None):
        super().__init__(cmd, idle_timeout, output=output, stderr=stderr)
        self.idle_timeout = float(idle_timeout)
        self.elapsed = float(elapsed)

    def __str__(self) -> str:
        return f"Command {self.cmd!r} stalled with no output for {self.idle_timeout:g}s (elapsed {self.elapsed:.1f}s)"


def rmtree_quiet(path: Path) -> None:
    def _chmod_remove(p: str) -> None:
        with contextlib.suppress(OSError):
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            (os.rmdir if (os.path.isdir(p) and not os.path.islink(p)) else os.unlink)(p)

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=lambda _f, p, _e: _chmod_remove(p))
        else:
            shutil.rmtree(path, onerror=lambda _f, p, _e: _chmod_remove(p))
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def make_isolated_dir(prefix: str = "rds_iso_", *, base_dir: Path | None = None) -> Path:
    parent = Path(base_dir).expanduser().resolve() if base_dir is not None else Path(tempfile.gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent)))
    for _ in range(32):
        cand = parent / f"{prefix}{secrets.token_hex(6)}"
        try:
            os.mkdir(cand)
            return cand
        except FileExistsError:
            continue
    raise FileExistsError(f"could not allocate unique isolated dir under {parent}")


@contextlib.contextmanager
def isolated_temp_dir(prefix: str = "rds_iso_", *, base_dir: Path | None = None):
    d = make_isolated_dir(prefix, base_dir=base_dir)
    try:
        yield d
    finally:
        rmtree_quiet(d)


def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    _fs.kill_pid_tree(int(proc.pid), sigkill_only=True, timeout=5.0)
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        proc.wait(timeout=3)


def _heartbeat_snapshot(paths: tuple[Path, ...]) -> tuple[tuple[bool, int, int], ...]:
    snap = []
    for p in paths:
        try:
            st = p.stat()
            snap.append((True, st.st_size, st.st_mtime_ns))
        except OSError:
            snap.append((False, 0, 0))
    return tuple(snap)


def run_subprocess_with_watchdog(
    cmd: list[str], *, input_text: str = "", timeout: float | int | None = DEFAULT_EXEC_TIMEOUT,
    idle_timeout: float | int | None = DEFAULT_IDLE_TIMEOUT, heartbeat_files: tuple[Path, ...] = (),
    poll_interval: float = 0.1, use_stdin: bool = True, on_spawn: Callable[[int], Any] | None = None,
    on_activity: Callable[[str], Any] | None = None, activity_interval: float = 2.0, **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Run a CLI subprocess with streaming drain and an activity-heartbeat idle watchdog."""
    encoding = str(run_kwargs.pop("encoding", None) or "utf-8")
    errors = str(run_kwargs.pop("errors", None) or "replace")
    for drop_k in ("capture_output", "text", "universal_newlines", "check"):
        run_kwargs.pop(drop_k, None)
    if os.name != "nt":
        run_kwargs.setdefault("start_new_session", True)
    proc = subprocess.Popen(cmd, stdin=(subprocess.PIPE if use_stdin else subprocess.DEVNULL), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **run_kwargs)
    if on_spawn is not None and proc.pid:
        with contextlib.suppress(Exception):
            on_spawn(int(proc.pid))

    start, last_act, last_cb = time.monotonic(), [time.monotonic()], [-1e9]
    min_cb_gap, lock = max(0.0, float(activity_interval)), threading.Lock()
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _touch() -> None:
        with lock:
            last_act[0] = time.monotonic()

    def _notify_activity(line: str) -> None:
        if on_activity is None:
            return
        now_m = time.monotonic()
        with lock:
            if (now_m - last_cb[0]) < min_cb_gap:
                return
            last_cb[0] = now_m
        with contextlib.suppress(Exception):
            on_activity(line)

    def _writer() -> None:
        assert proc.stdin is not None
        with contextlib.suppress(OSError):
            if input_text:
                proc.stdin.write(input_text.encode(encoding, errors=errors))
            proc.stdin.close()

    def _reader(stream: Any, bucket: list[bytes]) -> None:
        read_fn = getattr(stream, "read1", stream.read)
        try:
            while chunk := read_fn(4096):
                bucket.append(chunk)
                _touch()
                if on_activity is not None:
                    lines = [s for ln in chunk.decode(encoding, errors=errors).splitlines() if (s := " ".join(ln.split()).strip())]
                    _notify_activity(lines[-1][:160] if lines else "")
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                stream.close()

    t_in = threading.Thread(target=_writer, daemon=True) if use_stdin else None
    t_out = threading.Thread(target=_reader, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, err_chunks), daemon=True)
    for t in (t_in, t_out, t_err):
        if t is not None:
            t.start()

    hb_paths = tuple(Path(p) for p in heartbeat_files if p is not None)
    prev_hb = _heartbeat_snapshot(hb_paths) if hb_paths else ()
    wall_cap = float(timeout) if (timeout is not None and float(timeout) > 0) else None
    idle_cap = float(idle_timeout) if (idle_timeout is not None and float(idle_timeout) > 0) else None
    sleep_s = max(0.01, min(float(poll_interval), 0.25))

    try:
        while proc.poll() is None:
            time.sleep(sleep_s)
            now = time.monotonic()
            if hb_paths and (cur_hb := _heartbeat_snapshot(hb_paths)) != prev_hb:
                prev_hb = cur_hb
                _touch()
                _notify_activity("")
            with lock:
                silent_for = now - last_act[0]
            if idle_cap is not None and silent_for >= idle_cap:
                kill_process_tree(proc)
                t_out.join(timeout=1.0)
                t_err.join(timeout=1.0)
                out_s = b"".join(out_chunks).decode(encoding, errors=errors)
                err_s = b"".join(err_chunks).decode(encoding, errors=errors)
                raise IdleTimeoutExpired(cmd, idle_cap, elapsed=now - start, output=out_s, stderr=err_s)
            if wall_cap is not None and (now - start) >= wall_cap:
                kill_process_tree(proc)
                t_out.join(timeout=1.0)
                t_err.join(timeout=1.0)
                out_s = b"".join(out_chunks).decode(encoding, errors=errors)
                err_s = b"".join(err_chunks).decode(encoding, errors=errors)
                raise subprocess.TimeoutExpired(cmd, wall_cap, output=out_s, stderr=err_s)
    finally:
        if proc.poll() is None:
            kill_process_tree(proc)
        for t, to in ((t_in, 1.0), (t_out, 2.0), (t_err, 2.0)):
            if t is not None:
                t.join(timeout=to)

    return subprocess.CompletedProcess(
        cmd, proc.returncode,
        stdout=b"".join(out_chunks).decode(encoding, errors=errors),
        stderr=b"".join(err_chunks).decode(encoding, errors=errors),
    )


def run_openai_http(
    prompt: str, *, model: str, sandbox: str, out_file: Path, timeout: float | int | None,
    credentials_fn: Callable[[], tuple[str, str, str]] = openai_http_credentials,
    unmapped_fn: Callable[[str], bool] = _profile.is_unmapped_role,
) -> subprocess.CompletedProcess[str]:
    if sandbox != "read-only":
        err = "openai-http backend supports read-only review/audit tasks only; install `codex`, `pi`, or `claude` CLI for writes."
        return subprocess.CompletedProcess(["openai-http"], 2, stdout="", stderr=err)
    api_key, base_url, default_model = credentials_fn()
    if not api_key:
        err = "OPENAI_API_KEY is not set (configure OPENAI_API_KEY, ~/.env, or install `codex` / `pi` / `claude` CLI)."
        return subprocess.CompletedProcess(["openai-http"], 2, stdout="", stderr=err)
    chosen = (model or "").strip()
    if not chosen or unmapped_fn(chosen):
        chosen = default_model

    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps({"model": chosen, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
    eff_timeout = float(timeout) if (timeout is not None and float(timeout) > 0) else None
    try:
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = parsed.get("choices") or []
        content = ((choices[0].get("message") or {}) if choices else {}).get("content") or ""
        if isinstance(content, list):
            content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        content = str(content)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(content, encoding="utf-8")
        has_vis = any(tok in prompt for tok in ("page-01.png", "Rendered manuscript page", "Rendered Page 1-2"))
        vis_warn = "WARNING: openai-http backend is text-only; staged page PNGs were NOT visually inspected.\n" if has_vis else ""
        proc = subprocess.CompletedProcess(["openai-http", chosen], 0, stdout=content, stderr=vis_warn)
        setattr(proc, "actual_model", chosen)
        if isinstance(parsed.get("usage"), dict):
            setattr(proc, "token_usage", parsed["usage"])
        return proc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500] if hasattr(exc, "read") else str(exc)
        proc = subprocess.CompletedProcess(["openai-http", chosen], 1, stdout="", stderr=f"HTTP {exc.code}: {detail}")
        setattr(proc, "actual_model", chosen)
        return proc
    except (OSError, ValueError, urllib.error.URLError) as exc:
        proc = subprocess.CompletedProcess(["openai-http", chosen], 1, stdout="", stderr=f"{type(exc).__name__}: {exc}")
        setattr(proc, "actual_model", chosen)
        return proc


def is_codex_model(model: str, *, unmapped_fn: Callable[[str], bool] | None = None) -> bool:
    raw = (model or "").strip().lower()
    check_unmapped = unmapped_fn if unmapped_fn is not None else _profile.is_unmapped_role
    if not raw or check_unmapped(model):
        return True
    if "/" in raw:
        return raw.split("/", 1)[0] in ("codex", "openai", "openai-codex", "chatgpt")
    tail = raw.split(":", 1)[0]
    return tail.startswith(("gpt-", "o1", "o3", "o4", "codex")) or not tail.startswith(_NON_CODEX_BARE_PREFIXES)


_AGY_PROVIDERS = frozenset({"agy", "agy-cli", "antigravity"})


def is_disallowed_pi_gemini(model: str, *, provider: str = "") -> bool:
    """Block unofficial AGY-bundled Gemini bridge routing on `pi` (official `agy` or `gemini` paths only)."""
    low_m = (model or "").strip().lower()
    low_p = (provider or "").strip().lower()
    if low_p in _AGY_PROVIDERS and (not low_m or "gemini" in low_m):
        return True
    if not low_m:
        return False
    parts = low_m.split("/")
    return len(parts) >= 2 and parts[0] in _AGY_PROVIDERS and "gemini" in parts[-1]


def has_pi_cli(*, which_fn=None) -> bool:
    explicit = os.environ.get("RDS_PI_BIN", "").strip()
    if explicit:
        return Path(explicit).is_file() or bool((which_fn or shutil.which)(explicit))
    if which_fn is not None:
        return bool(which_fn("pi"))
    return False if ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules) else bool(shutil.which("pi"))


def is_pi_cmd(cmd: list[str] | tuple[str, ...]) -> bool:
    head = " ".join(str(x).lower() for x in cmd[:3])
    if "pi-coding-agent" in head or (cmd and Path(str(cmd[0])).stem.lower() == "pi"):
        return True
    return "--mode" in cmd and ("text" in cmd or "json" in cmd) and ("--tools" in cmd or "--no-tools" in cmd)


_has_pi_cli = has_pi_cli
_is_pi_cmd = is_pi_cmd


def map_effort_to_pi_thinking(effort: str, *, supported: dict[str, Any] | None = None) -> str:
    raw = (effort or "").strip().lower()
    norm = "max" if raw == "ultra" else raw
    if norm not in ("off", "minimal", "low", "medium", "high", "xhigh", "max"):
        return ""
    if isinstance(supported, dict) and supported:
        if supported.get(norm):
            return norm
        fb = {
            "max": ("xhigh", "high", "medium", "low"), "xhigh": ("high", "max", "medium", "low"),
            "high": ("xhigh", "medium", "low"), "medium": ("high", "low"),
            "low": ("medium", "minimal", "off"), "minimal": ("low", "off"), "off": ("minimal", "low"),
        }
        for cand in fb.get(norm, ()):
            if supported.get(cand):
                return cand
        return ""
    return norm


def build_pi_exec_cmd(
    pi_exe: list[str], *, model: str, sandbox: str = "read-only", pure_reasoning: bool = False,
    mode: str = "text", effort: str = "", provider: str = "", with_mcp: bool = False, offline: bool = False,
) -> list[str]:
    if is_disallowed_pi_gemini(model, provider=provider):
        raise PermissionError(f"OFFICIAL_PATH_ONLY: `{model}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
    cmd = [*pi_exe, "-p", "--mode", mode, "--no-extensions", "--no-session"]
    if not with_mcp:
        cmd.append("--no-mcp")
    if offline:
        cmd.append("--offline")
    if provider:
        cmd.extend(["--provider", provider])
    cmd.extend(["--model", model])
    if thinking := map_effort_to_pi_thinking(effort):
        cmd.extend(["--thinking", thinking])
    if pure_reasoning and sandbox == "read-only":
        return [*cmd, "--no-tools"]
    return [*cmd, "--tools", "read,bash,grep,find,ls" if sandbox == "read-only" else "read,edit,write,bash,grep,find,ls"]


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
    pools = profile.get("quota_pools")
    if isinstance(pools, dict):
        for tier_name, cands in pools.items():
            if isinstance(cands, list) and model in cands:
                return str(tier_name)
    return "review" if sandbox == "read-only" else "coding"


def codex_tier_flags(fast: bool | None) -> list[str]:
    if fast is True:
        return ["--enable", "fast_mode", "-c", 'service_tier="priority"']
    return ["--disable", "fast_mode", "-c", 'service_tier="default"'] if fast is False else []


def strip_codex_model_prefix(model: str, *, keep_prefix: bool = False) -> str:
    s = (model or "").strip()
    return s if keep_prefix else (s.split("/", 1)[1] if s.lower().startswith(("codex/", "openai/")) and "/" in s else s)


def build_codex_exec_cmd(
    *, cwd: Path, model: str, effort: str = "", sandbox: str = "read-only", out_file: Path,
    ephemeral: bool = True, backend: str | None = None, pure_reasoning: bool = False,
    fast: bool | None = None, prefer_pi: bool = False, pi_mode: str = "text", which_fn=None,
) -> list[str]:
    active = backend or detect_provider_backend()
    eff_model = (model or "").strip()
    chosen = eff_model if (eff_model and not _profile.is_unmapped_role(eff_model)) else _profile.profile_str("default_model", "").strip()
    if active == "claude":
        cmd = [*_profile.claude_executable(), "-p", "--output-format", "text", *(["--model", chosen] if chosen else [])]
        return [*cmd, "--tools", "" if pure_reasoning else "Read,Grep,Glob"] if sandbox == "read-only" else [*cmd, "--permission-mode", "acceptEdits"]
    if active != "openai-http" and bool(chosen) and is_disallowed_pi_gemini(chosen):
        raise PermissionError(f"OFFICIAL_PATH_ONLY: `{chosen}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
    if active != "openai-http" and bool(chosen) and (prefer_pi or not is_codex_model(chosen)) and has_pi_cli(which_fn=which_fn):
        pi_exe = [str((which_fn or shutil.which)("pi") or "pi")] if which_fn is not None else _profile.pi_executable()
        return build_pi_exec_cmd(pi_exe, model=chosen, sandbox=sandbox, pure_reasoning=pure_reasoning, mode=pi_mode, effort=effort)
    eff_fast = _profile.resolve_fast_option(fast)
    use_magpie = active == "magpie" and not (eff_fast is True and "/backend-api/codex" in str(_profile.load_codex_config().get("openai_base_url") or ""))
    cmd = [*_profile.codex_executable(), "exec", *(["--ephemeral"] if ephemeral else []), "--skip-git-repo-check", "-C", str(cwd), *codex_tier_flags(eff_fast)]
    if chosen:
        cmd += ["-m", strip_codex_model_prefix(chosen, keep_prefix=use_magpie)]
    if use_magpie:
        cmd += ["-c", 'model_provider="magpie"']
    elif custom_prov := _profile.profile_str("codex_model_provider", "").strip():
        cmd += ["-c", f'model_provider="{custom_prov}"']
    if effort:
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    if pure_reasoning and sandbox == "read-only":
        cmd += ["--disable", "shell_tool", "--disable", "apps"]
    return [*cmd, "-s", sandbox, "-o", str(out_file), "-"]


def _attach_exec_meta(proc: subprocess.CompletedProcess[str], *, requested_model: str, actual_model: str, attempts: int, backend: str) -> subprocess.CompletedProcess[str]:
    for k, v in (("requested_model", requested_model), ("actual_model", actual_model), ("attempts", attempts), ("backend", backend)):
        with contextlib.suppress(Exception):
            setattr(proc, k, v)
    return proc


def _extract_pi_json_reply(stdout_txt: str) -> tuple[str, dict[str, Any] | None]:
    texts, usage = [], None
    for ln in (stdout_txt or "").splitlines():
        if not (s := ln.strip()).startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "message_end" or not isinstance(msg := ev.get("message"), dict) or msg.get("role") != "assistant":
            continue
        if isinstance(msg.get("usage"), dict):
            usage = msg["usage"]
        content = msg.get("content")
        if isinstance(content, list):
            chunk = "".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
            if chunk.strip():
                texts.append(chunk)
        elif isinstance(content, str) and content.strip():
            texts.append(content)
    return (texts[-1].strip() if texts else ""), usage


def run_agent_exec(
    cmd: list[str], *, prompt: str, cwd: Path, model: str, effort: str = "", sandbox: str = "read-only",
    out_file: Path, timeout: float | int | None = DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = UNSET_IDLE_TIMEOUT,
    runner=None, backend: str | None = None, max_failovers: int = 2,
    on_spawn: Callable[[int], Any] | None = None, on_activity: Callable[[str], Any] | None = None, **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Execute a prepared CLI command or OpenAI HTTP fallback with activity-heartbeat watchdog & 429 failover."""
    eff_runner = subprocess.run if runner is None else runner
    active, req_model, prof = (backend or detect_provider_backend()), (model or "").strip(), _profile.load_profile()
    idle_explicit = idle_timeout is not UNSET_IDLE_TIMEOUT
    deadline = (time.monotonic() + float(timeout)) if (timeout is not None and float(timeout) > 0) else None
    has_pools = isinstance(prof.get("quota_pools"), dict) and bool(prof["quota_pools"])

    def _next_failover(cur_m: str, tried: set[str], err_s: str) -> str | None:
        if not _quota.is_rate_limit_error(err_s):
            return None
        if cur_m:
            _quota.record_rate_limit(cur_m, reason=err_s.strip()[:120])
        if not has_pools or (deadline is not None and (deadline - time.monotonic()) <= 0.1):
            return None
        nxt = _quota.select_model(f"auto:{infer_failover_tier(cur_m, sandbox, prof)}", exclude=tried, profile=prof, allow_network=False).get("selected")
        return nxt if (nxt and nxt.lower() not in tried) else None

    if active == "openai-http" and eff_runner is subprocess.run:
        cur_m, tried, attempts, actual_m, proc = req_model, ({req_model.lower()} if req_model else set()), 0, req_model, None
        for attempt in range(max(0, int(max_failovers)) + 1):
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0 and attempts > 0:
                    break
                http_to: float | None = max(0.05, rem)
            else:
                http_to = effective_idle_timeout(cur_m, idle_timeout, timeout, explicit=idle_explicit, effort=effort)
            attempts += 1
            proc = run_openai_http(prompt, model=cur_m, sandbox=sandbox, out_file=out_file, timeout=http_to)
            actual_m = str(getattr(proc, "actual_model", "") or cur_m)
            if actual_m:
                tried.add(actual_m.lower())
            if proc.returncode == 0 or attempt >= max_failovers:
                break
            nxt = _next_failover(actual_m or cur_m, tried, f"{getattr(proc, 'stderr', '') or ''}\n{getattr(proc, 'stdout', '') or ''}")
            if not nxt:
                break
            print(f"[quota-failover] {actual_m or cur_m or 'default'} -> {nxt} (rate limit/429)", file=sys.stderr)
            tried.add(nxt.lower())
            cur_m = nxt
            with contextlib.suppress(OSError):
                out_file.unlink(missing_ok=True)
        assert proc is not None
        return _attach_exec_meta(proc, requested_model=req_model, actual_model=actual_m, attempts=attempts, backend=active)

    call_kwargs = dict(run_kwargs)
    if cwd and Path(cwd).is_dir():
        call_kwargs.setdefault("cwd", str(cwd))
    cur_cmd, cur_model = list(cmd), req_model
    tried_cli = {cur_model.lower()} if cur_model else set()
    use_watchdog = eff_runner is REAL_SUBPROCESS_RUN
    attempts, last_m, proc_cli = 0, req_model, None

    for attempt in range(max(0, int(max_failovers)) + 1):
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0 and attempts > 0:
                break
            att_to: float | int | None = max(0.05, rem)
        else:
            att_to = timeout
        attempts += 1
        last_m = cur_model
        if use_watchdog:
            eff_idle = effective_idle_timeout(cur_model, idle_timeout, att_to, explicit=idle_explicit, effort=effort)
            proc_cli = run_subprocess_with_watchdog(
                cur_cmd, input_text=prompt, timeout=att_to, idle_timeout=eff_idle,
                heartbeat_files=(out_file,), on_spawn=on_spawn, on_activity=on_activity, **call_kwargs,
            )
        else:
            eff_to = None if (att_to is not None and float(att_to) <= 0) else att_to
            proc_cli = eff_runner(cur_cmd, input=prompt, timeout=eff_to, **call_kwargs)
        is_pi = is_pi_cmd(cur_cmd)
        if (active == "claude" or is_pi) and proc_cli.returncode == 0 and not out_file.is_file():
            stdout_txt = getattr(proc_cli, "stdout", None) or ""
            if is_pi and "--mode" in cur_cmd and "json" in cur_cmd:
                pi_txt, pi_usage = _extract_pi_json_reply(stdout_txt)
                if pi_usage:
                    setattr(proc_cli, "token_usage", pi_usage)
                stdout_txt = pi_txt or stdout_txt
            if stdout_txt:
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_text(stdout_txt, encoding="utf-8")
        if proc_cli.returncode == 0 or attempt >= max_failovers:
            break
        nxt = _next_failover(cur_model, tried_cli, f"{getattr(proc_cli, 'stderr', '') or ''}\n{getattr(proc_cli, 'stdout', '') or ''}")
        if not nxt:
            break
        print(f"[quota-failover] {cur_model or 'default'} -> {nxt} (rate limit/429)", file=sys.stderr)
        tried_cli.add(nxt.lower())
        prev_codex = is_codex_model(cur_model)
        cur_model = nxt
        if (use_watchdog or is_pi) and prev_codex != is_codex_model(nxt):
            cur_cmd = build_codex_exec_cmd(
                cwd=cwd, model=nxt, effort=effort, sandbox=sandbox, out_file=out_file,
                ephemeral=True, backend=active, pure_reasoning=("--no-tools" in cur_cmd),
            )
        else:
            cur_cmd = swap_cmd_model(cur_cmd, nxt)
        with contextlib.suppress(OSError):
            out_file.unlink(missing_ok=True)
    assert proc_cli is not None
    return _attach_exec_meta(proc_cli, requested_model=req_model, actual_model=last_m, attempts=attempts, backend=("pi" if is_pi_cmd(cur_cmd) else active))


def extract_json_payload(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    if not s:
        return None
    for cand in reversed([s, *[m.group(1) for m in _FENCED_JSON_RE.finditer(s)]]):
        with contextlib.suppress(ValueError):
            if isinstance(obj := json.loads(cand), dict):
                return obj
    lo, hi = s.find("{"), s.rfind("}")
    if lo >= 0 and hi > lo:
        with contextlib.suppress(ValueError):
            if isinstance(obj := json.loads(s[lo : hi + 1]), dict):
                return obj
    return None


def call_isolated_llm_json(
    prompt: str, *, cwd: Path, model: str, effort: str = "high", out_file: Path | None = None,
    timeout: int = DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = UNSET_IDLE_TIMEOUT, retries: int = 1,
    pure_reasoning: bool = False, runner=None, validator: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
) -> tuple[bool, dict[str, Any] | None, str, str, str]:
    """Run one isolated read-only LLM call expecting strict JSON with optional retry & schema validator."""
    eff_runner, backend = (subprocess.run if runner is None else runner), detect_provider_backend()
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}

    def _one_call(cur_prompt: str, target_out: Path) -> tuple[bool, str, str]:
        try:
            target_out.unlink(missing_ok=True)
        except OSError as exc:
            return False, f"cannot clear stale output file {target_out.name}: {exc}", model
        if backend == "openai-http" and (cwd / "pages").is_dir() and any((cwd / "pages").glob("page-*.png")):
            print("WARNING: openai-http backend is text-only; staged page PNGs were NOT visually inspected.", file=sys.stderr)
        cmd = build_codex_exec_cmd(cwd=cwd, model=model, effort=effort, sandbox="read-only", out_file=target_out, ephemeral=True, backend=backend, pure_reasoning=pure_reasoning)
        try:
            proc = run_agent_exec(
                cmd, prompt=cur_prompt, cwd=cwd, model=model, effort=effort, sandbox="read-only", out_file=target_out,
                timeout=timeout, idle_timeout=idle_timeout, runner=eff_runner, backend=backend,
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"{type(exc).__name__}: {exc}", model
        actual_m = str(getattr(proc, "actual_model", "") or model)
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400], actual_m
        return True, (target_out.read_text(encoding="utf-8-sig", errors="replace") if target_out.is_file() else (proc.stdout or "")), actual_m

    with (contextlib.nullcontext(out_file) if out_file is not None else isolated_temp_dir(prefix="rds_llm_json_")) as ctx_target:
        target_out = ctx_target if out_file is not None else (Path(ctx_target) / "reply.json")
        ok, raw, actual_m = _one_call(prompt, target_out)
        if not ok:
            return False, None, raw, actual_m, f"process_failed: {raw[:220]}"
        parsed = extract_json_payload(raw)
        if parsed is not None:
            if validator is None:
                return True, parsed, raw, actual_m, ""
            v_ok, v_err = validator(parsed)
            if v_ok:
                return True, parsed, raw, actual_m, ""
            err_hint = f"Schema validation error: {v_err}"
        else:
            err_hint = "Previous response was not valid STRICT JSON."

        last_raw, last_mdl = raw, actual_m
        for attempt in range(max(0, int(retries))):
            retry_p = (
                f"{err_hint} Re-emit ONLY one valid JSON object matching the requested schema "
                f"(escape LaTeX backslashes as \\\\, no prose outside JSON).\n\nPrevious output:\n{last_raw[:4000]}"
            )
            ok2, raw2, mdl2 = _one_call(retry_p, target_out)
            last_raw, last_mdl = (raw2 or last_raw), mdl2
            parsed2 = extract_json_payload(raw2) if ok2 else None
            if ok2 and parsed2 is not None:
                if validator is None:
                    return True, parsed2, raw2, mdl2, f"recovered_on_retry({attempt + 1})"
                v_ok2, v_err2 = validator(parsed2)
                if v_ok2:
                    return True, parsed2, raw2, mdl2, f"recovered_on_retry({attempt + 1})"
                err_hint = f"Schema validation error: {v_err2}"
        return False, None, last_raw, last_mdl, f"json_parse_failed(retried={max(0, int(retries))}): raw_len={len(raw)} head={raw[:160]!r}"


def _sanitize_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in list(raw.items())[:24]:
        if not (key := str(k).strip()[:64]):
            continue
        if isinstance(v, bool) or (isinstance(v, (int, float)) and math.isfinite(float(v))):
            clean[key] = v
        elif isinstance(v, str):
            clean[key] = v.strip()[:120]
    return clean


def run_local_verifier(cmd: str, cwd: Path, *, timeout_sec: int = 120) -> dict[str, Any]:
    cmd_s = (cmd or "").strip()
    if not cmd_s:
        return {"status": "skipped", "returncode": None, "metrics": {}, "stderr_tail": "", "stdout_tail": ""}
    if os.name == "nt":
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        proc_cmd: list[str] | str = f'"{comspec}" /d /s /c "{cmd_s}"'
        extra: dict[str, Any] = {"creationflags": _fs.WIN_NO_WINDOW | _WIN_NEW_GROUP}
    else:
        proc_cmd, extra = ["/bin/sh", "-c", cmd_s], {"start_new_session": True}
    try:
        proc = subprocess.Popen(
            proc_cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, shell=False, **extra,
        )
    except OSError as exc:
        return {"status": "failed", "returncode": 127, "metrics": {}, "error": type(exc).__name__, "stderr_tail": str(exc)[:400], "stdout_tail": ""}
    try:
        stdout, stderr = proc.communicate(timeout=max(1, int(timeout_sec)))
    except subprocess.TimeoutExpired:
        _fs.kill_pid_tree(int(proc.pid), sigkill_only=False, wait_sigterm=0.2, timeout=10.0)
        with contextlib.suppress(Exception):
            proc.communicate(timeout=3)
        return {"status": "failed", "returncode": 124, "metrics": {}, "error": "VERIFIER_TIMEOUT", "stderr_tail": "VERIFIER_TIMEOUT", "stdout_tail": ""}

    metrics: dict[str, Any] = {}
    for line in reversed((stdout or "").splitlines()):
        if not (s := line.strip()):
            continue
        if s.startswith("{") and s.endswith("}"):
            with contextlib.suppress(ValueError):
                if isinstance(obj := json.loads(s), dict):
                    metrics = _sanitize_metrics(obj.get("metrics") if isinstance(obj.get("metrics"), dict) else obj)
        break
    return {
        "status": "passed" if proc.returncode == 0 else "failed", "returncode": int(proc.returncode),
        "metrics": metrics, "stderr_tail": (stderr or "").strip()[-1600:], "stdout_tail": (stdout or "").strip()[-1200:],
    }
