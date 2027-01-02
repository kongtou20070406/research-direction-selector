"""Unified quota store, burn-rate pacing, advisory/auto router, and AGY usage bridge."""
from __future__ import annotations
import argparse, contextlib, datetime as dt, json, math, os, re, shutil, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
from typing import Any
sys.dont_write_bytecode = True
from rds.kernel import fs as _fs, profile as _profile, workspace as _workspace
DEFAULT_GATEWAY, CACHE_TTL_SEC, DEFAULT_COOLDOWN_SEC = "http://127.0.0.1:3425", 60.0, 600.0
SNAPSHOT_RETENTION_SEC, SNAPSHOT_MIN_INTERVAL_SEC, SNAPSHOT_MAX_LINES = 48.0 * 3600.0, 60.0, 500
RECENT_WINDOW_MAX_SEC, RECENT_WINDOW_MIN_SEC = 6.0 * 3600.0, 300.0
ROLE_TO_TIER: dict[str, str] = {
    **{k: "coding" for k in ("engineering-worker", "coding", "code", "workhorse")},
    **{k: "review" for k in ("independent-reviewer", "cross-family-reviewer", "editorial-reviewer", "verifier", "review", "redteam")},
    **{k: "research" for k in ("frontier-worker", "research-worker", "pi-worker", "research", "frontier", "bulk-free")},
    **{k: "fast" for k in ("editorial-worker", "typeset-worker", "monitor", "fast")},
    **{k: "math" for k in ("math", "formal", "flagship")},
}
_RATE_LIMIT_RE = re.compile(r"(?:\b429\b|resource_exhausted|rate[_ -]?limit|too many requests|quota exceeded|insufficient[_ -]?quota|overloaded)", re.I)
_CYCLE_NUM_RE = re.compile(r"(\d+)\s*(hours?|hrs?|h|days?|d|weeks?|wks?|w|months?|mos?)\b", re.I)
_NUM_RE, _CURR_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)"), re.compile(r"([¥$€£])")
_USED_PCT_RE = re.compile(r"(?:已用|used|占比|usage)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.I)
_REM_PCT_RE = re.compile(r"(?:剩余|remaining|left)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.I)
_PROV_PFX = ((("gpt-", "o1", "o3", "o4", "codex"), "codex"), (("step-",), "stepthesis"), (("claude-",), "claude"), (("gemini-", "gemma-"), "gemini"))
_TIERS = ("coding", "review", "research", "fast", "math")
_SCORE_NULLS = dict.fromkeys((
    "pace_ratio", "cycle_pct_per_day", "sustainable_pct_per_day", "projected_waste_pct",
    "eta_empty_days", "recent_pct_per_hour", "recent_eta_hours", "daily_target",
))
_cache_file = lambda n: (Path(c).expanduser() if (c := os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip()) else (Path.home() / ".cache" / "rds")) / n
_gateway_base = lambda: (os.environ.get("RDS_MAGPIE_URL", "").strip() or _profile.profile_str("magpie_gateway", DEFAULT_GATEWAY).strip() or DEFAULT_GATEWAY).rstrip("/")
_in_pytest_offline = lambda: "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_QUOTA_LIVE_IN_TEST")
def _run_json_cli(cmd: list[str], *, timeout: float, start_ch: str, runner=None) -> Any | None:
    kw = dict(capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    kw.update(encoding="utf-8", errors="replace", check=False, shell=False, **({"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {})) if runner is None else None
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        proc = (runner or subprocess.run)(cmd, **kw)
        raw_s = (proc.stdout or "").strip() if proc.returncode == 0 else ""
        return json.loads(raw_s[idx:]) if (idx := raw_s.find(start_ch)) >= 0 else None
    return None
def provider_of_model(model: str) -> str:
    r = (model or "").strip().lower()
    return r.split("/", 1)[0] if "/" in r else next((p for ps, p in _PROV_PFX if r.startswith(ps)), "")
_parse_iso = lambda ts: dt.datetime.fromtimestamp(v, tz=dt.timezone.utc) if (isinstance(ts, str) and ts and (v := _fs.parse_iso_ts(ts)) is not None) else None
_parse_balance_num = lambda t: float(m.group(1)) if (t and (m := _NUM_RE.search(str(t).replace(",", "")))) else 0.0
_currency_symbol = lambda t: m.group(1) if (m := _CURR_RE.search(str(t or ""))) else ""
_is_short_burst = lambda w: any(tok in str(w.get("name") or "").lower() for tok in ("hour", "min", "5h", "1h"))
def _pick_binding_window(windows: list[dict[str, Any]]) -> dict[str, Any]:
    names, rem_of = [str(w.get("name") or "").lower() for w in windows], (lambda w: 100.0 if w.get("unlimited") else float(w.get("remaining", 0.0)))
    if tot := next((w for w, nm in zip(windows, names) if "total" in nm and not _is_short_burst(w)), None):
        return tot
    if len(windows) >= 2 and all("credit" in nm for nm in names) and any("extra" in nm for nm in names):
        return max(windows, key=rem_of)
    return min([w for w in windows if not w.get("aside")] or windows, key=lambda w: (rem_of(w), 1 if _is_short_burst(w) else 0))
def _account_key(entry: dict[str, Any], window_name: str = "") -> str:
    prov, wn = str(entry.get("provider") or "").strip().lower(), (window_name or "").strip().lower()
    ident = str(entry.get("user") or entry.get("plan") or "default").strip().lower()
    return f"{prov}|{ident}|{wn}" if wn else f"{prov}|{ident}"
def load_cooldowns(now_ts: float | None = None) -> dict[str, dict[str, Any]]:
    now, data, out = (time.time() if now_ts is None else now_ts), _fs.read_json_safe(_cache_file("quota_cooldowns.json")), {}
    for k, v in (data.items() if isinstance(data, dict) else ()):
        with contextlib.suppress(TypeError, ValueError):
            out[k] = v if (isinstance(v, dict) and float(v.get("until", 0.0)) > now) else None  # type: ignore[assignment]
    return {k: v for k, v in out.items() if v is not None}
def record_rate_limit(model_or_provider: str, *, ttl_sec: float = DEFAULT_COOLDOWN_SEC, reason: str = "429", now_ts: float | None = None) -> dict[str, Any]:
    now, p = (time.time() if now_ts is None else now_ts), _cache_file("quota_cooldowns.json")
    entry = {"until": now + max(30.0, float(ttl_sec)), "reason": str(reason)[:160], "recorded_at": now}
    upd = {k: entry for k in (model_or_provider.strip().lower(), provider_of_model(model_or_provider)) if k}
    with contextlib.suppress(OSError, TimeoutError):
        with _fs.exclusive_file_lock(p.with_suffix(p.suffix + ".lock"), wait_sec=5.0):
            cur = {**load_cooldowns(now_ts=now), **upd}
            _fs.atomic_write_json(p, cur, indent=2)
            return cur
    return {**load_cooldowns(now_ts=now), **upd}
def clear_cooldowns() -> None:
    with contextlib.suppress(OSError):
        _cache_file("quota_cooldowns.json").unlink(missing_ok=True)
def load_quota_snapshots(*, now_ts: float | None = None, max_age_sec: float = SNAPSHOT_RETENTION_SEC) -> list[dict[str, Any]]:
    cut = (time.time() if now_ts is None else now_ts) - max(60.0, float(max_age_sec))
    return [r for r in _fs.read_jsonl(_cache_file("quota_snapshots.jsonl")) if float(r.get("ts", 0.0)) >= cut and isinstance(r.get("accounts"), dict)][-SNAPSHOT_MAX_LINES:]
def record_quota_snapshot(quotas: list[dict[str, Any]], *, now_ts: float | None = None) -> None:
    now, existing = (time.time() if now_ts is None else now_ts), load_quota_snapshots(now_ts=now_ts)
    if not quotas or (existing and (now - float(existing[-1].get("ts", 0.0))) < SNAPSHOT_MIN_INTERVAL_SEC):
        return
    accounts: dict[str, dict[str, Any]] = {}
    for e in (x for x in quotas if isinstance(x, dict) and not x.get("error") and x.get("provider")):
        if str(e.get("kind") or "").lower() == "balance":
            accounts[_account_key(e, "balance")] = {"bal": _parse_balance_num(e.get("balance"))}
        elif wins := [w for w in (e.get("windows") or []) if isinstance(w, dict) and not w.get("text")]:
            b = _pick_binding_window(wins)
            rem_v = round(100.0 if b.get("unlimited") else float(b.get("remaining", 0.0)), 3)
            accounts[_account_key(e, str(b.get("name") or ""))] = {"rem": rem_v, "resetsAt": b.get("resetsAt") or b.get("runsOutAt")}
    with contextlib.suppress(OSError):
        if accounts:
            kept = [*existing, {"ts": round(now, 1), "accounts": accounts}][-SNAPSHOT_MAX_LINES:]
            _fs.atomic_write_text(_cache_file("quota_snapshots.jsonl"), "\n".join(json.dumps(r, ensure_ascii=False) for r in kept) + "\n")
def parse_agy_usage_payload(raw_obj: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(raw_obj, dict):
        return []
    co = raw_obj.get("command") if isinstance(raw_obj.get("command"), dict) else {}
    data, out = (co.get("data") if isinstance(co.get("data"), dict) else raw_obj.get("data")), []
    for grp in (g for g in (data.get("groups") if isinstance(data, dict) and isinstance(data.get("groups"), list) else ()) if isinstance(g, dict)):
        gn, wins = str(grp.get("name") or "").strip(), []
        prov = "agy-gemini" if "gemini" in (lo := gn.lower()) else ("agy-claude" if ("claude" in lo or "gpt" in lo) else "agy")
        for b in (x for x in (grp.get("buckets") or ()) if isinstance(x, dict) and x.get("remaining_fraction") is not None):
            with contextlib.suppress(TypeError, ValueError):
                if isinstance(b["remaining_fraction"], bool) or not math.isfinite(rf := float(b["remaining_fraction"])):
                    continue
                rem = round(max(0.0, min(100.0, rf * 100.0)), 2)
                wl, rt = str(b.get("window") or b.get("name") or b.get("id") or "window").strip(), ({"resetsAt": str(b["reset_time"])} if b.get("reset_time") else {})
                wins.append({"name": wl, "remaining": rem, "used": round(max(0.0, 100.0 - rem), 2), "aside": ("5h" in wl.lower()), **rt})
        out.append({"provider": prov, "kind": "subscription", "plan": gn or prov, "name": gn or prov, "windows": wins, "source": "agy_usage"}) if wins else None
    return out
def fetch_agy_usage(*, timeout: float = 5.0, runner=None, which_fn=None) -> list[dict[str, Any]]:
    if (runner is None and _in_pytest_offline()) or not (exe := os.environ.get("RDS_AGY_BIN", "").strip() or (which_fn or shutil.which)("agy")):
        return []
    obj = _run_json_cli([exe, "usage", "--json"], timeout=timeout, start_ch="{", runner=runner)
    return parse_agy_usage_payload(obj) if isinstance(obj, dict) else []
def compute_recent_velocity(
    acct_key: str, cur_rem: float, cur_reset: str | None, *, now_ts: float, snapshots: list[dict[str, Any]] | None,
) -> tuple[float | None, float | None]:
    cur_r, lo, hi, base = _parse_iso(cur_reset), now_ts - RECENT_WINDOW_MAX_SEC, now_ts - RECENT_WINDOW_MIN_SEC, None
    for snap in snapshots or ():
        ts, accs = float(snap.get("ts", 0.0)), snap.get("accounts")
        if lo <= ts <= hi and isinstance(accs, dict) and isinstance(rec := accs.get(acct_key), dict) and "rem" in rec:
            prev_r = _parse_iso(rec.get("resetsAt"))
            if (not cur_r or not prev_r or abs((cur_r - prev_r).total_seconds()) <= 120.0) and (base is None or ts < base[0]):
                base = (ts, float(rec["rem"]))
    if base is None:
        return None, None
    dt_h, delta = (now_ts - base[0]) / 3600.0, base[1] - cur_rem
    if dt_h <= 0.0 or delta <= 0.0:
        return 0.0, None
    rate = round(delta / dt_h, 2)
    return rate, (round(cur_rem / rate, 1) if rate >= 0.05 else None)
def extract_balance_remaining_pct(entry: dict[str, Any]) -> float | None:
    clamp = lambda v: round(max(0.0, min(100.0, v)), 1)
    for p in (x for x in (entry.get("balanceParts") or []) if isinstance(x, dict) and x.get("percent") is not None):
        with contextlib.suppress(TypeError, ValueError):
            pct, lbl = float(p["percent"]), str(p.get("label") or "").lower()
            return clamp((100.0 - pct) if any(k in lbl for k in ("已用", "used", "占比", "usage")) else pct)
    text = str(entry.get("balance") or "")
    if m := _USED_PCT_RE.search(text):
        return clamp(100.0 - float(m.group(1)))
    return clamp(float(m.group(1))) if (m := _REM_PCT_RE.search(text)) else None
def _read_magpie_quotas_file(max_age_sec: float = 7200.0) -> list[dict[str, Any]] | None:
    if _in_pytest_offline() or not isinstance(raw := _fs.read_json_safe(Path.home() / ".config" / "magpie" / "quotas.json"), dict):
        return None
    now, out = dt.datetime.now(dt.timezone.utc), []
    for rec in raw.values():
        if isinstance(rec, dict) and isinstance(rec.get("quota"), dict) and (at_dt := _parse_iso(rec.get("at") or rec["quota"].get("readAt"))):
            if (now - at_dt).total_seconds() <= max_age_sec:
                q = dict(rec["quota"])
                q.setdefault("kind", "balance" if (not q.get("windows") and q.get("balance")) else "subscription")
                out.append(q)
    return out or None
def _http_get_json(url: str, timeout: float = 1.5) -> Any | None:
    with contextlib.suppress(OSError, ValueError, urllib.error.URLError):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    return None
def _unwrap_quota_payload(raw: Any) -> list[dict[str, Any]] | None:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    return next(([x for x in raw[k] if isinstance(x, dict)] for k in ("data", "quotas", "items") if isinstance(raw.get(k), list)), None) if isinstance(raw, dict) else None
def fetch_gateway_state(
    *, refresh: bool = False, allow_network: bool = True, timeout: float = 2.5, fresh_only: bool = False, include_agy: bool = False,
) -> tuple[list[dict[str, Any]], set[str]]:
    if _in_pytest_offline() and (allow_network or not os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip()):
        return [], set()
    cache_p, now, stale_q, stale_m = _cache_file("quota_cache.json"), time.time(), [], set()
    if isinstance(cached := _fs.read_json_safe(cache_p), dict):
        q, m = _unwrap_quota_payload(cached.get("quotas")), cached.get("models")
        if q is not None and isinstance(m, list):
            stale_q, stale_m = q, {str(x) for x in m}
            if not refresh and (now - float(cached.get("ts", 0.0))) <= CACHE_TTL_SEC:
                return stale_q, stale_m
    if not allow_network:
        return ([], set()) if fresh_only else (stale_q, stale_m)
    base = _gateway_base()
    quotas = _unwrap_quota_payload(_http_get_json(f"{base}/v1/magpie/quotas", timeout=timeout)) or _read_magpie_quotas_file()
    if quotas is None and refresh and shutil.which("magpie"):
        quotas = _unwrap_quota_payload(_run_json_cli(["magpie", "quota", "--json"], timeout=12, start_ch="["))
    if include_agy and (agy_q := fetch_agy_usage(timeout=min(5.0, max(2.0, timeout)))):
        quotas = [*(quotas or []), *agy_q]
    mraw = _http_get_json(f"{base}/v1/models", timeout=timeout)
    online = [str(i["id"]) for i in (mraw.get("data") or []) if isinstance(i, dict) and i.get("id")] if isinstance(mraw, dict) else []
    if quotas is None:
        return stale_q, (set(online) if online else stale_m)
    with contextlib.suppress(OSError):
        _fs.atomic_write_json(cache_p, {"ts": now, "quotas": quotas, "models": online}, indent=None)
    record_quota_snapshot(quotas, now_ts=now)
    return quotas, set(online)
routing_mode = lambda profile=None: "auto" if (profile if profile is not None else _profile.load_profile()).get("quota_routing") is True else "advisory"
is_rate_limit_error = lambda text: bool(text and _RATE_LIMIT_RE.search(text))
resolve_latest_in_family = _workspace.resolve_latest_in_family
_days_until = lambda ts, now: max(0.0, (t - now).total_seconds() / 86400.0) if (t := _parse_iso(ts)) is not None else None
def _infer_cycle_days(name: str, days_to_reset: float | None) -> float | None:
    low, cycle = (name or "").strip().lower(), None
    if m := _CYCLE_NUM_RE.search(low):
        n, u = float(m.group(1)), m.group(2).lower()
        cycle = n / 24.0 if u.startswith("h") else (n if u.startswith("d") else (7.0 * n if u.startswith("w") else 30.0 * n))
    elif any(k in low for k in ("weekly", "week", "grok bot")):
        cycle = 7.0
    elif any(k in low for k in ("monthly", "month")) or ("credit" in low and days_to_reset is not None and days_to_reset <= 31.5):
        cycle = 30.0
    elif any(k in low for k in ("daily", "day")):
        cycle = 1.0
    return None if (cycle is not None and days_to_reset is not None and days_to_reset > cycle + 0.5) else cycle
def score_account_entry(entry: dict[str, Any], *, now: dt.datetime | None = None, snapshots: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cur, prov, kind = (now or dt.datetime.now(dt.timezone.utc)), str(entry.get("provider") or "").strip().lower(), str(entry.get("kind") or "subscription").strip().lower()
    idle_d = round(max(0.0, (cur - ldt).total_seconds() / 86400.0), 1) if (ldt := _parse_iso(entry.get("lastServedAt"))) else None
    hdr = {"provider": prov, "user": str(entry.get("user") or "").strip(), "plan": str(entry.get("plan") or "").strip(), "kind": kind, **_SCORE_NULLS}
    def _ret(av: bool, st: str, sc: float, rm: float, dr: float | None, sm: str, idle: float | None = idle_d, **kw: Any) -> dict[str, Any]:
        return {**hdr, "available": av, "pace_status": st, "score": sc, "remaining_pct": rm, "days_to_reset": dr, "summary": sm, "idle_days": idle, **kw}
    if entry.get("error"):
        return _ret(False, "EXHAUSTED", -10.0, 0.0, None, f"error: {entry['error']}", None)
    if kind == "balance":
        amt, sym = _parse_balance_num(entry.get("balance")), _currency_symbol(entry.get("balance"))
        exps = [d for sp in (entry.get("balanceSplit") or []) if isinstance(sp, dict) and (d := _days_until(sp.get("expires"), cur)) is not None]
        exp_d, rem_p = (min(exps) if exps else None), extract_balance_remaining_pct(entry)
        d_res = round(exp_d, 1) if exp_d is not None else None
        if amt <= 0.0:
            return _ret(False, "EXHAUSTED", -1.0, 0.0, d_res, f"balance={entry.get('balance') or '0'}")
        daily_t = f"{sym}{amt / max(exp_d, 1.0):.1f}/d" if exp_d is not None else None
        is_exp, is_hi = (exp_d is not None and exp_d <= 45.0), (rem_p is not None and rem_p >= 70.0)
        urg = 40.0 if is_exp else (25.0 if is_hi else (15.0 if exp_d is not None and exp_d <= 90.0 else 0.0))
        tag = f"{entry.get('balance')}" + (f", {int(round(exp_d))}d exp ({daily_t})" if exp_d is not None else "")
        return _ret(True, "SURPLUS" if (is_exp or is_hi) else "BALANCED", round(80.0 + urg, 2), rem_p if rem_p is not None else 100.0, d_res, tag, daily_target=daily_t)
    if not (windows := [w for w in (entry.get("windows") or []) if isinstance(w, dict) and not w.get("text")]):
        return _ret(True, "BALANCED", 50.0, 50.0, None, "ok")
    b = _pick_binding_window(windows)
    wname, rem = str(b.get("name") or ""), (100.0 if b.get("unlimited") else float(b.get("remaining", 0.0)))
    used, reset_ts = (0.0 if b.get("unlimited") else float(b.get("used", max(0.0, 100.0 - rem)))), (b.get("resetsAt") or b.get("runsOutAt"))
    d_reset, short_b = _days_until(reset_ts, cur), _is_short_burst(b)
    d_res = round(d_reset, 1) if d_reset is not None else None
    if rem <= 2.0:
        return _ret(False, "EXHAUSTED", -1.0, round(rem, 1), d_res, f"{rem:.0f}% left")
    cycle_d, c_rate, s_rate, p_ratio, p_waste, eta_e = (None if short_b else _infer_cycle_days(wname, d_reset)), None, None, None, None, None
    if cycle_d is not None and d_reset is not None and 0.02 <= d_reset <= cycle_d + 0.25:
        elapsed, s_rate = max(0.0, cycle_d - d_reset), round(rem / max(d_reset, 0.05), 2)
        if elapsed >= max(0.25, 0.08 * cycle_d):
            c_rate = round(used / elapsed, 2)
            p_ratio, p_waste = (round(c_rate / s_rate, 2) if s_rate > 0.0 else 99.0), round(max(0.0, rem - c_rate * d_reset), 1)
            eta_e = round(rem / c_rate, 2) if c_rate > 0.05 else None
        else:
            c_rate = p_ratio = 0.0
    rr_h, re_h = compute_recent_velocity(_account_key(entry, wname), rem, reset_ts, now_ts=cur.timestamp(), snapshots=snapshots)
    burst = re_h is not None and d_reset is not None and re_h < (d_reset * 24.0 * 0.85) and rem < 70.0
    dormant, soon = (idle_d is not None and idle_d >= 5.0 and rem >= 40.0), (d_reset is not None and not short_b and d_reset <= 3.0)
    if burst or (not dormant and p_ratio is not None and p_ratio > 1.3) or (rem < 20.0 and d_reset is not None and d_reset > 1.5):
        p_st, adj = "CONSERVE", -30.0
    elif (p_waste is not None and p_waste >= 30.0 and p_ratio is not None and p_ratio < 0.5) or (soon and rem >= 30.0) or (rem >= 80.0 and idle_d is not None and idle_d >= 5.0):
        near_hi = (p_waste or 0.0) >= 50.0 or (d_reset is not None and not short_b and d_reset <= 7.0 and rem >= 40.0)
        p_st, adj = "SURPLUS", (45.0 if (soon and rem >= 20.0) else (20.0 if near_hi else 10.0))
    else:
        p_st, adj = "BALANCED", 0.0
    tag = f"{rem:.0f}%" + (f", {d_reset:.1f}d reset" if d_reset is not None else "")
    if p_st == "CONSERVE" and burst and re_h is not None:
        tag += f", {rr_h:.1f}%/h (~{re_h:.1f}h left)"
    elif p_st == "CONSERVE" and p_ratio is not None:
        tag += f", pace {p_ratio:.1f}x" + (f", eta {eta_e:.1f}d" if eta_e is not None else "")
    elif p_st == "SURPLUS" and p_waste is not None and p_waste >= 30.0:
        tag += f", ~{p_waste:.0f}% waste"
    return _ret(
        True, p_st, round(rem + adj, 2), round(rem, 1), d_res, tag, pace_ratio=p_ratio, cycle_pct_per_day=c_rate,
        sustainable_pct_per_day=s_rate, projected_waste_pct=p_waste, eta_empty_days=eta_e, recent_pct_per_hour=rr_h, recent_eta_hours=re_h,
    )
def summarize_providers(
    quotas: list[dict[str, Any]], *, cooldowns: dict[str, dict[str, Any]] | None = None,
    now: dt.datetime | None = None, snapshots: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    cd = cooldowns if cooldowns is not None else load_cooldowns()
    snaps = snapshots if snapshots is not None else load_quota_snapshots(now_ts=now.timestamp() if now else None)
    by_prov: dict[str, list[dict[str, Any]]] = {}
    for entry in (e for e in quotas if isinstance(e, dict) and e.get("provider")):
        sc = score_account_entry(entry, now=now, snapshots=snaps)
        by_prov.setdefault(sc["provider"], []).append(sc)
    providers, conserve_alerts, surplus_pools, idle_alerts, expiring_soon = {}, [], [], [], []
    ck = ("remaining_pct", "days_to_reset", "pace_ratio", "recent_pct_per_hour", "eta_empty_days", "summary")
    sk = ("summary", "days_to_reset", "projected_waste_pct", "daily_target")
    for prov, accs in sorted(by_prov.items()):
        best, cooled = max(accs, key=lambda a: (a["available"], a["score"])), (prov in cd)
        eff_avail = bool(best["available"] and not cooled)
        providers[prov] = {**best, "available": eff_avail, "cooled_down": cooled, "score": -100.0 if cooled else best["score"], "accounts": len(accs)}
        conserve_alerts.extend({"provider": prov, "plan": a["plan"] or "account", **{k: a[k] for k in ck}} for a in accs if a["pace_status"] == "CONSERVE")
        if eff_avail and best["pace_status"] == "SURPLUS":
            surplus_pools.append({"provider": prov, "plan": best["plan"] or best["kind"], **{k: best[k] for k in sk}})
        dr = best["days_to_reset"]
        is_exp = eff_avail and dr is not None and ((best["kind"] == "balance" and dr <= 45.0) or (best["kind"] != "balance" and dr <= 3.0 and best["remaining_pct"] >= 30.0))
        expiring_soon.append({"provider": prov, "summary": best["summary"], "days": dr}) if is_exp else None
        if len(accs) >= 2:
            idle_alerts.extend(
                {"provider": prov, "plan": a["plan"] or "account", "remaining_pct": a["remaining_pct"], "idle_days": a["idle_days"]}
                for a in accs if a["available"] and a["remaining_pct"] >= 50.0 and (a["idle_days"] is None or a["idle_days"] >= 5.0)
            )
    return {"providers": providers, "conserve_alerts": conserve_alerts, "surplus_pools": surplus_pools, "expiring_soon": expiring_soon, "idle_high_quota_accounts": idle_alerts}
def _pool_candidates(tier: str, profile: dict[str, Any]) -> list[str]:
    raw = (profile.get("quota_pools") or {}).get(tier) if isinstance(profile.get("quota_pools"), dict) else None
    return [str(x).strip() for x in raw if isinstance(x, str) and str(x).strip()] if isinstance(raw, list) else []
def select_model(
    role_or_spec: str, *, exclude: set[str] | tuple[str, ...] = (), profile: dict[str, Any] | None = None,
    quotas: list[dict[str, Any]] | None = None, online_models: set[str] | None = None,
    cooldowns: dict[str, dict[str, Any]] | None = None, now: dt.datetime | None = None,
    snapshots: list[dict[str, Any]] | None = None, allow_network: bool = True,
) -> dict[str, Any]:
    prof, spec = (profile if profile is not None else _profile.load_profile()), (role_or_spec or "").strip()
    low = spec.lower()
    sub = low.split(":", 1)[1].strip() if low.startswith("auto:") else ""
    tier = "coding" if low == "auto" else (ROLE_TO_TIER.get(sub, sub or "coding") if low.startswith("auto:") else ROLE_TO_TIER.get(low, "coding"))
    if not (cands := _pool_candidates(tier, prof)):
        sel_m = _profile.role_model(spec if not low.startswith("auto") else "engineering-worker")
        return {"selected": sel_m, "tier": tier, "fallbacks": [], "reason": "static_profile_default (no quota_pools configured)", "ranked": []}
    if quotas is None or online_models is None:
        q_live, m_live = fetch_gateway_state(allow_network=allow_network)
        quotas, online_models = (q_live if quotas is None else quotas), (m_live if online_models is None else online_models)
    cd = cooldowns if cooldowns is not None else load_cooldowns()
    provs = summarize_providers(quotas, cooldowns=cd, now=now, snapshots=snapshots)["providers"]
    excl, eligible, seen = {str(e).strip().lower() for e in exclude if str(e).strip()}, [], set()
    for idx, model in enumerate(cands):
        target = resolve_latest_in_family(model, online_models)
        if _workspace.is_excluded_model(model, excl, provider_of_model) or _workspace.is_excluded_model(target, excl, provider_of_model) or target.lower() in seen:
            continue
        if online_models and target not in online_models and target.partition("@")[0] not in online_models:
            continue
        seen.add(target.lower())
        eligible.append((idx, target))
    ranked: list[dict[str, Any]] = []
    for idx, model in eligible:
        m_low, prov, bonus = model.lower(), provider_of_model(model), max(0.0, 25.0 - 10.0 * idx)
        if m_low in cd or (prov and prov in cd):
            av, st, sc_v, sm = False, "EXHAUSTED", -100.0, "429 cooldown"
        elif prov in provs:
            pi = provs[prov]
            av, st, sm = bool(pi["available"]), pi["pace_status"], pi["summary"]
            sc_v = round(float(pi["score"]) + bonus, 2) if av else float(pi["score"])
        else:
            av, st, sc_v, sm = True, "BALANCED", round(40.0 + bonus, 2), "unmetered/unknown"
        ranked.append({"model": model, "provider": prov, "available": av, "pace_status": st, "score": sc_v, "summary": sm, "order": idx})
    if avail := sorted((r for r in ranked if r["available"]), key=lambda r: (-r["score"], r["order"])):
        c = avail[0]
        rsn = f"{c['provider'] or 'gateway'} [{c['pace_status']}] ({c['summary']}, score={c['score']})"
        return {"selected": c["model"], "tier": tier, "fallbacks": [r["model"] for r in avail[1:]], "reason": rsn, "ranked": ranked}
    sel_fb, fbs = (eligible[0][1] if eligible else ""), [m for _, m in eligible[1:]]
    return {"selected": sel_fb, "tier": tier, "fallbacks": fbs, "reason": "all_candidates_exhausted_or_cooled", "ranked": ranked}
def build_quota_report(
    *, refresh: bool = False, allow_network: bool = True, include_agy: bool = False, profile: dict[str, Any] | None = None,
    quotas: list[dict[str, Any]] | None = None, online_models: set[str] | None = None,
    cooldowns: dict[str, dict[str, Any]] | None = None, now: dt.datetime | None = None, snapshots: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prof = profile if profile is not None else _profile.load_profile()
    if quotas is None or online_models is None:
        q_live, m_live = fetch_gateway_state(refresh=refresh, allow_network=allow_network, include_agy=include_agy)
        quotas, online_models = (q_live if quotas is None else quotas), (m_live if online_models is None else online_models)
    cd, snaps = (cooldowns if cooldowns is not None else load_cooldowns()), (snapshots if snapshots is not None else load_quota_snapshots(now_ts=now.timestamp() if now else None))
    summary = summarize_providers(quotas, cooldowns=cd, now=now, snapshots=snaps)
    picks = {
        t: {"model": s["selected"], "fallbacks": s["fallbacks"][:3], "reason": s["reason"]} for t in _TIERS if _pool_candidates(t, prof)
        and (s := select_model(f"auto:{t}", profile=prof, quotas=quotas, online_models=online_models, cooldowns=cd, now=now, snapshots=snaps, allow_network=False))
    }
    pkeys = ("available", "pace_status", "pace_ratio", "projected_waste_pct", "recent_pct_per_hour", "summary", "cooled_down", "accounts")
    return {
        "mode": routing_mode(prof), "gateway_online": bool(quotas or online_models), "online_model_count": len(online_models),
        **{k: summary[k] for k in ("conserve_alerts", "surplus_pools", "idle_high_quota_accounts", "expiring_soon")},
        "active_cooldowns": sorted(cd.keys()), "recommended": picks, "providers": {p: {k: v[k] for k in pkeys} for p, v in summary["providers"].items()},
        "swarm_policy": "Advisory by default (keep quality-floor static models + automatic 429 failover); opt into --model auto:<tier> for surplus absorption.",
    }
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tier", choices=_TIERS, default=None)
    [ap.add_argument(fl, action="store_true") for fl in ("--refresh", "--include-agy", "--clear-cooldowns")]
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true")
    a = ap.parse_args(argv)
    clear_cooldowns() if a.clear_cooldowns else None
    if a.tier:
        q, m = fetch_gateway_state(refresh=a.refresh, allow_network=True, include_agy=a.include_agy)
        sel = select_model(f"auto:{a.tier}", quotas=q, online_models=m, allow_network=False)
        print(json.dumps(sel, ensure_ascii=False, indent=2) if a.as_json else f"{sel['tier']} -> {sel['selected']}  ({sel['reason']})")
        return 0
    rep = build_quota_report(refresh=a.refresh, allow_network=True, include_agy=a.include_agy)
    if a.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    print(f"RDS QUOTA OBSERVER :: mode={rep['mode']} gateway_online={rep['gateway_online']} models={rep['online_model_count']}")
    [print(f"  [{i['pace_status']:9s}] {p:12s} {i['summary']} (accts={i['accounts']})") for p, i in rep["providers"].items()]
    [print(f"  opt-in {t:6s} -> {i['model']}  ({i['reason']})") for t, i in rep["recommended"].items()]
    return 0
_profile.register_quota_hooks(select_model_fn=select_model, fetch_gateway_fn=fetch_gateway_state)
if __name__ == "__main__":
    raise SystemExit(main())
