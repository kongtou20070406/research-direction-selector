"""Quota cooldown store, snapshot history, and Magpie gateway cache extracted from `quota_router.py`."""

from __future__ import annotations

import concurrent.futures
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

import rds_compute_leases  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402

DEFAULT_GATEWAY = "http://127.0.0.1:3425"
CACHE_TTL_SEC = 60.0
DEFAULT_COOLDOWN_SEC = 600.0
SNAPSHOT_RETENTION_SEC = 48.0 * 3600.0
SNAPSHOT_MIN_INTERVAL_SEC = 60.0
SNAPSHOT_MAX_LINES = 500
RECENT_WINDOW_MAX_SEC = 6.0 * 3600.0
RECENT_WINDOW_MIN_SEC = 300.0

_NUM_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)")
_CURR_RE = re.compile(r"([¥$€£])")
_USED_PCT_RE = re.compile(r"(?:已用|used|占比|usage)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.I)
_REM_PCT_RE = re.compile(r"(?:剩余|remaining|left)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.I)


def _cache_dir() -> Path:
    custom = os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip()
    return Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds")


def _quota_cache_path() -> Path:
    return _cache_dir() / "quota_cache.json"


def _cooldown_path() -> Path:
    return _cache_dir() / "quota_cooldowns.json"


def _snapshot_path() -> Path:
    return _cache_dir() / "quota_snapshots.jsonl"


def _gateway_base() -> str:
    return (
        os.environ.get("RDS_MAGPIE_URL", "").strip()
        or rds_profile.profile_str("magpie_gateway", DEFAULT_GATEWAY).strip()
        or DEFAULT_GATEWAY
    ).rstrip("/")


def provider_of_model(model: str) -> str:
    """Infer provider id from `<provider>/<model>` or bare model prefix."""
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
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _parse_balance_num(text: str | None) -> float:
    m = _NUM_RE.search(str(text).replace(",", "")) if text else None
    return float(m.group(1)) if m else 0.0


def _currency_symbol(text: str | None) -> str:
    m = _CURR_RE.search(str(text or ""))
    return m.group(1) if m else ""


def _is_short_burst(w: dict[str, Any]) -> bool:
    return any(tok in str(w.get("name") or "").lower() for tok in ("hour", "min", "5h", "1h"))


def _pick_binding_window(windows: list[dict[str, Any]]) -> dict[str, Any]:
    """Select the effective window (additive credit pools use total/max; nested rate limits use min)."""
    names = [str(w.get("name") or "").lower() for w in windows]
    for w, nm in zip(windows, names):
        if "total" in nm and not _is_short_burst(w):
            return w
    if len(windows) >= 2 and all("credit" in nm for nm in names) and any("extra" in nm for nm in names):
        return max(windows, key=lambda w: 100.0 if w.get("unlimited") else float(w.get("remaining", 0.0)))
    primary = [w for w in windows if not w.get("aside")] or windows
    return min(
        primary,
        key=lambda w: (100.0 if w.get("unlimited") else float(w.get("remaining", 0.0)), 1 if _is_short_burst(w) else 0),
    )


def _account_key(entry: dict[str, Any], window_name: str = "") -> str:
    prov = str(entry.get("provider") or "").strip().lower()
    ident = str(entry.get("user") or entry.get("plan") or "default").strip().lower()
    wname = (window_name or "").strip().lower()
    return f"{prov}|{ident}|{wname}" if wname else f"{prov}|{ident}"


def load_cooldowns(now_ts: float | None = None) -> dict[str, dict[str, Any]]:
    now = time.time() if now_ts is None else now_ts
    data = rds_fs_util.read_json_safe(_cooldown_path())
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if not isinstance(v, dict):
            continue
        try:
            until = float(v.get("until", 0.0))
        except (TypeError, ValueError):
            continue
        if until > now:
            out[k] = v
    return out


def record_rate_limit(
    model_or_provider: str,
    *,
    ttl_sec: float = DEFAULT_COOLDOWN_SEC,
    reason: str = "429",
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Record a model+provider cooldown under cross-process lock + atomic replace."""
    now = time.time() if now_ts is None else now_ts
    entry = {"until": now + max(30.0, float(ttl_sec)), "reason": str(reason)[:160], "recorded_at": now}
    keys = [k for k in (model_or_provider.strip().lower(), provider_of_model(model_or_provider)) if k]
    p = _cooldown_path()
    try:
        with rds_compute_leases._compute_lock(p, timeout_sec=5.0):
            cur = load_cooldowns(now_ts=now)
            for k in keys:
                cur[k] = entry
            rds_fs_util.atomic_write_json(p, cur, indent=2)
            return cur
    except (OSError, TimeoutError):
        cur = load_cooldowns(now_ts=now)
        for k in keys:
            cur[k] = entry
        return cur


def clear_cooldowns() -> None:
    try:
        _cooldown_path().unlink(missing_ok=True)
    except OSError:
        pass


def load_quota_snapshots(
    *,
    now_ts: float | None = None,
    max_age_sec: float = SNAPSHOT_RETENTION_SEC,
) -> list[dict[str, Any]]:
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
    """Append one compact snapshot line atomically for rolling short-term burn velocity tracking."""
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
        if not wins:
            continue
        b = _pick_binding_window(wins)
        rem = 100.0 if b.get("unlimited") else float(b.get("remaining", 0.0))
        accounts[_account_key(entry, str(b.get("name") or ""))] = {
            "rem": round(rem, 3),
            "resetsAt": b.get("resetsAt") or b.get("runsOutAt"),
        }
    if not accounts:
        return
    kept = [*existing, {"ts": round(now, 1), "accounts": accounts}][-SNAPSHOT_MAX_LINES:]
    try:
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in kept) + "\n"
        rds_fs_util.atomic_write_text(_snapshot_path(), payload, encoding="utf-8", newline="\n")
    except OSError:
        pass


def fetch_magpie_history_snapshots(providers: list[str], *, days: int = 7) -> list[dict[str, Any]]:
    """Optionally query `magpie quota history <provider> --json` in parallel and normalize to snapshots."""
    if not shutil.which("magpie"):
        return []
    uniq = sorted({p.strip().lower() for p in providers if p and p.strip()})
    if not uniq:
        return []

    def _one(prov: str) -> list[dict[str, Any]]:
        try:
            proc = subprocess.run(
                ["magpie", "quota", "history", prov, "--json", "--days", str(max(1, int(days)))],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
            )
            idx = proc.stdout.find("[") if proc.returncode == 0 else -1
            raw = json.loads(proc.stdout[idx:]) if idx >= 0 else None
            return raw if isinstance(raw, list) else []
        except (OSError, ValueError, subprocess.SubprocessError):
            return []

    by_ts: dict[int, dict[str, dict[str, Any]]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(uniq))) as ex:
        for raw in ex.map(_one, uniq):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                for line in item.get("lines") or []:
                    if not isinstance(line, dict):
                        continue
                    key = _account_key(item, str(line.get("name") or ""))
                    for pt in line.get("points") or []:
                        at_dt = _parse_iso(pt.get("at")) if isinstance(pt, dict) else None
                        if at_dt is not None and pt.get("left") is not None:
                            by_ts.setdefault(int(at_dt.timestamp()), {})[key] = {
                                "rem": float(pt["left"]),
                                "resetsAt": pt.get("resetsAt"),
                            }
    return [{"ts": float(ts), "accounts": accs} for ts, accs in sorted(by_ts.items())][-SNAPSHOT_MAX_LINES:]


def compute_recent_velocity(
    acct_key: str,
    cur_rem: float,
    cur_reset: str | None,
    *,
    now_ts: float,
    snapshots: list[dict[str, Any]] | None,
) -> tuple[float | None, float | None]:
    """Return `(recent_pct_per_hour, recent_eta_hours)` from snapshots 5 min to 6 hours prior."""
    if not snapshots:
        return None, None
    cur_reset_dt = _parse_iso(cur_reset)
    lo, hi = now_ts - RECENT_WINDOW_MAX_SEC, now_ts - RECENT_WINDOW_MIN_SEC
    baseline: tuple[float, float] | None = None
    for snap in snapshots:
        ts = float(snap.get("ts", 0.0))
        accs = snap.get("accounts")
        if ts < lo or ts > hi or not isinstance(accs, dict) or acct_key not in accs:
            continue
        rec = accs[acct_key]
        if not isinstance(rec, dict) or "rem" not in rec:
            continue
        prev_reset_dt = _parse_iso(rec.get("resetsAt"))
        if cur_reset_dt and prev_reset_dt and abs((cur_reset_dt - prev_reset_dt).total_seconds()) > 120.0:
            continue
        if baseline is None or ts < baseline[0]:
            baseline = (ts, float(rec["rem"]))
    if baseline is None:
        return None, None
    dt_h = (now_ts - baseline[0]) / 3600.0
    delta = baseline[1] - cur_rem
    if dt_h <= 0.0 or delta <= 0.0:
        return 0.0, None
    rate = round(delta / dt_h, 2)
    return rate, (round(cur_rem / rate, 1) if rate >= 0.05 else None)


def extract_balance_remaining_pct(entry: dict[str, Any]) -> float | None:
    """Extract remaining percentage (0..100) for any balance-based provider from `balanceParts` or `balance` text."""
    for part in (entry.get("balanceParts") or []):
        if not isinstance(part, dict) or part.get("percent") is None:
            continue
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
    """Fast 0-process fallback reading live Magpie daemon's ~/.config/magpie/quotas.json."""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_QUOTA_LIVE_IN_TEST"):
        return None
    raw = rds_fs_util.read_json_safe(Path.home() / ".config" / "magpie" / "quotas.json")
    if not isinstance(raw, dict):
        return None
    now = dt.datetime.now(dt.timezone.utc)
    out: list[dict[str, Any]] = []
    for rec in raw.values():
        if not isinstance(rec, dict) or not isinstance(rec.get("quota"), dict):
            continue
        at_dt = _parse_iso(rec.get("at") or rec["quota"].get("readAt"))
        if at_dt is None or (now - at_dt).total_seconds() > max_age_sec:
            continue
        q = dict(rec["quota"])
        if not q.get("kind"):
            q["kind"] = "balance" if (not q.get("windows") and q.get("balance")) else "subscription"
        out.append(q)
    return out or None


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
            if isinstance(raw.get(key), list):
                return [x for x in raw[key] if isinstance(x, dict)]
    return None


def fetch_gateway_state(
    *,
    refresh: bool = False,
    allow_network: bool = True,
    timeout: float = 2.5,
    fresh_only: bool = False,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Return `(quota_entries, online_model_ids)` from cache or local Magpie gateway."""
    if (
        "PYTEST_CURRENT_TEST" in os.environ
        and not os.environ.get("RDS_QUOTA_LIVE_IN_TEST")
        and (allow_network or not os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip())
    ):
        return [], set()
    cache_p, now = _quota_cache_path(), time.time()
    stale_q: list[dict[str, Any]] = []
    stale_m: set[str] = set()
    cached = rds_fs_util.read_json_safe(cache_p)
    if isinstance(cached, dict):
        q = _unwrap_quota_payload(cached.get("quotas"))
        m = cached.get("models")
        if q is not None and isinstance(m, list):
            stale_q, stale_m = q, set(str(x) for x in m)
            if not refresh and (now - float(cached.get("ts", 0.0))) <= CACHE_TTL_SEC:
                return stale_q, stale_m
    if not allow_network:
        return ([], set()) if fresh_only else (stale_q, stale_m)

    base = _gateway_base()
    quotas = _unwrap_quota_payload(_http_get_json(f"{base}/v1/magpie/quotas", timeout=timeout))
    if quotas is None:
        quotas = _read_magpie_quotas_file()
    if quotas is None and refresh and shutil.which("magpie"):
        try:
            proc = subprocess.run(
                ["magpie", "quota", "--json"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=12, check=False,
            )
            idx = proc.stdout.find("[") if proc.returncode == 0 else -1
            if idx >= 0:
                quotas = _unwrap_quota_payload(json.loads(proc.stdout[idx:]))
        except (OSError, ValueError, subprocess.SubprocessError):
            quotas = None
    models_raw = _http_get_json(f"{base}/v1/models", timeout=timeout)
    online = (
        [str(i["id"]) for i in (models_raw.get("data") or []) if isinstance(i, dict) and i.get("id")]
        if isinstance(models_raw, dict)
        else []
    )
    if quotas is None:
        return stale_q, set(online) if online else stale_m
    try:
        rds_fs_util.atomic_write_json(cache_p, {"ts": now, "quotas": quotas, "models": online}, indent=None)
    except OSError:
        pass
    record_quota_snapshot(quotas, now_ts=now)
    return quotas, set(online)
