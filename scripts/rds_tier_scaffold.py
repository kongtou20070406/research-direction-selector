"""Model-tier asymmetric scaffolding, Usage Meter, self-pruning TranscriptStore, and Freehand driver helpers (0-token, stdlib-only).

Implements capability-tiered runtime scaffolding motivated by empirical scaffolding benchmarks (arXiv:2612.02442):
- `frontier` models receive a thin descriptive contract (~160 words), hard kernel verifiers, Usage Meter, and self-editable `transcript.json`.
- `worker` models retain structured POSIX, scope, context, and verification guardrails.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402

LONG_CONTEXT_ABOVE = 272_000
MAX_TRANSCRIPT_BYTES = 512_000
MAX_TRANSCRIPT_ITEMS = 200
MAX_ITEM_CONTENT_CHARS = 120_000
VALID_TRANSCRIPT_ROLES = frozenset({"system", "user", "assistant", "tool", "meter"})

_WORKER_DENY_RE = re.compile(
    r"(?:^|[-_\s(])(?:mini|nano|lite|flash|haiku|sonnet|sol|step[-_]?5|small|fast|cheap|distill)[0-9.]*(?:$|[-_\s):@])",
    re.I,
)
_FRONTIER_ALLOW_RE = re.compile(
    r"(?:"
    r"(?:^|[-_\s(])(?:astra|opus|neon|carbon)[0-9.]*(?:$|[-_\s):@])"
    r"|^(?:o3|o4)(?:-pro)?(?:$|[-_@0-9])"
    r"|^gpt-[56](?:\.\d+)?-pro(?:$|[-_@0-9])"
    r")",
    re.I,
)
_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_FREEHAND_AUTH_KEYS = ("api_key", "apiKey", "token", "access_token", "accessToken", "provider", "endpoint", "base_url", "baseUrl")

# Calibrated USD rates per 1M tokens: (input_per_1m, cached_input_per_1m, output_per_1m, long_in_mult, long_out_mult)
_BUILTIN_PRICING_PER_1M: tuple[tuple[re.Pattern[str], str, tuple[float, float, float, float, float]], ...] = (
    (re.compile(r"(?:^|/)(?:stepthesis/)?step-5\b|^free/", re.I), "free", (0.0, 0.0, 0.0, 1.0, 1.0)),
    (re.compile(r"gpt-6(?:\.\d+)?-astra\b", re.I), "standard", (2.50, 0.25, 15.00, 2.0, 1.5)),
    (re.compile(r"gpt-6(?:\.\d+)?-sol\b", re.I), "standard", (0.80, 0.08, 4.00, 2.0, 1.5)),
    (re.compile(r"(?:^|/)(?:o3|o4)-mini\b", re.I), "standard", (1.10, 0.275, 4.40, 2.0, 1.5)),
    (re.compile(r"(?:^|/)o3-pro\b", re.I), "standard", (20.00, 5.00, 80.00, 1.0, 1.0)),
    (re.compile(r"(?:^|/)(?:o3|o4(?:-pro)?)(?:$|[-_@0-9])", re.I), "standard", (2.00, 0.50, 8.00, 2.0, 1.5)),
    (re.compile(r"(?:^|/)gpt-[56](?:\.\d+)?-pro\b", re.I), "standard", (15.00, 3.75, 60.00, 2.0, 1.5)),
    (re.compile(r"claude[-_a-z0-9.]*opus", re.I), "standard", (15.00, 1.50, 75.00, 2.0, 1.5)),
    (re.compile(r"claude[-_a-z0-9.]*sonnet", re.I), "standard", (3.00, 0.30, 15.00, 2.0, 1.5)),
    (re.compile(r"claude[-_a-z0-9.]*haiku", re.I), "standard", (0.80, 0.08, 4.00, 1.0, 1.0)),
    (re.compile(r"(?:gemini[-_a-z0-9.\s(]*)?(?:neon|carbon)\b|gemini-[234](?:\.\d+)?-pro", re.I), "standard", (1.25, 0.31, 10.00, 2.0, 1.5)),
    (re.compile(r"gemini[-_a-z0-9.]*flash", re.I), "standard", (0.15, 0.0375, 0.60, 2.0, 1.5)),
    (re.compile(r"deepseek[-_a-z0-9.]*flash", re.I), "standard", (0.14, 0.014, 0.28, 1.0, 1.0)),
    (re.compile(r"deepseek", re.I), "standard", (0.27, 0.07, 1.10, 1.0, 1.0)),
)


def _safe_segment(raw: str, fallback: str = "item", *, case_distinct: bool = False) -> str:
    s = (raw or "").strip()
    cleaned = _SAFE_TOKEN_RE.sub("_", s).strip("._-")[:40] or fallback
    if case_distinct and s:
        digest = hashlib.sha256(s.encode("utf-8")).hexdigest()[:8]
        return f"{cleaned.lower()}_{digest}"
    return cleaned


def _bare_model_tail(model: str) -> str:
    s = (model or "").strip().lower()
    tail = s.split("/")[-1] if "/" in s else s
    return tail.split(":")[0].split("@")[0].strip()


def resolve_effective_model_id(model: str, *, profile: dict[str, Any] | None = None) -> str:
    raw = (model or "").strip()
    if not raw or raw.lower() == "auto":
        return ""
    if profile is not None and isinstance(profile, dict):
        target = raw
        env_key = "RDS_MODEL_" + "".join(c if c.isalnum() else "_" for c in target.upper())
        if env_val := os.environ.get(env_key, "").strip():
            return env_val
        models_map = profile.get("models")
        if isinstance(models_map, dict):
            for _ in range(2):
                mapped = models_map.get(target)
                if isinstance(mapped, str) and mapped.strip() and mapped.strip() != target:
                    target = mapped.strip()
                else:
                    break
        return "" if rds_profile.is_unmapped_role(target) else target
    resolved = rds_profile.role_model(raw)
    return "" if rds_profile.is_unmapped_role(resolved) else resolved.strip()


def classify_model_tier(model: str, *, profile: dict[str, Any] | None = None) -> str:
    """Classify a model or role alias into `'frontier'` or `'worker'` scaffolding tier."""
    concrete = resolve_effective_model_id(model, profile=profile) or (model or "").strip()
    if not concrete or concrete.lower() == "auto":
        return "worker"
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    low = concrete.lower()
    tail = _bare_model_tail(concrete)
    raw_low = (model or "").strip().lower()

    overrides = prof.get("model_tiers") if isinstance(prof, dict) else None
    if isinstance(overrides, dict):
        for key, val in overrides.items():
            k_low = str(key).strip().lower()
            v_low = str(val).strip().lower()
            if v_low in ("frontier", "worker") and k_low in (low, tail, raw_low, _bare_model_tail(raw_low)):
                return v_low

    if _WORKER_DENY_RE.search(tail):
        return "worker"
    if _FRONTIER_ALLOW_RE.search(tail):
        return "frontier"
    return "worker"


def build_asymmetric_policy(
    model: str, *, sandbox: str = "read-only", write_enabled: bool = False, verify_cmd: str = "",
    pytest_targets: list[str] | None = None, protect: list[str] | None = None, allow: list[str] | None = None,
    context_files: list[Any] | None = None, strict_context: bool = False, profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build tier-specific runtime scaffolding policy and non-blocking/strict guardrail advisories."""
    tier = classify_model_tier(model, profile=profile)
    is_write = bool(write_enabled or sandbox != "read-only")
    has_verifier = bool((verify_cmd or "").strip() or (pytest_targets and len(pytest_targets) > 0))
    advisories: list[str] = []
    if tier == "worker":
        if is_write and not has_verifier:
            advisories.append("WORKER_TIER_MISSING_VERIFY: pass --verify-cmd or --pytest-target (+5pp worker reliability)")
        if is_write and not allow and not protect:
            advisories.append("WORKER_TIER_UNSCOPED_WRITE: pass --allow or --protect to bound worker file edits")
        if context_files and not strict_context:
            advisories.append("WORKER_TIER_RECOMMEND_STRICT_CONTEXT: pass --strict-context for bounded worker packets")
    return {
        "tier": tier, "prompt_style": "freehand_minimal" if tier == "frontier" else "structured_guardrails",
        "inject_taste": tier != "frontier", "inject_shell_tutorials": tier != "frontier",
        "self_prune_transcript": tier == "frontier", "usage_meter_enabled": True,
        "has_kernel_verifier": has_verifier, "advisories": advisories,
    }


def empty_usage_dict() -> dict[str, int]:
    return {
        "input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "exclusive_cached_tokens": 0,
        "peak_context_tokens": 0, "long_uncached_tokens": 0, "long_cached_tokens": 0, "long_output_tokens": 0, "total_tokens": 0,
    }


def merge_stream_usage(acc: dict[str, int], raw: Any, *, long_above: int = LONG_CONTEXT_ABOVE) -> None:
    """Accumulate per-call stream usage, tracking per-call `>272k` long-context slices and exclusive cache reads."""
    if not isinstance(raw, dict):
        return

    def _iz(v: Any) -> int:
        try:
            return max(0, int(v))
        except (TypeError, ValueError, OverflowError):
            return 0

    inp = _iz(raw.get("input_tokens") if "input_tokens" in raw else raw.get("input"))
    out = _iz(raw.get("output_tokens") if "output_tokens" in raw else raw.get("output"))
    is_excl = ("cache_read_input_tokens" in raw) or ("cacheRead" in raw)
    if is_excl:
        c_read = _iz(raw.get("cache_read_input_tokens") or raw.get("cacheRead"))
        c_write = _iz(raw.get("cache_creation_input_tokens") or raw.get("cacheWrite"))
        cached = c_read
        excl_add = c_read + c_write
        uncached_call = inp + c_write
        step_ctx = uncached_call + cached
    else:
        cached = min(inp, _iz(raw.get("cached_input_tokens") or raw.get("cached"))) if inp > 0 else _iz(raw.get("cached_input_tokens") or raw.get("cached"))
        excl_add = 0
        uncached_call = max(0, inp - cached)
        step_ctx = max(inp, cached)
    tot = _iz(raw.get("total_tokens") or raw.get("totalTokens") or raw.get("total")) or (inp + out)
    acc["input_tokens"] = _iz(acc.get("input_tokens")) + inp
    acc["output_tokens"] = _iz(acc.get("output_tokens")) + out
    acc["cached_input_tokens"] = _iz(acc.get("cached_input_tokens")) + cached
    acc["exclusive_cached_tokens"] = _iz(acc.get("exclusive_cached_tokens")) + excl_add
    acc["peak_context_tokens"] = max(_iz(acc.get("peak_context_tokens")), step_ctx)
    if step_ctx > long_above:
        acc["long_uncached_tokens"] = _iz(acc.get("long_uncached_tokens")) + uncached_call
        acc["long_cached_tokens"] = _iz(acc.get("long_cached_tokens")) + cached
        acc["long_output_tokens"] = _iz(acc.get("long_output_tokens")) + out
    acc["total_tokens"] = _iz(acc.get("total_tokens")) + tot


def resolve_model_pricing(model: str, *, profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return pricing rates per 1M tokens or `known=False` (never fabricates USD figures for unknown models)."""
    concrete = resolve_effective_model_id(model, profile=profile) or (model or "").strip()
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    low = concrete.lower()
    tail = _bare_model_tail(concrete)

    custom_map = prof.get("model_pricing") if isinstance(prof, dict) else None
    if isinstance(custom_map, dict):
        for key in (concrete, low, tail):
            entry = custom_map.get(key)
            if isinstance(entry, dict) and "input_per_1m" in entry and "output_per_1m" in entry:
                inp_r = max(0.0, float(entry["input_per_1m"]))
                out_r = max(0.0, float(entry["output_per_1m"]))
                cac_r = max(0.0, float(entry.get("cached_input_per_1m", inp_r * 0.25)))
                tier_lbl = "free" if (inp_r == 0.0 and out_r == 0.0) else "custom"
                return {
                    "known": True, "pricing_tier": tier_lbl, "input_per_1m": inp_r, "cached_input_per_1m": cac_r,
                    "output_per_1m": out_r, "long_context_above": int(entry.get("long_context_above", LONG_CONTEXT_ABOVE)),
                    "long_input_mult": float(entry.get("long_input_mult", 2.0)), "long_output_mult": float(entry.get("long_output_mult", 1.5)),
                }

    for pat, tier_lbl, rates in _BUILTIN_PRICING_PER_1M:
        if pat.search(tail) or (tier_lbl == "free" and pat.search(low)):
            inp_r, cac_r, out_r, l_in, l_out = rates
            return {
                "known": True, "pricing_tier": tier_lbl, "input_per_1m": inp_r, "cached_input_per_1m": cac_r,
                "output_per_1m": out_r, "long_context_above": LONG_CONTEXT_ABOVE, "long_input_mult": l_in, "long_output_mult": l_out,
            }
    return {"known": False, "pricing_tier": "unknown", "long_context_above": LONG_CONTEXT_ABOVE}


def compute_usage_meter(
    model: str, token_usage: dict[str, Any] | None = None, *, elapsed_sec: float = 0.0, token_budget: int = 0,
    cumulative_tokens: int = 0, prev_tokens: int = 0, prev_cost_usd: float | None = 0.0, prev_has_unknown_cost: bool = False,
    precomputed_turn_cost_usd: float | None = None, precomputed_turn_cost_unknown: bool = False,
    turn: int = 1, estimated_prompt_chars: int = 0, estimated_reply_chars: int = 0, profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute per-turn & cumulative context/cache/cost/time watermark with per-call `>272k` pricing awareness."""
    tier = classify_model_tier(model, profile=profile)
    u = token_usage if isinstance(token_usage, dict) else {}
    rep_in = max(0, int(u.get("input_tokens") or 0))
    rep_out = max(0, int(u.get("output_tokens") or 0))
    excl_raw = max(
        0,
        int(u.get("exclusive_cached_tokens") or 0)
        or (int(u.get("cache_read_input_tokens") or u.get("cacheRead") or 0) + int(u.get("cache_creation_input_tokens") or u.get("cacheWrite") or 0)),
    )
    rep_tot = max(0, int(u.get("total_tokens") or (rep_in + rep_out)))
    partial_total_only = (rep_tot > 0) and (rep_in == 0) and (rep_out == 0) and (excl_raw == 0)
    reported = (rep_in > 0) or (rep_out > 0) or (rep_tot > 0) or (excl_raw > 0)

    if reported:
        base_in = rep_in if (rep_in > 0 or excl_raw > 0) else max(0, rep_tot - rep_out)
        out = rep_out
        if excl_raw > 0:
            c_read = max(0, int(u.get("cached_input_tokens") or u.get("cache_read_input_tokens") or u.get("cacheRead") or excl_raw))
            cached = min(excl_raw, c_read)
            uncached = base_in + max(0, excl_raw - cached)
            eff_in = uncached + cached
        else:
            eff_in = base_in
            cached = min(eff_in, max(0, int(u.get("cached_input_tokens") or 0)))
            uncached = max(0, eff_in - cached)
        peak_ctx = max(0, int(u.get("peak_context_tokens") or 0))
        ctx_tokens = peak_ctx if peak_ctx > 0 else eff_in
        tot = max(rep_tot, eff_in + out)
        cache_pct: float | None = (round(100.0 * cached / eff_in, 1) if eff_in > 0 else 0.0) if not partial_total_only else None
        source = "partial_total_only" if partial_total_only else "reported"
    else:
        eff_in = int(math.ceil(max(0, int(estimated_prompt_chars)) / 4.0))
        out = int(math.ceil(max(0, int(estimated_reply_chars)) / 4.0))
        cached, uncached, ctx_tokens, tot = 0, eff_in, eff_in, eff_in + out
        cache_pct = None
        source = "char_estimate" if (eff_in > 0 or out > 0) else "empty"

    pricing = resolve_model_pricing(model, profile=profile)
    long_above = int(pricing.get("long_context_above") or LONG_CONTEXT_ABOVE)
    long_ctx = ctx_tokens > long_above
    prior_paid = float(prev_cost_usd) if (isinstance(prev_cost_usd, (int, float)) and float(prev_cost_usd) > 0.0) else 0.0
    has_prior_cost = isinstance(prev_cost_usd, (int, float)) and float(prev_cost_usd) > 0.0
    turn_cost: float | None = None
    turn_unknown = bool(precomputed_turn_cost_unknown)
    if precomputed_turn_cost_usd is not None:
        turn_cost = round(max(0.0, float(precomputed_turn_cost_usd)), 6)
    elif partial_total_only:
        turn_unknown = pricing["pricing_tier"] != "free"
        turn_cost = 0.0 if pricing["pricing_tier"] == "free" else None
    elif pricing["known"]:
        if pricing["pricing_tier"] == "free":
            turn_cost = 0.0
        else:
            has_split = any(k in u for k in ("long_uncached_tokens", "long_cached_tokens", "long_output_tokens"))
            if has_split:
                l_unc = min(uncached, max(0, int(u.get("long_uncached_tokens") or 0)))
                l_cac = min(cached, max(0, int(u.get("long_cached_tokens") or 0)))
                l_out = min(out, max(0, int(u.get("long_output_tokens") or 0)))
            elif long_ctx:
                l_unc, l_cac, l_out = uncached, cached, out
            else:
                l_unc, l_cac, l_out = 0, 0, 0
            s_unc, s_cac, s_out = uncached - l_unc, cached - l_cac, out - l_out
            li_m, lo_m = float(pricing["long_input_mult"]), float(pricing["long_output_mult"])
            ip, cp, op = float(pricing["input_per_1m"]), float(pricing["cached_input_per_1m"]), float(pricing["output_per_1m"])
            raw_c = ((s_unc + l_unc * li_m) * ip + (s_cac + l_cac * li_m) * cp + (s_out + l_out * lo_m) * op) / 1_000_000.0
            turn_cost = round(raw_c, 6)
    else:
        turn_unknown = True

    has_unknown_cost = bool(prev_has_unknown_cost or turn_unknown)
    cum_cost: float | None = None
    if turn_cost is not None:
        cum_cost = round(prior_paid + turn_cost, 6)
    elif has_prior_cost:
        cum_cost = round(prior_paid, 6)

    eff_cum_tokens = max(tot, int(cumulative_tokens), max(0, int(prev_tokens)) + tot)
    b_cap = max(0, int(token_budget))
    b_rem = max(0, b_cap - eff_cum_tokens) if b_cap > 0 else None
    prune_recommended = bool(long_ctx or (b_cap > 0 and eff_cum_tokens >= int(0.65 * b_cap)) or ctx_tokens >= 160_000)
    return {
        "turn": max(1, int(turn)), "model": (model or "").strip(), "model_tier": tier, "usage_source": source,
        "context_tokens": ctx_tokens, "input_tokens": eff_in, "cached_input_tokens": cached,
        "uncached_input_tokens": uncached, "cached_share_pct": cache_pct, "output_tokens": out,
        "turn_tokens": tot, "cumulative_tokens": eff_cum_tokens, "token_budget": b_cap, "budget_remaining": b_rem,
        "long_context_above": long_above, "long_context_tier": long_ctx, "pricing_tier": pricing["pricing_tier"],
        "turn_cost_usd": turn_cost, "turn_cost_unknown": turn_unknown, "has_unknown_cost": has_unknown_cost,
        "cumulative_cost_usd": cum_cost, "cost_is_estimate": (source != "reported") and (pricing["pricing_tier"] != "free"),
        "elapsed_sec": round(max(0.0, float(elapsed_sec)), 2), "prune_recommended": prune_recommended,
    }


def format_usage_meter_line(meter: dict[str, Any]) -> str:
    """Format a single-line human/agent Usage Meter watermark without fabricating unknown prices."""
    turn = int(meter.get("turn") or 1)
    tier = str(meter.get("model_tier") or "worker")
    src = str(meter.get("usage_source") or "empty")
    ctx = int(meter.get("context_tokens") or 0)
    out = int(meter.get("output_tokens") or 0)
    cpct = meter.get("cached_share_pct")
    cache_s = f"{cpct:.1f}%" if isinstance(cpct, (int, float)) else "n/a"
    est_tag = "~" if src == "char_estimate" else ""

    cum = int(meter.get("cumulative_tokens") or 0)
    b_cap = int(meter.get("token_budget") or 0)
    if b_cap > 0:
        rem = max(0, b_cap - cum)
        bud_s = f"cum={est_tag}{cum:,}/{b_cap:,} tok (rem={rem:,})"
    else:
        bud_s = f"cum={est_tag}{cum:,}/unlimited tok"

    ptier = str(meter.get("pricing_tier") or "unknown")
    c_val = meter.get("cumulative_cost_usd")
    has_unk = bool(meter.get("has_unknown_cost") or meter.get("turn_cost_unknown"))
    if has_unk:
        if isinstance(c_val, (int, float)) and float(c_val) > 0.0:
            cost_s = f"cost>=${float(c_val):.4f} (+unpriced)"
        else:
            cost_s = "cost=n/a"
    elif ptier == "free":
        if isinstance(c_val, (int, float)) and float(c_val) > 0.0:
            cost_s = f"cost=${float(c_val):.4f} (+free-turn)"
        else:
            cost_s = "cost=$0.0000 (free-tier)"
    elif isinstance(c_val, (int, float)):
        pfx = "~$" if meter.get("cost_is_estimate") else "$"
        cost_s = f"cost={pfx}{float(c_val):.4f}"
    else:
        cost_s = "cost=n/a"

    el = float(meter.get("elapsed_sec") or 0.0)
    flags: list[str] = []
    if meter.get("long_context_tier"):
        lc_k = int(round(int(meter.get("long_context_above") or LONG_CONTEXT_ABOVE) / 1000.0))
        flags.append(f"LONG_CTX>{lc_k}k")
    if meter.get("prune_recommended"):
        flags.append("PRUNE_HINT")
    flag_s = f" | {' '.join(flags)}" if flags else ""
    return (
        f"[Usage Meter · turn={turn} · tier={tier}] "
        f"ctx={est_tag}{ctx:,} tok (cache={cache_s}, out={est_tag}{out:,}) | {bud_s} | {cost_s} | elapsed={el:.1f}s{flag_s}"
    )


def _path_has_link(path: Path, *, stop_at: Path | None = None) -> bool:
    """Return True if `path` or any ancestor above `stop_at` is a symlink or Windows reparse/junction point."""
    cur = Path(path)
    stop_norm = os.path.normcase(os.path.abspath(str(stop_at))) if stop_at is not None else None
    for _ in range(40):
        cur_abs = os.path.normcase(os.path.abspath(str(cur)))
        try:
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode) or rds_fs_util.stat_is_reparse_or_link(st, str(cur)):
                return True
        except OSError:
            pass
        if stop_norm is not None and cur_abs == stop_norm:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def _read_regular_bytes_bounded(path: Path, *, stop_at: Path | None, max_bytes: int) -> tuple[bytes | None, str]:
    """Open `path` with `O_NOFOLLOW`, verify regular file via `fstat`, and read at most `max_bytes`."""
    if _path_has_link(path, stop_at=stop_at):
        return None, "SYMLINK_REJECTED: symlink or reparse point detected in path chain"
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return None, "MISSING_FILE: file does not exist"
    except OSError as exc:
        return None, f"SYMLINK_OR_OPEN_REJECTED: {type(exc).__name__}: {str(exc)[:120]}"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "NON_REGULAR_FILE: target is not a regular file"
        if st.st_size > max_bytes:
            return None, f"OVERSIZE_TRANSCRIPT: {st.st_size}B > {max_bytes}B cap"
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                return None, f"OVERSIZE_TRANSCRIPT: exceeded {max_bytes}B cap during read"
        return b"".join(chunks), ""
    except OSError as exc:
        return None, f"READ_ERROR: {type(exc).__name__}: {str(exc)[:120]}"
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _default_calltrace_root() -> Path:
    suffix = f"_{os.getuid()}" if hasattr(os, "getuid") else ""
    return Path(tempfile.gettempdir()) / f"rds_swarm_calltrace{suffix}"


def resolve_external_calltrace_path(
    swarm_id: str, worker_name: str, *, workdir: Path | None = None, project_root: Path | None = None
) -> Path:
    """Resolve unpruned calltrace JSONL strictly outside `workdir` AND `project_root`."""
    default_root = _default_calltrace_root()
    env_raw = os.environ.get("RDS_CALLTRACE_DIR", "").strip()
    cand = Path(env_raw).expanduser() if env_raw else default_root
    forbidden: list[Path] = []
    for fp in (workdir, project_root):
        if fp is not None:
            try:
                forbidden.append(Path(fp).resolve())
            except OSError:
                pass
    if _path_has_link(cand):
        root_res = default_root
    else:
        try:
            root_res = cand.resolve()
            if any(root_res == fb or root_res.is_relative_to(fb) for fb in forbidden):
                root_res = default_root.resolve()
        except OSError:
            root_res = default_root
    return (
        root_res
        / _safe_segment(swarm_id, "swarm", case_distinct=True)
        / f"{_safe_segment(worker_name, 'worker', case_distinct=True)}.jsonl"
    )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TranscriptStore:
    """File-backed self-managed `transcript.json` with out-of-tree supervisor `last_good.json` rollback."""

    def __init__(
        self,
        session_root: Path,
        *,
        swarm_id: str,
        worker_name: str,
        model_tier: str,
        workdir: Path | None = None,
        project_root: Path | None = None,
    ) -> None:
        self.swarm_id = swarm_id
        self.worker_name = worker_name
        self.model_tier = model_tier
        self.session_root = Path(session_root)
        w_seg = _safe_segment(worker_name, "worker", case_distinct=True)
        s_seg = _safe_segment(swarm_id, "swarm", case_distinct=True)
        self.base_dir = self.session_root / "transcripts" / w_seg
        self.state_dir = self.session_root / ".supervisor_transcript_state" / s_seg / w_seg
        self.transcript_path = self.base_dir / "transcript.json"
        self.last_good_path = self.state_dir / "transcript.last_good.json"
        self.last_error_path = self.state_dir / "last_error.txt"
        self.reseed_flag_path = self.state_dir / "reseed_pending.json"
        self.calltrace_path = resolve_external_calltrace_path(
            swarm_id, worker_name, workdir=workdir, project_root=project_root
        )

    def _validate_doc(self, raw_obj: Any, *, anchor_items: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
        if isinstance(raw_obj, list):
            items_raw = raw_obj
            meta: dict[str, Any] = {}
        elif isinstance(raw_obj, dict) and isinstance(raw_obj.get("items"), list):
            items_raw = raw_obj["items"]
            meta = raw_obj
        else:
            return None, "INVALID_SCHEMA: top-level JSON must be an object with an `items` list"
        if not items_raw or len(items_raw) > MAX_TRANSCRIPT_ITEMS:
            return None, f"INVALID_ITEM_COUNT: items length must be in 1..{MAX_TRANSCRIPT_ITEMS}"

        anchor_ids = {str(a["id"]) for a in anchor_items}
        clean_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        by_id: dict[str, dict[str, Any]] = {}
        for idx, item in enumerate(items_raw):
            if not isinstance(item, dict):
                return None, f"INVALID_ITEM_{idx}: each transcript item must be an object"
            role = str(item.get("role") or "").strip().lower()
            if role not in VALID_TRANSCRIPT_ROLES:
                return None, f"INVALID_ROLE_{idx}: role `{role}` not in {sorted(VALID_TRANSCRIPT_ROLES)}"
            content = item.get("content")
            if not isinstance(content, str):
                return None, f"INVALID_CONTENT_{idx}: `content` must be a string"
            if len(content) > MAX_ITEM_CONTENT_CHARS:
                return None, f"OVERSIZE_ITEM_{idx}: `content` exceeds {MAX_ITEM_CONTENT_CHARS} chars"
            iid = str(item.get("id") or f"item_{idx}").strip()[:64] or f"item_{idx}"
            if iid in seen_ids:
                return None, f"DUPLICATE_ITEM_ID: `{iid}`"
            seen_ids.add(iid)
            is_imm = (iid in anchor_ids) and bool(item.get("immutable", False))
            norm = {
                "id": iid,
                "role": role,
                "kind": str(item.get("kind") or role).strip()[:40],
                "immutable": is_imm,
                "content": content,
            }
            if "turn" in item and isinstance(item["turn"], int):
                norm["turn"] = int(item["turn"])
            clean_items.append(norm)
            by_id[iid] = norm

        for anc in anchor_items:
            aid = str(anc["id"])
            got = by_id.get(aid)
            if got is None:
                return None, f"IMMUTABLE_ANCHOR_MISSING: required immutable item `{aid}` was deleted"
            if got["role"] != anc["role"] or got["content"] != anc["content"] or not got["immutable"]:
                return None, f"IMMUTABLE_ANCHOR_TAMPERED: immutable item `{aid}` cannot be modified"

        doc = {
            "schema_version": 1,
            "swarm_id": self.swarm_id,
            "worker_name": self.worker_name,
            "model_tier": str(meta.get("model_tier") or self.model_tier),
            "cumulative_cost_usd": meta.get("cumulative_cost_usd"),
            "has_unknown_cost": bool(meta.get("has_unknown_cost", False)),
            "generation": max(1, int(meta.get("generation") or 1)),
            "items": clean_items,
        }
        return doc, ""

    def _load_validated_last_good(self, fallback_anchor: dict[str, Any] | None = None) -> dict[str, Any] | None:
        raw_b, err = _read_regular_bytes_bounded(self.last_good_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES * 2)
        if raw_b is None or err:
            return None
        try:
            obj = json.loads(raw_b.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        anchors = [fallback_anchor] if fallback_anchor is not None else [
            it for it in (obj.get("items") or []) if isinstance(it, dict) and it.get("id") == "anchor_task"
        ]
        valid, _ = self._validate_doc(obj, anchor_items=anchors)
        return valid

    def init_or_load(self, *, task_contract: str) -> dict[str, Any]:
        """Ensure `transcript.json` and supervisor `transcript.last_good.json` exist; return `(doc, pre_sha256)`."""
        if _path_has_link(self.base_dir, stop_at=self.session_root):
            raise PermissionError("SYMLINK_REJECTED: transcript directory contains a symlink or reparse point")
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        anchor = {
            "id": "anchor_task",
            "role": "system",
            "kind": "task_contract",
            "immutable": True,
            "content": (task_contract or "").strip()[:MAX_ITEM_CONTENT_CHARS],
        }
        lg_doc = self._load_validated_last_good(fallback_anchor=anchor)
        if lg_doc is not None:
            raw_b, t_err = _read_regular_bytes_bounded(self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES)
            if raw_b is None or t_err:
                if _path_has_link(self.transcript_path, stop_at=self.base_dir):
                    self.transcript_path.unlink(missing_ok=True)
                rds_fs_util.atomic_write_json(self.transcript_path, lg_doc, indent=2)
                raw_b = json.dumps(lg_doc, ensure_ascii=False, indent=2).encode("utf-8")
            return {"doc": lg_doc, "pre_sha256": _sha256_bytes(raw_b), "path": str(self.transcript_path)}

        doc = {
            "schema_version": 1,
            "swarm_id": self.swarm_id,
            "worker_name": self.worker_name,
            "model_tier": self.model_tier,
            "cumulative_cost_usd": 0.0,
            "has_unknown_cost": False,
            "generation": 1,
            "items": [anchor],
        }
        if _path_has_link(self.transcript_path, stop_at=self.base_dir):
            self.transcript_path.unlink(missing_ok=True)
        rds_fs_util.atomic_write_json(self.transcript_path, doc, indent=2)
        rds_fs_util.atomic_write_json(self.last_good_path, doc, indent=2)
        raw_b, _ = _read_regular_bytes_bounded(self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES)
        return {"doc": doc, "pre_sha256": _sha256_bytes(raw_b or b""), "path": str(self.transcript_path)}

    def reconcile_after_turn(
        self,
        *,
        pre_sha256: str,
        turn: int,
        prompt_sent: str,
        assistant_summary: str,
        raw_response: str,
        meter: dict[str, Any],
        meter_line: str,
        verifier_status: str = "skipped",
        user_delta: str = "",
        verifier_error: str = "",
    ) -> dict[str, Any]:
        """Validate any in-turn agent edits to `transcript.json` (or rollback to `last_good`), append turn + external trace."""
        lg_doc = self._load_validated_last_good() or {"items": [], "generation": 1}
        anchors = [it for it in lg_doc.get("items", []) if isinstance(it, dict) and it.get("immutable")]
        prev_gen = max(1, int(lg_doc.get("generation") or 1))

        edited = False
        adopted = False
        rolled_back = False
        err_reason = ""
        pruned_items = 0
        chars_saved = 0
        active_doc = lg_doc

        cur_bytes, read_err = _read_regular_bytes_bounded(
            self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES
        )
        if cur_bytes is None or read_err:
            edited, rolled_back, err_reason = True, True, read_err or "UNREADABLE_TRANSCRIPT"
            if _path_has_link(self.transcript_path, stop_at=self.base_dir):
                self.transcript_path.unlink(missing_ok=True)
        else:
            cur_sha = _sha256_bytes(cur_bytes)
            if cur_sha != pre_sha256:
                edited = True
                try:
                    parsed = json.loads(cur_bytes.decode("utf-8"))
                    valid_doc, v_err = self._validate_doc(parsed, anchor_items=anchors)
                    if valid_doc is None:
                        rolled_back, err_reason = True, v_err
                    else:
                        adopted = True
                        prev_items = lg_doc.get("items", [])
                        cur_items = valid_doc["items"]
                        pruned_items = max(0, len(prev_items) - len(cur_items))
                        prev_ch = sum(len(str(x.get("content") or "")) for x in prev_items if isinstance(x, dict))
                        cur_ch = sum(len(str(x.get("content") or "")) for x in cur_items)
                        chars_saved = max(0, prev_ch - cur_ch)
                        active_doc = valid_doc
                except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                    rolled_back, err_reason = True, f"INVALID_JSON: {type(exc).__name__}: {str(exc)[:160]}"

        if rolled_back:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            rds_fs_util.atomic_write_text(self.last_error_path, f"{err_reason}\n", encoding="utf-8", newline="\n")
            active_doc = json.loads(json.dumps(lg_doc))
        elif adopted and self.last_error_path.is_file():
            self.last_error_path.unlink(missing_ok=True)

        items = list(active_doc.get("items") or [])
        existing_ids = {str(it.get("id")) for it in items if isinstance(it, dict)}

        def _alloc_id(base: str) -> str:
            cand = base
            seq = 1
            while cand in existing_ids:
                seq += 1
                cand = f"{base}_{seq}"
            existing_ids.add(cand)
            return cand

        if (user_delta or "").strip():
            items.append({
                "id": _alloc_id(f"turn_{turn}_in"), "role": "user", "kind": "turn_delta",
                "immutable": False, "turn": int(turn), "content": (user_delta or "").strip()[:4000],
            })
        items.append({
            "id": _alloc_id(f"turn_{turn}_out"), "role": "assistant", "kind": "turn_outcome",
            "immutable": False, "turn": int(turn), "content": (assistant_summary or "").strip()[:8000],
        })
        v_tail = f" | verifier_err={verifier_error.strip()[:400]}" if (verifier_error or "").strip() else ""
        items.append({
            "id": _alloc_id(f"turn_{turn}_meter"), "role": "meter", "kind": "usage_meter",
            "immutable": False, "turn": int(turn), "content": f"{meter_line} | verifier={verifier_status}{v_tail}",
        })
        if len(items) > MAX_TRANSCRIPT_ITEMS:
            keep_imm = [it for it in items if it.get("immutable")]
            mutable = [it for it in items if not it.get("immutable")]
            keep_n = max(0, MAX_TRANSCRIPT_ITEMS - len(keep_imm))
            items = keep_imm + (mutable[-keep_n:] if keep_n > 0 else [])

        eff_cost = meter.get("cumulative_cost_usd")
        if eff_cost is None:
            eff_cost = lg_doc.get("cumulative_cost_usd")
        next_gen = (prev_gen + 1) if adopted else prev_gen
        updated_doc = {
            "schema_version": 1,
            "swarm_id": self.swarm_id,
            "worker_name": self.worker_name,
            "model_tier": self.model_tier,
            "cumulative_cost_usd": eff_cost,
            "has_unknown_cost": bool(meter.get("has_unknown_cost") or lg_doc.get("has_unknown_cost", False)),
            "generation": next_gen,
            "items": items,
        }
        rds_fs_util.atomic_write_json(self.last_good_path, updated_doc, indent=2)
        if not _path_has_link(self.base_dir, stop_at=self.session_root):
            rds_fs_util.atomic_write_json(self.transcript_path, updated_doc, indent=2)
        if adopted:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            rds_fs_util.atomic_write_json(
                self.reseed_flag_path,
                {"turn": int(turn), "generation": next_gen, "pruned_items": pruned_items, "chars_saved": chars_saved},
            )

        try:
            ct_dir = self.calltrace_path.parent
            if not _path_has_link(ct_dir):
                ct_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
                if hasattr(os, "getuid"):
                    try:
                        os.chmod(ct_dir, 0o700)
                    except OSError:
                        pass
                if not _path_has_link(self.calltrace_path):
                    trace_row = {
                        "ts": time.time(),
                        "swarm_id": self.swarm_id,
                        "worker_name": self.worker_name,
                        "turn": int(turn),
                        "prompt_chars": len(prompt_sent or ""),
                        "raw_response": (raw_response or "")[:40_000],
                        "usage_meter": meter,
                        "transcript_edited": edited,
                        "transcript_adopted": adopted,
                        "transcript_rolled_back": rolled_back,
                        "rollback_error": err_reason or None,
                    }
                    with self.calltrace_path.open("a", encoding="utf-8", newline="\n") as fh:
                        fh.write(json.dumps(trace_row, ensure_ascii=False) + "\n")
        except OSError:
            pass

        return {
            "transcript_path": str(self.transcript_path), "calltrace_path": str(self.calltrace_path),
            "edited": edited, "adopted": adopted, "rolled_back": rolled_back, "rollback_error": err_reason,
            "pruned_items": pruned_items, "chars_saved": chars_saved, "active_items_count": len(items),
            "generation": next_gen, "cumulative_cost_usd": eff_cost, "has_unknown_cost": updated_doc["has_unknown_cost"],
        }

    def has_reseed_pending(self) -> bool:
        return self.reseed_flag_path.is_file() and not _path_has_link(self.reseed_flag_path, stop_at=self.session_root)

    def claim_reseed_pending(self, claim_token: str = "claim") -> Path | None:
        """Atomically claim `reseed_pending.json` via rename so concurrent callers cannot double-consume."""
        if _path_has_link(self.reseed_flag_path, stop_at=self.session_root):
            return None
        claimed = self.state_dir / f"reseed_claimed_{_safe_segment(claim_token, 'claim')}.json"
        try:
            os.replace(self.reseed_flag_path, claimed)
            return claimed
        except OSError:
            return None

    def commit_reseed_claim(self, claimed_path: Path | None, *, ok: bool) -> None:
        if claimed_path is None:
            return
        try:
            if ok:
                claimed_path.unlink(missing_ok=True)
            elif claimed_path.is_file() and not self.reseed_flag_path.exists():
                os.replace(claimed_path, self.reseed_flag_path)
        except OSError:
            pass

    def consume_reseed_pending(self) -> bool:
        claimed = self.claim_reseed_pending("direct")
        if claimed is None:
            return False
        self.commit_reseed_claim(claimed, ok=True)
        return True

    def read_last_error(self, *, consume: bool = False) -> str:
        """Return the latest transcript rollback error string if present (optionally acknowledging it)."""
        raw_b, err = _read_regular_bytes_bounded(self.last_error_path, stop_at=self.session_root, max_bytes=4096)
        if raw_b is None or err:
            return ""
        msg = raw_b.decode("utf-8", errors="replace").strip()[:300]
        if consume:
            try:
                self.last_error_path.unlink(missing_ok=True)
            except OSError:
                pass
        return msg

    def current_sha256(self) -> str:
        raw_b, err = _read_regular_bytes_bounded(self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES)
        return _sha256_bytes(raw_b) if (raw_b is not None and not err) else ""

    def render_compacted_context(self) -> str:
        """Render retained non-anchor items from validated `last_good.json` for clean session reseeding."""
        doc = self._load_validated_last_good()
        items = doc.get("items") if isinstance(doc, dict) else None
        if not isinstance(items, list):
            return ""
        lines: list[str] = []
        for it in items:
            if not isinstance(it, dict) or it.get("immutable"):
                continue
            lines.append(f"- [{it.get('id')} · {it.get('role')}] {str(it.get('content') or '').strip()}")
        return "\n".join(lines)


def finalize_spawn_attempts(
    last: dict[str, Any], fallback_model: str, acc_usage: dict[str, int], attempts: list[dict[str, Any]],
    *, sum_cost: float, any_known_cost: bool, any_unk_cost: bool, sum_el: float,
) -> dict[str, Any]:
    agg_c = round(sum_cost, 6) if any_known_cost else None
    agg_m = compute_usage_meter(
        last.get("model") or fallback_model, acc_usage, elapsed_sec=sum_el,
        precomputed_turn_cost_usd=agg_c, precomputed_turn_cost_unknown=any_unk_cost,
    )
    last.update({
        "token_usage": acc_usage, "tokens_used": int(acc_usage["total_tokens"]),
        "attempts": attempts, "usage_meter": agg_m, "usage_meter_line": format_usage_meter_line(agg_m),
    })
    return last


def resolve_harness_session_dir(
    session_dir: Path | None, harness: str, role: str = "worker", session_id: str = ""
) -> Path | None:
    if session_dir is None:
        return None
    base = Path(session_dir)
    if harness == "freehand":
        slot = (role or "").strip()
        if not slot or slot == "worker":
            slot = (session_id or "").strip() or "worker"
        return base / "freehand" / _safe_segment(slot, "worker", case_distinct=True)
    if harness == "pi":
        return base / "pi"
    return base


def freehand_unsandboxed_allowed(*, write_enabled: bool = False, allow_unsandboxed: bool = False) -> bool:
    if write_enabled or allow_unsandboxed:
        return True
    return os.environ.get("RDS_FREEHAND_ALLOW_UNSANDBOXED", "").strip() == "1"


def guard_freehand_sandbox(*, write_enabled: bool = False, allow_unsandboxed: bool = False) -> None:
    """Refuse read-only execution on `freehand` unless explicitly allowed inside an isolated container."""
    if not freehand_unsandboxed_allowed(write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed):
        raise PermissionError(
            "UNSANDBOXED_HARNESS_REFUSED: freehand has no read-only sandbox; "
            "use write_enabled=True or set allow_unsandboxed=True inside an isolated container"
        )


def freehand_executable(*, which_fn=None) -> list[str]:
    explicit = os.environ.get("RDS_FREEHAND_BIN", "").strip()
    if explicit:
        return [explicit]
    found = (which_fn or shutil.which)("freehand")
    return [found or "freehand"]


def probe_freehand_auth(*, home: Path | None = None) -> tuple[bool, str, list[str]]:
    """Check API credentials or `~/.freehand` / `~/.config/freehand` auth files with non-empty credentials."""
    for env_k in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        if os.environ.get(env_k, "").strip():
            return True, f"env:{env_k}", []
    h_home = home or Path.home()
    candidates = [
        h_home / ".freehand" / "auth.json",
        h_home / ".freehand" / "config.json",
        h_home / ".config" / "freehand" / "auth.json",
        h_home / ".config" / "freehand" / "config.json",
    ]
    for cp in candidates:
        if cp.is_file():
            cfg = rds_fs_util.read_json_safe(cp)
            if isinstance(cfg, dict) and any(bool(str(cfg.get(k) or "").strip()) for k in _FREEHAND_AUTH_KEYS):
                m = str(cfg.get("model") or "").strip()
                return True, f"file:{cp.name}", ([m] if m else [])
    return False, "unconfigured", []


def build_freehand_spawn_cmd(
    exe: list[str], *, model: str = "", write_enabled: bool = False, allow_unsandboxed: bool = False
) -> tuple[list[str], bool, str | None]:
    guard_freehand_sandbox(write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed)
    cmd = [*exe]
    if model:
        cmd.extend(["--model", model])
    cmd.extend(["-p", "-", "--json"])
    return cmd, True, None


def build_freehand_resume_cmd(
    exe: list[str], session_id: str, *, model: str = "", write_enabled: bool = False, allow_unsandboxed: bool = False
) -> tuple[list[str], bool]:
    guard_freehand_sandbox(write_enabled=write_enabled, allow_unsandboxed=allow_unsandboxed)
    cmd = [*exe]
    if model:
        cmd.extend(["--model", model])
    cmd.extend(["--resume", session_id, "-p", "-", "--json"])
    return cmd, True
