"""Bird's-eye paper strategist (`rds review --mode advisor`): amputate dead scaffolding & elevate core insight.

Separate non-blocking Senior Co-Author / Area-Chair Strategist role decoupled from hostile freeze scoring.
Reads full expanded manuscript + bounded SHA-stamped evidence ledger, author blueprint (intent only), and
prior review trajectory to break minimal-incremental-patch loops while preserving Popper/Feynman honesty.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_profile  # noqa: E402
import rds_taste  # noqa: E402
import rds_workspace  # noqa: E402

ADVISOR_VERDICTS = ("LOCAL_FIX_OK", "STOP_PATCHING_REBUILD_SPINE", "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB")
_VERDICT_PRIORITY = {"LOCAL_FIX_OK": 0, "STOP_PATCHING_REBUILD_SPINE": 1, "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB": 2}
_SCAR_LEVELS = ("low", "medium", "high")
_REFRAME_KINDS = ("zero_gpu_surgery", "ambition_upgrade", "alternative_lens")
_MAX_AUX_BYTES = 512 * 1024
_MAX_PRIOR_BYTES = 2 * 1024 * 1024
_SINGLETON_FLAGS = frozenset({
    "--mode", "--out-dir", "--prior-summary", "--audit-summary", "--model", "--cross-model",
    "--timeout", "--venue", "--effort", "--pdf", "--focus",
})
_SENSITIVE_KEY_RE = re.compile(r"(?:^|[_-])(api[_-]?key|secret|token|password|passwd|private[_-]?key|access[_-]?key|auth)$", re.I)
_EXTRA_SECRET_RE = re.compile(
    r"\b(?:glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|AWS_SECRET_ACCESS_KEY\s*=\s*[^\s\"']{12,})\b"
    r"|(?i:\b(?:api[_-]?key|secret[_-]?key|private[_-]?key|password|passwd|auth[_-]?token|access[_-]?key)\b\s*[:=]\s*['\"]?[^\s\"',}\]]{4,}['\"]?)"
)
_MOD_CACHE: dict[str, Any] = {}


def _load_pw(stem: str):
    if stem in _MOD_CACHE:
        return _MOD_CACHE[stem]
    p = REPO_ROOT / "skills" / "paper-write" / "scripts" / f"{stem}.py"
    if str(p.parent) not in sys.path:
        sys.path.insert(0, str(p.parent))
    spec = importlib.util.spec_from_file_location(f"rds_pw_{stem}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"rds_pw_{stem}"] = mod
    spec.loader.exec_module(mod)
    _MOD_CACHE[stem] = mod
    return mod


def _is_score_6(v: Any) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    if isinstance(v, int) and abs(v) > 10**18:
        return False
    try:
        fv = float(v)
    except OverflowError:
        return False
    return math.isfinite(fv) and 1.0 <= fv <= 6.0


def _is_reparse_or_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or (os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400))


def _one_line(val: Any, lim: int | None = None) -> str:
    s = " ".join(str("" if val is None else val).splitlines()).strip()
    if lim is None or len(s) <= lim:
        return s
    cut = s[: max(1, lim - 1)].rstrip()
    if " " in cut and len(cut) > lim // 2:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or s[: max(1, lim - 1)]) + "…"


def _strict_str(val: Any, *, lim: int, required: bool = True) -> tuple[bool, str]:
    if val is None and not required:
        return True, ""
    if not isinstance(val, str):
        return False, ""
    s = _one_line(val, lim)
    if required and not s:
        return False, ""
    return True, s


def _strict_str_list(val: Any, *, max_items: int = 12, item_lim: int = 600, required_nonempty: bool = False) -> tuple[bool, list[str]]:
    if not isinstance(val, list):
        return False, []
    out: list[str] = []
    for x in val:
        if not isinstance(x, str):
            return False, []
        if s := _one_line(x, item_lim):
            out.append(s)
            if len(out) >= max_items:
                break
    if required_nonempty and not out:
        return False, []
    return True, out


def _scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("<REDACTED_SECRET>" if (isinstance(k, str) and _SENSITIVE_KEY_RE.search(k.strip())) else _scrub_json_obj(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_scrub_json_obj(x) for x in obj]
    return obj


def scrub_sensitive_bytes(raw: bytes, *, is_json: bool = False) -> tuple[bytes, int]:
    """Redact API keys, cloud tokens, sensitive JSON fields, and home paths before staging."""
    rrl = _load_pw("review_rubric_lib")
    b1, n1 = rrl.scrub_bundle_bytes(raw)
    try:
        txt = b1.decode("utf-8-sig")
    except UnicodeDecodeError:
        return b1, n1
    n2 = 0
    if is_json:
        try:
            obj = json.loads(txt)
            red = _scrub_json_obj(obj)
            new_txt = json.dumps(red, ensure_ascii=False)
            if new_txt != json.dumps(obj, ensure_ascii=False):
                n2 += 1
            txt = new_txt
        except ValueError:
            pass
    txt, n3 = _EXTRA_SECRET_RE.subn("<REDACTED_SECRET>", txt)
    b_final, n4 = rrl.scrub_bundle_bytes(txt.encode("utf-8"))
    return b_final, n1 + n2 + n3 + n4


def _safe_read_bounded(
    path: Path, *, max_chars: int, max_bytes: int = _MAX_AUX_BYTES, allowed_roots: tuple[Path, ...] | None = None, is_json: bool = False,
) -> tuple[str, str, str]:
    """Size-bounded, symlink-contained, secret-scrubbed read -> (text, sha16, err)."""
    try:
        raw_p = path.expanduser()
        if _is_reparse_or_link(raw_p):
            return "", "", f"refusing symlink/junction path: {path}"
        rp = raw_p.resolve(strict=True)
    except OSError as exc:
        return "", "", f"unreadable or missing file ({path}): {exc}"
    if not rp.is_file():
        return "", "", f"not a regular file: {path}"
    if allowed_roots is not None and not any(rp.is_relative_to(ar) for ar in allowed_roots):
        return "", "", f"path outside allowed project/paper roots: {path}"
    try:
        st = rp.stat()
    except OSError as exc:
        return "", "", f"cannot stat file ({path}): {exc}"
    if st.st_size > max_bytes:
        return "", "", f"file exceeds {max_bytes}-byte limit ({st.st_size} bytes): {path}"
    try:
        raw = rp.read_bytes()
    except OSError as exc:
        return "", "", f"cannot read file ({path}): {exc}"
    scrubbed, _ = scrub_sensitive_bytes(raw, is_json=is_json)
    sha16 = hashlib.sha256(scrubbed).hexdigest()[:16]
    txt = scrubbed.decode("utf-8-sig", errors="replace").strip()
    if len(txt) > max_chars:
        txt = txt[:max_chars].rstrip() + "\n[TRUNCATED]"
    return txt, sha16, ""


def _summarize_prior_panel(obj: dict[str, Any], *, max_chars: int = 3_500) -> str:
    """Compact high-signal review history trajectory for advisor context (malformed-JSON safe)."""
    tri = obj.get("triage") if isinstance(obj.get("triage"), dict) else {}
    sb = obj.get("scoreboard") if isinstance(obj.get("scoreboard"), dict) else (tri.get("scoreboard") if isinstance(tri.get("scoreboard"), dict) else {})
    stall = tri.get("same_claim_stall") if isinstance(tri.get("same_claim_stall"), dict) else {}
    pacc = tri.get("patch_accumulation") if isinstance(tri.get("patch_accumulation"), dict) else {}
    lines = [
        f"mode={_one_line(obj.get('mode', '?'), 24)} consensus_score_6={_one_line(obj.get('consensus_score_6', sb.get('overall_score_6', '?')), 12)} "
        f"decision_state={_one_line(tri.get('decision_state', sb.get('decision_state', '?')), 36)} escalation={_one_line(sb.get('escalation_needed', 'none'), 24)}",
    ]
    raw_esc = sb.get("escalation_reasons") if isinstance(sb.get("escalation_reasons"), list) else (tri.get("escalation_reasons") if isinstance(tri.get("escalation_reasons"), list) else [])
    if esc_rs := [_one_line(x, 180) for x in raw_esc if isinstance(x, str) and x.strip()]:
        lines.append("escalation_reasons: " + " | ".join(esc_rs[:2]))
    raw_mc = stall.get("matched_claims") if isinstance(stall.get("matched_claims"), list) else []
    if stall.get("same_claim_stall") is True:
        lines.append("same_claim_stall=TRUE matched=" + "; ".join(_one_line(x, 120) for x in raw_mc[:3] if isinstance(x, str)))
    if pacc.get("triggered") is True:
        lines.append(f"patch_accumulation=TRUE raw_majors={pacc.get('raw_major_evidence')} narrow_majors={pacc.get('narrow_majors')} reasons={pacc.get('reasons') if isinstance(pacc.get('reasons'), list) else []}")
    raw_ev = tri.get("evidence_blockers") if isinstance(tri.get("evidence_blockers"), list) else []
    ev_blk = [b for b in raw_ev if isinstance(b, dict)]
    if ev_blk:
        lines.append(f"open_evidence_blockers ({len(ev_blk)}):")
        for b in ev_blk[:6]:
            lines.append(
                f"  - [{_one_line(b.get('severity_given') or b.get('severity', '?'), 16)}/{_one_line(b.get('cheapest_fix') or '?', 20)}] "
                f"threatens={_one_line(b.get('threatens'), 110)} :: {_one_line(b.get('issue'), 160)}"
            )
    raw_buried = tri.get("buried_assets") if isinstance(tri.get("buried_assets"), list) else []
    if buried := [_one_line(x, 140) for x in raw_buried if isinstance(x, str) and x.strip()]:
        lines.append("buried_assets: " + " | ".join(buried[:5]))
    raw_amps = tri.get("amplify_moves") if isinstance(tri.get("amplify_moves"), list) else []
    if amps := [a for a in raw_amps if isinstance(a, dict) and isinstance(a.get("action"), str) and a["action"].strip()]:
        lines.append("amplify_moves: " + " | ".join(_one_line(a["action"], 140) for a in amps[:4]))
    out = "\n".join(lines).strip()
    return out[:max_chars] + ("\n[TRUNCATED]" if len(out) > max_chars else "")


def collect_advisor_context(
    target: Path,
    *,
    prior_summary: Path | None = None,
    audit_summary: str | Path | None = None,
    single_file: bool = False,
    history_dir: Path | None = None,
) -> dict[str, Any]:
    """Collect bounded, containment-checked, SHA-stamped auxiliary context."""
    rp, rtl = _load_pw("review_panel"), _load_pw("review_triage_lib")
    resolved = rp.resolve_paper_root_target(target.expanduser().resolve(strict=True), single_file=single_file)
    paper_root = rtl.canonical_paper_root(resolved).resolve()
    ws = rds_workspace.discover_workspace(paper_root)
    ws_proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else paper_root
    proj_root = ws_proj if paper_root.is_relative_to(ws_proj) else paper_root
    parent_root = paper_root.parent.resolve() if paper_root.parent != paper_root else paper_root
    if proj_root == paper_root and paper_root.is_relative_to(parent_root) and any(
        (parent_root / mk).exists() for mk in (".git", "GOAL.md", "program.json", ".rds")
    ):
        proj_root = parent_root
    roots = tuple(dict.fromkeys((paper_root, proj_root)))
    hist_root = (history_dir or (Path.home() / ".rds" / "review_history")).expanduser().resolve()
    prior_roots = tuple(dict.fromkeys((*roots, hist_root)))

    # 1. Verified evidence ledger (RESULTS.json / number_provenance.json)
    ev_blocks, ev_meta, seen_p = [], [], set()
    for cand in (
        proj_root / "RESULTS.json", paper_root / "RESULTS.json",
        paper_root / "results" / "number_provenance.json", proj_root / "results" / "number_provenance.json",
        paper_root / "number_provenance.json",
    ):
        if not cand.exists():
            continue
        txt, sha, err = _safe_read_bounded(cand, max_chars=2_200, max_bytes=_MAX_AUX_BYTES, allowed_roots=roots, is_json=True)
        if err or not txt:
            continue
        rc = cand.resolve()
        if rc in seen_p:
            continue
        seen_p.add(rc)
        rel = rc.relative_to(proj_root).as_posix() if rc.is_relative_to(proj_root) else rc.name
        ev_meta.append({"file": rel, "sha256": sha, "chars": len(txt)})
        ev_blocks.append(f"[{rel} sha256={sha}]\n{txt}")
        if sum(len(b) for b in ev_blocks) >= 3_600:
            break

    # 2. Author blueprint (strictly labeled AUTHOR INTENT ONLY — NOT VERIFIED EVIDENCE)
    bp_text, bp_meta = "", None
    bp_cands = [paper_root / "blueprint.md", proj_root / "blueprint.md"]
    for d in (paper_root, paper_root / "plans", proj_root, proj_root / "plans"):
        if d.is_dir():
            bp_cands.extend(sorted(d.glob("*blueprint*.md")))
    for cand in bp_cands:
        if not cand.exists():
            continue
        txt, sha, err = _safe_read_bounded(cand, max_chars=2_200, max_bytes=_MAX_AUX_BYTES, allowed_roots=roots)
        if err or not txt:
            continue
        rc = cand.resolve()
        rel = rc.relative_to(proj_root).as_posix() if rc.is_relative_to(proj_root) else rc.name
        bp_meta, bp_text = {"file": rel, "sha256": sha, "chars": len(txt)}, f"[{rel} sha256={sha}]\n{txt}"
        break

    # 3. Prior review trajectory: explicit --prior-summary fails closed (strict containment, NO silent fallback!)
    hist_text, hist_meta = "", None
    if prior_summary is not None:
        raw_h, sha_h, err_h = _safe_read_bounded(prior_summary, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=True)
        if err_h:
            raise ValueError(f"invalid --prior-summary: {err_h}")
        try:
            obj = json.loads(raw_h)
        except ValueError as exc:
            raise ValueError(f"invalid --prior-summary JSON ({prior_summary}): {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"invalid --prior-summary ({prior_summary}): expected JSON object")
        hist_text = _summarize_prior_panel(obj)
        hist_meta = {"file": prior_summary.name, "sha256": sha_h, "chars": len(hist_text)}
    else:
        p_cand: Path | None = Path(ws["latest_panel"]) if (ws.get("latest_panel") and Path(ws["latest_panel"]).is_file()) else None
        if p_cand is None and (paper_root / ".rds").is_dir():
            panels = sorted((paper_root / ".rds").rglob("panel_summary.json"), key=lambda x: x.stat().st_mtime, reverse=True)
            if panels:
                p_cand = panels[0]
        if p_cand is not None:
            raw_h, sha_h, err_h = _safe_read_bounded(p_cand, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=True)
            if not err_h and raw_h:
                try:
                    obj = json.loads(raw_h)
                    if isinstance(obj, dict):
                        hist_text = _summarize_prior_panel(obj)
                        hist_meta = {"file": p_cand.name, "sha256": sha_h, "chars": len(hist_text)}
                except ValueError:
                    pass
        if not hist_text:
            disk_hist = rtl.load_review_history(paper_root, history_dir=history_dir)
            if isinstance(disk_hist, dict):
                hist_text = _summarize_prior_panel(disk_hist)
                hist_meta = {"file": "review_history", "sha256": hashlib.sha256(hist_text.encode("utf-8")).hexdigest()[:16], "chars": len(hist_text)}

    # 4. Audit summary: explicit Path must exist, be readable, and bounded (fail closed!)
    aud_blk = ""
    if isinstance(audit_summary, Path):
        raw_a, _, err_a = _safe_read_bounded(audit_summary, max_chars=64_000, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=None, is_json=audit_summary.suffix.lower() == ".json")
        if err_a:
            raise ValueError(f"invalid --audit-summary: {err_a}")
        aud_blk = rp._format_audit_summary(raw_a)
    elif audit_summary:
        aud_blk = rp._format_audit_summary(str(audit_summary))

    return {
        "resolved_target": str(resolved),
        "paper_root": str(paper_root),
        "evidence_text": "\n\n".join(ev_blocks)[:3_800],
        "evidence_files": ev_meta,
        "blueprint_text": bp_text,
        "blueprint_meta": bp_meta,
        "history_text": hist_text,
        "history_meta": hist_meta,
        "audit_summary": aud_blk,
    }


def build_advisor_prompt(
    text: str,
    *,
    venue: str = "ICML",
    focus: str = "",
    page_images: list[str] | None = None,
    ctx: dict[str, Any] | None = None,
) -> str:
    """Build the Senior Co-Author / Bird's-Eye Strategist prompt (strictly anti-narrowing, anti-Goodhart)."""
    rp, rrl = _load_pw("review_panel"), _load_pw("review_rubric_lib")
    ctx = ctx or {}
    vis = f"Rendered pages staged ({', '.join(page_images[:12])}); inspect figures/tables visually.\n" if page_images else ""
    taste = f"\nScientific Taste Constitution:\n{tb}\n" if (tb := rds_taste.build_taste_block(compact=True, anchor_limit=2)) else ""
    aux: list[str] = []
    if ctx.get("history_text"):
        aux.append(f"--- PRIOR REVIEW TRAJECTORY (stalls, escalations, buried assets) ---\n{ctx['history_text']}\n--- END TRAJECTORY ---")
    if ctx.get("evidence_text"):
        aux.append(f"--- VERIFIED EVIDENCE LEDGER (RESULTS.json / provenance; SHA-stamped) ---\n{ctx['evidence_text']}\n--- END EVIDENCE LEDGER ---")
    if ctx.get("blueprint_text"):
        aux.append(f"--- AUTHOR BLUEPRINT (AUTHOR INTENT ONLY — NOT VERIFIED EVIDENCE) ---\n{ctx['blueprint_text']}\n--- END BLUEPRINT ---")
    if ctx.get("audit_summary"):
        aux.append(ctx["audit_summary"])
    aux_blk = ("\n\n".join(aux) + "\n\n") if aux else ""
    focus_line = f"Extra strategic focus: {focus}\n" if focus else ""
    return (
        f"You are a Senior Co-Author and {venue} Area-Chair Strategist (NOT a hostile freeze referee). "
        "Step back to 30,000 feet and help the author turn this evidence into a sharp, memorable, truthful paper that human readers immediately care about.\n"
        f"{rp._REVIEWER_ENV_BOUNDARY}{vis}{rrl.venue_tradition_clause(venue)}{rrl.DETERMINISTIC_PRECEDENCE_CONTRACT}{taste}"
        "Core strategic mandate (ANTI-MINIMAL-PATCHING & HUMAN-FIRST):\n"
        "1. NEVER recommend local wording-caveat patches (`narrow`) or formal-proof disclaimer stacking. When multiple blockers or a half-dead scaffold force defensive caveats, recommend CLEAN AMPUTATION + STRUCTURAL REBUILDING (`STOP_PATCHING_REBUILD_SPINE`) or 1 decisive high-ROI experiment — OR, if current evidence cannot support ANY honest publishable spine, emit `CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB` (never invent a fake spine).\n"
        "2. Papers are written for busy humans, not formal-proof checkers. Diagnose whether a human reader clearly grasps: (a) WHY the named closest prior breaks (`prior_failure_bite`), (b) the ONE unforgettable insight (`core_insight_clarity`), and (c) WHY our mechanism cleanly solves that failure regime (`scoped_verified_advantage`), versus whether accumulated reviewer patches created lawyer-prose scarring (`defensive_scarring`).\n"
        "3. Anti-Goodhart truthfulness bar: EVERY prior-failure or advantage claim MUST satisfy the 5-link causal chain: "
        "`Named Closest Prior (first state where it DOES work) -> Exact Failure Regime/Assumption -> Verified Evidence/Control in this paper -> Our Mechanism -> Scope Boundary`. "
        "Penalize hype adjectives (`naive`, `weak`, `compelling`, `transformative`), unmatched-budget claims, omitting opponent strengths, or uncited attributions.\n"
        "4. Every `amputate_list` item and every `reframe_options` path MUST cite concrete `evidence_refs` (Table/Section/RESULTS key), explicit `claims_cut`, and honest `soundness_risk`. Provide 2 genuinely distinct `reframe_options` whenever `patch_verdict == \"STOP_PATCHING_REBUILD_SPINE\"` (e.g., Option A = 0-GPU clean surgery; Option B = high-leverage ambition bet or alternative conceptual lens).\n"
        f"{focus_line}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"patch_verdict": "STOP_PATCHING_REBUILD_SPINE|LOCAL_FIX_OK|CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB", '
        '"verdict_reason": "1-2 sentence direct structural verdict", '
        '"human_reader_verdict": {"prior_failure_bite": 1-6, "core_insight_clarity": 1-6, "scoped_verified_advantage": 1-6, "defensive_scarring": "low|medium|high", "scarring_quotes": ["exact verbatim lawyer-patch or zombie-scaffold quote"], "coffee_test_one_liner": "1-sentence insight a human recalls tomorrow"}, '
        '"amputate_list": [{"what_to_cut": "...", "where_it_lives": "...", "why_patching_hurts_spine": "...", "claims_cut": ["..."], "exhibits_changed": ["..."], "evidence_refs": ["..."], "soundness_risk": "..."}], '
        '"reframe_options": [{"label": "...", "kind": "zero_gpu_surgery|ambition_upgrade|alternative_lens", "proposed_title": "...", "one_line_spine": "Closest Prior Failure -> Core Insight -> Mechanism -> Verified Payoff (Scope)", "claims_kept": ["..."], "claims_cut": ["..."], "exhibit_reorg": ["..."], "evidence_refs": ["..."], "soundness_risk": "...", "realistic_ceiling_6": 1-6}], '
        '"high_leverage_bets": [{"action": "...", "compute_cost": "...", "unlocks_claim": "...", "ceiling_jump": "...", "vs_amputate_tradeoff": "..."}], '
        '"amputation_manifest": {"safe_story_stage_cuts": ["..."], "preserved_failure_regimes": ["..."]}, '
        '"sources_consulted": []}\n\n'
        f"{aux_blk}--- MANUSCRIPT ---\n{text}\n--- END ---"
    )


def validate_advisor_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    """Fail-closed schema validation for bird's-eye advisor JSON (strict types, enums & uniqueness)."""
    if not isinstance(parsed, dict):
        return False, {}, "advisor response is not a valid JSON object"
    raw_pv = parsed.get("patch_verdict")
    if not isinstance(raw_pv, str) or (pv := raw_pv.strip().upper()) not in ADVISOR_VERDICTS:
        return False, {}, f"invalid `patch_verdict`: {raw_pv!r} (expected one of {ADVISOR_VERDICTS})"
    ok_r, reason = _strict_str(parsed.get("verdict_reason"), lim=1_200, required=True)
    if not ok_r:
        return False, {}, "missing or non-string `verdict_reason`"
    hrv = parsed.get("human_reader_verdict")
    if not isinstance(hrv, dict):
        return False, {}, "missing or non-object `human_reader_verdict`"
    scores: dict[str, float] = {}
    for sk in ("prior_failure_bite", "core_insight_clarity", "scoped_verified_advantage"):
        if not _is_score_6(hrv.get(sk)):
            return False, {}, f"invalid 1-6 score for `human_reader_verdict.{sk}`: {hrv.get(sk)!r}"
        scores[sk] = round(float(hrv[sk]), 2)
    raw_sc = hrv.get("defensive_scarring")
    if not isinstance(raw_sc, str) or (scars := raw_sc.strip().lower()) not in _SCAR_LEVELS:
        return False, {}, f"invalid `defensive_scarring`: {raw_sc!r}"
    ok_c, coffee = _strict_str(hrv.get("coffee_test_one_liner"), lim=800, required=True)
    if not ok_c:
        return False, {}, "missing or non-string `human_reader_verdict.coffee_test_one_liner`"
    ok_sq, sq_list = _strict_str_list(hrv.get("scarring_quotes", []), max_items=6, item_lim=240)
    if not ok_sq:
        return False, {}, "malformed `human_reader_verdict.scarring_quotes`: expected list of strings"

    raw_amp, raw_ref, raw_bets = parsed.get("amputate_list"), parsed.get("reframe_options"), parsed.get("high_leverage_bets")
    if not isinstance(raw_amp, list) or not isinstance(raw_ref, list) or not isinstance(raw_bets, list):
        return False, {}, "`amputate_list`, `reframe_options`, and `high_leverage_bets` must all be JSON lists"

    amputates: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_amp, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `amputate_list[{idx}]`: expected object"
        ok_w, what = _strict_str(it.get("what_to_cut"), lim=800, required=True)
        ok_wh, where = _strict_str(it.get("where_it_lives"), lim=400, required=True)
        ok_why, why = _strict_str(it.get("why_patching_hurts_spine"), lim=1_200, required=True)
        ok_sr, srisk = _strict_str(it.get("soundness_risk"), lim=1_000, required=True)
        ok_er, ev_refs = _strict_str_list(it.get("evidence_refs"), required_nonempty=True)
        ok_cc, c_cut = _strict_str_list(it.get("claims_cut", []))
        ok_ex, ex_ch = _strict_str_list(it.get("exhibits_changed", []))
        if not (ok_w and ok_wh and ok_why and ok_sr and ok_er and ok_cc and ok_ex):
            return False, {}, f"malformed `amputate_list[{idx}]`: requires strict strings + non-empty `evidence_refs` and `soundness_risk`"
        amputates.append({
            "what_to_cut": what, "where_it_lives": where, "why_patching_hurts_spine": why,
            "claims_cut": c_cut, "exhibits_changed": ex_ch, "evidence_refs": ev_refs, "soundness_risk": srisk,
        })

    reframes, seen_titles, seen_spines = [], set(), set()
    for idx, it in enumerate(raw_ref, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `reframe_options[{idx}]`: expected object"
        ok_l, label = _strict_str(it.get("label"), lim=200, required=False)
        raw_k = it.get("kind")
        if not isinstance(raw_k, str) or (kind := raw_k.strip().lower()) not in _REFRAME_KINDS:
            return False, {}, f"invalid `reframe_options[{idx}].kind`: {raw_k!r} (expected one of {_REFRAME_KINDS})"
        ok_t, title = _strict_str(it.get("proposed_title"), lim=400, required=True)
        ok_sp, spine = _strict_str(it.get("one_line_spine"), lim=1_200, required=True)
        ok_sr, srisk = _strict_str(it.get("soundness_risk"), lim=1_000, required=True)
        ok_er, ev_refs = _strict_str_list(it.get("evidence_refs"), required_nonempty=True)
        ok_ck, c_kept = _strict_str_list(it.get("claims_kept", []))
        ok_cc, c_cut = _strict_str_list(it.get("claims_cut", []))
        ok_ex, ex_re = _strict_str_list(it.get("exhibit_reorg", []))
        if not (ok_l and ok_t and ok_sp and ok_sr and ok_er and ok_ck and ok_cc and ok_ex):
            return False, {}, f"malformed `reframe_options[{idx}]`: strict string fields, `evidence_refs`, and `soundness_risk` are required"
        if not _is_score_6(it.get("realistic_ceiling_6")):
            return False, {}, f"invalid `reframe_options[{idx}].realistic_ceiling_6`: {it.get('realistic_ceiling_6')!r}"
        seen_titles.add(title.lower())
        seen_spines.add(spine.lower())
        reframes.append({
            "label": label or f"Option {idx}", "kind": kind, "proposed_title": title, "one_line_spine": spine,
            "claims_kept": c_kept, "claims_cut": c_cut, "exhibit_reorg": ex_re, "evidence_refs": ev_refs,
            "soundness_risk": srisk, "realistic_ceiling_6": round(float(it["realistic_ceiling_6"]), 2),
        })
    if pv == "STOP_PATCHING_REBUILD_SPINE":
        if len(reframes) < 2:
            return False, {}, "`STOP_PATCHING_REBUILD_SPINE` requires >= 2 distinct `reframe_options`"
        if len(seen_titles) < 2 or len(seen_spines) < 2:
            return False, {}, "`STOP_PATCHING_REBUILD_SPINE` `reframe_options` must have distinct titles and spines"

    bets: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_bets[:3], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `high_leverage_bets[{idx}]`: expected object"
        ok_a, act = _strict_str(it.get("action"), lim=800, required=True)
        ok_co, cost = _strict_str(it.get("compute_cost"), lim=300, required=False)
        ok_u, unl = _strict_str(it.get("unlocks_claim"), lim=600, required=False)
        ok_j, jmp = _strict_str(it.get("ceiling_jump"), lim=300, required=False)
        ok_tr, trd = _strict_str(it.get("vs_amputate_tradeoff"), lim=800, required=False)
        if not (ok_a and ok_co and ok_u and ok_j and ok_tr):
            return False, {}, f"malformed `high_leverage_bets[{idx}]`: expected string fields with non-empty `action`"
        bets.append({"action": act, "compute_cost": cost, "unlocks_claim": unl, "ceiling_jump": jmp, "vs_amputate_tradeoff": trd})

    raw_man = parsed.get("amputation_manifest")
    if not isinstance(raw_man, dict):
        return False, {}, "missing or non-object `amputation_manifest`"
    ok_sc, sc_cuts = _strict_str_list(raw_man.get("safe_story_stage_cuts", []))
    ok_pf, pf_reg = _strict_str_list(raw_man.get("preserved_failure_regimes", []))
    if not (ok_sc and ok_pf):
        return False, {}, "malformed `amputation_manifest`: expected lists of strings"
    ok_src, srcs = _strict_str_list(parsed.get("sources_consulted", []), max_items=15, item_lim=240)
    if not ok_src:
        return False, {}, "malformed `sources_consulted`: expected list of strings"

    cleaned = {
        "patch_verdict": pv, "verdict_reason": reason,
        "human_reader_verdict": {**scores, "defensive_scarring": scars, "scarring_quotes": sq_list, "coffee_test_one_liner": coffee},
        "amputate_list": amputates, "reframe_options": reframes, "high_leverage_bets": bets,
        "amputation_manifest": {"safe_story_stage_cuts": sc_cuts, "preserved_failure_regimes": pf_reg},
        "sources_consulted": srcs,
    }
    return True, cleaned, ""


def format_advisor_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20 physical-line bird's-eye strategist digest."""
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    adv = payload.get("advisor") if isinstance(payload.get("advisor"), dict) else {}
    hrv = adv.get("human_reader_verdict") if isinstance(adv.get("human_reader_verdict"), dict) else {}
    pv = _one_line(payload.get("consensus_verdict") or adv.get("patch_verdict") or ("DRY_RUN" if payload.get("dry_run") else "ERROR"), 48)
    lines = [
        f"ADVISOR_DIGEST [{ok_lbl}] verdict={pv} "
        f"bite={_one_line(hrv.get('prior_failure_bite', '?'), 6)}/6 "
        f"insight={_one_line(hrv.get('core_insight_clarity', '?'), 6)}/6 "
        f"adv={_one_line(hrv.get('scoped_verified_advantage', '?'), 6)}/6 "
        f"scars={_one_line(hrv.get('defensive_scarring', '?'), 10)}"
    ]
    if payload.get("verdict_divergence"):
        lines.append(f"DIVERGENCE: dual strategists disagreed ({_one_line(payload.get('divergence_summary'), 130)})")
    if payload.get("error"):
        lines.append(f"  ERROR: {_one_line(payload['error'], 180)}")
    if adv.get("verdict_reason"):
        lines.append(f"  REASON: {_one_line(adv['verdict_reason'], 180)}")
    if hrv.get("coffee_test_one_liner"):
        lines.append(f"  COFFEE: {_one_line(hrv['coffee_test_one_liner'], 180)}")
    for item in (adv.get("amputate_list") or [])[:2]:
        if isinstance(item, dict):
            lines.append(f"  CUT [{_one_line(item.get('where_it_lives') or '-', 34)}]: {_one_line(item.get('what_to_cut'), 78)} — {_one_line(item.get('why_patching_hurts_spine'), 72)}")
    for opt in (adv.get("reframe_options") or [])[:2]:
        if isinstance(opt, dict):
            lines.append(f"  SPINE [{_one_line(opt.get('kind'), 16)}|ceil={_one_line(opt.get('realistic_ceiling_6'), 5)}/6]: {_one_line(opt.get('proposed_title'), 66)} :: {_one_line(opt.get('one_line_spine'), 84)}")
    for bet in (adv.get("high_leverage_bets") or [])[:2]:
        if isinstance(bet, dict):
            lines.append(f"  BET [{_one_line(bet.get('compute_cost') or '?', 22)} -> {_one_line(bet.get('ceiling_jump') or '?', 18)}]: {_one_line(bet.get('action'), 110)}")
    if pv == "STOP_PATCHING_REBUILD_SPINE":
        lines.append("  NEXT: Stop local caveat edits; pick a spine, rebuild §1-§4, then verify via `rds polish-check --stage story`.")
    elif pv == "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB":
        lines.append("  NEXT: Pause manuscript edits and return to `research-gate` to fix the missing scientific core.")
    footer = f"FULL_REPORT: {_one_line(out_dir)}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"


def run_advisor(
    target: Path,
    *,
    out_dir: Path,
    venue: str = "ICML",
    model: str = "",
    cross_family: bool = False,
    cross_model: str = "",
    effort: str = "high",
    focus: str = "",
    prior_summary: Path | None = None,
    pdf_path: Path | None = None,
    audit_summary: str | Path | None = None,
    timeout: int = 600,
    runner=None,
    dry_run: bool = False,
    single_file: bool = False,
    history_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute isolated bird's-eye strategic review (1 call default, optional --cross-family divergence)."""
    rp = _load_pw("review_panel")
    out_dir.mkdir(parents=True, exist_ok=True)
    primary = rds_profile.role_model(model, skill="paper-write") if model else rds_profile.role_model("cross-family-reviewer", skill="paper-write")
    slots: list[tuple[str, str]] = [("primary", primary)]
    lineage_info = None
    if cross_family:
        cm = cross_model or rds_profile.role_model("independent-reviewer", skill="paper-write")
        l1, l2, indep, warn = rp._check_cross_family_lineage(primary, cm)
        lineage_info = {"primary_model": primary, "cross_model": cm, "primary_lineage": l1, "cross_lineage": l2, "independent": indep, "warning": warn}
        slots.append(("cross_family", cm))

    ctx = collect_advisor_context(target, prior_summary=prior_summary, audit_summary=audit_summary, single_file=single_file, history_dir=history_dir)
    resolved = Path(ctx["resolved_target"])
    with rds_profile.isolated_temp_dir("rds_iso_advisor_") as iso_dir:
        mb = rp.prepare_blank_bundle(resolved, out_dir=iso_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=True, single_file=single_file)
        text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        if len(text) > 120_000:
            text = text[:120_000] + "\n\n[TRUNCATED]"
        page_imgs = list(mb.get("page_images") or [])
        prompt = build_advisor_prompt(text, venue=venue, focus=focus, page_images=page_imgs, ctx=ctx)
        base_meta: dict[str, Any] = {
            "mode": "advisor", "isolated_cwd": True, "resolved_target": str(resolved),
            "manuscript_sha": str(mb["manuscript_sha256"]), "figures_sha256": str(mb.get("figures_sha256") or ""),
            "rendered_pages": len(page_imgs), "sources": list(mb["source_files"]),
            "context_meta": {
                "evidence_files": ctx["evidence_files"], "blueprint": ctx["blueprint_meta"],
                "history": ctx["history_meta"], "audit_summary_embedded": bool(ctx["audit_summary"]),
            },
            "lineage": lineage_info,
        }
        if dry_run:
            res = {**base_meta, "dry_run": True, "ok": True, "models": [m for _, m in slots], "prompt_chars": len(prompt)}
            (out_dir / "advisor_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return res

        strategists: list[dict[str, Any]] = []
        for slot_name, mdl in slots:
            ok, parsed, raw, actual_mdl, diag = rp._call_reviewer_json(
                prompt, cwd=iso_dir, model=mdl, effort=effort, out_file=out_dir / f"advisor_{slot_name}.json", timeout=timeout, runner=runner,
            )
            if ok and parsed is not None:
                v_ok, cleaned, v_err = validate_advisor_payload(parsed)
                if v_ok:
                    strategists.append({"slot": slot_name, "ok": True, "requested_model": mdl, "model_used": actual_mdl, "advisor": cleaned, **({"diagnostic": diag} if diag else {})})
                else:
                    strategists.append({"slot": slot_name, "ok": False, "requested_model": mdl, "model_used": actual_mdl, "error": f"schema_validation_failed: {v_err}", "raw_excerpt": raw[:300]})
            else:
                strategists.append({"slot": slot_name, "ok": False, "requested_model": mdl, "model_used": actual_mdl, "error": diag or raw[:300]})

    valid = [s for s in strategists if s.get("ok")]
    if not valid:
        err = "; ".join(f"{s['slot']}: {s.get('error', 'failed')}" for s in strategists)
        res = {**base_meta, "ok": False, "error": err, "consensus_verdict": "", "verdict_divergence": False, "advisor": {}, "strategists": strategists}
        (out_dir / "advisor_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return res

    verdicts = [s["advisor"]["patch_verdict"] for s in valid]
    consensus = max(verdicts, key=lambda v: _VERDICT_PRIORITY.get(v, 0))
    diverged = len(set(verdicts)) > 1
    lead = next((s for s in valid if s["advisor"]["patch_verdict"] == consensus), valid[0])
    div_sum = ", ".join(f"{s['slot']}={s['advisor']['patch_verdict']}" for s in valid) if diverged else ""
    res = {
        **base_meta, "ok": len(valid) == len(slots) if cross_family else True,
        "valid_strategists": len(valid), "requested_strategists": len(slots),
        "consensus_verdict": consensus, "verdict_divergence": diverged, "divergence_summary": div_sum,
        "advisor": lead["advisor"], "strategists": strategists,
    }
    (out_dir / "advisor_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    rrl = _load_pw("review_rubric_lib")
    if dup := rrl.find_duplicate_singleton_flag(raw_argv, _SINGLETON_FLAGS):
        print(f"rds review --mode advisor: {dup}", file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser(description="Bird's-eye paper strategist (`rds review --mode advisor`).")
    ap.add_argument("target", nargs="?", type=Path, default=None, help="Manuscript directory, .tex, .pdf, or blueprint .md")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--venue", default="ICML")
    ap.add_argument("--model", default="")
    ap.add_argument("--cross-family", "--cross", dest="cross_family", action="store_true")
    ap.add_argument("--cross-model", default="")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--focus", default="")
    ap.add_argument("--prior-summary", type=Path, default=None)
    ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--audit-summary", type=Path, default=None)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--single-file", action="store_true")
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--dry-run", "--prepare-only", dest="dry_run", action="store_true")
    args = ap.parse_args(raw_argv)
    ws = rds_workspace.discover_workspace(args.target)
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else (args.target.resolve() if (args.target and args.target.is_dir()) else Path(ws["project_root"]))
    eff = args.target if args.target is not None else (Path(ws["main_tex"]) if ws.get("main_tex") else pdir)
    if not eff.exists():
        print(f"rds review --mode advisor: target does not exist: {eff}", file=sys.stderr)
        return 2
    out_dir = args.out_dir or rds_workspace.make_run_dir(pdir, "advisor")
    try:
        res = run_advisor(
            eff, out_dir=out_dir, venue=args.venue, model=args.model, cross_family=args.cross_family, cross_model=args.cross_model,
            effort=args.effort, focus=args.focus, prior_summary=args.prior_summary, pdf_path=args.pdf, audit_summary=args.audit_summary,
            timeout=args.timeout, dry_run=args.dry_run, single_file=args.single_file,
        )
    except (ValueError, OSError) as exc:
        print(f"rds review --mode advisor: {exc}", file=sys.stderr)
        return 2
    print(format_advisor_compact(res, out_dir=out_dir), end="") if args.compact else print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if (args.dry_run or res.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
