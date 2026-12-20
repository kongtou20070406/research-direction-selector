"""Pluggable multi-harness CLI driver for RDS Swarm (`pi`, `codex`, `claude`, `gemini`; 0-token, stdlib-only).

Unified 5 primitives:
- `probe_harnesses()`  : detect installed CLIs, Windows `.cmd` unwrap, version & probe latency
- `spawn(...)`         : launch isolated worker turn with native session persistence & fallback
- `resume(...)`        : wake a suspended coroutine in-place via native harness session ID
- `cancel(...)`        : terminate child process tree + supervisor cleanly
- `parse_stream(...)`  : extract normalized text, JSON, session_id, token_usage, and tool_calls
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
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

import rds_profile  # noqa: E402
import rds_swarm_runtime as rt  # noqa: E402

SUPPORTED_HARNESSES: tuple[str, ...] = ("pi", "codex", "claude", "gemini")
VALID_HARNESS_OPTS: tuple[str, ...] = ("auto", *SUPPORTED_HARNESSES)

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_LARGE_PROMPT_BYTES = 8_000
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_WIN_RESERVED_STEMS = frozenset(["con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))])
_CODE_ROLE_RE = re.compile(r"(?:^|[-_\s])(code|coder|impl|eng|ablat|test|fix|build|patch|kernel)", re.I)
_REVIEW_ROLE_RE = re.compile(r"(?:^|[-_\s])(arch|review|audit|redteam|critic|refactor|proof|design|verify|advisor)", re.I)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)

_ROLE_AFFINITY: dict[str, list[str]] = {
    "pi": ["research", "probe", "compare", "map", "general"],
    "codex": ["coding", "implementation", "ablation", "tests", "fix"],
    "claude": ["architecture", "review", "audit", "refactor", "proof"],
    "gemini": ["research", "long-context", "probe", "compare"],
}
_HARNESS_PROVIDER_MAP: dict[str, tuple[str, ...]] = {
    "codex": ("openai", "codex", "chatgpt", "magpie"),
    "claude": ("anthropic", "claude"),
    "gemini": ("google", "gemini"),
    "pi": ("stepfun", "stepthesis", "pi"),
}


def _quota_router_mod():
    try:
        import quota_router  # noqa: E402

        return quota_router
    except Exception:
        return None


def validate_session_id(session_id: str | None) -> str | None:
    """Validate an external harness session ID as a single safe basename (rejects paths, flags, device names)."""
    raw = (session_id or "").strip()
    if (
        not raw
        or raw.startswith("-")
        or raw in {".", ".."}
        or "/" in raw
        or "\\" in raw
        or ".." in raw
        or Path(raw).name != raw
        or raw.split(".", 1)[0].lower() in _WIN_RESERVED_STEMS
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


def gemini_executable(*, which_fn=None) -> list[str]:
    """Resolve the `gemini` CLI executable (unwrapping Windows `.cmd` shims to `[node, entry]` when present)."""
    explicit = os.environ.get("RDS_GEMINI_BIN", "").strip()
    if explicit:
        return [explicit]
    wfn = which_fn or shutil.which
    exe = wfn("gemini") or "gemini"
    if os.name == "nt" and Path(exe).suffix.lower() in {"", ".cmd", ".bat"}:
        base = Path(exe).parent
        for rel in (
            "node_modules/@google/gemini-cli/dist/index.js",
            "node_modules/@google/gemini-cli/bundle/gemini.js",
        ):
            entry = base / rel
            if entry.is_file():
                node = wfn("node") or "node"
                return [node, str(entry)]
    return [exe]


def harness_executable(harness: str, *, which_fn=None) -> list[str]:
    """Resolve normalized argv prefix for a supported harness."""
    h = (harness or "").strip().lower()
    if h == "pi":
        if which_fn is not None:
            explicit = os.environ.get("RDS_PI_BIN", "").strip()
            return [explicit] if explicit else [which_fn("pi") or "pi"]
        return rds_profile.pi_executable()
    if h == "codex":
        explicit = os.environ.get("RDS_CODEX_BIN", "").strip()
        if explicit:
            return [explicit]
        if which_fn is not None:
            return [which_fn("codex") or "codex"]
        return rds_profile.codex_executable()
    if h == "claude":
        explicit = os.environ.get("RDS_CLAUDE_BIN", "").strip()
        if explicit:
            return [explicit]
        if which_fn is not None:
            return [which_fn("claude") or "claude"]
        return rds_profile.claude_executable()
    if h == "gemini":
        return gemini_executable(which_fn=which_fn)
    raise ValueError(f"unsupported harness: {harness}")


def _binary_present(harness: str, *, which_fn=None) -> str | None:
    env_map = {"pi": "RDS_PI_BIN", "codex": "RDS_CODEX_BIN", "claude": "RDS_CLAUDE_BIN", "gemini": "RDS_GEMINI_BIN"}
    explicit = os.environ.get(env_map[harness], "").strip()
    if explicit:
        return explicit if Path(explicit).is_file() or (which_fn or shutil.which)(explicit) else None
    return (which_fn or shutil.which)(harness)


def probe_harnesses(
    *,
    include_version: bool = True,
    timeout: float = 4.0,
    which_fn=None,
    runner=None,
) -> dict[str, Any]:
    """Probe local availability, resolved executable, version, and probe latency for all supported harnesses."""
    t_all = time.perf_counter()
    harnesses: dict[str, dict[str, Any]] = {}
    win_kw = {"creationflags": _WIN_NO_WINDOW} if os.name == "nt" else {}
    for h in SUPPORTED_HARNESSES:
        t0 = time.perf_counter()
        found = _binary_present(h, which_fn=which_fn)
        exe = harness_executable(h, which_fn=which_fn) if found else []
        version = ""
        err: str | None = None
        available = bool(found)
        if available and include_version:
            cmd = [*exe, "--version"]
            try:
                if runner is not None:
                    proc = runner(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
                else:
                    proc = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout,
                        stdin=subprocess.DEVNULL,
                        shell=False,
                        check=False,
                        **win_kw,
                    )
                out_txt = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
                lines = [ln.strip() for ln in out_txt.splitlines() if ln.strip()]
                version = lines[0][:120] if lines else ""
                if proc.returncode != 0 and not version:
                    err = f"version_rc={proc.returncode}"
            except (OSError, subprocess.TimeoutExpired) as exc:
                err = f"{type(exc).__name__}"
                if isinstance(exc, FileNotFoundError):
                    available = False
        harnesses[h] = {
            "available": available,
            "path": found,
            "executable": exe,
            "version": version,
            "probe_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "supports_resume": True,
            "supports_stream_json": True,
            "role_affinity": list(_ROLE_AFFINITY[h]),
            "error": err,
        }
    avail_list = [h for h in SUPPORTED_HARNESSES if harnesses[h]["available"]]
    rec_by_role = {
        "coding": select_harness("auto", role="coder", write_enabled=True, available=harnesses)["harness"],
        "review": select_harness("auto", role="reviewer", write_enabled=False, available=harnesses)["harness"],
        "research": select_harness("auto", role="researcher", write_enabled=False, available=harnesses)["harness"],
    }
    return {
        "ok": True,
        "harnesses": harnesses,
        "available_harnesses": avail_list,
        "recommended_by_role": rec_by_role,
        "total_probe_ms": round((time.perf_counter() - t_all) * 1000.0, 1),
    }


def _model_preferred_harness(model: str) -> str | None:
    bare = (model or "").strip().lower()
    if not bare:
        return None
    tail = bare.split("/")[-1].split(":")[0]
    if tail.startswith("claude-"):
        return "claude"
    if tail.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return "codex"
    if tail.startswith("gemini-"):
        return "gemini"
    if bare.startswith("stepthesis/") or tail.startswith("step-"):
        return "pi"
    return None


def _default_model_for_harness(harness: str, *, write_enabled: bool = False) -> str:
    if harness == "pi":
        return rt.resolve_swarm_model("")
    if harness == "codex":
        cand = rds_profile.role_model("engineering-worker" if write_enabled else "independent-reviewer")
        if cand and not rds_profile.is_unmapped_role(cand) and _model_preferred_harness(cand) in (None, "codex"):
            return cand
        return ""
    if harness == "claude":
        cand = rds_profile.role_model("editorial-reviewer")
        if cand and not rds_profile.is_unmapped_role(cand) and _model_preferred_harness(cand) == "claude":
            return cand
        return ""
    return ""


def _harness_quota_penalty(harness: str, *, cooldowns: dict[str, Any], providers: dict[str, Any]) -> int:
    """Return 0 (healthy), 1 (conserve), or 2 (cooldown/exhausted) for quota-aware ordering."""
    aliases = _HARNESS_PROVIDER_MAP.get(harness, (harness,))
    for key in cooldowns:
        lk = str(key).lower()
        if any(a in lk for a in aliases):
            return 2
    for prov_name, pinfo in providers.items():
        lp = str(prov_name).lower()
        if any(a in lp for a in aliases) and isinstance(pinfo, dict):
            st = str(pinfo.get("status") or "").lower()
            if st in ("exhausted", "blocked", "rate_limited"):
                return 2
            if st in ("conserve", "warning", "low"):
                return 1
    return 0


def select_harness(
    requested: str = "auto",
    *,
    role: str = "",
    write_enabled: bool = False,
    model: str = "",
    available: dict[str, dict[str, Any]] | None = None,
    profile: dict[str, Any] | None = None,
    allow_network: bool = False,
    which_fn=None,
) -> dict[str, Any]:
    """Select harness + model + ordered fallback chain based on role affinity, CLI availability, and quota headroom."""
    req = (requested or "auto").strip().lower()
    if req not in VALID_HARNESS_OPTS:
        raise ValueError(f"harness must be one of {', '.join(VALID_HARNESS_OPTS)}")
    explicit_model = (model or "").strip()
    if req != "auto":
        eff_model = explicit_model or _default_model_for_harness(req, write_enabled=write_enabled)
        return {"harness": req, "model": eff_model, "fallback_chain": [], "reason": f"explicit:{req}"}

    role_s = (role or "").strip()
    if write_enabled or _CODE_ROLE_RE.search(role_s):
        base_order = ["codex", "claude", "pi", "gemini"]
        bucket = "coding"
    elif _REVIEW_ROLE_RE.search(role_s):
        base_order = ["claude", "codex", "pi", "gemini"]
        bucket = "review"
    else:
        base_order = ["pi", "gemini", "codex", "claude"]
        bucket = "research"

    model_hint = _model_preferred_harness(explicit_model)
    if model_hint and model_hint in base_order:
        base_order = [model_hint, *[h for h in base_order if h != model_hint]]

    probe_map = available if isinstance(available, dict) else probe_harnesses(include_version=False, which_fn=which_fn)["harnesses"]
    installed = [h for h in base_order if isinstance(probe_map.get(h), dict) and probe_map[h].get("available")]
    candidates = installed if installed else list(base_order)

    qr = _quota_router_mod()
    cooldowns: dict[str, Any] = {}
    providers: dict[str, Any] = {}
    if qr is not None:
        try:
            cooldowns = qr.load_cooldowns() or {}
        except Exception:
            cooldowns = {}
        try:
            prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
            if isinstance(prof.get("quota_pools"), dict) and prof["quota_pools"]:
                quotas, _ = qr.fetch_gateway_state(allow_network=allow_network, fresh_only=True)
                providers = qr.summarize_providers(quotas) or {}
        except Exception:
            providers = {}

    ranked = sorted(
        enumerate(candidates),
        key=lambda pair: (_harness_quota_penalty(pair[1], cooldowns=cooldowns, providers=providers), pair[0]),
    )
    ordered = [h for _, h in ranked]
    chosen = ordered[0]
    eff_model = explicit_model if (explicit_model and _model_preferred_harness(explicit_model) in (None, chosen)) else _default_model_for_harness(chosen, write_enabled=write_enabled)
    reason = f"auto:{bucket}" + (f"+model:{model_hint}" if model_hint else "") + ("" if installed else "+no_cli_probed")
    return {"harness": chosen, "model": eff_model, "fallback_chain": ordered[1:], "reason": reason}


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
                tool_calls.append({"name": str(ev.get("tool_name") or ev.get("name") or ""), "args": ev.get("parameters") or ev.get("args")})
            elif etype == "message" and ev.get("role") in ("assistant", "model"):
                c = ev.get("content")
                if isinstance(c, str) and c.strip():
                    texts.append(c)
            elif etype == "result" or (not etype and isinstance(ev.get("response"), str)):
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

        # Default / pi JSONL events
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

    final_text = texts[-1].strip() if texts else raw_s
    return {
        "text": final_text,
        "json": extract_json(final_text),
        "session_id": session_id,
        "token_usage": usage,
        "tool_calls": tool_calls[:64],
    }


def _codex_provider_flags() -> list[str]:
    active = rds_profile.detect_provider_backend()
    if active == "magpie":
        return ["-c", 'model_provider="magpie"']
    custom = rds_profile.profile_str("codex_model_provider", "").strip()
    return ["-c", f'model_provider="{custom}"'] if custom else []


def build_spawn_cmd(
    harness: str,
    prompt: str,
    *,
    cwd: Path,
    model: str = "",
    tools: str = rt.READONLY_TOOLS,
    write_enabled: bool = False,
    session_dir: Path | None = None,
    session_id: str = "",
    system_prompt: str = "",
    which_fn=None,
) -> tuple[list[str], bool, str | None]:
    """Build headless spawn argv for a harness. Returns `(argv, use_stdin, preallocated_session_id)`."""
    h = (harness or "pi").strip().lower()
    exe = harness_executable(h, which_fn=which_fn)
    eff_model = (model or "").strip()
    if eff_model and rds_profile.is_unmapped_role(eff_model):
        eff_model = ""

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
        sandbox = "workspace-write" if write_enabled else "read-only"
        cmd = [*exe, "exec", "--json", "--skip-git-repo-check", "-C", str(cwd), "-s", sandbox]
        if eff_model:
            cmd.extend(["-m", eff_model])
        cmd.extend(_codex_provider_flags())
        cmd.append("-")
        return cmd, True, None

    if h == "claude":
        cmd = [*exe, "-p", "--output-format", "stream-json", "--verbose"]
        if eff_model:
            cmd.extend(["--model", eff_model])
        if write_enabled:
            cmd.extend(["--permission-mode", "acceptEdits"])
        else:
            cmd.extend(["--tools", "Read,Grep,Glob"])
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
    harness: str,
    session_id: str,
    prompt: str,
    *,
    cwd: Path,
    model: str = "",
    tools: str = rt.READONLY_TOOLS,
    write_enabled: bool = False,
    session_dir: Path | None = None,
    which_fn=None,
) -> tuple[list[str], bool]:
    """Build headless native-session resume argv for a harness. Returns `(argv, use_stdin)`."""
    del cwd
    h = (harness or "pi").strip().lower()
    sid = validate_session_id(session_id)
    if not sid:
        raise ValueError("valid non-empty session_id is required for resume")
    exe = harness_executable(h, which_fn=which_fn)
    eff_model = (model or "").strip()
    if eff_model and rds_profile.is_unmapped_role(eff_model):
        eff_model = ""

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
        cmd = [*exe, "exec", "resume", "--json", "--skip-git-repo-check"]
        if eff_model:
            cmd.extend(["-m", eff_model])
        cmd.extend(_codex_provider_flags())
        cmd.extend([sid, "-"])
        return cmd, True

    if h == "claude":
        cmd = [*exe, "-p", "--output-format", "stream-json", "--verbose", "--resume", sid]
        if eff_model:
            cmd.extend(["--model", eff_model])
        if write_enabled:
            cmd.extend(["--permission-mode", "acceptEdits"])
        else:
            cmd.extend(["--tools", "Read,Grep,Glob"])
        return cmd, True

    if h == "gemini":
        cmd = [*exe, "-p", "", "--output-format", "stream-json", "--resume", sid]
        if eff_model:
            cmd.extend(["--model", eff_model])
        if write_enabled:
            cmd.append("--yolo")
        return cmd, True

    raise ValueError(f"unsupported harness: {harness}")


def _exec_cmd(
    cmd: list[str],
    *,
    harness: str,
    prompt: str,
    use_stdin: bool,
    cwd: Path,
    model: str,
    role: str,
    timeout: int,
    fallback_sid: str | None = None,
    on_spawn=None,
    runner=None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    win_kw = {"creationflags": _WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        if runner is not None:
            kw = dict(cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, **win_kw)
            proc = runner(cmd, input=prompt, **kw) if use_stdin else runner(cmd, stdin=subprocess.DEVNULL, **kw)
            stdout, stderr, rc = proc.stdout or "", proc.stderr or "", proc.returncode
        else:
            popen_kw: dict[str, Any] = dict(
                cwd=str(cwd),
                stdin=subprocess.PIPE if use_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=env,
                **win_kw,
            )
            if os.name != "nt":
                popen_kw["start_new_session"] = True
            p = subprocess.Popen(cmd, **popen_kw)
            if on_spawn is not None and p.pid:
                try:
                    on_spawn(int(p.pid))
                except Exception:
                    pass
            try:
                stdout, stderr = p.communicate(input=prompt if use_stdin else None, timeout=timeout)
            except subprocess.TimeoutExpired:
                rt.kill_process_tree(p.pid, None)
                try:
                    p.communicate(timeout=5)
                except Exception:
                    pass
                return {
                    "ok": False, "harness": harness, "role": role, "model": model, "returncode": 124,
                    "elapsed_sec": round(time.perf_counter() - t0, 2), "text": "", "json": None,
                    "session_id": fallback_sid, "token_usage": {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "total_tokens": 0},
                    "tokens_used": 0, "tool_calls": [], "stderr": "", "error": f"TimeoutExpired: exceeded {timeout}s",
                }
            rc = p.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "ok": False, "harness": harness, "role": role, "model": model, "returncode": None,
            "elapsed_sec": round(time.perf_counter() - t0, 2), "text": "", "json": None,
            "session_id": fallback_sid, "token_usage": {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "total_tokens": 0},
            "tokens_used": 0, "tool_calls": [], "stderr": "", "error": f"{type(exc).__name__}: {exc}",
        }

    parsed = parse_stream(harness, stdout)
    eff_sid = parsed["session_id"] or fallback_sid
    ok = rc == 0 and bool(parsed["text"])
    err_msg = None if ok else ((stderr or "").strip()[:240] or f"rc={rc}")
    return {
        "ok": ok,
        "harness": harness,
        "role": role,
        "model": model,
        "returncode": rc,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "text": parsed["text"],
        "json": parsed["json"],
        "session_id": eff_sid,
        "token_usage": parsed["token_usage"],
        "tokens_used": int(parsed["token_usage"]["total_tokens"]),
        "tool_calls": parsed["tool_calls"],
        "stderr": (stderr or "").strip()[:400],
        "error": err_msg,
    }


def spawn(
    harness: str,
    prompt: str,
    *,
    cwd: Path,
    model: str = "",
    tools: str = rt.READONLY_TOOLS,
    write_enabled: bool = False,
    timeout: int = 300,
    session_dir: Path | None = None,
    session_id: str = "",
    role: str = "worker",
    system_prompt: str = "",
    on_spawn=None,
    runner=None,
    fallback_harnesses: tuple[str, ...] | list[str] = (),
    which_fn=None,
) -> dict[str, Any]:
    """Spawn a worker turn on `harness`, falling back across `fallback_harnesses` on missing CLI or 429 rate-limit."""
    chain = [harness, *[h for h in fallback_harnesses if h != harness and h in SUPPORTED_HARNESSES]]
    attempts: list[dict[str, Any]] = []
    acc_usage = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "total_tokens": 0}
    qr = _quota_router_mod()
    last: dict[str, Any] | None = None
    for idx, h in enumerate(chain):
        h_sdir = (Path(session_dir) / h) if session_dir is not None else None
        if h_sdir is not None and h == "pi":
            h_sdir.mkdir(parents=True, exist_ok=True)
        h_model = model if idx == 0 else _default_model_for_harness(h, write_enabled=write_enabled)
        cmd, use_stdin, alloc_sid = build_spawn_cmd(
            h, prompt, cwd=cwd, model=h_model, tools=tools, write_enabled=write_enabled,
            session_dir=h_sdir, session_id=session_id if idx == 0 else "", system_prompt=system_prompt, which_fn=which_fn,
        )
        res = _exec_cmd(
            cmd, harness=h, prompt=prompt, use_stdin=use_stdin, cwd=cwd, model=h_model, role=role,
            timeout=timeout, fallback_sid=alloc_sid, on_spawn=on_spawn, runner=runner,
        )
        u = res.get("token_usage") or {}
        for k in acc_usage:
            acc_usage[k] += _int_or_zero(u.get(k))
        attempts.append({
            "harness": h, "ok": res["ok"], "returncode": res["returncode"],
            "tokens_used": int(res.get("tokens_used") or 0), "error": res.get("error"),
        })
        last = res
        if res["ok"] or idx + 1 >= len(chain):
            break
        err_blob = f"{res.get('error') or ''}\n{res.get('stderr') or ''}"
        is_missing = "FileNotFoundError" in err_blob or "OSError" in err_blob
        is_rl = bool(qr and qr.is_rate_limit_error(err_blob))
        if is_rl and qr is not None:
            try:
                qr.record_rate_limit(h_model or h, reason=err_blob.strip()[:120])
            except Exception:
                pass
        if not (is_missing or is_rl):
            break
    assert last is not None
    last["token_usage"] = acc_usage
    last["tokens_used"] = int(acc_usage["total_tokens"])
    last["attempts"] = attempts
    return last


def resume(
    harness: str,
    session_id: str,
    prompt: str,
    *,
    cwd: Path,
    model: str = "",
    tools: str = rt.READONLY_TOOLS,
    write_enabled: bool = False,
    timeout: int = 300,
    session_dir: Path | None = None,
    role: str = "worker",
    on_spawn=None,
    runner=None,
    which_fn=None,
) -> dict[str, Any]:
    """Resume an existing coroutine in-place via native harness session ID."""
    h = (harness or "pi").strip().lower()
    h_sdir = (Path(session_dir) / h) if (session_dir is not None and h == "pi") else session_dir
    cmd, use_stdin = build_resume_cmd(
        h, session_id, prompt, cwd=cwd, model=model, tools=tools,
        write_enabled=write_enabled, session_dir=h_sdir, which_fn=which_fn,
    )
    return _exec_cmd(
        cmd, harness=h, prompt=prompt, use_stdin=use_stdin, cwd=cwd, model=model, role=role,
        timeout=timeout, fallback_sid=validate_session_id(session_id), on_spawn=on_spawn, runner=runner,
    )


def cancel(
    pid: int | None,
    child_pid: int | None = None,
    *,
    runner=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    """Terminate child process tree first, then supervisor PID."""
    attempted, still_alive = rt.kill_process_tree(child_pid, pid, runner=runner, pid_alive_fn=pid_alive_fn)
    return {"ok": not still_alive, "attempted_pids": attempted, "still_alive": still_alive}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds ops probe-harnesses", description="Probe available local harness CLIs for RDS Swarm.")
    sub = ap.add_subparsers(dest="cmd")
    p_pr = sub.add_parser("probe", help="Probe installed harness CLIs (pi, codex, claude, gemini)")
    p_pr.add_argument("--no-version", action="store_true")
    p_pr.add_argument("--timeout", type=float, default=4.0)
    p_pr.add_argument("--json", action="store_true")
    args = ap.parse_args(argv or ["probe"])
    rep = probe_harnesses(include_version=not getattr(args, "no_version", False), timeout=getattr(args, "timeout", 4.0))
    if getattr(args, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"RDS HARNESSES (total_probe_ms={rep['total_probe_ms']}ms):")
        for h in SUPPORTED_HARNESSES:
            info = rep["harnesses"][h]
            status = "READY" if info["available"] else "MISSING"
            ver = f" {info['version']}" if info["version"] else ""
            print(f"  {h:7s} {status:7s} {info['probe_ms']:6.1f}ms{ver}  ({info['path'] or 'not installed'})")
        rec = rep["recommended_by_role"]
        print(f"Recommended: coding={rec['coding']} review={rec['review']} research={rec['research']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
