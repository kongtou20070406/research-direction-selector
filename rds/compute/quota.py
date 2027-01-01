"""Unified quota store, burn-rate pacing, advisory/auto router, AGY usage bridge, and Research Hub formatter."""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as dt
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs
from rds.kernel import profile as _profile
from rds.kernel import workspace as _workspace

DEFAULT_GATEWAY = "http://127.0.0.1:3425"
CACHE_TTL_SEC = 60.0
DEFAULT_COOLDOWN_SEC = 600.0
SNAPSHOT_RETENTION_SEC = 48.0 * 3600.0
SNAPSHOT_MIN_INTERVAL_SEC = 60.0
SNAPSHOT_MAX_LINES = 500
RECENT_WINDOW_MAX_SEC = 6.0 * 3600.0
RECENT_WINDOW_MIN_SEC = 300.0

ROLE_TO_TIER: dict[str, str] = {
    "engineering-worker": "coding", "coding": "coding", "code": "coding",
    "independent-reviewer": "review", "cross-family-reviewer": "review",
    "editorial-reviewer": "review", "verifier": "review", "review": "review",
    "frontier-worker": "research", "research-worker": "research", "pi-worker": "research",
    "research": "research", "frontier": "research",
    "editorial-worker": "fast", "typeset-worker": "fast", "monitor": "fast", "fast": "fast",
    "math": "math", "formal": "math",
    "bulk-free": "research", "workhorse": "coding", "flagship": "math", "redteam": "review",
}
_RATE_LIMIT_RE = re.compile(
    r"(?:\b429\b|resource_exhausted|rate[_ -]?limit|too many requests|quota exceeded|insufficient[_ -]?quota|overloaded)",
    re.I,
)
_CYCLE_NUM_RE = re.compile(r"(\d+)\s*(hours?|hrs?|h|days?|d|weeks?|wks?|w|months?|mos?)\b", re.I)
_NUM_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)")
_CURR_RE = re.compile(r"([¥$€£])")
_USED_PCT_RE = re.compile(r"(?:已用|used|占比|usage)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.I)
_REM_PCT_RE = re.compile(r"(?:剩余|remaining|left)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")
_PACE_ZH = {"CONSERVE": ("过速告警", "err"), "EXHAUSTED": ("已耗尽", "err"), "SURPLUS": ("充裕待消纳", "ok"), "BALANCED": ("节奏均衡", "info")}
_PROVIDER_ZH = {
    "codex": "ChatGPT", "cursor": "Cursor", "stepthesis": "StepThesis", "workbuddy": "WorkBuddy",
    "workbuddy-ai": "WorkBuddy-AI", "tencent-cloud": "腾讯云", "agy": "Antigravity",
    "agy-gemini": "Antigravity · Gemini", "agy-claude": "Antigravity · Claude",
}


def _cache_file(name: str) -> Path:
    custom = os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip()
    return (Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds")) / name


def _quota_cache_path() -> Path:
    return _cache_file("quota_cache.json")


def _cooldown_path() -> Path:
    return _cache_file("quota_cooldowns.json")


def _snapshot_path() -> Path:
    return _cache_file("quota_snapshots.jsonl")


def _gateway_base() -> str:
    return (
        os.environ.get("RDS_MAGPIE_URL", "").strip()
        or _profile.profile_str("magpie_gateway", DEFAULT_GATEWAY).strip()
        or DEFAULT_GATEWAY
    ).rstrip("/")


def provider_of_model(model: str) -> str:
    raw = (model or "").strip().lower()
    if "/" in raw:
        return raw.split("/", 1)[0]
    for prefixes, prov in (
        (("gpt-", "o1", "o3", "o4", "codex"), "codex"),
        (("step-",), "stepthesis"),
        (("claude-",), "claude"),
        (("gemini-", "gemma-"), "gemini"),
    ):
        if raw.startswith(prefixes):
            return prov
    return ""


def _parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    val = _fs.parse_iso_ts(ts)
    return dt.datetime.fromtimestamp(val, tz=dt.timezone.utc) if val is not None else None


def _parse_balance_num(text: str | None) -> float:
    m = _NUM_RE.search(str(text).replace(",", "")) if text else None
    return float(m.group(1)) if m else 0.0


def _currency_symbol(text: str | None) -> str:
    m = _CURR_RE.search(str(text or ""))
    return m.group(1) if m else ""


def _is_short_burst(w: dict[str, Any]) -> bool:
    return any(tok in str(w.get("name") or "").lower() for tok in ("hour", "min", "5h", "1h"))


def _pick_binding_window(windows: list[dict[str, Any]]) -> dict[str, Any]:
    names = [str(w.get("name") or "").lower() for w in windows]
    for w, nm in zip(windows, names):
        if "total" in nm and not _is_short_burst(w):
            return w
    if len(windows) >= 2 and all("credit" in nm for nm in names) and any("extra" in nm for nm in names):
        return max(windows, key=lambda w: 100.0 if w.get("unlimited") else float(w.get("remaining", 0.0)))
    primary = [w for w in windows if not w.get("aside")] or windows
    return min(primary, key=lambda w: (100.0 if w.get("unlimited") else float(w.get("remaining", 0.0)), 1 if _is_short_burst(w) else 0))


def _account_key(entry: dict[str, Any], window_name: str = "") -> str:
    prov = str(entry.get("provider") or "").strip().lower()
    ident = str(entry.get("user") or entry.get("plan") or "default").strip().lower()
    wname = (window_name or "").strip().lower()
    return f"{prov}|{ident}|{wname}" if wname else f"{prov}|{ident}"


@contextlib.contextmanager
def _lock_path(path: Path, timeout_sec: float = 5.0):
    with _fs.exclusive_file_lock(path.with_suffix(path.suffix + ".lock"), wait_sec=timeout_sec):
        yield


def load_cooldowns(now_ts: float | None = None) -> dict[str, dict[str, Any]]:
    now = time.time() if now_ts is None else now_ts
    data = _fs.read_json_safe(_cooldown_path())
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if isinstance(v, dict):
            try:
                if float(v.get("until", 0.0)) > now:
                    out[k] = v
            except (TypeError, ValueError):
                continue
    return out


def record_rate_limit(
    model_or_provider: str, *, ttl_sec: float = DEFAULT_COOLDOWN_SEC, reason: str = "429", now_ts: float | None = None
) -> dict[str, Any]:
    """Record a model+provider cooldown under cross-process lock + atomic replace."""
    now = time.time() if now_ts is None else now_ts
    entry = {"until": now + max(30.0, float(ttl_sec)), "reason": str(reason)[:160], "recorded_at": now}
    keys = [k for k in (model_or_provider.strip().lower(), provider_of_model(model_or_provider)) if k]
    p = _cooldown_path()
    try:
        with _lock_path(p, timeout_sec=5.0):
            cur = load_cooldowns(now_ts=now)
            for k in keys:
                cur[k] = entry
            _fs.atomic_write_json(p, cur, indent=2)
            return cur
    except (OSError, TimeoutError):
        cur = load_cooldowns(now_ts=now)
        for k in keys:
            cur[k] = entry
        return cur


def clear_cooldowns() -> None:
    with contextlib.suppress(OSError):
        _cooldown_path().unlink(missing_ok=True)


def load_quota_snapshots(*, now_ts: float | None = None, max_age_sec: float = SNAPSHOT_RETENTION_SEC) -> list[dict[str, Any]]:
    now, p, out = (time.time() if now_ts is None else now_ts), _snapshot_path(), []
    if not p.is_file():
        return []
    cutoff = now - max(60.0, float(max_age_sec))
    try:
        for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if not (s := line.strip()):
                continue
            try:
                rec = json.loads(s)
            except ValueError:
                continue
            if isinstance(rec, dict) and float(rec.get("ts", 0.0)) >= cutoff and isinstance(rec.get("accounts"), dict):
                out.append(rec)
    except OSError:
        return []
    return out[-SNAPSHOT_MAX_LINES:]


def record_quota_snapshot(quotas: list[dict[str, Any]], *, now_ts: float | None = None) -> None:
    if not quotas:
        return
    now = time.time() if now_ts is None else now_ts
    existing = load_quota_snapshots(now_ts=now)
    if existing and (now - float(existing[-1].get("ts", 0.0))) < SNAPSHOT_MIN_INTERVAL_SEC:
        return
    accounts: dict[str, dict[str, Any]] = {}
    for entry in quotas:
        if not isinstance(entry, dict) or entry.get("error") or not entry.get("provider"):
            continue
        if str(entry.get("kind") or "").lower() == "balance":
            accounts[_account_key(entry, "balance")] = {"bal": _parse_balance_num(entry.get("balance"))}
            continue
        wins = [w for w in (entry.get("windows") or []) if isinstance(w, dict) and not w.get("text")]
        if wins:
            b = _pick_binding_window(wins)
            rem = 100.0 if b.get("unlimited") else float(b.get("remaining", 0.0))
            accounts[_account_key(entry, str(b.get("name") or ""))] = {"rem": round(rem, 3), "resetsAt": b.get("resetsAt") or b.get("runsOutAt")}
    if not accounts:
        return
    kept = [*existing, {"ts": round(now, 1), "accounts": accounts}][-SNAPSHOT_MAX_LINES:]
    with contextlib.suppress(OSError):
        _fs.atomic_write_text(_snapshot_path(), "\n".join(json.dumps(r, ensure_ascii=False) for r in kept) + "\n", encoding="utf-8", newline="\n")


def fetch_magpie_history_snapshots(providers: list[str], *, days: int = 7) -> list[dict[str, Any]]:
    uniq = sorted({p.strip().lower() for p in providers if p and p.strip()})
    if not uniq or not shutil.which("magpie"):
        return []
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}

    def _one(prov: str) -> list[dict[str, Any]]:
        try:
            proc = subprocess.run(
                ["magpie", "quota", "history", prov, "--json", "--days", str(max(1, int(days)))],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=10, check=False, stdin=subprocess.DEVNULL, shell=False, **win_kw,
            )
            idx = proc.stdout.find("[") if proc.returncode == 0 else -1
            raw = json.loads(proc.stdout[idx:]) if idx >= 0 else None
            return raw if isinstance(raw, list) else []
        except (OSError, ValueError, subprocess.SubprocessError):
            return []

    by_ts: dict[int, dict[str, dict[str, Any]]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(uniq))) as ex:
        for raw in ex.map(_one, uniq):
            for item in (x for x in raw if isinstance(x, dict)):
                for line in (x for x in (item.get("lines") or []) if isinstance(x, dict)):
                    key = _account_key(item, str(line.get("name") or ""))
                    for pt in (x for x in (line.get("points") or []) if isinstance(x, dict)):
                        at_dt = _parse_iso(pt.get("at"))
                        if at_dt is not None and pt.get("left") is not None:
                            by_ts.setdefault(int(at_dt.timestamp()), {})[key] = {"rem": float(pt["left"]), "resetsAt": pt.get("resetsAt")}
    return [{"ts": float(ts), "accounts": accs} for ts, accs in sorted(by_ts.items())][-SNAPSHOT_MAX_LINES:]


def parse_agy_usage_payload(raw_obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize official `agy usage --json` output into standard quota account entries."""
    if not isinstance(raw_obj, dict):
        return []
    cmd_obj = raw_obj.get("command") if isinstance(raw_obj.get("command"), dict) else {}
    data = cmd_obj.get("data") if isinstance(cmd_obj.get("data"), dict) else raw_obj.get("data")
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return []
    out: list[dict[str, Any]] = []
    for grp in (g for g in groups if isinstance(g, dict)):
        gname = str(grp.get("name") or "").strip()
        low = gname.lower()
        prov = "agy-gemini" if "gemini" in low else ("agy-claude" if ("claude" in low or "gpt" in low) else "agy")
        wins: list[dict[str, Any]] = []
        for b in (x for x in (grp.get("buckets") or ()) if isinstance(x, dict) and x.get("remaining_fraction") is not None):
            try:
                rem = round(max(0.0, min(100.0, float(b["remaining_fraction"]) * 100.0)), 2)
            except (TypeError, ValueError):
                continue
            wlabel = str(b.get("window") or b.get("name") or b.get("id") or "window").strip()
            w: dict[str, Any] = {"name": wlabel, "remaining": rem, "used": round(max(0.0, 100.0 - rem), 2), "aside": ("5h" in wlabel.lower())}
            if b.get("reset_time"):
                w["resetsAt"] = str(b["reset_time"])
            wins.append(w)
        if wins:
            out.append({"provider": prov, "kind": "subscription", "plan": gname or prov, "name": gname or prov, "windows": wins, "source": "agy_usage"})
    return out


def fetch_agy_usage(*, timeout: float = 5.0, runner=None, which_fn=None) -> list[dict[str, Any]]:
    if runner is None and "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_QUOTA_LIVE_IN_TEST"):
        return []
    exe = os.environ.get("RDS_AGY_BIN", "").strip() or (which_fn or shutil.which)("agy")
    if not exe:
        return []
    cmd = [exe, "usage", "--json"]
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = (
            runner(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
            if runner is not None
            else subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False, stdin=subprocess.DEVNULL, shell=False, **win_kw,
            )
        )
        raw_s = (proc.stdout or "").strip() if proc.returncode == 0 else ""
        idx = raw_s.find("{")
        obj = json.loads(raw_s[idx:]) if idx >= 0 else None
        return parse_agy_usage_payload(obj) if isinstance(obj, dict) else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def compute_recent_velocity(
    acct_key: str, cur_rem: float, cur_reset: str | None, *, now_ts: float, snapshots: list[dict[str, Any]] | None
) -> tuple[float | None, float | None]:
    if not snapshots:
        return None, None
    cur_reset_dt = _parse_iso(cur_reset)
    lo, hi = now_ts - RECENT_WINDOW_MAX_SEC, now_ts - RECENT_WINDOW_MIN_SEC
    baseline: tuple[float, float] | None = None
    for snap in snapshots:
        ts, accs = float(snap.get("ts", 0.0)), snap.get("accounts")
        if ts < lo or ts > hi or not isinstance(accs, dict) or not isinstance(accs.get(acct_key), dict) or "rem" not in accs[acct_key]:
            continue
        prev_reset_dt = _parse_iso(accs[acct_key].get("resetsAt"))
        if cur_reset_dt and prev_reset_dt and abs((cur_reset_dt - prev_reset_dt).total_seconds()) > 120.0:
            continue
        if baseline is None or ts < baseline[0]:
            baseline = (ts, float(accs[acct_key]["rem"]))
    if baseline is None:
        return None, None
    dt_h, delta = (now_ts - baseline[0]) / 3600.0, baseline[1] - cur_rem
    if dt_h <= 0.0 or delta <= 0.0:
        return 0.0, None
    rate = round(delta / dt_h, 2)
    return rate, (round(cur_rem / rate, 1) if rate >= 0.05 else None)


def extract_balance_remaining_pct(entry: dict[str, Any]) -> float | None:
    for part in (p for p in (entry.get("balanceParts") or []) if isinstance(p, dict) and p.get("percent") is not None):
        try:
            pct = float(part["percent"])
        except (TypeError, ValueError):
            continue
        lbl = str(part.get("label") or "").lower()
        rem = (100.0 - pct) if any(k in lbl for k in ("已用", "used", "占比", "usage")) else pct
        return round(max(0.0, min(100.0, rem)), 1)
    text = str(entry.get("balance") or "")
    if m := _USED_PCT_RE.search(text):
        return round(max(0.0, min(100.0, 100.0 - float(m.group(1)))), 1)
    if m := _REM_PCT_RE.search(text):
        return round(max(0.0, min(100.0, float(m.group(1)))), 1)
    return None


def _read_magpie_quotas_file(max_age_sec: float = 7200.0) -> list[dict[str, Any]] | None:
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_QUOTA_LIVE_IN_TEST"):
        return None
    raw = _fs.read_json_safe(Path.home() / ".config" / "magpie" / "quotas.json")
    if not isinstance(raw, dict):
        return None
    now, out = dt.datetime.now(dt.timezone.utc), []
    for rec in raw.values():
        if not isinstance(rec, dict) or not isinstance(rec.get("quota"), dict):
            continue
        at_dt = _parse_iso(rec.get("at") or rec["quota"].get("readAt"))
        if at_dt is None or (now - at_dt).total_seconds() > max_age_sec:
            continue
        q = dict(rec["quota"])
        q.setdefault("kind", "balance" if (not q.get("windows") and q.get("balance")) else "subscription")
        out.append(q)
    return out or None


def _http_get_json(url: str, timeout: float = 1.5) -> Any | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _unwrap_quota_payload(raw: Any) -> list[dict[str, Any]] | None:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        for key in ("data", "quotas", "items"):
            if isinstance(raw.get(key), list):
                return [x for x in raw[key] if isinstance(x, dict)]
    return None


def fetch_gateway_state(
    *, refresh: bool = False, allow_network: bool = True, timeout: float = 2.5, fresh_only: bool = False, include_agy: bool = False
) -> tuple[list[dict[str, Any]], set[str]]:
    if (
        "PYTEST_CURRENT_TEST" in os.environ
        and not os.environ.get("RDS_QUOTA_LIVE_IN_TEST")
        and (allow_network or not os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip())
    ):
        return [], set()
    cache_p, now = _quota_cache_path(), time.time()
    stale_q: list[dict[str, Any]] = []
    stale_m: set[str] = set()
    cached = _fs.read_json_safe(cache_p)
    if isinstance(cached, dict):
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
        win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
        try:
            proc = subprocess.run(
                ["magpie", "quota", "--json"], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=12, check=False, stdin=subprocess.DEVNULL, shell=False, **win_kw,
            )
            idx = proc.stdout.find("[") if proc.returncode == 0 else -1
            if idx >= 0:
                quotas = _unwrap_quota_payload(json.loads(proc.stdout[idx:]))
        except (OSError, ValueError, subprocess.SubprocessError):
            quotas = None
    if include_agy and (agy_q := fetch_agy_usage(timeout=min(5.0, max(2.0, timeout)))):
        quotas = [*(quotas or []), *agy_q]
    models_raw = _http_get_json(f"{base}/v1/models", timeout=timeout)
    online = [str(i["id"]) for i in (models_raw.get("data") or []) if isinstance(i, dict) and i.get("id")] if isinstance(models_raw, dict) else []
    if quotas is None:
        return stale_q, (set(online) if online else stale_m)
    with contextlib.suppress(OSError):
        _fs.atomic_write_json(cache_p, {"ts": now, "quotas": quotas, "models": online}, indent=None)
    record_quota_snapshot(quotas, now_ts=now)
    return quotas, set(online)


def routing_mode(profile: dict[str, Any] | None = None) -> str:
    prof = profile if profile is not None else _profile.load_profile()
    return "auto" if prof.get("quota_routing") is True else "advisory"


def is_rate_limit_error(text: str) -> bool:
    return bool(text and _RATE_LIMIT_RE.search(text))


resolve_latest_in_family = _workspace.resolve_latest_in_family


def _excluded_model(model: str, excluded: set[str]) -> bool:
    return _workspace.is_excluded_model(model, excluded, provider_of_model)


def _days_until(ts: str | None, now: dt.datetime) -> float | None:
    target = _parse_iso(ts)
    return max(0.0, (target - now).total_seconds() / 86400.0) if target is not None else None


def _infer_cycle_days(name: str, days_to_reset: float | None) -> float | None:
    low = (name or "").strip().lower()
    m = _CYCLE_NUM_RE.search(low)
    cycle: float | None = None
    if m:
        n, unit = float(m.group(1)), m.group(2).lower()
        cycle = n / 24.0 if unit.startswith("h") else (n if unit.startswith("d") else (7.0 * n if unit.startswith("w") else 30.0 * n))
    elif any(k in low for k in ("weekly", "week", "grok bot")):
        cycle = 7.0
    elif any(k in low for k in ("monthly", "month")):
        cycle = 30.0
    elif any(k in low for k in ("daily", "day")):
        cycle = 1.0
    elif "credit" in low and days_to_reset is not None and days_to_reset <= 31.5:
        cycle = 30.0
    return None if (cycle is not None and days_to_reset is not None and days_to_reset > cycle + 0.5) else cycle


def score_account_entry(
    entry: dict[str, Any], *, now: dt.datetime | None = None, snapshots: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Compute availability, burn-rate pacing (`CONSERVE|BALANCED|SURPLUS|EXHAUSTED`), and routing score."""
    cur = now or dt.datetime.now(dt.timezone.utc)
    provider = str(entry.get("provider") or "").strip().lower()
    kind = str(entry.get("kind") or "subscription").strip().lower()
    user, plan = str(entry.get("user") or "").strip(), str(entry.get("plan") or "").strip()
    meta: dict[str, Any] = {
        "provider": provider, "user": user, "plan": plan, "kind": kind, "pace_status": "BALANCED",
        "pace_ratio": None, "cycle_pct_per_day": None, "sustainable_pct_per_day": None,
        "projected_waste_pct": None, "eta_empty_days": None, "recent_pct_per_hour": None,
        "recent_eta_hours": None, "daily_target": None,
    }
    if entry.get("error"):
        return {
            **meta, "available": False, "pace_status": "EXHAUSTED", "score": -10.0,
            "remaining_pct": 0.0, "days_to_reset": None, "summary": f"error: {entry['error']}", "idle_days": None,
        }

    last_dt = _parse_iso(entry.get("lastServedAt"))
    idle_days = round(max(0.0, (cur - last_dt).total_seconds() / 86400.0), 1) if last_dt else None

    if kind == "balance":
        amt, sym = _parse_balance_num(entry.get("balance")), _currency_symbol(entry.get("balance"))
        exps = [d for sp in (entry.get("balanceSplit") or []) if isinstance(sp, dict) and (d := _days_until(sp.get("expires"), cur)) is not None]
        exp_days, rem_pct = (min(exps) if exps else None), extract_balance_remaining_pct(entry)
        if amt <= 0.0:
            return {
                **meta, "available": False, "pace_status": "EXHAUSTED", "score": -1.0, "remaining_pct": 0.0,
                "days_to_reset": round(exp_days, 1) if exp_days is not None else None,
                "summary": f"balance={entry.get('balance') or '0'}", "idle_days": idle_days,
            }
        daily_target = f"{sym}{amt / max(exp_days, 1.0):.1f}/d" if exp_days is not None else None
        is_exp_surp, is_hi = (exp_days is not None and exp_days <= 45.0), (rem_pct is not None and rem_pct >= 70.0)
        urgency = 40.0 if is_exp_surp else (25.0 if is_hi else (15.0 if exp_days is not None and exp_days <= 90.0 else 0.0))
        tag = f"{entry.get('balance')}" + (f", {int(round(exp_days))}d exp ({daily_target})" if exp_days is not None else "")
        return {
            **meta, "available": True, "pace_status": ("SURPLUS" if (is_exp_surp or is_hi) else "BALANCED"),
            "score": round(80.0 + urgency, 2), "remaining_pct": rem_pct if rem_pct is not None else 100.0,
            "days_to_reset": round(exp_days, 1) if exp_days is not None else None, "daily_target": daily_target, "summary": tag, "idle_days": idle_days,
        }

    windows = [w for w in (entry.get("windows") or []) if isinstance(w, dict) and not w.get("text")]
    if not windows:
        return {**meta, "available": True, "score": 50.0, "remaining_pct": 50.0, "days_to_reset": None, "summary": "ok", "idle_days": idle_days}

    binding = _pick_binding_window(windows)
    wname = str(binding.get("name") or "")
    rem = 100.0 if binding.get("unlimited") else float(binding.get("remaining", 0.0))
    used = 0.0 if binding.get("unlimited") else float(binding.get("used", max(0.0, 100.0 - rem)))
    reset_ts = binding.get("resetsAt") or binding.get("runsOutAt")
    d_reset, short_burst = _days_until(reset_ts, cur), _is_short_burst(binding)
    if rem <= 2.0:
        return {
            **meta, "available": False, "pace_status": "EXHAUSTED", "score": -1.0, "remaining_pct": round(rem, 1),
            "days_to_reset": round(d_reset, 1) if d_reset is not None else None,
            "summary": f"{rem:.0f}% left", "idle_days": idle_days,
        }

    cycle_days = None if short_burst else _infer_cycle_days(wname, d_reset)
    cycle_rate = sust_rate = pace_ratio = proj_waste = eta_empty_days = None
    if cycle_days is not None and d_reset is not None and 0.02 <= d_reset <= cycle_days + 0.25:
        elapsed = max(0.0, cycle_days - d_reset)
        sust_rate = round(rem / max(d_reset, 0.05), 2)
        if elapsed >= max(0.25, 0.08 * cycle_days):
            cycle_rate = round(used / elapsed, 2)
            pace_ratio = round(cycle_rate / sust_rate, 2) if sust_rate > 0.0 else 99.0
            proj_waste = round(max(0.0, rem - cycle_rate * d_reset), 1)
            eta_empty_days = round(rem / cycle_rate, 2) if cycle_rate > 0.05 else None
        else:
            cycle_rate, pace_ratio = 0.0, 0.0

    rec_rate_h, rec_eta_h = compute_recent_velocity(_account_key(entry, wname), rem, reset_ts, now_ts=cur.timestamp(), snapshots=snapshots)
    burst_overrun = rec_eta_h is not None and d_reset is not None and rec_eta_h < (d_reset * 24.0 * 0.85) and rem < 70.0
    dormant_mid = idle_days is not None and idle_days >= 5.0 and rem >= 40.0
    if burst_overrun or (not dormant_mid and pace_ratio is not None and pace_ratio > 1.3) or (rem < 20.0 and d_reset is not None and d_reset > 1.5):
        pace_status, adj = "CONSERVE", -30.0
    elif (
        (proj_waste is not None and proj_waste >= 30.0 and pace_ratio is not None and pace_ratio < 0.5)
        or (d_reset is not None and not short_burst and d_reset <= 3.0 and rem >= 30.0)
        or (rem >= 80.0 and idle_days is not None and idle_days >= 5.0)
    ):
        pace_status = "SURPLUS"
        adj = (
            45.0 if (d_reset is not None and not short_burst and d_reset <= 3.0 and rem >= 20.0)
            else (20.0 if ((proj_waste or 0.0) >= 50.0 or (d_reset is not None and not short_burst and d_reset <= 7.0 and rem >= 40.0)) else 10.0)
        )
    else:
        pace_status, adj = "BALANCED", 0.0

    tag = f"{rem:.0f}%" + (f", {d_reset:.1f}d reset" if d_reset is not None else "")
    if pace_status == "CONSERVE":
        if burst_overrun and rec_eta_h is not None:
            tag += f", {rec_rate_h:.1f}%/h (~{rec_eta_h:.1f}h left)"
        elif pace_ratio is not None:
            tag += f", pace {pace_ratio:.1f}x" + (f", eta {eta_empty_days:.1f}d" if eta_empty_days is not None else "")
    elif pace_status == "SURPLUS" and proj_waste is not None and proj_waste >= 30.0:
        tag += f", ~{proj_waste:.0f}% waste"
    return {
        **meta, "available": True, "pace_status": pace_status, "pace_ratio": pace_ratio, "cycle_pct_per_day": cycle_rate,
        "sustainable_pct_per_day": sust_rate, "projected_waste_pct": proj_waste, "eta_empty_days": eta_empty_days,
        "recent_pct_per_hour": rec_rate_h, "recent_eta_hours": rec_eta_h, "score": round(rem + adj, 2),
        "remaining_pct": round(rem, 1), "days_to_reset": round(d_reset, 1) if d_reset is not None else None, "summary": tag, "idle_days": idle_days,
    }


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

    providers: dict[str, dict[str, Any]] = {}
    conserve_alerts, surplus_pools, idle_alerts, expiring_soon = [], [], [], []
    for prov, accs in sorted(by_prov.items()):
        best = max(accs, key=lambda a: (a["available"], a["score"]))
        cooled = prov in cd
        eff_avail = bool(best["available"] and not cooled)
        providers[prov] = {**best, "available": eff_avail, "cooled_down": cooled, "score": -100.0 if cooled else best["score"], "accounts": len(accs)}
        for a in accs:
            if a["pace_status"] == "CONSERVE":
                c_keys = ("remaining_pct", "days_to_reset", "pace_ratio", "recent_pct_per_hour", "eta_empty_days", "summary")
                conserve_alerts.append({k: a[k] for k in c_keys} | {"provider": prov, "plan": a["plan"] or "account"})
        if eff_avail and best["pace_status"] == "SURPLUS":
            surplus_pools.append({
                "provider": prov, "plan": best["plan"] or best["kind"], "summary": best["summary"],
                "days_to_reset": best["days_to_reset"], "projected_waste_pct": best["projected_waste_pct"],
                "daily_target": best["daily_target"],
            })
        if eff_avail and best["days_to_reset"] is not None:
            if (best["kind"] == "balance" and best["days_to_reset"] <= 45.0) or (best["kind"] != "balance" and best["days_to_reset"] <= 3.0 and best["remaining_pct"] >= 30.0):
                expiring_soon.append({"provider": prov, "summary": best["summary"], "days": best["days_to_reset"]})
        if len(accs) >= 2:
            for a in accs:
                if a["available"] and a["remaining_pct"] >= 50.0 and (a["idle_days"] is None or a["idle_days"] >= 5.0):
                    idle_alerts.append({"provider": prov, "plan": a["plan"] or "account", "remaining_pct": a["remaining_pct"], "idle_days": a["idle_days"]})
    return {"providers": providers, "conserve_alerts": conserve_alerts, "surplus_pools": surplus_pools, "expiring_soon": expiring_soon, "idle_high_quota_accounts": idle_alerts}


def _pool_candidates(tier: str, profile: dict[str, Any]) -> list[str]:
    pools = profile.get("quota_pools")
    raw = pools.get(tier) if isinstance(pools, dict) else None
    return [str(x).strip() for x in raw if isinstance(x, str) and str(x).strip()] if isinstance(raw, list) else []


def select_model(
    role_or_spec: str, *, exclude: set[str] | tuple[str, ...] = (), profile: dict[str, Any] | None = None,
    quotas: list[dict[str, Any]] | None = None, online_models: set[str] | None = None,
    cooldowns: dict[str, dict[str, Any]] | None = None, now: dt.datetime | None = None,
    snapshots: list[dict[str, Any]] | None = None, allow_network: bool = True,
) -> dict[str, Any]:
    prof = profile if profile is not None else _profile.load_profile()
    spec, low = (role_or_spec or "").strip(), (role_or_spec or "").strip().lower()
    if low == "auto":
        tier = "coding"
    elif low.startswith("auto:"):
        sub_tier = low.split(":", 1)[1].strip()
        tier = ROLE_TO_TIER.get(sub_tier, sub_tier or "coding")
    else:
        tier = ROLE_TO_TIER.get(low, "coding")
    cands = _pool_candidates(tier, prof)
    if not cands:
        fb_role = spec if not low.startswith("auto") else "engineering-worker"
        return {"selected": _profile.role_model(fb_role), "tier": tier, "fallbacks": [], "reason": "static_profile_default (no quota_pools configured)", "ranked": []}

    if quotas is None or online_models is None:
        q_live, m_live = fetch_gateway_state(allow_network=allow_network)
        quotas = q_live if quotas is None else quotas
        online_models = m_live if online_models is None else online_models
    cd = cooldowns if cooldowns is not None else load_cooldowns()
    provs = summarize_providers(quotas, cooldowns=cd, now=now, snapshots=snapshots)["providers"]
    excl = {str(e).strip().lower() for e in exclude if str(e).strip()}
    eligible: list[tuple[int, str]] = []
    seen: set[str] = set()
    for idx, model in enumerate(cands):
        target = resolve_latest_in_family(model, online_models)
        if _excluded_model(model, excl) or _excluded_model(target, excl) or target.lower() in seen:
            continue
        if online_models and target not in online_models and target.partition("@")[0] not in online_models:
            continue
        seen.add(target.lower())
        eligible.append((idx, target))

    ranked: list[dict[str, Any]] = []
    for idx, model in eligible:
        m_low, prov, fit_bonus = model.lower(), provider_of_model(model), max(0.0, 25.0 - 10.0 * idx)
        if m_low in cd or (prov and prov in cd):
            ranked.append({"model": model, "provider": prov, "available": False, "pace_status": "EXHAUSTED", "score": -100.0, "summary": "429 cooldown", "order": idx})
        elif prov in provs:
            pi = provs[prov]
            eff_sc = round(float(pi["score"]) + fit_bonus, 2) if pi["available"] else float(pi["score"])
            ranked.append({
                "model": model, "provider": prov, "available": bool(pi["available"]),
                "pace_status": pi["pace_status"], "score": eff_sc, "summary": pi["summary"], "order": idx,
            })
        else:
            ranked.append({
                "model": model, "provider": prov, "available": True, "pace_status": "BALANCED",
                "score": round(40.0 + fit_bonus, 2), "summary": "unmetered/unknown", "order": idx,
            })

    avail = sorted((r for r in ranked if r["available"]), key=lambda r: (-r["score"], r["order"]))
    if avail:
        c = avail[0]
        return {
            "selected": c["model"], "tier": tier, "fallbacks": [r["model"] for r in avail[1:]],
            "reason": f"{c['provider'] or 'gateway'} [{c['pace_status']}] ({c['summary']}, score={c['score']})", "ranked": ranked,
        }
    return {
        "selected": (eligible[0][1] if eligible else ""), "tier": tier,
        "fallbacks": [m for _, m in eligible[1:]], "reason": "all_candidates_exhausted_or_cooled", "ranked": ranked,
    }


def _atomic_write_profile(path: Path, payload: str) -> None:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or _fs.stat_is_reparse_or_link(info, path) or int(info.st_nlink) > 1:
        raise OSError("unsafe profile target")
    _fs.atomic_write_text(path, payload, encoding="utf-8", newline="\n", fsync=True)


def _is_alias_token(token: str) -> bool:
    return _workspace.is_alias_token(token, _profile.ROLE_ALIASES)


def sync_profile_models(*, apply: bool = False, online_models: set[str] | None = None) -> dict[str, Any]:
    res: dict[str, Any] = {"ok": False, "applied": False, "changed": 0, "writes": 0, "changes": []}
    if online_models is None:
        raw = _http_get_json(f"{_gateway_base()}/v1/models", timeout=2.5)
        rows = raw.get("data") if isinstance(raw, dict) else None
        online_models = {str(i["id"]).strip() for i in (rows or []) if isinstance(i, dict) and i.get("id")}
    online = {str(m).strip() for m in online_models if str(m).strip()}
    path = _profile.resolve_profile_path() if online else None
    if not online or path is None:
        return res
    profile = _fs.read_json_safe(path)
    if not isinstance(profile, dict):
        return res
    res["ok"], changes, updated = True, [], dict(profile)
    if isinstance(profile.get("models"), dict):
        nm = dict(profile["models"])
        for k, v in nm.items():
            if isinstance(v, str) and v.strip() and not _is_alias_token(str(k)) and not _is_alias_token(v):
                if (t := resolve_latest_in_family(v, online)) != v:
                    changes.append({"alias": k, "from": v, "to": t})
                    nm[k] = t
        updated["models"] = nm
    if isinstance(profile.get("quota_pools"), dict):
        np = dict(profile["quota_pools"])
        for tier, items in np.items():
            if isinstance(items, list):
                ni = list(items)
                for idx, v in enumerate(ni):
                    if isinstance(v, str) and v.strip() and not _is_alias_token(v) and (t := resolve_latest_in_family(v, online)) != v:
                        changes.append({"pool": tier, "index": idx, "from": v, "to": t})
                        ni[idx] = t
                np[tier] = ni
        updated["quota_pools"] = np
    res["changed"], res["changes"] = len(changes), changes
    if not apply or not changes:
        return res
    try:
        _atomic_write_profile(path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    except OSError as exc:
        res["ok"], res["error"] = False, str(exc)
        return res
    if hasattr(_profile, "_load_cached"):
        _profile._load_cached.cache_clear()
    res.update(applied=True, writes=1)
    return res


def build_quota_report(
    *, refresh: bool = False, allow_network: bool = True, use_history: bool = False, include_agy: bool = False,
    profile: dict[str, Any] | None = None, quotas: list[dict[str, Any]] | None = None,
    online_models: set[str] | None = None, cooldowns: dict[str, dict[str, Any]] | None = None,
    now: dt.datetime | None = None, snapshots: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prof = profile if profile is not None else _profile.load_profile()
    if quotas is None or online_models is None:
        q_live, m_live = fetch_gateway_state(refresh=refresh, allow_network=allow_network, include_agy=include_agy)
        quotas = q_live if quotas is None else quotas
        online_models = m_live if online_models is None else online_models
    cd = cooldowns if cooldowns is not None else load_cooldowns()
    snaps = snapshots if snapshots is not None else load_quota_snapshots(now_ts=now.timestamp() if now else None)
    if use_history and allow_network:
        if hist := fetch_magpie_history_snapshots([str(e.get("provider") or "") for e in quotas if isinstance(e, dict)]):
            snaps = sorted([*hist, *snaps], key=lambda s: float(s.get("ts", 0.0)))[-SNAPSHOT_MAX_LINES:]

    summary = summarize_providers(quotas, cooldowns=cd, now=now, snapshots=snaps)
    picks: dict[str, dict[str, Any]] = {}
    for tier in ("coding", "review", "research", "fast", "math"):
        if _pool_candidates(tier, prof):
            sel = select_model(f"auto:{tier}", profile=prof, quotas=quotas, online_models=online_models, cooldowns=cd, now=now, snapshots=snaps, allow_network=False)
            picks[tier] = {"model": sel["selected"], "fallbacks": sel["fallbacks"][:3], "reason": sel["reason"]}
    pkeys = ("available", "pace_status", "pace_ratio", "projected_waste_pct", "recent_pct_per_hour", "summary", "cooled_down", "accounts")
    return {
        "mode": routing_mode(prof), "gateway_online": bool(quotas or online_models), "online_model_count": len(online_models),
        "conserve_alerts": summary["conserve_alerts"], "surplus_pools": summary["surplus_pools"],
        "idle_high_quota_accounts": summary["idle_high_quota_accounts"], "expiring_soon": summary["expiring_soon"],
        "active_cooldowns": sorted(cd.keys()), "recommended": picks,
        "providers": {p: {k: v[k] for k in pkeys} for p, v in summary["providers"].items()},
        "swarm_policy": "Advisory by default (keep quality-floor static models + automatic 429 failover); opt into --model auto:<tier> for surplus absorption.",
    }


def brief_quota_lines(
    profile: dict[str, Any] | None = None, *, quotas: list[dict[str, Any]] | None = None,
    online_models: set[str] | None = None, cooldowns: dict[str, dict[str, Any]] | None = None,
    now: dt.datetime | None = None, snapshots: list[dict[str, Any]] | None = None,
) -> list[str]:
    prof = profile if profile is not None else _profile.load_profile()
    if not isinstance(prof.get("quota_pools"), dict) or not prof["quota_pools"]:
        return []
    rep = build_quota_report(
        refresh=False, allow_network=(quotas is None), profile=prof, quotas=quotas,
        online_models=online_models, cooldowns=cooldowns, now=now, snapshots=snapshots,
    )
    if not rep["gateway_online"]:
        return []
    segments: list[str] = []
    healthy = {p for p, info in (rep.get("providers") or {}).items() if info.get("available") and info.get("pace_status") != "CONSERVE"}
    conserve = [a for a in rep["conserve_alerts"] if not (a["provider"] in healthy and "free" in str(a.get("plan") or "").lower())]
    if conserve:
        segments.append("过速告警 " + ", ".join(f"{a['provider']}[{a['plan']}](<{min(90, max(10, ((int(a.get('remaining_pct', 0)) // 10) + 1) * 10))}%)" for a in conserve[:2]))
    if rep["surplus_pools"]:
        tags = [f"{s['provider']}({'余额临期' if s.get('daily_target') else ('临期高余' if (s.get('projected_waste_pct') or 0) >= 30 else '满额')})" for s in rep["surplus_pools"][:2]]
        segments.append("富裕待消纳 " + ", ".join(tags))
    if rep["idle_high_quota_accounts"]:
        i0 = rep["idle_high_quota_accounts"][0]
        segments.append(f"闲置 {i0['provider']}[{i0['plan']}]")
    if rep["active_cooldowns"]:
        segments.append("429冷却 " + ",".join(rep["active_cooldowns"][:2]))
    if rep["mode"] == "advisory":
        return [f"- 配额[建议模式·429降级]：{'｜'.join(segments)}"] if segments else []
    parts = [f"{t}->{info['model']}" for t, info in rep["recommended"].items() if t in ("coding", "review", "fast")]
    return [f"- 配额路由[自动]：{' | '.join(parts)}" + (("｜" + "｜".join(segments)) if segments else "")] if (parts or segments) else []


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _clean_text(s: str) -> str:
    return _EMAIL_RE.sub("", str(s or "")).strip()


def _format_reset_zh(ts: str, now_utc: dt.datetime) -> str:
    target = _parse_iso(ts)
    if target is None:
        return ""
    sec = (target - now_utc).total_seconds()
    if sec <= 0:
        return "即将重置"
    return f"{max(1, int(sec // 60))} 分钟后重置" if sec < 3600 else (f"{sec / 3600:.1f} 小时后重置" if sec < 86400 else f"{sec / 86400:.1f} 天后重置")


def _pick_primary_window(wins: list[dict[str, Any]]) -> dict[str, Any]:
    if not wins:
        return {}
    for pref in ("total", "7 day", "week", "month"):
        for w in wins:
            if pref in str(w.get("name") or "").lower():
                return w
    return wins[-1] if len(wins) > 1 else wins[0]


def _format_balance_zh(raw: str) -> str:
    s = _clean_text(raw)
    if m := re.fullmatch(r"([\d,.]+)\s*credits?", s, re.I):
        with contextlib.suppress(ValueError):
            return f"{float(m.group(1).replace(',', '')):,.0f} 积分"
    return s


def format_ai_quota(accounts_raw: list[dict[str, Any]], report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalize live quota accounts + pacing report into privacy-safe Chinese display rows for Research Hub."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    rep = report if isinstance(report, dict) else {}
    alert_keys = {(str(a.get("provider") or "").lower(), str(a.get("plan") or "").lower()): a for a in (rep.get("conserve_alerts") or []) if isinstance(a, dict)}
    surplus_keys: dict[tuple[str, str], dict[str, Any]] = {}
    surplus_by_prov: dict[str, dict[str, Any]] = {}
    for sp in (s for s in (rep.get("surplus_pools") or []) if isinstance(s, dict)):
        p = str(sp.get("provider") or "").lower()
        surplus_keys[(p, str(sp.get("plan") or "").lower())] = sp
        surplus_by_prov.setdefault(p, sp)

    rows: list[dict[str, Any]] = []
    for acc in (a for a in (accounts_raw or []) if isinstance(a, dict)):
        prov, plan, kind = str(acc.get("provider") or "").lower(), str(acc.get("plan") or "").strip(), str(acc.get("kind") or "subscription").lower()
        pname = _PROVIDER_ZH.get(prov, str(acc.get("name") or prov or "模型"))
        label = f"{pname} · {plan}" if plan and plan.lower() != pname.lower() else pname
        wins = [w for w in (acc.get("windows") or []) if isinstance(w, dict) and not w.get("text")]
        pwin = _pick_primary_window(wins)
        rem, used = _to_float(pwin.get("remaining")), _to_float(pwin.get("used"))
        rem = max(0.0, 100.0 - used) if (rem is None and used is not None) else rem
        used = max(0.0, 100.0 - rem) if (used is None and rem is not None) else used
        if rem is None and kind == "balance":
            rem = extract_balance_remaining_pct(acc)
            used = round(100.0 - rem, 1) if rem is not None else None
        reset_zh, bal = _format_reset_zh(str(pwin.get("resetsAt") or ""), now_utc), _format_balance_zh(str(acc.get("balance") or ""))
        key = (prov, plan.lower())
        al, sp = alert_keys.get(key), (surplus_keys.get(key) or (surplus_by_prov.get(prov) if not plan else None))
        if al:
            pace_zh, tone = "过速告警", "err"
            eta, pace_r = _to_float(al.get("eta_empty_days")), _to_float(al.get("pace_ratio"))
            detail = (f"消耗速率 {pace_r:.1f}x" if pace_r is not None else "消耗过速") + (f" · 预计 {eta:.1f} 天耗尽" if eta else "") + (f" · {reset_zh}" if reset_zh else "")
        elif rem is not None and rem <= 5.0:
            pace_zh, tone, detail = "即将耗尽", "err", (reset_zh or "剩余不足 5%")
        elif sp:
            pace_zh, tone = "充裕待消纳", "ok"
            daily, days_exp, waste = sp.get("daily_target"), _to_float(sp.get("days_to_reset")), _to_float(sp.get("projected_waste_pct"))
            if daily:
                detail = f"日均可用 {re.sub(r'/d$', '', str(daily).strip())}" + (f" · 约 {days_exp:.0f} 天到期" if days_exp else "")
            elif waste and waste >= 20:
                detail = f"{reset_zh} · 预计余量 {waste:.0f}%" if reset_zh else f"预计余量 {waste:.0f}%"
            else:
                detail = reset_zh or "额度充裕"
        else:
            pst = str(((rep.get("providers") or {}).get(prov) or {}).get("pace_status") or "").upper()
            pace_zh, tone = _PACE_ZH.get(pst, ("正常使用", "info"))
            detail = reset_zh or bal or "状态正常"
        rows.append({
            "label": label, "provider": prov, "plan": plan, "kind": kind,
            "remaining_pct": round(rem, 1) if rem is not None else None,
            "used_pct": round(used, 1) if used is not None else None,
            "balance": bal, "reset_zh": reset_zh, "pace_zh": pace_zh, "tone": tone, "detail_zh": detail,
        })
    if not rows and isinstance(rep.get("providers"), dict):
        for prov, info in rep["providers"].items():
            if isinstance(info, dict):
                pace_zh, tone = _PACE_ZH.get(str(info.get("pace_status") or "").upper(), ("正常", "info"))
                rows.append({
                    "label": _PROVIDER_ZH.get(prov.lower(), prov), "provider": prov, "plan": "", "kind": "summary",
                    "remaining_pct": None, "used_pct": None, "balance": "", "reset_zh": "",
                    "pace_zh": pace_zh, "tone": tone, "detail_zh": _clean_text(str(info.get("summary") or "")),
                })
    rows.sort(key=lambda r: (0 if r["tone"] == "err" else (1 if r["tone"] == "warn" else 2), r["remaining_pct"] if r["remaining_pct"] is not None else 999))
    return {
        "online": bool(rep.get("gateway_online") or rows), "model_count": int(rep.get("online_model_count") or 0),
        "alert_count": sum(1 for r in rows if r["tone"] == "err"),
        "surplus_count": sum(1 for r in rows if r["tone"] == "ok"), "accounts": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tier", choices=("coding", "review", "research", "fast", "math"), default=None)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--include-agy", action="store_true")
    ap.add_argument("--clear-cooldowns", action="store_true")
    ap.add_argument("--sync-models", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true")
    args = ap.parse_args(argv)
    if args.apply and not args.sync_models:
        ap.error("--apply requires --sync-models")
    if args.sync_models:
        report = sync_profile_models(apply=args.apply)
        msg = f"sync_models ok={report['ok']} changed={report['changed']} applied={report['applied']} writes={report['writes']}"
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.as_json else msg)
        return 0 if report["ok"] else 1
    if args.clear_cooldowns:
        clear_cooldowns()
    if args.tier:
        q, m = fetch_gateway_state(refresh=args.refresh, allow_network=True, include_agy=args.include_agy)
        sel = select_model(f"auto:{args.tier}", quotas=q, online_models=m, allow_network=False)
        print(json.dumps(sel, ensure_ascii=False, indent=2) if args.as_json else f"{sel['tier']} -> {sel['selected']}  ({sel['reason']})")
        return 0
    rep = build_quota_report(refresh=args.refresh, allow_network=True, use_history=args.history, include_agy=args.include_agy)
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"RDS QUOTA OBSERVER :: mode={rep['mode']} gateway_online={rep['gateway_online']} models={rep['online_model_count']}")
        for prov, info in rep["providers"].items():
            print(f"  [{info['pace_status']:9s}] {prov:12s} {info['summary']} (accts={info['accounts']})")
        for tier, info in rep["recommended"].items():
            print(f"  opt-in {tier:6s} -> {info['model']}  ({info['reason']})")
    return 0


# Wire quota callbacks into rds.kernel.profile without introducing a reverse kernel -> compute import
_profile.register_quota_hooks(select_model_fn=select_model, fetch_gateway_fn=fetch_gateway_state)


if __name__ == "__main__":
    raise SystemExit(main())
