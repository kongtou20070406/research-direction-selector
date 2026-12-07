"""Read-only Clash / Mihomo proxy-pool observer and per-domain rule tracer (0-token, stdlib-only).

Queries the local Clash/Mihomo REST controller (bypassing HTTP_PROXY for localhost) to resolve
which policy group and leaf exit node actually serve each research endpoint (Colab, Gemini,
OpenAI, Claude, Cursor, GitHub, HuggingFace, and ipinfo.io). Prevents agents from misreading
`ipinfo.io` (MATCH/default pool) as the exit node for rule-split AI/Colab traffic, and flags
dead (`0ms`), `REJECT`, or manually pinned (`Selector`) pools without mutating Clash config.
"""

from __future__ import annotations

import argparse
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

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import rds_profile  # noqa: E402

CACHE_TTL_SEC = 30.0
DEFAULT_TEST_URL = "https://www.gstatic.com/generate_204"

DEFAULT_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("colab", "colab.research.google.com"),
    ("colab_api", "colab.pa.googleapis.com"),
    ("gemini", "generativelanguage.googleapis.com"),
    ("openai", "api.openai.com"),
    ("claude", "api.anthropic.com"),
    ("cursor", "api.cursor.sh"),
    ("github", "github.com"),
    ("huggingface", "huggingface.co"),
    ("ipinfo", "ipinfo.io"),
)
CRITICAL_KEYS = frozenset({"colab", "gemini", "openai", "claude", "cursor", "github"})

_CTRL_RE = re.compile(r"^\s*external-controller\s*:\s*['\"]?([^'\"#\r\n]+)", re.M)
_SEC_RE = re.compile(r"^\s*secret\s*:\s*['\"]?([^'\"#\r\n]*)", re.M)
_PORT_RE = re.compile(r"^\s*mixed-port\s*:\s*(\d+)", re.M)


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
    else:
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

    notes: list[str] = []
    if "colab" in routes and routes["colab"]["group_type"].lower() == "selector":
        rc = routes["colab"]
        notes.append(
            f"Colab pool '{rc['group']}' is a manual Selector pinned to '{rc['leaf']}' "
            f"(pool={rc['pool_size']}); it will not auto-failover on 412/429/timeout."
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
        "policy": "Read-only observer: never auto-mutate Clash rules/nodes; inspect true per-domain Mihomo pools instead of curling ipinfo.io.",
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


def brief_proxy_lines(*, profile: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None) -> list[str]:
    """Return 0 lines when proxy pools are healthy; 1 concise alert line only on dead/REJECT pools."""
    rep = build_proxy_report(refresh=False, allow_network=(snapshot is None), profile=profile, snapshot=snapshot)
    if not rep["warnings"]:
        return []
    return [f"- 代理池告警：{'；'.join(rep['warnings'][:2])}（用 `rds proxy --ai` 核查各域名真实策略组，勿用 ipinfo.io 误判）"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--domain", action="append", default=None, help="Trace specific domain(s) (repeatable)")
    ap.add_argument("--connections", action="store_true", help="Include active AI/Colab/GitHub Mihomo connections")
    ap.add_argument("--test-delay", action="store_true", help="Run non-destructive delay test on active route leaves")
    ap.add_argument("--refresh", action="store_true", help="Bypass 30s cache and query Mihomo live")
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true", help="Emit compact machine-readable JSON")
    args = ap.parse_args(argv)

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
