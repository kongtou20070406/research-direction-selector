"""Bird's-eye paper strategist (`rds.doc.review_advisor`) wired to `.rds/state.json` <=4 promoted slots & probes.

Unifies `rds_paper_advisor.py` using `rds.kernel.{fs, profile, state, workspace}`, `rds.memory.taste`,
and `rds.doc.{review_core, review_triage}` without reverse dependencies.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from rds.doc import review_core as _core
from rds.doc import review_triage as _triage
from rds.doc import tex_parse
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile
from rds.kernel import state as _state
from rds.kernel import workspace as _ws

sys.dont_write_bytecode = True

_PREFLIGHT_SKIP_DIRS = tex_parse.EXCLUDED_TEX_DIRS | {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist"}
ADVISOR_VERDICTS = (
    "LOCAL_FIX_OK", "KEEP_SPINE_CALIBRATE_CLAIMS", "STOP_PATCHING_REBUILD_SPINE",
    "UPGRADE_METHOD_OR_THEORY_FIRST", "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB",
)
CONSENSUS_ONLY_VERDICTS = ("DIVERGED_NEEDS_HUMAN",)
_TAXONOMY_STATUSES = ("established_prior_excluded", "verified_active", "unsupported_claim", "decorative_bloat", "unknown")
_SCAR_LEVELS = ("low", "medium", "high")
_REFRAME_KINDS = ("zero_gpu_surgery", "ambition_upgrade", "alternative_lens")
_MAX_AUX_BYTES = 512 * 1024
_MAX_PRIOR_BYTES = 2 * 1024 * 1024
_MAX_MANUSCRIPT_BYTES = 8 * 1024 * 1024
_MAX_PDF_BYTES = 50 * 1024 * 1024
_MAX_PDF_PAGES = 60
_SINGLETON_FLAGS = frozenset({
    "--mode", "--out-dir", "--prior-summary", "--audit-summary", "--model", "--cross-model",
    "--timeout", "--idle-timeout", "--venue", "--effort", "--pdf", "--focus",
})
_SENSITIVE_KEY_RE = re.compile(r"(?:^|[_-])(api[_-]?key|secret|token|password|passwd|private[_-]?key|access[_-]?key|auth)$", re.I)
_EXTRA_SECRET_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    r"|\b(?:glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|AWS_SECRET_ACCESS_KEY\s*=\s*[^\s\"']{12,})\b"
    r"|(?i:\b(?:api[_-]?key|secret[_-]?key|private[_-]?key|password|passwd|auth[_-]?token|access[_-]?key)\b\s*[:=]\s*['\"]?[^\s\"',}\]]{4,}['\"]?)"
)


def _is_score_6(v: Any) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or (isinstance(v, int) and abs(v) > 10**18):
        return False
    try:
        return math.isfinite(float(v)) and 1.0 <= float(v) <= 6.0
    except OverflowError:
        return False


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
    return (False, "") if (required and not s) else (True, s)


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
    return (False, []) if (required_nonempty and not out) else (True, out)


def _scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("<REDACTED_SECRET>" if (isinstance(k, str) and _SENSITIVE_KEY_RE.search(k.strip())) else _scrub_json_obj(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_json_obj(x) for x in obj]
    return obj


def scrub_sensitive_bytes(raw: bytes, *, is_json: bool = False) -> tuple[bytes, int]:
    b1, n1 = _core.scrub_bundle_bytes(raw)
    try:
        txt = b1.decode("utf-8-sig")
    except UnicodeDecodeError:
        return b1, n1
    n2 = 0
    if is_json:
        try:
            obj = json.loads(txt)
            new_txt = json.dumps(_scrub_json_obj(obj), ensure_ascii=False)
            if new_txt != json.dumps(obj, ensure_ascii=False):
                n2 += 1
            txt = new_txt
        except ValueError:
            pass
    txt, n3 = _EXTRA_SECRET_RE.subn("<REDACTED_SECRET>", txt)
    bf, n4 = _core.scrub_bundle_bytes(txt.encode("utf-8"))
    return bf, n1 + n2 + n3 + n4


def _safe_read_bounded(
    path: Path, *, max_chars: int, max_bytes: int = _MAX_AUX_BYTES,
    allowed_roots: tuple[Path, ...] | None = None, is_json: bool = False,
) -> tuple[str, str, str]:
    try:
        _fs.assert_no_symlink_or_reparse(path)
        rp = path.expanduser().resolve(strict=True)
    except (OSError, ValueError) as exc:
        return "", "", f"refused or unreadable path ({path}): {exc}"
    if not rp.is_file():
        return "", "", f"not a regular file: {path}"
    if allowed_roots is not None and not any(rp.is_relative_to(ar) for ar in allowed_roots):
        return "", "", f"path outside allowed project/paper roots: {path}"
    try:
        st = rp.stat()
        if st.st_size > max_bytes:
            return "", "", f"file exceeds {max_bytes}-byte limit ({st.st_size}): {path}"
        raw = rp.read_bytes()
    except OSError as exc:
        return "", "", f"cannot read file ({path}): {exc}"
    if b"\x00" in raw:
        return "", "", f"refusing binary file with NUL bytes: {path}"
    scrubbed, _ = scrub_sensitive_bytes(raw, is_json=is_json)
    txt = scrubbed.decode("utf-8-sig", errors="replace").strip()
    return (txt[:max_chars].rstrip() + "\n[TRUNCATED]" if len(txt) > max_chars else txt), hashlib.sha256(scrubbed).hexdigest()[:16], ""


def format_state_slots_context(proj_root: Path) -> tuple[dict[str, Any], str]:
    """Project `.rds/state.json` <=4 promoted slots (★/☆/△), anonymous delta probes, and tombstones (✗)."""
    st = _state.load_state(proj_root)
    slots = st.get("slots") if isinstance(st.get("slots"), dict) else {}
    named = [x for x in (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or [])) if isinstance(x, dict)][:4]
    probes = [p for p in (st.get("anonymous_probes") or []) if isinstance(p, dict)][-8:]
    tombs = [t for t in (st.get("tombstones") or []) if isinstance(t, dict)][-6:]
    glossary = _state.render_active_glossary(st, max_tombstones=4)
    lines: list[str] = []
    if named:
        lines.append(f"Active promoted slots ({len(named)}/4):")
        for item in named:
            sym, hname = item.get("slot", ""), item.get("human_name") or item.get("public_name") or item.get("machine_id")
            eref = item.get("evidence_ref") or ""
            lines.append(f"  - {sym} {hname} (ref={eref})")
    if probes:
        lines.append(f"Anonymous delta probes ({len(probes)} — do NOT invent names for these):")
        for pr in probes[-4:]:
            tag = pr.get("ephemeral_tag") or "#"
            delta = pr.get("human_delta_phrase") or str(pr.get("config_diff") or "")[:80]
            md = f" -> {pr['metric_delta']}" if pr.get("metric_delta") else ""
            lines.append(f"  - {tag} ★ + {delta}{md}")
    if tombs:
        lines.append("Mechanism tombstones (do NOT retry without reopen condition):")
        for tb in tombs:
            lines.append(f"  - ✗ {tb.get('mechanism_class')}: {str(tb.get('human_summary') or '')[:90]}")
    snapshot = {
        "state_rev": int(st.get("state_rev") or 0),
        "named_slots": [{"slot": x.get("slot", ""), "tier": x.get("tier", ""), "human_name": x.get("human_name", ""), "machine_id": x.get("machine_id", ""), "evidence_ref": x.get("evidence_ref", "")} for x in named],
        "anonymous_probe_count": len(probes),
        "anonymous_probes": [{"tag": p.get("ephemeral_tag", ""), "delta": p.get("human_delta_phrase", ""), "metric_delta": p.get("metric_delta", "")} for p in probes[-4:]],
        "tombstone_count": len(tombs),
        "glossary": glossary,
    }
    return snapshot, "\n".join(lines)[:1_800]


def _summarize_prior_panel(obj: dict[str, Any], *, max_chars: int = 3_500) -> str:
    tri = obj.get("triage") if isinstance(obj.get("triage"), dict) else {}
    sb = obj.get("scoreboard") if isinstance(obj.get("scoreboard"), dict) else (tri.get("scoreboard") if isinstance(tri.get("scoreboard"), dict) else {})
    stall = tri.get("same_claim_stall") if isinstance(tri.get("same_claim_stall"), dict) else {}
    pacc = tri.get("patch_accumulation") if isinstance(tri.get("patch_accumulation"), dict) else {}
    lines = [f"mode={_one_line(obj.get('mode', '?'), 24)} consensus_score_6={_one_line(obj.get('consensus_score_6', sb.get('overall_score_6', '?')), 12)} decision_state={_one_line(tri.get('decision_state', sb.get('decision_state', '?')), 36)} escalation={_one_line(sb.get('escalation_needed', 'none'), 24)}"]
    raw_er = sb.get("escalation_reasons") if isinstance(sb.get("escalation_reasons"), list) else (tri.get("escalation_reasons") if isinstance(tri.get("escalation_reasons"), list) else [])
    if esc_rs := [_one_line(x, 180) for x in raw_er if isinstance(x, str) and x.strip()]:
        lines.append("escalation_reasons: " + " | ".join(esc_rs[:2]))
    if stall.get("same_claim_stall") is True:
        mc = stall.get("matched_claims") if isinstance(stall.get("matched_claims"), list) else []
        lines.append("same_claim_stall=TRUE matched=" + "; ".join(_one_line(x, 120) for x in mc[:3] if isinstance(x, str)))
    if pacc.get("triggered") is True:
        lines.append(f"patch_accumulation=TRUE raw_majors={pacc.get('raw_major_evidence')} narrow_majors={pacc.get('narrow_majors')}")
    eb_raw = tri.get("evidence_blockers") if isinstance(tri.get("evidence_blockers"), list) else []
    if ev_blk := [b for b in eb_raw if isinstance(b, dict)]:
        lines.append(f"open_evidence_blockers ({len(ev_blk)}):")
        lines.extend(f"  - [{_one_line(b.get('severity_given') or b.get('severity', '?'), 16)}/{_one_line(b.get('cheapest_fix') or '?', 20)}] threatens={_one_line(b.get('threatens'), 110)} :: {_one_line(b.get('issue'), 160)}" for b in ev_blk[:6])
    out = "\n".join(lines).strip()
    return out[:max_chars] + ("\n[TRUNCATED]" if len(out) > max_chars else "")


def collect_advisor_context(
    target: Path, *, prior_summary: Path | None = None, audit_summary: str | Path | None = None,
    single_file: bool = False, history_dir: Path | None = None,
) -> dict[str, Any]:
    resolved = _core.resolve_paper_root_target(target.expanduser().resolve(strict=True), single_file=single_file)
    paper_root = _triage.canonical_paper_root(resolved).resolve()
    ws = _ws.discover_workspace(paper_root, include_git=False)
    ws_proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else paper_root
    proj_root = ws_proj if paper_root.is_relative_to(ws_proj) else paper_root
    parent_root = paper_root.parent.resolve() if paper_root.parent != paper_root else paper_root
    if proj_root == paper_root and any((parent_root / mk).exists() for mk in (".git", "GOAL.md", "program.json", ".rds")):
        proj_root = parent_root
    roots = tuple(dict.fromkeys((paper_root, proj_root)))
    hist_root = (history_dir or (Path.home() / ".rds" / "review_history")).expanduser().resolve()
    prior_roots = tuple(dict.fromkeys((*roots, hist_root)))

    ev_cands: list[Path] = [proj_root / "RESULTS.json", paper_root / "RESULTS.json", paper_root / "results" / "number_provenance.json", proj_root / "results" / "number_provenance.json", paper_root / "number_provenance.json"]
    if (pg_path := paper_root / "paper_gate.json").exists():
        pg_txt, _, pg_err = _safe_read_bounded(pg_path, max_chars=64_000, allowed_roots=roots, is_json=True)
        if not pg_err and pg_txt:
            try:
                pg_obj = json.loads(pg_txt)
                raw_ev = (((pg_obj.get("semantic") or {}).get("evidence") or {}).get("files") or []) if isinstance(pg_obj, dict) else []
                ev_cands.extend(paper_root / rf.strip() for rf in raw_ev if isinstance(rf, str) and rf.strip())
            except ValueError:
                pass
    ev_blocks, ev_meta, seen_p = [], [], set()
    for cand in ev_cands:
        if not cand.exists():
            continue
        txt, sha, err = _safe_read_bounded(cand, max_chars=2_200, allowed_roots=roots, is_json=cand.suffix.lower() == ".json")
        if err or not txt or (rc := cand.resolve()) in seen_p:
            continue
        seen_p.add(rc)
        rel = rc.relative_to(proj_root).as_posix() if rc.is_relative_to(proj_root) else rc.name
        ev_meta.append({"file": rel, "sha256": sha, "chars": len(txt)})
        ev_blocks.append(f"[{rel} sha256={sha}]\n{txt}")
        if sum(len(b) for b in ev_blocks) >= 4_400:
            break

    bp_text, bp_meta = "", None
    bp_cands = [paper_root / "blueprint.md", proj_root / "blueprint.md"]
    for d in (paper_root, paper_root / "plans", proj_root, proj_root / "plans"):
        if d.is_dir():
            bp_cands.extend(sorted(d.glob("*blueprint*.md")))
    for cand in bp_cands:
        if cand.exists():
            txt, sha, err = _safe_read_bounded(cand, max_chars=2_200, allowed_roots=roots)
            if not err and txt:
                rc = cand.resolve()
                rel = rc.relative_to(proj_root).as_posix() if rc.is_relative_to(proj_root) else rc.name
                bp_meta, bp_text = {"file": rel, "sha256": sha, "chars": len(txt)}, f"[{rel} sha256={sha}]\n{txt}"
                break

    hist_text, hist_meta = "", None
    if prior_summary is not None:
        raw_h, sha_h, err_h = _safe_read_bounded(prior_summary, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=True)
        if err_h:
            raise ValueError(f"invalid --prior-summary: {err_h}")
        obj = json.loads(raw_h)
        if not isinstance(obj, dict):
            raise ValueError(f"invalid --prior-summary ({prior_summary}): expected JSON object")
        hist_text, hist_meta = _summarize_prior_panel(obj), {"file": prior_summary.name, "sha256": sha_h, "chars": len(raw_h)}
    else:
        p_cand = Path(ws["latest_panel"]) if (ws.get("latest_panel") and Path(ws["latest_panel"]).is_file()) else None
        if p_cand is None and (paper_root / ".rds").is_dir():
            panels = sorted((paper_root / ".rds").rglob("panel_summary.json"), key=lambda x: x.stat().st_mtime, reverse=True)
            p_cand = panels[0] if panels else None
        if p_cand is not None:
            raw_h, sha_h, err_h = _safe_read_bounded(p_cand, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=True)
            if not err_h and raw_h:
                try:
                    if isinstance(obj := json.loads(raw_h), dict):
                        hist_text, hist_meta = _summarize_prior_panel(obj), {"file": p_cand.name, "sha256": sha_h, "chars": len(hist_text)}
                except ValueError:
                    pass
        if not hist_text and isinstance(disk_hist := _triage.load_review_history(paper_root, history_dir=history_dir), dict):
            hist_text = _summarize_prior_panel(disk_hist)
            hist_meta = {"file": "review_history", "sha256": hashlib.sha256(hist_text.encode("utf-8")).hexdigest()[:16], "chars": len(hist_text)}

    aud_blk = ""
    if isinstance(audit_summary, Path):
        raw_a, _, err_a = _safe_read_bounded(audit_summary, max_chars=64_000, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=audit_summary.suffix.lower() == ".json")
        if err_a:
            raise ValueError(f"invalid --audit-summary: {err_a}")
        aud_blk = _core.format_audit_summary(raw_a)
    elif audit_summary:
        raw_s, _ = scrub_sensitive_bytes(str(audit_summary).encode("utf-8"))
        aud_blk = _core.format_audit_summary(raw_s.decode("utf-8", errors="replace"))

    state_snap, state_text = format_state_slots_context(proj_root)
    return {
        "resolved_target": str(resolved), "paper_root": str(paper_root), "project_root": str(proj_root),
        "evidence_text": "\n\n".join(ev_blocks)[:3_800], "evidence_files": ev_meta,
        "blueprint_text": bp_text, "blueprint_meta": bp_meta,
        "history_text": hist_text, "history_meta": hist_meta,
        "audit_summary": aud_blk, "state_snapshot": state_snap, "state_text": state_text,
    }


def build_advisor_prompt(
    text: str, *, venue: str = "ICML", focus: str = "", page_images: list[str] | None = None,
    ctx: dict[str, Any] | None = None, deadline_freeze: bool = False,
) -> str:
    ctx = ctx or {}
    vis = f"Rendered pages staged ({', '.join(page_images[:12])}); inspect figures/tables visually.\n" if page_images else ""
    taste_blk = f"\nScientific Taste Constitution:\n{tb}\n" if (tb := _core.build_taste_block(compact=True, anchor_limit=2)) else ""
    aux: list[str] = []
    if ctx.get("state_text"):
        aux.append(f"--- ACTIVE EXPERIMENT SLOTS (<=4 NAMED) & ANONYMOUS PROBES ---\n{ctx['state_text']}\n--- END STATE SLOTS ---")
    if ctx.get("evidence_text"):
        aux.append(f"--- VERIFIED EVIDENCE LEDGER (SHA-stamped) ---\n{ctx['evidence_text']}\n--- END EVIDENCE LEDGER ---")
    if ctx.get("blueprint_text"):
        aux.append(f"--- AUTHOR BLUEPRINT (AUTHOR INTENT ONLY — NOT VERIFIED EVIDENCE) ---\n{ctx['blueprint_text']}\n--- END BLUEPRINT ---")
    if ctx.get("history_text"):
        aux.append(f"--- PRIOR REVIEW HISTORY (SYMPTOM LOG) ---\n{ctx['history_text']}\n--- END HISTORY ---")
    if ctx.get("audit_summary"):
        aux.append(ctx["audit_summary"])
    aux_blk = ("\n\n" + "\n\n".join(aux)) if aux else ""
    mode_clause = (
        "Deadline-freeze mode: method/experiments are frozen; prefer honest framing/scope edits.\n" if deadline_freeze
        else "Open-research mode: check if simplifying the method, fixing a gap, or elevating the math object beats prose caveats.\n"
    )
    focus_clause = f"Extra strategic focus: {focus}\n" if focus else ""
    return (
        f"You are a Senior Co-Author and {venue} Area-Chair Strategist (NOT a hostile freeze referee).\n"
        f"{_core.REVIEWER_ENV_BOUNDARY}{vis}{_core.venue_tradition_clause(venue)}{_core.DETERMINISTIC_PRECEDENCE_CONTRACT}{taste_blk}"
        "Apply Taxonomy Honesty (`established_prior_excluded`, `verified_active`, `unsupported_claim`, `decorative_bloat`, `unknown`) "
        "and 5-way `patch_verdict` (`LOCAL_FIX_OK`, `KEEP_SPINE_CALIBRATE_CLAIMS`, `STOP_PATCHING_REBUILD_SPINE`, "
        "`UPGRADE_METHOD_OR_THEORY_FIRST`, `CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB`).\n"
        "Every prior-failure or advantage claim MUST satisfy the 5-link causal chain: `Named Closest Prior (where it DOES work) -> "
        "Exact Mechanism Breaking Point -> Proposed Minimal Change -> Verified Empirical Delta -> Preserved Failure Boundary` "
        "(flag homemade metaphorical buzzwords instead of standard terms).\n"
        f"{mode_clause}{focus_clause}"
        'Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n'
        '{"patch_verdict": "...", "verdict_reason": "...", '
        '"taxonomy_audit": [{"leg": "...", "status": "...", "citation": "...", "operator_channel": "...", "evidence_ref": "...", "headline_attribution_ok": true}], '
        '"human_reader_verdict": {"prior_failure_bite": 1-6, "core_insight_clarity": 1-6, "scoped_verified_advantage": 1-6, "defensive_scarring": "low|medium|high", "scarring_quotes": [], "coffee_test_one_liner": "..."}, '
        '"amputate_list": [{"what_to_cut": "...", "where_it_lives": "...", "why_patching_hurts_spine": "...", "claims_cut": [], "exhibits_changed": [], "evidence_refs": ["..."], "soundness_risk": "..."}], '
        '"reframe_options": [{"label": "...", "kind": "zero_gpu_surgery|ambition_upgrade|alternative_lens", "proposed_title": "...", "opening_hook_2sent": "...", "one_line_spine": "...", "claims_kept": [], "claims_cut": [], "exhibit_reorg": [], "evidence_refs": ["..."], "soundness_risk": "...", "realistic_ceiling_6": 1-6}], '
        '"high_leverage_bets": [{"action": "...", "compute_cost": "...", "unlocks_claim": "...", "ceiling_jump": "...", "vs_amputate_tradeoff": "..."}], '
        '"amputation_manifest": {"safe_story_stage_cuts": [], "preserved_failure_regimes": []}, "sources_consulted": []}\n\n'
        f"--- MANUSCRIPT ---\n{text}\n--- END MANUSCRIPT ---{aux_blk}"
    )


def validate_advisor_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    if not isinstance(parsed, dict):
        return False, {}, "advisor response is not a valid JSON object"
    raw_pv = parsed.get("patch_verdict")
    if not isinstance(raw_pv, str) or (pv := raw_pv.strip().upper()) not in ADVISOR_VERDICTS:
        return False, {}, f"invalid `patch_verdict`: {raw_pv!r}"
    ok_r, reason = _strict_str(parsed.get("verdict_reason"), lim=1_200, required=True)
    if not ok_r:
        return False, {}, "missing or non-string `verdict_reason`"
    hrv = parsed.get("human_reader_verdict")
    if not isinstance(hrv, dict):
        return False, {}, "missing or non-object `human_reader_verdict`"
    scores: dict[str, float] = {}
    for sk in ("prior_failure_bite", "core_insight_clarity", "scoped_verified_advantage"):
        if not _is_score_6(hrv.get(sk)):
            return False, {}, f"invalid 1-6 score for `human_reader_verdict.{sk}`"
        scores[sk] = round(float(hrv[sk]), 2)
    raw_sc = hrv.get("defensive_scarring")
    if not isinstance(raw_sc, str) or (scars := raw_sc.strip().lower()) not in _SCAR_LEVELS:
        return False, {}, f"invalid `defensive_scarring`: {raw_sc!r}"
    ok_c, coffee = _strict_str(hrv.get("coffee_test_one_liner"), lim=800, required=True)
    ok_sq, sq_list = _strict_str_list(hrv.get("scarring_quotes", []), max_items=6, item_lim=240)
    if not (ok_c and ok_sq):
        return False, {}, "invalid `coffee_test_one_liner` or `scarring_quotes`"
    raw_tax = parsed.get("taxonomy_audit")
    if not isinstance(raw_tax, list) or not (1 <= len(raw_tax) <= 12):
        return False, {}, "`taxonomy_audit` must contain 1..12 entries"
    tax_audit = []
    for idx, it in enumerate(raw_tax, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `taxonomy_audit[{idx}]`"
        raw_st = it.get("status")
        if not isinstance(raw_st, str) or (st_val := raw_st.strip().lower()) not in _TAXONOMY_STATUSES:
            return False, {}, f"invalid `taxonomy_audit[{idx}].status`: {raw_st!r}"
        ok_leg, leg = _strict_str(it.get("leg"), lim=300, required=True)
        ok_cit, cit = _strict_str(it.get("citation"), lim=300, required=(st_val == "established_prior_excluded"))
        ok_ch, chan = _strict_str(it.get("operator_channel"), lim=300, required=True)
        ok_er, ev_ref = _strict_str(it.get("evidence_ref"), lim=300, required=(st_val in ("verified_active", "unsupported_claim")))
        if not (ok_leg and ok_cit and ok_ch and ok_er) or type(it.get("headline_attribution_ok")) is not bool:
            return False, {}, f"malformed `taxonomy_audit[{idx}]`: strict strings & boolean required"
        tax_audit.append({"leg": leg, "status": st_val, "citation": cit, "operator_channel": chan, "evidence_ref": ev_ref, "headline_attribution_ok": it["headline_attribution_ok"]})
    raw_amp, raw_ref, raw_bets = parsed.get("amputate_list"), parsed.get("reframe_options"), parsed.get("high_leverage_bets")
    if not (isinstance(raw_amp, list) and isinstance(raw_ref, list) and isinstance(raw_bets, list)):
        return False, {}, "`amputate_list`, `reframe_options`, and `high_leverage_bets` must be lists"
    amputates = []
    for idx, it in enumerate(raw_amp, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `amputate_list[{idx}]`"
        o1, what = _strict_str(it.get("what_to_cut"), lim=800)
        o2, where = _strict_str(it.get("where_it_lives"), lim=400)
        o3, why = _strict_str(it.get("why_patching_hurts_spine"), lim=1_200)
        o4, srisk = _strict_str(it.get("soundness_risk"), lim=1_000)
        o5, ev_refs = _strict_str_list(it.get("evidence_refs"), required_nonempty=True)
        o6, c_cut = _strict_str_list(it.get("claims_cut", []))
        o7, ex_ch = _strict_str_list(it.get("exhibits_changed", []))
        if not all((o1, o2, o3, o4, o5, o6, o7)):
            return False, {}, f"malformed `amputate_list[{idx}]`"
        amputates.append({"what_to_cut": what, "where_it_lives": where, "why_patching_hurts_spine": why, "claims_cut": c_cut, "exhibits_changed": ex_ch, "evidence_refs": ev_refs, "soundness_risk": srisk})
    reframes, seen_titles, seen_spines = [], set(), set()
    for idx, it in enumerate(raw_ref, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `reframe_options[{idx}]`"
        raw_k = it.get("kind")
        if not isinstance(raw_k, str) or (kind := raw_k.strip().lower()) not in _REFRAME_KINDS:
            return False, {}, f"invalid `reframe_options[{idx}].kind`"
        o1, label = _strict_str(it.get("label"), lim=200, required=False)
        o2, title = _strict_str(it.get("proposed_title"), lim=400)
        o3, hook = _strict_str(it.get("opening_hook_2sent"), lim=500)
        o4, spine = _strict_str(it.get("one_line_spine"), lim=1_200)
        o5, srisk = _strict_str(it.get("soundness_risk"), lim=1_000)
        o6, ev_refs = _strict_str_list(it.get("evidence_refs"), required_nonempty=True)
        o7, c_kept = _strict_str_list(it.get("claims_kept", []))
        o8, c_cut = _strict_str_list(it.get("claims_cut", []))
        o9, ex_re = _strict_str_list(it.get("exhibit_reorg", []))
        if not all((o1, o2, o3, o4, o5, o6, o7, o8, o9)) or len(hook.split()) > 65 or not _is_score_6(it.get("realistic_ceiling_6")):
            return False, {}, f"malformed `reframe_options[{idx}]`"
        seen_titles.add(title.lower()); seen_spines.add(spine.lower())
        reframes.append({"label": label or f"Option {idx}", "kind": kind, "proposed_title": title, "opening_hook_2sent": hook, "one_line_spine": spine, "claims_kept": c_kept, "claims_cut": c_cut, "exhibit_reorg": ex_re, "evidence_refs": ev_refs, "soundness_risk": srisk, "realistic_ceiling_6": round(float(it["realistic_ceiling_6"]), 2)})
    if pv == "STOP_PATCHING_REBUILD_SPINE" and (len(reframes) < 2 or len(seen_titles) < 2 or len(seen_spines) < 2):
        return False, {}, "`STOP_PATCHING_REBUILD_SPINE` requires >= 2 distinct `reframe_options`"
    bets = []
    for idx, it in enumerate(raw_bets[:3], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `high_leverage_bets[{idx}]`"
        o1, act = _strict_str(it.get("action"), lim=800)
        o2, cost = _strict_str(it.get("compute_cost"), lim=300, required=False)
        o3, unl = _strict_str(it.get("unlocks_claim"), lim=600, required=False)
        o4, jmp = _strict_str(it.get("ceiling_jump"), lim=300, required=False)
        o5, trd = _strict_str(it.get("vs_amputate_tradeoff"), lim=800, required=False)
        if not all((o1, o2, o3, o4, o5)):
            return False, {}, f"malformed `high_leverage_bets[{idx}]`"
        bets.append({"action": act, "compute_cost": cost, "unlocks_claim": unl, "ceiling_jump": jmp, "vs_amputate_tradeoff": trd})
    raw_man = parsed.get("amputation_manifest")
    if not isinstance(raw_man, dict):
        return False, {}, "missing or non-object `amputation_manifest`"
    o_sc, sc_cuts = _strict_str_list(raw_man.get("safe_story_stage_cuts", []))
    o_pf, pf_reg = _strict_str_list(raw_man.get("preserved_failure_regimes", []))
    o_src, srcs = _strict_str_list(parsed.get("sources_consulted", []), max_items=15, item_lim=240)
    if not (o_sc and o_pf and o_src):
        return False, {}, "malformed `amputation_manifest` or `sources_consulted`"
    return True, {"patch_verdict": pv, "verdict_reason": reason, "taxonomy_audit": tax_audit, "human_reader_verdict": {**scores, "defensive_scarring": scars, "scarring_quotes": sq_list, "coffee_test_one_liner": coffee}, "amputate_list": amputates, "reframe_options": reframes, "high_leverage_bets": bets, "amputation_manifest": {"safe_story_stage_cuts": sc_cuts, "preserved_failure_regimes": pf_reg}, "sources_consulted": srcs}, ""


def project_advisor_delivery_card(payload: dict[str, Any]) -> dict[str, Any]:
    """Project advisor output + `.rds/state.json` slots into a 3-block White-Box Delivery Card."""
    adv = payload.get("advisor") if isinstance(payload.get("advisor"), dict) else {}
    snap = payload.get("state_snapshot") if isinstance(payload.get("state_snapshot"), dict) else {}
    slots = snap.get("named_slots") or []
    probes = snap.get("anonymous_probes") or []
    return {
        "schema": "rds.advisor_card.v1",
        "verdict": payload.get("consensus_verdict") or adv.get("patch_verdict") or "",
        "active_slots": slots[:4],
        "anonymous_probe_count": int(snap.get("anonymous_probe_count") or len(probes)),
        "what_changed": str(adv.get("verdict_reason") or "")[:240],
        "evidence_and_limits": [t.get("evidence_ref") for t in (adv.get("taxonomy_audit") or []) if isinstance(t, dict) and t.get("evidence_ref")][:4],
        "decision_options": [{"label": o.get("label", ""), "title": o.get("proposed_title", ""), "ceiling_6": o.get("realistic_ceiling_6")} for o in (adv.get("reframe_options") or [])[:2] if isinstance(o, dict)],
    }


def load_active_advisor(paper_dir: Path) -> dict[str, Any] | None:
    pdir = paper_dir.expanduser().resolve()
    if not pdir.is_dir():
        return None
    roots = tuple(d for d in (pdir / ".gate_cache" / "rds_runs", pdir / ".rds", pdir / "reviews") if d.is_dir())
    cands = [p for r in roots for p in r.rglob("advisor_summary.json") if p.is_file()]
    if not cands:
        return None
    newest = max(cands, key=lambda p: (p.stat().st_mtime_ns, str(p)))
    txt, sha, err = _safe_read_bounded(newest, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=(pdir,), is_json=True)
    if err or not txt:
        return None
    try:
        obj = json.loads(txt)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not obj.get("consensus_verdict"):
        return None
    return {"path": str(newest), "sha256": sha, "consensus_verdict": obj.get("consensus_verdict"), "verdict_divergence": bool(obj.get("verdict_divergence")), "advisor": obj.get("advisor") or {}, "strategists": obj.get("strategists") or []}


def format_advisor_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    adv = payload.get("advisor") if isinstance(payload.get("advisor"), dict) else {}
    hrv = adv.get("human_reader_verdict") if isinstance(adv.get("human_reader_verdict"), dict) else {}
    pv = _one_line(payload.get("consensus_verdict") or adv.get("patch_verdict") or ("DRY_RUN" if payload.get("dry_run") else "ERROR"), 48)
    lines = [f"ADVISOR_DIGEST [{ok_lbl}] verdict={pv} bite={_one_line(hrv.get('prior_failure_bite', '?'), 6)}/6 insight={_one_line(hrv.get('core_insight_clarity', '?'), 6)}/6 adv={_one_line(hrv.get('scoped_verified_advantage', '?'), 6)}/6 scars={_one_line(hrv.get('defensive_scarring', '?'), 10)}"]
    snap = payload.get("state_snapshot") if isinstance(payload.get("state_snapshot"), dict) else {}
    if snap.get("named_slots") or snap.get("anonymous_probe_count"):
        slot_s = ", ".join(f"{x.get('slot', '')}{x.get('human_name', '')}" for x in (snap.get("named_slots") or [])[:4])
        lines.append(f"  SLOTS ({len(snap.get('named_slots') or [])}/4): {slot_s or 'none'} | probes={int(snap.get('anonymous_probe_count') or 0)}")
    if payload.get("verdict_divergence"):
        lines.append(f"DIVERGENCE: {_one_line(payload.get('divergence_summary') or 'dual strategists disagreed', 155)}")
    if payload.get("error"):
        lines.append(f"  ERROR: {_one_line(payload['error'], 180)}")
    if adv.get("verdict_reason"):
        lines.append(f"  REASON: {_one_line(adv['verdict_reason'], 180)}")
    if hrv.get("coffee_test_one_liner"):
        lines.append(f"  COFFEE: {_one_line(hrv['coffee_test_one_liner'], 180)}")
    if tax := [t for t in (adv.get("taxonomy_audit") or []) if isinstance(t, dict)][:3]:
        lines.append("  TAXONOMY: " + " | ".join(f"{_one_line(t.get('leg'), 28)}={_one_line(t.get('status'), 26)}" for t in tax))
    for item in (adv.get("amputate_list") or [])[:2]:
        if isinstance(item, dict):
            lines.append(f"  CUT [{_one_line(item.get('where_it_lives') or '-', 34)}]: {_one_line(item.get('what_to_cut'), 78)}")
    for opt in (adv.get("reframe_options") or [])[:2]:
        if isinstance(opt, dict):
            lines.append(f"  SPINE [{_one_line(opt.get('kind'), 16)}|ceil={_one_line(opt.get('realistic_ceiling_6'), 5)}/6]: {_one_line(opt.get('proposed_title'), 66)}")
    for bet in (adv.get("high_leverage_bets") or [])[:2]:
        if isinstance(bet, dict):
            lines.append(f"  BET [{_one_line(bet.get('compute_cost') or '?', 22)}]: {_one_line(bet.get('action'), 110)}")
    footer = f"FULL_REPORT: {_one_line(out_dir)}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"


def _preflight_manuscript_budget(resolved: Path, pdf_path: Path | None) -> None:
    _fs.assert_no_symlink_or_reparse(resolved)
    if resolved.is_file():
        sz, lim = resolved.stat().st_size, (_MAX_PDF_BYTES if resolved.suffix.lower() == ".pdf" else _MAX_MANUSCRIPT_BYTES)
        if sz > lim:
            raise ValueError(f"manuscript target exceeds {lim}-byte limit ({sz}): {resolved}")
    else:
        tot_tex = 0
        for dirpath, dirnames, filenames in os.walk(resolved):
            dirnames[:] = [d for d in dirnames if d not in _PREFLIGHT_SKIP_DIRS]
            for fn in filenames:
                p = Path(dirpath) / fn
                if p.suffix.lower() in (".tex", ".bib", ".md"):
                    try:
                        tot_tex += p.stat().st_size
                    except OSError:
                        continue
                    if tot_tex > _MAX_MANUSCRIPT_BYTES:
                        raise ValueError(f"manuscript directory text sources exceed {_MAX_MANUSCRIPT_BYTES}-byte limit")
    chk_pdf = pdf_path.expanduser().resolve() if (pdf_path and pdf_path.expanduser().exists()) else (resolved if (resolved.is_file() and resolved.suffix.lower() == ".pdf") else (resolved.with_suffix(".pdf") if resolved.is_file() and resolved.with_suffix(".pdf").is_file() else None))
    if chk_pdf is not None and chk_pdf.is_file():
        _fs.assert_no_symlink_or_reparse(chk_pdf)
        if chk_pdf.stat().st_size > _MAX_PDF_BYTES:
            raise ValueError(f"PDF exceeds {_MAX_PDF_BYTES}-byte limit: {chk_pdf}")
        try:
            import fitz  # type: ignore[import-not-found]
            with fitz.open(str(chk_pdf)) as doc:
                if len(doc) > _MAX_PDF_PAGES:
                    raise ValueError(f"PDF exceeds {_MAX_PDF_PAGES}-page render limit ({len(doc)}): {chk_pdf}")
        except ImportError:
            pass


def run_advisor(
    target: Path, *, out_dir: Path, venue: str = "ICML", model: str = "", cross_family: bool = True,
    single_model: bool = False, cross_model: str = "", effort: str = "high", focus: str = "",
    prior_summary: Path | None = None, pdf_path: Path | None = None, audit_summary: str | Path | None = None,
    timeout: int = _core.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _core.UNSET_IDLE_TIMEOUT,
    runner: Any = None, dry_run: bool = False, single_file: bool = False,
    history_dir: Path | None = None, deadline_freeze: bool = False,
) -> dict[str, Any]:
    _fs.assert_no_symlink_or_reparse(out_dir, check_leaf=False)
    out_dir.mkdir(parents=True, exist_ok=True)
    use_dual = bool(cross_family and not single_model)
    primary = _profile.role_model(model, skill="paper-write") if model else _profile.role_model("cross-family-reviewer", skill="paper-write")
    slots: list[tuple[str, str]] = [("primary", primary)]
    lineage_info = None
    if use_dual:
        cm = cross_model or _profile.role_model("independent-reviewer", skill="paper-write")
        l1, l2, indep, warn = _core.check_cross_family_lineage(primary, cm)
        lineage_info = {"primary_model": primary, "cross_model": cm, "primary_lineage": l1, "cross_lineage": l2, "independent": indep, "warning": warn}
        slots.append(("cross_family", cm))
    ctx = collect_advisor_context(target, prior_summary=prior_summary, audit_summary=audit_summary, single_file=single_file, history_dir=history_dir)
    resolved = Path(ctx["resolved_target"])
    _preflight_manuscript_budget(resolved, pdf_path)
    b_tok, b_sha = "", ""
    try:
        with _core.isolated_temp_dir("rds_iso_advisor_") as iso_dir:
            base_dir = iso_dir / "_base"
            base_dir.mkdir(parents=True, exist_ok=True)
            mb = _core.prepare_blank_bundle(resolved, out_dir=base_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=True, single_file=single_file)
            m_path = Path(mb["manuscript_file"])
            raw_m, _ = scrub_sensitive_bytes(m_path.read_bytes())
            m_path.write_bytes(raw_m)
            safe_manifest = {
                "manuscript_file": m_path.name, "manuscript_sha256": str(mb["manuscript_sha256"]),
                "figures_sha256": str(mb.get("figures_sha256") or ""), "bib_files": list(mb.get("bib_files") or []),
                "source_files": list(mb.get("source_files") or []), "pages_dir": "pages",
                "page_images": list(mb.get("page_images") or []), "rendered_pages": int(mb.get("rendered_pages") or 0),
            }
            (base_dir / "bundle_manifest.json").write_text(json.dumps(safe_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            text = raw_m.decode("utf-8", errors="replace")[:120_000]
            b_sha = _triage.resolve_budget_evidence_sha(resolved, str(mb["manuscript_sha256_full"]))
            if not dry_run:
                bgt = _triage.reserve_shared_review_budget(resolved, b_sha, mode="advisor", history_dir=history_dir)
                if not bgt["allowed"]:
                    res_stop = {"mode": "advisor", "ok": False, "hard_stop": bgt["code"], "consensus_verdict": "", "verdict_divergence": False, "message": bgt.get("message", ""), "manuscript_sha": str(mb["manuscript_sha256"]), "state_snapshot": ctx["state_snapshot"]}
                    _fs.atomic_write_json(out_dir / "advisor_summary.json", res_stop)
                    return res_stop
                b_tok = str(bgt.get("token") or "")
            page_imgs = list(mb.get("page_images") or [])
            prompt = build_advisor_prompt(text, venue=venue, focus=focus, page_images=page_imgs, ctx=ctx, deadline_freeze=deadline_freeze)
            base_meta: dict[str, Any] = {
                "mode": "advisor", "dual_family": use_dual, "isolated_cwd": True, "deadline_freeze": bool(deadline_freeze),
                "resolved_target": str(resolved), "manuscript_sha": str(mb["manuscript_sha256"]),
                "figures_sha256": str(mb.get("figures_sha256") or ""), "rendered_pages": len(page_imgs),
                "sources": list(mb["source_files"]), "state_snapshot": ctx["state_snapshot"],
                "context_meta": {"evidence_files": ctx["evidence_files"], "blueprint": ctx["blueprint_meta"], "history": ctx["history_meta"], "audit_summary_embedded": bool(ctx["audit_summary"])},
                "lineage": lineage_info,
            }
            if dry_run:
                res = {**base_meta, "dry_run": True, "ok": True, "models": [m for _, m in slots], "prompt_chars": len(prompt)}
                _fs.atomic_write_json(out_dir / "advisor_summary.json", res)
                return res

            def _exec_slot(slot_name: str, mdl: str) -> dict[str, Any]:
                slot_dir = iso_dir / f"slot_{slot_name}"
                shutil.copytree(base_dir, slot_dir)
                ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(prompt, cwd=slot_dir, model=mdl, effort=effort, out_file=out_dir / f"advisor_{slot_name}.json", timeout=timeout, idle_timeout=idle_timeout, runner=runner)
                if ok and parsed is not None:
                    v_ok, cleaned, v_err = validate_advisor_payload(parsed)
                    if v_ok:
                        return {"slot": slot_name, "ok": True, "requested_model": mdl, "model_used": actual_mdl, "advisor": cleaned, **({"diagnostic": diag} if diag else {})}
                    return {"slot": slot_name, "ok": False, "requested_model": mdl, "model_used": actual_mdl, "error": f"schema_validation_failed: {v_err}", "raw_excerpt": raw[:300]}
                return {"slot": slot_name, "ok": False, "requested_model": mdl, "model_used": actual_mdl, "error": diag or raw[:300]}

            by_slot: dict[str, dict[str, Any]] = {}
            if len(slots) > 1:
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(slots)) as ex:
                    futs = {ex.submit(_exec_slot, sn, mdl): sn for sn, mdl in slots}
                    for fut in concurrent.futures.as_completed(futs):
                        sn = futs[fut]
                        try:
                            by_slot[sn] = fut.result()
                        except Exception as exc:
                            by_slot[sn] = {"slot": sn, "ok": False, "error": f"slot_exception: {exc}"}
            else:
                by_slot[slots[0][0]] = _exec_slot(slots[0][0], slots[0][1])
            strategists = [by_slot[sn] for sn, _ in slots]
        valid = [s for s in strategists if s.get("ok")]
        if b_tok and len(valid) == len(slots):
            _triage.commit_shared_review_budget(resolved, b_sha, b_tok, mode="advisor", history_dir=history_dir)
            b_tok = ""
        if not valid:
            res = {**base_meta, "ok": False, "error": "; ".join(f"{s['slot']}: {s.get('error', 'failed')}" for s in strategists), "consensus_verdict": "", "verdict_divergence": False, "advisor": {}, "strategists": strategists}
            _fs.atomic_write_json(out_dir / "advisor_summary.json", res)
            return res
        verdicts = [s["advisor"]["patch_verdict"] for s in valid]
        has_unknown_tax = any(any(t.get("status") == "unknown" for t in (s["advisor"].get("taxonomy_audit") or [])) for s in valid)
        if use_dual and len(valid) < len(slots):
            consensus, diverged, res_ok, div_sum = "DIVERGED_NEEDS_HUMAN", True, False, f"partial_dual_family ({len(valid)}/{len(slots)} succeeded)"
        elif len(set(verdicts)) > 1:
            consensus, diverged, res_ok, div_sum = "DIVERGED_NEEDS_HUMAN", True, False, ", ".join(f"{s['slot']}={s['advisor']['patch_verdict']}" for s in valid)
        elif has_unknown_tax:
            consensus, diverged, res_ok, div_sum = "DIVERGED_NEEDS_HUMAN", True, False, "taxonomy_audit contains `unknown` leg(s)"
        else:
            consensus, diverged, res_ok, div_sum = verdicts[0], False, True, ""
        lead = valid[0]
        res = {**base_meta, "ok": res_ok, "valid_strategists": len(valid), "requested_strategists": len(slots), "consensus_verdict": consensus, "verdict_divergence": diverged, "divergence_summary": div_sum, "taxonomy_unknown": has_unknown_tax, "advisor": lead["advisor"], **({"advisor_pair": {s["slot"]: s["advisor"] for s in valid}} if len(valid) > 1 else {}), "strategists": strategists}
        res["delivery_card"] = project_advisor_delivery_card(res)
        _fs.atomic_write_json(out_dir / "advisor_summary.json", res)
        return res
    finally:
        if b_tok:
            _triage.release_shared_review_budget(resolved, b_sha, b_tok, history_dir=history_dir)


_PW_ALIAS = {
    "review_triage_lib": "rds.doc.review_triage", "review_rubric_lib": "rds.doc.review_rubrics",
    "review_bundle_lib": "rds.doc.review_core", "review_format_lib": "rds.doc.review_core",
    "review_panel": "rds.doc.review_panel", "review_panel_modes": "rds.doc.review_modes",
}


def _load_pw(stem: str) -> Any:
    import importlib
    return importlib.import_module(_PW_ALIAS.get(stem, f"rds.doc.{stem}"))


def __getattr__(name: str) -> Any:
    if name in ("slice_front_door", "slice_main_body", "run_reader_impl", "validate_reader_payload", "build_reader_prompt", "build_section_reader_prompt", "build_global_editor_prompt", "validate_section_payload", "validate_global_editor_payload"):
        import importlib
        return getattr(importlib.import_module("rds.doc.review_readers"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if dup := _core.find_duplicate_singleton_flag(raw_argv, _SINGLETON_FLAGS):
        print(f"rds review --mode advisor: {dup}", file=sys.stderr); return 2
    ap = argparse.ArgumentParser(description="Bird's-eye paper strategist (`rds review --mode advisor`).")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--venue", default="ICML")
    ap.add_argument("--model", default="")
    ap.add_argument("--cross-family", "--cross", dest="cross_family", action="store_true", default=True)
    ap.add_argument("--single-model", action="store_true")
    ap.add_argument("--cross-model", default="")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--focus", default="")
    ap.add_argument("--prior-summary", type=Path, default=None)
    ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--audit-summary", type=Path, default=None)
    ap.add_argument("--timeout", type=int, default=_core.DEFAULT_EXEC_TIMEOUT)
    ap.add_argument("--idle-timeout", type=int, default=None)
    ap.add_argument("--single-file", action="store_true")
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--deadline", action="store_true")
    ap.add_argument("--dry-run", "--prepare-only", dest="dry_run", action="store_true")
    args = ap.parse_args(raw_argv)
    ws = _ws.discover_workspace(args.target, include_git=False)
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else (args.target.resolve() if (args.target and args.target.is_dir()) else Path(ws["project_root"]))
    eff = args.target if args.target is not None else (Path(ws["main_tex"]) if ws.get("main_tex") else pdir)
    if not eff.exists():
        print(f"rds review --mode advisor: target does not exist: {eff}", file=sys.stderr); return 2
    out_dir = args.out_dir or _ws.make_run_dir(pdir, "advisor")
    try:
        res = run_advisor(eff, out_dir=out_dir, venue=args.venue, model=args.model, cross_family=bool(args.cross_family), single_model=bool(args.single_model), cross_model=args.cross_model, effort=args.effort, focus=args.focus, prior_summary=args.prior_summary, pdf_path=args.pdf, audit_summary=args.audit_summary, timeout=args.timeout, idle_timeout=(_core.UNSET_IDLE_TIMEOUT if args.idle_timeout is None else args.idle_timeout), dry_run=args.dry_run, single_file=args.single_file, deadline_freeze=bool(args.deadline))
    except (ValueError, OSError) as exc:
        print(f"rds review --mode advisor: {exc}", file=sys.stderr); return 2
    print(format_advisor_compact(res, out_dir=out_dir), end="") if args.compact else print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if (args.dry_run or res.get("ok")) else 1
