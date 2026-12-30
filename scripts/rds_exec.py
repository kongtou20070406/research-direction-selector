"""Subprocess streaming idle/stall watchdog, Windows-safe isolated temp dirs, and OpenAI HTTP execution."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import rds_fs_util  # noqa: E402

DEFAULT_EXEC_TIMEOUT = 0
DEFAULT_IDLE_TIMEOUT = 300
REASONING_IDLE_TIMEOUT = 900
UNSET_IDLE_TIMEOUT = object()
_REASONING_MODEL_TOKENS = ("astra", "step-5", "reasoner", "thinking", "deep-think", "opus", "/o1", "/o3", "/o4", "-o1", "-o3", "-o4", "-r1", "/r1")
_HIGH_EFFORT_LEVELS = frozenset({"high", "xhigh"})
REAL_SUBPROCESS_RUN = subprocess.run


def is_deep_reasoning_model(model: str) -> bool:
    ml = (model or "").strip().lower()
    if not ml:
        return False
    if ml in ("o1", "o3", "o4", "o3-mini", "o4-mini", "r1"):
        return True
    return any(tok in ml for tok in _REASONING_MODEL_TOKENS)


def effective_idle_timeout(
    model: str,
    idle_timeout: Any,
    timeout: float | int | None,
    *,
    explicit: bool = False,
    effort: str = "",
) -> float | None:
    """Resolve streaming silence cap independently of wall-clock `timeout=0` (only explicit idle<=0 disables)."""
    is_unset = idle_timeout is UNSET_IDLE_TIMEOUT
    if not is_unset and (idle_timeout is None or float(idle_timeout) <= 0):
        return None
    idle_val = float(DEFAULT_IDLE_TIMEOUT) if is_unset else float(idle_timeout)
    if explicit and not is_unset:
        return idle_val
    if not is_unset and idle_val != float(DEFAULT_IDLE_TIMEOUT):
        return idle_val
    high_effort = str(effort or "").strip().lower() in _HIGH_EFFORT_LEVELS
    if is_deep_reasoning_model(model) or high_effort:
        wall_val = float(timeout) if (timeout is not None and float(timeout) > 0) else 0.0
        return max(float(REASONING_IDLE_TIMEOUT), wall_val) if wall_val > 0 else float(REASONING_IDLE_TIMEOUT)
    return idle_val


class IdleTimeoutExpired(subprocess.TimeoutExpired):
    """Raised when a subprocess produces no stdout/stderr/heartbeat activity for `idle_timeout` seconds."""

    def __init__(self, cmd: Any, idle_timeout: float, *, elapsed: float = 0.0, output: Any = None, stderr: Any = None):
        super().__init__(cmd, idle_timeout, output=output, stderr=stderr)
        self.idle_timeout = float(idle_timeout)
        self.elapsed = float(elapsed)

    def __str__(self) -> str:
        return f"Command {self.cmd!r} stalled with no output for {self.idle_timeout:g}s (elapsed {self.elapsed:.1f}s)"


def rmtree_quiet(path: Path) -> None:
    def _chmod_remove(p: str) -> None:
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            if os.path.isdir(p) and not os.path.islink(p):
                os.rmdir(p)
            else:
                os.unlink(p)
        except OSError:
            pass

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=lambda _f, p, _e: _chmod_remove(p))
        else:
            shutil.rmtree(path, onerror=lambda _f, p, _e: _chmod_remove(p))
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def make_isolated_dir(prefix: str = "rds_iso_", *, base_dir: Path | None = None) -> Path:
    """Create a unique isolated directory readable by Windows Codex read-only sandboxes."""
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
    """Context manager around `make_isolated_dir` with Windows read-only-safe cleanup."""
    d = make_isolated_dir(prefix, base_dir=base_dir)
    try:
        yield d
    finally:
        rmtree_quiet(d)


def kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    rds_fs_util.kill_pid_tree(int(proc.pid), sigkill_only=True, timeout=5.0)
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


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
    cmd: list[str],
    *,
    input_text: str = "",
    timeout: float | int | None = DEFAULT_EXEC_TIMEOUT,
    idle_timeout: float | int | None = DEFAULT_IDLE_TIMEOUT,
    heartbeat_files: tuple[Path, ...] = (),
    poll_interval: float = 0.1,
    use_stdin: bool = True,
    on_spawn: Callable[[int], Any] | None = None,
    on_activity: Callable[[str], Any] | None = None,
    activity_interval: float = 2.0,
    **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Run a CLI subprocess with streaming stdout/stderr drain and an idle/stall watchdog."""
    encoding = str(run_kwargs.pop("encoding", None) or "utf-8")
    errors = str(run_kwargs.pop("errors", None) or "replace")
    for drop_k in ("capture_output", "text", "universal_newlines", "check"):
        run_kwargs.pop(drop_k, None)

    if os.name != "nt":
        run_kwargs.setdefault("start_new_session", True)
    proc = subprocess.Popen(
        cmd,
        stdin=(subprocess.PIPE if use_stdin else subprocess.DEVNULL),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **run_kwargs,
    )
    if on_spawn is not None and proc.pid:
        try:
            on_spawn(int(proc.pid))
        except Exception:
            pass
    start = time.monotonic()
    last_act = [start]
    last_cb = [-1e9]
    min_cb_gap = max(0.0, float(activity_interval))
    lock = threading.Lock()
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _touch() -> None:
        with lock:
            last_act[0] = time.monotonic()

    def _extract_last_line(chunk: bytes) -> str:
        txt = chunk.decode(encoding, errors=errors)
        for ln in reversed(txt.splitlines()):
            s = " ".join(ln.split()).strip()
            if s:
                return s[:160]
        return ""

    def _notify_activity(line: str) -> None:
        if on_activity is None:
            return
        now_m = time.monotonic()
        with lock:
            if (now_m - last_cb[0]) < min_cb_gap:
                return
            last_cb[0] = now_m
        try:
            on_activity(line)
        except Exception:
            pass

    def _writer() -> None:
        assert proc.stdin is not None
        try:
            if input_text:
                proc.stdin.write(input_text.encode(encoding, errors=errors))
            proc.stdin.close()
        except OSError:
            pass

    def _reader(stream: Any, bucket: list[bytes]) -> None:
        read_fn = getattr(stream, "read1", stream.read)
        try:
            while True:
                chunk = read_fn(4096)
                if not chunk:
                    break
                bucket.append(chunk)
                _touch()
                if on_activity is not None:
                    _notify_activity(_extract_last_line(chunk))
        except OSError:
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    t_in = threading.Thread(target=_writer, daemon=True) if use_stdin else None
    t_out = threading.Thread(target=_reader, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, err_chunks), daemon=True)
    if t_in is not None:
        t_in.start()
    t_out.start()
    t_err.start()

    hb_paths = tuple(Path(p) for p in heartbeat_files if p is not None)
    prev_hb = _heartbeat_snapshot(hb_paths) if hb_paths else ()
    wall_cap = float(timeout) if (timeout is not None and float(timeout) > 0) else None
    idle_cap = float(idle_timeout) if (idle_timeout is not None and float(idle_timeout) > 0) else None
    sleep_s = max(0.01, min(float(poll_interval), 0.25))

    try:
        while proc.poll() is None:
            time.sleep(sleep_s)
            now = time.monotonic()
            if hb_paths:
                cur_hb = _heartbeat_snapshot(hb_paths)
                if cur_hb != prev_hb:
                    prev_hb = cur_hb
                    _touch()
                    _notify_activity("")
            with lock:
                silent_for = now - last_act[0]
            if idle_cap is not None and silent_for >= idle_cap:
                kill_process_tree(proc)
                t_out.join(timeout=1.0)
                t_err.join(timeout=1.0)
                raise IdleTimeoutExpired(
                    cmd,
                    idle_cap,
                    elapsed=now - start,
                    output=b"".join(out_chunks).decode(encoding, errors=errors),
                    stderr=b"".join(err_chunks).decode(encoding, errors=errors),
                )
            if wall_cap is not None and (now - start) >= wall_cap:
                kill_process_tree(proc)
                t_out.join(timeout=1.0)
                t_err.join(timeout=1.0)
                raise subprocess.TimeoutExpired(
                    cmd,
                    wall_cap,
                    output=b"".join(out_chunks).decode(encoding, errors=errors),
                    stderr=b"".join(err_chunks).decode(encoding, errors=errors),
                )
    finally:
        if proc.poll() is None:
            kill_process_tree(proc)
        if t_in is not None:
            t_in.join(timeout=1.0)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    return subprocess.CompletedProcess(
        cmd,
        proc.returncode,
        stdout=b"".join(out_chunks).decode(encoding, errors=errors),
        stderr=b"".join(err_chunks).decode(encoding, errors=errors),
    )


def run_openai_http(
    prompt: str,
    *,
    model: str,
    sandbox: str,
    out_file: Path,
    timeout: float | int | None,
    credentials_fn: Callable[[], tuple[str, str, str]],
    unmapped_fn: Callable[[str], bool],
) -> subprocess.CompletedProcess[str]:
    if sandbox != "read-only":
        return subprocess.CompletedProcess(
            ["openai-http"], 2, stdout="",
            stderr="openai-http backend supports read-only review/audit tasks only; install `codex` or `claude` CLI for workspace-write tasks.",
        )
    api_key, base_url, default_model = credentials_fn()
    if not api_key:
        return subprocess.CompletedProcess(
            ["openai-http"], 2, stdout="",
            stderr="OPENAI_API_KEY is not set (configure OPENAI_API_KEY, ~/.env, or install `codex` / `claude` CLI).",
        )
    chosen = (model or "").strip()
    if not chosen or unmapped_fn(chosen):
        chosen = default_model
    import urllib.error
    import urllib.request

    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps({"model": chosen, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
    eff_timeout = float(timeout) if (timeout is not None and float(timeout) > 0) else None
    try:
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        choices = parsed.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        content = str(content)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(content, encoding="utf-8")
        has_visual_ref = (
            "page-01.png" in prompt
            or "Rendered manuscript page" in prompt
            or "Rendered Page 1-2" in prompt
        )
        vis_warn = (
            "WARNING: openai-http backend is text-only; staged page PNGs were NOT visually inspected.\n"
            if has_visual_ref
            else ""
        )
        proc = subprocess.CompletedProcess(["openai-http", chosen], 0, stdout=content, stderr=vis_warn)
        setattr(proc, "actual_model", chosen)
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


_NON_CODEX_BARE_PREFIXES = (
    "step-", "grok-", "kimi-", "glm-", "deepseek-", "claude-", "gemini-",
    "qwen", "minimax", "composer-", "mimo-", "hy4", "llama", "mistral",
)


def is_codex_model(model: str, *, unmapped_fn: Callable[[str], bool] | None = None) -> bool:
    """Return True when `model` belongs to the OpenAI/Codex family (only these run on `codex`)."""
    raw = (model or "").strip().lower()
    if not raw or (unmapped_fn is not None and unmapped_fn(model)):
        return True
    if "/" in raw:
        return raw.split("/", 1)[0] in ("codex", "openai", "chatgpt")
    tail = raw.split(":", 1)[0]
    if tail.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return True
    return not tail.startswith(_NON_CODEX_BARE_PREFIXES)


def has_pi_cli(*, which_fn=None) -> bool:
    """Detect local `pi` CLI while keeping pytest isolated unless `which_fn` or `RDS_PI_BIN` is set."""
    explicit = os.environ.get("RDS_PI_BIN", "").strip()
    if explicit:
        return Path(explicit).is_file() or bool((which_fn or shutil.which)(explicit))
    if which_fn is not None:
        return bool(which_fn("pi"))
    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        return False
    return bool(shutil.which("pi"))


def is_pi_cmd(cmd: list[str] | tuple[str, ...]) -> bool:
    head = " ".join(str(x).lower() for x in cmd[:3])
    if "pi-coding-agent" in head:
        return True
    if cmd and Path(str(cmd[0])).stem.lower() == "pi":
        return True
    return "--mode" in cmd and "text" in cmd and ("--tools" in cmd or "--no-tools" in cmd)


def build_pi_exec_cmd(
    pi_exe: list[str], *, model: str, sandbox: str = "read-only", pure_reasoning: bool = False
) -> list[str]:
    cmd = [*pi_exe, "-p", "--mode", "text", "--no-extensions", "--no-session", "--model", model]
    if pure_reasoning and sandbox == "read-only":
        return [*cmd, "--no-tools"]
    if sandbox == "read-only":
        return [*cmd, "--tools", "read,bash,grep,find,ls"]
    return [*cmd, "--tools", "read,edit,write,bash,grep,find,ls"]


def swap_cmd_model(cmd: list[str], new_model: str) -> list[str]:
    out = list(cmd)
    for flag in ("-m", "--model"):
        if flag in out:
            idx = out.index(flag)
            if idx + 1 < len(out):
                out[idx + 1] = new_model
                return out
    if any("claude" in str(tok).lower() for tok in out[:2]):
        return [*out, "--model", new_model]
    if out and out[-1] == "-":
        return [*out[:-1], "-m", new_model, "-"]
    return [*out, "-m", new_model]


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
    if fast is False:
        return ["--disable", "fast_mode", "-c", 'service_tier="default"']
    return []


def strip_codex_model_prefix(model: str, *, keep_prefix: bool = False) -> str:
    s = (model or "").strip()
    if keep_prefix:
        return s
    return s.split("/", 1)[1] if s.lower().startswith(("codex/", "openai/")) and "/" in s else s
