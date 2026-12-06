"""Load optional user/workspace profile JSON from --profile, RDS_PROFILE, or ~/.config/rds/profile_path."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

_CLI_PROFILE: str | None = None
POINTER_FILE = Path.home() / ".config" / "rds" / "profile_path"
LOCAL_OVERRIDES_FILE = POINTER_FILE.with_name("local_overrides.json")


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


def load_profile() -> dict[str, Any]:
    base = _load_profile_file(resolve_profile_path())
    override = os.environ.get("RDS_LOCAL_OVERRIDES", "").strip()
    if override:
        local_path = Path(override).expanduser()
    elif "PYTEST_CURRENT_TEST" not in os.environ and "pytest" not in sys.modules:
        local_path = LOCAL_OVERRIDES_FILE
    else:
        local_path = None
    return {**base, **_load_profile_file(local_path)}


def active_gpt_boost(today: datetime.date | None = None) -> dict[str, Any]:
    boost = load_profile().get("gpt_boost")
    if not isinstance(boost, dict):
        return {}
    until_raw = str(boost.get("until") or "").strip()[:10]
    try:
        until_date = datetime.date.fromisoformat(until_raw)
    except ValueError:
        return {}
    if (today or datetime.date.today()) >= until_date:
        return {}

    def positive_int(key: str, default: int) -> int:
        try:
            return max(1, int(boost.get(key, default)))
        except (TypeError, ValueError, OverflowError):
            return default

    return {
        "until": until_raw,
        "effort": str(boost.get("effort") or "xhigh").strip() or "xhigh",
        "max_parallel": positive_int("max_parallel", 6),
        "max_rounds": positive_int("max_rounds", 2),
        "full_review_panel": bool(boost.get("full_review_panel", False)),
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


def role_model(role_or_model: str, *, skill: str = "") -> str:
    raw = (role_or_model or "").strip()
    if not raw:
        return raw
    prof = load_profile()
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
