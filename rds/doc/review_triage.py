"""Review triage, canonical history locks, and shared <=2-round cross-mode error budget (`rds.doc.review_triage`).

Unifies `review_triage_lib.py` using `rds.kernel.fs` for atomic JSON writes, locks, and PID checks.
Adds a shared `<=2`-round self-review budget keyed by `(canonical_paper_root, full_evidence_sha256)` across ALL modes.
"""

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

from rds.doc import review_core as _core
from rds.kernel import fs as _fs

sys.dont_write_bytecode = True

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{3,}|[\u4e00-\u9fff]{2,}")
_STOP = frozenset({"the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "not", "paper", "section"})
SEV_RANK = {"fatal": 0, "critical": 0, "major": 1, "minor": 2}
KIND_RANK = {"evidence": 0, "presentation": 1}
CHEAPEST_FIX_ENUM = _core.CHEAPEST_FIX_ENUM
REVIEW_TIERS = ("all", "method", "novelty", "exposition")
ESCALATION_ENUM = ("none", "rollback_to_tier2", "rollback_to_tier1")
MAX_MAJOR_BLOCKERS = 5
MAX_SELF_REVIEW_ROUNDS = 2
_SECTION_SUBDIRS = frozenset({"sections", "sections_en", "sections_zh", "sec", "chapters", "plans"})
_EXPORT_SUBDIRS = frozenset({
    "exports", "export", "build", "out", "dist", "release", "camera", "camera_ready",
    "pdf", "pdfs", "output", "artifacts",
})

# Re-export rubric/prompt builders from `review_core` for single-stop convenience.
archetype_rubric_clause = _core.archetype_rubric_clause
tier_rubric_clause = _core.tier_rubric_clause
build_tier_prompt_tail = _core.build_tier_prompt_tail
build_code_audit_prompt = _core.build_code_audit_prompt
validate_code_audit_payload = _core.validate_code_audit_payload
as_str_list = _core.as_str_list
extract_json_payload = _core.extract_json_payload


def _is_finite_num(v: Any) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or (isinstance(v, int) and abs(v) > 10**18):
        return False
    try:
        return math.isfinite(float(v))
    except OverflowError:
        return False


def _is_valid_score(v: Any) -> bool:
    return _is_finite_num(v) and 1.0 <= float(v) <= 6.0


def _is_nonneg_int(v: Any) -> bool:
    return type(v) is int and 0 <= v <= 10**9


def _norm_cheapest_fix(raw: Any) -> str:
    val = str(raw or "").strip().lower().replace("_", "-")
    return val if val in CHEAPEST_FIX_ENUM else ""


def _content_words(text: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(text or "") if w.lower() not in _STOP}


def _is_section_subdir_name(name: str) -> bool:
    nl = name.lower()
    return nl in _SECTION_SUBDIRS or nl.startswith("sections")


def _dir_has_markers(d: Path, *, allow_md: bool) -> bool:
    if not d.is_dir():
        return False
    if (d / "paper_gate.json").is_file():
        return True
    try:
        for p in d.iterdir():
            nl = p.name.lower()
            if p.is_dir():
                if nl.startswith("sections") and any(p.glob("*.tex")):
                    return True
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


def canonical_paper_root(target_path: Path) -> Path:
    rp = target_path.expanduser().resolve()
    start = rp.parent if (rp.is_file() or (not rp.exists() and rp.suffix.lower() in (".tex", ".pdf", ".md"))) else rp
    cur, pdf_root, exp_root, saw_export = start, None, None, False
    while True:
        has_git = (cur / ".git").exists()
        if cur.name.lower() == "latex" and not has_git and cur.parent != cur and _latex_parent_is_root(cur.parent):
            return cur.parent
        if not _is_section_subdir_name(cur.name) and _is_paper_root(cur):
            return cur
        if cur.name.lower() in _EXPORT_SUBDIRS or cur.name.lower() == "latex":
            saw_export = True
        else:
            if cur != start and saw_export:
                if pdf_root is None and _dir_has_pdf(cur):
                    pdf_root = cur
                if exp_root is None:
                    exp_root = cur
            saw_export = False
        if has_git or cur.parent == cur:
            break
        cur = cur.parent
    if pdf_root is not None:
        return pdf_root
    if exp_root is not None:
        return exp_root
    if not (start / ".git").exists() and start.parent != start and (_is_section_subdir_name(start.name) or (start.name.lower() == "latex" and _latex_parent_is_root(start.parent))):
        return start.parent
    return start


def _hash_history_path(p: Path, root: Path) -> Path:
    norm = str(p).lower() if (os.name == "nt" or sys.platform == "darwin") else str(p)
    return root / f"{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]}.json"


def history_file_for_target(target_path: Path, history_dir: Path | None = None) -> Path:
    root = history_dir if history_dir is not None else (Path.home() / ".rds" / "review_history")
    return _hash_history_path(canonical_paper_root(target_path), root)


def _budget_file_for_target(target_path: Path, history_dir: Path | None = None) -> Path:
    root = history_dir if history_dir is not None else (Path.home() / ".rds" / "review_history")
    canon = canonical_paper_root(target_path)
    norm = str(canon).lower() if (os.name == "nt" or sys.platform == "darwin") else str(canon)
    return root / f"budget_{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]}.json"


def _normalize_full_sha(evidence_sha256: str) -> str:
    s = str(evidence_sha256 or "").strip().lower()
    if len(s) == 64 and all(c in "0123456789abcdef" for c in s):
        return s
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def resolve_budget_evidence_sha(target_path: Path, fallback_sha: str = "") -> str:
    """Resolve canonical scientific evidence digest shared across all review modes (`paper_basis.json` first)."""
    canon = canonical_paper_root(target_path)
    roots = (canon, canon.parent) if (canon.parent != canon and any((canon.parent / mk).exists() for mk in (".git", "GOAL.md", "program.json", ".rds"))) else (canon,)
    for r in roots:
        bp = r / ".rds" / "paper_basis.json"
        if bp.is_file() and isinstance(obj := _fs.read_json_safe(bp, reject_links=True), dict):
            bsha = str(obj.get("evidence_sha256") or obj.get("evidence_sha16") or obj.get("basis_sha16") or "").strip()
            if bsha:
                return _normalize_full_sha(bsha)
    return _normalize_full_sha(fallback_sha)


def _prune_budget_pending(raw: Any, now: float) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    return {
        str(tok): {"mode": str(v.get("mode") or "review"), "pid": int(v["pid"]), "ts": float(v["ts"]), "ttl": max(60.0, float(v["ttl"]))}
        for tok, v in raw.items()
        if isinstance(v, dict) and _is_finite_num(v.get("ts")) and _is_finite_num(v.get("ttl")) and type(v.get("pid")) is int and 1 <= v["pid"] <= 2**31 - 1 and (now - float(v["ts"])) <= max(60.0, float(v["ttl"])) and _fs.pid_alive(int(v["pid"]), default_invalid=True)
    }


def _update_budget_entry(target_path: Path, evidence_sha256: str, *, mode: str, max_rounds: int, history_dir: Path | None, op: str, token: str = "", ttl_s: int = 1800) -> dict[str, Any]:
    full_sha, bpath, cap, now = _normalize_full_sha(evidence_sha256), _budget_file_for_target(target_path, history_dir), max(1, int(max_rounds)), time.time()
    with _fs.program_lock(bpath):
        raw = _fs.read_json_safe(bpath, reject_links=True) if bpath.is_file() else None
        if bpath.is_file() and raw is None:
            return {"allowed": False, "code": "CORRUPT_REVIEW_BUDGET", "used": cap, "limit": cap, "evidence_sha256": full_sha, "modes_used": [], "token": ""}
        store = dict(raw) if isinstance(raw, dict) else {"schema": "rds.review_budget.v1", "target": str(canonical_paper_root(target_path)), "entries": {}}
        entries = store.setdefault("entries", {})
        cur = dict(entries[full_sha]) if isinstance(entries.get(full_sha), dict) else {"rounds": 0, "modes": [], "events": [], "pending": {}}
        used, modes, events = int(cur.get("rounds") or 0), [str(m) for m in (cur.get("modes") or []) if str(m)], list(cur.get("events") or [])
        pending, dirty = _prune_budget_pending(cur.get("pending"), now), bool(cur.get("pending")) and len(_prune_budget_pending(cur.get("pending"), now)) != len(cur.get("pending") or {})
        m_tag = str(mode or "review").strip().lower()
        if op == "release":
            if token and pending.pop(token, None) is not None:
                entries[full_sha] = {"rounds": used, "modes": modes, "events": events[-16:], "pending": pending}
                _fs.atomic_write_json(bpath, store, indent=2, fsync=True)
            return {"allowed": True, "code": "OK", "used": used, "limit": cap, "evidence_sha256": full_sha, "modes_used": modes, "token": ""}
        if op == "commit":
            pending.pop(token, None) if token else None
            if used >= cap:
                entries[full_sha] = {"rounds": used, "modes": modes, "events": events[-16:], "pending": pending}
                _fs.atomic_write_json(bpath, store, indent=2, fsync=True)
                return {"allowed": False, "code": "REVIEW_ERROR_BUDGET_EXHAUSTED", "used": used, "limit": cap, "evidence_sha256": full_sha, "modes_used": modes, "token": "", "message": f"HARD STOP (REVIEW_ERROR_BUDGET_EXHAUSTED): {used}/{cap} self-review rounds already spent for evidence sha {full_sha[:16]} across modes {modes}. Change the underlying evidence or obtain human review."}
            used += 1
            modes.append(m_tag) if m_tag not in modes else None
            events.append({"mode": m_tag, "ts": _fs.utc_now(), "round": used})
            entries[full_sha] = {"rounds": used, "modes": modes, "events": events[-16:], "pending": pending}
            _fs.atomic_write_json(bpath, store, indent=2, fsync=True)
            return {"allowed": True, "code": "OK", "used": used, "limit": cap, "evidence_sha256": full_sha, "modes_used": modes, "token": ""}
        eff_used = used + len(pending)
        if eff_used >= cap:
            if dirty:
                entries[full_sha] = {"rounds": used, "modes": modes, "events": events[-16:], "pending": pending}
                _fs.atomic_write_json(bpath, store, indent=2, fsync=True)
            return {"allowed": False, "code": "REVIEW_ERROR_BUDGET_EXHAUSTED", "used": eff_used, "limit": cap, "evidence_sha256": full_sha, "modes_used": modes, "token": "", "message": f"HARD STOP (REVIEW_ERROR_BUDGET_EXHAUSTED): {eff_used}/{cap} self-review rounds already spent for evidence sha {full_sha[:16]} across modes {modes}. Change the underlying evidence or obtain human review."}
        if op == "reserve":
            tok = uuid.uuid4().hex[:12]
            pending[tok] = {"mode": m_tag, "pid": os.getpid(), "ts": now, "ttl": float(max(60, ttl_s))}
            entries[full_sha] = {"rounds": used, "modes": modes, "events": events[-16:], "pending": pending}
            _fs.atomic_write_json(bpath, store, indent=2, fsync=True)
            return {"allowed": True, "code": "OK", "used": used, "pending": len(pending), "limit": cap, "evidence_sha256": full_sha, "modes_used": modes, "token": tok}
        return {"allowed": True, "code": "OK", "used": used, "pending": len(pending), "limit": cap, "evidence_sha256": full_sha, "modes_used": modes, "token": ""}


def reserve_shared_review_budget(target_path: Path, evidence_sha256: str, *, mode: str = "review", max_rounds: int = MAX_SELF_REVIEW_ROUNDS, ttl_s: int = 1800, history_dir: Path | None = None) -> dict[str, Any]:
    return _update_budget_entry(target_path, resolve_budget_evidence_sha(target_path, evidence_sha256), mode=mode, max_rounds=max_rounds, history_dir=history_dir, op="reserve", ttl_s=ttl_s)


def commit_shared_review_budget(target_path: Path, evidence_sha256: str, token: str = "", *, mode: str = "review", max_rounds: int = MAX_SELF_REVIEW_ROUNDS, history_dir: Path | None = None) -> dict[str, Any]:
    return _update_budget_entry(target_path, resolve_budget_evidence_sha(target_path, evidence_sha256), mode=mode, max_rounds=max_rounds, history_dir=history_dir, op="commit", token=token)


def release_shared_review_budget(target_path: Path, evidence_sha256: str, token: str, *, history_dir: Path | None = None) -> None:
    if token:
        _update_budget_entry(target_path, resolve_budget_evidence_sha(target_path, evidence_sha256), mode="review", max_rounds=MAX_SELF_REVIEW_ROUNDS, history_dir=history_dir, op="release", token=token)


def check_shared_review_budget(target_path: Path, evidence_sha256: str, *, mode: str = "review", max_rounds: int = MAX_SELF_REVIEW_ROUNDS, history_dir: Path | None = None, record: bool = False) -> dict[str, Any]:
    """Shared cross-mode <=2-round self-review error budget keyed by `(canonical_paper_root, evidence_sha256)`."""
    return _update_budget_entry(target_path, resolve_budget_evidence_sha(target_path, evidence_sha256), mode=mode, max_rounds=max_rounds, history_dir=history_dir, op=("commit" if record else "check"))


def _validate_history_schema(obj: dict[str, Any]) -> bool:
    if not obj:
        return False
    for k in ("review_round", "rollback_gen", "migrated_v"):
        if k in obj and not _is_nonneg_int(obj[k]):
            return False
    if obj.get("migrated_v") == 1 and "review_round" not in obj:
        return False
    if not any(k in obj for k in ("review_round", "tier_history", "best_score_6", "consensus_score_6", "active_reservations")):
        return False
    for k in ("best_score_6", "consensus_score_6", "composite_score_6"):
        if k in obj and obj[k] is not None and not _is_valid_score(obj[k]):
            return False
    if (ar := obj.get("active_reservations")) is not None:
        if not isinstance(ar, dict):
            return False
        for info in ar.values():
            if not isinstance(info, dict) or type(info.get("pid")) is not int or not (1 <= info["pid"] <= 2**31 - 1):
                return False
            if not (_is_finite_num(info.get("ts")) and _is_finite_num(info.get("ttl")) and 0.0 < float(info["ttl"]) <= 1e9):
                return False
    if (th := obj.get("tier_history")) is not None:
        if not isinstance(th, dict):
            return False
        for slot in th.values():
            if not isinstance(slot, dict) or ("round" in slot and not _is_nonneg_int(slot["round"])):
                return False
            if any(slot.get(sk) is not None and not _is_valid_score(slot[sk]) for sk in ("best", "last")):
                return False
    if (ts := obj.get("tier_scores")) is not None:
        if not isinstance(ts, dict) or any(v is not None and not _is_valid_score(v) for v in ts.values()):
            return False
    if "pending_rollback" in obj and (not isinstance(obj["pending_rollback"], str) or obj["pending_rollback"] not in ("", "method", "novelty")):
        return False
    if "rollback_history" in obj and obj["rollback_history"] is not None and not isinstance(obj["rollback_history"], list):
        return False
    return True


def get_prev_review_round(prev_summary: dict[str, Any] | None) -> int:
    if not isinstance(prev_summary, dict):
        return 0
    if _is_nonneg_int(prev_summary.get("review_round")):
        return int(prev_summary["review_round"])
    th = prev_summary.get("tier_history")
    if isinstance(th, dict):
        rounds = [int(s["round"]) for s in th.values() if isinstance(s, dict) and _is_nonneg_int(s.get("round"))]
        if rounds:
            return max(rounds)
    return 1 if any(_is_valid_score(prev_summary.get(k)) for k in ("best_score_6", "consensus_score_6")) else 0


def _read_json_state(path: Path) -> tuple[str, dict[str, Any] | None]:
    if not path.is_file():
        return "missing", None
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return ("ok", obj) if (isinstance(obj, dict) and _validate_history_schema(obj)) else ("corrupt", None)
    except (OSError, ValueError, OverflowError, TypeError):
        return "corrupt", None


def _is_under_root(child: Path, root: Path) -> bool:
    c, r = os.path.normcase(str(child)), os.path.normcase(str(root))
    rt = r.rstrip("\\/")
    return c == r or (bool(rt) and not (len(rt) == 2 and rt[1] == ":") and c.startswith(rt + os.sep))


def _belongs_to_canon_root(tp: Path, canon_root: Path) -> bool:
    if not _is_under_root(tp, canon_root):
        return False
    cr_norm = os.path.normcase(str(canon_root))
    cur = tp.parent if (tp.is_file() or (not tp.exists() and tp.suffix.lower() in (".tex", ".pdf", ".md"))) else tp
    while os.path.normcase(str(cur)) != cr_norm:
        if cur.parent == cur or (cur / ".git").exists():
            return False
        if not _is_section_subdir_name(cur.name) and cur.name.lower() != "latex" and _is_paper_root(cur):
            return False
        cur = cur.parent
    return True


def _legacy_history_paths(target_path: Path, canon_root: Path, canon_file: Path, root: Path) -> list[Path]:
    raw_targets: list[Path] = [target_path.expanduser().resolve()]
    if canon_root.is_dir():
        dirs: list[Path] = []
        for b in (canon_root, canon_root / "latex"):
            if not b.is_dir() or not _belongs_to_canon_root(b.resolve(), canon_root):
                continue
            dirs.append(b)
            try:
                dirs.extend(p for p in b.iterdir() if p.is_dir() and _is_section_subdir_name(p.name) and _belongs_to_canon_root(p.resolve(), canon_root))
            except OSError:
                pass
        for d in dirs:
            raw_targets.append(d.resolve())
            try:
                raw_targets.extend(rp for p in d.iterdir() if p.is_file() and p.suffix.lower() in (".tex", ".pdf", ".md") and _belongs_to_canon_root((rp := p.resolve()), canon_root))
            except OSError:
                pass
    seen, out = {canon_file}, []
    for rt in raw_targets:
        if not _belongs_to_canon_root(rt, canon_root):
            continue
        hp = _hash_history_path(rt, root)
        if hp not in seen:
            seen.add(hp); out.append(hp)
    return out


def _merge_legacy_candidates(base: dict[str, Any] | None, cand: dict[str, Any]) -> dict[str, Any]:
    if base is None:
        return dict(cand)
    out = dict(cand) if get_prev_review_round(cand) >= get_prev_review_round(base) else dict(base)
    out["review_round"] = max(get_prev_review_round(base), get_prev_review_round(cand))
    bg, cg = int(base.get("rollback_gen") or 0), int(cand.get("rollback_gen") or 0)
    out["rollback_gen"] = max(bg, cg)
    bp = p if (p := str(base.get("pending_rollback") or "").strip().lower()) in ("method", "novelty") else ""
    cp = p if (p := str(cand.get("pending_rollback") or "").strip().lower()) in ("method", "novelty") else ""
    out["pending_rollback"] = bp if bg > cg else (cp if cg > bg else ("method" if "method" in (bp, cp) else ("novelty" if "novelty" in (bp, cp) else "")))
    ar = {k: v for src in (cand, base) if isinstance(src.get("active_reservations"), dict) for k, v in src["active_reservations"].items()}
    if ar:
        out["active_reservations"] = ar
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
            if not isinstance(bs, dict):
                mth[tk] = dict(cs)
            elif not isinstance(cs, dict):
                mth[tk] = dict(bs)
            else:
                br, cr = int(bs.get("round") or 0), int(cs.get("round") or 0)
                slot = dict(cs if cr >= br else bs); slot["round"] = max(br, cr)
                bb = float(bs["best"]) if _is_valid_score(bs.get("best")) else None
                cb = float(cs["best"]) if _is_valid_score(cs.get("best")) else None
                if bb is not None and (cb is None or bb > cb):
                    slot["best"], slot["best_sha"] = round(bb, 2), str(bs.get("best_sha") or bs.get("sha") or "")
                    slot["sha"] = slot["best_sha"]
                elif cb is not None:
                    slot["best"], slot["best_sha"] = round(cb, 2), str(cs.get("best_sha") or cs.get("sha") or "")
                    slot["sha"] = slot["best_sha"]
                mth[tk] = slot
        out["tier_history"] = mth
    return out


def read_history_state(target_path: Path, *, history_dir: Path | None = None) -> tuple[str, dict[str, Any] | None, bool]:
    canon_file = history_file_for_target(target_path, history_dir)
    st, direct = _read_json_state(canon_file)
    if st == "corrupt":
        return "corrupt", None, False
    if st == "ok" and direct is not None and direct.get("migrated_v") == 1:
        return "ok", direct, False
    if not canon_file.parent.is_dir():
        return ("ok", direct, True) if st == "ok" else ("missing", None, False)
    canon_root = canonical_paper_root(target_path)
    merged: dict[str, Any] | None = dict(direct) if st == "ok" and direct is not None else None
    checked = {canon_file}
    for lp in _legacy_history_paths(target_path, canon_root, canon_file, canon_file.parent):
        checked.add(lp)
        lst, lobj = _read_json_state(lp)
        if lst == "corrupt":
            return "corrupt", None, False
        if lst == "ok" and lobj is not None:
            merged = _merge_legacy_candidates(merged, lobj)
    try:
        for jp in canon_file.parent.glob("*.json"):
            if jp in checked or jp.name.startswith("budget_"):
                continue
            obj = _read_json_state(jp)[1]
            tgt = str((obj or {}).get("target") or "").strip()
            if obj is None or not tgt:
                continue
            try:
                tp = Path(tgt).expanduser().resolve(strict=False)
            except OSError:
                continue
            if _belongs_to_canon_root(tp, canon_root):
                merged = _merge_legacy_candidates(merged, obj)
    except OSError:
        pass
    return ("ok", merged, True) if merged is not None else ("missing", None, False)


def load_review_history(target_path: Path, *, prior_summary: Path | None = None, history_dir: Path | None = None) -> dict[str, Any] | None:
    if prior_summary is not None:
        return _fs.safe_read_json(prior_summary, max_bytes=2 * 1024 * 1024)
    return read_history_state(target_path, history_dir=history_dir)[1]


def _prune_reservations(raw: Any, now: float) -> tuple[dict[str, dict[str, Any]], bool]:
    if not isinstance(raw, dict):
        return {}, bool(raw)
    live, changed = {}, False
    for tok, info in raw.items():
        if not (isinstance(info, dict) and _is_finite_num(info.get("ts")) and _is_finite_num(info.get("ttl")) and type(info.get("pid")) is int and 1 <= info["pid"] <= 2**31 - 1):
            changed = True; continue
        ts, ttl, pid = float(info["ts"]), max(60.0, float(info["ttl"])), int(info["pid"])
        if (now - ts) > ttl or not _fs.pid_alive(pid, default_invalid=True):
            changed = True; continue
        live[str(tok)] = {"pid": pid, "ts": ts, "ttl": ttl}
    return live, changed


def acquire_review_slot(
    target_path: Path, *, max_rounds: int = MAX_SELF_REVIEW_ROUNDS, ttl_s: int = 1800, history_dir: Path | None = None
) -> tuple[bool, str, int, dict[str, Any] | None, str, int]:
    p = history_file_for_target(target_path, history_dir)
    with _fs.program_lock(p):
        now = time.time()
        st, disk_obj, migrated = read_history_state(target_path, history_dir=history_dir)
        if st == "corrupt":
            return False, "", 0, None, "CORRUPT_REVIEW_HISTORY", 0
        active, pruned = _prune_reservations((disk_obj or {}).get("active_reservations"), now)
        committed = get_prev_review_round(disk_obj)
        rgen = int((disk_obj or {}).get("rollback_gen") or 0) if isinstance(disk_obj, dict) else 0
        eff = committed + len(active)
        snap = dict(disk_obj) if isinstance(disk_obj, dict) else {}
        snap.update(target=str(canonical_paper_root(target_path)), review_round=committed, rollback_gen=rgen, migrated_v=1, active_reservations=active)
        if eff >= max_rounds:
            if migrated or pruned:
                _fs.atomic_write_json(p, snap)
            return False, "", eff, (snap if disk_obj is not None else None), "ROUND_2_CAP", rgen
        token = uuid.uuid4().hex[:12]
        active[token] = {"pid": os.getpid(), "ts": now, "ttl": float(max(60, ttl_s))}
        snap["active_reservations"] = active
        _fs.atomic_write_json(p, snap)
        return True, token, committed, (disk_obj if isinstance(disk_obj, dict) else None), "", rgen


def release_review_slot(target_path: Path, token: str, *, history_dir: Path | None = None) -> None:
    p = history_file_for_target(target_path, history_dir)
    if not token or not p.is_file():
        return
    with _fs.program_lock(p):
        st, obj = _read_json_state(p)
        if st != "ok" or not isinstance(obj, dict):
            return
        active, _ = _prune_reservations(obj.get("active_reservations"), time.time())
        if token in active:
            del active[token]
            obj["active_reservations"] = active
            _fs.atomic_write_json(p, obj)


def normalize_review(
    obj: dict[str, Any], persona: str, *, enforce_threatens: bool = False,
    require_blockers: bool = False, formative: bool = False,
) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    s6: float | None = None
    if not formative:
        if not _is_finite_num(obj.get("score_6")):
            return None
        s6 = float(obj["score_6"])
        if not (1.0 <= s6 <= 6.0):
            return None
    raw_conf = obj.get("confidence", 3)
    if not (_is_finite_num(raw_conf) and float(raw_conf).is_integer() and 1 <= raw_conf <= 5):
        return None
    raw_blk = obj.get("blockers", None if require_blockers else [])
    if not isinstance(raw_blk, list):
        return None
    blockers, demoted, kept_major_count = [], [], 0
    for b in raw_blk:
        if not (isinstance(b, dict) and isinstance(b.get("issue"), str) and b["issue"].strip()):
            return None
        if b.get("severity") is not None and (not isinstance(b.get("severity"), str) or b["severity"].strip().lower() not in SEV_RANK):
            return None
        if b.get("kind") is not None and (not isinstance(b.get("kind"), str) or b["kind"].strip().lower() not in KIND_RANK):
            return None
        sev = b["severity"].strip().lower() if isinstance(b.get("severity"), str) else "major"
        kind = b["kind"].strip().lower() if isinstance(b.get("kind"), str) else "evidence"
        has_th, threatens = ("threatens" in b), str(b.get("threatens") or "").strip()
        demote_reason = ""
        if sev in ("fatal", "critical", "major"):
            if (enforce_threatens or has_th) and not threatens:
                demote_reason = "empty_threatens"
            elif kept_major_count >= MAX_MAJOR_BLOCKERS:
                demote_reason = "over_5_cap"
            else:
                kept_major_count += 1
        raw_sq = b.get("search_quote") if isinstance(b.get("search_quote"), str) and b.get("search_quote").strip() else b.get("search")
        entry: dict[str, Any] = {
            "severity": "minor" if demote_reason else sev, "severity_given": sev,
            "kind": kind if kind in KIND_RANK else "evidence", "destination": _core.norm_destination(b.get("destination")),
            "location": str(b.get("location") or "").strip(), "search_quote": raw_sq.strip() if isinstance(raw_sq, str) else "",
            "issue": b["issue"].strip(), "fix": str(b.get("fix") or "").strip(),
            "threatens": threatens, "cheapest_fix": _norm_cheapest_fix(b.get("cheapest_fix")),
            "cheapest_fix_why": str(b.get("cheapest_fix_why") or "").strip(),
        }
        if demote_reason:
            entry["demote_reason"] = demote_reason
            demoted.append(entry)
        blockers.append(entry)
    summary, strengths, weaknesses = str(obj.get("summary") or "").strip(), as_str_list(obj.get("strengths")), as_str_list(obj.get("weaknesses"))
    if not (summary or strengths or weaknesses or blockers):
        return None
    cs_raw, ai_risk_raw = str(obj.get("common_sense_counterexample") or "").strip(), str(obj.get("ai_slop_risk") or "").strip().lower()
    raw_sub = {} if formative else (obj.get("subscores") if isinstance(obj.get("subscores"), dict) else {})
    subscores = {k: round(float(raw_sub[k]), 2) for k in ("method", "novelty", "exposition", "question_tension", "evidence_validity") if _is_finite_num(raw_sub.get(k)) and 1.0 <= float(raw_sub[k]) <= 6.0}
    esc_raw = str(obj.get("escalation_needed") or "").strip().lower()
    amplifies = [
        {"lever": (lv if (lv := str(a.get("lever") or "framing").lower()) in {"framing", "exhibit", "contrast", "scope"} else "framing"),
         "location": str(a.get("location") or "").strip(), "action": str(a.get("action") or "").strip(), "why_5_to_6": str(a.get("why_5_to_6") or "").strip()}
        for a in (obj.get("amplify_moves") if isinstance(obj.get("amplify_moves"), list) else []) if isinstance(a, dict) and str(a.get("action") or "").strip()
    ]
    mu_ideas = [
        {"pain_in_paper": str(m.get("pain_in_paper") or "").strip(), "kind": str(m.get("kind") or "fix_gap").strip(),
         "suggestion": str(m.get("suggestion") or "").strip(), "why_better_than_prose_patch": str(m.get("why_better_than_prose_patch") or "").strip(), "cost": str(m.get("cost") or "").strip()}
        for m in (obj.get("method_upgrade_ideas") if isinstance(obj.get("method_upgrade_ideas"), list) else []) if isinstance(m, dict) and str(m.get("suggestion") or "").strip()
    ]
    cm = [c for c in (obj.get("claim_evidence_matrix") or []) if isinstance(c, dict)] if isinstance(obj.get("claim_evidence_matrix"), list) else []
    return {
        "persona": persona, "score_6": None if formative else round(float(s6), 2), "confidence": int(raw_conf),
        "claim_alignment": str(obj.get("claim_alignment") or "partial").lower(), "summary": summary,
        "peak_contribution": str(obj.get("peak_contribution") or "").strip(),
        "big_discovery_one_liner": str(obj.get("big_discovery_one_liner") or "").strip(),
        "patchwork_bloat_flag": bool(obj.get("patchwork_bloat_flag") is True),
        "common_sense_counterexample": "" if cs_raw.lower() in ("", "none", "n/a", "null", "na") else cs_raw,
        "ai_slop_risk": ai_risk_raw if ai_risk_raw in ("low", "medium", "high") else "unknown",
        "ai_slop_tells": as_str_list(obj.get("ai_slop_tells")), "subscores": subscores,
        "escalation_needed": esc_raw if esc_raw in ESCALATION_ENUM else ("none" if not esc_raw else "invalid"),
        "escalation_reason": str(obj.get("escalation_reason") or "").strip(),
        "strengths": strengths, "weaknesses": weaknesses, "buried_assets": as_str_list(obj.get("buried_assets")),
        "amplify_moves": amplifies, "method_upgrade_ideas": mu_ideas, "blockers": blockers,
        "demoted_count": len(demoted), "claim_evidence_matrix": cm, "manuscript_sha": str(obj.get("manuscript_sha") or ""),
    }


def detect_repeated_claim_stall(prev_summary: dict[str, Any] | None, cur_triage: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(prev_summary, dict):
        return {"same_claim_stall": False, "matched_claims": []}
    ptri = prev_summary.get("triage") if isinstance(prev_summary.get("triage"), dict) else {}
    prev_open = [b for b in (ptri.get("evidence_blockers") or []) if isinstance(b, dict) and b.get("severity") in ("fatal", "critical", "major")]
    cur_open = [b for b in (cur_triage.get("evidence_blockers") or []) if isinstance(b, dict) and b.get("severity") in ("fatal", "critical", "major")]
    matched: list[str] = []
    for cb in cur_open:
        c_txt = str(cb.get("threatens") or cb.get("issue") or "").strip()
        c_words = _content_words(c_txt)
        if not c_words:
            continue
        for pb in prev_open:
            p_words = _content_words(str(pb.get("threatens") or pb.get("issue") or "").strip())
            if p_words and len(shared := c_words & p_words) >= 3 and len(shared) * 2 >= min(len(c_words), len(p_words)):
                if c_txt not in matched:
                    matched.append(c_txt)
                break
    return {
        "same_claim_stall": bool(matched), "matched_claims": matched,
        "advice": ("STOP: consecutive rounds carry open blockers on the same claim; run `rds review --mode advisor`." if matched else ""),
    }


def detect_score_regression(
    prev_summary: dict[str, Any] | None, cur_score: float | None, *, cur_sha: str = "", cur_tier: str = "all", freeze: bool = False
) -> dict[str, Any]:
    prev_best, prev_best_sha, prev_round = None, "", get_prev_review_round(prev_summary)
    if isinstance(prev_summary, dict):
        th = prev_summary.get("tier_history") if isinstance(prev_summary.get("tier_history"), dict) else None
        slot = th.get(cur_tier) if (th is not None and isinstance(th.get(cur_tier), dict)) else None
        if slot is not None:
            prev_best = float(slot["best"]) if _is_finite_num(slot.get("best")) else None
            prev_best_sha = str(slot.get("best_sha") or slot.get("sha") or prev_summary.get("best_manuscript_sha") or "")
        elif th is None:
            prev_tier = str(prev_summary.get("active_tier") or prev_summary.get("current_tier") or prev_summary.get("tier") or "")
            prev_ts = prev_summary.get("tier_scores") if isinstance(prev_summary.get("tier_scores"), dict) else {}
            if cur_tier == "all" or not prev_tier or prev_tier == cur_tier:
                vals = [float(x) for x in (prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")) if _is_finite_num(x)]
                prev_best = max(vals) if vals else None
            elif _is_finite_num(prev_ts.get(cur_tier)):
                prev_best = float(prev_ts[cur_tier])
            prev_best_sha = str(prev_summary.get("best_manuscript_sha") or prev_summary.get("manuscript_sha") or "")
        else:
            prev_best_sha = str(prev_summary.get("best_manuscript_sha") or prev_summary.get("manuscript_sha") or "")
    cur_round = prev_round + (1 if (cur_score is not None and not freeze) else 0)
    hist_vals = [float(x) for x in ([prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")] if isinstance(prev_summary, dict) else []) if _is_finite_num(x)]
    overall_prev_best = max(hist_vals) if hist_vals else None
    overall_prev_sha = str((prev_summary or {}).get("best_manuscript_sha") or (prev_summary or {}).get("manuscript_sha") or "") if isinstance(prev_summary, dict) else ""
    if cur_score is not None and (overall_prev_best is None or cur_score >= overall_prev_best):
        new_best, new_best_sha = round(float(cur_score), 2), cur_sha or overall_prev_sha
    else:
        new_best, new_best_sha = overall_prev_best, overall_prev_sha
    delta = round(float(cur_score) - prev_best, 2) if (cur_score is not None and prev_best is not None) else None
    regressed = bool(prev_best is not None and cur_score is not None and prev_best >= 4.0 and (prev_best - cur_score) >= 0.5)
    round_cap = bool(not freeze and cur_round >= 3 and prev_best is not None and cur_score is not None and (cur_score - prev_best) < 0.5)
    code = "SCORE_REGRESSION_REVERT" if regressed else ("REVIEW_ROUND_CAP" if round_cap else "")
    advice = (
        f"STOP (SCORE_REGRESSION_REVERT): score dropped from peak {prev_best:.1f} to {cur_score:.1f} ({delta:+.1f}). Revert or run `rds review --compare <baseline>` first."
        if regressed else (
            f"STOP (REVIEW_ROUND_CAP): {cur_round} consecutive review rounds without >=0.5 gain over {prev_best:.1f}."
            if round_cap else ""
        )
    )
    return {
        "regression": regressed, "round_cap_exceeded": round_cap, "code": code,
        "prev_best_score_6": prev_best, "prev_best_sha": prev_best_sha,
        "best_score_6": new_best, "best_manuscript_sha": new_best_sha,
        "review_round": cur_round, "delta_vs_best": delta, "advice": advice,
    }


def save_review_history(
    target_path: Path, summary: dict[str, Any], *, history_dir: Path | None = None,
    reservation_token: str = "", expected_gen: int | None = None, out_meta: dict[str, Any] | None = None,
) -> int:
    p = history_file_for_target(target_path, history_dir)
    with _fs.program_lock(p):
        st, prev_obj, _ = read_history_state(target_path, history_dir=history_dir)
        if st == "corrupt":
            if out_meta is not None:
                out_meta.update(committed=False, commit_skipped="CORRUPT_REVIEW_HISTORY", error="CORRUPT_REVIEW_HISTORY", review_round=0)
            return 0
        prev = prev_obj or {}
        disk_round, cur_gen = get_prev_review_round(prev), int(prev.get("rollback_gen") or 0)

        def _skip(code: str) -> int:
            if out_meta is not None:
                out_meta.update(committed=False, commit_skipped=code, error=code, review_round=disk_round, best_score_6=prev.get("best_score_6"), best_manuscript_sha=str(prev.get("best_manuscript_sha") or ""))
            return disk_round

        if expected_gen is not None and cur_gen != expected_gen:
            return _skip("STALE_ROLLBACK_GEN")
        active, _ = _prune_reservations(prev.get("active_reservations"), time.time())
        is_freeze = str(summary.get("mode") or "").lower() == "freeze"
        if is_freeze and active:
            return _skip("ACTIVE_REVIEW_IN_PROGRESS")
        if reservation_token:
            if reservation_token not in active:
                return _skip("EXPIRED_RESERVATION_TOKEN")
            del active[reservation_token]
        tri = summary.get("triage") if isinstance(summary.get("triage"), dict) else {}
        sb = summary.get("scoreboard") or tri.get("scoreboard") or {}
        rg = tri.get("regression_guard") if isinstance(tri.get("regression_guard"), dict) else {}
        eval_tier = t if (t := str(summary.get("tier") or sb.get("current_tier") or "all").strip().lower()) in REVIEW_TIERS else "all"
        prev_th = prev.get("tier_history") if isinstance(prev.get("tier_history"), dict) else {}
        tier_hist: dict[str, dict[str, Any]] = {k: dict(v) for k, v in prev_th.items() if isinstance(v, dict)}
        raw_rr = summary.get("review_round")
        rr_val = disk_round if is_freeze else (disk_round + 1 if reservation_token else (max(disk_round, int(raw_rr)) if (_is_finite_num(raw_rr) and int(raw_rr) >= 0) else disk_round))
        cur_t_score = sb.get(eval_tier) if eval_tier in ("method", "novelty", "exposition") else summary.get("consensus_score_6")
        cur_sha = str(summary.get("manuscript_sha") or "")
        prev_best_vals = [float(prev[k]) for k in ("best_score_6", "consensus_score_6") if _is_valid_score(prev.get(k))]
        prev_best, prev_best_sha = (max(prev_best_vals) if prev_best_vals else None), str(prev.get("best_manuscript_sha") or prev.get("manuscript_sha") or "")
        cand_raw = summary.get("consensus_score_6") if (reservation_token or is_freeze) else summary.get("best_score_6", rg.get("best_score_6", summary.get("consensus_score_6")))
        cand_best, cand_sha = (float(cand_raw) if _is_valid_score(cand_raw) else None), (cur_sha if (reservation_token or is_freeze) else str(summary.get("best_manuscript_sha") or rg.get("best_manuscript_sha") or cur_sha))
        if prev_best is not None and (cand_best is None or prev_best > cand_best):
            best_sc, best_sha = round(prev_best, 2), prev_best_sha
        elif cand_best is not None:
            best_sc, best_sha = round(cand_best, 2), cand_sha or prev_best_sha
        else:
            best_sc, best_sha = None, ""
        reg_metric = float(cur_t_score) if _is_valid_score(cur_t_score) else (float(summary["consensus_score_6"]) if _is_valid_score(summary.get("consensus_score_6")) else None)
        fresh_rg = detect_score_regression(prev, reg_metric, cur_sha=cur_sha, cur_tier=eval_tier, freeze=is_freeze)
        fresh_rg.update(review_round=rr_val, best_score_6=best_sc, best_manuscript_sha=best_sha)
        orig_state, orig_loop, orig_next = str(tri.get("decision_state") or sb.get("decision_state") or ""), str(sb.get("loop_decision") or ""), str(sb.get("next_tier") or eval_tier)
        prev_pending = pp if (pp := str(prev.get("pending_rollback") or "").strip().lower()) in ("method", "novelty") else ""
        inc_pending = orig_next if (orig_loop == "pause_for_human_rollback" and orig_next in ("method", "novelty")) else ""
        merged_pending = "method" if "method" in (prev_pending, inc_pending) else ("novelty" if "novelty" in (prev_pending, inc_pending) else "")
        pending_tripped = bool(merged_pending and (orig_state not in ("INCOMPLETE_PANEL", "PENDING_HUMAN_ROLLBACK") or (inc_pending and merged_pending != inc_pending)))
        reg_tripped = bool(not pending_tripped and (fresh_rg.get("regression") or fresh_rg.get("round_cap_exceeded")) and orig_state not in ("INCOMPLETE_PANEL", "PENDING_HUMAN_ROLLBACK"))
        if pending_tripped:
            dec_state, rec_gate, rec_track, loop_dec, planned_next = "PENDING_HUMAN_ROLLBACK", "pause_for_human_rollback", f"rollback_{merged_pending}", "pause_for_human_rollback", merged_pending
        elif reg_tripped:
            dec_state, rec_track, loop_dec, planned_next = "REGRESSION_OR_ROUND_CAP", "pause_for_regression_compare", "pause_for_regression_compare", eval_tier
            rec_gate = "revert_or_compare_baseline" if fresh_rg.get("regression") else "compare_against_best_before_editing"
        else:
            dec_state, rec_gate, rec_track, loop_dec, planned_next = orig_state, str(tri.get("recommended_gate") or ""), str(tri.get("recommended_track") or summary.get("recommended_track") or ""), orig_loop, orig_next
        pending_rb = (merged_pending or planned_next) if loop_dec == "pause_for_human_rollback" else (prev_pending if prev_pending else "")
        active_tier = str(prev.get("active_tier") or prev.get("current_tier") or eval_tier) if prev_pending else eval_tier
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
            "last_sha": cur_sha or str(prev_slot.get("last_sha") or ""), "round": rr_val, "sha": new_t_best_sha,
            "passed": bool(loop_dec in ("advance_next_tier", "ready_for_stage3_final")),
        }
        snap = {
            "target": str(canonical_paper_root(target_path)), "manuscript_sha": cur_sha,
            "consensus_score_6": summary.get("consensus_score_6"), "composite_score_6": sb.get("composite_score_6", summary.get("consensus_score_6")),
            "best_score_6": best_sc, "best_manuscript_sha": best_sha, "review_round": rr_val, "rollback_gen": cur_gen, "migrated_v": 1,
            "active_tier": active_tier, "current_tier": active_tier, "planned_next_tier": planned_next, "pending_rollback": pending_rb,
            "tier_history": tier_hist, "active_reservations": active,
            "tier_scores": {k: sb[k] for k in ("method", "novelty", "exposition") if _is_valid_score(sb.get(k))},
            "rollback_history": list(prev["rollback_history"]) if isinstance(prev.get("rollback_history"), list) else [],
            "triage": {**{k: tri.get(k) for k in ("evidence_blockers", "amplify_moves", "buried_assets", "patch_accumulation", "same_claim_stall", "advisor_recommended")}, "escalation_reasons": list(sb.get("escalation_reasons") or tri.get("escalation_reasons") or [])},
        }
        _fs.atomic_write_json(p, snap)
        if out_meta is not None:
            out_meta.update(
                committed=True, commit_skipped="", error="", review_round=rr_val, best_score_6=best_sc,
                best_manuscript_sha=best_sha, regression_guard=fresh_rg, reconciled=bool(pending_tripped or reg_tripped),
                pending_rollback=pending_rb, decision_state=dec_state, recommended_gate=rec_gate,
                recommended_track=rec_track, loop_decision=loop_dec, next_tier=planned_next,
            )
        return rr_val


def record_manual_rollback(target_path: Path, to_tier: str, *, reason: str = "", history_dir: Path | None = None) -> dict[str, Any]:
    dest = {"tier1": "method", "method": "method", "tier2": "novelty", "novelty": "novelty"}.get((to_tier or "").strip().lower(), "method")
    p = history_file_for_target(target_path, history_dir)
    with _fs.program_lock(p):
        st, prev_obj, _ = read_history_state(target_path, history_dir=history_dir)
        if st == "corrupt":
            return {"ok": False, "action": "manual_rollback", "hard_stop": "CORRUPT_REVIEW_HISTORY", "exit_code": 2, "message": f"HARD STOP (CORRUPT_REVIEW_HISTORY): {p} is corrupt."}
        prev = prev_obj or {}
        from_tier = str(prev.get("active_tier") or prev.get("current_tier") or "exposition")
        hist = (list(prev["rollback_history"]) if isinstance(prev.get("rollback_history"), list) else []) + [{"from_tier": from_tier, "to_tier": dest, "reason": reason.strip() or "author requested rollback"}]
        tier_hist = {k: dict(v) for k, v in (prev.get("tier_history") or {}).items() if isinstance(v, dict)}
        slot = dict(tier_hist.get(dest) or {}); slot["round"] = 0; tier_hist[dest] = slot
        next_gen = int(prev.get("rollback_gen") or 0) + 1
        snap = {
            "target": str(canonical_paper_root(target_path)), "manuscript_sha": prev.get("manuscript_sha", ""),
            "consensus_score_6": prev.get("consensus_score_6"), "composite_score_6": prev.get("composite_score_6"),
            "best_score_6": prev.get("best_score_6"), "best_manuscript_sha": prev.get("best_manuscript_sha", ""),
            "review_round": 0, "rollback_gen": next_gen, "migrated_v": 1, "active_tier": dest, "current_tier": dest,
            "planned_next_tier": dest, "pending_rollback": "", "tier_history": tier_hist, "active_reservations": {},
            "tier_scores": dict(prev.get("tier_scores") or {}), "rollback_history": hist[-20:],
            "triage": prev.get("triage") if isinstance(prev.get("triage"), dict) else {"evidence_blockers": []},
        }
        _fs.atomic_write_json(p, snap)
    return {"ok": True, "action": "manual_rollback", "from_tier": from_tier, "current_tier": dest, "active_tier": dest, "rollback_gen": next_gen, "best_score_6": snap["best_score_6"], "reason": hist[-1]["reason"]}


def build_triage(
    reviews: list[dict[str, Any]], *, prev_summary: dict[str, Any] | None = None,
    stall_prior: dict[str, Any] | None = None, cur_score: float | None = None, cur_sha: str = "",
    tier: str = "all", freeze: bool = False, panel_complete: bool = True,
) -> dict[str, Any]:
    ev, prose, amplifies, buried, big_discs, cs_counters, ai_tells = [], [], [], [], [], [], []
    undersold = patchwork_bloat_votes = ai_slop_votes = 0
    ai_risk_rank, max_ai_risk = {"unknown": -1, "low": 0, "medium": 1, "high": 2}, "unknown"
    valid_reviews = [r for r in reviews if r.get("ok")]
    for r in valid_reviews:
        if str(r.get("claim_alignment") or "").lower() == "undersold":
            undersold += 1
        if r.get("patchwork_bloat_flag") is True:
            patchwork_bloat_votes += 1
        r_ai = s if (s := str(r.get("ai_slop_risk") or "unknown").lower()) in ai_risk_rank else "unknown"
        if ai_risk_rank[r_ai] > ai_risk_rank[max_ai_risk]:
            max_ai_risk = r_ai
        if r_ai in ("medium", "high"):
            ai_slop_votes += 1
        ai_tells.extend(as_str_list(r.get("ai_slop_tells")))
        if bd := str(r.get("big_discovery_one_liner") or "").strip():
            big_discs.append(bd)
        if cs := str(r.get("common_sense_counterexample") or "").strip():
            cs_counters.append(cs)
        for b in (r.get("blockers") or []):
            (ev if b.get("kind") == "evidence" else prose).append(b)
        amplifies.extend(r.get("amplify_moves") or [])
        buried.extend(r.get("buried_assets") or [])
    fatal_ev = [b for b in ev if b.get("severity") in ("fatal", "critical", "major")]
    raw_major_ev = [b for b in ev if b.get("severity") in ("fatal", "critical", "major") or (b.get("demote_reason") == "over_5_cap" and b.get("severity_given") in ("fatal", "critical", "major"))]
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
            "common_sense_counterexamples": len(cs_counters), "ai_slop_flagged": ai_slop_votes, "missing_search_quote": missing_sq,
        },
    }
    has_disk_blk = isinstance(prev_summary, dict) and isinstance(prev_summary.get("triage"), dict) and isinstance(prev_summary["triage"].get("evidence_blockers"), list)
    disk_stall = detect_repeated_claim_stall(prev_summary, triage)
    eff_stall = disk_stall if has_disk_blk else detect_repeated_claim_stall(stall_prior, triage)
    triage["same_claim_stall"] = eff_stall
    ok_scores = [float(r["score_6"]) for r in valid_reviews if _is_finite_num(r.get("score_6"))]
    eff_score = cur_score if cur_score is not None else (round(sum(ok_scores) / len(ok_scores), 2) if ok_scores else None)
    eff_tier = t if (t := (tier or "all").strip().lower()) in REVIEW_TIERS else "all"
    sub_avg, dim_votes = {}, {}
    for k in ("method", "novelty", "exposition", "question_tension", "evidence_validity"):
        vals = [float((r.get("subscores") or {})[k]) for r in valid_reviews if _is_finite_num((r.get("subscores") or {}).get(k))]
        dim_votes[k] = len(vals)
        if vals:
            sub_avg[k] = round(sum(vals) / len(vals), 2)
    triage["subscores"], triage["dimension_votes"] = sub_avg, dim_votes
    reg_metric = sub_avg.get(eff_tier) if (eff_tier in ("method", "novelty", "exposition") and eff_tier in sub_avg) else eff_score
    reg = detect_score_regression(prev_summary, reg_metric, cur_sha=cur_sha, cur_tier=eff_tier, freeze=freeze)
    triage["regression_guard"] = reg
    merged_tiers: dict[str, float] = {}
    prev_sha = str((prev_summary or {}).get("manuscript_sha") or "") if isinstance(prev_summary, dict) else ""
    if not freeze and (not cur_sha or not prev_sha or cur_sha == prev_sha) and isinstance(prev_summary, dict):
        prev_ts = prev_summary.get("tier_scores") or prev_summary.get("subscores") or {}
        for k in ("method", "novelty", "exposition"):
            if _is_finite_num(prev_ts.get(k)):
                merged_tiers[k] = round(float(prev_ts[k]), 2)
    if eff_tier in ("method", "novelty", "exposition"):
        if eff_tier in sub_avg:
            merged_tiers[eff_tier] = sub_avg[eff_tier]
    else:
        merged_tiers.update(sub_avg)
    tier_vals = [merged_tiers[k] for k in ("method", "novelty", "exposition") if k in merged_tiers]
    composite_score = round(sum(tier_vals) / len(tier_vals), 2) if tier_vals else eff_score
    esc_rank, esc_target, esc_reasons = {"none": 0, "rollback_to_tier2": 1, "rollback_to_tier1": 2}, "none", []
    for r in valid_reviews:
        en = str(r.get("escalation_needed") or "none").lower()
        if esc_rank.get(en, 0) > esc_rank[esc_target]:
            esc_target = en
        if en in ("rollback_to_tier1", "rollback_to_tier2") and (er := str(r.get("escalation_reason") or "").strip()):
            esc_reasons.append(er)
    prev_pending_rb = str((prev_summary or {}).get("pending_rollback") or "").strip().lower() if isinstance(prev_summary, dict) else ""
    if prev_pending_rb in ("method", "novelty") and esc_target == "none":
        esc_target = "rollback_to_tier1" if prev_pending_rb == "method" else "rollback_to_tier2"
        esc_reasons.append(f"unapproved pending_rollback={prev_pending_rb} in review history")
    m_sc, n_sc, e_sc = merged_tiers.get("method"), merged_tiers.get("novelty"), merged_tiers.get("exposition")
    qt_sc, ev_sc = merged_tiers.get("question_tension"), merged_tiers.get("evidence_validity")
    req_freeze_dims = ("method", "novelty", "exposition", "question_tension", "evidence_validity")
    freeze_dims_ok = bool(valid_reviews) and all(dim_votes[k] == len(valid_reviews) for k in req_freeze_dims)
    all_three_pass = all(isinstance(v, (int, float)) and v >= 4.5 for v in ((m_sc, n_sc, e_sc, qt_sc, ev_sc) if freeze else (m_sc, n_sc, e_sc))) and (freeze or ((qt_sc is None or qt_sc >= 4.5) and (ev_sc is None or ev_sc >= 4.5)))
    major_prose = [b for b in prose if str(b.get("severity") or "").lower() in ("fatal", "critical", "major")]
    ai_ok_freeze = all(str(r.get("ai_slop_risk") or "unknown").lower() == "low" for r in valid_reviews) if freeze else max_ai_risk in ("low", "unknown")
    freeze_ready = eff_tier in ("exposition", "all") and eff_score is not None and eff_score >= 4.5 and all_three_pass and ai_ok_freeze
    exp_work = bool(major_prose or ai_slop_votes > 0 or (e_sc is not None and e_sc < 4.5) or ((prose or has_amp) and not freeze_ready))
    reasons = [lbl for cond, lbl in (
        (not valid_reviews, "no_valid_reviews"), (freeze and not panel_complete, "incomplete_freeze_panel"),
        (freeze and not freeze_dims_ok, "missing_freeze_subscores"), (esc_target != "none", f"escalation:{esc_target}"),
        (disk_stall["same_claim_stall"], "same_claim_stall"), (reg["regression"], "score_regression"),
        (reg["round_cap_exceeded"], "round_cap_exceeded"), (bool(fatal_ev), "fatal_or_major_evidence"),
        (m_sc is not None and m_sc < 4.5, "method_below_threshold"), (ev_sc is not None and ev_sc < 4.5, "evidence_validity_below_threshold"),
        (patchwork_bloat_votes > 0, "patchwork_bloat"), (n_sc is not None and n_sc < 4.5, "novelty_below_threshold"),
        (qt_sc is not None and qt_sc < 4.5, "question_tension_below_threshold"), (exp_work, "exposition_or_prose_work"),
        (eff_score is not None and eff_score < 4.5, "overall_below_threshold"),
    ) if cond]
    if not valid_reviews or (freeze and (not panel_complete or not freeze_dims_ok)):
        state, rec_gate, rec_track, loop_dec, next_tier = "INCOMPLETE_PANEL", "incomplete_panel", "incomplete_panel", "incomplete_panel", eff_tier
    elif esc_target != "none":
        rb_dest = "method" if esc_target == "rollback_to_tier1" else "novelty"
        state, rec_gate, rec_track, loop_dec, next_tier = "PENDING_HUMAN_ROLLBACK", "pause_for_human_rollback", f"rollback_{rb_dest}", "pause_for_human_rollback", rb_dest
    elif disk_stall["same_claim_stall"] or reg["regression"] or reg["round_cap_exceeded"]:
        state, rec_track, loop_dec, next_tier = "REGRESSION_OR_ROUND_CAP", "pause_for_regression_compare", "pause_for_regression_compare", eff_tier
        rec_gate = "stop_rethink_claim" if disk_stall["same_claim_stall"] else ("revert_or_compare_baseline" if reg["regression"] else "compare_against_best_before_editing")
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
        if th and b.get("cheapest_fix") in CHEAPEST_FIX_ENUM:
            key = (" ".join(th.lower().split()), " ".join(iss.lower().split()), str(b.get("destination") or ""))
            if key not in seen_pacc:
                seen_pacc.add(key); dedup_major_ev.append(b)
    narrow_maj = sum(1 for b in dedup_major_ev if b.get("cheapest_fix") == "narrow")
    amp_maj = sum(1 for b in dedup_major_ev if b.get("cheapest_fix") == "amputate-reframe")
    p_reasons = [r for cond, r in (
        (len(dedup_major_ev) >= 3, f"raw_major_evidence={len(dedup_major_ev)}"), (narrow_maj >= 2, f"narrow_majors={narrow_maj}"),
        (amp_maj >= 1, f"amputate_reframe={amp_maj}"), (bool(eff_stall["same_claim_stall"]), "same_claim_stall"),
        (esc_target != "none", f"escalation:{esc_target}"),
    ) if cond]
    triage["patch_accumulation"] = {
        "triggered": bool(p_reasons), "raw_major_evidence": len(dedup_major_ev), "narrow_majors": narrow_maj,
        "amputate_majors": amp_maj, "reasons": p_reasons, "recommended_command": "rds review --mode advisor",
        "advice": ("STOP incremental caveat-patching; run `rds review --mode advisor`." if p_reasons else ""),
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
    w, l, t = int(votes.get("candidate", 0)), int(votes.get("baseline", 0)), int(votes.get("tie", 0))
    n, tally = w + l + t, f"{w}W/{l}L/{t}T"
    regress, dilutions = int(votes.get("candidate_soundness_regressions", 0)), int(votes.get("candidate_contribution_dilutions", 0))
    simpler, salience = int(votes.get("candidate_simpler", 0)), int(votes.get("candidate_salience_wins", 0))
    if n < first_n:
        return "need_more", f"only {n} judge(s); need >= {first_n}"
    if regress * 2 > n:
        return "revert_soundness_regression", f"majority ({regress}/{n}) flagged soundness regression in candidate"
    if dilutions * 2 > n:
        return "revert_contribution_dilution", f"majority ({dilutions}/{n}) flagged contribution dilution in candidate"
    if w - l >= 2:
        return "keep_candidate", f"candidate ahead by >= 2 votes ({tally})"
    if l - w >= 2:
        return "keep_baseline", f"baseline ahead by >= 2 votes ({tally})"
    if n < max_n:
        return "need_more", f"inconclusive after {n} judges ({tally}); run up to {max_n}"
    if (simpler * 2 > n or salience * 2 > n) and regress == 0 and dilutions == 0:
        basis = f"{salience}/{n} sharper contribution" if salience * 2 > n else f"{simpler}/{n} simpler"
        return "keep_candidate", f"tie after {n} judges ({tally}) broken by {basis} (0 regressions, 0 dilutions)"
    return "keep_baseline", f"inconclusive after {n} judges ({tally}) without clean win ({simpler}/{n} simpler, {salience}/{n} salience, {regress} reg, {dilutions} dil)"
