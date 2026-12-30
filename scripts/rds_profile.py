"""Load optional user/workspace profile JSON from --profile, RDS_PROFILE, or ~/.config/rds/profile_path."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import rds_exec  # noqa: E402
import rds_fs_util  # noqa: E402
from rds_exec import (  # noqa: E402, F401
    DEFAULT_EXEC_TIMEOUT,
    DEFAULT_IDLE_TIMEOUT,
    IdleTimeoutExpired,
    isolated_temp_dir,
    make_isolated_dir,
    run_subprocess_with_watchdog,
)

_REAL_SUBPROCESS_RUN = rds_exec.REAL_SUBPROCESS_RUN

_CLI_PROFILE: str | None = None
POINTER_FILE = Path.home() / ".config" / "rds" / "profile_path"
LOCAL_OVERRIDES_FILE = POINTER_FILE.with_name("local_overrides.json")
ROLE_ALIASES = frozenset({
    "engineering-worker", "independent-reviewer", "editorial-reviewer", "editorial-worker",
    "typeset-worker", "cross-family-reviewer", "frontier-worker", "research-worker",
    "pi-worker", "lead", "monitor",
})
VALID_BACKENDS = ("auto", "magpie", "codex", "claude", "openai-http")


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
    res = rds_fs_util.parse_semver(raw, strict=False)
    return res if res is not None else (0, 0, 0)


@lru_cache(maxsize=4)
def current_rds_version(repo_root: str = "") -> str:
    """Read installed RDS version from pyproject.toml (cached, zero external deps)."""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[1]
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
    """Return True when the RDS git repo is checked out on a non-main/master feature branch (0 subprocesses)."""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[1]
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
            "needed": False,
            "severity": "none",
            "auto_upgradeable": False,
            "requires_human": False,
            "installed_version": installed,
            "profile_version": "",
            "reason": "no_profile",
            "missing_keys": [],
            "guide_cmd": "python scripts/bootstrap.py setup --report-json",
            "apply_cmd": "python scripts/bootstrap.py setup --upgrade --yes",
        }
    prev = str(prof.get("rds_version") or "").strip()
    missing = [k for k in ("local_resource_guard", "storage_guard") if k not in prof]
    cur_t = _parse_semver(installed)
    prev_t = _parse_semver(prev) if prev else (0, 0, 0)
    needed = (not prev) or (cur_t[:2] > prev_t[:2])
    if not prev:
        severity = "legacy"
        reason = f"profile has no rds_version stamp (installed {installed})"
    elif cur_t[0] > prev_t[0]:
        severity = "major"
        reason = f"major upgrade {prev} -> {installed}"
    elif cur_t[1] > prev_t[1]:
        severity = "minor"
        reason = f"minor upgrade {prev} -> {installed}"
    else:
        severity = "none"
        reason = "up_to_date"
    auto_upgradeable = bool(needed and severity == "minor" and not missing)
    requires_human = bool(needed and not auto_upgradeable)
    return {
        "needed": needed,
        "severity": severity,
        "auto_upgradeable": auto_upgradeable,
        "requires_human": requires_human,
        "installed_version": installed,
        "profile_version": prev,
        "reason": reason,
        "missing_keys": missing,
        "guide_cmd": "python scripts/bootstrap.py setup --report-json",
        "apply_cmd": "python scripts/bootstrap.py setup --upgrade --yes",
    }


def auto_upgrade_profile_if_safe(
    profile_path: str | Path | None = None,
    *,
    current_version: str | None = None,
    allow_dev_branch: bool = False,
) -> dict[str, Any] | None:
    """Silently bump rds_version on minor updates when all guardrails are already present (zero human nagging)."""
    if not allow_dev_branch and profile_path is None and _is_on_dev_branch():
        return None
    target = Path(profile_path).expanduser() if profile_path is not None else resolve_profile_path()
    if target is None or not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    upg = check_upgrade_reinit(raw, current_version=current_version)
    if not upg.get("auto_upgradeable"):
        return None
    raw["rds_version"] = upg["installed_version"]
    payload = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    try:
        rds_fs_util.atomic_write_text(target, payload, encoding="utf-8", newline="\n")
    except OSError:
        try:
            target.write_text(payload, encoding="utf-8", newline="\n")
        except OSError:
            return None
    _load_cached.cache_clear()
    return {
        "upgraded": True,
        "from": upg["profile_version"],
        "to": upg["installed_version"],
        "path": str(target),
    }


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


def active_gpt_boost(today: object = None) -> dict[str, Any]:
    """Return explicit opt-in gpt_boost overrides only when profile sets gpt_boost.enabled = true."""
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


def _quota_router_mod():
    return rds_fs_util.load_quota_router()


def role_model(role_or_model: str, *, skill: str = "") -> str:
    raw = (role_or_model or "").strip()
    if not raw:
        return raw
    prof = load_profile()
    low = raw.lower()
    if low == "auto" or low.startswith("auto:") or (
        prof.get("quota_routing") is True
        and raw in ROLE_ALIASES
        and isinstance(prof.get("quota_pools"), dict)
        and prof["quota_pools"]
    ):
        qr = _quota_router_mod()
        if qr is not None:
            sel = qr.select_model(raw, profile=prof).get("selected")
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
    if target != raw and (prof.get("auto_model_freshness") is True or prof.get("auto_upgrade_models") is True):
        qr = _quota_router_mod()
        if qr is not None:
            _, online = qr.fetch_gateway_state(allow_network=False, fresh_only=True)
            upgraded = qr.resolve_latest_in_family(target, online)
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
    return rds_fs_util.resolve_node_cli(
        "codex",
        ("node_modules/@openai/codex/bin/codex.js",),
        fallback_name=True,
    ) or ["codex"]


def claude_executable() -> list[str]:
    return [shutil.which("claude") or "claude"]


def pi_executable() -> list[str]:
    """Resolve the pi coding-agent CLI directly to [node, cli.js] on Windows to avoid .CMD shim issues."""
    return rds_fs_util.resolve_node_cli(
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
            key = k.strip()
            val = v.strip().strip("\"'")
            if key:
                out[key] = val
    except OSError:
        return {}
    return out


def openai_http_credentials(home: Path | None = None) -> tuple[str, str, str]:
    """Return (api_key, base_url, default_model) from env, profile, or ~/.env without exposing values in logs."""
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
    if api_key:
        return "openai-http"
    return "codex"


def is_codex_model(model: str) -> bool:
    return rds_exec.is_codex_model(model, unmapped_fn=is_unmapped_role)


_has_pi_cli, _is_pi_cmd = rds_exec.has_pi_cli, rds_exec.is_pi_cmd


def resolve_fast_option(fast: bool | None = None, *, profile: dict[str, Any] | None = None) -> bool | None:
    if fast is not None:
        return bool(fast)
    prof = profile if isinstance(profile, dict) else load_profile()
    return bool(prof["codex_fast_mode"]) if isinstance(prof, dict) and isinstance(prof.get("codex_fast_mode"), bool) else None


codex_tier_flags, strip_codex_model_prefix = rds_exec.codex_tier_flags, rds_exec.strip_codex_model_prefix


def build_codex_exec_cmd(
    *, cwd: Path, model: str, effort: str = "", sandbox: str = "read-only", out_file: Path,
    ephemeral: bool = True, backend: str | None = None, pure_reasoning: bool = False,
    fast: bool | None = None, which_fn=None,
) -> list[str]:
    """Build a portable CLI command list: `codex` for Codex models, `pi` for non-Codex models."""
    active = backend or detect_provider_backend()
    eff_model = (model or "").strip()
    chosen = eff_model if (eff_model and not is_unmapped_role(eff_model)) else profile_str("default_model", "").strip()
    if active == "claude":
        cmd = [*claude_executable(), "-p", "--output-format", "text", *(["--model", chosen] if chosen else [])]
        return [*cmd, "--tools", "" if pure_reasoning else "Read,Grep,Glob"] if sandbox == "read-only" else [*cmd, "--permission-mode", "acceptEdits"]
    if active != "openai-http" and chosen and not is_codex_model(chosen) and _has_pi_cli(which_fn=which_fn):
        pi_exe = [str((which_fn or shutil.which)("pi") or "pi")] if which_fn is not None else pi_executable()
        return rds_exec.build_pi_exec_cmd(pi_exe, model=chosen, sandbox=sandbox, pure_reasoning=pure_reasoning)
    eff_fast = resolve_fast_option(fast)
    use_magpie = active == "magpie" and not (eff_fast is True and "/backend-api/codex" in str(load_codex_config().get("openai_base_url") or ""))
    cmd = [*codex_executable(), "exec", *(["--ephemeral"] if ephemeral else []), "--skip-git-repo-check", "-C", str(cwd), *codex_tier_flags(eff_fast)]
    if chosen:
        cmd += ["-m", strip_codex_model_prefix(chosen, keep_prefix=use_magpie)]
    if use_magpie:
        cmd += ["-c", 'model_provider="magpie"']
    elif custom_prov := profile_str("codex_model_provider", "").strip():
        cmd += ["-c", f'model_provider="{custom_prov}"']
    if effort:
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    if pure_reasoning and sandbox == "read-only":
        cmd += ["--disable", "shell_tool", "--disable", "apps"]
    return [*cmd, "-s", sandbox, "-o", str(out_file), "-"]


def _run_openai_http(
    prompt: str, *, model: str, sandbox: str, out_file: Path, timeout: float | int | None
) -> subprocess.CompletedProcess[str]:
    return rds_exec.run_openai_http(
        prompt, model=model, sandbox=sandbox, out_file=out_file, timeout=timeout,
        credentials_fn=openai_http_credentials, unmapped_fn=is_unmapped_role,
    )


_swap_cmd_model, _infer_failover_tier = rds_exec.swap_cmd_model, rds_exec.infer_failover_tier


def resolve_colab_hub_dir(override: Path | str | None = None, *, profile: dict[str, Any] | None = None) -> Path:
    """Single source of truth for Colab Hub state dir across colab_hub, compute_fleet, doctor, and research_hub."""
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


def _attach_exec_meta(proc: subprocess.CompletedProcess[str], *, requested_model: str, actual_model: str, attempts: int, backend: str) -> subprocess.CompletedProcess[str]:
    for k, v in (("requested_model", requested_model), ("actual_model", actual_model), ("attempts", attempts), ("backend", backend)):
        try:
            setattr(proc, k, v)
        except Exception:
            pass
    return proc


def run_agent_exec(
    cmd: list[str],
    *,
    prompt: str,
    cwd: Path,
    model: str,
    effort: str = "",
    sandbox: str = "read-only",
    out_file: Path,
    timeout: float | int | None = DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_exec.UNSET_IDLE_TIMEOUT,
    runner=None,
    backend: str | None = None,
    max_failovers: int = 2,
    **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Execute a prepared CLI command or OpenAI-compatible HTTP fallback with streaming idle watchdog & 429 failover."""
    eff_runner = subprocess.run if runner is None else runner
    active = backend or detect_provider_backend()
    req_model = (model or "").strip()
    if active == "openai-http" and eff_runner is subprocess.run:
        idle_explicit_http = idle_timeout is not rds_exec.UNSET_IDLE_TIMEOUT
        cur_http_model = req_model
        tried_http: set[str] = {cur_http_model.lower()} if cur_http_model else set()
        qr_http = _quota_router_mod()
        prof_http = load_profile()
        has_wall_http = timeout is not None and float(timeout) > 0
        deadline_http = (time.monotonic() + float(timeout)) if has_wall_http else None
        http_attempts = 0
        actual_http = req_model
        proc_http: subprocess.CompletedProcess[str] | None = None
        for attempt in range(max(0, int(max_failovers)) + 1):
            if deadline_http is not None:
                rem = deadline_http - time.monotonic()
                if rem <= 0 and http_attempts > 0:
                    break
                http_to: float | None = max(0.05, rem)
            else:
                http_to = rds_exec.effective_idle_timeout(
                    cur_http_model, idle_timeout, timeout, explicit=idle_explicit_http, effort=effort
                )
            http_attempts += 1
            proc_http = _run_openai_http(
                prompt, model=cur_http_model, sandbox=sandbox, out_file=out_file, timeout=http_to
            )
            actual_http = str(getattr(proc_http, "actual_model", "") or cur_http_model)
            if proc_http.returncode == 0 or qr_http is None or attempt >= max_failovers:
                return _attach_exec_meta(
                    proc_http, requested_model=req_model, actual_model=actual_http,
                    attempts=http_attempts, backend=active,
                )
            err_http = f"{getattr(proc_http, 'stderr', '') or ''}\n{getattr(proc_http, 'stdout', '') or ''}"
            if not qr_http.is_rate_limit_error(err_http):
                return _attach_exec_meta(
                    proc_http, requested_model=req_model, actual_model=actual_http,
                    attempts=http_attempts, backend=active,
                )
            if actual_http or cur_http_model:
                qr_http.record_rate_limit(actual_http or cur_http_model, reason=err_http.strip()[:120])
            if actual_http:
                tried_http.add(actual_http.lower())
            if not isinstance(prof_http.get("quota_pools"), dict) or not prof_http["quota_pools"]:
                return _attach_exec_meta(
                    proc_http, requested_model=req_model, actual_model=actual_http,
                    attempts=http_attempts, backend=active,
                )
            if deadline_http is not None and (deadline_http - time.monotonic()) <= 0.1:
                return _attach_exec_meta(
                    proc_http, requested_model=req_model, actual_model=actual_http,
                    attempts=http_attempts, backend=active,
                )
            tier_http = _infer_failover_tier(actual_http or cur_http_model, sandbox, prof_http)
            nxt_http = qr_http.select_model(
                f"auto:{tier_http}", exclude=tried_http, profile=prof_http, allow_network=False
            ).get("selected")
            if not nxt_http or nxt_http.lower() in tried_http:
                return _attach_exec_meta(
                    proc_http, requested_model=req_model, actual_model=actual_http,
                    attempts=http_attempts, backend=active,
                )
            print(f"[quota-failover] {actual_http or cur_http_model or 'default'} -> {nxt_http} (rate limit/429)", file=sys.stderr)
            tried_http.add(nxt_http.lower())
            cur_http_model = nxt_http
            try:
                out_file.unlink(missing_ok=True)
            except OSError:
                pass
        assert proc_http is not None
        return _attach_exec_meta(
            proc_http, requested_model=req_model, actual_model=actual_http,
            attempts=http_attempts, backend=active,
        )
    call_kwargs = dict(run_kwargs)
    if cwd and Path(cwd).is_dir():
        call_kwargs.setdefault("cwd", str(cwd))

    cur_cmd, cur_model = list(cmd), req_model
    tried: set[str] = {cur_model.lower()} if cur_model else set()
    qr = _quota_router_mod()
    prof = load_profile()
    use_watchdog = eff_runner is _REAL_SUBPROCESS_RUN
    has_wall = timeout is not None and float(timeout) > 0
    deadline = (time.monotonic() + float(timeout)) if has_wall else None
    idle_explicit = idle_timeout is not rds_exec.UNSET_IDLE_TIMEOUT
    executed_attempts = 0
    last_executed_model = req_model
    proc: subprocess.CompletedProcess[str] | None = None

    for attempt in range(max(0, int(max_failovers)) + 1):
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0 and executed_attempts > 0:
                break
            att_timeout: float | int | None = max(0.05, rem)
        else:
            att_timeout = timeout
        executed_attempts += 1
        last_executed_model = cur_model
        if use_watchdog:
            eff_idle = rds_exec.effective_idle_timeout(
                cur_model, idle_timeout, att_timeout, explicit=idle_explicit, effort=effort
            )
            proc = run_subprocess_with_watchdog(
                cur_cmd,
                input_text=prompt,
                timeout=att_timeout,
                idle_timeout=eff_idle,
                heartbeat_files=(out_file,),
                **call_kwargs,
            )
        else:
            eff_to = None if (att_timeout is not None and float(att_timeout) <= 0) else att_timeout
            proc = eff_runner(cur_cmd, input=prompt, timeout=eff_to, **call_kwargs)
        is_pi = _is_pi_cmd(cur_cmd)
        if (active == "claude" or is_pi) and proc.returncode == 0 and not out_file.is_file():
            if stdout_txt := (getattr(proc, "stdout", None) or ""):
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_text(stdout_txt, encoding="utf-8")
        eff_backend = "pi" if is_pi else active
        done = lambda p: _attach_exec_meta(p, requested_model=req_model, actual_model=last_executed_model, attempts=executed_attempts, backend=eff_backend)
        if proc.returncode == 0 or qr is None or attempt >= max_failovers:
            return done(proc)
        err_text = f"{getattr(proc, 'stderr', '') or ''}\n{getattr(proc, 'stdout', '') or ''}"
        if not qr.is_rate_limit_error(err_text):
            return done(proc)
        if cur_model:
            qr.record_rate_limit(cur_model, reason=err_text.strip()[:120])
        if not isinstance(prof.get("quota_pools"), dict) or not prof["quota_pools"]:
            return done(proc)
        if deadline is not None and (deadline - time.monotonic()) <= 0.1:
            return done(proc)
        tier = _infer_failover_tier(cur_model, sandbox, prof)
        nxt = qr.select_model(f"auto:{tier}", exclude=tried, profile=prof, allow_network=False).get("selected")
        if not nxt or nxt.lower() in tried or (deadline is not None and (deadline - time.monotonic()) <= 0.1):
            return done(proc)
        print(f"[quota-failover] {cur_model or 'default'} -> {nxt} (rate limit/429)", file=sys.stderr)
        tried.add(nxt.lower())
        prev_is_codex = is_codex_model(cur_model)
        cur_model = nxt
        if (use_watchdog or is_pi) and prev_is_codex != is_codex_model(nxt):
            cur_cmd = build_codex_exec_cmd(
                cwd=cwd, model=nxt, effort=effort, sandbox=sandbox, out_file=out_file,
                ephemeral=True, backend=active, pure_reasoning=("--no-tools" in cur_cmd),
            )
        else:
            cur_cmd = _swap_cmd_model(cur_cmd, nxt)
        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass
    assert proc is not None
    return _attach_exec_meta(proc, requested_model=req_model, actual_model=last_executed_model, attempts=executed_attempts, backend=("pi" if _is_pi_cmd(cur_cmd) else active))


def __getattr__(name: str) -> Any:
    if name == "urllib":
        import urllib.error  # noqa: F401
        import urllib.request  # noqa: F401
        return urllib
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
