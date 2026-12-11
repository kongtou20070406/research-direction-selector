"""Read-only Clash / Mihomo proxy-pool observer and per-domain rule tracer (0-token, stdlib-only).

Queries the local Clash/Mihomo REST controller (bypassing HTTP_PROXY for localhost) to resolve
which policy group and leaf exit node actually serve each research endpoint (Colab, Gemini,
OpenAI, Claude, Cursor, GitHub, HuggingFace, and ipinfo.io). Prevents agents from misreading
`ipinfo.io` (MATCH/default pool) as the exit node for rule-split AI/Colab traffic, and flags
dead (`0ms`), `REJECT`, or manually pinned (`Selector`) pools without mutating Clash config.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import rds_profile  # noqa: E402

CACHE_TTL_SEC = 30.0
DEFAULT_TEST_URL = "https://www.gstatic.com/generate_204"

DEFAULT_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("colab", "colab.research.google.com"),
    ("colab_runtime", "runtime.prod.r.colab.dev"),
    ("colab_api", "colab.pa.googleapis.com"),
    ("gemini", "generativelanguage.googleapis.com"),
    ("openai", "api.openai.com"),
    ("claude", "api.anthropic.com"),
    ("cursor", "api.cursor.sh"),
    ("github", "github.com"),
    ("huggingface", "huggingface.co"),
    ("ipinfo", "ipinfo.io"),
)
CRITICAL_KEYS = frozenset({"colab", "colab_runtime", "gemini", "openai", "claude", "cursor", "github"})

_CTRL_RE = re.compile(r"^\s*external-controller\s*:\s*['\"]?([^'\"#\r\n]+)", re.M)
_SEC_RE = re.compile(r"^\s*secret\s*:\s*['\"]?([^'\"#\r\n]*)", re.M)
_PORT_RE = re.compile(r"^\s*mixed-port\s*:\s*(\d+)", re.M)
_DEFAULT_EXCLUDE_RE = re.compile(r"(?i)^(?:DIRECT|REJECT|COMPATIBLE|PASS)$|到期|剩余|流量|官网|重置|套餐|expire|traffic|notice")
_BUILTIN_PROTECTED_GROUPS = frozenset({"GLOBAL", "DIRECT", "REJECT"})


def _cache_path() -> Path:
    custom = os.environ.get("RDS_PROXY_CACHE_DIR", "").strip()
    base = Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds")
    return base / "proxy_cache.json"


def _candidate_config_paths(profile: dict[str, Any] | None = None) -> list[Path]:
    prof = profile if profile is not None else rds_profile.load_profile()
    cands: list[Path] = []
    for raw in (os.environ.get("RDS_CLASH_CONFIG", "").strip(), str(prof.get("clash_config") or "").strip()):
        if raw:
            cands.append(Path(raw).expanduser())
    if "PYTEST_CURRENT_TEST" not in os.environ or os.environ.get("RDS_PROXY_LIVE_IN_TEST"):
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            cv = Path(appdata) / "io.github.clash-verge-rev.clash-verge-rev"
            cands.extend([cv / "clash-verge.yaml", cv / "config.yaml"])
        home = Path.home()
        cands.extend([home / ".config/mihomo/config.yaml", home / ".config/clash/config.yaml"])
    out: list[Path] = []
    seen: set[str] = set()
    for p in cands:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def discover_controller(profile: dict[str, Any] | None = None) -> tuple[str | None, str, str | None]:
    """Return `(controller_url, secret, config_source)` strictly in-memory (secret is never logged)."""
    prof = profile if profile is not None else rds_profile.load_profile()
    env_ctrl = os.environ.get("RDS_CLASH_CONTROLLER", "").strip() or str(prof.get("clash_controller") or "").strip()
    env_sec = os.environ.get("RDS_CLASH_SECRET", "").strip()
    ctrl: str | None = env_ctrl or None
    sec = env_sec
    src: str | None = "env/profile" if env_ctrl else None

    for cfg in _candidate_config_paths(prof):
        if not cfg.is_file():
            continue
        try:
            text = cfg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not ctrl:
            m = _CTRL_RE.search(text)
            if m and m.group(1).strip():
                ctrl = m.group(1).strip()
                src = str(cfg)
        if not sec:
            ms = _SEC_RE.search(text)
            if ms and ms.group(1).strip():
                sec = ms.group(1).strip()
        if ctrl:
            break

    if not ctrl:
        return None, "", None
    if not ctrl.startswith(("http://", "https://")):
        ctrl = "http://" + ctrl
    return ctrl.rstrip("/"), sec, src


def _local_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _api_get(ctrl: str, sec: str, path: str, *, timeout: float = 2.0) -> Any | None:
    headers = {"Accept": "application/json"}
    if sec:
        headers["Authorization"] = f"Bearer {sec}"
    req = urllib.request.Request(f"{ctrl}{path}", headers=headers)
    try:
        with _local_opener().open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _api_put(ctrl: str, sec: str, path: str, payload: dict[str, Any], *, timeout: float = 3.0) -> tuple[bool, int, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if sec:
        headers["Authorization"] = f"Bearer {sec}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(f"{ctrl}{path}", data=body, headers=headers, method="PUT")
    try:
        with _local_opener().open(req, timeout=timeout) as resp:
            return True, int(getattr(resp, "status", 204) or 204), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        return False, int(exc.code), err_body[:240]
    except (OSError, urllib.error.URLError) as exc:
        return False, 0, str(exc)[:240]


def _invalidate_cache() -> None:
    try:
        _cache_path().unlink(missing_ok=True)
    except OSError:
        pass


def switch_allowed_for_group(group: str, profile: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Check opt-in profile policy before mutating a runtime Selector group (never edits YAML)."""
    prof = profile if profile is not None else rds_profile.load_profile()
    env_flag = os.environ.get("RDS_ALLOW_PROXY_SWITCH", "").strip().lower()
    enabled = bool(prof.get("allow_proxy_switch")) or env_flag in {"1", "true", "yes"}
    if not enabled:
        return False, "proxy switching disabled (set allow_proxy_switch=true in profile.json to authorize agents)"
    raw_groups = prof.get("proxy_switch_groups")
    if isinstance(raw_groups, list) and raw_groups:
        allowed = {str(g).strip() for g in raw_groups if str(g).strip()}
        if group not in allowed:
            return False, f"group '{group}' is not in profile.json proxy_switch_groups ({sorted(allowed)})"
    elif group in _BUILTIN_PROTECTED_GROUPS:
        return False, f"protected group '{group}' requires explicit inclusion in proxy_switch_groups"
    return True, "allowed"


def fetch_controller_snapshot(
    *,
    refresh: bool = False,
    allow_network: bool = True,
    include_connections: bool = False,
    profile: dict[str, Any] | None = None,
    timeout: float = 2.0,
) -> dict[str, Any] | None:
    """Fetch `/version`, `/configs`, `/proxies`, `/rules` (and optional `/connections`) with 30s cache."""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_PROXY_LIVE_IN_TEST"):
        return None
    cache_p, now = _cache_path(), time.time()
    stale: dict[str, Any] | None = None
    if cache_p.is_file() and not include_connections:
        try:
            cached = json.loads(cache_p.read_text(encoding="utf-8-sig"))
            if isinstance(cached, dict) and isinstance(cached.get("proxies"), dict):
                stale = cached
                if not refresh and (now - float(cached.get("ts", 0.0))) <= CACHE_TTL_SEC:
                    return cached
        except (OSError, ValueError):
            pass
    if not allow_network:
        return stale

    ctrl, sec, _src = discover_controller(profile)
    if not ctrl:
        return stale
    ver = _api_get(ctrl, sec, "/version", timeout=timeout)
    proxies_raw = _api_get(ctrl, sec, "/proxies", timeout=timeout)
    rules_raw = _api_get(ctrl, sec, "/rules", timeout=timeout)
    cfg_raw = _api_get(ctrl, sec, "/configs", timeout=timeout)
    if not isinstance(proxies_raw, dict) or not isinstance(proxies_raw.get("proxies"), dict):
        return stale
    complete_snap = isinstance(rules_raw, dict) and isinstance(cfg_raw, dict)
    if not complete_snap and stale is not None:
        return stale
    snap: dict[str, Any] = {
        "ts": now,
        "controller": ctrl,
        "version": ver if isinstance(ver, dict) else {},
        "configs": {
            k: cfg_raw.get(k) for k in ("mode", "mixed-port", "port", "socks-port", "allow-lan")
        } if isinstance(cfg_raw, dict) else {},
        "proxies": proxies_raw.get("proxies") or {},
        "rules": (rules_raw.get("rules") or []) if isinstance(rules_raw, dict) else [],
    }
    if include_connections:
        conns = _api_get(ctrl, sec, "/connections", timeout=timeout)
        if isinstance(conns, dict) and isinstance(conns.get("connections"), list):
            snap["connections"] = conns["connections"]
    elif complete_snap:
        try:
            cache_p.parent.mkdir(parents=True, exist_ok=True)
            cache_p.write_text(json.dumps(snap, ensure_ascii=False) + "\n", encoding="utf-8")
        except OSError:
            pass
    return snap


def probe_node_delay(node_name: str, *, profile: dict[str, Any] | None = None, url: str = DEFAULT_TEST_URL, timeout_ms: int = 3000) -> int | None:
    """Run a non-destructive Mihomo delay probe on one proxy node (returns ms or 0/None on failure)."""
    ctrl, sec, _ = discover_controller(profile)
    if not ctrl or not node_name:
        return None
    enc = urllib.parse.quote(node_name, safe="")
    qs = urllib.parse.urlencode({"timeout": int(timeout_ms), "url": url})
    res = _api_get(ctrl, sec, f"/proxies/{enc}/delay?{qs}", timeout=max(3.5, timeout_ms / 1000.0 + 1.5))
    if isinstance(res, dict) and isinstance(res.get("delay"), (int, float)):
        return int(res["delay"])
    return 0


def match_domain_rule(host: str, rules: list[dict[str, Any]]) -> tuple[str, str]:
    """Evaluate Mihomo's ordered domain rules and return `(target_group, matched_rule_text)`."""
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return "UNKNOWN", "NONE"
    for r in rules:
        if not isinstance(r, dict):
            continue
        rtype = str(r.get("type") or "").strip().upper()
        payload = str(r.get("payload") or "").strip()
        p_low = payload.lower()
        target = str(r.get("proxy") or "").strip()
        if not target:
            continue
        if rtype == "DOMAIN" and h == p_low:
            return target, f"DOMAIN,{payload}"
        if rtype == "DOMAINSUFFIX" and (h == p_low or h.endswith("." + p_low)):
            return target, f"DOMAINSUFFIX,{payload}"
        if rtype == "DOMAINKEYWORD" and p_low and p_low in h:
            return target, f"DOMAINKEYWORD,{payload}"
        if rtype == "DOMAINREGEX" and payload:
            try:
                if re.search(payload, h, re.I):
                    return target, f"DOMAINREGEX,{payload}"
            except re.error:
                pass
        if rtype == "MATCH":
            return target, "MATCH"
    return "DIRECT", "IMPLICIT_DIRECT"


def resolve_proxy_chain(start: str, proxies: dict[str, Any]) -> list[str]:
    """Follow Mihomo `now` pointers from a policy group down to the concrete leaf node (cycle-safe)."""
    chain: list[str] = []
    cur = (start or "").strip()
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        info = proxies.get(cur)
        if not isinstance(info, dict):
            break
        nxt = str(info.get("now") or "").strip()
        if not nxt or nxt == cur:
            break
        cur = nxt
    return chain


def _last_delay_ms(node_info: dict[str, Any] | None) -> int | None:
    if not isinstance(node_info, dict):
        return None
    hist = node_info.get("history")
    if isinstance(hist, list) and hist:
        last = hist[-1]
        if isinstance(last, dict) and isinstance(last.get("delay"), (int, float)):
            return int(last["delay"])
    return None


def trace_domain(
    host: str,
    rules: list[dict[str, Any]],
    proxies: dict[str, Any],
    *,
    mode: str = "rule",
) -> dict[str, Any]:
    """Trace a domain through Mihomo rules + policy groups to its leaf node and last health reading."""
    m_low = (mode or "rule").strip().lower()
    if m_low == "direct":
        group, matched = "DIRECT", "MODE:DIRECT"
    elif m_low == "global":
        group, matched = "GLOBAL", "MODE:GLOBAL"
    else:
        group, matched = match_domain_rule(host, rules)
    chain = resolve_proxy_chain(group, proxies)
    grp_info = proxies.get(group) if isinstance(proxies.get(group), dict) else {}
    leaf = chain[-1] if chain else group
    leaf_info = proxies.get(leaf) if isinstance(proxies.get(leaf), dict) else {}
    delay = _last_delay_ms(leaf_info)
    alive = leaf_info.get("alive") if isinstance(leaf_info.get("alive"), bool) else (None if delay is None else delay > 0)
    return {
        "host": host,
        "matched_rule": matched,
        "group": group,
        "group_type": str(grp_info.get("type") or ("Builtin" if group in ("DIRECT", "REJECT") else "Unknown")),
        "pool_size": len(grp_info.get("all") or []) if isinstance(grp_info.get("all"), list) else 0,
        "leaf": leaf,
        "delay_ms": delay,
        "alive": alive,
        "chain": chain,
    }


def _summarize_connections(conns: list[dict[str, Any]], host_filter: tuple[str, ...]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for c in conns:
        if not isinstance(c, dict):
            continue
        meta = c.get("metadata") if isinstance(c.get("metadata"), dict) else {}
        host = str(meta.get("host") or meta.get("destinationIP") or "").strip().lower()
        if not host:
            continue
        if host_filter and not any(tok in host for tok in host_filter):
            continue
        chains = [str(x) for x in (c.get("chains") or []) if x]
        chain_str = " -> ".join(reversed(chains))
        key = (host, chain_str)
        if key in seen:
            continue
        seen.add(key)
        out.append({"host": host, "rule": str(c.get("rule") or ""), "chain": chain_str})
        if len(out) >= 15:
            break
    return out


def build_proxy_report(
    *,
    domains: list[str] | None = None,
    refresh: bool = False,
    allow_network: bool = True,
    include_connections: bool = False,
    test_delay: bool = False,
    profile: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a read-only, AI-first report of Mihomo proxy pools, per-domain routes, and anomalies."""
    env_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or rds_profile.profile_str("http_proxy", "")
    snap = snapshot if snapshot is not None else fetch_controller_snapshot(
        refresh=refresh, allow_network=allow_network, include_connections=include_connections, profile=profile
    )
    if snap is None:
        warnings: list[str] = []
        in_pytest = "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_PROXY_LIVE_IN_TEST")
        if not in_pytest and env_proxy and any(tok in env_proxy.lower() for tok in ("127.0.0.1", "localhost")):
            warnings.append(f"HTTP_PROXY={env_proxy} is set but local Clash/Mihomo controller is unreachable.")
        return {
            "controller_online": False,
            "env_proxy": env_proxy,
            "mode": None,
            "mixed_port": None,
            "groups": {},
            "routes": {},
            "ipinfo_differs_from_colab": False,
            "ipinfo_warning": None,
            "warnings": warnings,
            "policy": "Read-only observer: never auto-mutate Clash rules/nodes; inspect true per-domain Mihomo pools instead of curling ipinfo.io.",
        }

    proxies = snap.get("proxies") or {}
    rules = snap.get("rules") or []
    cfg = snap.get("configs") or {}
    mode = str(cfg.get("mode") or "rule").lower()
    mixed_port = cfg.get("mixed-port")

    groups: dict[str, dict[str, Any]] = {}
    for gname, info in sorted(proxies.items()):
        if not isinstance(info, dict) or not info.get("all"):
            continue
        now_node = str(info.get("now") or "")
        leaf_chain = resolve_proxy_chain(gname, proxies)
        leaf_name = leaf_chain[-1] if leaf_chain else now_node
        delay = _last_delay_ms(proxies.get(leaf_name))
        groups[gname] = {
            "type": str(info.get("type") or ""),
            "now": now_node,
            "leaf": leaf_name,
            "pool_size": len(info.get("all") or []),
            "delay_ms": delay,
        }

    endpoint_pairs = [(d, d) for d in domains] if domains else list(DEFAULT_ENDPOINTS)
    routes: dict[str, dict[str, Any]] = {}
    tested_leaves: dict[str, int | None] = {}
    for key, host in endpoint_pairs:
        tr = trace_domain(host, rules, proxies, mode=mode)
        if test_delay and allow_network and tr["leaf"] not in ("DIRECT", "REJECT"):
            if tr["leaf"] not in tested_leaves:
                tested_leaves[tr["leaf"]] = probe_node_delay(tr["leaf"], profile=profile)
            live_ms = tested_leaves[tr["leaf"]]
            if live_ms is not None:
                tr["delay_ms"] = live_ms
                tr["alive"] = live_ms > 0
        routes[key] = tr

    warnings = []
    seen_warn_groups: set[str] = set()
    for key, tr in routes.items():
        if key not in CRITICAL_KEYS and not domains:
            continue
        grp = tr["group"]
        if tr["leaf"] == "REJECT":
            warnings.append(f"{key} ({tr['host']}) resolves to REJECT via {grp}")
        elif tr["delay_ms"] == 0 and grp not in seen_warn_groups:
            seen_warn_groups.add(grp)
            warnings.append(f"{grp} leaf '{tr['leaf']}' reported delay=0ms (dead/timeout) affecting {key}")

    ipinfo_differs = False
    ipinfo_warning: str | None = None
    if "colab" in routes and "ipinfo" in routes:
        rc, ri = routes["colab"], routes["ipinfo"]
        if rc["group"] != ri["group"] or rc["leaf"] != ri["leaf"]:
            ipinfo_differs = True
            ipinfo_warning = (
                f"ipinfo.io uses '{ri['group']}' ({ri['leaf']}), NOT Colab's '{rc['group']}' ({rc['leaf']}); "
                "never use curl ipinfo.io to check Colab/AI exit nodes."
            )

    prof = profile if profile is not None else rds_profile.load_profile()
    switch_on = bool(prof.get("allow_proxy_switch")) or os.environ.get("RDS_ALLOW_PROXY_SWITCH", "").strip().lower() in {"1", "true", "yes"}
    policy_str = (
        "Runtime Selector switching enabled via Mihomo API for authorized groups (never edits YAML); inspect per-domain pools instead of curling ipinfo.io."
        if switch_on
        else "Read-only observer: never auto-mutate Clash rules/nodes; inspect true per-domain Mihomo pools instead of curling ipinfo.io."
    )
    notes: list[str] = []
    if "colab" in routes and "colab_runtime" in routes:
        rc, rr = routes["colab"], routes["colab_runtime"]
        if rc["group"] != rr["group"] or rc["leaf"] != rr["leaf"]:
            notes.append(
                f"Colab split-brain routing: colab.research.google.com uses '{rc['group']}' ({rc['leaf']}) "
                f"while *.prod.r.colab.dev uses '{rr['group']}' ({rr['leaf']}); route *.colab.dev to the same US pool."
            )
    if "colab" in routes and routes["colab"]["group_type"].lower() == "selector":
        rc = routes["colab"]
        ok_sw, _ = switch_allowed_for_group(rc["group"], prof)
        heal_tip = " Run `rds proxy heal --domain colab.research.google.com --match 美国,US --ai` (add `--force` to rotate off 503/412)." if ok_sw else ""
        notes.append(
            f"Colab pool '{rc['group']}' is a manual Selector pinned to '{rc['leaf']}' "
            f"(pool={rc['pool_size']}); it will not auto-failover on 412/429/timeout.{heal_tip}"
        )

    out: dict[str, Any] = {
        "controller_online": True,
        "version": (snap.get("version") or {}).get("version"),
        "env_proxy": env_proxy,
        "mode": mode,
        "mixed_port": mixed_port,
        "groups": groups,
        "routes": routes,
        "ipinfo_differs_from_colab": ipinfo_differs,
        "ipinfo_warning": ipinfo_warning,
        "notes": notes,
        "warnings": warnings,
        "allow_proxy_switch": switch_on,
        "policy": policy_str,
    }
    if include_connections:
        toks = ("google", "colab", "github", "openai", "anthropic", "claude", "cursor", "grok", "huggingface")
        out["active_connections"] = _summarize_connections(snap.get("connections") or [], toks)
    return out


def colab_route_tag(*, profile: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None) -> str:
    """Return a concise 1-line Colab proxy route tag for colab_hub logs/status, or '' if unavailable."""
    rep = build_proxy_report(
        domains=["colab.research.google.com"],
        refresh=False,
        allow_network=(snapshot is None),
        profile=profile,
        snapshot=snapshot,
    )
    if not rep.get("controller_online"):
        return ""
    tr = rep["routes"].get("colab.research.google.com")
    if not tr:
        return ""
    delay = f"{tr['delay_ms']}ms" if tr["delay_ms"] is not None else "?ms"
    return f"{tr['group']} -> {tr['leaf']} ({delay}, {tr['group_type']})"


def _resolve_target_group(
    snap: dict[str, Any],
    *,
    group: str | None = None,
    domain: str | None = None,
) -> tuple[str | None, dict[str, Any] | None, str | None]:
    proxies = snap.get("proxies") or {}
    if group:
        info = proxies.get(group)
        if not isinstance(info, dict) or not info.get("all"):
            return None, None, f"proxy group not found: {group!r}"
        return group, info, None
    host = (domain or "colab.research.google.com").strip()
    mode = str((snap.get("configs") or {}).get("mode") or "rule").lower()
    tr = trace_domain(host, snap.get("rules") or [], proxies, mode=mode)
    gname = tr["group"]
    info = proxies.get(gname)
    if not isinstance(info, dict) or not info.get("all"):
        return None, None, f"domain {host!r} resolves to non-group target {gname!r}"
    return gname, info, None


def list_group_nodes(
    *,
    group: str | None = None,
    domain: str | None = None,
    match: str | None = None,
    exclude: str | None = None,
    test_delay: bool = False,
    max_probes: int = 16,
    profile: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    probe_fn=None,
) -> dict[str, Any]:
    """List candidate nodes inside a Mihomo policy group with cached or live delay readings."""
    snap = snapshot if snapshot is not None else fetch_controller_snapshot(refresh=True, allow_network=True, profile=profile)
    if snap is None:
        return {"ok": False, "error": "Clash/Mihomo controller is unreachable"}
    gname, ginfo, err = _resolve_target_group(snap, group=group, domain=domain)
    if err or gname is None or ginfo is None:
        return {"ok": False, "error": err or "target group not found"}
    proxies = snap.get("proxies") or {}
    raw_all = [str(n) for n in (ginfo.get("all") or []) if str(n).strip()]
    if match and "," in match and "|" not in match:
        toks = [p.strip() for p in match.split(",") if p.strip()]
        match_pat = "|".join(
            (rf"(?<![A-Za-z]){re.escape(t)}(?![A-Za-z])" if re.fullmatch(r"[A-Za-z0-9_-]+", t) else re.escape(t))
            for t in toks
        )
    else:
        match_pat = match
    match_re = re.compile(match_pat, re.I) if match_pat else None
    prof = profile if profile is not None else rds_profile.load_profile()
    excl_pat = exclude or str(prof.get("proxy_switch_exclude_regex") or "").strip()
    excl_re = re.compile(excl_pat, re.I) if excl_pat else _DEFAULT_EXCLUDE_RE

    cands = [n for n in raw_all if (match_re is None or match_re.search(n)) and not excl_re.search(n)]
    prober = probe_fn or (lambda n: probe_node_delay(n, profile=prof, timeout_ms=2500))
    live_delays: dict[str, int | None] = {}
    if test_delay and cands:
        probe_list = cands[:max(1, int(max_probes))]
        with ThreadPoolExecutor(max_workers=min(8, len(probe_list))) as ex:
            for name, ms in zip(probe_list, ex.map(prober, probe_list)):
                live_delays[name] = ms

    nodes: list[dict[str, Any]] = []
    for name in cands:
        ninfo = proxies.get(name) if isinstance(proxies.get(name), dict) else {}
        ntype = str(ninfo.get("type") or "")
        delay = live_delays[name] if name in live_delays else _last_delay_ms(ninfo)
        alive = (delay > 0) if delay is not None else bool(ninfo.get("alive", False))
        nodes.append({
            "name": name,
            "type": ntype,
            "is_group": bool(ninfo.get("all")),
            "active": name == ginfo.get("now"),
            "delay_ms": delay,
            "alive": alive,
        })
    nodes.sort(key=lambda r: (0 if r["alive"] else 1, r["delay_ms"] if (r["delay_ms"] or 0) > 0 else 999999, r["name"]))
    return {
        "ok": True,
        "group": gname,
        "group_type": str(ginfo.get("type") or ""),
        "now": str(ginfo.get("now") or ""),
        "total_members": len(raw_all),
        "matched_count": len(nodes),
        "nodes": nodes,
    }


def switch_group_node(
    node: str,
    *,
    group: str | None = None,
    domain: str | None = None,
    test_delay: bool = True,
    force: bool = False,
    profile: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    probe_fn=None,
    put_fn=None,
) -> dict[str, Any]:
    """Switch a Mihomo runtime Selector group to `node` via PUT /proxies/{group} (never edits YAML)."""
    prof = profile if profile is not None else rds_profile.load_profile()
    snap = snapshot if snapshot is not None else fetch_controller_snapshot(refresh=True, allow_network=True, profile=prof)
    if snap is None:
        return {"ok": False, "error": "Clash/Mihomo controller is unreachable"}
    gname, ginfo, err = _resolve_target_group(snap, group=group, domain=domain)
    if err or gname is None or ginfo is None:
        return {"ok": False, "error": err or "target group not found"}
    ok_sw, reason = switch_allowed_for_group(gname, prof)
    if not ok_sw:
        return {"ok": False, "group": gname, "error": reason}
    gtype = str(ginfo.get("type") or "")
    if gtype.lower() != "selector":
        return {"ok": False, "group": gname, "group_type": gtype, "error": f"group '{gname}' is {gtype}, not Selector"}
    members = [str(n) for n in (ginfo.get("all") or [])]
    if node not in members:
        near = [m for m in members if node.lower() in m.lower()][:5]
        return {"ok": False, "group": gname, "error": f"node {node!r} not in group '{gname}'", "suggestions": near}

    prober = probe_fn or (lambda n: probe_node_delay(n, profile=prof, timeout_ms=2500))
    delay_ms: int | None = None
    if test_delay and node not in ("DIRECT", "REJECT"):
        delay_ms = prober(node)
        if not force and (delay_ms is None or delay_ms <= 0):
            return {
                "ok": False,
                "group": gname,
                "node": node,
                "delay_ms": delay_ms,
                "error": f"target node {node!r} failed delay probe ({delay_ms}ms); pass --force to override",
            }

    prev = str(ginfo.get("now") or "")
    enc = urllib.parse.quote(gname, safe="")
    if put_fn is not None:
        ok_put, status, msg = put_fn(f"/proxies/{enc}", {"name": node})
    else:
        ctrl, sec, _ = discover_controller(prof)
        if not ctrl:
            return {"ok": False, "group": gname, "error": "Clash/Mihomo controller URL not found"}
        ok_put, status, msg = _api_put(ctrl, sec, f"/proxies/{enc}", {"name": node})
    if not ok_put:
        return {"ok": False, "group": gname, "previous": prev, "node": node, "http_status": status, "error": msg}
    _invalidate_cache()
    return {
        "ok": True,
        "switched": prev != node,
        "group": gname,
        "previous": prev,
        "selected": node,
        "delay_ms": delay_ms,
        "alive": (delay_ms > 0) if delay_ms is not None else None,
    }


def heal_group_node(
    *,
    group: str | None = None,
    domain: str | None = None,
    match: str | None = None,
    exclude: str | None = None,
    max_probes: int = 12,
    force: bool = False,
    profile: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    probe_fn=None,
    put_fn=None,
) -> dict[str, Any]:
    """Probe the active Selector leaf; if dead (or --force), probe candidates and switch to the fastest alive node."""
    prof = profile if profile is not None else rds_profile.load_profile()
    snap = snapshot if snapshot is not None else fetch_controller_snapshot(refresh=True, allow_network=True, profile=prof)
    if snap is None:
        return {"ok": False, "error": "Clash/Mihomo controller is unreachable"}
    gname, ginfo, err = _resolve_target_group(snap, group=group, domain=domain)
    if err or gname is None or ginfo is None:
        return {"ok": False, "error": err or "target group not found"}
    ok_sw, reason = switch_allowed_for_group(gname, prof)
    if not ok_sw:
        return {"ok": False, "group": gname, "error": reason}
    gtype = str(ginfo.get("type") or "")
    if gtype.lower() != "selector":
        return {"ok": False, "group": gname, "group_type": gtype, "error": f"group '{gname}' is {gtype}, not Selector"}

    cur = str(ginfo.get("now") or "")
    prober = probe_fn or (lambda n: probe_node_delay(n, profile=prof, timeout_ms=2500))
    cur_delay = prober(cur) if (cur and cur not in ("DIRECT", "REJECT")) else 0
    if not force and cur_delay is not None and cur_delay > 0:
        return {
            "ok": True,
            "switched": False,
            "reason": "current_node_alive",
            "group": gname,
            "previous": cur,
            "selected": cur,
            "delay_ms": cur_delay,
            "alive": True,
        }

    listing = list_group_nodes(
        group=gname,
        match=match,
        exclude=exclude,
        test_delay=False,
        profile=prof,
        snapshot=snap,
    )
    if not listing.get("ok"):
        return listing
    candidates = [
        r["name"] for r in listing["nodes"]
        if not r["is_group"] and (not force or r["name"] != cur)
    ]
    if not candidates and force:
        candidates = [r["name"] for r in listing["nodes"] if not r["is_group"]]
    if not candidates:
        return {"ok": False, "group": gname, "previous": cur, "error": "no matching candidate nodes in group"}

    probe_list = candidates[:max(1, int(max_probes))]
    tested: list[tuple[int, str]] = []
    with ThreadPoolExecutor(max_workers=min(8, len(probe_list))) as ex:
        for name, ms in zip(probe_list, ex.map(prober, probe_list)):
            if ms is not None and ms > 0:
                tested.append((int(ms), name))
    if not tested:
        return {
            "ok": False,
            "group": gname,
            "previous": cur,
            "tested_count": len(probe_list),
            "error": f"all {len(probe_list)} probed candidate nodes timed out (0ms)",
        }
    tested.sort(key=lambda pair: (pair[0], pair[1]))
    best_ms, best_node = tested[0]
    res = switch_group_node(
        best_node,
        group=gname,
        test_delay=False,
        force=True,
        profile=prof,
        snapshot=snap,
        put_fn=put_fn,
    )
    if res.get("ok"):
        res["delay_ms"] = best_ms
        res["alive"] = True
        res["previous_delay_ms"] = cur_delay
        res["tested_count"] = len(probe_list)
        res["alive_candidates"] = len(tested)
    return res


def brief_proxy_lines(*, profile: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None) -> list[str]:
    """Return 0 lines when proxy pools are healthy; 1 concise alert line only on dead/REJECT pools."""
    rep = build_proxy_report(refresh=False, allow_network=(snapshot is None), profile=profile, snapshot=snapshot)
    if not rep["warnings"]:
        return []
    heal = "；可用 `rds proxy heal --domain colab.research.google.com --ai` 自动切活节点" if rep.get("allow_proxy_switch") else ""
    return [f"- 代理池告警：{'；'.join(rep['warnings'][:2])}（用 `rds proxy --ai` 核查各域名真实策略组，勿用 ipinfo.io 误判{heal}）"]


def _print_result(res: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("ok"):
        if "nodes" in res:
            print(f"RDS PROXY LIST :: {res['group']} [{res['group_type']}] now={res['now']} ({res['matched_count']}/{res['total_members']})")
            for n in res["nodes"][:20]:
                mark = "*" if n["active"] else " "
                ms = f"{n['delay_ms']}ms" if n["delay_ms"] is not None else "?ms"
                print(f"  {mark} {ms:>7s}  {n['name']}")
        else:
            ms = f"{res['delay_ms']}ms" if res.get("delay_ms") is not None else "?ms"
            act = "SWITCHED" if res.get("switched") else "KEPT"
            print(f"RDS PROXY {act} :: {res['group']}: {res.get('previous')} -> {res.get('selected')} ({ms})")
    else:
        print(f"RDS PROXY ERROR :: {res.get('error')}", file=sys.stderr)
    return 0 if res.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    sub = args_in[0].lower() if args_in and not args_in[0].startswith("-") else ""
    if sub in {"list", "switch", "heal"}:
        ap = argparse.ArgumentParser(prog=f"rds proxy {sub}")
        ap.add_argument("--group", default=None, help="Target Mihomo Selector group name")
        ap.add_argument("--domain", default=None, help="Resolve target group from domain (default: colab.research.google.com)")
        ap.add_argument("--ai", "--json", dest="as_json", action="store_true", help="Emit compact machine-readable JSON")
        if sub == "list":
            ap.add_argument("--match", default=None, help="Regex filter on candidate node names (e.g. '美国|US')")
            ap.add_argument("--exclude", default=None, help="Regex exclusion filter")
            ap.add_argument("--test-delay", action="store_true", help="Probe live delay on matching candidates")
            ap.add_argument("--max-probes", type=int, default=16, help="Max nodes to delay-probe (default: 16)")
            ns = ap.parse_args(args_in[1:])
            return _print_result(list_group_nodes(
                group=ns.group, domain=ns.domain, match=ns.match, exclude=ns.exclude,
                test_delay=ns.test_delay, max_probes=ns.max_probes,
            ), ns.as_json)
        if sub == "switch":
            ap.add_argument("--node", required=True, help="Target node name inside the Selector group")
            ap.add_argument("--no-test", action="store_true", help="Skip pre-switch delay probe")
            ap.add_argument("--force", action="store_true", help="Allow switching even if delay probe returns 0ms")
            ns = ap.parse_args(args_in[1:])
            return _print_result(switch_group_node(
                ns.node, group=ns.group, domain=ns.domain, test_delay=not ns.no_test, force=ns.force,
            ), ns.as_json)
        ap.add_argument("--match", default=None, help="Regex filter on candidate nodes (e.g. '美国|US')")
        ap.add_argument("--exclude", default=None, help="Regex exclusion filter")
        ap.add_argument("--max-probes", type=int, default=12, help="Max candidate nodes to delay-probe (default: 12)")
        ap.add_argument("--force", action="store_true", help="Rotate to a different alive node even if current passes 204 probe (use on 503/412)")
        ns = ap.parse_args(args_in[1:])
        return _print_result(heal_group_node(
            group=ns.group, domain=ns.domain, match=ns.match, exclude=ns.exclude,
            max_probes=ns.max_probes, force=ns.force,
        ), ns.as_json)

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--domain", action="append", default=None, help="Trace specific domain(s) (repeatable)")
    ap.add_argument("--connections", action="store_true", help="Include active AI/Colab/GitHub Mihomo connections")
    ap.add_argument("--test-delay", action="store_true", help="Run non-destructive delay test on active route leaves")
    ap.add_argument("--refresh", action="store_true", help="Bypass 30s cache and query Mihomo live")
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true", help="Emit compact machine-readable JSON")
    args = ap.parse_args(args_in)

    rep = build_proxy_report(
        domains=args.domain,
        refresh=args.refresh,
        allow_network=True,
        include_connections=args.connections,
        test_delay=args.test_delay,
    )
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    if not rep["controller_online"]:
        print(f"RDS PROXY OBSERVER :: controller_online=False env_proxy={rep['env_proxy'] or '(none)'}")
        for w in rep["warnings"]:
            print(f"  WARN: {w}")
        return 0
    print(f"RDS PROXY OBSERVER :: mode={rep['mode']} mixed_port={rep['mixed_port']} version={rep.get('version')}")
    for key, tr in rep["routes"].items():
        delay = f"{tr['delay_ms']}ms" if tr["delay_ms"] is not None else "?ms"
        print(f"  {key:12s} ({tr['host']:34s}) -> {tr['group']} [{tr['group_type']}] -> {tr['leaf']} ({delay})")
    if rep["ipinfo_warning"]:
        print(f"  NOTE : {rep['ipinfo_warning']}")
    for n in rep.get("notes") or []:
        print(f"  NOTE : {n}")
    for w in rep["warnings"]:
        print(f"  WARN : {w}")
    for c in rep.get("active_connections") or []:
        print(f"  CONN : {c['host']} -> {c['chain']} ({c['rule']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
