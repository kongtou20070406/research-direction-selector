"""Capability-tier routing, auth-aware harness probing, official-only policy, and custom harness registry."""
from __future__ import annotations
import argparse, contextlib, json, os, re, shutil, subprocess, sys, time, urllib.parse
from dataclasses import field, make_dataclass
from pathlib import Path
from typing import Any
sys.dont_write_bytecode = True
from rds.compute import exec as _exec, metering as _metering, quota as _quota
from rds.kernel import fs as _fs, profile as _profile
SUPPORTED_HARNESSES = ALL_HARNESSES = ("pi", "agy", "codex", "claude", "gemini")
OPTIONAL_HARNESSES: tuple[str, ...] = ()
VALID_HARNESS_OPTS = ("auto", *ALL_HARNESSES)
CAPABILITY_TIERS, ESCALATION_LADDER = ("bulk-free", "workhorse", "flagship", "redteam"), ("bulk-free", "workhorse", "flagship")
DEFAULT_SWARM_FALLBACK_MODEL = "stepthesis/step-5"
_MATH_RE = re.compile(r"(?:^|[-_\s])(math|proof|redteam|adversarial|formal|theorem|falsif|strict|hostile)", re.I)
_CODE_RE = re.compile(r"(?:^|[-_\s])(code|coder|impl|eng|ablat|test|fix|build|patch|kernel)", re.I)
_LONG_RE = re.compile(r"(?:^|[-_\s])(long|whole[-_]?repo|full[-_]?repo|closeread|monorepo|context)", re.I)
_FAST_RE = re.compile(r"(?:^|[-_\s])(fast|map|quick|cheap|batch|probe|scan|triage)", re.I)
_REV_RE = re.compile(r"(?:^|[-_\s])(arch|review|audit|critic|refactor|design|verify|advisor|editorial)", re.I)
_LONG_M_RE = re.compile(r"(?:@(?:256k|500k|1m)|[-_](?:256k|500k|1m|long))\b", re.I)
_CRED_RE = re.compile(r"(?:^sk-[A-Za-z0-9_-]{12,}$|^bearer\s+\S+|(?:--api[-_]?key|--token|--secret)=(?!\{)\S+)", re.I)
_SECRET_FIELDS = frozenset({"api_key", "apikey", "token", "secret", "password", "bearer", "access_token", "auth_token"})
_CUSTOM_PROTOS = frozenset({"cli", "cli-jsonl", "acp", "openai-compat", "openai_compat"})
_SAFE_NAME_RE, _ENV_VAR_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$"), re.compile(r"^[A-Z][A-Z0-9_]*$")
_ROLE_AFF = {
    "pi": ["research", "review", "long-context", "fast", "probe", "map", "coding"], "agy": ["research", "review", "long-context", "architecture", "redteam"],
    "codex": ["coding", "math", "redteam", "implementation", "tests", "fix"], "claude": ["architecture", "review", "editorial", "refactor"],
    "gemini": ["research", "long-context", "probe", "compare"],
}
_H_PROV = {
    "codex": ("openai", "codex", "chatgpt"), "agy": ("agy", "agy-gemini", "agy-claude", "antigravity"),
    "claude": ("anthropic", "claude"), "gemini": ("google", "gemini"), "pi": ("stepfun", "stepthesis", "cursor", "workbuddy", "pi"),
}
_B_POOLS = {
    "coding": ("coding",), "math": ("math", "review"), "review": ("review", "math"),
    "long-context": ("long_context", "review", "research", "coding"), "fast": ("fast", "research"), "research": ("research", "review"),
}
_B_ROLES = {
    "coding": ("engineering-worker", "editorial-worker"), "math": ("cross-family-reviewer", "independent-reviewer", "engineering-worker"),
    "review": ("independent-reviewer", "cross-family-reviewer", "editorial-reviewer"), "long-context": ("independent-reviewer", "research-worker", "cross-family-reviewer"),
    "fast": ("pi-worker", "research-worker"), "research": ("research-worker", "pi-worker", "independent-reviewer"),
}
_ORD_C, _ORD_P = ("codex", "claude", "pi", "agy", "gemini"), ("pi", "agy", "gemini", "codex", "claude")
_B_ORDER = {"coding": _ORD_C, "math": _ORD_C, "review": ("claude", "pi", "agy", "codex", "gemini"), "long-context": _ORD_P, "fast": _ORD_P, "research": _ORD_P}
DEFAULT_TIER_CANDIDATES = {
    "bulk-free": ("stepthesis/step-5", "workbuddy/kimi-k3.1-pro", "workbuddy/glm-5.4"),
    "workhorse": ("codex/gpt-5.4", "claude-sonnet-4-6", "gemini-2.5-pro"), "flagship": ("codex/o3-pro", "claude-opus-4-6", "gemini-2.5-pro"),
}
_BIN_ENV = {"pi": "RDS_PI_BIN", "agy": "RDS_AGY_BIN", "codex": "RDS_CODEX_BIN", "claude": "RDS_CLAUDE_BIN", "gemini": "RDS_GEMINI_BIN"}
SpawnRequest = make_dataclass("SpawnRequest", [
    ("prompt", str), ("cwd", Path), ("model", str, ""), ("effort", str, ""), ("fast", bool | None, None), ("write_enabled", bool, False),
    ("allow_unsandboxed", bool, False), ("pure_reasoning", bool, False), ("tools", str, ""), ("with_mcp", bool, False),
    ("system_prompt", str, ""), ("json_schema", str, ""), ("session_dir", Path | None, None), ("session_id", str, ""),
    ("role", str, "worker"), ("timeout", int, _exec.DEFAULT_EXEC_TIMEOUT), ("idle_timeout", Any, _exec.UNSET_IDLE_TIMEOUT)], frozen=True)
HarnessProbeResult = make_dataclass("HarnessProbeResult", [
    ("name", str), ("installed", bool), ("auth_ok", bool), ("available", bool), ("status", str), ("version", str, ""),
    ("auth_detail", str, ""), ("configured_models", list, field(default_factory=list)), ("probe_ms", float, 0.0), ("sandboxed_readonly", bool, True)], frozen=True)
HarnessQuotaSnapshot = make_dataclass("HarnessQuotaSnapshot", [
    ("harness", str), ("available", bool), ("pace_status", str, "BALANCED"), ("remaining_pct", float | None, None),
    ("cooled_down", bool, False), ("source", str, "none"), ("accounts", list, field(default_factory=list))], frozen=True)
ParsedStreamResult = make_dataclass("ParsedStreamResult", [
    ("text", str), ("json_payload", Any), ("session_id", str | None), ("token_usage", dict),
    ("tool_calls", list), ("stop_reason", str, ""), ("error_message", str, "")], frozen=True)
is_disallowed_pi_bridge_model = _exec.is_disallowed_pi_gemini
_prof_map = lambda prof, k: v if isinstance(v := prof.get(k), dict) else {}
_slist = lambda seq, lo=False: [(str(x).strip().lower() if lo else str(x).strip()) for x in (seq or ()) if isinstance(x, str) and x.strip()]
_first_env = lambda *ks: next((k for k in ks if os.environ.get(k, "").strip()), "")
def gemini_executable(*, which_fn=None) -> list[str]:
    rels = ("node_modules/@google/gemini-cli/dist/index.js", "node_modules/@google/gemini-cli/bundle/gemini.js")
    return _fs.resolve_node_cli("gemini", rels, env_var="RDS_GEMINI_BIN", which_fn=which_fn, fallback_name=True) or ["gemini"]
def agy_executable(*, which_fn=None) -> list[str]:
    return [exp] if (exp := os.environ.get("RDS_AGY_BIN", "").strip()) else ([which_fn("agy") or "agy"] if which_fn is not None else _profile.agy_executable())
def _custom_path(path: Path | None = None) -> Path | None:
    if path is not None or (env_p := os.environ.get("RDS_HARNESSES_FILE", "").strip()):
        return Path(path if path is not None else env_p).expanduser()
    return None if ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules) else (Path.home() / ".rds" / "harnesses.json")
def _chk_argv(name: str, field_n: str, val: Any, *, req: bool = False) -> list[str]:
    if val is None:
        return [f"{name}: {field_n} must be non-empty argv list (shell=False)"] if req else []
    if not isinstance(val, list) or (req and not val) or not all(isinstance(x, str) and x.strip() for x in val):
        return [f"{name}: {field_n} must be argv list of non-empty strings (shell=False)"]
    return [f"{name}: embedded credential forbidden in {field_n}"] if any(_CRED_RE.search(x.strip()) for x in val) else []
def validate_custom_harnesses_registry(cfg: dict[str, Any]) -> list[str]:
    errs = ["invalid schema"] if cfg.get("schema") != "rds.harnesses.v1" else []
    if not isinstance(hs := cfg.get("harnesses"), dict):
        return [*errs, "harnesses must be a dict"]
    for name, s in hs.items():
        if not isinstance(s, dict):
            errs.append(f"{name}: spec must be dict")
            continue
        p = str(s.get("protocol") or s.get("kind") or "").strip().lower()
        bad_ae = "auth_env" in s and (not isinstance(s["auth_env"], list) or not all(isinstance(v, str) and _ENV_VAR_RE.fullmatch(v) for v in s["auth_env"]))
        errs.extend([
            *([f"{name}: unsupported protocol {p!r}"] if p not in _CUSTOM_PROTOS else []),
            *([f"{name}: shell=True is forbidden"] if s.get("shell") is True else []),
            *(f"{name}: plaintext secret field {k!r} forbidden; use auth_env/api_key_env" for k in s if str(k).strip().lower() in _SECRET_FIELDS),
            *(_chk_argv(name, "command", s.get("command") if "command" in s else s.get("exe"), req=True) if p in {"acp", "cli", "cli-jsonl"} else []),
            *(e for ak in ("spawn_args", "resume_args", "probe_cmd", "quota_cmd") if ak in s for e in _chk_argv(name, ak, s.get(ak))),
            *([f"{name}: auth_env must list uppercase env var names"] if bad_ae else []),
            *([f"{name}: api_key_env must be uppercase env var name"] if s.get("api_key_env") is not None and not _ENV_VAR_RE.fullmatch(str(s["api_key_env"])) else []),
            *([f"{name}: sandboxed_readonly must be declared explicitly"] if p in {"cli", "cli-jsonl"} and not isinstance(s.get("sandboxed_readonly"), bool) else []),
        ])
        if p in {"openai-compat", "openai_compat"}:
            pr = urllib.parse.urlsplit(bu) if (bu := str(s.get("base_url") or "").strip()) else None
            if not pr or pr.scheme not in ("http", "https") or not pr.netloc:
                errs.append(f"{name}: base_url must be a valid http(s) URL")
            elif pr.username or pr.password or re.search(r"(?:^|&)(?:api_key|key|token|secret)=", pr.query, re.I):
                errs.append(f"{name}: embedded credential forbidden in base_url; use api_key_env")
    return errs
def load_custom_harnesses(*, path: Path | None = None) -> dict[str, dict[str, Any]]:
    if (cp := _custom_path(path)) is None or not cp.exists():
        return {}
    if _fs.is_reparse_or_link(cp):
        raise PermissionError(f"SYMLINK_REJECTED: refusing linked harnesses registry: {cp}")
    data = _fs.read_json_safe(cp, max_bytes=256_000, reject_links=True)
    if not isinstance(data, dict) or not isinstance(rmap := data.get("harnesses"), dict):
        return {}
    if errs := validate_custom_harnesses_registry(data):
        j, is_pol = "; ".join(errs), any(t in "; ".join(errs) for t in ("shell=True", "plaintext secret", "embedded credential"))
        raise (PermissionError(f"HARNESS_REGISTRY_POLICY: {j}") if is_pol else ValueError(f"HARNESS_REGISTRY_INVALID: {j}"))
    out: dict[str, dict[str, Any]] = {}
    for rn, s in rmap.items():
        name = str(rn or "").strip().lower()
        if not name or not _SAFE_NAME_RE.fullmatch(name) or name in ALL_HARNESSES or name == "auto" or not isinstance(s, dict):
            continue
        p = str(s.get("protocol") or s.get("kind") or "").strip().lower()
        np = "openai-compat" if p == "openai_compat" else ("cli-jsonl" if p == "cli" else p)
        cmd, ake, ra = (s.get("command") if "command" in s else s.get("exe")), str(s.get("api_key_env") or "").strip(), list(s.get("resume_args") or [])
        out[name] = {
            "name": name, "protocol": np, "command": list(cmd) if isinstance(cmd, list) else [],
            "spawn_args": list(s.get("spawn_args") or []), "resume_args": ra, "supports_resume": (bool(ra) if np == "cli-jsonl" else np == "acp"),
            "prompt_via": str(s.get("prompt_via") or "stdin").strip().lower(), "stream_format": str(s.get("stream_format") or "openai-jsonl").strip().lower(),
            "base_url": str(s.get("base_url") or "").strip(), "api_key_env": ake,
            "auth_env": list(dict.fromkeys([*_slist(s.get("auth_env")), *([ake] if ake else [])])),
            "models": _slist(s.get("models")), "role_affinity": _slist(s.get("role_affinity") or ["research"], True),
            "sandboxed_readonly": bool(s.get("sandboxed_readonly") is True),
            "quota_cmd": list(s["quota_cmd"]) if isinstance(s.get("quota_cmd"), list) else None,
            "probe_cmd": list(s["probe_cmd"]) if isinstance(s.get("probe_cmd"), list) else None,
        }
    return out
def harness_executable(harness: str, *, which_fn=None, custom_map: dict[str, dict[str, Any]] | None = None) -> list[str]:
    h = (harness or "").strip().lower()
    if h in ("gemini", "agy"):
        return gemini_executable(which_fn=which_fn) if h == "gemini" else agy_executable(which_fn=which_fn)
    if h in ("pi", "codex", "claude"):
        if (exp := os.environ.get(_BIN_ENV[h], "").strip()) and (h != "pi" or which_fn is not None):
            return [exp]
        fn = {"pi": _profile.pi_executable, "codex": _profile.codex_executable, "claude": _profile.claude_executable}[h]
        return [which_fn(h) or h] if which_fn is not None else fn()
    cmap = custom_map if custom_map is not None else load_custom_harnesses()
    if h in cmap and cmap[h].get("command"):
        return list(cmap[h]["command"])
    raise ValueError(f"unsupported harness: {harness}")
def _binary_present(harness: str, *, which_fn=None) -> str | None:
    if exp := os.environ.get(_BIN_ENV.get(harness, ""), "").strip():
        return exp if Path(exp).is_file() or (which_fn or shutil.which)(exp) else None
    return (which_fn or shutil.which)(harness)
_pi_dir = lambda home=None: Path(ed).expanduser() if (home is None and (ed := os.environ.get("PI_CODING_AGENT_DIR", "").strip())) else ((home or Path.home()) / ".pi" / "agent")
def read_pi_model_catalog(*, home: Path | None = None, include_disallowed: bool = False) -> dict[str, dict[str, Any]]:
    if home is None and ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules):
        return {}
    data, cat = _fs.read_json_safe(_pi_dir(home) / "models.json"), {}
    for pname, pi in (_prof_map(data, "providers") if isinstance(data, dict) else {}).items():
        if not isinstance(pi, dict):
            continue
        dapi = str(pi.get("api") or "").strip()
        for m in pi.get("models") or ():
            if isinstance(m, dict) and isinstance(m.get("id"), str) and (mid := m["id"].strip()):
                if include_disallowed or not is_disallowed_pi_bridge_model(mid, provider=str(pname)):
                    cat.setdefault(mid, {
                        "id": mid, "provider": str(pname).strip(), "api": str(m.get("api") or dapi).strip(),
                        "context_window": m.get("contextWindow"), "max_tokens": m.get("maxTokens"), "reasoning": bool(m.get("reasoning", False)),
                        "thinking_map": m.get("thinkingLevelMap") if isinstance(m.get("thinkingLevelMap"), dict) else {},
                    })
    return cat
read_pi_configured_models = lambda *, home=None: list(read_pi_model_catalog(home=home, include_disallowed=False))
def resolve_pi_model_meta(model: str, *, home: Path | None = None) -> dict[str, Any]:
    if not (raw := (model or "").strip()) or is_disallowed_pi_bridge_model(raw):
        return {}
    cat, low = read_pi_model_catalog(home=home, include_disallowed=False), raw.lower()
    if raw in cat and not is_disallowed_pi_bridge_model(cat[raw]["id"], provider=cat[raw]["provider"]):
        return cat[raw]
    for mid, mt in cat.items():
        if (mid.lower() == low or f"{mt['provider']}/{mid}".lower() == low) and not is_disallowed_pi_bridge_model(mid, provider=mt["provider"]):
            return mt
    return {}
def _run_probe(cmd: list[str], *, timeout: float, runner=None) -> subprocess.CompletedProcess[str]:
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    if runner is not None:
        return runner(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, shell=False, check=False, **win_kw)
def _probe_auth(h: str, exe: list[str], *, timeout: float = 4.0, runner=None, home: Path | None = None) -> tuple[bool, str, list[str]]:
    hh = home or Path.home()
    if h == "claude":
        if ek := _first_env("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
            return True, f"env:{ek}", []
        try:
            p = _run_probe([*exe, "auth", "status"], timeout=min(timeout, 4.0), runner=runner)
            with contextlib.suppress(ValueError):
                if isinstance(o := json.loads(p.stdout or "{}"), dict) and "loggedIn" in o:
                    return (ok := o.get("loggedIn") is True), f"{'oauth' if ok else 'not_logged_in'}({o.get('authMethod') or 'none'})", []
            if re.search(r'"loggedIn"\s*:\s*false|not\s+logged\s+in', f"{p.stdout or ''}\n{p.stderr or ''}", re.I):
                return False, "not_logged_in", []
            return (p.returncode == 0), ("cli_auth_ok" if p.returncode == 0 else f"auth_rc={p.returncode}"), []
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"auth_probe_{type(exc).__name__}", []
    if h == "agy":
        try:
            p = _run_probe([*exe, "usage", "--json"], timeout=min(timeout, 6.0), runner=runner)
            rs = (p.stdout or "").strip()
            if p.returncode == 0 and (i := rs.find("{")) >= 0 and isinstance(o := json.loads(rs[i:]), dict) and str(o.get("status") or "").upper() == "SUCCESS":
                return True, "agy_usage_ok", ["gemini-4-carbon-high", "gemini-4-neon-high", "claude-opus-5-5-high", "claude-sonnet-5-5-high"]
            return False, f"agy_auth_rc={p.returncode}", []
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return False, f"agy_probe_{type(exc).__name__}", []
    if h == "codex":
        cfg = _profile.load_codex_config(hh if home is not None else None)
        ms = [m] if (m := str(cfg.get("model") or "").strip()) else []
        if cfg.get("model_provider") or _prof_map(cfg, "model_providers"):
            return True, "codex_config_provider", ms
        return ((True, "env:OPENAI_API_KEY", ms) if os.environ.get("OPENAI_API_KEY", "").strip()
                else ((True, "codex_auth_json", ms) if (hh / ".codex" / "auth.json").is_file() else (bool(cfg), ("codex_config" if cfg else "unconfigured"), ms)))
    if h == "pi":
        if ms := read_pi_configured_models(home=home):
            return True, f"pi_models({len(ms)})", ms
        base = _pi_dir(home) if home is None else (hh / ".pi" / "agent")
        return ((True, "pi_settings", []) if any((base / f).is_file() for f in ("settings.json", "auth.json"))
                else ((True, f"env:{ek}", []) if (ek := _first_env("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")) else (False, "no_pi_provider", [])))
    if h == "gemini":
        return ((True, f"env:{ek}", []) if (ek := _first_env("GEMINI_API_KEY", "GOOGLE_API_KEY"))
                else ((True, "gemini_oauth", []) if any((hh / ".gemini" / f).is_file() for f in ("oauth_creds.json", "settings.json")) else (False, "unconfigured", [])))
    return False, "unsupported", []
_probe_harness_auth = _probe_auth
def _probe_row(
    avail: bool, inst: bool, aok: bool, adet: str, path: Any, exe: list[str], models: list[str], t0: float,
    *, resume: bool = True, acp: bool = False, sb: bool = True, aff: list[str] = (), extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {"available": avail, "installed": inst, "auth_ok": aok, "status": "READY" if avail else ("UNAUTH" if inst else "MISSING"), "auth_detail": adet,
            "path": path, "executable": exe, "configured_models_count": len(models), "configured_models": models[:60], "probe_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "supports_resume": resume, "supports_stream_json": True, "supports_acp": acp, "sandboxed_readonly": sb, "role_affinity": list(aff), "error": None, **(extra or {})}
def probe_harnesses(
    *, include_version: bool = True, include_auth: bool = True, include_optional: bool = False, include_custom: bool = True,
    timeout: float = 4.0, which_fn=None, runner=None, auth_fn=None, profile: dict[str, Any] | None = None, custom_path: Path | None = None,
) -> dict[str, Any]:
    t_all, hs, chs, mocked = time.perf_counter(), {}, {}, (which_fn is not None or runner is not None)
    for h in ALL_HARNESSES:
        t0, found = time.perf_counter(), _binary_present(h, which_fn=which_fn)
        exe, ver, err, inst = (harness_executable(h, which_fn=which_fn) if found else []), "", None, bool(found)
        if inst and include_version:
            try:
                p = _run_probe([*exe, "--version"], timeout=timeout, runner=runner)
                lns = [ln.strip() for ln in f"{p.stdout or ''}\n{p.stderr or ''}".splitlines() if ln.strip()]
                ver, err = (lns[0][:120] if lns else ""), (f"version_rc={p.returncode}" if (p.returncode != 0 and not lns) else None)
            except (OSError, subprocess.TimeoutExpired) as exc:
                err, inst = type(exc).__name__, (False if isinstance(exc, FileNotFoundError) else inst)
        aok, adet, cms = False, "not_installed", []
        if inst:
            if auth_fn is not None:
                ra = auth_fn(h, exe)
                aok, adet, cms = ((bool(ra[0]), str(ra[1]) if len(ra) > 1 else "ok", list(ra[2]) if len(ra) > 2 else [])
                                  if isinstance(ra, tuple) else (bool(ra), "ok" if ra else "unauth", []))
            elif not include_auth or mocked:
                aok, adet = True, "mocked_or_skipped"
            else:
                aok, adet, cms = _probe_auth(h, exe, timeout=timeout, runner=runner)
        ak = "verified_cli" if adet.startswith(("oauth:", "cli_auth_ok", "agy_usage_ok")) else ("env" if adet.startswith("env:") else ("config_file" if aok else "none"))
        hs[h] = _probe_row(bool(inst and aok), inst, aok, adet, found, exe, cms, t0, acp=(h == "agy"), aff=_ROLE_AFF[h], extra={"auth_kind": ak, "version": ver, "error": err})
    if include_custom:
        cmap: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(OSError, PermissionError, ValueError):
            cmap = load_custom_harnesses(path=custom_path)
        for cn, s in cmap.items():
            t0, c0 = time.perf_counter(), (s["command"][0] if s["command"] else "")
            fb = (s.get("base_url") or None) if s["protocol"] == "openai-compat" else (c0 if Path(c0).is_file() else (which_fn or shutil.which)(c0))
            inst, aenvs = bool(fb), s.get("auth_env") or []
            aok = True if not aenvs else any(bool(os.environ.get(ek, "").strip()) for ek in aenvs)
            chs[cn] = _probe_row(bool(inst and aok), inst, aok, ("env_ok" if aok else f"missing_env:{','.join(aenvs)}"), fb, s["command"], s["models"], t0,
                                 resume=bool(s["resume_args"] or s["protocol"] == "acp"), acp=(s["protocol"] == "acp"),
                                 sb=bool(s["sandboxed_readonly"]), aff=s["role_affinity"], extra={"protocol": s["protocol"], "version": ""})
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    probes = (("coding", "coder", True), ("math", "math-redteam", False), ("review", "reviewer", False),
              ("long-context", "whole-repo-closeread", False), ("fast", "fast-map", False), ("research", "researcher", False))
    rec = {b: {k: s[k] for k in ("harness", "model", "reason")} for b, r, w in probes for s in [select_harness("auto", role=r, write_enabled=w, available=hs, profile=prof)]}
    return {"ok": True, "harnesses": hs, "optional_harnesses": {}, "custom_harnesses": chs, "available_harnesses": [h for h in SUPPORTED_HARNESSES if hs[h]["available"]],
            "unauthenticated_harnesses": [h for h in SUPPORTED_HARNESSES if hs[h]["installed"] and not hs[h]["auth_ok"]],
            "recommended_by_role": {k: rec[k]["harness"] for k in ("coding", "review", "research")}, "recommended_pairs": rec,
            "total_probe_ms": round((time.perf_counter() - t_all) * 1000.0, 1)}
def classify_role_bucket(role: str = "", *, write_enabled: bool = False) -> str:
    rs = (role or "").strip()
    return ("math" if _MATH_RE.search(rs) else ("long-context" if _LONG_RE.search(rs) else (
        "fast" if (_FAST_RE.search(rs) and not write_enabled) else ("coding" if (write_enabled or _CODE_RE.search(rs)) else ("review" if _REV_RE.search(rs) else "research")))))
def _model_preferred_harness(model: str) -> str | None:
    if not (bare := (model or "").strip().lower()):
        return None
    pfx, tail = (bare.split("/", 1)[0] if "/" in bare else ""), bare.split("/")[-1].split(":")[0]
    if is_disallowed_pi_bridge_model(bare) or pfx in ("agy", "agy-cli", "antigravity"):
        return "agy"
    if pfx in ("anthropic", "claude") or tail.startswith("claude-"):
        return "claude"
    if pfx in ("codex", "openai", "openai-codex") or tail.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return "codex"
    return "gemini" if (pfx in ("google", "gemini") or tail.startswith(("gemini-", "gemini-4", "gemini-helium"))) else "pi"
def infer_harness_for_model(model: str, *, harness_preference: str = "native-first", pi_models: list[str] | set[str] | None = None) -> tuple[str, list[str]]:
    raw = (model or "").strip()
    if is_disallowed_pi_bridge_model(raw):
        return "agy", ["agy"]
    pref = _model_preferred_harness(raw) or "pi"
    if pref == "codex":
        pi_has = bool(pi_models and any(str(m).lower() in (raw.lower(), f"codex/{raw}".lower()) for m in pi_models))
        return ("pi", ["pi", "codex"]) if (harness_preference == "pi-first" or (harness_preference == "auto" and pi_has)) else ("codex", ["codex", "pi"])
    return {"agy": ("agy", ["agy"]), "claude": ("claude", ["claude", "agy", "pi"]), "gemini": ("agy", ["agy", "gemini"])}.get(pref, ("pi", ["pi"]))
def is_model_compatible_with_harness(harness: str, model: str) -> bool:
    h, raw = (harness or "").strip().lower(), (model or "").strip()
    return True if not raw else (False if (h == "pi" and is_disallowed_pi_bridge_model(raw)) else (h in infer_harness_for_model(raw)[1]))
def _default_model_for_harness(harness: str, *, write_enabled: bool = False, bucket: str = "", profile: dict[str, Any] | None = None) -> str:
    prof, eb = (profile if isinstance(profile, dict) else _profile.load_profile()), (bucket or ("coding" if write_enabled else "research"))
    pools, mmap = _prof_map(prof, "quota_pools"), _prof_map(prof, "models")
    cands = [*(str(m).strip() for pn in _B_POOLS.get(eb, ()) for m in (pools.get(pn) or ())), *(str(mmap.get(rk) or "").strip() for rk in _B_ROLES.get(eb, ()))]
    for c in cands:
        if c and not _profile.is_unmapped_role(c) and is_model_compatible_with_harness(harness, c):
            pref = _model_preferred_harness(c)
            if harness == "pi" or (harness == "agy" and pref in ("agy", "gemini", "claude")) or (harness in ("codex", "claude", "gemini") and pref == harness):
                return c
    if harness == "pi":
        pi_cands = ((_profile.role_model(r) or "").strip() for r in ("swarm-worker", "pi-worker"))
        return next((c for c in pi_cands if c and c not in ("swarm-worker", "pi-worker") and not _profile.is_unmapped_role(c)), DEFAULT_SWARM_FALLBACK_MODEL)
    if harness == "agy":
        return "claude-sonnet-5-5-high" if write_enabled else "gemini-4-carbon-high"
    rfb = {"codex": ("engineering-worker" if write_enabled else "cross-family-reviewer"), "claude": "editorial-reviewer"}.get(harness)
    c = _profile.role_model(rfb) if rfb else ""
    return c if (c and not _profile.is_unmapped_role(c) and _model_preferred_harness(c) == harness) else ""
def _alias_hit(alias: str, target: str) -> bool:
    a, t = (alias or "").strip().lower(), (target or "").strip().lower()
    return bool(a and t and (a == t or re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", t)))
def _pair_quota_penalty(harness: str, model: str, *, cooldowns: dict[str, Any], providers: dict[str, Any]) -> int:
    lm, ha = (model or "").strip().lower(), _H_PROV.get(harness, (harness,))
    aliases = (*ha, *(t for t in (lm, lm.split("/", 1)[0] if "/" in lm else "", lm.split("/")[-1]) if t))
    if any((lm and _alias_hit(lm, str(k).lower())) or any(_alias_hit(a, str(k).lower()) for a in ha) for k in cooldowns):
        return 2
    pmap, pen = (_prof_map(providers, "providers") or providers), 0
    for pn, pi in pmap.items():
        if isinstance(pi, dict) and any(_alias_hit(a, str(pn).lower()) for a in aliases):
            st = str(pi.get("pace_status") or pi.get("status") or "").lower()
            if pi.get("cooled_down") is True or pi.get("available") is False or st in ("exhausted", "blocked", "rate_limited"):
                return 2
            pen = max(pen, 1) if st in ("conserve", "warning", "low") else pen
    return pen
def _tier_candidates(tier: str, profile: dict[str, Any]) -> list[str]:
    if isinstance(raw := _prof_map(profile, "capability_tiers").get(tier), list) and raw:
        return _slist(raw)
    pools, tp = _prof_map(profile, "quota_pools"), {"bulk-free": ("research", "fast"), "workhorse": ("coding", "review"), "flagship": ("math", "review", "coding")}.get(tier, ())
    out = [m for pn in tp for m in _slist(pools.get(pn))]
    return [*out, *(m for m in DEFAULT_TIER_CANDIDATES.get(tier, ()) if m not in out)]
def next_escalation_tier(current_tier: str, *, consecutive_failures: int, escalate_after: int = 2, max_tier: str = "flagship") -> str | None:
    cur, cap = (current_tier or "bulk-free").strip().lower(), (max_tier or "flagship").strip().lower()
    if consecutive_failures < max(1, int(escalate_after)) or cur not in ESCALATION_LADDER or cap not in ESCALATION_LADDER:
        return None
    idx, cidx = ESCALATION_LADDER.index(cur), ESCALATION_LADDER.index(cap)
    return ESCALATION_LADDER[idx + 1] if idx < cidx else None
def _ready_state(available: dict[str, dict[str, Any]] | None, prof: dict[str, Any], which_fn: Any, auth_fn: Any) -> tuple[dict[str, dict[str, Any]], set[str], list[str]]:
    pmap = available if isinstance(available, dict) else probe_harnesses(include_version=False, include_auth=True, which_fn=which_fn, auth_fn=auth_fn, profile=prof)["harnesses"]
    ready = {h for h in SUPPORTED_HARNESSES if isinstance(pmap.get(h), dict) and pmap[h].get("available")}
    pi_m = [str(m) for m in ((pmap.get("pi") or {}).get("configured_models") or []) if not is_disallowed_pi_bridge_model(str(m))]
    return pmap, ready, pi_m
def _expand_pairs(
    cands: list[str], *, ready: set[str], pref: str, pi_m: list[str], seen: set[tuple[str, str]],
    out: list[tuple[str, str]], all_compat: bool = False, skip_lineage: str = "",
) -> None:
    for m in cands:
        if not (ms := str(m).strip()) or _profile.is_unmapped_role(ms) or is_disallowed_pi_bridge_model(ms) or (skip_lineage and _profile.model_lineage(ms) == skip_lineage):
            continue
        prim, compat = infer_harness_for_model(ms, harness_preference=pref, pi_models=pi_m)
        for h in (prim, *(c for c in compat if c != prim)):
            if (not ready or h in ready) and not (h == "pi" and is_disallowed_pi_bridge_model(ms)):
                if (sig := (h, ms.lower())) not in seen:
                    seen.add(sig)
                    out.append((h, ms))
                if not all_compat:
                    break
_order_quota = lambda pairs, cds, provs: [p for _, p in sorted(enumerate(pairs), key=lambda it: (_pair_quota_penalty(it[1][0], it[1][1], cooldowns=cds, providers=provs), it[0]))]
def _sel_res(h: str, m: str, bucket: str, tier: str, prof: dict[str, Any], fb: list[tuple[str, str]], reason: str, **extra: Any) -> dict[str, Any]:
    return {
        **extra, "harness": h, "model": m, "bucket": bucket, "tier": tier, "model_tier": _metering.classify_model_tier(m, profile=prof),
        "fallback_pairs": fb, "fallback_chain": list(dict.fromkeys(fh for fh, _ in fb if fh != h)), "reason": reason,
    }
def resolve_redteam_pair(
    author_model: str, *, available: dict[str, dict[str, Any]] | None = None, profile: dict[str, Any] | None = None,
    strict: bool = True, allow_network: bool = False, which_fn=None, auth_fn=None,
) -> dict[str, Any]:
    prof, alin = (profile if isinstance(profile, dict) else _profile.load_profile()), (_profile.model_lineage(author_model) if author_model else "")
    pmap, ready, pi_m = _ready_state(available, prof, which_fn, auth_fn)
    cands, seen = [], set()
    _expand_pairs(
        [*_tier_candidates("flagship", prof), *_tier_candidates("workhorse", prof), *_tier_candidates("bulk-free", prof)],
        ready=ready, pref=str(prof.get("harness_preference") or "pi-first").strip().lower(), pi_m=pi_m, seen=seen, out=cands, skip_lineage=alin,
    )
    if not cands:
        if strict:
            err = f"no ready cross-family verifier outside lineage `{alin or 'unknown'}`"
            return {
                "ok": False, "error_code": "NO_CROSS_FAMILY_HARNESS", "author_lineage": alin,
                "error": err, "harness": "", "model": "", "fallback_pairs": [], "fallback_chain": [],
            }
        sel = select_harness("auto", role="reviewer", available=pmap, profile=prof, allow_network=allow_network)
        return {"ok": True, "warning": "cross_family_unavailable", "author_lineage": alin, **sel}
    ordered = _order_quota(cands, _quota.load_cooldowns(), {})
    h0, m0 = ordered[0]
    vlin = _profile.model_lineage(m0)
    rsn = f"redteam:cross_family({alin or 'any'}->{vlin or 'other'})"
    return _sel_res(h0, m0, "review", "redteam", prof, ordered[1:], rsn, ok=True, author_lineage=alin, verifier_lineage=vlin)
def select_harness(
    requested: str = "auto", *, role: str = "", tier: str = "", write_enabled: bool = False, allow_unsandboxed: bool = False,
    model: str = "", author_model: str = "", available: dict[str, dict[str, Any]] | None = None,
    profile: dict[str, Any] | None = None, allow_network: bool = False, which_fn=None, auth_fn=None, custom_path: Path | None = None,
) -> dict[str, Any]:
    req = (requested or "auto").strip().lower()
    cmap = load_custom_harnesses(path=custom_path) if req not in VALID_HARNESS_OPTS else {}
    if req not in VALID_HARNESS_OPTS and req not in cmap:
        raise ValueError(f"harness must be one of {', '.join(VALID_HARNESS_OPTS)} (or registered in ~/.rds/harnesses.json)")
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    bucket, etier = classify_role_bucket(role, write_enabled=write_enabled), (tier or "").strip().lower()
    exp_m = "" if (model or "").strip().lower() == "auto" else (model or "").strip()
    if req != "auto":
        if req in cmap and not write_enabled and not allow_unsandboxed and not cmap[req]["sandboxed_readonly"]:
            raise PermissionError(f"UNSANDBOXED_HARNESS_REFUSED: custom harness `{req}` is not sandboxed for read-only mode")
        if req == "pi" and is_disallowed_pi_bridge_model(exp_m):
            raise PermissionError(f"OFFICIAL_PATH_ONLY: `{exp_m}` cannot route Gemini through `pi`; use official `agy` or `gemini`")
        dm = _default_model_for_harness(req, write_enabled=write_enabled, bucket=bucket, profile=prof)
        eff_m = (exp_m or (cmap[req]["models"][0] if cmap[req]["models"] else "")) if req in cmap else (exp_m if (exp_m and is_model_compatible_with_harness(req, exp_m)) else dm)
        return _sel_res(req, eff_m, bucket, etier or "explicit", prof, [], f"explicit:{req}")
    if etier == "redteam":
        return resolve_redteam_pair(author_model, available=available, profile=prof, strict=True, allow_network=allow_network, which_fn=which_fn, auth_fn=auth_fn)
    _, ready, pi_cfg = _ready_state(available, prof, which_fn, auth_fn)
    pref, raw_pairs, seen = str(prof.get("harness_preference") or ("pi-first" if etier else "native-first")).strip().lower(), [], set()
    _expand_pairs([exp_m], ready=ready, pref=pref, pi_m=pi_cfg, seen=seen, out=raw_pairs, all_compat=True) if exp_m else None
    _expand_pairs(_tier_candidates(etier, prof), ready=ready, pref=pref, pi_m=pi_cfg, seen=seen, out=raw_pairs, all_compat=True) if etier in ESCALATION_LADDER else None
    pools, mmap = _prof_map(prof, "quota_pools"), _prof_map(prof, "models")
    pms = list(dict.fromkeys(m for pn in _B_POOLS.get(bucket, ()) for m in _slist(pools.get(pn))))
    if bucket == "long-context":
        lh = [m for m in [*pms, *pi_cfg] if _LONG_M_RE.search(str(m))]
        pms = [*lh, *(m for m in pms if m not in lh)]
    if not etier and bucket in ("coding", "math") and pref != "pi-first" and ("codex" in ready or not ready):
        nat = [m for m in pms if _model_preferred_harness(m) == "codex"]
        pms = [*nat, *(m for m in pms if m not in nat)]
    _expand_pairs([*pms, *(str(mmap.get(rk) or "").strip() for rk in _B_ROLES.get(bucket, ()))], ready=ready, pref=pref, pi_m=pi_cfg, seen=seen, out=raw_pairs)
    base_h = list(_B_ORDER.get(bucket, SUPPORTED_HARNESSES))
    def_m = lambda hh: _default_model_for_harness(hh, write_enabled=write_enabled, bucket=bucket, profile=prof)
    for h in base_h:
        if (not ready or h in ready) and not any(ph == h for ph, _ in raw_pairs):
            dm = def_m(h)
            if not (h == "pi" and is_disallowed_pi_bridge_model(dm)) and (sig := (h, dm.lower())) not in seen:
                seen.add(sig)
                raw_pairs.append((h, dm))
    filtered = [p for p in raw_pairs if (not ready or p[0] in ready)] or [(h, def_m(h)) for h in base_h]
    cds, provs = {}, {}
    with contextlib.suppress(Exception):
        cds = _quota.load_cooldowns() or {}
    with contextlib.suppress(Exception):
        if pools or etier:
            ps = _quota.summarize_providers(_quota.fetch_gateway_state(allow_network=allow_network, fresh_only=True, include_agy=("agy" in ready))[0]) or {}
            provs = _prof_map(ps, "providers") or (ps if isinstance(ps, dict) else {})
    ordered = _order_quota(filtered, cds, provs)
    ch, cm, mhint = ordered[0][0], ordered[0][1], (_model_preferred_harness(exp_m) if exp_m else None)
    reason = (f"tier:{etier}" if etier else f"auto:{bucket}") + (f"+model:{mhint}" if mhint else "") + ("" if ready else "+no_cli_probed")
    return _sel_res(ch, cm, bucket, etier or bucket, prof, ordered[1:], reason)
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds ops probe-harnesses", description="Probe installed and authenticated local harness CLIs.")
    p_pr = ap.add_subparsers(dest="cmd").add_parser("probe")
    [p_pr.add_argument(fl, action="store_true") for fl in ("--no-version", "--no-auth", "--include-optional", "--json")]
    p_pr.add_argument("--timeout", type=float, default=4.0)
    a = ap.parse_args((list(sys.argv[1:]) if argv is None else list(argv)) or ["probe"])
    inc_opt = bool(getattr(a, "include_optional", False))
    rep = probe_harnesses(
        include_version=not getattr(a, "no_version", False), include_auth=not getattr(a, "no_auth", False),
        include_optional=inc_opt, timeout=getattr(a, "timeout", 4.0),
    )
    if getattr(a, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    print(f"RDS HARNESSES (total_probe_ms={rep['total_probe_ms']}ms):")
    for h in (ALL_HARNESSES if inc_opt else SUPPORTED_HARNESSES):
        i = rep["harnesses"][h]
        v, an = (f" {i['version']}" if i["version"] else ""), (f" [{i['auth_detail']}]" if i.get("auth_detail") else "")
        print(f"  {h:8s} {i['status']:7s} {i['probe_ms']:6.1f}ms{v}{an}  ({i['path'] or 'not installed'})")
    [print(f"  {cn:8s} {ci['status']:7s} {ci['probe_ms']:6.1f}ms [custom:{ci['protocol']}]") for cn, ci in (rep.get("custom_harnesses") or {}).items()]
    [print(f"  {rk:12s}: {p['harness']} x {p['model'] or '(cli-default)'}  ({p['reason']})") for rk, p in (rep.get("recommended_pairs") or {}).items()]
    return 0
if __name__ == "__main__":
    raise SystemExit(main())
