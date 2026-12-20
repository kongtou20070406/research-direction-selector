"""Auth-aware harness probing and joint `(harness, model)` routing for RDS Swarm (0-token, stdlib-only)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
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
_MATH_ROLE_RE = re.compile(r"(?:^|[-_\s])(math|proof|redteam|adversarial|formal|theorem|falsif|strict|hostile)", re.I)
_CODE_ROLE_RE = re.compile(r"(?:^|[-_\s])(code|coder|impl|eng|ablat|test|fix|build|patch|kernel)", re.I)
_LONG_CTX_ROLE_RE = re.compile(r"(?:^|[-_\s])(long|whole[-_]?repo|full[-_]?repo|closeread|monorepo|context)", re.I)
_FAST_ROLE_RE = re.compile(r"(?:^|[-_\s])(fast|map|quick|cheap|batch|probe|scan|triage)", re.I)
_REVIEW_ROLE_RE = re.compile(r"(?:^|[-_\s])(arch|review|audit|critic|refactor|design|verify|advisor|editorial)", re.I)
_LONG_CTX_MODEL_RE = re.compile(r"(?:@(?:256k|500k|1m)|[-_](?:256k|500k|1m|long))\b", re.I)

_ROLE_AFFINITY: dict[str, list[str]] = {
    "pi": ["research", "review", "long-context", "fast", "probe", "map"],
    "codex": ["coding", "math", "redteam", "implementation", "tests", "fix"],
    "claude": ["architecture", "review", "editorial", "refactor"],
    "gemini": ["research", "long-context", "probe", "compare"],
}
_HARNESS_PROVIDER_MAP: dict[str, tuple[str, ...]] = {
    "codex": ("openai", "codex", "chatgpt"),
    "claude": ("anthropic", "claude"),
    "gemini": ("google", "gemini"),
    "pi": ("stepfun", "stepthesis", "cursor", "workbuddy", "pi"),
}
_BUCKET_POOL_MAP: dict[str, tuple[str, ...]] = {
    "coding": ("coding",),
    "math": ("math", "review"),
    "review": ("review", "math"),
    "long-context": ("long_context", "review", "research", "coding"),
    "fast": ("fast", "research"),
    "research": ("research", "review"),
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
    "coding": ("codex", "claude", "pi", "gemini"),
    "math": ("codex", "claude", "pi", "gemini"),
    "review": ("claude", "pi", "codex", "gemini"),
    "long-context": ("pi", "gemini", "claude", "codex"),
    "fast": ("pi", "gemini", "codex", "claude"),
    "research": ("pi", "gemini", "codex", "claude"),
}


def _quota_router_mod():
    try:
        import quota_router  # noqa: E402

        return quota_router
    except Exception:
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


def read_pi_configured_models(*, home: Path | None = None) -> list[str]:
    """Read configured model IDs from `~/.pi/agent/models.json` (0-token, never exposes secrets)."""
    if home is None and ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules):
        return []
    base = Path(os.environ.get("PI_CODING_AGENT_DIR", "").strip()).expanduser() if (home is None and os.environ.get("PI_CODING_AGENT_DIR", "").strip()) else ((home or Path.home()) / ".pi" / "agent")
    mf = base / "models.json"
    if not mf.is_file():
        return []
    try:
        data = json.loads(mf.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    provs = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(provs, dict):
        return []
    out: list[str] = []
    for pinfo in provs.values():
        if not isinstance(pinfo, dict):
            continue
        for m in pinfo.get("models") or ():
            if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].strip():
                mid = m["id"].strip()
                if mid not in out:
                    out.append(mid)
    return out


def _probe_harness_auth(
    harness: str,
    exe: list[str],
    *,
    timeout: float = 4.0,
    runner=None,
    home: Path | None = None,
) -> tuple[bool, str, list[str]]:
    """Return `(auth_ok, auth_detail, configured_models)` for an installed CLI harness."""
    h_home = home or Path.home()
    win_kw = {"creationflags": _WIN_NO_WINDOW} if os.name == "nt" else {}

    if harness == "claude":
        for env_k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
            if os.environ.get(env_k, "").strip():
                return True, f"env:{env_k}", []
        try:
            cmd = [*exe, "auth", "status"]
            if runner is not None:
                proc = runner(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
            else:
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=min(timeout, 4.0), stdin=subprocess.DEVNULL, shell=False, check=False, **win_kw,
                )
            blob = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            try:
                obj = json.loads(proc.stdout or "{}")
                if isinstance(obj, dict) and "loggedIn" in obj:
                    if obj.get("loggedIn") is True:
                        return True, f"oauth:{obj.get('authMethod') or 'loggedIn'}", []
                    return False, f"not_logged_in({obj.get('authMethod') or 'none'})", []
            except ValueError:
                pass
            if re.search(r'"loggedIn"\s*:\s*false|not\s+logged\s+in', blob, re.I):
                return False, "not_logged_in", []
            return (proc.returncode == 0), ("cli_auth_ok" if proc.returncode == 0 else f"auth_rc={proc.returncode}"), []
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"auth_probe_{type(exc).__name__}", []

    if harness == "codex":
        cfg = rds_profile.load_codex_config(h_home if home is not None else None)
        c_model = str(cfg.get("model") or "").strip()
        models = [c_model] if c_model else []
        if cfg.get("model_provider") or (isinstance(cfg.get("model_providers"), dict) and cfg["model_providers"]):
            return True, "codex_config_provider", models
        if os.environ.get("OPENAI_API_KEY", "").strip():
            return True, "env:OPENAI_API_KEY", models
        if (h_home / ".codex" / "auth.json").is_file():
            return True, "codex_auth_json", models
        return bool(cfg), ("codex_config" if cfg else "unconfigured"), models

    if harness == "pi":
        models = read_pi_configured_models(home=home)
        if models:
            return True, f"pi_models({len(models)})", models
        base = Path(os.environ.get("PI_CODING_AGENT_DIR", "").strip()).expanduser() if (home is None and os.environ.get("PI_CODING_AGENT_DIR", "").strip()) else (h_home / ".pi" / "agent")
        if (base / "settings.json").is_file():
            return True, "pi_settings", models
        for env_k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
            if os.environ.get(env_k, "").strip():
                return True, f"env:{env_k}", models
        return False, "no_pi_provider", []

    if harness == "gemini":
        for env_k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            if os.environ.get(env_k, "").strip():
                return True, f"env:{env_k}", []
        if (h_home / ".gemini" / "oauth_creds.json").is_file() or (h_home / ".gemini" / "settings.json").is_file():
            return True, "gemini_oauth", []
        return False, "unconfigured", []

    return False, "unsupported", []


def probe_harnesses(
    *,
    include_version: bool = True,
    include_auth: bool = True,
    timeout: float = 4.0,
    which_fn=None,
    runner=None,
    auth_fn=None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Probe local availability, auth/provider readiness, version, and latency for all supported harnesses."""
    t_all = time.perf_counter()
    harnesses: dict[str, dict[str, Any]] = {}
    win_kw = {"creationflags": _WIN_NO_WINDOW} if os.name == "nt" else {}
    mocked_env = which_fn is not None or runner is not None

    for h in SUPPORTED_HARNESSES:
        t0 = time.perf_counter()
        found = _binary_present(h, which_fn=which_fn)
        exe = harness_executable(h, which_fn=which_fn) if found else []
        version = ""
        err: str | None = None
        installed = bool(found)
        if installed and include_version:
            cmd = [*exe, "--version"]
            try:
                if runner is not None:
                    proc = runner(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
                else:
                    proc = subprocess.run(
                        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=timeout, stdin=subprocess.DEVNULL, shell=False, check=False, **win_kw,
                    )
                out_txt = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
                lines = [ln.strip() for ln in out_txt.splitlines() if ln.strip()]
                version = lines[0][:120] if lines else ""
                if proc.returncode != 0 and not version:
                    err = f"version_rc={proc.returncode}"
            except (OSError, subprocess.TimeoutExpired) as exc:
                err = f"{type(exc).__name__}"
                if isinstance(exc, FileNotFoundError):
                    installed = False

        auth_ok = False
        auth_detail = "not_installed"
        cfg_models: list[str] = []
        if installed:
            if auth_fn is not None:
                res_auth = auth_fn(h, exe)
                if isinstance(res_auth, tuple):
                    auth_ok = bool(res_auth[0])
                    auth_detail = str(res_auth[1]) if len(res_auth) > 1 else ("ok" if auth_ok else "unauth")
                    cfg_models = list(res_auth[2]) if len(res_auth) > 2 else []
                else:
                    auth_ok = bool(res_auth)
                    auth_detail = "ok" if auth_ok else "unauth"
            elif not include_auth or mocked_env:
                auth_ok = True
                auth_detail = "mocked_or_skipped"
            else:
                auth_ok, auth_detail, cfg_models = _probe_harness_auth(h, exe, timeout=timeout, runner=runner)

        available = bool(installed and auth_ok)
        status = "READY" if available else ("UNAUTH" if installed else "MISSING")
        harnesses[h] = {
            "available": available,
            "installed": installed,
            "auth_ok": auth_ok,
            "status": status,
            "auth_detail": auth_detail,
            "path": found,
            "executable": exe,
            "version": version,
            "configured_models_count": len(cfg_models),
            "configured_models": cfg_models[:60],
            "probe_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "supports_resume": True,
            "supports_stream_json": True,
            "role_affinity": list(_ROLE_AFFINITY[h]),
            "error": err,
        }

    avail_list = [h for h in SUPPORTED_HARNESSES if harnesses[h]["available"]]
    unauth_list = [h for h in SUPPORTED_HARNESSES if harnesses[h]["installed"] and not harnesses[h]["auth_ok"]]
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    role_probes = (
        ("coding", "coder", True),
        ("math", "math-redteam", False),
        ("review", "reviewer", False),
        ("long-context", "whole-repo-closeread", False),
        ("fast", "fast-map", False),
        ("research", "researcher", False),
    )
    rec_pairs: dict[str, dict[str, str]] = {}
    for bname, rname, wflag in role_probes:
        sel = select_harness("auto", role=rname, write_enabled=wflag, available=harnesses, profile=prof)
        rec_pairs[bname] = {"harness": sel["harness"], "model": sel["model"], "reason": sel["reason"]}
    rec_by_role = {k: rec_pairs[k]["harness"] for k in ("coding", "review", "research")}
    return {
        "ok": True,
        "harnesses": harnesses,
        "available_harnesses": avail_list,
        "unauthenticated_harnesses": unauth_list,
        "recommended_by_role": rec_by_role,
        "recommended_pairs": rec_pairs,
        "total_probe_ms": round((time.perf_counter() - t_all) * 1000.0, 1),
    }


def classify_role_bucket(role: str = "", *, write_enabled: bool = False) -> str:
    """Classify worker role into one of 6 canonical pairing buckets."""
    rs = (role or "").strip()
    if _MATH_ROLE_RE.search(rs):
        return "math"
    if _LONG_CTX_ROLE_RE.search(rs):
        return "long-context"
    if _FAST_ROLE_RE.search(rs) and not write_enabled:
        return "fast"
    if write_enabled or _CODE_ROLE_RE.search(rs):
        return "coding"
    if _REVIEW_ROLE_RE.search(rs):
        return "review"
    return "research"


def _model_preferred_harness(model: str) -> str | None:
    bare = (model or "").strip().lower()
    if not bare:
        return None
    prefix = bare.split("/", 1)[0] if "/" in bare else ""
    tail = bare.split("/")[-1].split(":")[0]
    if prefix in ("anthropic", "claude") or tail.startswith("claude-"):
        return "claude"
    if prefix in ("codex", "openai") or tail.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return "codex"
    if prefix in ("google", "gemini") or tail.startswith("gemini-"):
        return "gemini"
    return "pi"


def infer_harness_for_model(model: str) -> tuple[str, list[str]]:
    """Return `(primary_harness, compatible_harnesses)` for a model ID."""
    pref = _model_preferred_harness(model) or "pi"
    if pref == "codex":
        return "codex", ["codex", "pi"]
    if pref == "claude":
        return "claude", ["claude", "pi"]
    if pref == "gemini":
        return "gemini", ["gemini", "pi"]
    return "pi", ["pi"]


def is_model_compatible_with_harness(harness: str, model: str) -> bool:
    h = (harness or "").strip().lower()
    if not (model or "").strip():
        return True
    _, compat = infer_harness_for_model(model)
    return h in compat


def _default_model_for_harness(harness: str, *, write_enabled: bool = False, bucket: str = "", profile: dict[str, Any] | None = None) -> str:
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    eff_bucket = bucket or ("coding" if write_enabled else "research")
    pools = prof.get("quota_pools") if isinstance(prof.get("quota_pools"), dict) else {}
    for pname in _BUCKET_POOL_MAP.get(eff_bucket, ()):
        for cand in pools.get(pname) or ():
            c_s = str(cand).strip()
            if c_s and is_model_compatible_with_harness(harness, c_s):
                if harness == "codex" and _model_preferred_harness(c_s) == "codex":
                    return c_s
                if harness == "claude" and _model_preferred_harness(c_s) == "claude":
                    return c_s
                if harness == "gemini" and _model_preferred_harness(c_s) == "gemini":
                    return c_s
                if harness == "pi":
                    return c_s

    models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
    for role_key in _BUCKET_PROFILE_ROLES.get(eff_bucket, ()):
        cand = str(models_map.get(role_key) or "").strip()
        if cand and not rds_profile.is_unmapped_role(cand) and is_model_compatible_with_harness(harness, cand):
            if harness in ("codex", "claude", "gemini") and _model_preferred_harness(cand) != harness:
                continue
            return cand

    if harness == "pi":
        return rt.resolve_swarm_model("")
    if harness == "codex":
        cand = rds_profile.role_model("engineering-worker" if write_enabled else "cross-family-reviewer")
        if cand and not rds_profile.is_unmapped_role(cand) and _model_preferred_harness(cand) == "codex":
            return cand
        return ""
    if harness == "claude":
        cand = rds_profile.role_model("editorial-reviewer")
        if cand and not rds_profile.is_unmapped_role(cand) and _model_preferred_harness(cand) == "claude":
            return cand
        return ""
    return ""


def _pair_quota_penalty(harness: str, model: str, *, cooldowns: dict[str, Any], providers: dict[str, Any]) -> int:
    """Return 0 (healthy), 1 (conserve), or 2 (cooldown/exhausted) for a `(harness, model)` pair."""
    low_m = (model or "").strip().lower()
    m_tokens = [tok for tok in (low_m, low_m.split("/", 1)[0] if "/" in low_m else "", low_m.split("/")[-1]) if tok]
    aliases = (*_HARNESS_PROVIDER_MAP.get(harness, (harness,)), *m_tokens)
    for key in cooldowns:
        lk = str(key).lower()
        if low_m and low_m in lk:
            return 2
        if any(a and a in lk for a in _HARNESS_PROVIDER_MAP.get(harness, (harness,))):
            return 2
    for prov_name, pinfo in providers.items():
        lp = str(prov_name).lower()
        if any(a and a in lp for a in aliases) and isinstance(pinfo, dict):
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
    auth_fn=None,
) -> dict[str, Any]:
    """Select joint `(harness, model)` pair + ordered fallback pairs by role, auth readiness, and quota headroom."""
    req = (requested or "auto").strip().lower()
    if req not in VALID_HARNESS_OPTS:
        raise ValueError(f"harness must be one of {', '.join(VALID_HARNESS_OPTS)}")
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    bucket = classify_role_bucket(role, write_enabled=write_enabled)
    explicit_model = (model or "").strip()
    if explicit_model.lower() == "auto":
        explicit_model = ""

    if req != "auto":
        eff_model = explicit_model if (explicit_model and is_model_compatible_with_harness(req, explicit_model)) else _default_model_for_harness(req, write_enabled=write_enabled, bucket=bucket, profile=prof)
        return {
            "harness": req,
            "model": eff_model,
            "bucket": bucket,
            "fallback_pairs": [],
            "fallback_chain": [],
            "reason": f"explicit:{req}",
        }

    probe_map = (
        available
        if isinstance(available, dict)
        else probe_harnesses(include_version=False, include_auth=True, which_fn=which_fn, auth_fn=auth_fn, profile=prof)["harnesses"]
    )
    ready_harnesses = [h for h in SUPPORTED_HARNESSES if isinstance(probe_map.get(h), dict) and probe_map[h].get("available")]
    ready_set = set(ready_harnesses)

    # Build joint `(harness, model)` candidate list from explicit model -> profile pools -> role map -> generic order
    raw_pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    def _add_pair(h: str, m: str) -> None:
        m_s = (m or "").strip()
        sig = (h, m_s.lower())
        if sig not in seen_pairs:
            seen_pairs.add(sig)
            raw_pairs.append((h, m_s))

    def _add_model_cands(cands: list[str]) -> None:
        for m in cands:
            m_s = str(m).strip()
            if not m_s or rds_profile.is_unmapped_role(m_s):
                continue
            prim, compat = infer_harness_for_model(m_s)
            for h in (prim, *[c for c in compat if c != prim]):
                if not ready_set or h in ready_set:
                    _add_pair(h, m_s)
                    break

    if explicit_model:
        _add_model_cands([explicit_model])

    pools = prof.get("quota_pools") if isinstance(prof.get("quota_pools"), dict) else {}
    pool_models: list[str] = []
    for pname in _BUCKET_POOL_MAP.get(bucket, ()):
        for m in pools.get(pname) or ():
            ms = str(m).strip()
            if ms and ms not in pool_models:
                pool_models.append(ms)
    if bucket == "long-context":
        pi_cfg = (probe_map.get("pi") or {}).get("configured_models") or []
        long_hits = [m for m in [*pool_models, *pi_cfg] if _LONG_CTX_MODEL_RE.search(str(m))]
        pool_models = [*long_hits, *[m for m in pool_models if m not in long_hits]]

    # For coding/math, prioritize native codex-family models ahead of generic gateway coding models when codex is ready
    if bucket in ("coding", "math") and ("codex" in ready_set or not ready_set):
        native_first = [m for m in pool_models if _model_preferred_harness(m) == "codex"]
        pool_models = [*native_first, *[m for m in pool_models if m not in native_first]]

    _add_model_cands(pool_models)

    models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
    role_cands = [str(models_map.get(rk) or "").strip() for rk in _BUCKET_PROFILE_ROLES.get(bucket, ())]
    _add_model_cands(role_cands)

    # Generic fallback harnesses (preserves clean behavior when profile has no quota_pools)
    base_h_order = list(_BUCKET_HARNESS_ORDER.get(bucket, ("pi", "codex", "claude", "gemini")))
    for h in base_h_order:
        if ready_set and h not in ready_set:
            continue
        if not any(ph == h for ph, _ in raw_pairs):
            _add_pair(h, _default_model_for_harness(h, write_enabled=write_enabled, bucket=bucket, profile=prof))

    # Filter to ready harnesses if any are ready; else keep full candidate list for offline/mocked fallback
    filtered = [p for p in raw_pairs if (not ready_set or p[0] in ready_set)]
    if not filtered:
        filtered = [(h, _default_model_for_harness(h, write_enabled=write_enabled, bucket=bucket, profile=prof)) for h in base_h_order]

    qr = _quota_router_mod()
    cooldowns: dict[str, Any] = {}
    providers: dict[str, Any] = {}
    if qr is not None:
        try:
            cooldowns = qr.load_cooldowns() or {}
        except Exception:
            cooldowns = {}
        try:
            if pools:
                quotas, _ = qr.fetch_gateway_state(allow_network=allow_network, fresh_only=True)
                providers = qr.summarize_providers(quotas) or {}
        except Exception:
            providers = {}

    ranked = sorted(
        enumerate(filtered),
        key=lambda item: (_pair_quota_penalty(item[1][0], item[1][1], cooldowns=cooldowns, providers=providers), item[0]),
    )
    ordered_pairs = [pair for _, pair in ranked]
    chosen_h, chosen_m = ordered_pairs[0]
    fallback_pairs = ordered_pairs[1:]
    fallback_chain: list[str] = []
    for fh, _ in fallback_pairs:
        if fh != chosen_h and fh not in fallback_chain:
            fallback_chain.append(fh)

    model_hint = _model_preferred_harness(explicit_model) if explicit_model else None
    reason = f"auto:{bucket}" + (f"+model:{model_hint}" if model_hint else "") + ("" if ready_set else "+no_cli_probed")
    return {
        "harness": chosen_h,
        "model": chosen_m,
        "bucket": bucket,
        "fallback_pairs": fallback_pairs,
        "fallback_chain": fallback_chain,
        "reason": reason,
    }
