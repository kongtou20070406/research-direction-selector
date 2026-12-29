"""Claim-first review triage, blocker normalization, repeated-claim stall detection & 3->5 pairwise verdict."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any

_HERE_RTL = Path(__file__).resolve().parent
if str(_HERE_RTL) not in sys.path:
    sys.path.insert(0, str(_HERE_RTL))
import review_rubric_lib as _rubric  # noqa: E402

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{3,}|[\u4e00-\u9fff]{2,}")
_STOP = frozenset({"the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "not", "paper", "section"})
SEV_RANK = {"fatal": 0, "critical": 0, "major": 1, "minor": 2}
KIND_RANK = {"evidence": 0, "presentation": 1}
CHEAPEST_FIX_ENUM = _rubric.CHEAPEST_FIX_ENUM
REVIEW_TIERS = ("all", "method", "novelty", "exposition")
ESCALATION_ENUM = ("none", "rollback_to_tier2", "rollback_to_tier1")
MAX_MAJOR_BLOCKERS = 5


archetype_rubric_clause = _rubric.archetype_rubric_clause
tier_rubric_clause = _rubric.tier_rubric_clause
build_tier_prompt_tail = _rubric.build_tier_prompt_tail
build_code_audit_prompt = _rubric.build_code_audit_prompt
validate_code_audit_payload = _rubric.validate_code_audit_payload


def as_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return [str(val).strip()] if isinstance(val, str) and val.strip() else []


def extract_json_payload(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if not raw: return None
    cands = [raw, *(m.group(1) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S))]
    if m_open := re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*$", raw): cands.append(m_open.group(1))
    s, e = raw.find("{"), raw.rfind("}")
    if s >= 0 and e > s: cands.append(raw[s : e + 1])
    for cand in cands:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict): return obj
        except ValueError:
            pass
    return None


def _norm_cheapest_fix(raw: Any) -> str:
    val = str(raw or "").strip().lower().replace("_", "-")
    return val if val in CHEAPEST_FIX_ENUM else ""


def normalize_review(obj: dict, persona: str, *, enforce_threatens: bool = False, require_blockers: bool = False, formative: bool = False) -> dict | None:
    if not isinstance(obj, dict): return None
    s6: float | None = None
    if not formative:
        if not _is_finite_num(obj.get("score_6")): return None
        s6 = float(obj["score_6"])
        if not (1.0 <= s6 <= 6.0): return None
    raw_conf = obj.get("confidence", 3)
    if not (_is_finite_num(raw_conf) and float(raw_conf).is_integer() and 1 <= raw_conf <= 5): return None
    conf = int(raw_conf)
    raw_blk = obj.get("blockers", None if require_blockers else [])
    if not isinstance(raw_blk, list): return None
    blockers, demoted, kept_major_count = [], [], 0
    for b in (raw_blk or []):
        if not (isinstance(b, dict) and isinstance(b.get("issue"), str) and b["issue"].strip()): return None
        if b.get("severity") is not None and (not isinstance(b.get("severity"), str) or b["severity"].strip().lower() not in SEV_RANK): return None
        if b.get("kind") is not None and (not isinstance(b.get("kind"), str) or b["kind"].strip().lower() not in KIND_RANK): return None
        sev = (b["severity"].strip().lower() if isinstance(b.get("severity"), str) else "major")
        kind = (b["kind"].strip().lower() if isinstance(b.get("kind"), str) else "evidence")
        has_threatens_key, threatens = ("threatens" in b), str(b.get("threatens") or "").strip()
        demote_reason = ""
        if sev in ("fatal", "critical", "major"):
            if (enforce_threatens or has_threatens_key) and not threatens: demote_reason = "empty_threatens"
            elif kept_major_count >= MAX_MAJOR_BLOCKERS: demote_reason = "over_5_cap"
            else: kept_major_count += 1
        raw_sq = b.get("search_quote") if isinstance(b.get("search_quote"), str) and b.get("search_quote").strip() else b.get("search")
        entry: dict[str, Any] = {
            "severity": "minor" if demote_reason else sev, "severity_given": sev,
            "kind": kind if kind in KIND_RANK else "evidence", "destination": _rubric.norm_destination(b.get("destination")),
            "location": str(b.get("location") or "").strip(),
            "search_quote": raw_sq.strip() if isinstance(raw_sq, str) else "",
            "issue": b["issue"].strip(), "fix": str(b.get("fix") or "").strip(),
            "threatens": threatens, "cheapest_fix": _norm_cheapest_fix(b.get("cheapest_fix")),
            "cheapest_fix_why": str(b.get("cheapest_fix_why") or "").strip(),
        }
        if demote_reason: entry["demote_reason"] = demote_reason; demoted.append(entry)
        blockers.append(entry)
    summary, strengths, weaknesses = str(obj.get("summary") or "").strip(), as_str_list(obj.get("strengths")), as_str_list(obj.get("weaknesses"))
    if not (summary or strengths or weaknesses or blockers): return None
    cs_raw, ai_risk_raw = str(obj.get("common_sense_counterexample") or "").strip(), str(obj.get("ai_slop_risk") or "").strip().lower()
    raw_sub = {} if formative else (obj.get("subscores") if isinstance(obj.get("subscores"), dict) else {})
    sub_keys = ("method", "novelty", "exposition", "question_tension", "evidence_validity")
    subscores = {k: round(float(raw_sub[k]), 2) for k in sub_keys if _is_finite_num(raw_sub.get(k)) and 1.0 <= float(raw_sub[k]) <= 6.0}
    esc_raw = str(obj.get("escalation_needed") or "").strip().lower()
    raw_amp = obj.get("amplify_moves") if isinstance(obj.get("amplify_moves"), list) else []
    amplifies = [
        {
            "lever": (lv if (lv := str(a.get("lever") or "framing").lower()) in {"framing", "exhibit", "contrast", "scope"} else "framing"),
            "location": str(a.get("location") or "").strip(), "action": str(a.get("action") or "").strip(),
            "why_5_to_6": str(a.get("why_5_to_6") or "").strip(),
        }
        for a in raw_amp if isinstance(a, dict) and str(a.get("action") or "").strip()
    ]
    cm = [c for c in (obj.get("claim_evidence_matrix") or []) if isinstance(c, dict)] if isinstance(obj.get("claim_evidence_matrix"), list) else []
    raw_mu = obj.get("method_upgrade_ideas") if isinstance(obj.get("method_upgrade_ideas"), list) else []
    mu_ideas = [
        {"pain_in_paper": str(m.get("pain_in_paper") or "").strip(), "kind": str(m.get("kind") or "fix_gap").strip(),
         "suggestion": str(m.get("suggestion") or "").strip(), "why_better_than_prose_patch": str(m.get("why_better_than_prose_patch") or "").strip(),
         "cost": str(m.get("cost") or "").strip()}
        for m in raw_mu if isinstance(m, dict) and str(m.get("suggestion") or "").strip()
    ]
    return {
        "persona": persona, "score_6": None if formative else round(float(s6), 2), "confidence": conf,
        "claim_alignment": str(obj.get("claim_alignment") or "partial").lower(), "summary": summary,
        "peak_contribution": str(obj.get("peak_contribution") or "").strip(),
        "big_discovery_one_liner": str(obj.get("big_discovery_one_liner") or "").strip(),
        "patchwork_bloat_flag": bool(obj.get("patchwork_bloat_flag") is True),
        "common_sense_counterexample": "" if cs_raw.lower() in ("", "none", "n/a", "null", "na") else cs_raw,
        "ai_slop_risk": ai_risk_raw if ai_risk_raw in ("low", "medium", "high") else "unknown",
        "ai_slop_tells": as_str_list(obj.get("ai_slop_tells")),
        "subscores": subscores, "escalation_needed": esc_raw if esc_raw in ESCALATION_ENUM else ("none" if not esc_raw else "invalid"),
        "escalation_reason": str(obj.get("escalation_reason") or "").strip(), "strengths": strengths, "weaknesses": weaknesses,
        "buried_assets": as_str_list(obj.get("buried_assets")), "amplify_moves": amplifies, "method_upgrade_ideas": mu_ideas,
        "blockers": blockers, "demoted_count": len(demoted), "claim_evidence_matrix": cm,
        "manuscript_sha": str(obj.get("manuscript_sha") or ""),
    }


def _content_words(text: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(text or "") if w.lower() not in _STOP}


def detect_repeated_claim_stall(prev_summary: dict | None, cur_triage: dict) -> dict[str, Any]:
    """Flag STOP when consecutive rounds leave open science blockers threatening the same main claim."""
    if not isinstance(prev_summary, dict):
        return {"same_claim_stall": False, "matched_claims": []}
    ptri = prev_summary.get("triage") if isinstance(prev_summary.get("triage"), dict) else {}
    prev_ev = ptri.get("evidence_blockers") if isinstance(ptri.get("evidence_blockers"), list) else []
    prev_open = [b for b in prev_ev if isinstance(b, dict) and b.get("severity") in ("fatal", "critical", "major")]
    cur_ev = cur_triage.get("evidence_blockers") if isinstance(cur_triage.get("evidence_blockers"), list) else []
    cur_open = [b for b in cur_ev if isinstance(b, dict) and b.get("severity") in ("fatal", "critical", "major")]
    matched: list[str] = []
    for cb in cur_open:
        c_txt = str(cb.get("threatens") or cb.get("issue") or "").strip()
        c_words = _content_words(c_txt)
        if not c_words: continue
        for pb in prev_open:
            p_words = _content_words(str(pb.get("threatens") or pb.get("issue") or "").strip())
            if not p_words: continue
            shared = c_words & p_words
            if len(shared) >= 3 and (len(shared) * 2 >= min(len(c_words), len(p_words))):
                if c_txt not in matched: matched.append(c_txt)
                break
    return {
        "same_claim_stall": bool(matched), "matched_claims": matched,
        "advice": (
            "STOP: consecutive rounds carry open blockers on the same claim; stop local narrowing "
            "and run `rds review --mode advisor` to amputate dead scaffolding or rebuild the premise."
            if matched else ""
        ),
    }


_SECTION_SUBDIRS = frozenset({"sections", "sections_en", "sections_zh", "sec", "chapters", "plans"})


def _is_section_subdir_name(name: str) -> bool:
    nl = name.lower()
    return nl in _SECTION_SUBDIRS or nl.startswith("sections")


def _dir_has_markers(d: Path, *, allow_md: bool) -> bool:
    if not d.is_dir(): return False
    if (d / "paper_gate.json").is_file(): return True
    try:
        for p in d.iterdir():
            nl = p.name.lower()
            if p.is_dir():
                if nl.startswith("sections") and any(p.glob("*.tex")): return True
                continue
            if (nl.startswith("main") and nl.endswith(".tex")) or (allow_md and nl.endswith(".md") and ("blueprint" in nl or nl.startswith("stage0"))):
                return True
    except OSError:
        pass
    return False


def _dir_has_pdf(d: Path) -> bool:
    try:
        return d.is_dir() and any(p.is_file() and p.suffix.lower() == ".pdf" for p in d.iterdir())
    except OSError:
        return False


def _is_paper_root(d: Path) -> bool:
    return _dir_has_markers(d, allow_md=True) or _dir_has_markers(d / "latex", allow_md=False)


def _latex_parent_is_root(parent: Path) -> bool:
    return _is_paper_root(parent) or _dir_has_pdf(parent)


_EXPORT_SUBDIRS = frozenset({"exports", "export", "build", "out", "dist", "release", "camera", "camera_ready", "pdf", "pdfs", "output", "artifacts"})


def canonical_paper_root(target_path: Path) -> Path:
    """Walk up to .git/FS root to resolve one canonical paper root (incl. deep/dated exported PDFs)."""
    rp = target_path.expanduser().resolve()
    start = rp.parent if (rp.is_file() or (not rp.exists() and rp.suffix.lower() in (".tex", ".pdf", ".md"))) else rp
    cur, pdf_root, exp_root, saw_export = start, None, None, False
    while True:
        has_git = (cur / ".git").exists()
        if cur.name.lower() == "latex" and not has_git and cur.parent != cur and _latex_parent_is_root(cur.parent): return cur.parent
        if not _is_section_subdir_name(cur.name) and _is_paper_root(cur): return cur
        if cur.name.lower() in _EXPORT_SUBDIRS or cur.name.lower() == "latex":
            saw_export = True
        else:
            if cur != start and saw_export:
                if pdf_root is None and _dir_has_pdf(cur): pdf_root = cur
                if exp_root is None: exp_root = cur
            saw_export = False
        if has_git or cur.parent == cur: break
        cur = cur.parent
    if pdf_root is not None: return pdf_root
    if exp_root is not None: return exp_root
    if not (start / ".git").exists() and start.parent != start and (_is_section_subdir_name(start.name) or (start.name.lower() == "latex" and _latex_parent_is_root(start.parent))):
        return start.parent
    return start


def _hash_history_path(p: Path, root: Path) -> Path:
    norm = str(p).lower() if (os.name == "nt" or sys.platform == "darwin") else str(p)
    return root / f"{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]}.json"


def history_file_for_target(target_path: Path, history_dir: Path | None = None) -> Path:
    root = history_dir if history_dir is not None else (Path.home() / ".rds" / "review_history")
    return _hash_history_path(canonical_paper_root(target_path), root)


def _is_finite_num(v: Any) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool): return False
    if isinstance(v, int) and abs(v) > 10**18: return False
    try:
        return math.isfinite(float(v))
    except OverflowError:
        return False


def _is_valid_score(v: Any) -> bool:
    return _is_finite_num(v) and 1.0 <= float(v) <= 6.0


def _is_nonneg_int(v: Any) -> bool:
    return type(v) is int and 0 <= v <= 10**9


def _validate_history_schema(obj: dict) -> bool:
    if not obj: return False
    for k in ("review_round", "rollback_gen", "migrated_v"):
        if k in obj and not _is_nonneg_int(obj[k]): return False
    if obj.get("migrated_v") == 1 and "review_round" not in obj: return False
    if not any(k in obj for k in ("review_round", "tier_history", "best_score_6", "consensus_score_6", "active_reservations")): return False
    for k in ("best_score_6", "consensus_score_6", "composite_score_6"):
        if k in obj and obj[k] is not None and not _is_valid_score(obj[k]): return False
    if "active_reservations" in obj and obj["active_reservations"] is not None:
        ar = obj["active_reservations"]
        if not isinstance(ar, dict): return False
        for info in ar.values():
            if not isinstance(info, dict) or type(info.get("pid")) is not int or not (1 <= info["pid"] <= 2**31 - 1): return False
            if not (_is_finite_num(info.get("ts")) and _is_finite_num(info.get("ttl")) and 0.0 < float(info["ttl"]) <= 1e9): return False
    if "tier_history" in obj and obj["tier_history"] is not None:
        th = obj["tier_history"]
        if not isinstance(th, dict): return False
        for slot in th.values():
            if not isinstance(slot, dict): return False
            if "round" in slot and not _is_nonneg_int(slot["round"]): return False
            if any(slot.get(sk) is not None and not _is_valid_score(slot[sk]) for sk in ("best", "last")): return False
    if "tier_scores" in obj and obj["tier_scores"] is not None:
        ts = obj["tier_scores"]
        if not isinstance(ts, dict) or any(v is not None and not _is_valid_score(v) for v in ts.values()): return False
    if "pending_rollback" in obj and (not isinstance(obj["pending_rollback"], str) or obj["pending_rollback"] not in ("", "method", "novelty")): return False
    if "rollback_history" in obj and obj["rollback_history"] is not None and not isinstance(obj["rollback_history"], list): return False
    return True


def get_prev_review_round(prev_summary: dict | None) -> int:
    """Return unified manuscript-level completed review round count (0 if none)."""
    if not isinstance(prev_summary, dict): return 0
    if _is_nonneg_int(prev_summary.get("review_round")): return int(prev_summary["review_round"])
    th = prev_summary.get("tier_history")
    if isinstance(th, dict):
        rounds = [int(s["round"]) for s in th.values() if isinstance(s, dict) and _is_nonneg_int(s.get("round"))]
        if rounds: return max(rounds)
    return 1 if any(_is_valid_score(prev_summary.get(k)) for k in ("best_score_6", "consensus_score_6")) else 0


def _read_json_state(path: Path) -> tuple[str, dict | None]:
    if not path.is_file(): return "missing", None
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return ("ok", obj) if (isinstance(obj, dict) and _validate_history_schema(obj)) else ("corrupt", None)
    except (OSError, ValueError, OverflowError, TypeError):
        return "corrupt", None


def _read_json_dict(path: Path) -> dict | None:
    return _read_json_state(path)[1]


def _is_under_root(child: Path, root: Path) -> bool:
    c, r = os.path.normcase(str(child)), os.path.normcase(str(root))
    rt = r.rstrip("\\/")
    return c == r or (bool(rt) and not (len(rt) == 2 and rt[1] == ":") and c.startswith(rt + os.sep))


def _belongs_to_canon_root(tp: Path, canon_root: Path) -> bool:
    if not _is_under_root(tp, canon_root): return False
    cr_norm = os.path.normcase(str(canon_root))
    cur = tp.parent if (tp.is_file() or (not tp.exists() and tp.suffix.lower() in (".tex", ".pdf", ".md"))) else tp
    while os.path.normcase(str(cur)) != cr_norm:
        if cur.parent == cur or (cur / ".git").exists(): return False
        if not _is_section_subdir_name(cur.name) and cur.name.lower() != "latex" and _is_paper_root(cur): return False
        cur = cur.parent
    return True


def _legacy_history_paths(target_path: Path, canon_root: Path, canon_file: Path, root: Path) -> list[Path]:
    raw_targets: list[Path] = [target_path.expanduser().resolve()]
    if canon_root.is_dir():
        dirs: list[Path] = []
        for b in (canon_root, canon_root / "latex"):
            if not b.is_dir() or not _belongs_to_canon_root(b.resolve(), canon_root): continue
            dirs.append(b)
            try:
                dirs.extend(p for p in b.iterdir() if p.is_dir() and _is_section_subdir_name(p.name) and _belongs_to_canon_root(p.resolve(), canon_root))
            except OSError:
                pass
        for d in dirs:
            raw_targets.append(d.resolve())
            try:
                raw_targets.extend(
                    rp for p in d.iterdir()
                    if p.is_file() and p.suffix.lower() in (".tex", ".pdf", ".md")
                    and _belongs_to_canon_root((rp := p.resolve()), canon_root)
                )
            except OSError:
                pass
    seen, out = {canon_file}, []
    for rt in raw_targets:
        if not _belongs_to_canon_root(rt, canon_root): continue
        hp = _hash_history_path(rt, root)
        if hp not in seen: seen.add(hp); out.append(hp)
    return out


def _merge_legacy_candidates(base: dict | None, cand: dict) -> dict:
    if base is None: return dict(cand)
    out = dict(cand) if get_prev_review_round(cand) >= get_prev_review_round(base) else dict(base)
    out["review_round"] = max(get_prev_review_round(base), get_prev_review_round(cand))
    bg, cg = int(base.get("rollback_gen") or 0), int(cand.get("rollback_gen") or 0)
    out["rollback_gen"] = max(bg, cg)
    bp = p if (p := str(base.get("pending_rollback") or "").strip().lower()) in ("method", "novelty") else ""
    cp = p if (p := str(cand.get("pending_rollback") or "").strip().lower()) in ("method", "novelty") else ""
    out["pending_rollback"] = bp if bg > cg else (cp if cg > bg else ("method" if "method" in (bp, cp) else ("novelty" if "novelty" in (bp, cp) else "")))
    ar = {k: v for src in (cand, base) if isinstance(src.get("active_reservations"), dict) for k, v in src["active_reservations"].items()}
    if ar: out["active_reservations"] = ar
    b_sc = float(base["best_score_6"]) if _is_valid_score(base.get("best_score_6")) else None
    c_sc = float(cand["best_score_6"]) if _is_valid_score(cand.get("best_score_6")) else None
    if b_sc is not None and (c_sc is None or b_sc > c_sc):
        out["best_score_6"], out["best_manuscript_sha"] = round(b_sc, 2), str(base.get("best_manuscript_sha") or base.get("manuscript_sha") or "")
    elif c_sc is not None:
        out["best_score_6"], out["best_manuscript_sha"] = round(c_sc, 2), str(cand.get("best_manuscript_sha") or cand.get("manuscript_sha") or "")
    b_th = base.get("tier_history") if isinstance(base.get("tier_history"), dict) else {}
    c_th = cand.get("tier_history") if isinstance(cand.get("tier_history"), dict) else {}
    if b_th or c_th:
        mth: dict[str, dict[str, Any]] = {}
        for tk in set(b_th) | set(c_th):
            bs, cs = b_th.get(tk), c_th.get(tk)
            if not isinstance(bs, dict): mth[tk] = dict(cs)
            elif not isinstance(cs, dict): mth[tk] = dict(bs)
            else:
                br, cr = int(bs.get("round") or 0), int(cs.get("round") or 0)
                slot = dict(cs if cr >= br else bs); slot["round"] = max(br, cr)
                bb = float(bs["best"]) if _is_valid_score(bs.get("best")) else None
                cb = float(cs["best"]) if _is_valid_score(cs.get("best")) else None
                if bb is not None and (cb is None or bb > cb):
                    slot["best"] = round(bb, 2); slot["best_sha"] = slot["sha"] = str(bs.get("best_sha") or bs.get("sha") or "")
                elif cb is not None:
                    slot["best"] = round(cb, 2); slot["best_sha"] = slot["sha"] = str(cs.get("best_sha") or cs.get("sha") or "")
                mth[tk] = slot
        out["tier_history"] = mth
    return out


def read_history_state(target_path: Path, *, history_dir: Path | None = None) -> tuple[str, dict | None, bool]:
    """Read canonical history state ('ok'|'missing'|'corrupt', obj, needs_migration_write). Fails closed on corrupt JSON."""
    canon_file = history_file_for_target(target_path, history_dir)
    st, direct = _read_json_state(canon_file)
    if st == "corrupt": return "corrupt", None, False
    if st == "ok" and direct is not None and direct.get("migrated_v") == 1: return "ok", direct, False
    if not canon_file.parent.is_dir(): return ("ok", direct, True) if st == "ok" else ("missing", None, False)
    canon_root = canonical_paper_root(target_path)
    merged: dict | None = dict(direct) if st == "ok" and direct is not None else None
    checked = {canon_file}
    for lp in _legacy_history_paths(target_path, canon_root, canon_file, canon_file.parent):
        checked.add(lp)
        lst, lobj = _read_json_state(lp)
        if lst == "corrupt": return "corrupt", None, False
        if lst == "ok" and lobj is not None: merged = _merge_legacy_candidates(merged, lobj)
    try:
        for jp in canon_file.parent.glob("*.json"):
            if jp in checked: continue
            obj = _read_json_dict(jp)
            tgt = str((obj or {}).get("target") or "").strip()
            if obj is None or not tgt: continue
            try:
                tp = Path(tgt).expanduser().resolve(strict=False)
            except OSError:
                continue
            if _belongs_to_canon_root(tp, canon_root): merged = _merge_legacy_candidates(merged, obj)
    except OSError:
        pass
    return ("ok", merged, True) if merged is not None else ("missing", None, False)


def _read_or_migrate_history(target_path: Path, history_dir: Path | None = None) -> dict | None:
    return read_history_state(target_path, history_dir=history_dir)[1]


def load_review_history(target_path: Path, *, prior_summary: Path | None = None, history_dir: Path | None = None) -> dict | None:
    if prior_summary is not None:
        try:
            st = os.lstat(prior_summary)
            is_reparse = os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400)
            if os.path.islink(prior_summary) or is_reparse or not prior_summary.is_file() or st.st_size > 2 * 1024 * 1024:
                return None
            obj = json.loads(prior_summary.read_text(encoding="utf-8-sig"))
            return obj if isinstance(obj, dict) else None
        except (OSError, ValueError):
            return None
    return _read_or_migrate_history(target_path, history_dir)


def _pid_alive(pid: int) -> bool:
    if type(pid) is not int or not (1 <= pid <= 2**31 - 1): return False
    if pid == os.getpid(): return True
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            h = k32.OpenProcess(0x1000, False, pid)
            if not h: return ctypes.get_last_error() == 5
            try:
                code = ctypes.c_ulong()
                return (int(code.value) == 259) if k32.GetExitCodeProcess(h, ctypes.byref(code)) else True
            finally:
                k32.CloseHandle(h)
        except Exception:
            return True
    try:
        os.kill(pid, 0); return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _prune_reservations(raw: Any, now: float) -> tuple[dict[str, dict[str, Any]], bool]:
    if not isinstance(raw, dict): return {}, bool(raw)
    live, changed = {}, False
    for tok, info in raw.items():
        valid_res = (
            isinstance(info, dict)
            and _is_finite_num(info.get("ts"))
            and _is_finite_num(info.get("ttl"))
            and type(info.get("pid")) is int
            and 1 <= info["pid"] <= 2**31 - 1
        )
        if not valid_res:
            changed = True; continue
        ts, ttl, pid = float(info["ts"]), max(60.0, float(info["ttl"])), int(info["pid"])
        if (now - ts) > ttl or not _pid_alive(pid): changed = True; continue
        live[str(tok)] = {"pid": pid, "ts": ts, "ttl": ttl}
    return live, changed


def acquire_review_slot(target_path: Path, *, max_rounds: int = 2, ttl_s: int = 1800, history_dir: Path | None = None) -> tuple[bool, str, int, dict | None, str, int]:
    """Atomically admit & reserve one review slot strictly from canonical disk history; fails closed on corrupt history."""
    p = history_file_for_target(target_path, history_dir)
    with _with_history_lock(p):
        now = time.time()
        st, disk_obj, migrated = read_history_state(target_path, history_dir=history_dir)
        if st == "corrupt": return False, "", 0, None, "CORRUPT_REVIEW_HISTORY", 0
        active, pruned = _prune_reservations((disk_obj or {}).get("active_reservations"), now)
        committed = get_prev_review_round(disk_obj)
        rgen = int((disk_obj or {}).get("rollback_gen") or 0) if isinstance(disk_obj, dict) else 0
        eff = committed + len(active)
        snap = dict(disk_obj) if isinstance(disk_obj, dict) else {}
        snap["target"], snap["review_round"], snap["rollback_gen"], snap["migrated_v"], snap["active_reservations"] = (
            str(canonical_paper_root(target_path)), committed, rgen, 1, active
        )
        if eff >= max_rounds:
            if migrated or pruned: _atomic_write_json(p, snap)
            return False, "", eff, (snap if disk_obj is not None else None), "ROUND_2_CAP", rgen
        token = uuid.uuid4().hex[:12]
        active[token] = {"pid": os.getpid(), "ts": now, "ttl": float(max(60, ttl_s))}
        snap["active_reservations"] = active
        _atomic_write_json(p, snap)
        return True, token, committed, (disk_obj if isinstance(disk_obj, dict) else None), "", rgen


def release_review_slot(target_path: Path, token: str, *, history_dir: Path | None = None) -> None:
    """Release an uncommitted in-flight review reservation on API failure or exception."""
    p = history_file_for_target(target_path, history_dir)
    if not token or not p.is_file(): return
    with _with_history_lock(p):
        st, obj = _read_json_state(p)
        if st != "ok" or not isinstance(obj, dict): return
        active, _ = _prune_reservations(obj.get("active_reservations"), time.time())
        if token in active:
            del active[token]; obj["active_reservations"] = active; _atomic_write_json(p, obj)


def _atomic_write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _with_history_lock(path: Path):
    import contextlib, threading
    @contextlib.contextmanager
    def _cm():
        path.parent.mkdir(parents=True, exist_ok=True)
        lp = path.with_suffix(path.suffix + ".lock")
        with _HIST_LOCKS.setdefault(str(lp.resolve()).lower(), threading.Lock()):
            fh = open(lp, "a+b")
            try:
                deadline = time.monotonic() + 10.0
                while True:
                    try:
                        if os.name == "nt":
                            import msvcrt
                            fh.seek(0)
                            if lp.stat().st_size == 0: fh.write(b"\0"); fh.flush()
                            fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if time.monotonic() >= deadline: raise TimeoutError(f"timed out locking review history {lp}")
                        time.sleep(0.02)
                yield
            finally:
                try:
                    if os.name == "nt": import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else: import fcntl; fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError: pass
                fh.close()
    return _cm()


_HIST_LOCKS: dict[str, Any] = {}


def save_review_history(
    target_path: Path, summary: dict, *, history_dir: Path | None = None,
    reservation_token: str = "", expected_gen: int | None = None, out_meta: dict[str, Any] | None = None,
) -> int:
    p = history_file_for_target(target_path, history_dir)
    with _with_history_lock(p):
        st, prev_obj, _ = read_history_state(target_path, history_dir=history_dir)
        if st == "corrupt":
            if out_meta is not None: out_meta.update(committed=False, commit_skipped="CORRUPT_REVIEW_HISTORY", error="CORRUPT_REVIEW_HISTORY", review_round=0)
            return 0
        prev = prev_obj or {}
        disk_round, cur_gen = get_prev_review_round(prev), int(prev.get("rollback_gen") or 0)
        def _skip(code: str) -> int:
            if out_meta is not None:
                out_meta.update(
                    committed=False, commit_skipped=code, error=code, review_round=disk_round,
                    best_score_6=prev.get("best_score_6"), best_manuscript_sha=str(prev.get("best_manuscript_sha") or ""),
                )
            return disk_round
        if expected_gen is not None and cur_gen != expected_gen: return _skip("STALE_ROLLBACK_GEN")
        active, _ = _prune_reservations(prev.get("active_reservations"), time.time())
        is_freeze = str(summary.get("mode") or "").lower() == "freeze"
        if is_freeze and active: return _skip("ACTIVE_REVIEW_IN_PROGRESS")
        if reservation_token:
            if reservation_token not in active: return _skip("EXPIRED_RESERVATION_TOKEN")
            del active[reservation_token]
        tri = summary.get("triage") if isinstance(summary.get("triage"), dict) else {}
        sb = summary.get("scoreboard") or tri.get("scoreboard") or {}
        rg = tri.get("regression_guard") if isinstance(tri.get("regression_guard"), dict) else {}
        eval_tier = str(summary.get("tier") or sb.get("current_tier") or "all").strip().lower()
        if eval_tier not in REVIEW_TIERS: eval_tier = "all"
        prev_th = prev.get("tier_history") if isinstance(prev.get("tier_history"), dict) else {}
        tier_hist: dict[str, dict[str, Any]] = {k: dict(v) for k, v in prev_th.items() if isinstance(v, dict)}
        raw_rr = summary.get("review_round")
        if is_freeze: rr_val = disk_round
        elif reservation_token: rr_val = disk_round + 1
        else: rr_val = max(disk_round, int(raw_rr)) if (_is_finite_num(raw_rr) and int(raw_rr) >= 0) else disk_round
        cur_t_score = sb.get(eval_tier) if eval_tier in ("method", "novelty", "exposition") else summary.get("consensus_score_6")
        cur_sha = str(summary.get("manuscript_sha") or "")
        prev_best_vals = [float(prev[k]) for k in ("best_score_6", "consensus_score_6") if _is_valid_score(prev.get(k))]
        prev_best = max(prev_best_vals) if prev_best_vals else None
        prev_best_sha = str(prev.get("best_manuscript_sha") or prev.get("manuscript_sha") or "")
        cand_raw = summary.get("consensus_score_6") if (reservation_token or is_freeze) else summary.get("best_score_6", rg.get("best_score_6", summary.get("consensus_score_6")))
        cand_best = float(cand_raw) if _is_valid_score(cand_raw) else None
        cand_sha = cur_sha if (reservation_token or is_freeze) else str(summary.get("best_manuscript_sha") or rg.get("best_manuscript_sha") or cur_sha)
        if prev_best is not None and (cand_best is None or prev_best > cand_best): best_sc, best_sha = round(prev_best, 2), prev_best_sha
        elif cand_best is not None: best_sc, best_sha = round(cand_best, 2), cand_sha or prev_best_sha
        else: best_sc, best_sha = None, ""
        reg_metric = float(cur_t_score) if _is_valid_score(cur_t_score) else (float(summary["consensus_score_6"]) if _is_valid_score(summary.get("consensus_score_6")) else None)
        fresh_rg = detect_score_regression(prev, reg_metric, cur_sha=cur_sha, cur_tier=eval_tier, freeze=is_freeze)
        fresh_rg["review_round"], fresh_rg["best_score_6"], fresh_rg["best_manuscript_sha"] = rr_val, best_sc, best_sha
        orig_state = str(tri.get("decision_state") or sb.get("decision_state") or "")
        orig_loop, orig_next = str(sb.get("loop_decision") or ""), str(sb.get("next_tier") or eval_tier)
        prev_pending = pp if (pp := str(prev.get("pending_rollback") or "").strip().lower()) in ("method", "novelty") else ""
        inc_pending = orig_next if (orig_loop == "pause_for_human_rollback" and orig_next in ("method", "novelty")) else ""
        merged_pending = "method" if "method" in (prev_pending, inc_pending) else ("novelty" if "novelty" in (prev_pending, inc_pending) else "")
        pending_tripped = bool(merged_pending and (orig_state not in ("INCOMPLETE_PANEL", "PENDING_HUMAN_ROLLBACK") or (inc_pending and merged_pending != inc_pending)))
        reg_tripped = bool(
            not pending_tripped and (fresh_rg.get("regression") or fresh_rg.get("round_cap_exceeded"))
            and orig_state not in ("INCOMPLETE_PANEL", "PENDING_HUMAN_ROLLBACK")
        )
        if pending_tripped:
            dec_state, rec_gate, rec_track = "PENDING_HUMAN_ROLLBACK", "pause_for_human_rollback", f"rollback_{merged_pending}"
            loop_dec, planned_next = "pause_for_human_rollback", merged_pending
        elif reg_tripped:
            dec_state, rec_track, loop_dec, planned_next = "REGRESSION_OR_ROUND_CAP", "pause_for_regression_compare", "pause_for_regression_compare", eval_tier
            rec_gate = "revert_or_compare_baseline" if fresh_rg.get("regression") else "compare_against_best_before_editing"
        else:
            dec_state, rec_gate = orig_state, str(tri.get("recommended_gate") or "")
            rec_track, loop_dec, planned_next = str(tri.get("recommended_track") or summary.get("recommended_track") or ""), orig_loop, orig_next
        if loop_dec == "pause_for_human_rollback":
            pending_rb = merged_pending or planned_next
            active_tier = str(prev.get("active_tier") or prev.get("current_tier") or eval_tier) if prev_pending else eval_tier
        elif prev_pending:
            pending_rb, active_tier = prev_pending, str(prev.get("active_tier") or prev.get("current_tier") or eval_tier)
        else:
            pending_rb, active_tier = "", eval_tier
        prev_slot = tier_hist.get(eval_tier) or {}
        prev_t_best = prev_slot.get("best") if _is_valid_score(prev_slot.get("best")) else None
        prev_t_best_sha = str(prev_slot.get("best_sha") or prev_slot.get("sha") or "")
        if _is_valid_score(cur_t_score) and (prev_t_best is None or float(cur_t_score) >= float(prev_t_best)):
            new_t_best, new_t_best_sha = round(float(cur_t_score), 2), cur_sha or prev_t_best_sha
        else:
            new_t_best, new_t_best_sha = prev_t_best, prev_t_best_sha
        tier_hist[eval_tier] = {
            "best": new_t_best, "best_sha": new_t_best_sha,
            "last": round(float(cur_t_score), 2) if _is_valid_score(cur_t_score) else prev_slot.get("last"),
            "last_sha": cur_sha or str(prev_slot.get("last_sha") or ""),
            "round": rr_val, "sha": new_t_best_sha, "passed": bool(loop_dec in ("advance_next_tier", "ready_for_stage3_final")),
        }
        snap = {
            "target": str(canonical_paper_root(target_path)), "manuscript_sha": cur_sha,
            "consensus_score_6": summary.get("consensus_score_6"), "composite_score_6": sb.get("composite_score_6", summary.get("consensus_score_6")),
            "best_score_6": best_sc, "best_manuscript_sha": best_sha, "review_round": rr_val, "rollback_gen": cur_gen, "migrated_v": 1,
            "active_tier": active_tier, "current_tier": active_tier, "planned_next_tier": planned_next, "pending_rollback": pending_rb,
            "tier_history": tier_hist, "active_reservations": active,
            "tier_scores": {k: sb[k] for k in ("method", "novelty", "exposition") if _is_valid_score(sb.get(k))},
            "rollback_history": list(prev["rollback_history"]) if isinstance(prev.get("rollback_history"), list) else [],
            "triage": {
                "evidence_blockers": tri.get("evidence_blockers") or [], "amplify_moves": (tri.get("amplify_moves") or [])[:3],
                "buried_assets": (tri.get("buried_assets") or [])[:3], "patch_accumulation": tri.get("patch_accumulation") or {},
                "same_claim_stall": tri.get("same_claim_stall") or {}, "advisor_recommended": bool(tri.get("advisor_recommended")),
                "escalation_reasons": sb.get("escalation_reasons") or [],
            },
        }
        _atomic_write_json(p, snap)
        if out_meta is not None:
            out_meta.update(
                committed=True, commit_skipped="", error="", review_round=rr_val, best_score_6=best_sc, best_manuscript_sha=best_sha,
                regression_guard=fresh_rg, reconciled=bool(pending_tripped or reg_tripped), pending_rollback=pending_rb,
                decision_state=dec_state, recommended_gate=rec_gate, recommended_track=rec_track, loop_decision=loop_dec, next_tier=planned_next,
            )
        return rr_val


def record_manual_rollback(target_path: Path, to_tier: str, *, reason: str = "", history_dir: Path | None = None) -> dict[str, Any]:
    """Record explicit human rollback (fails closed on corrupt history; bumps rollback_gen & resets review_round=0)."""
    dest = {"tier1": "method", "method": "method", "tier2": "novelty", "novelty": "novelty"}.get((to_tier or "").strip().lower(), "method")
    p = history_file_for_target(target_path, history_dir)
    with _with_history_lock(p):
        st, prev_obj, _ = read_history_state(target_path, history_dir=history_dir)
        if st == "corrupt":
            return {
                "ok": False, "action": "manual_rollback", "hard_stop": "CORRUPT_REVIEW_HISTORY", "exit_code": 2,
                "message": f"HARD STOP (CORRUPT_REVIEW_HISTORY): canonical history {p} is corrupt or unreadable; inspect/repair or delete it manually before rolling back.",
            }
        prev = prev_obj or {}
        from_tier = str(prev.get("active_tier") or prev.get("current_tier") or "exposition")
        hist = (list(prev["rollback_history"]) if isinstance(prev.get("rollback_history"), list) else []) + [
            {"from_tier": from_tier, "to_tier": dest, "reason": reason.strip() or "author requested rollback"}
        ]
        prev_th = prev.get("tier_history") if isinstance(prev.get("tier_history"), dict) else {}
        tier_hist = {k: dict(v) for k, v in prev_th.items() if isinstance(v, dict)}
        slot = dict(tier_hist.get(dest) or {}); slot["round"] = 0; tier_hist[dest] = slot
        next_gen = int(prev.get("rollback_gen") or 0) + 1
        snap = {
            "target": str(canonical_paper_root(target_path)), "manuscript_sha": prev.get("manuscript_sha", ""),
            "consensus_score_6": prev.get("consensus_score_6"), "composite_score_6": prev.get("composite_score_6"),
            "best_score_6": prev.get("best_score_6"), "best_manuscript_sha": prev.get("best_manuscript_sha", ""),
            "review_round": 0, "rollback_gen": next_gen, "migrated_v": 1, "active_tier": dest, "current_tier": dest,
            "planned_next_tier": dest, "pending_rollback": "", "tier_history": tier_hist, "active_reservations": {},
            "tier_scores": dict(prev["tier_scores"]) if isinstance(prev.get("tier_scores"), dict) else {},
            "rollback_history": hist[-20:],
            "triage": prev.get("triage") if isinstance(prev.get("triage"), dict) else {"evidence_blockers": []},
        }
        _atomic_write_json(p, snap)
    return {
        "ok": True, "action": "manual_rollback", "from_tier": from_tier, "current_tier": dest, "active_tier": dest,
        "rollback_gen": next_gen, "best_score_6": snap["best_score_6"], "reason": hist[-1]["reason"],
    }


def detect_score_regression(
    prev_summary: dict | None, cur_score: float | None, *, cur_sha: str = "", cur_tier: str = "all", freeze: bool = False
) -> dict[str, Any]:
    """Brake on >=0.5 score drop from a >=4.0 peak or >=3 consecutive manuscript-level rounds."""
    prev_best, prev_best_sha, prev_round = None, "", get_prev_review_round(prev_summary)
    if isinstance(prev_summary, dict):
        th = prev_summary.get("tier_history") if isinstance(prev_summary.get("tier_history"), dict) else None
        slot = th.get(cur_tier) if (th is not None and isinstance(th.get(cur_tier), dict)) else None
        if slot is not None:
            if _is_finite_num(slot.get("best")): prev_best = float(slot["best"])
            prev_best_sha = str(slot.get("best_sha") or slot.get("sha") or prev_summary.get("best_manuscript_sha") or "")
        elif th is None:
            prev_tier = str(prev_summary.get("active_tier") or prev_summary.get("current_tier") or prev_summary.get("tier") or "")
            prev_ts = prev_summary.get("tier_scores") if isinstance(prev_summary.get("tier_scores"), dict) else {}
            if (cur_tier == "all") or (not prev_tier) or (prev_tier == cur_tier):
                vals = [float(x) for x in (prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")) if _is_finite_num(x)]
                prev_best = max(vals) if vals else None
            elif _is_finite_num(prev_ts.get(cur_tier)): prev_best = float(prev_ts[cur_tier])
            prev_best_sha = str(prev_summary.get("best_manuscript_sha") or prev_summary.get("manuscript_sha") or "")
        else:
            prev_best_sha = str(prev_summary.get("best_manuscript_sha") or prev_summary.get("manuscript_sha") or "")
    cur_round = prev_round + (1 if (cur_score is not None and not freeze) else 0)
    hist_best_vals = [
        float(x)
        for x in ([prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")] if isinstance(prev_summary, dict) else [])
        if _is_finite_num(x)
    ]
    overall_prev_best = max(hist_best_vals) if hist_best_vals else None
    overall_prev_sha = (
        str((prev_summary or {}).get("best_manuscript_sha") or (prev_summary or {}).get("manuscript_sha") or "")
        if isinstance(prev_summary, dict)
        else ""
    )
    if cur_score is not None and (overall_prev_best is None or cur_score >= overall_prev_best):
        new_best, new_best_sha = round(float(cur_score), 2), cur_sha or overall_prev_sha
    else:
        new_best, new_best_sha = overall_prev_best, overall_prev_sha
    delta = round(float(cur_score) - prev_best, 2) if (cur_score is not None and prev_best is not None) else None
    regressed = bool(prev_best is not None and cur_score is not None and prev_best >= 4.0 and (prev_best - cur_score) >= 0.5)
    round_cap = bool(not freeze and cur_round >= 3 and prev_best is not None and cur_score is not None and (cur_score - prev_best) < 0.5)
    code = "SCORE_REGRESSION_REVERT" if regressed else ("REVIEW_ROUND_CAP" if round_cap else "")
    if regressed:
        advice = (
            f"STOP (SCORE_REGRESSION_REVERT): score dropped from peak {prev_best:.1f} (sha={prev_best_sha or '?'}) "
            f"to {cur_score:.1f} ({delta:+.1f}). Stop stacking single-review patches — run "
            "`rds review <draft> --compare <best_snapshot>` to audit contribution dilution and revert if the baseline wins."
        )
    elif round_cap:
        advice = (
            f"STOP (REVIEW_ROUND_CAP): {cur_round} consecutive single-review rounds without gaining >=0.5 over peak "
            f"{prev_best:.1f}. Use `--mode freeze` or explicitly reset via `--rollback tier1|tier2`."
        )
    else:
        advice = ""
    return {
        "regression": regressed, "round_cap_exceeded": round_cap, "code": code,
        "prev_best_score_6": prev_best, "prev_best_sha": prev_best_sha,
        "best_score_6": new_best, "best_manuscript_sha": new_best_sha,
        "review_round": cur_round, "delta_vs_best": delta, "advice": advice,
    }


def build_triage(
    reviews: list[dict], *, prev_summary: dict | None = None, stall_prior: dict | None = None,
    cur_score: float | None = None, cur_sha: str = "", tier: str = "all", freeze: bool = False, panel_complete: bool = True,
) -> dict:
    """Split defects (`[EVIDENCE]` vs `[STORY/PROSE]`), surface amplification moves & single-authority tier routing."""
    ev, prose, amplifies, buried, big_discs, cs_counters, ai_tells = [], [], [], [], [], [], []
    undersold = patchwork_bloat_votes = ai_slop_votes = 0
    ai_risk_rank, max_ai_risk = {"unknown": -1, "low": 0, "medium": 1, "high": 2}, "unknown"
    valid_reviews = [r for r in reviews if r.get("ok")]
    for r in valid_reviews:
        if str(r.get("claim_alignment") or "").lower() == "undersold": undersold += 1
        if r.get("patchwork_bloat_flag") is True: patchwork_bloat_votes += 1
        r_ai = (s if (s := str(r.get("ai_slop_risk") or "unknown").lower()) in ai_risk_rank else "unknown")
        if ai_risk_rank[r_ai] > ai_risk_rank[max_ai_risk]: max_ai_risk = r_ai
        if r_ai in ("medium", "high"): ai_slop_votes += 1
        ai_tells.extend(as_str_list(r.get("ai_slop_tells")))
        if bd := str(r.get("big_discovery_one_liner") or "").strip(): big_discs.append(bd)
        if cs := str(r.get("common_sense_counterexample") or "").strip(): cs_counters.append(cs)
        for b in (r.get("blockers") or []): (ev if b.get("kind") == "evidence" else prose).append(b)
        amplifies.extend(r.get("amplify_moves") or []); buried.extend(r.get("buried_assets") or [])
    fatal_ev = [b for b in ev if b.get("severity") in ("fatal", "critical", "major")]
    raw_major_ev = [
        b for b in ev
        if b.get("severity") in ("fatal", "critical", "major")
        or (b.get("demote_reason") == "over_5_cap" and b.get("severity_given") in ("fatal", "critical", "major"))
    ]
    missing_sq = sum(1 for b in (ev + prose) if b.get("severity") in ("fatal", "critical", "major") and not b.get("search_quote"))
    non_exp_fixes = [b for b in fatal_ev if b.get("cheapest_fix") in (CHEAPEST_FIX_ENUM - {"experiment"})]
    has_amp = bool(amplifies or buried or undersold)
    triage: dict[str, Any] = {
        "recommended_gate": "continue_revision", "decision_state": "CONTINUE_CURRENT_TIER", "decision_reasons": [],
        "revision_order": ["amplify_first", "fix_blockers"] if has_amp else ["fix_blockers"],
        "evidence_blockers": ev, "prose_blockers": prose, "amplify_moves": amplifies,
        "buried_assets": list(dict.fromkeys(buried)), "big_discovery_one_liners": list(dict.fromkeys(big_discs)),
        "patchwork_bloat_flagged": patchwork_bloat_votes > 0, "common_sense_counterexamples": list(dict.fromkeys(cs_counters)),
        "ai_slop_risk": max_ai_risk, "ai_slop_tells": list(dict.fromkeys(ai_tells)),
        "counts": {
            "evidence": len(ev), "prose": len(prose), "fatal_or_major_evidence": len(fatal_ev),
            "claim_first_cheapest_fixes": len(non_exp_fixes), "amplify_moves": len(amplifies),
            "undersold": undersold, "patchwork_bloat": patchwork_bloat_votes,
            "common_sense_counterexamples": len(cs_counters), "ai_slop_flagged": ai_slop_votes,
            "missing_search_quote": missing_sq,
        },
    }
    has_disk_blk = isinstance(prev_summary, dict) and isinstance(prev_summary.get("triage"), dict) and isinstance(prev_summary["triage"].get("evidence_blockers"), list)
    disk_stall = detect_repeated_claim_stall(prev_summary, triage)
    eff_stall = disk_stall if has_disk_blk else detect_repeated_claim_stall(stall_prior, triage)
    triage["same_claim_stall"] = eff_stall
    ok_scores = [float(r["score_6"]) for r in valid_reviews if _is_finite_num(r.get("score_6"))]
    eff_score = cur_score if cur_score is not None else (round(sum(ok_scores) / len(ok_scores), 2) if ok_scores else None)
    eff_tier = (t if (t := (tier or "all").strip().lower()) in REVIEW_TIERS else "all")
    sub_avg, dim_votes = {}, {}
    for k in ("method", "novelty", "exposition", "question_tension", "evidence_validity"):
        vals = [float((r.get("subscores") or {})[k]) for r in valid_reviews if _is_finite_num((r.get("subscores") or {}).get(k))]
        dim_votes[k] = len(vals)
        if vals: sub_avg[k] = round(sum(vals) / len(vals), 2)
    triage["subscores"], triage["dimension_votes"] = sub_avg, dim_votes
    reg_metric = sub_avg.get(eff_tier) if eff_tier in ("method", "novelty", "exposition") and eff_tier in sub_avg else eff_score
    reg = detect_score_regression(prev_summary, reg_metric, cur_sha=cur_sha, cur_tier=eff_tier, freeze=freeze)
    triage["regression_guard"] = reg

    merged_tiers: dict[str, float] = {}
    prev_sha = str((prev_summary or {}).get("manuscript_sha") or "") if isinstance(prev_summary, dict) else ""
    if (not freeze) and ((not cur_sha) or (not prev_sha) or (cur_sha == prev_sha)) and isinstance(prev_summary, dict):
        prev_ts = prev_summary.get("tier_scores") or prev_summary.get("subscores") or {}
        for k in ("method", "novelty", "exposition"):
            if _is_finite_num(prev_ts.get(k)): merged_tiers[k] = round(float(prev_ts[k]), 2)
    if eff_tier in ("method", "novelty", "exposition"):
        if eff_tier in sub_avg: merged_tiers[eff_tier] = sub_avg[eff_tier]
    else:
        merged_tiers.update(sub_avg)
    tier_vals = [merged_tiers[k] for k in ("method", "novelty", "exposition") if k in merged_tiers]
    composite_score = round(sum(tier_vals) / len(tier_vals), 2) if tier_vals else eff_score

    esc_rank = {"none": 0, "rollback_to_tier2": 1, "rollback_to_tier1": 2}
    esc_target = "none"
    esc_reasons: list[str] = []
    for r in valid_reviews:
        en = str(r.get("escalation_needed") or "none").lower()
        if esc_rank.get(en, 0) > esc_rank[esc_target]:
            esc_target = en
        er = str(r.get("escalation_reason") or "").strip()
        if en in ("rollback_to_tier1", "rollback_to_tier2") and er:
            esc_reasons.append(er)
    prev_pending_rb = str((prev_summary or {}).get("pending_rollback") or "").strip().lower() if isinstance(prev_summary, dict) else ""
    if prev_pending_rb in ("method", "novelty") and esc_target == "none":
        esc_target = "rollback_to_tier1" if prev_pending_rb == "method" else "rollback_to_tier2"
        esc_reasons.append(f"unapproved pending_rollback={prev_pending_rb} in review history")

    m_sc, n_sc, e_sc = merged_tiers.get("method"), merged_tiers.get("novelty"), merged_tiers.get("exposition")
    qt_sc, ev_sc = merged_tiers.get("question_tension"), merged_tiers.get("evidence_validity")
    all_three_pass = all(isinstance(v, (int, float)) and v >= 4.5 for v in (m_sc, n_sc, e_sc)) and (qt_sc is None or qt_sc >= 4.5) and (ev_sc is None or ev_sc >= 4.5)
    req_freeze_dims = ("method", "novelty", "exposition", "question_tension", "evidence_validity")
    freeze_dims_ok = bool(valid_reviews) and all(dim_votes[k] == len(valid_reviews) for k in req_freeze_dims)
    if freeze:
        all_three_pass = all(isinstance(v, (int, float)) and v >= 4.5 for v in (m_sc, n_sc, e_sc, qt_sc, ev_sc))
    major_prose = [b for b in prose if str(b.get("severity") or "").lower() in ("fatal", "critical", "major")]
    ai_ok_freeze = (
        all(str(r.get("ai_slop_risk") or "unknown").lower() == "low" for r in valid_reviews)
        if freeze else max_ai_risk in ("low", "unknown")
    )
    freeze_ready = eff_tier in ("exposition", "all") and eff_score is not None and eff_score >= 4.5 and all_three_pass and ai_ok_freeze
    exp_work = bool(major_prose or ai_slop_votes > 0 or (e_sc is not None and e_sc < 4.5) or ((prose or has_amp) and not freeze_ready))
    reasons = [
        lbl for cond, lbl in (
            (not valid_reviews, "no_valid_reviews"), (freeze and not panel_complete, "incomplete_freeze_panel"),
            (freeze and not freeze_dims_ok, "missing_freeze_subscores"), (esc_target != "none", f"escalation:{esc_target}"),
            (disk_stall["same_claim_stall"], "same_claim_stall"), (reg["regression"], "score_regression"),
            (reg["round_cap_exceeded"], "round_cap_exceeded"), (bool(fatal_ev), "fatal_or_major_evidence"),
            (m_sc is not None and m_sc < 4.5, "method_below_threshold"),
            (ev_sc is not None and ev_sc < 4.5, "evidence_validity_below_threshold"),
            (patchwork_bloat_votes > 0, "patchwork_bloat"), (n_sc is not None and n_sc < 4.5, "novelty_below_threshold"),
            (qt_sc is not None and qt_sc < 4.5, "question_tension_below_threshold"),
            (exp_work, "exposition_or_prose_work"), (eff_score is not None and eff_score < 4.5, "overall_below_threshold"),
        ) if cond
    ]

    # Single authoritative state machine (all gate/track/loop outputs derive strictly from `state`).
    if not valid_reviews or (freeze and (not panel_complete or not freeze_dims_ok)):
        state, rec_gate, rec_track, loop_dec, next_tier = "INCOMPLETE_PANEL", "incomplete_panel", "incomplete_panel", "incomplete_panel", eff_tier
    elif esc_target != "none":
        rb_dest = "method" if esc_target == "rollback_to_tier1" else "novelty"
        state, rec_gate, rec_track = "PENDING_HUMAN_ROLLBACK", "pause_for_human_rollback", f"rollback_{rb_dest}"
        loop_dec, next_tier = "pause_for_human_rollback", rb_dest
    elif disk_stall["same_claim_stall"] or reg["regression"] or reg["round_cap_exceeded"]:
        state = "REGRESSION_OR_ROUND_CAP"
        rec_gate = (
            "stop_rethink_claim" if disk_stall["same_claim_stall"]
            else ("revert_or_compare_baseline" if reg["regression"] else "compare_against_best_before_editing")
        )
        rec_track, loop_dec, next_tier = "pause_for_regression_compare", "pause_for_regression_compare", eff_tier
    elif fatal_ev or (m_sc is not None and m_sc < 4.5) or (ev_sc is not None and ev_sc < 4.5):
        state, rec_track, loop_dec, next_tier = "EVIDENCE_BLOCKED", "track1_method_upgrade", "continue_current_tier", eff_tier
        rec_gate = "claim_before_code_triage" if (fatal_ev and len(non_exp_fixes) == len(fatal_ev)) else "return_to_experiment_loop"
    elif patchwork_bloat_votes > 0 or (n_sc is not None and n_sc < 4.5) or (qt_sc is not None and qt_sc < 4.5):
        state, rec_gate, rec_track, loop_dec, next_tier = "STRUCTURE_REVISION", "prose_polish", "track2_structural_refactor", "continue_current_tier", eff_tier
    elif eff_tier == "method" and m_sc is not None and m_sc >= 4.5 and (eff_score is None or eff_score >= 4.5):
        state, rec_gate, rec_track, loop_dec, next_tier = "ADVANCE_TIER", "advance_next_tier", "advance_to_novelty", "advance_next_tier", "novelty"
    elif eff_tier == "novelty" and n_sc is not None and n_sc >= 4.5 and (eff_score is None or eff_score >= 4.5):
        state, rec_gate, rec_track, loop_dec, next_tier = "ADVANCE_TIER", "advance_next_tier", "advance_to_exposition", "advance_next_tier", "exposition"
    elif major_prose or ai_slop_votes > 0 or (e_sc is not None and e_sc < 4.5):
        state, rec_gate, rec_track, loop_dec, next_tier = "PROSE_REVISION", "prose_polish", "track3_bounded_polish", "continue_current_tier", eff_tier
    elif freeze_ready:
        state, rec_gate, rec_track, loop_dec, next_tier = "READY_TO_FREEZE", "ready_to_freeze", "ready_to_freeze", "ready_for_stage3_final", "stage3_final"
    elif prose or has_amp:
        state, rec_gate, rec_track, loop_dec, next_tier = "PROSE_REVISION", "prose_polish", "track3_bounded_polish", "continue_current_tier", eff_tier
    else:
        state, rec_gate, rec_track, loop_dec, next_tier = "CONTINUE_CURRENT_TIER", "continue_revision", f"continue_{eff_tier}", "continue_current_tier", eff_tier

    seen_pacc, dedup_major_ev = set(), []
    for b in raw_major_ev:
        th, iss = str(b.get("threatens") or "").strip(), str(b.get("issue") or "").strip()
        if not th or b.get("cheapest_fix") not in CHEAPEST_FIX_ENUM: continue
        key = (" ".join(th.lower().split()), " ".join(iss.lower().split()), str(b.get("destination") or ""))
        if key not in seen_pacc: seen_pacc.add(key); dedup_major_ev.append(b)
    narrow_maj = sum(1 for b in dedup_major_ev if b.get("cheapest_fix") == "narrow")
    amp_maj = sum(1 for b in dedup_major_ev if b.get("cheapest_fix") == "amputate-reframe")
    p_pairs = (
        (len(dedup_major_ev) >= 3, f"raw_major_evidence={len(dedup_major_ev)}"),
        (narrow_maj >= 2, f"narrow_majors={narrow_maj}"),
        (amp_maj >= 1, f"amputate_reframe={amp_maj}"),
        (bool(eff_stall["same_claim_stall"]), "same_claim_stall"),
        (esc_target != "none", f"escalation:{esc_target}"),
    )
    p_reasons = [r for cond, r in p_pairs if cond]
    triage["patch_accumulation"] = {
        "triggered": bool(p_reasons), "raw_major_evidence": len(dedup_major_ev),
        "narrow_majors": narrow_maj, "amputate_majors": amp_maj, "reasons": p_reasons,
        "recommended_command": "rds review --mode advisor",
        "advice": "STOP incremental caveat-patching; run `rds review --mode advisor` to amputate dead scaffolding or rebuild the main spine." if p_reasons else "",
    }
    triage["advisor_recommended"] = bool(p_reasons)
    triage.update(decision_state=state, decision_reasons=reasons, recommended_gate=rec_gate, recommended_track=rec_track, scoreboard={
        "overall_score_6": eff_score, "composite_score_6": composite_score, "best_score_6": reg["best_score_6"], "delta_vs_best": reg["delta_vs_best"],
        "method": m_sc, "novelty": n_sc, "exposition": e_sc, "question_tension": qt_sc, "evidence_validity": ev_sc,
        "current_tier": eff_tier, "next_tier": next_tier, "loop_decision": loop_dec, "decision_state": state,
        "panel_complete": bool(panel_complete and valid_reviews and (freeze_dims_ok if freeze else True)),
        "escalation_needed": esc_target, "escalation_reasons": list(dict.fromkeys(esc_reasons)),
    })
    return triage


def pairwise_verdict(votes: dict[str, int], *, first_n: int = 3, max_n: int = 5) -> tuple[str, str]:
    """3->5 sequential blind pairwise ratchet with contribution-salience & simplicity tie-break."""
    w, l, t = int(votes.get("candidate", 0)), int(votes.get("baseline", 0)), int(votes.get("tie", 0))
    n, tally = w + l + t, f"{w}W/{l}L/{t}T"
    regress, dilutions = int(votes.get("candidate_soundness_regressions", 0)), int(votes.get("candidate_contribution_dilutions", 0))
    simpler, salience = int(votes.get("candidate_simpler", 0)), int(votes.get("candidate_salience_wins", 0))
    if n < first_n: return "need_more", f"only {n} judge(s); need >= {first_n}"
    if regress * 2 > n: return "revert_soundness_regression", f"majority ({regress}/{n}) flagged soundness regression in candidate"
    if dilutions * 2 > n: return "revert_contribution_dilution", f"majority ({dilutions}/{n}) flagged contribution dilution in candidate"
    if w - l >= 2: return "keep_candidate", f"candidate ahead by >= 2 votes ({tally})"
    if l - w >= 2: return "keep_baseline", f"baseline ahead by >= 2 votes ({tally})"
    if n < max_n: return "need_more", f"inconclusive after {n} judges ({tally}); run up to {max_n}"
    if (simpler * 2 > n or salience * 2 > n) and regress == 0 and dilutions == 0:
        basis = f"{salience}/{n} sharper contribution" if salience * 2 > n else f"{simpler}/{n} simpler"
        return "keep_candidate", f"tie after {n} judges ({tally}) broken by {basis} (0 regressions, 0 dilutions)"
    return "keep_baseline", f"inconclusive after {n} judges ({tally}) without clean win ({simpler}/{n} simpler, {salience}/{n} salience, {regress} reg, {dilutions} dil)"
