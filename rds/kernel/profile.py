"""Config-only user/workspace profile, harness registry, and TraceKB path resolution (`rds.kernel.profile`).

Strictly free of subprocess execution or `rds.compute` imports to keep the core package DAG acyclic.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from . import fs

sys.dont_write_bytecode = True

_CLI_PROFILE: str | None = None
POINTER_FILE = Path.home() / ".config" / "rds" / "profile_path"
LOCAL_OVERRIDES_FILE = POINTER_FILE.with_name("local_overrides.json")
HARNESSES_FILE = Path.home() / ".rds" / "harnesses.json"

ROLE_ALIASES = frozenset({
    "engineering-worker", "independent-reviewer", "editorial-reviewer", "editorial-worker",
    "typeset-worker", "cross-family-reviewer", "frontier-worker", "research-worker",
    "pi-worker", "lead", "monitor",
})
VALID_BACKENDS = ("auto", "magpie", "codex", "claude", "openai-http")

_LINEAGE_PREFIXES = (
    (("gpt-", "o1", "o3", "o4", "codex", "chatgpt"), "openai-gpt"),
    (("gemini-", "gemma-"), "google-gemini"),
    (("claude-",), "anthropic-claude"),
    (("deepseek-",), "deepseek"),
    (("qwen",), "alibaba-qwen"),
    (("glm-",), "zhipu-glm"),
    (("kimi", "moonshot"), "moonshot-kimi"),
    (("llama",), "meta-llama"),
    (("mistral", "codestral"), "mistral"),
    (("step-",), "stepfun"),
)

_QUOTA_SELECT_HOOK: Callable[..., dict[str, Any]] | None = None
_QUOTA_GATEWAY_HOOK: Callable[..., tuple[Any, set[str]]] | None = None


def register_quota_hooks(
    *,
    select_model_fn: Callable[..., dict[str, Any]] | None = None,
    fetch_gateway_fn: Callable[..., tuple[Any, set[str]]] | None = None,
) -> None:
    """Register optional quota/freshness callbacks from `rds.compute.quota` without reverse imports."""
    global _QUOTA_SELECT_HOOK, _QUOTA_GATEWAY_HOOK
    if select_model_fn is not None:
        _QUOTA_SELECT_HOOK = select_model_fn
    if fetch_gateway_fn is not None:
        _QUOTA_GATEWAY_HOOK = fetch_gateway_fn


def set_cli_profile(path: str | Path | None) -> None:
    global _CLI_PROFILE
    _CLI_PROFILE = str(path).strip() if path else None
    _load_cached.cache_clear()


def resolve_profile_path() -> Path | None:
    raw = _CLI_PROFILE or os.environ.get("RDS_PROFILE", "").strip()
    if not raw and "PYTEST_CURRENT_TEST" not in os.environ and "pytest" not in sys.modules:
        try:
            if POINTER_FILE.is_file():
                raw = POINTER_FILE.read_text(encoding="utf-8-sig").strip()
        except OSError:
            raw = ""
    if not raw:
        return None
    p = Path(raw).expanduser()
    return p if p.is_file() else None


@lru_cache(maxsize=16)
def _load_cached(resolved: str, mtime_ns: int) -> dict[str, Any]:
    if not resolved:
        return {}
    try:
        data = json.loads(Path(resolved).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_profile_file(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        resolved = path.resolve()
        return _load_cached(str(resolved), resolved.stat().st_mtime_ns)
    except OSError:
        return {}


def _parse_semver(raw: str) -> tuple[int, int, int]:
    res = fs.parse_semver(raw, strict=False)
    return res if res is not None else (0, 0, 0)


@lru_cache(maxsize=4)
def current_rds_version(repo_root: str = "") -> str:
    """Read installed RDS version from pyproject.toml (cached, zero external deps)."""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
    pp = root / "pyproject.toml"
    if pp.is_file():
        try:
            data = tomllib.loads(pp.read_text(encoding="utf-8-sig"))
            ver = str(((data.get("project") or {}).get("version")) or "").strip()
            if ver:
                return ver
        except Exception:
            pass
    return "0.0.0"


def _is_on_dev_branch(repo_root: str | Path | None = None) -> bool:
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
    dot_git = root / ".git"
    head_file = dot_git / "HEAD" if dot_git.is_dir() else None
    if head_file is None and dot_git.is_file():
        try:
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.lower().startswith("gitdir:"):
                gdir = Path(raw.split(":", 1)[1].strip())
                if not gdir.is_absolute():
                    gdir = (root / gdir).resolve()
                head_file = gdir / "HEAD"
        except OSError:
            return False
    if head_file is None or not head_file.is_file():
        return False
    try:
        head = head_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return False
    if head.startswith("ref: refs/heads/"):
        branch = head[len("ref: refs/heads/") :].strip()
        return bool(branch) and branch not in ("main", "master")
    return False


def check_upgrade_reinit(
    profile: dict[str, Any] | None = None,
    *,
    current_version: str | None = None,
) -> dict[str, Any]:
    """Detect RDS major/minor upgrades and classify safe silent auto-upgrades vs human-confirmed changes."""
    prof = load_profile() if profile is None else (profile if isinstance(profile, dict) else {})
    installed = str(current_version or current_rds_version()).strip()
    if not prof:
        return {
            "needed": False, "severity": "none", "auto_upgradeable": False, "requires_human": False,
            "installed_version": installed, "profile_version": "", "reason": "no_profile", "missing_keys": [],
            "guide_cmd": "rds setup --report-json", "apply_cmd": "rds setup --upgrade --yes",
        }
    prev = str(prof.get("rds_version") or "").strip()
    missing = [k for k in ("local_resource_guard", "storage_guard") if k not in prof]
    cur_t = _parse_semver(installed)
    prev_t = _parse_semver(prev) if prev else (0, 0, 0)
    needed = (not prev) or (cur_t[:2] > prev_t[:2])
    if not prev:
        severity, reason = "legacy", f"profile has no rds_version stamp (installed {installed})"
    elif cur_t[0] > prev_t[0]:
        severity, reason = "major", f"major upgrade {prev} -> {installed}"
    elif cur_t[1] > prev_t[1]:
        severity, reason = "minor", f"minor upgrade {prev} -> {installed}"
    else:
        severity, reason = "none", "up_to_date"
    auto_upgradeable = bool(needed and severity == "minor" and not missing)
    return {
        "needed": needed, "severity": severity, "auto_upgradeable": auto_upgradeable,
        "requires_human": bool(needed and not auto_upgradeable),
        "installed_version": installed, "profile_version": prev, "reason": reason,
        "missing_keys": missing, "guide_cmd": "rds setup --report-json", "apply_cmd": "rds setup --upgrade --yes",
    }


def auto_upgrade_profile_if_safe(
    profile_path: str | Path | None = None,
    *,
    current_version: str | None = None,
    allow_dev_branch: bool = False,
) -> dict[str, Any] | None:
    """Silently bump rds_version on minor updates when all guardrails are already present."""
    if not allow_dev_branch and profile_path is None and _is_on_dev_branch():
        return None
    target = Path(profile_path).expanduser() if profile_path is not None else resolve_profile_path()
    if target is None or not target.is_file():
        return None
    raw = fs.read_json_safe(target)
    if raw is None:
        return None
    upg = check_upgrade_reinit(raw, current_version=current_version)
    if not upg.get("auto_upgradeable"):
        return None
    raw["rds_version"] = upg["installed_version"]
    try:
        fs.atomic_write_json(target, raw, indent=2)
    except OSError:
        return None
    _load_cached.cache_clear()
    return {"upgraded": True, "from": upg["profile_version"], "to": upg["installed_version"], "path": str(target)}


def load_profile(path: str | Path | None = None) -> dict[str, Any]:
    resolved_path = Path(path).expanduser() if path is not None else resolve_profile_path()
    base = _load_profile_file(resolved_path)
    override = os.environ.get("RDS_LOCAL_OVERRIDES", "").strip()
    if override:
        local_path = Path(override).expanduser()
    elif "PYTEST_CURRENT_TEST" not in os.environ and "pytest" not in sys.modules:
        local_path = LOCAL_OVERRIDES_FILE
    else:
        local_path = None
    return {**base, **_load_profile_file(local_path)}


def load_harnesses_registry(path: str | Path | None = None) -> dict[str, Any]:
    """Load optional declarative custom harness registry (`~/.rds/harnesses.json`, `rds.harnesses.v1`)."""
    raw_env = os.environ.get("RDS_HARNESSES_FILE", "").strip()
    if path is not None:
        cand = Path(path).expanduser()
    elif raw_env:
        cand = Path(raw_env).expanduser()
    elif "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        return {"schema": "rds.harnesses.v1", "harnesses": {}}
    else:
        cand = HARNESSES_FILE
    obj = fs.read_json_safe(cand, reject_links=True, max_bytes=512 * 1024)
    if not isinstance(obj, dict):
        return {"schema": "rds.harnesses.v1", "harnesses": {}}
    harnesses = obj.get("harnesses") if isinstance(obj.get("harnesses"), dict) else {}
    return {"schema": str(obj.get("schema") or "rds.harnesses.v1"), "harnesses": harnesses}


def resolve_tracekb_root(
    *,
    explicit: str | Path | None = None,
    profile: dict[str, Any] | None = None,
    project_root: Path | None = None,
) -> Path | None:
    """Resolve optional external Reasoning-Trace-KB root with zero hardcoded local paths.

    Precedence: explicit arg > `RDS_TRACEKB_ROOT` env > profile `tracekb_root`/`paths.tracekb` > `.agents/brief.json`.
    Returns None when unconfigured or nonexistent.
    """
    candidates: list[str] = []
    if explicit is not None and str(explicit).strip():
        candidates.append(str(explicit).strip())
    env_val = os.environ.get("RDS_TRACEKB_ROOT", "").strip()
    if env_val:
        candidates.append(env_val)
    prof = profile if isinstance(profile, dict) else load_profile()
    for val in (
        prof.get("tracekb_root"),
        (prof.get("paths") or {}).get("tracekb") if isinstance(prof.get("paths"), dict) else None,
    ):
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())
    if project_root is not None:
        brief = fs.read_json_safe(Path(project_root) / ".agents" / "brief.json") or {}
        if isinstance(brief.get("tracekb_root"), str) and brief["tracekb_root"].strip():
            candidates.append(brief["tracekb_root"].strip())
    for raw in candidates:
        p = Path(raw).expanduser()
        if p.is_dir():
            fs.assert_no_symlink_or_reparse(p)
            return p.resolve()
    return None


def active_gpt_boost(today: object = None) -> dict[str, Any]:
    del today
    boost = load_profile().get("gpt_boost")
    if not isinstance(boost, dict) or boost.get("enabled") is not True:
        return {}

    def positive_int(key: str, default: int) -> int:
        val = boost.get(key, default)
        if isinstance(val, bool) or val is None:
            return default
        try:
            return max(1, int(val))
        except (TypeError, ValueError, OverflowError):
            return default

    return {
        "enabled": True,
        "effort": str(boost.get("effort") or "xhigh").strip() or "xhigh",
        "max_parallel": positive_int("max_parallel", 6),
        "max_rounds": positive_int("max_rounds", 2),
    }


def profile_str(key: str, default: str, *, allow_empty: bool = False) -> str:
    val = load_profile().get(key)
    if isinstance(val, str) and (allow_empty or val != ""):
        return val
    return default


def role_model(role_or_model: str, *, skill: str = "") -> str:
    """Resolve role alias to concrete model ID using optional quota hook, env override, and profile map."""
    raw = (role_or_model or "").strip()
    if not raw:
        return raw
    prof = load_profile()
    low = raw.lower()
    if _QUOTA_SELECT_HOOK is not None and (
        low == "auto"
        or low.startswith("auto:")
        or (
            prof.get("quota_routing") is True
            and raw in ROLE_ALIASES
            and isinstance(prof.get("quota_pools"), dict)
            and prof["quota_pools"]
        )
    ):
        sel = _QUOTA_SELECT_HOOK(raw, profile=prof).get("selected")
        if isinstance(sel, str) and sel.strip():
            return sel.strip()
    skill_models = prof.get("skill_models")
    target = raw
    if skill and raw == "engineering-worker" and isinstance(skill_models, dict):
        mapped_role = skill_models.get(skill)
        if isinstance(mapped_role, str) and mapped_role.strip():
            target = mapped_role.strip()
    env_key = "RDS_MODEL_" + "".join(c if c.isalnum() else "_" for c in target.upper())
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return env_val
    models = prof.get("models")
    if isinstance(models, dict):
        for _ in range(2):
            nxt = models.get(target)
            if isinstance(nxt, str) and nxt.strip() and nxt.strip() != target:
                target = nxt.strip()
            else:
                break
    if (
        target != raw
        and _QUOTA_GATEWAY_HOOK is not None
        and (prof.get("auto_model_freshness") is True or prof.get("auto_upgrade_models") is True)
    ):
        from . import workspace

        _, online = _QUOTA_GATEWAY_HOOK(allow_network=False, fresh_only=True)
        upgraded = workspace.resolve_latest_in_family(target, online)
        if upgraded != target:
            return upgraded
    return target


def workflow_updates_files() -> list[Path]:
    p_path = resolve_profile_path()
    if p_path is None:
        return []
    raw = load_profile().get("workflow_updates")
    rels = [raw] if isinstance(raw, str) else (raw if isinstance(raw, list) else [])
    base = p_path.resolve().parent
    out: list[Path] = []
    for rel in rels:
        if not isinstance(rel, str) or not rel.strip():
            continue
        cand = Path(rel) if Path(rel).is_absolute() else (base / rel)
        if cand.is_file():
            resolved = cand.resolve()
            if resolved not in out:
                out.append(resolved)
    return out


def model_lineage(role_or_model: str, *, skill: str = "") -> str:
    """Return canonical vendor base-model lineage (e.g. 'openai-gpt', 'google-gemini') or '' if unknown."""
    raw = (role_or_model or "").strip()
    if not raw:
        return ""
    concrete = role_model(raw, skill=skill)
    lineages = load_profile().get("lineages")
    if isinstance(lineages, dict):
        for key in (concrete, raw):
            mapped = lineages.get(key)
            if isinstance(mapped, str) and mapped.strip():
                return mapped.strip().lower()
    bare = concrete.split("/")[-1].split(":")[0].strip().lower()
    for prefixes, lineage in _LINEAGE_PREFIXES:
        if bare.startswith(prefixes):
            return lineage
    return ""


def codex_executable() -> list[str]:
    return fs.resolve_node_cli("codex", ("node_modules/@openai/codex/bin/codex.js",), fallback_name=True) or ["codex"]


def claude_executable() -> list[str]:
    return [shutil.which("claude") or "claude"]


def agy_executable() -> list[str]:
    return [shutil.which("agy") or "agy"]


def pi_executable() -> list[str]:
    return fs.resolve_node_cli(
        "pi",
        (
            "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js",
            "node_modules/@earendil-works/pi-coding-agent/dist/cli.js",
        ),
        env_var="RDS_PI_BIN",
        fallback_name=True,
    ) or ["pi"]


def is_unmapped_role(model_or_role: str) -> bool:
    return (model_or_role or "").strip() in ROLE_ALIASES


def _codex_config_path(home: Path | None = None) -> Path | None:
    explicit = os.environ.get("RDS_CODEX_CONFIG", "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_file() else None
    if home is not None:
        p = Path(home) / ".codex" / "config.toml"
        return p if p.is_file() else None
    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        return None
    p = Path.home() / ".codex" / "config.toml"
    return p if p.is_file() else None


@lru_cache(maxsize=8)
def _load_toml_cached(resolved: str, mtime_ns: int) -> dict[str, Any]:
    try:
        data = tomllib.loads(Path(resolved).read_text(encoding="utf-8-sig", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_codex_config(home: Path | None = None) -> dict[str, Any]:
    p = _codex_config_path(home)
    if p is None:
        return {}
    try:
        resolved = p.resolve()
        return _load_toml_cached(str(resolved), resolved.stat().st_mtime_ns)
    except OSError:
        return {}


def _read_dotenv_map(home: Path | None = None) -> dict[str, str]:
    explicit = os.environ.get("RDS_DOTENV_FILE", "").strip()
    if explicit:
        p = Path(explicit).expanduser()
    elif home is not None:
        p = Path(home) / ".env"
    elif "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        return {}
    else:
        p = Path.home() / ".env"
    if not p.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        for raw_line in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip().strip("\"'")
    except OSError:
        return {}
    return out


def openai_http_credentials(home: Path | None = None) -> tuple[str, str, str]:
    """Return (api_key, base_url, default_model) from env, profile, or ~/.env without logging values."""
    dotenv = _read_dotenv_map(home)
    key_env = profile_str("openai_api_key_env", "OPENAI_API_KEY").strip() or "OPENAI_API_KEY"
    url_env = profile_str("openai_base_url_env", "OPENAI_BASE_URL").strip() or "OPENAI_BASE_URL"
    model_env = profile_str("openai_model_env", "OPENAI_MODEL").strip() or "OPENAI_MODEL"
    api_key = os.environ.get(key_env, "").strip() or dotenv.get(key_env, "").strip()
    base_url = (
        os.environ.get(url_env, "").strip()
        or profile_str("openai_base_url", "").strip()
        or dotenv.get(url_env, "").strip()
        or "https://api.openai.com/v1"
    )
    default_model = (
        os.environ.get(model_env, "").strip()
        or profile_str("default_model", "").strip()
        or dotenv.get(model_env, "").strip()
        or "gpt-4o"
    )
    return api_key, base_url, default_model


def detect_provider_backend(*, home: Path | None = None) -> str:
    """Resolve active worker/reviewer backend: magpie | codex | claude | openai-http."""
    for candidate in (
        os.environ.get("RDS_PROVIDER_BACKEND", "").strip().lower(),
        profile_str("provider_backend", "").strip().lower(),
    ):
        if candidate in {"magpie", "codex", "claude", "openai-http"}:
            return candidate
    codex_cfg = load_codex_config(home)
    providers = codex_cfg.get("model_providers")
    if codex_cfg.get("model_provider") == "magpie" or (
        not str(codex_cfg.get("openai_base_url") or "").strip() and isinstance(providers, dict) and "magpie" in providers
    ):
        return "magpie"
    if home is None and ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules):
        return "codex"
    if shutil.which("codex"):
        return "codex"
    if shutil.which("claude"):
        return "claude"
    api_key, _, _ = openai_http_credentials(home)
    return "openai-http" if api_key else "codex"


def resolve_fast_option(fast: bool | None = None, *, profile: dict[str, Any] | None = None) -> bool | None:
    if fast is not None:
        return bool(fast)
    prof = profile if isinstance(profile, dict) else load_profile()
    return bool(prof["codex_fast_mode"]) if isinstance(prof, dict) and isinstance(prof.get("codex_fast_mode"), bool) else None


def resolve_colab_hub_dir(override: Path | str | None = None, *, profile: dict[str, Any] | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    env_dir = (os.environ.get("COLAB_HUB_DIR") or os.environ.get("COLAB_HUB_HOME") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    prof = profile if isinstance(profile, dict) else load_profile()
    prof_dir = str((prof or {}).get("colab_hub_dir") or "").strip()
    if prof_dir:
        return Path(prof_dir).expanduser().resolve()
    return (Path.home() / ".colab-hub").resolve()


# ---------------------------------------------------------------------------
# Local profile creation & safe upgrade (absorbed from bootstrap_profile.py)
# ---------------------------------------------------------------------------

def _auto_detect_frontier_worker(data: dict[str, Any]) -> tuple[str, list[str]]:
    models_map = data.get("models") if isinstance(data.get("models"), dict) else {}
    pools = data.get("quota_pools") if isinstance(data.get("quota_pools"), dict) else {}
    existing_fw = str(models_map.get("frontier-worker") or "").strip()
    existing_pool = [str(x).strip() for x in (pools.get("research") or []) if str(x).strip()]
    if existing_fw and existing_pool:
        return existing_fw, existing_pool
    cands: list[str] = []
    for role in ("frontier-worker", "research-worker", "pi-worker", "independent-reviewer", "engineering-worker"):
        val = str(models_map.get(role) or "").strip()
        if val and val not in cands:
            cands.append(val)
    for tier in ("research", "review", "fast", "coding"):
        for m in (pools.get(tier) or []):
            s = str(m).strip()
            if s and s not in cands:
                cands.append(s)
    if not cands:
        api_key, _, default_m = openai_http_credentials()
        if api_key and default_m:
            cands.append(default_m)
    return existing_fw or (cands[0] if cands else ""), existing_pool or cands[:4]


def _default_resource_guard_fallback() -> dict[str, Any]:
    cpus = max(1, os.cpu_count() or 4)
    return {
        "auto_probed": True, "max_cpu_threads": max(1, cpus // 2), "max_cpu_fraction": 0.50,
        "min_free_cores": min(4, max(1, cpus // 4)), "process_priority": "below_normal",
        "max_vram_fraction": 0.70, "min_free_vram_gb": 4.0, "min_free_ram_gb": 8.0,
    }


def _default_storage_guard() -> dict[str, Any]:
    st_guard = fs.resolve_storage_guard(scan_scratch=False)
    return {
        "auto_probed": True,
        "hot_weights_root": st_guard.get("hot_weights_root", ""),
        "cold_archive_root": st_guard.get("cold_archive_root", ""),
        "system_min_free_gb": st_guard.get("system_min_free_gb", 50.0),
        "system_scratch_max_gb": st_guard.get("system_scratch_max_gb", 5.0),
    }


def write_local_profile(
    profile_path: Path,
    *,
    pointer_path: Path = POINTER_FILE,
    vault: Path | None = None,
    tracekb_root: Path | None = None,
    lead_model: str = "",
    worker_model: str = "",
    provider_backend: str = "",
    dashboard_format: str = "html",
    enable_frontier_brain: bool = False,
    resource_guard: dict[str, Any] | None = None,
    force: bool = False,
) -> tuple[str, Path]:
    """Create ~/.config/rds/profile.json and pointer file without clobbering existing profiles unless forced."""
    if not force and pointer_path.is_file():
        existing = Path(pointer_path.read_text(encoding="utf-8-sig").strip()).expanduser()
        if existing.is_file():
            return "kept", existing
    payload: dict[str, Any] = {
        "id": "local",
        "rds_version": current_rds_version(),
        "dashboard_format": dashboard_format,
        "local_resource_guard": resource_guard or _default_resource_guard_fallback(),
        "storage_guard": _default_storage_guard(),
    }
    if provider_backend.strip() and provider_backend.strip() != "auto":
        payload["provider_backend"] = provider_backend.strip()
    if vault is not None:
        payload["vault"] = vault.resolve().as_posix()
    if tracekb_root is not None:
        payload["tracekb_root"] = tracekb_root.resolve().as_posix()
    models: dict[str, str] = {}
    if lead_model.strip():
        models["lead"] = lead_model.strip()
    if worker_model.strip():
        models["engineering-worker"] = worker_model.strip()
        models.setdefault("frontier-worker", worker_model.strip())
    if models:
        payload["models"] = models
    fw_m, res_pool = _auto_detect_frontier_worker(payload)
    if fw_m:
        payload.setdefault("models", {})["frontier-worker"] = fw_m
        payload.setdefault("models", {}).setdefault("research-worker", fw_m)
    if res_pool:
        payload.setdefault("quota_pools", {})["research"] = res_pool
    if enable_frontier_brain:
        payload["frontier_alignment"] = {
            "enabled": True, "auto_spawn": True, "days": 365, "max_papers": 10,
            "cooldown_sec": 300, "ttl_hours": 12, "auto_save_papers": True,
        }
    fs.atomic_write_json(profile_path, payload, indent=2, fsync=True)
    fs.atomic_write_text(pointer_path, str(profile_path.resolve()) + "\n", encoding="utf-8", newline="\n")
    _load_cached.cache_clear()
    return "written", profile_path.resolve()


def upgrade_local_profile(
    profile_path: Path,
    *,
    pointer_path: Path = POINTER_FILE,
    vault: Path | None = None,
    resource_guard: dict[str, Any] | None = None,
) -> tuple[str, Path, list[str]]:
    """Non-destructively backfill newly introduced guardrails and bump `rds_version` in an existing profile."""
    target = profile_path
    if pointer_path.is_file():
        cand = Path(pointer_path.read_text(encoding="utf-8-sig").strip()).expanduser()
        if cand.is_file():
            target = cand
    if not target.is_file():
        st, out = write_local_profile(target, pointer_path=pointer_path, vault=vault, resource_guard=resource_guard)
        return st, out, ["created_fresh_profile"]
    try:
        loaded = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"profile {target} is corrupt or unreadable ({exc}); refused to overwrite") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"profile {target} root is {type(loaded).__name__} (expected JSON object); refused to overwrite")
    data = dict(loaded)
    added: list[str] = []
    if "local_resource_guard" not in data:
        data["local_resource_guard"] = resource_guard or _default_resource_guard_fallback()
        added.append("local_resource_guard")
    if "storage_guard" not in data:
        data["storage_guard"] = _default_storage_guard()
        added.append("storage_guard")
    if vault is not None and not data.get("vault"):
        data["vault"] = vault.resolve().as_posix()
        added.append("vault")
    fw_m, res_pool = _auto_detect_frontier_worker(data)
    if fw_m and not (isinstance(data.get("models"), dict) and data["models"].get("frontier-worker")):
        data.setdefault("models", {})["frontier-worker"] = fw_m
        added.append(f"models.frontier-worker={fw_m}")
    if res_pool and not (isinstance(data.get("quota_pools"), dict) and data["quota_pools"].get("research")):
        data.setdefault("quota_pools", {})["research"] = res_pool
        added.append("quota_pools.research")
    new_ver = current_rds_version()
    if data.get("rds_version") != new_ver:
        data["rds_version"] = new_ver
        added.append(f"rds_version={new_ver}")
    fs.atomic_write_json(target, data, indent=2, fsync=True)
    _load_cached.cache_clear()
    return "upgraded", target.resolve(), added


rmtree_quiet = fs.rmtree_quiet
make_isolated_dir = fs.make_isolated_dir
isolated_temp_dir = fs.isolated_temp_dir
