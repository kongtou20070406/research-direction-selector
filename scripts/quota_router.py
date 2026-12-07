"""Quota-aware multi-subscription model router and 429 failover helper (0-token, stdlib-only).

Reads live subscription/balance windows from a local Magpie gateway (or `magpie quota --json`),
ranks configured candidate pools by expiration urgency and remaining allowance, avoids 0%-left
or 429-cooled providers, and supplies automatic fallback chains for `rds_profile.run_agent_exec`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import rds_profile  # noqa: E402

DEFAULT_GATEWAY = "http://127.0.0.1:3425"
CACHE_TTL_SEC = 60.0
DEFAULT_COOLDOWN_SEC = 600.0
LOW_QUOTA_THRESHOLD = 25.0

ROLE_TO_TIER: dict[str, str] = {
    "engineering-worker": "coding",
    "coding": "coding",
    "code": "coding",
    "independent-reviewer": "review",
    "cross-family-reviewer": "review",
    "editorial-reviewer": "review",
    "verifier": "review",
    "review": "review",
    "editorial-worker": "fast",
    "typeset-worker": "fast",
    "monitor": "fast",
    "fast": "fast",
    "math": "math",
    "formal": "math",
}

_RATE_LIMIT_RE = re.compile(
    r"(?:\b429\b|resource_exhausted|rate[_ -]?limit|too many requests|quota exceeded|insufficient[_ -]?quota|overloaded)",
    re.I,
)
_NUM_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)")


def _cache_dir() -> Path:
    custom = os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip()
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".cache" / "rds"


def _quota_cache_path() -> Path:
    return _cache_dir() / "quota_cache.json"


def _cooldown_path() -> Path:
    return _cache_dir() / "quota_cooldowns.json"


def _gateway_base() -> str:
    return (
        os.environ.get("RDS_MAGPIE_URL", "").strip()
        or rds_profile.profile_str("magpie_gateway", DEFAULT_GATEWAY).strip()
        or DEFAULT_GATEWAY
    ).rstrip("/")


def is_rate_limit_error(text: str) -> bool:
    """Return True if stderr/stdout indicates HTTP 429 / quota / capacity exhaustion."""
    return bool(text and _RATE_LIMIT_RE.search(text))


def provider_of_model(model: str) -> str:
    """Infer provider id from `<provider>/<model>` or bare model prefix."""
    raw = (model or "").strip().lower()
    if "/" in raw:
        return raw.split("/", 1)[0]
    if raw.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return "codex"
    if raw.startswith("step-"):
        return "stepthesis"
    if raw.startswith(("claude-",)):
        return "claude"
    if raw.startswith(("gemini-", "gemma-")):
        return "gemini"
    return ""


def _parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _days_until(ts: str | None, now: dt.datetime) -> float | None:
    target = _parse_iso(ts)
    if target is None:
        return None
    return max(0.0, (target - now).total_seconds() / 86400.0)


def _parse_balance_num(text: str | None) -> float:
    if not text:
        return 0.0
    m = _NUM_RE.search(str(text).replace(",", ""))
    return float(m.group(1)) if m else 0.0


def load_cooldowns(now_ts: float | None = None) -> dict[str, dict[str, Any]]:
    now = time.time() if now_ts is None else now_ts
    p = _cooldown_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and float(v.get("until", 0.0)) > now}


def record_rate_limit(
    model_or_provider: str,
    *,
    ttl_sec: float = DEFAULT_COOLDOWN_SEC,
    reason: str = "429",
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Record a temporary cooldown for a model and its provider after a 429/exhaustion error."""
    now = time.time() if now_ts is None else now_ts
    cur = load_cooldowns(now_ts=now)
    until = now + max(30.0, float(ttl_sec))
    entry = {"until": until, "reason": str(reason)[:160], "recorded_at": now}
    keys = [k for k in (model_or_provider.strip().lower(), provider_of_model(model_or_provider)) if k]
    for k in keys:
        cur[k] = entry
    p = _cooldown_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    return cur


def clear_cooldowns() -> None:
    p = _cooldown_path()
    try:
        if p.is_file():
            p.unlink()
    except OSError:
        pass


def _http_get_json(url: str, timeout: float = 1.5) -> Any | None:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _unwrap_quota_payload(raw: Any) -> list[dict[str, Any]] | None:
    """Accept both bare list (`magpie quota --json`) and `{"data": [...]}` (`/v1/magpie/quotas`)."""
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        for key in ("data", "quotas", "items"):
            val = raw.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return None


def fetch_gateway_state(
    *,
    refresh: bool = False,
    allow_network: bool = True,
    timeout: float = 2.5,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Return `(quota_entries, online_model_ids)` from cache or local Magpie gateway."""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_QUOTA_LIVE_IN_TEST"):
        return [], set()
    cache_p = _quota_cache_path()
    now = time.time()
    stale_q: list[dict[str, Any]] = []
    stale_m: set[str] = set()
    if cache_p.is_file():
        try:
            cached = json.loads(cache_p.read_text(encoding="utf-8-sig"))
            if isinstance(cached, dict):
                q = _unwrap_quota_payload(cached.get("quotas"))
                m = cached.get("models")
                if q is not None and isinstance(m, list):
                    stale_q, stale_m = q, set(str(x) for x in m)
                    if not refresh and (now - float(cached.get("ts", 0.0))) <= CACHE_TTL_SEC:
                        return stale_q, stale_m
        except (OSError, ValueError):
            pass

    if not allow_network:
        return stale_q, stale_m

    base = _gateway_base()
    quotas = _unwrap_quota_payload(_http_get_json(f"{base}/v1/magpie/quotas", timeout=timeout))
    if quotas is None and refresh and shutil.which("magpie"):
        try:
            proc = subprocess.run(
                ["magpie", "quota", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                idx = proc.stdout.find("[")
                if idx >= 0:
                    quotas = _unwrap_quota_payload(json.loads(proc.stdout[idx:]))
        except (OSError, ValueError, subprocess.SubprocessError):
            quotas = None

    models_raw = _http_get_json(f"{base}/v1/models", timeout=timeout)
    online: list[str] = []
    if isinstance(models_raw, dict) and isinstance(models_raw.get("data"), list):
        online = [str(item["id"]) for item in models_raw["data"] if isinstance(item, dict) and item.get("id")]

    if quotas is None:
        return stale_q, set(online) if online else stale_m

    try:
        cache_p.parent.mkdir(parents=True, exist_ok=True)
        cache_p.write_text(
            json.dumps({"ts": now, "quotas": quotas, "models": online}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass
    return quotas, set(online)


def score_account_entry(entry: dict[str, Any], *, now: dt.datetime | None = None) -> dict[str, Any]:
    """Compute availability, urgency bonus, and normalized routing score for one quota entry."""
    cur = now or dt.datetime.now(dt.timezone.utc)
    provider = str(entry.get("provider") or "").strip().lower()
    kind = str(entry.get("kind") or "subscription").strip().lower()
    user = str(entry.get("user") or "").strip()
    plan = str(entry.get("plan") or "").strip()
    if entry.get("error"):
        return {
            "provider": provider, "user": user, "plan": plan, "kind": kind,
            "available": False, "score": -10.0, "remaining_pct": 0.0,
            "days_to_reset": None, "summary": f"error: {entry['error']}", "idle_days": None,
        }

    last_dt = _parse_iso(entry.get("lastServedAt"))
    idle_days = round(max(0.0, (cur - last_dt).total_seconds() / 86400.0), 1) if last_dt else None

    if kind == "balance":
        amt = _parse_balance_num(entry.get("balance"))
        exp_days: float | None = None
        for sp in entry.get("balanceSplit") or []:
            if isinstance(sp, dict) and sp.get("expires"):
                d = _days_until(sp.get("expires"), cur)
                if d is not None and (exp_days is None or d < exp_days):
                    exp_days = d
        if amt <= 0.0:
            return {
                "provider": provider, "user": user, "plan": plan, "kind": kind,
                "available": False, "score": -1.0, "remaining_pct": 0.0,
                "days_to_reset": exp_days, "summary": f"balance={entry.get('balance') or '0'}", "idle_days": idle_days,
            }
        urgency = 40.0 if (exp_days is not None and exp_days <= 45.0) else (15.0 if exp_days is not None and exp_days <= 90.0 else 0.0)
        score = 80.0 + urgency
        tag = f"{entry.get('balance')}" + (f", {int(round(exp_days))}d exp" if exp_days is not None else "")
        return {
            "provider": provider, "user": user, "plan": plan, "kind": kind,
            "available": True, "score": round(score, 2), "remaining_pct": 100.0,
            "days_to_reset": round(exp_days, 1) if exp_days is not None else None,
            "summary": tag, "idle_days": idle_days,
        }

    windows = [w for w in (entry.get("windows") or []) if isinstance(w, dict) and not w.get("text")]
    primary = [w for w in windows if not w.get("aside")] or windows
    if not primary:
        return {
            "provider": provider, "user": user, "plan": plan, "kind": kind,
            "available": True, "score": 50.0, "remaining_pct": 50.0,
            "days_to_reset": None, "summary": "ok", "idle_days": idle_days,
        }

    def _is_short_burst(w: dict[str, Any]) -> bool:
        nm = str(w.get("name") or "").lower()
        return any(tok in nm for tok in ("hour", "min", "5h", "1h"))

    # Pick lowest-remaining window; on ties prefer non-burst (weekly/monthly) billing window over rolling 5h window.
    binding = min(
        primary,
        key=lambda w: (
            100.0 if w.get("unlimited") else float(w.get("remaining", 0.0)),
            1 if _is_short_burst(w) else 0,
        ),
    )
    rem = 100.0 if binding.get("unlimited") else float(binding.get("remaining", 0.0))
    d_reset = _days_until(binding.get("resetsAt"), cur)
    if rem <= 2.0:
        return {
            "provider": provider, "user": user, "plan": plan, "kind": kind,
            "available": False, "score": -1.0, "remaining_pct": round(rem, 1),
            "days_to_reset": round(d_reset, 1) if d_reset is not None else None,
            "summary": f"{rem:.0f}% left", "idle_days": idle_days,
        }

    urgency = 0.0
    if d_reset is not None and not _is_short_burst(binding):
        if d_reset <= 3.0 and rem >= 20.0:
            urgency = 45.0
        elif d_reset <= 7.0 and rem >= 40.0:
            urgency = 20.0
    score = rem + urgency
    tag = f"{rem:.0f}%" + (f", {d_reset:.1f}d reset" if d_reset is not None else "")
    return {
        "provider": provider, "user": user, "plan": plan, "kind": kind,
        "available": True, "score": round(score, 2), "remaining_pct": round(rem, 1),
        "days_to_reset": round(d_reset, 1) if d_reset is not None else None,
        "summary": tag, "idle_days": idle_days,
    }


def summarize_providers(
    quotas: list[dict[str, Any]],
    *,
    cooldowns: dict[str, dict[str, Any]] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Aggregate multi-account quota entries by provider, tracking best sibling & idle high-quota accounts."""
    cd = cooldowns if cooldowns is not None else load_cooldowns()
    by_prov: dict[str, list[dict[str, Any]]] = {}
    for entry in quotas:
        if isinstance(entry, dict) and entry.get("provider"):
            scored = score_account_entry(entry, now=now)
            by_prov.setdefault(scored["provider"], []).append(scored)

    providers: dict[str, dict[str, Any]] = {}
    idle_alerts: list[dict[str, Any]] = []
    expiring_soon: list[dict[str, Any]] = []
    for prov, accs in sorted(by_prov.items()):
        best = max(accs, key=lambda a: (a["available"], a["score"]))
        cooled = prov in cd
        eff_avail = bool(best["available"] and not cooled)
        eff_score = -100.0 if cooled else best["score"]
        providers[prov] = {
            **best,
            "available": eff_avail,
            "cooled_down": cooled,
            "score": eff_score,
            "accounts": len(accs),
        }
        if eff_avail and best["days_to_reset"] is not None:
            if (best["kind"] == "balance" and best["days_to_reset"] <= 45.0) or (
                best["kind"] != "balance" and best["days_to_reset"] <= 3.0 and best["remaining_pct"] >= 30.0
            ):
                expiring_soon.append({"provider": prov, "summary": best["summary"], "days": best["days_to_reset"]})
        if len(accs) >= 2:
            for a in accs:
                if a["available"] and a["remaining_pct"] >= 50.0 and (a["idle_days"] is None or a["idle_days"] >= 5.0):
                    idle_alerts.append({
                        "provider": prov,
                        "plan": a["plan"] or "account",
                        "remaining_pct": a["remaining_pct"],
                        "idle_days": a["idle_days"],
                    })
    return {
        "providers": providers,
        "expiring_soon": expiring_soon,
        "idle_high_quota_accounts": idle_alerts,
    }


def _pool_candidates(tier: str, profile: dict[str, Any]) -> list[str]:
    pools = profile.get("quota_pools")
    if isinstance(pools, dict):
        raw = pools.get(tier)
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if isinstance(x, str) and str(x).strip()]
    return []


def select_model(
    role_or_spec: str,
    *,
    exclude: set[str] | tuple[str, ...] = (),
    profile: dict[str, Any] | None = None,
    quotas: list[dict[str, Any]] | None = None,
    online_models: set[str] | None = None,
    cooldowns: dict[str, dict[str, Any]] | None = None,
    now: dt.datetime | None = None,
    allow_network: bool = True,
) -> dict[str, Any]:
    """Select the highest-scoring healthy model and ordered failover chain for a role or tier."""
    prof = profile if profile is not None else rds_profile.load_profile()
    spec = (role_or_spec or "").strip()
    low = spec.lower()
    if low == "auto":
        tier = "coding"
    elif low.startswith("auto:"):
        tier = ROLE_TO_TIER.get(low.split(":", 1)[1].strip(), low.split(":", 1)[1].strip() or "coding")
    else:
        tier = ROLE_TO_TIER.get(low, "coding")

    cands = _pool_candidates(tier, prof)
    if not cands:
        # Fallback to static profile mapping without network overhead
        static_m = rds_profile.role_model(spec if not low.startswith("auto") else "engineering-worker")
        return {
            "selected": static_m,
            "tier": tier,
            "fallbacks": [],
            "reason": "static_profile_default (no quota_pools configured)",
            "ranked": [],
        }

    if quotas is None or online_models is None:
        q_live, m_live = fetch_gateway_state(allow_network=allow_network)
        quotas = q_live if quotas is None else quotas
        online_models = m_live if online_models is None else online_models
    cd = cooldowns if cooldowns is not None else load_cooldowns()
    summary = summarize_providers(quotas, cooldowns=cd, now=now)
    provs = summary["providers"]
    excl = {e.strip().lower() for e in exclude}

    ranked: list[dict[str, Any]] = []
    for idx, model in enumerate(cands):
        m_low = model.lower()
        prov = provider_of_model(model)
        if m_low in excl or (prov and prov in excl):
            continue
        if online_models and model not in online_models:
            continue
        if m_low in cd or (prov and prov in cd):
            ranked.append({"model": model, "provider": prov, "available": False, "score": -100.0, "summary": "429 cooldown", "order": idx})
            continue
        fit_bonus = max(0.0, 25.0 - 10.0 * idx)
        if prov in provs:
            pi = provs[prov]
            ranked.append({
                "model": model,
                "provider": prov,
                "available": bool(pi["available"]),
                "score": round(float(pi["score"]) + fit_bonus, 2) if pi["available"] else float(pi["score"]),
                "summary": pi["summary"],
                "order": idx,
            })
        else:
            # Provider online in gateway without quota entry (e.g., flat/unmetered gateway model): neutral priority
            ranked.append({"model": model, "provider": prov, "available": True, "score": round(40.0 + fit_bonus, 2), "summary": "unmetered/unknown", "order": idx})

    avail = sorted((r for r in ranked if r["available"]), key=lambda r: (-r["score"], r["order"]))
    if avail:
        chosen = avail[0]
        return {
            "selected": chosen["model"],
            "tier": tier,
            "fallbacks": [r["model"] for r in avail[1:]],
            "reason": f"{chosen['provider'] or 'gateway'} ({chosen['summary']}, score={chosen['score']})",
            "ranked": ranked,
        }
    # All candidates exhausted or cooled down: fall back to first non-excluded candidate so caller gets clear error
    fallback_m = next((c for c in cands if c.lower() not in excl), cands[0])
    return {
        "selected": fallback_m,
        "tier": tier,
        "fallbacks": [c for c in cands if c != fallback_m and c.lower() not in excl],
        "reason": "all_candidates_exhausted_or_cooled",
        "ranked": ranked,
    }


def build_quota_report(
    *,
    refresh: bool = False,
    allow_network: bool = True,
    profile: dict[str, Any] | None = None,
    quotas: list[dict[str, Any]] | None = None,
    online_models: set[str] | None = None,
    cooldowns: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a compact AI-first quota and routing report across all configured tiers."""
    prof = profile if profile is not None else rds_profile.load_profile()
    if quotas is None or online_models is None:
        q_live, m_live = fetch_gateway_state(refresh=refresh, allow_network=allow_network)
        quotas = q_live if quotas is None else quotas
        online_models = m_live if online_models is None else online_models
    cd = cooldowns if cooldowns is not None else load_cooldowns()
    summary = summarize_providers(quotas, cooldowns=cd)
    tiers = ("coding", "review", "fast", "math")
    picks: dict[str, dict[str, Any]] = {}
    for tier in tiers:
        if _pool_candidates(tier, prof):
            sel = select_model(
                f"auto:{tier}",
                profile=prof,
                quotas=quotas,
                online_models=online_models,
                cooldowns=cd,
                allow_network=False,
            )
            picks[tier] = {
                "model": sel["selected"],
                "fallbacks": sel["fallbacks"][:3],
                "reason": sel["reason"],
            }
    return {
        "gateway_online": bool(quotas or online_models),
        "online_model_count": len(online_models),
        "recommended": picks,
        "providers": {
            p: {"available": v["available"], "summary": v["summary"], "cooled_down": v["cooled_down"], "accounts": v["accounts"]}
            for p, v in summary["providers"].items()
        },
        "expiring_soon": summary["expiring_soon"],
        "idle_high_quota_accounts": summary["idle_high_quota_accounts"],
        "active_cooldowns": sorted(cd.keys()),
        "swarm_policy": "Keep native /swarm <=1-2 brains (0 for 1-GPU runs); offload coding/probes/verifier to gateway workers via dispatch_gpt --model auto:<tier>.",
    }


def brief_quota_lines(profile: dict[str, Any] | None = None) -> list[str]:
    """Return 0 or 1 concise quota-routing line for PreInvocation brief injection (cache-first, <=250 ms)."""
    prof = profile if profile is not None else rds_profile.load_profile()
    if not isinstance(prof.get("quota_pools"), dict) or not prof["quota_pools"]:
        return []
    rep = build_quota_report(refresh=False, allow_network=True, profile=prof)
    if not rep["gateway_online"] or not rep["recommended"]:
        return []
    parts = [f"{t}->{info['model']}" for t, info in rep["recommended"].items() if t in ("coding", "review", "fast")]
    if not parts:
        return []
    exp_note = ""
    if rep["expiring_soon"]:
        e0 = rep["expiring_soon"][0]
        exp_note = f"｜优先消纳临期 {e0['provider']}({e0['summary']})"
    return [f"- 外派配额路由：{' | '.join(parts)}{exp_note}（研发/审阅走 Magpie 外派，原生蜂群限<=1-2大脑）"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tier", choices=("coding", "review", "fast", "math"), default=None, help="Select optimal model for one tier")
    ap.add_argument("--refresh", action="store_true", help="Bypass 60s cache and query gateway/CLI live")
    ap.add_argument("--clear-cooldowns", action="store_true", help="Clear recorded 429 provider cooldowns")
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true", help="Emit compact machine-readable JSON")
    args = ap.parse_args(argv)

    if args.clear_cooldowns:
        clear_cooldowns()
    if args.tier:
        q, m = fetch_gateway_state(refresh=args.refresh, allow_network=True)
        sel = select_model(f"auto:{args.tier}", quotas=q, online_models=m, allow_network=False)
        print(json.dumps(sel, ensure_ascii=False, indent=2) if args.as_json else f"{sel['tier']} -> {sel['selected']}  ({sel['reason']})")
        return 0

    rep = build_quota_report(refresh=args.refresh, allow_network=True)
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"RDS QUOTA ROUTER :: gateway_online={rep['gateway_online']} models={rep['online_model_count']}")
        for tier, info in rep["recommended"].items():
            print(f"  {tier:7s} -> {info['model']}  ({info['reason']})")
        for item in rep["expiring_soon"]:
            print(f"  EXPIRING: {item['provider']} ({item['summary']})")
        for item in rep["idle_high_quota_accounts"]:
            print(f"  IDLE    : {item['provider']} [{item['plan']}] {item['remaining_pct']:.0f}% left (idle {item['idle_days']}d)")
        if rep["active_cooldowns"]:
            print("  COOLDOWN: " + ", ".join(rep["active_cooldowns"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
