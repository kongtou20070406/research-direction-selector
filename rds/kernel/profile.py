"""Config-only user/workspace profile, CLI executable lookup, and role-model resolution (`rds.kernel.profile`)."""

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
    "typeset-worker", "cross-family-reviewer", "frontier-worker", "research-worker", "pi-worker", "lead", "monitor",
})
VALID_BACKENDS = ("auto", "magpie", "codex", "claude", "openai-http")
_LINEAGE_PREFIXES = (
    (("gpt-", "o1", "o3", "o4", "codex", "chatgpt"), "openai-gpt"), (("gemini-", "gemma-"), "google-gemini"),
    (("claude-",), "anthropic-claude"), (("deepseek-",), "deepseek"), (("qwen",), "alibaba-qwen"),
    (("glm-",), "zhipu-glm"), (("kimi", "moonshot"), "moonshot-kimi"), (("llama",), "meta-llama"),
    (("mistral", "codestral"), "mistral"), (("step-",), "stepfun"),
)
_QUOTA_SELECT_HOOK: Callable[..., dict[str, Any]] | None = None
_QUOTA_GATEWAY_HOOK: Callable[..., tuple[Any, set[str]]] | None = None


def _in_pytest() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules


def register_quota_hooks(*, select_model_fn: Callable[..., dict[str, Any]] | None = None, fetch_gateway_fn: Callable[..., tuple[Any, set[str]]] | None = None) -> None:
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
    if not raw and not _in_pytest() and POINTER_FILE.is_file():
        try:
            raw = POINTER_FILE.read_text(encoding="utf-8-sig").strip()
        except OSError:
            raw = ""
    return p if (raw and (p := Path(raw).expanduser()).is_file()) else None


@lru_cache(maxsize=16)
def _load_cached(resolved: str, mtime_ns: int, fmt: str = "json") -> dict[str, Any]:
    if not resolved:
        return {}
    try:
        txt = Path(resolved).read_text(encoding="utf-8-sig", errors="ignore" if fmt == "toml" else "strict")
        data = tomllib.loads(txt) if fmt == "toml" else json.loads(txt)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_file(path: Path | None, fmt: str = "json") -> dict[str, Any]:
    if path is None:
        return {}
    try:
        res = path.resolve()
        return _load_cached(str(res), res.stat().st_mtime_ns, fmt)
    except OSError:
        return {}


@lru_cache(maxsize=4)
def current_rds_version(repo_root: str = "") -> str:
    pp = (Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]) / "pyproject.toml"
    if pp.is_file():
        try:
            if ver := str(((tomllib.loads(pp.read_text(encoding="utf-8-sig")).get("project") or {}).get("version")) or "").strip():
                return ver
        except Exception:
            pass
    return "0.0.0"


def _is_on_dev_branch(repo_root: str | Path | None = None) -> bool:
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
    dot_git = root / ".git"
    head_f = dot_git / "HEAD" if dot_git.is_dir() else None
    if head_f is None and dot_git.is_file():
        try:
            if (raw := dot_git.read_text(encoding="utf-8", errors="replace").strip()).lower().startswith("gitdir:"):
                gd = Path(raw.split(":", 1)[1].strip())
                head_f = (gd if gd.is_absolute() else (root / gd).resolve()) / "HEAD"
        except OSError:
            return False
    try:
        head = head_f.read_text(encoding="utf-8", errors="replace").strip() if (head_f and head_f.is_file()) else ""
    except OSError:
        return False
    return head.startswith("ref: refs/heads/") and head[16:].strip() not in ("", "main", "master")


def check_upgrade_reinit(profile: dict[str, Any] | None = None, *, current_version: str | None = None) -> dict[str, Any]:
    prof = load_profile() if profile is None else (profile if isinstance(profile, dict) else {})
    inst = str(current_version or current_rds_version()).strip()
    base = {"installed_version": inst, "guide_cmd": "rds setup --report-json", "apply_cmd": "rds setup --upgrade --yes"}
    if not prof:
        return {**base, "needed": False, "severity": "none", "auto_upgradeable": False, "requires_human": False, "profile_version": "", "reason": "no_profile", "missing_keys": []}
    prev, missing = str(prof.get("rds_version") or "").strip(), [k for k in ("local_resource_guard", "storage_guard") if k not in prof]
    ct, pt = (fs.parse_semver(inst) or (0, 0, 0)), ((fs.parse_semver(prev) or (0, 0, 0)) if prev else (0, 0, 0))
    needed = (not prev) or (ct[:2] > pt[:2])
    sev, rsn = (
        ("legacy", f"profile has no rds_version stamp (installed {inst})") if not prev
        else (("major", f"major upgrade {prev} -> {inst}") if ct[0] > pt[0]
              else (("minor", f"minor upgrade {prev} -> {inst}") if ct[1] > pt[1] else ("none", "up_to_date")))
    )
    auto_ok = bool(needed and sev == "minor" and not missing)
    return {
        **base, "needed": needed, "severity": sev, "auto_upgradeable": auto_ok,
        "requires_human": bool(needed and not auto_ok), "profile_version": prev, "reason": rsn, "missing_keys": missing,
    }


def auto_upgrade_profile_if_safe(profile_path: str | Path | None = None, *, current_version: str | None = None, allow_dev_branch: bool = False) -> dict[str, Any] | None:
    if not allow_dev_branch and profile_path is None and _is_on_dev_branch():
        return None
    target = Path(profile_path).expanduser() if profile_path is not None else resolve_profile_path()
    if target is None or not target.is_file() or (raw := fs.read_json_safe(target)) is None:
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
    res_p = Path(path).expanduser() if path is not None else resolve_profile_path()
    ov = os.environ.get("RDS_LOCAL_OVERRIDES", "").strip()
    local_p = Path(ov).expanduser() if ov else (None if _in_pytest() else LOCAL_OVERRIDES_FILE)
    return {**_load_file(res_p), **_load_file(local_p)}


def active_gpt_boost(today: object = None) -> dict[str, Any]:
    del today
    boost = load_profile().get("gpt_boost")
    if not isinstance(boost, dict) or boost.get("enabled") is not True:
        return {}
    def _pos(k: str, d: int) -> int:
        v = boost.get(k, d)
        try:
            return d if (isinstance(v, bool) or v is None) else max(1, int(v))
        except (TypeError, ValueError, OverflowError):
            return d
    return {"enabled": True, "effort": str(boost.get("effort") or "xhigh").strip() or "xhigh", "max_parallel": _pos("max_parallel", 6), "max_rounds": _pos("max_rounds", 2)}


def profile_str(key: str, default: str, *, allow_empty: bool = False) -> str:
    val = load_profile().get(key)
    return val if (isinstance(val, str) and (allow_empty or val != "")) else default


def role_model(role_or_model: str, *, skill: str = "") -> str:
    if not (raw := (role_or_model or "").strip()):
        return raw
    prof, low = load_profile(), raw.lower()
    q_on = prof.get("quota_routing") is True and raw in ROLE_ALIASES and isinstance(prof.get("quota_pools"), dict) and prof["quota_pools"]
    if _QUOTA_SELECT_HOOK is not None and (low == "auto" or low.startswith("auto:") or q_on):
        if isinstance(sel := _QUOTA_SELECT_HOOK(raw, profile=prof).get("selected"), str) and sel.strip():
            return sel.strip()
    target = raw
    if skill and raw == "engineering-worker" and isinstance(sm := prof.get("skill_models"), dict) and isinstance(mp := sm.get(skill), str) and mp.strip():
        target = mp.strip()
    if env_val := os.environ.get("RDS_MODEL_" + "".join(c if c.isalnum() else "_" for c in target.upper()), "").strip():
        return env_val
    if isinstance(models := prof.get("models"), dict):
        for _ in range(2):
            if isinstance(nxt := models.get(target), str) and nxt.strip() and nxt.strip() != target:
                target = nxt.strip()
            else:
                break
    if target != raw and _QUOTA_GATEWAY_HOOK is not None and (prof.get("auto_model_freshness") is True or prof.get("auto_upgrade_models") is True):
        from . import workspace
        _, online = _QUOTA_GATEWAY_HOOK(allow_network=False, fresh_only=True)
        return workspace.resolve_latest_in_family(target, online)
    return target


def model_lineage(role_or_model: str, *, skill: str = "") -> str:
    if not (raw := (role_or_model or "").strip()):
        return ""
    concrete = role_model(raw, skill=skill)
    if isinstance(lin := load_profile().get("lineages"), dict):
        for k in (concrete, raw):
            if isinstance(mp := lin.get(k), str) and mp.strip():
                return mp.strip().lower()
    bare = concrete.split("/")[-1].split(":")[0].strip().lower()
    return next((lineage for pfxs, lineage in _LINEAGE_PREFIXES if bare.startswith(pfxs)), "")


def codex_executable() -> list[str]:
    return fs.resolve_node_cli("codex", ("node_modules/@openai/codex/bin/codex.js",), fallback_name=True) or ["codex"]


def claude_executable() -> list[str]:
    return [shutil.which("claude") or "claude"]


def agy_executable() -> list[str]:
    return [shutil.which("agy") or "agy"]


def pi_executable() -> list[str]:
    rels = ("node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js", "node_modules/@earendil-works/pi-coding-agent/dist/cli.js")
    return fs.resolve_node_cli("pi", rels, env_var="RDS_PI_BIN", fallback_name=True) or ["pi"]


def is_unmapped_role(model_or_role: str) -> bool:
    return (model_or_role or "").strip() in ROLE_ALIASES


def _home_file(env_var: str, rel: tuple[str, ...], home: Path | None) -> Path | None:
    if explicit := os.environ.get(env_var, "").strip():
        return Path(explicit).expanduser()
    if home is not None:
        return Path(home).joinpath(*rel)
    return None if _in_pytest() else Path.home().joinpath(*rel)


def load_codex_config(home: Path | None = None) -> dict[str, Any]:
    p = _home_file("RDS_CODEX_CONFIG", (".codex", "config.toml"), home)
    return _load_file(p, "toml") if (p is not None and p.is_file()) else {}


def _read_dotenv_map(home: Path | None = None) -> dict[str, str]:
    p = _home_file("RDS_DOTENV_FILE", (".env",), home)
    if p is None or not p.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        for raw_ln in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            if (ln := raw_ln.strip()) and not ln.startswith("#") and "=" in ln:
                k, v = (ln[7:].strip() if ln.startswith("export ") else ln).split("=", 1)
                if k.strip():
                    out[k.strip()] = v.strip().strip("\"'")
    except OSError:
        return {}
    return out


def openai_http_credentials(home: Path | None = None) -> tuple[str, str, str]:
    dotenv = _read_dotenv_map(home)
    ke = profile_str("openai_api_key_env", "OPENAI_API_KEY").strip() or "OPENAI_API_KEY"
    ue = profile_str("openai_base_url_env", "OPENAI_BASE_URL").strip() or "OPENAI_BASE_URL"
    me = profile_str("openai_model_env", "OPENAI_MODEL").strip() or "OPENAI_MODEL"
    key = os.environ.get(ke, "").strip() or dotenv.get(ke, "").strip()
    url = os.environ.get(ue, "").strip() or profile_str("openai_base_url", "").strip() or dotenv.get(ue, "").strip() or "https://api.openai.com/v1"
    mdl = os.environ.get(me, "").strip() or profile_str("default_model", "").strip() or dotenv.get(me, "").strip() or "gpt-4o"
    return key, url, mdl


def detect_provider_backend(*, home: Path | None = None) -> str:
    for cand in (os.environ.get("RDS_PROVIDER_BACKEND", "").strip().lower(), profile_str("provider_backend", "").strip().lower()):
        if cand in {"magpie", "codex", "claude", "openai-http"}:
            return cand
    cfg = load_codex_config(home)
    mp_map = isinstance(cfg.get("model_providers"), dict) and "magpie" in cfg["model_providers"]
    if cfg.get("model_provider") == "magpie" or (not str(cfg.get("openai_base_url") or "").strip() and mp_map):
        return "magpie"
    if home is None and _in_pytest():
        return "codex"
    for cli_n in ("codex", "claude"):
        if shutil.which(cli_n):
            return cli_n
    return "openai-http" if openai_http_credentials(home)[0] else "codex"


def resolve_fast_option(fast: bool | None = None, *, profile: dict[str, Any] | None = None) -> bool | None:
    if fast is not None:
        return bool(fast)
    prof = profile if isinstance(profile, dict) else load_profile()
    return bool(prof["codex_fast_mode"]) if isinstance(prof, dict) and isinstance(prof.get("codex_fast_mode"), bool) else None


def resolve_colab_hub_dir(override: Path | str | None = None, *, profile: dict[str, Any] | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    prof = profile if isinstance(profile, dict) else load_profile()
    raw = (os.environ.get("COLAB_HUB_DIR") or os.environ.get("COLAB_HUB_HOME") or "").strip() or str(prof.get("colab_hub_dir") or "").strip()
    return Path(raw).expanduser().resolve() if raw else (Path.home() / ".colab-hub").resolve()


def _auto_detect_frontier_worker(data: dict[str, Any]) -> tuple[str, list[str]]:
    mm, pools = (data.get("models") if isinstance(data.get("models"), dict) else {}), (data.get("quota_pools") if isinstance(data.get("quota_pools"), dict) else {})
    efw, epool = str(mm.get("frontier-worker") or "").strip(), [str(x).strip() for x in (pools.get("research") or []) if str(x).strip()]
    if efw and epool:
        return efw, epool
    cands = [c for c in dict.fromkeys([
        *(str(mm.get(r) or "").strip() for r in ("frontier-worker", "research-worker", "pi-worker", "independent-reviewer", "engineering-worker")),
        *(str(m).strip() for t in ("research", "review", "fast", "coding") for m in (pools.get(t) or [])),
    ]) if c]
    if not cands:
        api_key, _, dm = openai_http_credentials()
        if api_key and dm:
            cands.append(dm)
    return efw or (cands[0] if cands else ""), epool or cands[:4]


def _default_resource_guard_fallback() -> dict[str, Any]:
    cpus = max(1, os.cpu_count() or 4)
    return {
        "auto_probed": True, "max_cpu_threads": max(1, cpus // 2), "max_cpu_fraction": 0.50,
        "min_free_cores": min(4, max(1, cpus // 4)), "process_priority": "below_normal",
        "max_vram_fraction": 0.70, "min_free_vram_gb": 4.0, "min_free_ram_gb": 8.0,
    }


def _default_storage_guard() -> dict[str, Any]:
    sg = fs.resolve_storage_guard(scan_scratch=False)
    return {
        "auto_probed": True, "hot_weights_root": sg.get("hot_weights_root", ""),
        "cold_archive_root": sg.get("cold_archive_root", ""),
        "system_min_free_gb": sg.get("system_min_free_gb", 50.0), "system_scratch_max_gb": sg.get("system_scratch_max_gb", 5.0),
    }


def write_local_profile(
    profile_path: Path, *, pointer_path: Path = POINTER_FILE, vault: Path | None = None,
    tracekb_root: Path | None = None, lead_model: str = "", worker_model: str = "",
    provider_backend: str = "", dashboard_format: str = "html", enable_frontier_brain: bool = False,
    resource_guard: dict[str, Any] | None = None, force: bool = False,
) -> tuple[str, Path]:
    if not force and pointer_path.is_file() and (ex := Path(pointer_path.read_text(encoding="utf-8-sig").strip()).expanduser()).is_file():
        return "kept", ex
    payload: dict[str, Any] = {
        "id": "local", "rds_version": current_rds_version(), "dashboard_format": dashboard_format,
        "local_resource_guard": resource_guard or _default_resource_guard_fallback(), "storage_guard": _default_storage_guard(),
        **({"provider_backend": pb} if (pb := provider_backend.strip()) and pb != "auto" else {}),
        **({"vault": vault.resolve().as_posix()} if vault is not None else {}),
        **({"tracekb_root": tracekb_root.resolve().as_posix()} if tracekb_root is not None else {}),
    }
    models = {
        **({"lead": lead_model.strip()} if lead_model.strip() else {}),
        **({"engineering-worker": worker_model.strip(), "frontier-worker": worker_model.strip()} if worker_model.strip() else {}),
    }
    if models:
        payload["models"] = models
    fw_m, res_pool = _auto_detect_frontier_worker(payload)
    if fw_m:
        payload.setdefault("models", {})["frontier-worker"] = fw_m
        payload["models"].setdefault("research-worker", fw_m)
    if res_pool:
        payload.setdefault("quota_pools", {})["research"] = res_pool
    if enable_frontier_brain:
        payload["frontier_alignment"] = {"enabled": True, "auto_spawn": True, "days": 365, "max_papers": 10, "cooldown_sec": 300, "ttl_hours": 12, "auto_save_papers": True}
    fs.atomic_write_json(profile_path, payload, indent=2, fsync=True)
    fs.atomic_write_text(pointer_path, str(profile_path.resolve()) + "\n", encoding="utf-8", newline="\n")
    _load_cached.cache_clear()
    return "written", profile_path.resolve()


def upgrade_local_profile(
    profile_path: Path, *, pointer_path: Path = POINTER_FILE, vault: Path | None = None, resource_guard: dict[str, Any] | None = None,
) -> tuple[str, Path, list[str]]:
    target = Path(pointer_path.read_text(encoding="utf-8-sig").strip()).expanduser() if pointer_path.is_file() else profile_path
    if not target.is_file():
        target = profile_path
    if not target.is_file():
        st, out = write_local_profile(target, pointer_path=pointer_path, vault=vault, resource_guard=resource_guard)
        return st, out, ["created_fresh_profile"]
    try:
        loaded = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"profile {target} is corrupt or unreadable ({exc}); refused to overwrite") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"profile {target} root is {type(loaded).__name__} (expected JSON object); refused to overwrite")
    data, added = dict(loaded), []
    for k, fn in (("local_resource_guard", lambda: resource_guard or _default_resource_guard_fallback()), ("storage_guard", _default_storage_guard)):
        if k not in data:
            data[k] = fn()
            added.append(k)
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
    if data.get("rds_version") != (nv := current_rds_version()):
        data["rds_version"] = nv
        added.append(f"rds_version={nv}")
    fs.atomic_write_json(target, data, indent=2, fsync=True)
    _load_cached.cache_clear()
    return "upgraded", target.resolve(), added


rmtree_quiet, make_isolated_dir, isolated_temp_dir = fs.rmtree_quiet, fs.make_isolated_dir, fs.isolated_temp_dir
