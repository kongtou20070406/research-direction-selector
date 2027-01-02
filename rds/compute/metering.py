"""Model-tier scaffolding policy, token/cost Usage Meter, and self-pruning TranscriptStore (stdlib-only)."""
from __future__ import annotations
import contextlib, hashlib, json, math, os, re, stat, sys, tempfile, time
from pathlib import Path
from typing import Any
sys.dont_write_bytecode = True
from rds.kernel import fs as _fs, profile as _profile
LONG_CONTEXT_ABOVE, MAX_TRANSCRIPT_BYTES, MAX_TRANSCRIPT_ITEMS, MAX_ITEM_CONTENT_CHARS = 272_000, 512_000, 200, 120_000
VALID_TRANSCRIPT_ROLES = frozenset({"system", "user", "assistant", "tool", "meter"})
_WORKER_DENY_RE = re.compile(r"(?:^|[-_\s(])(?:mini|nano|lite|flash|haiku|sonnet|sol|step[-_]?5|small|fast|cheap|distill)[0-9.]*(?:$|[-_\s):@])", re.I)
_FRONTIER_RE = re.compile(
    r"(?:(?:^|[-_\s(])(?:astra|opus|neon|carbon)[0-9.]*(?:$|[-_\s):@])|^(?:o3|o4)(?:-pro)?(?:$|[-_@0-9])|^gpt-[56](?:\.\d+)?-pro(?:$|[-_@0-9]))", re.I,
)
_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PRICING_SPEC = (
    (r"(?:^|/)(?:stepthesis/)?step-5\b|^free/", "free", (0.0, 0.0, 0.0, 1.0, 1.0)),
    (r"gpt-6(?:\.\d+)?-astra\b", "standard", (2.5, 0.25, 15.0, 2.0, 1.5)), (r"gpt-6(?:\.\d+)?-sol\b", "standard", (0.8, 0.08, 4.0, 2.0, 1.5)),
    (r"(?:^|/)(?:o3|o4)-mini\b", "standard", (1.1, 0.275, 4.4, 2.0, 1.5)), (r"(?:^|/)o3-pro\b", "standard", (20.0, 5.0, 80.0, 1.0, 1.0)),
    (r"(?:^|/)(?:o3|o4(?:-pro)?)(?:$|[-_@0-9])", "standard", (2.0, 0.5, 8.0, 2.0, 1.5)), (r"(?:^|/)gpt-[56](?:\.\d+)?-pro\b", "standard", (15.0, 3.75, 60.0, 2.0, 1.5)),
    (r"claude[-_a-z0-9.]*opus", "standard", (15.0, 1.5, 75.0, 2.0, 1.5)), (r"claude[-_a-z0-9.]*sonnet", "standard", (3.0, 0.3, 15.0, 2.0, 1.5)),
    (r"claude[-_a-z0-9.]*haiku", "standard", (0.8, 0.08, 4.0, 1.0, 1.0)),
    (r"(?:gemini[-_a-z0-9.\s(]*)?(?:neon|carbon)\b|gemini-[234](?:\.\d+)?-pro", "standard", (1.25, 0.31, 10.0, 2.0, 1.5)),
    (r"gemini[-_a-z0-9.]*flash", "standard", (0.15, 0.0375, 0.6, 2.0, 1.5)),
    (r"deepseek[-_a-z0-9.]*flash", "standard", (0.14, 0.014, 0.28, 1.0, 1.0)), (r"deepseek", "standard", (0.27, 0.07, 1.1, 1.0, 1.0)),
)
_BUILTIN_PRICING_PER_1M = tuple((re.compile(p, re.I), lbl, r) for p, lbl, r in _PRICING_SPEC)
def _safe_seg(raw: str, fb: str = "item", *, case_distinct: bool = False) -> str:
    s = (raw or "").strip()
    cl = _SAFE_TOKEN_RE.sub("_", s).strip("._-")[:40] or fb
    return f"{cl.lower()}_{hashlib.sha256(s.encode('utf-8')).hexdigest()[:8]}" if (case_distinct and s) else cl
_tail = lambda m: (m or "").strip().lower().split("/")[-1].split(":")[0].split("@")[0].strip()
def resolve_effective_model_id(model: str, *, profile: dict[str, Any] | None = None) -> str:
    if not (raw := (model or "").strip()) or raw.lower() == "auto":
        return ""
    if not isinstance(profile, dict):
        res = _profile.role_model(raw)
        return "" if _profile.is_unmapped_role(res) else res.strip()
    if ev := os.environ.get("RDS_MODEL_" + "".join(c if c.isalnum() else "_" for c in raw.upper()), "").strip():
        return ev
    target, mm = raw, (profile.get("models") if isinstance(profile.get("models"), dict) else {})
    for _ in range(2):
        mp = mm.get(target)
        target = mp.strip() if (isinstance(mp, str) and mp.strip() and mp.strip() != target) else target
    return "" if _profile.is_unmapped_role(target) else target
def classify_model_tier(model: str, *, profile: dict[str, Any] | None = None) -> str:
    conc = resolve_effective_model_id(model, profile=profile) or (model or "").strip()
    if not conc or conc.lower() == "auto":
        return "worker"
    prof, low, tl, rlow = (profile if isinstance(profile, dict) else _profile.load_profile()), conc.lower(), _tail(conc), (model or "").strip().lower()
    if isinstance(ov := (prof.get("model_tiers") if isinstance(prof, dict) else None), dict):
        for k, v in ov.items():
            if (vl := str(v).strip().lower()) in ("frontier", "worker") and str(k).strip().lower() in (low, tl, rlow, _tail(rlow)):
                return vl
    return "worker" if _WORKER_DENY_RE.search(tl) else ("frontier" if _FRONTIER_RE.search(tl) else "worker")
def build_asymmetric_policy(
    model: str, *, sandbox: str = "read-only", write_enabled: bool = False, verify_cmd: str = "",
    pytest_targets: list[str] | None = None, protect: list[str] | None = None, allow: list[str] | None = None,
    context_files: list[Any] | None = None, strict_context: bool = False, profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tier, is_w = classify_model_tier(model, profile=profile), bool(write_enabled or sandbox != "read-only")
    has_v = bool((verify_cmd or "").strip() or (pytest_targets and len(pytest_targets) > 0))
    adv = [
        *(["WORKER_TIER_MISSING_VERIFY: pass --verify-cmd or --pytest-target (+5pp worker reliability)"] if (tier == "worker" and is_w and not has_v) else []),
        *(["WORKER_TIER_UNSCOPED_WRITE: pass --allow or --protect to bound worker file edits"] if (tier == "worker" and is_w and not allow and not protect) else []),
        *(["WORKER_TIER_RECOMMEND_STRICT_CONTEXT: pass --strict-context for bounded worker packets"] if (tier == "worker" and context_files and not strict_context) else []),
    ]
    return {
        "tier": tier, "prompt_style": "freehand_minimal" if tier == "frontier" else "structured_guardrails",
        "inject_taste": tier != "frontier", "inject_shell_tutorials": tier != "frontier", "self_prune_transcript": tier == "frontier",
        "usage_meter_enabled": True, "has_kernel_verifier": has_v, "advisories": adv,
    }
_USAGE_KEYS = (
    "input_tokens", "output_tokens", "cached_input_tokens", "exclusive_cached_tokens",
    "peak_context_tokens", "long_uncached_tokens", "long_cached_tokens", "long_output_tokens", "total_tokens",
)
empty_usage_dict = lambda: dict.fromkeys(_USAGE_KEYS, 0)
def _iz(v: Any) -> int:
    with contextlib.suppress(TypeError, ValueError, OverflowError):
        return max(0, int(v))
    return 0
def merge_stream_usage(acc: dict[str, int], raw: Any, *, long_above: int = LONG_CONTEXT_ABOVE) -> None:
    if not isinstance(raw, dict):
        return
    inp = _iz(raw.get("input_tokens") if "input_tokens" in raw else raw.get("input"))
    out = _iz(raw.get("output_tokens") if "output_tokens" in raw else raw.get("output"))
    if ("cache_read_input_tokens" in raw) or ("cacheRead" in raw):
        cr, cw = _iz(raw.get("cache_read_input_tokens") or raw.get("cacheRead")), _iz(raw.get("cache_creation_input_tokens") or raw.get("cacheWrite"))
        cached, excl, unc, sctx = cr, cr + cw, inp + cw, inp + cw + cr
    else:
        rc = _iz(raw.get("cached_input_tokens") or raw.get("cache_read_tokens") or raw.get("cached"))
        cached = min(inp, rc) if inp > 0 else rc
        excl, unc, sctx = 0, max(0, inp - cached), max(inp, cached)
    tot = _iz(raw.get("total_tokens") or raw.get("totalTokens") or raw.get("total")) or (inp + out)
    for k, dv in (("input_tokens", inp), ("output_tokens", out), ("cached_input_tokens", cached), ("exclusive_cached_tokens", excl), ("total_tokens", tot)):
        acc[k] = _iz(acc.get(k)) + dv
    acc["peak_context_tokens"] = max(_iz(acc.get("peak_context_tokens")), sctx)
    if sctx > long_above:
        for k, dv in (("long_uncached_tokens", unc), ("long_cached_tokens", cached), ("long_output_tokens", out)):
            acc[k] = _iz(acc.get(k)) + dv
def resolve_model_pricing(model: str, *, profile: dict[str, Any] | None = None) -> dict[str, Any]:
    conc, prof = (resolve_effective_model_id(model, profile=profile) or (model or "").strip()), (profile if isinstance(profile, dict) else _profile.load_profile())
    low, tl = conc.lower(), _tail(conc)
    _pd = lambda lbl, ir, cr, or_, la, li, lo: {
        "known": True, "pricing_tier": lbl, "input_per_1m": ir, "cached_input_per_1m": cr,
        "output_per_1m": or_, "long_context_above": la, "long_input_mult": li, "long_output_mult": lo,
    }
    if isinstance(cm := (prof.get("model_pricing") if isinstance(prof, dict) else None), dict):
        for k in (conc, low, tl):
            if isinstance(e := cm.get(k), dict) and "input_per_1m" in e and "output_per_1m" in e:
                ir, or_ = max(0.0, float(e["input_per_1m"])), max(0.0, float(e["output_per_1m"]))
                cr, la = max(0.0, float(e.get("cached_input_per_1m", ir * 0.25))), int(e.get("long_context_above", LONG_CONTEXT_ABOVE))
                return _pd("free" if (ir == 0.0 and or_ == 0.0) else "custom", ir, cr, or_, la, float(e.get("long_input_mult", 2.0)), float(e.get("long_output_mult", 1.5)))
    for pat, lbl, (ir, cr, or_, li, lo) in _BUILTIN_PRICING_PER_1M:
        if pat.search(tl) or (lbl == "free" and pat.search(low)):
            return _pd(lbl, ir, cr, or_, LONG_CONTEXT_ABOVE, li, lo)
    return {"known": False, "pricing_tier": "unknown", "long_context_above": LONG_CONTEXT_ABOVE}
def compute_usage_meter(
    model: str, token_usage: dict[str, Any] | None = None, *, elapsed_sec: float = 0.0, token_budget: int = 0,
    cumulative_tokens: int = 0, prev_tokens: int = 0, prev_cost_usd: float | None = 0.0, prev_has_unknown_cost: bool = False,
    precomputed_turn_cost_usd: float | None = None, precomputed_turn_cost_unknown: bool = False,
    turn: int = 1, estimated_prompt_chars: int = 0, estimated_reply_chars: int = 0, profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tier, u = classify_model_tier(model, profile=profile), (token_usage if isinstance(token_usage, dict) else {})
    ri, ro, cr_raw = _iz(u.get("input_tokens")), _iz(u.get("output_tokens")), (u.get("cache_read_input_tokens") or u.get("cacheRead"))
    excl = _iz(u.get("exclusive_cached_tokens")) or (_iz(cr_raw) + _iz(u.get("cache_creation_input_tokens") or u.get("cacheWrite")))
    rt = _iz(u.get("total_tokens") or (ri + ro))
    partial = (rt > 0) and (ri == 0) and (ro == 0) and (excl == 0)
    if ri or ro or rt or excl:
        bi, out = (ri if (ri or excl) else max(0, rt - ro)), ro
        cached = min(excl, _iz(u.get("cached_input_tokens") or cr_raw or excl)) if excl > 0 else min(bi, _iz(u.get("cached_input_tokens")))
        eff_in, unc = (bi + excl, bi + max(0, excl - cached)) if excl > 0 else (bi, max(0, bi - cached))
        ctx_t, tot = (_iz(u.get("peak_context_tokens")) or eff_in), max(rt, eff_in + out)
        cpct: float | None = (round(100.0 * cached / eff_in, 1) if eff_in > 0 else 0.0) if not partial else None
        src = "partial_total_only" if partial else "reported"
    else:
        eff_in, out = int(math.ceil(max(0, int(estimated_prompt_chars)) / 4.0)), int(math.ceil(max(0, int(estimated_reply_chars)) / 4.0))
        cached, unc, ctx_t, tot, cpct, src = 0, eff_in, eff_in, eff_in + out, None, ("char_estimate" if (eff_in or out) else "empty")
    pr = resolve_model_pricing(model, profile=profile)
    l_ab = int(pr.get("long_context_above") or LONG_CONTEXT_ABOVE)
    prior = float(prev_cost_usd) if (isinstance(prev_cost_usd, (int, float)) and float(prev_cost_usd) > 0.0) else 0.0
    l_ctx, tcost, tunk = ctx_t > l_ab, None, bool(precomputed_turn_cost_unknown)
    if precomputed_turn_cost_usd is not None:
        tcost = round(max(0.0, float(precomputed_turn_cost_usd)), 6)
    elif partial:
        tunk, tcost = (pr["pricing_tier"] != "free"), (0.0 if pr["pricing_tier"] == "free" else None)
    elif pr["known"]:
        if pr["pricing_tier"] == "free":
            tcost = 0.0
        else:
            has_l = any(k in u for k in ("long_uncached_tokens", "long_cached_tokens", "long_output_tokens"))
            lu, lc, lo = (
                (min(unc, _iz(u.get("long_uncached_tokens"))), min(cached, _iz(u.get("long_cached_tokens"))), min(out, _iz(u.get("long_output_tokens"))))
                if has_l else ((unc, cached, out) if l_ctx else (0, 0, 0))
            )
            li, lom = float(pr["long_input_mult"]), float(pr["long_output_mult"])
            ip, cp, op = float(pr["input_per_1m"]), float(pr["cached_input_per_1m"]), float(pr["output_per_1m"])
            tcost = round((((unc - lu) + lu * li) * ip + ((cached - lc) + lc * li) * cp + ((out - lo) + lo * lom) * op) / 1e6, 6)
    else:
        tunk = True
    h_unk, ccost = bool(prev_has_unknown_cost or tunk), (round(prior + tcost, 6) if tcost is not None else (round(prior, 6) if prior > 0.0 else None))
    ecum, bcap = max(tot, int(cumulative_tokens), max(0, int(prev_tokens)) + tot), max(0, int(token_budget))
    return {
        "turn": max(1, int(turn)), "model": (model or "").strip(), "model_tier": tier, "usage_source": src,
        "context_tokens": ctx_t, "input_tokens": eff_in, "cached_input_tokens": cached, "uncached_input_tokens": unc,
        "cached_share_pct": cpct, "output_tokens": out, "turn_tokens": tot, "cumulative_tokens": ecum,
        "token_budget": bcap, "budget_remaining": (max(0, bcap - ecum) if bcap > 0 else None),
        "long_context_above": l_ab, "long_context_tier": l_ctx, "pricing_tier": pr["pricing_tier"],
        "turn_cost_usd": tcost, "turn_cost_unknown": tunk, "has_unknown_cost": h_unk, "cumulative_cost_usd": ccost,
        "cost_is_estimate": (src != "reported") and (pr["pricing_tier"] != "free"), "elapsed_sec": round(max(0.0, float(elapsed_sec)), 2),
        "prune_recommended": bool(l_ctx or (bcap > 0 and ecum >= int(0.65 * bcap)) or ctx_t >= 160_000),
    }
def format_usage_meter_line(meter: dict[str, Any]) -> str:
    turn, tier, src = int(meter.get("turn") or 1), str(meter.get("model_tier") or "worker"), str(meter.get("usage_source") or "empty")
    ctx, out, cpct = int(meter.get("context_tokens") or 0), int(meter.get("output_tokens") or 0), meter.get("cached_share_pct")
    cs, est = (f"{cpct:.1f}%" if isinstance(cpct, (int, float)) else "n/a"), ("~" if src == "char_estimate" else "")
    cum, bcap = int(meter.get("cumulative_tokens") or 0), int(meter.get("token_budget") or 0)
    bs = f"cum={est}{cum:,}/{bcap:,} tok (rem={max(0, bcap - cum):,})" if bcap > 0 else f"cum={est}{cum:,}/unlimited tok"
    pt, cv, hu = str(meter.get("pricing_tier") or "unknown"), meter.get("cumulative_cost_usd"), bool(meter.get("has_unknown_cost") or meter.get("turn_cost_unknown"))
    pc = isinstance(cv, (int, float)) and float(cv) > 0.0
    cost_s = (
        (f"cost>=${float(cv):.4f} (+unpriced)" if pc else "cost=n/a") if hu
        else ((f"cost=${float(cv):.4f} (+free-turn)" if pc else "cost=$0.0000 (free-tier)") if pt == "free"
              else (f"cost={'~$' if meter.get('cost_is_estimate') else '$'}{float(cv):.4f}" if isinstance(cv, (int, float)) else "cost=n/a"))
    )
    lk = int(round(int(meter.get("long_context_above") or LONG_CONTEXT_ABOVE) / 1000.0))
    fl = [*([f"LONG_CTX>{lk}k"] if meter.get("long_context_tier") else []), *(["PRUNE_HINT"] if meter.get("prune_recommended") else [])]
    el, tail = float(meter.get("elapsed_sec") or 0.0), (f" | {' '.join(fl)}" if fl else "")
    return f"[Usage Meter · turn={turn} · tier={tier}] ctx={est}{ctx:,} tok (cache={cs}, out={est}{out:,}) | {bs} | {cost_s} | elapsed={el:.1f}s{tail}"
def _path_has_link(path: Path, *, stop_at: Path | None = None) -> bool:
    cur, stop_n = Path(path), (os.path.normcase(os.path.abspath(str(stop_at))) if stop_at is not None else None)
    for _ in range(40):
        with contextlib.suppress(OSError):
            if stat.S_ISLNK((st := os.lstat(cur)).st_mode) or _fs.stat_is_reparse_or_link(st, str(cur)):
                return True
        if (stop_n is not None and os.path.normcase(os.path.abspath(str(cur))) == stop_n) or cur.parent == cur:
            break
        cur = cur.parent
    return False
def _read_bounded(path: Path, *, stop_at: Path | None, max_bytes: int) -> tuple[bytes | None, str]:
    if _path_has_link(path, stop_at=stop_at):
        return None, "SYMLINK_REJECTED: symlink or reparse point detected in path chain"
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        return None, ("MISSING_FILE: file does not exist" if isinstance(exc, FileNotFoundError) else f"SYMLINK_OR_OPEN_REJECTED: {type(exc).__name__}: {str(exc)[:120]}")
    try:
        if not stat.S_ISREG((st := os.fstat(fd)).st_mode):
            return None, "NON_REGULAR_FILE: target is not a regular file"
        if st.st_size > max_bytes:
            return None, f"OVERSIZE_TRANSCRIPT: {st.st_size}B > {max_bytes}B cap"
        chunks, tot = [], 0
        while ch := os.read(fd, min(65536, max_bytes + 1 - tot)):
            chunks.append(ch)
            if (tot := tot + len(ch)) > max_bytes:
                return None, f"OVERSIZE_TRANSCRIPT: exceeded {max_bytes}B cap during read"
        return b"".join(chunks), ""
    except OSError as exc:
        return None, f"READ_ERROR: {type(exc).__name__}: {str(exc)[:120]}"
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
def resolve_external_calltrace_path(swarm_id: str, worker_name: str, *, workdir: Path | None = None, project_root: Path | None = None) -> Path:
    def_r = Path(tempfile.gettempdir()) / f"rds_swarm_calltrace{f'_{os.getuid()}' if hasattr(os, 'getuid') else ''}"
    cand, forb, root_r = (Path(er).expanduser() if (er := os.environ.get("RDS_CALLTRACE_DIR", "").strip()) else def_r), [], def_r
    for fp in (workdir, project_root):
        with contextlib.suppress(OSError):
            forb.append(Path(fp).resolve()) if fp is not None else None
    with contextlib.suppress(OSError):
        if not _path_has_link(cand):
            root_r = def_r.resolve() if any((r := cand.resolve()) == fb or r.is_relative_to(fb) for fb in forb) else cand.resolve()
    return root_r / _safe_seg(swarm_id, "swarm", case_distinct=True) / f"{_safe_seg(worker_name, 'worker', case_distinct=True)}.jsonl"
class TranscriptStore:
    """File-backed self-managed `transcript.json` with out-of-tree supervisor `last_good.json` rollback."""
    def __init__(self, session_root: Path, *, swarm_id: str, worker_name: str, model_tier: str, workdir: Path | None = None, project_root: Path | None = None) -> None:
        self.swarm_id, self.worker_name, self.model_tier, self.session_root = swarm_id, worker_name, model_tier, Path(session_root)
        ws, ss = _safe_seg(worker_name, "worker", case_distinct=True), _safe_seg(swarm_id, "swarm", case_distinct=True)
        self.base_dir, self.state_dir = self.session_root / "transcripts" / ws, self.session_root / ".supervisor_transcript_state" / ss / ws
        self.transcript_path, self.last_good_path = self.base_dir / "transcript.json", self.state_dir / "transcript.last_good.json"
        self.last_error_path, self.reseed_flag_path = self.state_dir / "last_error.txt", self.state_dir / "reseed_pending.json"
        self.calltrace_path = resolve_external_calltrace_path(swarm_id, worker_name, workdir=workdir, project_root=project_root)
    def _env(self, items: list[dict[str, Any]], *, gen: int, cost: Any, unk: bool, tier: str = "") -> dict[str, Any]:
        return {
            "schema_version": 1, "swarm_id": self.swarm_id, "worker_name": self.worker_name,
            "model_tier": tier or self.model_tier, "cumulative_cost_usd": cost, "has_unknown_cost": unk, "generation": gen, "items": items,
        }
    def _clear_link(self) -> None:
        self.transcript_path.unlink(missing_ok=True) if _path_has_link(self.transcript_path, stop_at=self.base_dir) else None
    def _validate_doc(self, raw: Any, *, anchor_items: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
        its, meta = (raw, {}) if isinstance(raw, list) else ((raw["items"], raw) if (isinstance(raw, dict) and isinstance(raw.get("items"), list)) else (None, {}))
        if its is None:
            return None, "INVALID_SCHEMA: top-level JSON must be an object with an `items` list"
        if not its or len(its) > MAX_TRANSCRIPT_ITEMS:
            return None, f"INVALID_ITEM_COUNT: items length must be in 1..{MAX_TRANSCRIPT_ITEMS}"
        aids, clean, seen, by_id = {str(a["id"]) for a in anchor_items}, [], set(), {}
        for i, it in enumerate(its):
            if not isinstance(it, dict):
                return None, f"INVALID_ITEM_{i}: each transcript item must be an object"
            if (role := str(it.get("role") or "").strip().lower()) not in VALID_TRANSCRIPT_ROLES:
                return None, f"INVALID_ROLE_{i}: role `{role}` not in {sorted(VALID_TRANSCRIPT_ROLES)}"
            if not isinstance(c := it.get("content"), str):
                return None, f"INVALID_CONTENT_{i}: `content` must be a string"
            if len(c) > MAX_ITEM_CONTENT_CHARS:
                return None, f"OVERSIZE_ITEM_{i}: `content` exceeds {MAX_ITEM_CONTENT_CHARS} chars"
            if (iid := str(it.get("id") or f"item_{i}").strip()[:64] or f"item_{i}") in seen:
                return None, f"DUPLICATE_ITEM_ID: `{iid}`"
            seen.add(iid)
            tkw = {"turn": int(it["turn"])} if isinstance(it.get("turn"), int) else {}
            imm = (iid in aids) and bool(it.get("immutable", False))
            by_id[iid] = norm = {"id": iid, "role": role, "kind": str(it.get("kind") or role).strip()[:40], "immutable": imm, "content": c, **tkw}
            clean.append(norm)
        for anc in anchor_items:
            if (got := by_id.get(aid := str(anc["id"]))) is None:
                return None, f"IMMUTABLE_ANCHOR_MISSING: required immutable item `{aid}` was deleted"
            if got["role"] != anc["role"] or got["content"] != anc["content"] or not got["immutable"]:
                return None, f"IMMUTABLE_ANCHOR_TAMPERED: immutable item `{aid}` cannot be modified"
        gen, cost, unk = max(1, int(meta.get("generation") or 1)), meta.get("cumulative_cost_usd"), bool(meta.get("has_unknown_cost", False))
        return self._env(clean, gen=gen, cost=cost, unk=unk, tier=str(meta.get("model_tier") or "")), ""
    def _load_lg(self, fb_anc: dict[str, Any] | None = None) -> dict[str, Any] | None:
        rb, err = _read_bounded(self.last_good_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES * 2)
        if rb is not None and not err:
            with contextlib.suppress(UnicodeDecodeError, ValueError):
                obj = json.loads(rb.decode("utf-8"))
                ancs = [fb_anc] if fb_anc is not None else [it for it in (obj.get("items") or []) if isinstance(it, dict) and it.get("id") == "anchor_task"]
                return self._validate_doc(obj, anchor_items=ancs)[0]
        return None
    def init_or_load(self, *, task_contract: str) -> dict[str, Any]:
        if _path_has_link(self.base_dir, stop_at=self.session_root):
            raise PermissionError("SYMLINK_REJECTED: transcript directory contains a symlink or reparse point")
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        anc = {"id": "anchor_task", "role": "system", "kind": "task_contract", "immutable": True, "content": (task_contract or "").strip()[:MAX_ITEM_CONTENT_CHARS]}
        if (lg := self._load_lg(anc)) is not None:
            rb, terr = _read_bounded(self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES)
            if rb is None or terr:
                self._clear_link()
                _fs.atomic_write_json(self.transcript_path, lg, indent=2)
                rb = json.dumps(lg, ensure_ascii=False, indent=2).encode("utf-8")
            return {"doc": lg, "pre_sha256": _fs.sha256_bytes(rb), "path": str(self.transcript_path)}
        doc = self._env([anc], gen=1, cost=0.0, unk=False)
        self._clear_link()
        [_fs.atomic_write_json(p, doc, indent=2) for p in (self.transcript_path, self.last_good_path)]
        rb, _ = _read_bounded(self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES)
        return {"doc": doc, "pre_sha256": _fs.sha256_bytes(rb or b""), "path": str(self.transcript_path)}
    def _append_calltrace(self, row: dict[str, Any]) -> None:
        with contextlib.suppress(OSError):
            if _path_has_link(ctd := self.calltrace_path.parent):
                return
            ctd.mkdir(parents=True, mode=0o700, exist_ok=True)
            if hasattr(os, "getuid"):
                with contextlib.suppress(OSError):
                    os.chmod(ctd, 0o700)
            if not _path_has_link(self.calltrace_path):
                with self.calltrace_path.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    def reconcile_after_turn(
        self, *, pre_sha256: str, turn: int, prompt_sent: str, assistant_summary: str, raw_response: str,
        meter: dict[str, Any], meter_line: str, verifier_status: str = "skipped", user_delta: str = "", verifier_error: str = "",
    ) -> dict[str, Any]:
        lg = self._load_lg() or {"items": [], "generation": 1}
        ancs, pgen = [it for it in lg.get("items", []) if isinstance(it, dict) and it.get("immutable")], max(1, int(lg.get("generation") or 1))
        edited, adopted, rb, err_r, pruned, saved, active = False, False, False, "", 0, 0, lg
        cb, rerr = _read_bounded(self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES)
        if cb is None or rerr:
            edited, rb, err_r = True, True, rerr or "UNREADABLE_TRANSCRIPT"
            self._clear_link()
        elif _fs.sha256_bytes(cb) != pre_sha256:
            edited = True
            try:
                vd, verr = self._validate_doc(json.loads(cb.decode("utf-8")), anchor_items=ancs)
                if vd is None:
                    rb, err_r = True, verr
                else:
                    adopted, active, pi, ci = True, vd, lg.get("items", []), vd["items"]
                    pruned = max(0, len(pi) - len(ci))
                    saved = max(0, sum(len(str(x.get("content") or "")) for x in pi if isinstance(x, dict)) - sum(len(str(x.get("content") or "")) for x in ci))
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                rb, err_r = True, f"INVALID_JSON: {type(exc).__name__}: {str(exc)[:160]}"
        if rb:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            _fs.atomic_write_text(self.last_error_path, f"{err_r}\n")
            active = json.loads(json.dumps(lg))
        elif adopted and self.last_error_path.is_file():
            self.last_error_path.unlink(missing_ok=True)
        items = list(active.get("items") or [])
        eids = {str(it.get("id")) for it in items if isinstance(it, dict)}
        def _add(base: str, role: str, kind: str, content: str) -> None:
            c, seq = base, 1
            while c in eids:
                seq += 1
                c = f"{base}_{seq}"
            eids.add(c)
            items.append({"id": c, "role": role, "kind": kind, "immutable": False, "turn": int(turn), "content": content})
        _add(f"turn_{turn}_in", "user", "turn_delta", user_delta.strip()[:4000]) if (user_delta or "").strip() else None
        _add(f"turn_{turn}_out", "assistant", "turn_outcome", (assistant_summary or "").strip()[:8000])
        vt = f" | verifier_err={verifier_error.strip()[:400]}" if (verifier_error or "").strip() else ""
        _add(f"turn_{turn}_meter", "meter", "usage_meter", f"{meter_line} | verifier={verifier_status}{vt}")
        if len(items) > MAX_TRANSCRIPT_ITEMS:
            imm, mut = [it for it in items if it.get("immutable")], [it for it in items if not it.get("immutable")]
            items = imm + (mut[-max(0, MAX_TRANSCRIPT_ITEMS - len(imm)):] if len(imm) < MAX_TRANSCRIPT_ITEMS else [])
        ecost = meter.get("cumulative_cost_usd") if meter.get("cumulative_cost_usd") is not None else lg.get("cumulative_cost_usd")
        ngen = (pgen + 1) if adopted else pgen
        upd = self._env(items, gen=ngen, cost=ecost, unk=bool(meter.get("has_unknown_cost") or lg.get("has_unknown_cost", False)))
        _fs.atomic_write_json(self.last_good_path, upd, indent=2)
        _fs.atomic_write_json(self.transcript_path, upd, indent=2) if not _path_has_link(self.base_dir, stop_at=self.session_root) else None
        if adopted:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            _fs.atomic_write_json(self.reseed_flag_path, {"turn": int(turn), "generation": ngen, "pruned_items": pruned, "chars_saved": saved})
        self._append_calltrace({
            "ts": time.time(), "swarm_id": self.swarm_id, "worker_name": self.worker_name, "turn": int(turn),
            "prompt_chars": len(prompt_sent or ""), "raw_response": (raw_response or "")[:40_000], "usage_meter": meter,
            "transcript_edited": edited, "transcript_adopted": adopted, "transcript_rolled_back": rb, "rollback_error": err_r or None,
        })
        return {
            "transcript_path": str(self.transcript_path), "calltrace_path": str(self.calltrace_path), "edited": edited, "adopted": adopted,
            "rolled_back": rb, "rollback_error": err_r, "pruned_items": pruned, "chars_saved": saved,
            "active_items_count": len(items), "generation": ngen, "cumulative_cost_usd": ecost, "has_unknown_cost": upd["has_unknown_cost"],
        }
    def has_reseed_pending(self) -> bool:
        return self.reseed_flag_path.is_file() and not _path_has_link(self.reseed_flag_path, stop_at=self.session_root)
    def claim_reseed_pending(self, claim_token: str = "claim") -> Path | None:
        if not _path_has_link(self.reseed_flag_path, stop_at=self.session_root):
            claimed = self.state_dir / f"reseed_claimed_{_safe_seg(claim_token, 'claim')}.json"
            with contextlib.suppress(OSError):
                os.replace(self.reseed_flag_path, claimed)
                return claimed
        return None
    def commit_reseed_claim(self, claimed_path: Path | None, *, ok: bool) -> None:
        with contextlib.suppress(OSError):
            if claimed_path is not None and ok:
                claimed_path.unlink(missing_ok=True)
            elif claimed_path is not None and claimed_path.is_file() and not self.reseed_flag_path.exists():
                os.replace(claimed_path, self.reseed_flag_path)
    def consume_reseed_pending(self) -> bool:
        return False if (cl := self.claim_reseed_pending("direct")) is None else (self.commit_reseed_claim(cl, ok=True) or True)
    def read_last_error(self, *, consume: bool = False) -> str:
        rb, err = _read_bounded(self.last_error_path, stop_at=self.session_root, max_bytes=4096)
        if rb is None or err:
            return ""
        with contextlib.suppress(OSError):
            self.last_error_path.unlink(missing_ok=True) if consume else None
        return rb.decode("utf-8", errors="replace").strip()[:300]
    def current_sha256(self) -> str:
        rb, err = _read_bounded(self.transcript_path, stop_at=self.session_root, max_bytes=MAX_TRANSCRIPT_BYTES)
        return _fs.sha256_bytes(rb) if (rb is not None and not err) else ""
    def render_compacted_context(self) -> str:
        doc = self._load_lg()
        if not isinstance(its := (doc.get("items") if isinstance(doc, dict) else None), list):
            return ""
        return "\n".join(
            f"- [{it.get('id')} · {it.get('role')}] {str(it.get('content') or '').strip()}"
            for it in its if isinstance(it, dict) and not it.get("immutable")
        )
def finalize_spawn_attempts(
    last: dict[str, Any], fallback_model: str, acc_usage: dict[str, int], attempts: list[dict[str, Any]],
    *, sum_cost: float, any_known_cost: bool, any_unk_cost: bool, sum_el: float,
) -> dict[str, Any]:
    pre_c = round(sum_cost, 6) if any_known_cost else None
    agg = compute_usage_meter(last.get("model") or fallback_model, acc_usage, elapsed_sec=sum_el, precomputed_turn_cost_usd=pre_c, precomputed_turn_cost_unknown=any_unk_cost)
    last.update(token_usage=acc_usage, tokens_used=int(acc_usage["total_tokens"]), attempts=attempts, usage_meter=agg, usage_meter_line=format_usage_meter_line(agg))
    return last
def resolve_harness_session_dir(session_dir: Path | None, harness: str, role: str = "worker", session_id: str = "") -> Path | None:
    if session_dir is None:
        return None
    if harness == "freehand":
        slot = ((session_id or "").strip() or "worker") if (not (s := (role or "").strip()) or s == "worker") else s
        return Path(session_dir) / "freehand" / _safe_seg(slot, "worker", case_distinct=True)
    return (Path(session_dir) / "pi") if harness == "pi" else Path(session_dir)
