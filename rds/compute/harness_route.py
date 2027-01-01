"""Capability-tier routing, auth-aware harness probing, official-only policy, and custom harness registry."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from rds.compute import exec as _exec
from rds.compute import metering as _metering
from rds.compute import quota as _quota
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile

SUPPORTED_HARNESSES: tuple[str, ...] = ("pi", "agy", "codex", "claude", "gemini")
OPTIONAL_HARNESSES: tuple[str, ...] = ("freehand",)
ALL_HARNESSES: tuple[str, ...] = (*SUPPORTED_HARNESSES, *OPTIONAL_HARNESSES)
VALID_HARNESS_OPTS: tuple[str, ...] = ("auto", *ALL_HARNESSES)
CAPABILITY_TIERS: tuple[str, ...] = ("bulk-free", "workhorse", "flagship", "redteam")
ESCALATION_LADDER: tuple[str, ...] = ("bulk-free", "workhorse", "flagship")
DEFAULT_SWARM_FALLBACK_MODEL = "stepthesis/step-5"

_MATH_ROLE_RE = re.compile(r"(?:^|[-_\s])(math|proof|redteam|adversarial|formal|theorem|falsif|strict|hostile)", re.I)
_CODE_ROLE_RE = re.compile(r"(?:^|[-_\s])(code|coder|impl|eng|ablat|test|fix|build|patch|kernel)", re.I)
_LONG_CTX_ROLE_RE = re.compile(r"(?:^|[-_\s])(long|whole[-_]?repo|full[-_]?repo|closeread|monorepo|context)", re.I)
_FAST_ROLE_RE = re.compile(r"(?:^|[-_\s])(fast|map|quick|cheap|batch|probe|scan|triage)", re.I)
_REVIEW_ROLE_RE = re.compile(r"(?:^|[-_\s])(arch|review|audit|critic|refactor|design|verify|advisor|editorial)", re.I)
_LONG_CTX_MODEL_RE = re.compile(r"(?:@(?:256k|500k|1m)|[-_](?:256k|500k|1m|long))\b", re.I)
_FREEHAND_AUTH_KEYS = ("api_key", "apiKey", "token", "access_token", "accessToken", "provider", "endpoint", "base_url", "baseUrl")
_SECRET_FIELD_NAMES = frozenset({"api_key", "apikey", "token", "secret", "password", "bearer", "access_token", "auth_token"})
_CUSTOM_PROTOCOLS = frozenset({"cli", "cli-jsonl", "acp", "openai-compat", "openai_compat"})
_SAFE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

_ROLE_AFFINITY: dict[str, list[str]] = {
    "pi": ["research", "review", "long-context", "fast", "probe", "map", "coding"],
    "agy": ["research", "review", "long-context", "architecture", "redteam"],
    "codex": ["coding", "math", "redteam", "implementation", "tests", "fix"],
    "claude": ["architecture", "review", "editorial", "refactor"],
    "gemini": ["research", "long-context", "probe", "compare"],
    "freehand": ["coding", "math", "long-context", "implementation"],
}
_HARNESS_PROVIDER_MAP: dict[str, tuple[str, ...]] = {
    "codex": ("openai", "codex", "chatgpt"),
    "agy": ("agy", "agy-gemini", "agy-claude", "antigravity"),
    "claude": ("anthropic", "claude"),
    "gemini": ("google", "gemini"),
    "pi": ("stepfun", "stepthesis", "cursor", "workbuddy", "pi"),
    "freehand": ("openai", "azure", "anthropic", "google", "freehand"),
}
_BUCKET_POOL_MAP: dict[str, tuple[str, ...]] = {
    "coding": ("coding",), "math": ("math", "review"), "review": ("review", "math"),
    "long-context": ("long_context", "review", "research", "coding"), "fast": ("fast", "research"), "research": ("research", "review"),
}
_BUCKET_PROFILE_ROLES: dict[str, tuple[str, ...]] = {
    "coding": ("engineering-worker", "editorial-worker"),
    "math": ("cross-family-reviewer", "independent-reviewer", "engineering-worker"),
    "review": ("independent-reviewer", "cross-family-reviewer", "editorial-reviewer"),
    "long-context": ("independent-reviewer", "research-worker", "cross-family-reviewer"),
    "fast": ("pi-worker", "research-worker"),
    "research": ("research-worker", "pi-worker", "independent-reviewer"),
}
_BUCKET_HARNESS_ORDER: dict[str, tuple[str, ...]] = {
    "coding": ("codex", "claude", "pi", "agy", "gemini"),
    "math": ("codex", "claude", "pi", "agy", "gemini"),
    "review": ("claude", "pi", "agy", "codex", "gemini"),
    "long-context": ("pi", "agy", "gemini", "claude", "codex"),
    "fast": ("pi", "agy", "gemini", "codex", "claude"),
    "research": ("pi", "agy", "gemini", "codex", "claude"),
}
DEFAULT_TIER_CANDIDATES: dict[str, tuple[str, ...]] = {
    "bulk-free": ("stepthesis/step-5", "workbuddy/kimi-k3.1-pro", "workbuddy/glm-5.4"),
    "workhorse": ("codex/gpt-5.4", "claude-sonnet-4-6", "gemini-2.5-pro"),
    "flagship": ("codex/o3-pro", "claude-opus-4-6", "gemini-2.5-pro"),
}


@dataclass(frozen=True)
class SpawnRequest:
    prompt: str
    cwd: Path
    model: str = ""
    effort: str = ""
    fast: bool | None = None
    write_enabled: bool = False
    allow_unsandboxed: bool = False
    pure_reasoning: bool = False
    tools: str = ""
    with_mcp: bool = False
    system_prompt: str = ""
    json_schema: str = ""
    session_dir: Path | None = None
    session_id: str = ""
    role: str = "worker"
    timeout: int = _exec.DEFAULT_EXEC_TIMEOUT
    idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT


@dataclass(frozen=True)
class HarnessProbeResult:
    name: str
    installed: bool
    auth_ok: bool
    available: bool
    status: str
    version: str = ""
    auth_detail: str = ""
    configured_models: list[str] = field(default_factory=list)
    probe_ms: float = 0.0
    sandboxed_readonly: bool = True


@dataclass(frozen=True)
class HarnessQuotaSnapshot:
    harness: str
    available: bool
    pace_status: str = "BALANCED"
    remaining_pct: float | None = None
    cooled_down: bool = False
    source: str = "none"
    accounts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedStreamResult:
    text: str
    json_payload: dict[str, Any] | None
    session_id: str | None
    token_usage: dict[str, int]
    tool_calls: list[dict[str, Any]]
    stop_reason: str = ""
    error_message: str = ""


_INLINE_CRED_RE = re.compile(r"(?:^sk-[A-Za-z0-9_-]{12,}$|^bearer\s+\S+|(?:--api[-_]?key|--token|--secret)=(?!\{)\S+)", re.I)


def is_disallowed_pi_bridge_model(model: str, *, provider: str = "") -> bool:
    """Block unofficial AGY-bundled Gemini bridge IDs from executing through `pi` (official paths only)."""
    return _exec.is_disallowed_pi_gemini(model, provider=provider)


def freehand_unsandboxed_allowed(*, write_enabled: bool = False, allow_unsandboxed: bool = False) -> bool:
    return write_enabled or allow_unsandboxed or os.environ.get("RDS_FREEHAND_ALLOW_UNSANDBOXED", "").strip() == "1"


def guard_freehand_sandbox(*, write_enabled: bool = False, allow_unsandboxed: bool = False) -> None:
    if not freehand_unsandboxed_allowed(write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed):
        raise PermissionError("UNSANDBOXED_HARNESS_REFUSED: freehand has no read-only sandbox; use write_enabled=True or allow_unsandboxed=True")


def freehand_executable(*, which_fn=None) -> list[str]:
    if explicit := os.environ.get("RDS_FREEHAND_BIN", "").strip():
        return [explicit]
    return [(which_fn or shutil.which)("freehand") or "freehand"]


def probe_freehand_auth(*, home: Path | None = None) -> tuple[bool, str, list[str]]:
    for env_k in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        if os.environ.get(env_k, "").strip():
            return True, f"env:{env_k}", []
    h_home = home or Path.home()
    for rel in ((".freehand", "auth.json"), (".freehand", "config.json"), (".config", "freehand", "auth.json"), (".config", "freehand", "config.json")):
        cp = h_home.joinpath(*rel)
        if cp.is_file() and isinstance(cfg := _fs.read_json_safe(cp), dict):
            if any(bool(str(cfg.get(k) or "").strip()) for k in _FREEHAND_AUTH_KEYS):
                m = str(cfg.get("model") or "").strip()
                return True, f"file:{cp.name}", ([m] if m else [])
    return False, "unconfigured", []


def gemini_executable(*, which_fn=None) -> list[str]:
    rels = ("node_modules/@google/gemini-cli/dist/index.js", "node_modules/@google/gemini-cli/bundle/gemini.js")
    return _fs.resolve_node_cli("gemini", rels, env_var="RDS_GEMINI_BIN", which_fn=which_fn, fallback_name=True) or ["gemini"]


def agy_executable(*, which_fn=None) -> list[str]:
    if explicit := os.environ.get("RDS_AGY_BIN", "").strip():
        return [explicit]
    if which_fn is not None:
        return [which_fn("agy") or "agy"]
    return _profile.agy_executable()


def _custom_harnesses_path(path: Path | None = None) -> Path | None:
    if path is not None:
        return Path(path).expanduser()
    if env_p := os.environ.get("RDS_HARNESSES_FILE", "").strip():
        return Path(env_p).expanduser()
    return None if ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules) else (Path.home() / ".rds" / "harnesses.json")


def _check_argv_field(name: str, field: str, val: Any, *, required: bool = False) -> list[str]:
    if val is None:
        return [f"{name}: {field} must be non-empty argv list (shell=False)"] if required else []
    if not isinstance(val, list) or (required and not val) or not all(isinstance(x, str) and x.strip() for x in val):
        return [f"{name}: {field} must be argv list of non-empty strings (shell=False)"]
    return [f"{name}: embedded credential forbidden in {field}"] if any(_INLINE_CRED_RE.search(x.strip()) for x in val) else []


def validate_custom_harnesses_registry(cfg: dict[str, Any]) -> list[str]:
    """Validate `~/.rds/harnesses.json` (`rds.harnesses.v1`) security guardrails."""
    errs: list[str] = []
    if cfg.get("schema") != "rds.harnesses.v1":
        errs.append("invalid schema")
    harnesses = cfg.get("harnesses")
    if not isinstance(harnesses, dict):
        return [*errs, "harnesses must be a dict"]
    for name, spec in harnesses.items():
        if not isinstance(spec, dict):
            errs.append(f"{name}: spec must be dict")
            continue
        proto = str(spec.get("protocol") or spec.get("kind") or "").strip().lower()
        if proto not in _CUSTOM_PROTOCOLS:
            errs.append(f"{name}: unsupported protocol {proto!r}")
        if spec.get("shell") is True:
            errs.append(f"{name}: shell=True is forbidden")
        for k in spec:
            if str(k).strip().lower() in _SECRET_FIELD_NAMES:
                errs.append(f"{name}: plaintext secret field {k!r} forbidden; use auth_env/api_key_env")
        if proto in {"acp", "cli", "cli-jsonl"}:
            cmd = spec.get("command") if "command" in spec else spec.get("exe")
            errs.extend(_check_argv_field(name, "command", cmd, required=True))
        for arg_k in ("spawn_args", "resume_args", "probe_cmd", "quota_cmd"):
            if arg_k in spec:
                errs.extend(_check_argv_field(name, arg_k, spec.get(arg_k), required=False))
        if proto in {"openai-compat", "openai_compat"}:
            bu = str(spec.get("base_url") or "").strip()
            parsed = urllib.parse.urlsplit(bu) if bu else None
            if not parsed or parsed.scheme not in ("http", "https") or not parsed.netloc:
                errs.append(f"{name}: base_url must be a valid http(s) URL")
            elif parsed.username or parsed.password or re.search(r"(?:^|&)(?:api_key|key|token|secret)=", parsed.query, re.I):
                errs.append(f"{name}: embedded credential forbidden in base_url; use api_key_env")
        if "auth_env" in spec:
            ae = spec["auth_env"]
            if not isinstance(ae, list) or not all(isinstance(v, str) and _ENV_VAR_RE.fullmatch(v) for v in ae):
                errs.append(f"{name}: auth_env must list uppercase env var names")
        if spec.get("api_key_env") is not None and not _ENV_VAR_RE.fullmatch(str(spec["api_key_env"])):
            errs.append(f"{name}: api_key_env must be uppercase env var name")
        if proto in {"cli", "cli-jsonl"} and not isinstance(spec.get("sandboxed_readonly"), bool):
            errs.append(f"{name}: sandboxed_readonly must be declared explicitly")
    return errs


def load_custom_harnesses(*, path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load declarative `~/.rds/harnesses.json` (`rds.harnesses.v1`) enforcing symlink, shell=False, and env-var guards."""
    cfg_path = _custom_harnesses_path(path)
    if cfg_path is None or not cfg_path.exists():
        return {}
    if _fs.is_reparse_or_link(cfg_path):
        raise PermissionError(f"SYMLINK_REJECTED: refusing linked harnesses registry: {cfg_path}")
    data = _fs.read_json_safe(cfg_path, max_bytes=256_000, reject_links=True)
    if not isinstance(data, dict) or not isinstance(raw_map := data.get("harnesses"), dict):
        return {}
    if errs := validate_custom_harnesses_registry(data):
        joined = "; ".join(errs)
        if any(tok in joined for tok in ("shell=True", "plaintext secret", "embedded credential")):
            raise PermissionError(f"HARNESS_REGISTRY_POLICY: {joined}")
        raise ValueError(f"HARNESS_REGISTRY_INVALID: {joined}")
    out: dict[str, dict[str, Any]] = {}
    for raw_name, spec in raw_map.items():
        name = str(raw_name or "").strip().lower()
        if not name or not _SAFE_NAME_RE.fullmatch(name) or name in ALL_HARNESSES or name == "auto" or not isinstance(spec, dict):
            continue
        proto = str(spec.get("protocol") or spec.get("kind") or "").strip().lower()
        norm_proto = "openai-compat" if proto == "openai_compat" else ("cli-jsonl" if proto == "cli" else proto)
        cmd = spec.get("command") if "command" in spec else spec.get("exe")
        auth_env = [str(e).strip() for e in (spec.get("auth_env") or []) if str(e).strip()]
        api_key_env = str(spec.get("api_key_env") or "").strip()
        if api_key_env and api_key_env not in auth_env:
            auth_env.append(api_key_env)
        resume_args = list(spec.get("resume_args") or [])
        out[name] = {
            "name": name, "protocol": norm_proto, "command": list(cmd) if isinstance(cmd, list) else [],
            "spawn_args": list(spec.get("spawn_args") or []), "resume_args": resume_args,
            "supports_resume": (bool(resume_args) if norm_proto == "cli-jsonl" else norm_proto == "acp"),
            "prompt_via": str(spec.get("prompt_via") or "stdin").strip().lower(),
            "stream_format": str(spec.get("stream_format") or "openai-jsonl").strip().lower(),
            "base_url": str(spec.get("base_url") or "").strip(), "api_key_env": api_key_env, "auth_env": auth_env,
            "models": [str(m).strip() for m in (spec.get("models") or []) if isinstance(m, str) and m.strip()],
            "role_affinity": [str(r).strip().lower() for r in (spec.get("role_affinity") or ["research"]) if isinstance(r, str)],
            "sandboxed_readonly": bool(spec.get("sandboxed_readonly") is True),
            "quota_cmd": list(spec["quota_cmd"]) if isinstance(spec.get("quota_cmd"), list) else None,
            "probe_cmd": list(spec["probe_cmd"]) if isinstance(spec.get("probe_cmd"), list) else None,
        }
    return out


def harness_executable(harness: str, *, which_fn=None, custom_map: dict[str, dict[str, Any]] | None = None) -> list[str]:
    h = (harness or "").strip().lower()
    if h == "gemini":
        return gemini_executable(which_fn=which_fn)
    if h == "agy":
        return agy_executable(which_fn=which_fn)
    if h == "freehand":
        return freehand_executable(which_fn=which_fn)
    env_map = {"pi": "RDS_PI_BIN", "codex": "RDS_CODEX_BIN", "claude": "RDS_CLAUDE_BIN"}
    if h in env_map:
        if (explicit := os.environ.get(env_map[h], "").strip()) and (h != "pi" or which_fn is not None):
            return [explicit]
        if which_fn is not None:
            return [which_fn(h) or h]
        return {"pi": _profile.pi_executable, "codex": _profile.codex_executable, "claude": _profile.claude_executable}[h]()
    cmap = custom_map if custom_map is not None else load_custom_harnesses()
    if h in cmap and cmap[h].get("command"):
        return list(cmap[h]["command"])
    raise ValueError(f"unsupported harness: {harness}")


def _binary_present(harness: str, *, which_fn=None) -> str | None:
    env_map = {"pi": "RDS_PI_BIN", "agy": "RDS_AGY_BIN", "codex": "RDS_CODEX_BIN", "claude": "RDS_CLAUDE_BIN", "gemini": "RDS_GEMINI_BIN", "freehand": "RDS_FREEHAND_BIN"}
    if explicit := os.environ.get(env_map.get(harness, ""), "").strip():
        return explicit if Path(explicit).is_file() or (which_fn or shutil.which)(explicit) else None
    return (which_fn or shutil.which)(harness)


def _pi_agent_dir(home: Path | None = None) -> Path:
    if home is None and (env_dir := os.environ.get("PI_CODING_AGENT_DIR", "").strip()):
        return Path(env_dir).expanduser()
    return (home or Path.home()) / ".pi" / "agent"


def read_pi_model_catalog(*, home: Path | None = None, include_disallowed: bool = False) -> dict[str, dict[str, Any]]:
    if home is None and ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules):
        return {}
    data = _fs.read_json_safe(_pi_agent_dir(home) / "models.json")
    provs = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(provs, dict):
        return {}
    catalog: dict[str, dict[str, Any]] = {}
    for prov_name, pinfo in provs.items():
        if not isinstance(pinfo, dict):
            continue
        def_api = str(pinfo.get("api") or "").strip()
        for m in pinfo.get("models") or ():
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not (mid := m["id"].strip()):
                continue
            if not include_disallowed and is_disallowed_pi_bridge_model(mid, provider=str(prov_name)):
                continue
            catalog.setdefault(mid, {
                "id": mid, "provider": str(prov_name).strip(), "api": str(m.get("api") or def_api).strip(),
                "context_window": m.get("contextWindow"), "max_tokens": m.get("maxTokens"),
                "reasoning": bool(m.get("reasoning", False)),
                "thinking_map": m.get("thinkingLevelMap") if isinstance(m.get("thinkingLevelMap"), dict) else {},
            })
    return catalog


def read_pi_configured_models(*, home: Path | None = None) -> list[str]:
    return list(read_pi_model_catalog(home=home, include_disallowed=False).keys())


def resolve_pi_model_meta(model: str, *, home: Path | None = None) -> dict[str, Any]:
    raw = (model or "").strip()
    if not raw or is_disallowed_pi_bridge_model(raw):
        return {}
    cat = read_pi_model_catalog(home=home, include_disallowed=False)
    if raw in cat and not is_disallowed_pi_bridge_model(cat[raw]["id"], provider=cat[raw]["provider"]):
        return cat[raw]
    low = raw.lower()
    for mid, meta in cat.items():
        if (mid.lower() == low or f"{meta['provider']}/{mid}".lower() == low) and not is_disallowed_pi_bridge_model(mid, provider=meta["provider"]):
            return meta
    return {}


def _run_probe_cmd(cmd: list[str], *, timeout: float, runner=None) -> subprocess.CompletedProcess[str]:
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    if runner is not None:
        return runner(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, shell=False, check=False, **win_kw)


def _probe_harness_auth(harness: str, exe: list[str], *, timeout: float = 4.0, runner=None, home: Path | None = None) -> tuple[bool, str, list[str]]:
    h_home = home or Path.home()
    if harness == "claude":
        for env_k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
            if os.environ.get(env_k, "").strip():
                return True, f"env:{env_k}", []
        try:
            proc = _run_probe_cmd([*exe, "auth", "status"], timeout=min(timeout, 4.0), runner=runner)
            try:
                obj = json.loads(proc.stdout or "{}")
                if isinstance(obj, dict) and "loggedIn" in obj:
                    ok_l = obj.get("loggedIn") is True
                    return ok_l, f"{'oauth' if ok_l else 'not_logged_in'}({obj.get('authMethod') or 'none'})", []
            except ValueError:
                pass
            if re.search(r'"loggedIn"\s*:\s*false|not\s+logged\s+in', (proc.stdout or "") + "\n" + (proc.stderr or ""), re.I):
                return False, "not_logged_in", []
            return (proc.returncode == 0), ("cli_auth_ok" if proc.returncode == 0 else f"auth_rc={proc.returncode}"), []
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"auth_probe_{type(exc).__name__}", []

    if harness == "agy":
        try:
            proc = _run_probe_cmd([*exe, "usage", "--json"], timeout=min(timeout, 6.0), runner=runner)
            raw_s = (proc.stdout or "").strip()
            idx = raw_s.find("{")
            if proc.returncode == 0 and idx >= 0 and isinstance(obj := json.loads(raw_s[idx:]), dict) and str(obj.get("status") or "").upper() == "SUCCESS":
                return True, "agy_usage_ok", ["gemini-4-carbon-high", "gemini-4-neon-high", "claude-opus-5-5-high", "claude-sonnet-5-5-high"]
            return False, f"agy_auth_rc={proc.returncode}", []
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return False, f"agy_probe_{type(exc).__name__}", []

    if harness == "codex":
        cfg = _profile.load_codex_config(h_home if home is not None else None)
        models = [m] if (m := str(cfg.get("model") or "").strip()) else []
        if cfg.get("model_provider") or (isinstance(cfg.get("model_providers"), dict) and cfg["model_providers"]):
            return True, "codex_config_provider", models
        if os.environ.get("OPENAI_API_KEY", "").strip():
            return True, "env:OPENAI_API_KEY", models
        if (h_home / ".codex" / "auth.json").is_file():
            return True, "codex_auth_json", models
        return bool(cfg), ("codex_config" if cfg else "unconfigured"), models

    if harness == "pi":
        if models := read_pi_configured_models(home=home):
            return True, f"pi_models({len(models)})", models
        base = _pi_agent_dir(home) if home is None else (h_home / ".pi" / "agent")
        if (base / "settings.json").is_file() or (base / "auth.json").is_file():
            return True, "pi_settings", []
        for env_k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
            if os.environ.get(env_k, "").strip():
                return True, f"env:{env_k}", []
        return False, "no_pi_provider", []

    if harness == "gemini":
        for env_k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            if os.environ.get(env_k, "").strip():
                return True, f"env:{env_k}", []
        if (h_home / ".gemini" / "oauth_creds.json").is_file() or (h_home / ".gemini" / "settings.json").is_file():
            return True, "gemini_oauth", []
        return False, "unconfigured", []

    return probe_freehand_auth(home=home) if harness == "freehand" else (False, "unsupported", [])


def probe_harnesses(
    *, include_version: bool = True, include_auth: bool = True, include_optional: bool = False,
    include_custom: bool = True, timeout: float = 4.0, which_fn=None, runner=None, auth_fn=None,
    profile: dict[str, Any] | None = None, custom_path: Path | None = None,
) -> dict[str, Any]:
    t_all = time.perf_counter()
    harnesses, optional_harnesses, custom_harnesses = {}, {}, {}
    mocked_env = which_fn is not None or runner is not None

    for h in ALL_HARNESSES:
        t0, found = time.perf_counter(), _binary_present(h, which_fn=which_fn)
        exe, version, err, installed = (harness_executable(h, which_fn=which_fn) if found else []), "", None, bool(found)
        if installed and include_version:
            try:
                proc = _run_probe_cmd([*exe, "--version"], timeout=timeout, runner=runner)
                lines = [ln.strip() for ln in ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines() if ln.strip()]
                version = lines[0][:120] if lines else ""
                if proc.returncode != 0 and not version:
                    err = f"version_rc={proc.returncode}"
            except (OSError, subprocess.TimeoutExpired) as exc:
                err = type(exc).__name__
                if isinstance(exc, FileNotFoundError):
                    installed = False

        auth_ok, auth_detail, cfg_models = False, "not_installed", []
        if installed:
            if auth_fn is not None:
                res_a = auth_fn(h, exe)
                if isinstance(res_a, tuple):
                    auth_ok, auth_detail, cfg_models = bool(res_a[0]), (str(res_a[1]) if len(res_a) > 1 else "ok"), (list(res_a[2]) if len(res_a) > 2 else [])
                else:
                    auth_ok, auth_detail = bool(res_a), ("ok" if res_a else "unauth")
            elif not include_auth or mocked_env:
                auth_ok, auth_detail = True, "mocked_or_skipped"
            else:
                auth_ok, auth_detail, cfg_models = _probe_harness_auth(h, exe, timeout=timeout, runner=runner)

        available = bool(installed and auth_ok)
        auth_kind = (
            "verified_cli" if auth_detail.startswith(("oauth:", "cli_auth_ok", "agy_usage_ok"))
            else ("env" if auth_detail.startswith("env:") else ("config_file" if auth_ok else "none"))
        )
        entry = {
            "available": available, "installed": installed, "auth_ok": auth_ok, "auth_kind": auth_kind,
            "status": "READY" if available else ("UNAUTH" if installed else "MISSING"),
            "auth_detail": auth_detail, "path": found, "executable": exe, "version": version,
            "configured_models_count": len(cfg_models), "configured_models": cfg_models[:60],
            "probe_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "supports_resume": True, "supports_stream_json": True, "supports_acp": (h == "agy"),
            "sandboxed_readonly": (h != "freehand"), "role_affinity": list(_ROLE_AFFINITY[h]), "error": err,
        }
        if h in SUPPORTED_HARNESSES:
            harnesses[h] = entry
        else:
            optional_harnesses[h] = entry
            if include_optional:
                harnesses[h] = entry

    if include_custom:
        try:
            cmap = load_custom_harnesses(path=custom_path)
        except (OSError, PermissionError, ValueError):
            cmap = {}
        for cname, spec in cmap.items():
            t0 = time.perf_counter()
            if spec["protocol"] == "openai-compat":
                found_bin = spec.get("base_url") or None
            else:
                b0 = spec["command"][0]
                found_bin = b0 if Path(b0).is_file() else (which_fn or shutil.which)(b0)
            installed = bool(found_bin)
            auth_envs = spec.get("auth_env") or []
            auth_ok = True if not auth_envs else any(bool(os.environ.get(ek, "").strip()) for ek in auth_envs)
            available = bool(installed and auth_ok)
            custom_harnesses[cname] = {
                "available": available, "installed": installed, "auth_ok": auth_ok,
                "status": "READY" if available else ("UNAUTH" if installed else "MISSING"),
                "auth_detail": ("env_ok" if auth_ok else f"missing_env:{','.join(auth_envs)}"),
                "protocol": spec["protocol"], "path": found_bin, "executable": spec["command"], "version": "",
                "configured_models_count": len(spec["models"]), "configured_models": spec["models"][:60],
                "probe_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "supports_resume": bool(spec["resume_args"] or spec["protocol"] == "acp"),
                "supports_stream_json": True, "supports_acp": (spec["protocol"] == "acp"),
                "sandboxed_readonly": bool(spec["sandboxed_readonly"]), "role_affinity": list(spec["role_affinity"]), "error": None,
            }

    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    role_probes = (
        ("coding", "coder", True), ("math", "math-redteam", False), ("review", "reviewer", False),
        ("long-context", "whole-repo-closeread", False), ("fast", "fast-map", False), ("research", "researcher", False),
    )
    rec_pairs = {
        b: {k: s[k] for k in ("harness", "model", "reason")}
        for b, r, w in role_probes
        for s in [select_harness("auto", role=r, write_enabled=w, available=harnesses, profile=prof)]
    }
    return {
        "ok": True, "harnesses": harnesses, "optional_harnesses": optional_harnesses, "custom_harnesses": custom_harnesses,
        "available_harnesses": [h for h in SUPPORTED_HARNESSES if harnesses[h]["available"]],
        "unauthenticated_harnesses": [h for h in SUPPORTED_HARNESSES if harnesses[h]["installed"] and not harnesses[h]["auth_ok"]],
        "recommended_by_role": {k: rec_pairs[k]["harness"] for k in ("coding", "review", "research")},
        "recommended_pairs": rec_pairs, "total_probe_ms": round((time.perf_counter() - t_all) * 1000.0, 1),
    }


def classify_role_bucket(role: str = "", *, write_enabled: bool = False) -> str:
    rs = (role or "").strip()
    if _MATH_ROLE_RE.search(rs):
        return "math"
    if _LONG_CTX_ROLE_RE.search(rs):
        return "long-context"
    if _FAST_ROLE_RE.search(rs) and not write_enabled:
        return "fast"
    if write_enabled or _CODE_ROLE_RE.search(rs):
        return "coding"
    return "review" if _REVIEW_ROLE_RE.search(rs) else "research"


def _model_preferred_harness(model: str) -> str | None:
    bare = (model or "").strip().lower()
    if not bare:
        return None
    if is_disallowed_pi_bridge_model(bare):
        return "agy"
    prefix = bare.split("/", 1)[0] if "/" in bare else ""
    tail = bare.split("/")[-1].split(":")[0]
    if prefix in ("agy", "agy-cli", "antigravity"):
        return "agy"
    if prefix in ("anthropic", "claude") or tail.startswith("claude-"):
        return "claude"
    if prefix in ("codex", "openai", "openai-codex") or tail.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return "codex"
    if prefix in ("google", "gemini") or tail.startswith(("gemini-", "gemini-4", "gemini-helium")):
        return "gemini"
    return "pi"


def infer_harness_for_model(model: str, *, harness_preference: str = "native-first", pi_models: list[str] | set[str] | None = None) -> tuple[str, list[str]]:
    raw = (model or "").strip()
    if is_disallowed_pi_bridge_model(raw):
        return "agy", ["agy"]
    pref = _model_preferred_harness(raw) or "pi"
    if pref == "codex":
        pi_has = bool(pi_models and any(str(m).lower() in (raw.lower(), f"codex/{raw}".lower()) for m in pi_models))
        return ("pi", ["pi", "codex"]) if (harness_preference == "pi-first" or (harness_preference == "auto" and pi_has)) else ("codex", ["codex", "pi"])
    if pref == "agy":
        return "agy", ["agy"]
    if pref == "claude":
        return "claude", ["claude", "agy", "pi"]
    if pref == "gemini":
        return "agy", ["agy", "gemini"]
    return "pi", ["pi"]


def is_model_compatible_with_harness(harness: str, model: str) -> bool:
    h, raw = (harness or "").strip().lower(), (model or "").strip()
    if not raw or h == "freehand":
        return True
    if h == "pi" and is_disallowed_pi_bridge_model(raw):
        return False
    return h in infer_harness_for_model(raw)[1]


def _resolve_swarm_default_model() -> str:
    for role in ("swarm-worker", "pi-worker"):
        cand = (_profile.role_model(role) or "").strip()
        if cand and cand != role and not _profile.is_unmapped_role(cand):
            return cand
    return DEFAULT_SWARM_FALLBACK_MODEL


def _default_model_for_harness(harness: str, *, write_enabled: bool = False, bucket: str = "", profile: dict[str, Any] | None = None) -> str:
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    eff_bucket = bucket or ("coding" if write_enabled else "research")
    pools = prof.get("quota_pools") if isinstance(prof.get("quota_pools"), dict) else {}
    for pname in _BUCKET_POOL_MAP.get(eff_bucket, ()):
        for cand in pools.get(pname) or ():
            c_s = str(cand).strip()
            if not c_s or not is_model_compatible_with_harness(harness, c_s):
                continue
            pref = _model_preferred_harness(c_s)
            if (harness in ("codex", "claude", "gemini") and pref == harness) or (harness == "agy" and pref in ("agy", "gemini", "claude")) or harness in ("pi", "freehand"):
                return c_s
    models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
    for rk in _BUCKET_PROFILE_ROLES.get(eff_bucket, ()):
        cand = str(models_map.get(rk) or "").strip()
        if cand and not _profile.is_unmapped_role(cand) and is_model_compatible_with_harness(harness, cand):
            if harness in ("codex", "claude", "gemini") and _model_preferred_harness(cand) != harness:
                continue
            return cand
    if harness == "pi":
        return _resolve_swarm_default_model()
    if harness == "agy":
        return "claude-sonnet-5-5-high" if write_enabled else "gemini-4-carbon-high"
    w_role = "engineering-worker" if write_enabled else "cross-family-reviewer"
    role_fb = {"codex": w_role, "claude": "editorial-reviewer", "freehand": w_role}.get(harness)
    if role_fb:
        cand = _profile.role_model(role_fb)
        if cand and not _profile.is_unmapped_role(cand) and (harness == "freehand" or _model_preferred_harness(cand) == harness):
            return cand
    return ""


def _alias_matches(alias: str, target: str) -> bool:
    a, t = (alias or "").strip().lower(), (target or "").strip().lower()
    return bool(a and t and (a == t or re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", t)))


def _pair_quota_penalty(harness: str, model: str, *, cooldowns: dict[str, Any], providers: dict[str, Any]) -> int:
    low_m = (model or "").strip().lower()
    m_tokens = [tok for tok in (low_m, low_m.split("/", 1)[0] if "/" in low_m else "", low_m.split("/")[-1]) if tok]
    h_aliases = _HARNESS_PROVIDER_MAP.get(harness, (harness,))
    aliases = (*h_aliases, *m_tokens)
    for key in cooldowns:
        lk = str(key).lower()
        if (low_m and _alias_matches(low_m, lk)) or any(_alias_matches(a, lk) for a in h_aliases):
            return 2
    prov_map = providers.get("providers") if isinstance(providers.get("providers"), dict) else providers
    penalty = 0
    for pname, pinfo in prov_map.items():
        if not isinstance(pinfo, dict) or not any(_alias_matches(a, str(pname).lower()) for a in aliases):
            continue
        st = str(pinfo.get("pace_status") or pinfo.get("status") or "").lower()
        if pinfo.get("cooled_down") is True or pinfo.get("available") is False or st in ("exhausted", "blocked", "rate_limited"):
            return 2
        if st in ("conserve", "warning", "low"):
            penalty = max(penalty, 1)
    return penalty


def _tier_candidates(tier: str, profile: dict[str, Any]) -> list[str]:
    cfg_tiers = profile.get("capability_tiers") if isinstance(profile.get("capability_tiers"), dict) else {}
    raw = cfg_tiers.get(tier)
    if isinstance(raw, list) and raw:
        return [str(x).strip() for x in raw if isinstance(x, str) and x.strip()]
    pools = profile.get("quota_pools") if isinstance(profile.get("quota_pools"), dict) else {}
    tier_pools = {"bulk-free": ("research", "fast"), "workhorse": ("coding", "review"), "flagship": ("math", "review", "coding")}.get(tier, ())
    out = [str(m).strip() for pn in tier_pools for m in (pools.get(pn) or ()) if isinstance(m, str) and m.strip()]
    for m in DEFAULT_TIER_CANDIDATES.get(tier, ()):
        if m not in out:
            out.append(m)
    return out


def next_escalation_tier(current_tier: str, *, consecutive_failures: int, escalate_after: int = 2, max_tier: str = "flagship") -> str | None:
    cur, cap = (current_tier or "bulk-free").strip().lower(), (max_tier or "flagship").strip().lower()
    if consecutive_failures < max(1, int(escalate_after)) or cur not in ESCALATION_LADDER or cap not in ESCALATION_LADDER:
        return None
    idx, cap_idx = ESCALATION_LADDER.index(cur), ESCALATION_LADDER.index(cap)
    return ESCALATION_LADDER[idx + 1] if idx < cap_idx else None


def resolve_redteam_pair(
    author_model: str, *, available: dict[str, dict[str, Any]] | None = None, profile: dict[str, Any] | None = None,
    strict: bool = True, allow_network: bool = False, which_fn=None, auth_fn=None,
) -> dict[str, Any]:
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    author_lineage = _profile.model_lineage(author_model) if author_model else ""
    probe_map = (
        available
        if isinstance(available, dict)
        else probe_harnesses(include_version=False, include_auth=True, which_fn=which_fn, auth_fn=auth_fn, profile=prof)["harnesses"]
    )
    ready_set = {h for h in SUPPORTED_HARNESSES if isinstance(probe_map.get(h), dict) and probe_map[h].get("available")}
    pi_models = (probe_map.get("pi") or {}).get("configured_models") or []
    pref_mode = str(prof.get("harness_preference") or "pi-first").strip().lower()

    candidates: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in (*_tier_candidates("flagship", prof), *_tier_candidates("workhorse", prof), *_tier_candidates("bulk-free", prof)):
        if not m or is_disallowed_pi_bridge_model(m) or (author_lineage and _profile.model_lineage(m) == author_lineage):
            continue
        prim, compat = infer_harness_for_model(m, harness_preference=pref_mode, pi_models=pi_models)
        for h in (prim, *[c for c in compat if c != prim]):
            if not ready_set or h in ready_set:
                if (sig := (h, m.lower())) not in seen:
                    seen.add(sig)
                    candidates.append((h, m))
                break

    if not candidates:
        if strict:
            return {
                "ok": False, "error_code": "NO_CROSS_FAMILY_HARNESS",
                "error": f"no ready cross-family verifier outside lineage `{author_lineage or 'unknown'}`",
                "author_lineage": author_lineage, "harness": "", "model": "", "fallback_pairs": [], "fallback_chain": [],
            }
        fb_sel = select_harness("auto", role="reviewer", available=probe_map, profile=prof, allow_network=allow_network)
        return {"ok": True, "warning": "cross_family_unavailable", "author_lineage": author_lineage, **fb_sel}

    cd = _quota.load_cooldowns()
    ordered = [pair for _, pair in sorted(enumerate(candidates), key=lambda it: (_pair_quota_penalty(it[1][0], it[1][1], cooldowns=cd, providers={}), it[0]))]
    h0, m0 = ordered[0]
    fb_pairs = ordered[1:]
    return {
        "ok": True, "harness": h0, "model": m0, "tier": "redteam", "bucket": "review", "author_lineage": author_lineage,
        "verifier_lineage": _profile.model_lineage(m0), "model_tier": _metering.classify_model_tier(m0, profile=prof),
        "fallback_pairs": fb_pairs, "fallback_chain": list(dict.fromkeys(fh for fh, _ in fb_pairs if fh != h0)),
        "reason": f"redteam:cross_family({author_lineage or 'any'}->{_profile.model_lineage(m0) or 'other'})",
    }


def select_harness(
    requested: str = "auto", *, role: str = "", tier: str = "", write_enabled: bool = False, allow_unsandboxed: bool = False,
    model: str = "", author_model: str = "", available: dict[str, dict[str, Any]] | None = None, profile: dict[str, Any] | None = None,
    allow_network: bool = False, which_fn=None, auth_fn=None, custom_path: Path | None = None,
) -> dict[str, Any]:
    req = (requested or "auto").strip().lower()
    cmap = load_custom_harnesses(path=custom_path) if req not in VALID_HARNESS_OPTS else {}
    if req not in VALID_HARNESS_OPTS and req not in cmap:
        raise ValueError(f"harness must be one of {', '.join(VALID_HARNESS_OPTS)} (or registered in ~/.rds/harnesses.json)")
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    bucket, eff_tier = classify_role_bucket(role, write_enabled=write_enabled), (tier or "").strip().lower()
    explicit_model = "" if (model or "").strip().lower() == "auto" else (model or "").strip()

    if req != "auto":
        if req == "freehand":
            guard_freehand_sandbox(write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed)
        elif req in cmap and not write_enabled and not allow_unsandboxed and not cmap[req]["sandboxed_readonly"]:
            raise PermissionError(f"UNSANDBOXED_HARNESS_REFUSED: custom harness `{req}` is not sandboxed for read-only mode")
        if req == "pi" and is_disallowed_pi_bridge_model(explicit_model):
            raise PermissionError(f"OFFICIAL_PATH_ONLY: `{explicit_model}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
        if req in cmap:
            eff_model = explicit_model or (cmap[req]["models"][0] if cmap[req]["models"] else "")
        elif explicit_model and is_model_compatible_with_harness(req, explicit_model):
            eff_model = explicit_model
        else:
            eff_model = _default_model_for_harness(req, write_enabled=write_enabled, bucket=bucket, profile=prof)
        return {
            "harness": req, "model": eff_model, "bucket": bucket, "tier": eff_tier or "explicit",
            "model_tier": _metering.classify_model_tier(eff_model, profile=prof),
            "fallback_pairs": [], "fallback_chain": [], "reason": f"explicit:{req}",
        }

    if eff_tier == "redteam":
        return resolve_redteam_pair(author_model, available=available, profile=prof, strict=True, allow_network=allow_network, which_fn=which_fn, auth_fn=auth_fn)

    probe_map = (
        available
        if isinstance(available, dict)
        else probe_harnesses(include_version=False, include_auth=True, which_fn=which_fn, auth_fn=auth_fn, profile=prof)["harnesses"]
    )
    ready_set = {h for h in SUPPORTED_HARNESSES if isinstance(probe_map.get(h), dict) and probe_map[h].get("available")}
    pi_cfg = [m for m in ((probe_map.get("pi") or {}).get("configured_models") or []) if not is_disallowed_pi_bridge_model(str(m))]
    pref_mode = str(prof.get("harness_preference") or ("pi-first" if eff_tier else "native-first")).strip().lower()

    raw_pairs, seen_pairs = [], set()

    def _add_pair(h: str, m: str) -> None:
        m_s = (m or "").strip()
        if not (h == "pi" and is_disallowed_pi_bridge_model(m_s)) and (sig := (h, m_s.lower())) not in seen_pairs:
            seen_pairs.add(sig)
            raw_pairs.append((h, m_s))

    def _add_models(cands: list[str], *, all_compat: bool = False) -> None:
        for m in cands:
            m_s = str(m).strip()
            if not m_s or _profile.is_unmapped_role(m_s) or is_disallowed_pi_bridge_model(m_s):
                continue
            prim, compat = infer_harness_for_model(m_s, harness_preference=pref_mode, pi_models=pi_cfg)
            for h in (prim, *[c for c in compat if c != prim]):
                if not ready_set or h in ready_set:
                    _add_pair(h, m_s)
                    if not all_compat:
                        break

    if explicit_model:
        _add_models([explicit_model], all_compat=True)
    if eff_tier in ESCALATION_LADDER:
        _add_models(_tier_candidates(eff_tier, prof), all_compat=True)

    pools = prof.get("quota_pools") if isinstance(prof.get("quota_pools"), dict) else {}
    pool_models = list(dict.fromkeys(str(m).strip() for pn in _BUCKET_POOL_MAP.get(bucket, ()) for m in (pools.get(pn) or ()) if str(m).strip()))
    if bucket == "long-context":
        long_hits = [m for m in [*pool_models, *pi_cfg] if _LONG_CTX_MODEL_RE.search(str(m))]
        pool_models = [*long_hits, *[m for m in pool_models if m not in long_hits]]
    if not eff_tier and bucket in ("coding", "math") and pref_mode != "pi-first" and ("codex" in ready_set or not ready_set):
        native = [m for m in pool_models if _model_preferred_harness(m) == "codex"]
        pool_models = [*native, *[m for m in pool_models if m not in native]]
    _add_models(pool_models)

    models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
    _add_models([str(models_map.get(rk) or "").strip() for rk in _BUCKET_PROFILE_ROLES.get(bucket, ())])

    base_h = list(_BUCKET_HARNESS_ORDER.get(bucket, ("pi", "agy", "codex", "claude", "gemini")))
    for h in base_h:
        if (not ready_set or h in ready_set) and not any(ph == h for ph, _ in raw_pairs):
            _add_pair(h, _default_model_for_harness(h, write_enabled=write_enabled, bucket=bucket, profile=prof))

    filtered = [p for p in raw_pairs if (not ready_set or p[0] in ready_set)] or [
        (h, _default_model_for_harness(h, write_enabled=write_enabled, bucket=bucket, profile=prof)) for h in base_h
    ]
    cooldowns, providers = {}, {}
    try:
        cooldowns = _quota.load_cooldowns() or {}
    except Exception:
        pass
    try:
        if pools or eff_tier:
            q_live, _ = _quota.fetch_gateway_state(allow_network=allow_network, fresh_only=True, include_agy=("agy" in ready_set))
            ps = _quota.summarize_providers(q_live) or {}
            providers = ps.get("providers") if isinstance(ps.get("providers"), dict) else (ps if isinstance(ps, dict) else {})
    except Exception:
        pass

    ordered = [pair for _, pair in sorted(enumerate(filtered), key=lambda it: (_pair_quota_penalty(it[1][0], it[1][1], cooldowns=cooldowns, providers=providers), it[0]))]
    chosen_h, chosen_m = ordered[0]
    fb_pairs = ordered[1:]
    model_hint = _model_preferred_harness(explicit_model) if explicit_model else None
    reason = (f"tier:{eff_tier}" if eff_tier else f"auto:{bucket}") + (f"+model:{model_hint}" if model_hint else "") + ("" if ready_set else "+no_cli_probed")
    return {
        "harness": chosen_h, "model": chosen_m, "bucket": bucket, "tier": eff_tier or bucket,
        "model_tier": _metering.classify_model_tier(chosen_m, profile=prof),
        "fallback_pairs": fb_pairs, "fallback_chain": list(dict.fromkeys(fh for fh, _ in fb_pairs if fh != chosen_h)), "reason": reason,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds ops probe-harnesses", description="Probe installed and authenticated local harness CLIs.")
    sub = ap.add_subparsers(dest="cmd")
    p_pr = sub.add_parser("probe", help="Probe installed & authenticated harness CLIs (pi, agy, codex, claude, gemini)")
    p_pr.add_argument("--no-version", action="store_true")
    p_pr.add_argument("--no-auth", action="store_true")
    p_pr.add_argument("--include-optional", action="store_true")
    p_pr.add_argument("--timeout", type=float, default=4.0)
    p_pr.add_argument("--json", action="store_true")
    args = ap.parse_args((list(sys.argv[1:]) if argv is None else list(argv)) or ["probe"])
    inc_opt = bool(getattr(args, "include_optional", False))
    rep = probe_harnesses(
        include_version=not getattr(args, "no_version", False),
        include_auth=not getattr(args, "no_auth", False),
        include_optional=inc_opt, timeout=getattr(args, "timeout", 4.0),
    )
    if getattr(args, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"RDS HARNESSES (total_probe_ms={rep['total_probe_ms']}ms):")
        for h in (ALL_HARNESSES if inc_opt else SUPPORTED_HARNESSES):
            info = rep["harnesses"][h]
            ver, auth_note = (f" {info['version']}" if info["version"] else ""), (f" [{info['auth_detail']}]" if info.get("auth_detail") else "")
            print(f"  {h:8s} {info['status']:7s} {info['probe_ms']:6.1f}ms{ver}{auth_note}  ({info['path'] or 'not installed'})")
        for cname, cinfo in (rep.get("custom_harnesses") or {}).items():
            print(f"  {cname:8s} {cinfo['status']:7s} {cinfo['probe_ms']:6.1f}ms [custom:{cinfo['protocol']}]")
        for role_k in ("coding", "math", "review", "long-context", "fast", "research"):
            if role_k in (pairs := rep.get("recommended_pairs") or {}):
                p = pairs[role_k]
                print(f"  {role_k:12s}: {p['harness']} x {p['model'] or '(cli-default)'}  ({p['reason']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
