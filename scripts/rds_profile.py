"""Load optional user/workspace profile JSON from --profile, RDS_PROFILE, or ~/.config/rds/profile_path."""

from __future__ import annotations

import contextlib
import hashlib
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
import tomllib
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Any

_CLI_PROFILE: str | None = None
POINTER_FILE = Path.home() / ".config" / "rds" / "profile_path"
LOCAL_OVERRIDES_FILE = POINTER_FILE.with_name("local_overrides.json")
ROLE_ALIASES = frozenset({
    "engineering-worker",
    "independent-reviewer",
    "editorial-reviewer",
    "editorial-worker",
    "typeset-worker",
    "cross-family-reviewer",
    "frontier-worker",
    "research-worker",
    "pi-worker",
    "lead",
    "monitor",
})
VALID_BACKENDS = ("auto", "magpie", "codex", "claude", "openai-http")
DEFAULT_EXEC_TIMEOUT = 1800
DEFAULT_IDLE_TIMEOUT = 300
_REAL_SUBPROCESS_RUN = subprocess.run


class IdleTimeoutExpired(subprocess.TimeoutExpired):
    """Raised when a subprocess produces no stdout/stderr/heartbeat activity for `idle_timeout` seconds."""

    def __init__(self, cmd: Any, idle_timeout: float, *, elapsed: float = 0.0, output: Any = None, stderr: Any = None):
        super().__init__(cmd, idle_timeout, output=output, stderr=stderr)
        self.idle_timeout = float(idle_timeout)
        self.elapsed = float(elapsed)

    def __str__(self) -> str:
        return f"Command {self.cmd!r} stalled with no output for {self.idle_timeout:g}s (elapsed {self.elapsed:.1f}s)"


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
    parts = [int(x) for x in str(raw or "").strip().lstrip("vV").split(".")[:3] if x.isdigit()]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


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
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        tmp.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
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


def profile_id() -> str:
    p = resolve_profile_path()
    if p is None:
        return "public"
    sha = hashlib.sha256(str(p.resolve()).encode("utf-8")).hexdigest()[:8]
    prof = load_profile()
    pid = prof.get("id")
    if isinstance(pid, str) and pid.strip():
        slug = "".join(c if (c.isalnum() or c in "-_") else "_" for c in pid.strip())[:16]
        return f"{slug}_{sha}"
    return sha


def profile_str(key: str, default: str, *, allow_empty: bool = False) -> str:
    val = load_profile().get(key)
    if isinstance(val, str) and (allow_empty or val != ""):
        return val
    return default


def profile_int(key: str, default: int) -> int:
    val = load_profile().get(key)
    if isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    try:
        return int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _quota_router_mod():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import quota_router  # noqa: E402

        return quota_router
    except Exception:
        return None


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
    return target


def skill_extra_refs(skill: str) -> list[Path]:
    p_path = resolve_profile_path()
    if p_path is None or not skill:
        return []
    prof = load_profile()
    extra = prof.get("skill_extra_refs")
    if not isinstance(extra, dict):
        return []
    rels = extra.get(skill)
    if not isinstance(rels, list):
        return []
    base = p_path.resolve().parent
    out: list[Path] = []
    for rel in rels:
        if not isinstance(rel, str) or not rel.strip():
            continue
        cand = Path(rel) if Path(rel).is_absolute() else (base / rel)
        if cand.is_file():
            out.append(cand.resolve())
    return out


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
    exe = shutil.which("codex") or "codex"
    if os.name == "nt" and Path(exe).suffix.lower() in {"", ".cmd", ".bat"}:
        entry = Path(exe).parent / "node_modules/@openai/codex/bin/codex.js"
        if entry.is_file():
            local_node = entry.parents[4] / "node.exe"
            node = str(local_node) if local_node.is_file() else shutil.which("node") or "node"
            return [node, str(entry)]
    return [exe]


def claude_executable() -> list[str]:
    return [shutil.which("claude") or "claude"]


def pi_executable() -> list[str]:
    """Resolve the pi coding-agent CLI directly to [node, cli.js] on Windows to avoid .CMD shim issues."""
    explicit = os.environ.get("RDS_PI_BIN", "").strip()
    if explicit:
        return [explicit]
    exe = shutil.which("pi") or "pi"
    if os.name == "nt" and Path(exe).suffix.lower() in {"", ".cmd", ".bat"}:
        base = Path(exe).parent
        for rel in (
            "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js",
            "node_modules/@earendil-works/pi-coding-agent/dist/cli.js",
        ):
            entry = base / rel
            if entry.is_file():
                node = shutil.which("node") or "node"
                return [node, str(entry)]
    return [exe]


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
    if codex_cfg.get("model_provider") == "magpie" or (isinstance(providers, dict) and "magpie" in providers):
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


def build_codex_exec_cmd(
    *,
    cwd: Path,
    model: str,
    effort: str = "",
    sandbox: str = "read-only",
    out_file: Path,
    ephemeral: bool = True,
    backend: str | None = None,
) -> list[str]:
    """Build a portable CLI command list for codex/magpie/claude execution."""
    active = backend or detect_provider_backend()
    eff_model = (model or "").strip()
    if active == "claude":
        cmd = [*claude_executable(), "-p", "--output-format", "text"]
        chosen = eff_model if (eff_model and not is_unmapped_role(eff_model)) else profile_str("default_model", "").strip()
        if chosen:
            cmd += ["--model", chosen]
        if sandbox == "read-only":
            cmd += ["--tools", "Read,Grep,Glob"]
        else:
            cmd += ["--permission-mode", "acceptEdits"]
        return cmd

    cmd = [*codex_executable(), "exec"]
    if ephemeral:
        cmd.append("--ephemeral")
    cmd += ["--skip-git-repo-check", "-C", str(cwd)]
    chosen = eff_model if (eff_model and not is_unmapped_role(eff_model)) else profile_str("default_model", "").strip()
    if chosen:
        cmd += ["-m", chosen]
    if active == "magpie":
        cmd += ["-c", 'model_provider="magpie"']
    else:
        custom_prov = profile_str("codex_model_provider", "").strip()
        if custom_prov:
            cmd += ["-c", f'model_provider="{custom_prov}"']
    if effort:
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    cmd += ["-s", sandbox, "-o", str(out_file), "-"]
    return cmd


def _run_openai_http(
    prompt: str,
    *,
    model: str,
    sandbox: str,
    out_file: Path,
    timeout: float | int | None,
) -> subprocess.CompletedProcess[str]:
    if sandbox != "read-only":
        return subprocess.CompletedProcess(
            ["openai-http"],
            2,
            stdout="",
            stderr="openai-http backend supports read-only review/audit tasks only; install `codex` or `claude` CLI for workspace-write tasks.",
        )
    api_key, base_url, default_model = openai_http_credentials()
    if not api_key:
        return subprocess.CompletedProcess(
            ["openai-http"],
            2,
            stdout="",
            stderr="OPENAI_API_KEY is not set (configure OPENAI_API_KEY, ~/.env, or install `codex` / `claude` CLI).",
        )
    chosen = (model or "").strip()
    if not chosen or is_unmapped_role(chosen):
        chosen = default_model
    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps(
        {"model": chosen, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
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
        return subprocess.CompletedProcess(["openai-http", chosen], 0, stdout=content, stderr="")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500] if hasattr(exc, "read") else str(exc)
        return subprocess.CompletedProcess(["openai-http", chosen], 1, stdout="", stderr=f"HTTP {exc.code}: {detail}")
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return subprocess.CompletedProcess(["openai-http", chosen], 1, stdout="", stderr=f"{type(exc).__name__}: {exc}")


def _swap_cmd_model(cmd: list[str], new_model: str) -> list[str]:
    out = list(cmd)
    for flag in ("-m", "--model"):
        if flag in out:
            idx = out.index(flag)
            if idx + 1 < len(out):
                out[idx + 1] = new_model
                return out
    return out


def _infer_failover_tier(model: str, sandbox: str, profile: dict[str, Any]) -> str:
    pools = profile.get("quota_pools")
    if isinstance(pools, dict):
        for tier_name, cands in pools.items():
            if isinstance(cands, list) and model in cands:
                return str(tier_name)
    return "review" if sandbox == "read-only" else "coding"


def _rmtree_quiet(path: Path) -> None:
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
    """Create a unique isolated directory readable by Windows Codex read-only sandboxes.

    On POSIX, delegates to `tempfile.mkdtemp` (mode 0o700).
    On Windows (CPython 3.11.9+/3.12+ CVE-2024-4030), `tempfile.mkdtemp` sets a protected
    0o700 DACL (`SYSTEM`, `Administrators`, `OWNER RIGHTS` only) that strips inherited ACEs
    such as `CodexSandboxUsers` and `Users`, causing `codex exec -s read-only` to fail with
    Access Denied inside the directory. Creating the unique directory via `os.mkdir` (default
    mode, inheriting parent DACL under per-user `%TEMP%` or `base_dir`) keeps blind isolation
    while allowing the sandboxed reviewer to read staged files.
    """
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
        _rmtree_quiet(d)


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        except OSError:
            pass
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
    **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Run a CLI subprocess with streaming stdout/stderr drain and an idle/stall watchdog."""
    encoding = str(run_kwargs.pop("encoding", None) or "utf-8")
    errors = str(run_kwargs.pop("errors", None) or "replace")
    for drop_k in ("capture_output", "text", "universal_newlines", "check"):
        run_kwargs.pop(drop_k, None)

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **run_kwargs)
    start = time.monotonic()
    last_act = [start]
    lock = threading.Lock()
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _touch() -> None:
        with lock:
            last_act[0] = time.monotonic()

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
        except OSError:
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    t_in = threading.Thread(target=_writer, daemon=True)
    t_out = threading.Thread(target=_reader, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, err_chunks), daemon=True)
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
            with lock:
                silent_for = now - last_act[0]
            if idle_cap is not None and silent_for >= idle_cap:
                _kill_process_tree(proc)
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
                _kill_process_tree(proc)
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
            _kill_process_tree(proc)
        t_in.join(timeout=1.0)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    return subprocess.CompletedProcess(
        cmd,
        proc.returncode,
        stdout=b"".join(out_chunks).decode(encoding, errors=errors),
        stderr=b"".join(err_chunks).decode(encoding, errors=errors),
    )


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
    idle_timeout: float | int | None = DEFAULT_IDLE_TIMEOUT,
    runner=None,
    backend: str | None = None,
    max_failovers: int = 2,
    **run_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Execute a prepared CLI command or OpenAI-compatible HTTP fallback with streaming idle watchdog & 429 failover."""
    eff_runner = subprocess.run if runner is None else runner
    active = backend or detect_provider_backend()
    if active == "openai-http" and eff_runner is subprocess.run:
        http_to = (
            timeout
            if (timeout is not None and float(timeout) > 0)
            else (idle_timeout if (idle_timeout is not None and float(idle_timeout) > 0) else None)
        )
        return _run_openai_http(prompt, model=model, sandbox=sandbox, out_file=out_file, timeout=http_to)
    call_kwargs = dict(run_kwargs)
    if cwd and Path(cwd).is_dir():
        call_kwargs.setdefault("cwd", str(cwd))

    cur_cmd, cur_model = list(cmd), (model or "").strip()
    tried: set[str] = {cur_model.lower()} if cur_model else set()
    qr = _quota_router_mod()
    prof = load_profile()
    use_watchdog = eff_runner is _REAL_SUBPROCESS_RUN

    for attempt in range(max(0, int(max_failovers)) + 1):
        if use_watchdog:
            proc = run_subprocess_with_watchdog(
                cur_cmd,
                input_text=prompt,
                timeout=timeout,
                idle_timeout=idle_timeout,
                heartbeat_files=(out_file,),
                **call_kwargs,
            )
        else:
            eff_to = None if (timeout is not None and float(timeout) <= 0) else timeout
            proc = eff_runner(cur_cmd, input=prompt, timeout=eff_to, **call_kwargs)
        if active == "claude" and proc.returncode == 0 and not out_file.is_file():
            stdout_txt = getattr(proc, "stdout", None) or ""
            if stdout_txt:
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_text(stdout_txt, encoding="utf-8")
        if proc.returncode == 0 or qr is None or attempt >= max_failovers:
            return proc
        err_text = f"{getattr(proc, 'stderr', '') or ''}\n{getattr(proc, 'stdout', '') or ''}"
        if not qr.is_rate_limit_error(err_text):
            return proc
        if cur_model:
            qr.record_rate_limit(cur_model, reason=err_text.strip()[:120])
        if not isinstance(prof.get("quota_pools"), dict) or not prof["quota_pools"]:
            return proc
        tier = _infer_failover_tier(cur_model, sandbox, prof)
        nxt = qr.select_model(f"auto:{tier}", exclude=tried, profile=prof, allow_network=False).get("selected")
        if not nxt or nxt.lower() in tried:
            return proc
        print(f"[quota-failover] {cur_model or 'default'} -> {nxt} (rate limit/429)", file=sys.stderr)
        tried.add(nxt.lower())
        cur_model = nxt
        cur_cmd = _swap_cmd_model(cur_cmd, nxt)
        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass
    return proc
